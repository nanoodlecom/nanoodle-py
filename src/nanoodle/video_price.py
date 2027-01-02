"""What the inputs and the job of a video add to its price: references, a source clip, an edit, a longer
clip, borrowed motion. Newer catalog entries spell each rate out, so these functions read them by name.

A job with an explicit source formula needs its own rate. Other tables can use pick_by_res to take the
dearest rate as a guess. An uncertain source length also gives a guess.

``p`` is the pricing. It remembers which fields were read, and one that was not is reported as missing from
the estimate. So a field is only read when the price needs it. ``f`` are the fields of the step, with
``refs`` (reference pictures and sounds), ``ref_images`` and ``ref_videos``: how many are wired.
"""

import math
import re

from .price_tables import (_dict, _first, _first_of, _guess, _js_keys, _key, _num, _truthy, pick_by_res, pick_obj_by_res,
                           video_lora_on)
from .unset import _JS_SPACE, js_number, js_parse_float, js_string, js_trim

FRAME_LIMIT_BILLING = ("rate × ceil(min(measured source seconds, (frame limit − 2) / fps)); "
                       "60 fps doubles the rate; turbo has no surcharge")
_BILLING_SPACE_RE = re.compile("[%s]" % re.escape(_JS_SPACE))
_OUTPUT_ONLY_RE = re.compile(r"(?:[0-9]+ reference seconds plus )?generated output seconds", re.I)
_CAP_RE = re.compile(r"([0-9]+) ?s(?:econds)? (?:combined|total)|capped at ([0-9]+)", re.I)


def guess_clip_length():
    """The length of a wired clip is not known before the run."""
    _guess("the catalog bills the length of an input the estimate cannot measure")


def _text(value):
    return js_string(value) if _truthy(value) else ""


def _clip_source_job(p):
    if p.get("unit") == "USD/video_clip" and (_truthy(p.get("up_to_5s_by_resolution"))
                                             or _truthy(p.get("over_5s_up_to_10s_by_resolution"))):
        return "clip_tiers"
    if p.get("duration_basis") == "max_source_output":
        return "clip_longer"
    billing = p.get("billing")
    rule = js_trim(billing).lower() if isinstance(billing, str) else ""
    if rule == FRAME_LIMIT_BILLING:
        return "clip_frames"
    if rule == "per generated second (source length rounded up to whole seconds), multiplied by num_samples":
        return "clip_sound"
    if rule == ("output sound seconds per sample. video sound duration clamps to source length verified from media "
                "bytes. fractional seconds are preserved."):
        return "clip_sound_limit"
    return None


# A family minimum cannot price jobs that need a live quote or measured
# frame counts. Only two rows give the full seconds-to-credit conversion.
_TOPAZ_VIDEO_JOBS = frozenset((
    "topaz/video/bit-depth", "topaz/video/colorize", "topaz/video/upscale", "topaz/video/upscale-creative",
    "topaz/video/upscale-generative", "topaz/video/denoise", "topaz/video/deblur", "topaz/video/hdr",
    "topaz/video/frame-interpolation",
))


def _topaz_video_usd(p, job, seconds, resolution):
    """Only use a known divisor while the complete catalog billing terms match."""
    if p.get("currency") != "USD" or p.get("unit") != "job" or not isinstance(resolution, str):
        return None
    terms = ("USD 0.10 per started processing credit. Bill ceil(measured input seconds) × 30 processing frames, "
             "divided by ")
    high = resolution in ("2k", "4k")
    divisor = None
    if job == "topaz/video/bit-depth":
        if (seconds > 300 or _num(p.get("minimum_price")) != 0.3 or
                p.get("note") != terms + "13.0208 at 720p/1080p or 5.9589 at 2K/4K, then round credits up once per job. "
                "Minimum USD 0.30 (1-second job at 720p/1080p); maximum 300 seconds."):
            return None
        divisor = 5.9589 if high else 13.0208 if resolution in ("720p", "1080p") else None
    elif job == "topaz/video/colorize":
        if (seconds > 15 or _num(p.get("minimum_price")) != 0.1 or
                p.get("note") != terms + "518 at 1080p or 129 at 2K/4K, then round credits up once per job. "
                "Maximum 15 seconds."):
            return None
        divisor = 129 if high else 518 if resolution == "1080p" else None
    return math.ceil(math.ceil(seconds) * 30 / divisor) / 10 if divisor else None


def video_input_job(p, opts, clip, refs, sp):
    """Select jobs with their own rules for the main video and/or a list of reference clips."""
    edit, billing = p.get("video_edit_billing"), p.get("billing")
    if (clip and edit == "verified source-video seconds, rounded up and clamped to 3-16"
            and p.get("video_reference_billing") == "generated seconds, clamped to 3-15"):
        mode = _first(opts.get("source_video_mode"), _dict(sp.get("defaults")).get("source_video_mode"),
                      _dict(_dict(sp.get("parameters")).get("source_video_mode")).get("default"), "video-edit")
        if mode == "video-reference":
            return "clamped_reference"
        return "clamped_edit" if mode == "video-edit" else "unsupported"
    mode = opts.get("mode")
    job = _first(opts.get("task"), "") if mode in (None, "", "auto") else mode
    if (p.get("formula") == ("(requested duration in seconds + ceil(sum of reference video durations in seconds))"
                             " * resolution rate") and isinstance(billing, str)
            and "Reference videos add ceil(total reference video seconds) up to 30s total." in billing):
        # A direct route has its own rate even when there are no video inputs.
        provider = opts.get("provider")
        if not clip and not refs and isinstance(provider, str) and provider.strip(_JS_SPACE).lower() == "fal":
            return "direct_generation"
        generated = not clip and not refs and job in ("text-to-video", "image-to-video")
        if (_first(opts.get("provider"), "auto") == "auto"
                and (generated or job in ("", "auto", "generate", "reference-to-video"))):
            return "summed_reference"
        return "unsupported"
    if not clip and not refs:
        return None
    if clip and edit == ("verified source-video seconds, rounded up and clamped to 3-10,"
                         " and at least the requested duration"):
        if job == "reference-to-video":
            return "reference_output"
        if job in ("", "auto"):
            return "auto_edit"
        return "requested_floor" if job in ("edit", "video-edit") else "unsupported"
    if billing == ("Selected mode rate * (output seconds + reference-video seconds). Input seconds apply only to"
                   " reference-to-video with video inputs; durations are rounded up independently."):
        return "rounded_reference" if job in ("", "auto", "generate", "reference-to-video") else "unsupported"
    if p.get("note") == ("Video reference/edit: output seconds plus max(output seconds, combined input-video seconds"
                         " capped at 30 and rounded up to the next whole second). Reference audio is not charged."
                         " Extension charges only new seconds. Input-video duration is verified before billing."):
        if not clip:
            return "counted"
        if job in ("video-extend", "extend"):
            return "new_seconds"
        return "counted" if job in ("", "edit", "video-edit", "reference-to-video") else "unsupported"
    if isinstance(billing, str) and "input/reference videos bill at " in billing and "Motion control bills " in billing:
        if clip and job == "motion-control":
            return "motion_source"
        if clip and job == "edit":
            return "matching_output"
        # Auto detects extension or reference from the media. Both bill the requested output.
        return "video_inputs" if not clip or job in ("", "auto", "extend", "reference-to-video") else "unsupported"
    return None


def output_seconds_only(job):
    return job in ("new_seconds", "clamped_reference", "reference_output")


def _video_input_usd(p, fields, tier, dur):
    job, seconds, refs = fields["sourceJob"], fields["inputVideoSeconds"], fields["referenceVideoSeconds"]
    if job == "unsupported":
        return None
    if job == "direct_generation":
        p.get("per_second")  # Replaced by the direct provider's table.
        route = _dict(_dict(p.get("providers")).get("fal"))
        modes, mode, rate = route.get("modes"), fields.get("providerMode"), tier(route.get("per_second"))
        if not mode or not isinstance(modes, list) or mode not in modes or not rate:
            return None
        low, high = _positive(p.get("minimum_billable_duration")), _positive(p.get("maximum_billable_duration"))
        return rate * dur if _whole_seconds(dur, low, high) else None
    if job == "summed_reference":
        rate, automatic = tier(p.get("per_second")), _dict(p.get("providers")).get("auto")
        inputs = math.ceil(seconds + refs)
        if not rate or (_truthy(automatic) and tier(_dict(automatic).get("per_second")) != rate) or inputs > 30:
            return None
        low, high = _positive(p.get("minimum_billable_duration")), _positive(p.get("maximum_billable_duration"))
        return rate * (dur + inputs) if _whole_seconds(dur, low, high) else None
    if job in ("requested_floor", "auto_edit", "reference_output"):
        rates = _dict(p.get("per_second_by_mode"))
        edit, reference = _positive(rates.get("video_edit")), _positive(rates.get("reference_to_video_video"))
        if not float(dur).is_integer() or dur <= 0:
            return None
        if job == "reference_output":
            return reference * dur if reference else None
        if not edit:
            return None
        usd = edit * max(dur, 3, min(10, math.ceil(seconds)))
        if job != "auto_edit":
            return usd
        if not reference:
            return None
        if not seconds:
            _guess("the edit bills verified source-video seconds, so only the requested minimum is known")
        elif usd != reference * dur:
            _guess("auto can bill the video as an edit or a reference")
        return max(usd, reference * dur)
    if job in ("clamped_edit", "clamped_reference"):
        # The source rate applies to either upload mode. Only a direct edit follows its length.
        p.get("generated_per_second")
        rate, edit = _positive(p.get("source_video_per_second")), job == "clamped_edit"
        length = math.ceil(seconds) if edit else dur
        if not rate or not float(length).is_integer() or length <= 0:
            return None
        return rate * max(3, min(16 if edit else 15, length))
    output = tier(p.get("per_second_by_resolution"))
    if job == "rounded_reference":
        rate = tier(_dict(p.get("per_second_by_mode_and_resolution")).get("reference-to-video"))
        inputs = math.ceil(seconds) + math.ceil(refs)
        total = inputs + math.ceil(dur)
        maximum = _positive(p.get("maximum_reference_video_seconds"))
        limit = _positive(p.get("maximum_combined_seconds_with_reference_video"))
        return rate * total if rate and dur > 0 and maximum and inputs <= maximum and limit and total <= limit else None
    if job in ("counted", "new_seconds"):
        counted = tier(p.get("video_input_per_counted_second_by_resolution"))
        length = dur
        if fields.get("duration") == "auto":
            if not fields["clip"] or job != "counted":
                return None
            length = math.ceil(seconds)
        if not _whole_seconds(length, 3, 30):
            return None
        if job == "new_seconds":
            return output * length if output else None
        inputs = min(30, math.ceil(seconds + refs))
        return counted * (length + max(length, inputs)) if counted else None
    # Happy Wan edits match the source. Motion control charges only the driving video.
    low, high = _positive(p.get("minimum_billable_duration")), _positive(p.get("maximum_billable_duration"))
    rate = tier(p.get("input_video_per_second_by_resolution"))
    if not low or not high or high < low or (fields["clip"] and seconds < low) or seconds + refs > high:
        return None
    if job == "motion_source":
        motion = tier(p.get("motion_control_per_second_by_resolution"))
        return motion * seconds if motion and not refs else None
    if job != "matching_output" and not _whole_seconds(dur, low, high):
        return None
    return rate * (seconds + refs) + output * (seconds if job == "matching_output" else dur) if rate and output else None


def video_source_job(p, opts, model=None):
    """Recognize contracts that say exactly how a Video edit bills its source and any new seconds."""
    if isinstance(model, str) and (model in _CLIP_PRICING or model in _TOPAZ_VIDEO_JOBS or model in LTX_SOURCES):
        return model
    clip = _clip_source_job(p)
    if clip:
        return clip
    billing = p.get("billing")
    if billing == ("source rate x source-video seconds (rounded up, billed for at least 2 s) + output rate x output seconds,"
                   " never below the minimum rate x (source + output seconds)"):
        return "source_output"
    if billing == ("rate x (source-video seconds + output seconds), rounded up;"
                   " standard bills the source for at least 2 s"):
        return "variant"
    # Older nested video_edit prices have a different contract.
    if p.get("video_edit_billing") == "input plus output seconds" and p.get("video_edit") is None:
        return "input_output"
    opts, unit = _dict(opts), p.get("unit")
    if model in _LANGUAGE_VIDEO_JOBS:
        return model
    if unit == "USD/input_video_second" and (_truthy(p.get("per_second_by_resolution"))
                                             or p.get("minimum_billable_duration") is not None):
        return "measured"
    if unit == "USD/driving_video_second":
        return "driving"
    if unit == "USD/source_video_second":
        return "prorated"
    if unit == "USD/rounded_source_second" and opts.get("mode") == "video-edit":
        return "rounded"
    if unit == "USD/added_second" and opts.get("mode") == "video-extend":
        return "added"
    mode = opts.get("mode")
    if mode == "reference-to-video":
        rule = _dict(p.get("with_video_reference")).get("billing")
        formula = "output+max(ceil(2*output/3),ceil(sum(max(2,clip))))"
        return "with_video_reference" if isinstance(rule, str) and _BILLING_SPACE_RE.sub("", rule) == formula else None
    if not _truthy(mode) or mode == "auto":
        task = opts.get("task")
        mode = task if _truthy(task) else ""
    if not isinstance(mode, str):
        return None
    if mode in ("extend", "video-extend"):
        key = "video_extend"
    elif mode == "motion-control":
        key = "motion_control"
    elif mode in ("", "auto", "edit", "video-edit"):
        key = "video_edit"
    else:
        return None
    if p.get("type") == "seedance25-flash":
        return key
    rule = _dict(p.get(key)).get("billing")
    expected = ("new+max(ceil(2*new/3),min(30,ceil(source)))" if key == "video_extend"
                else "max(4,ceil(source))")
    return key if isinstance(rule, str) and _BILLING_SPACE_RE.sub("", rule) == expected else None


def _positive(value):
    n = _num(value)
    return n if n is not None and n > 0 else None


def frame_limited_billing(p, f, seconds):
    """The output FPS determines both the source trim and the rate."""
    rule = p.get("billing")
    if not isinstance(rule, str) or js_trim(rule).lower() != FRAME_LIMIT_BILLING:
        return None
    opts = _dict(f.get("modelOpts"))
    fps = _positive(_first(f.get("fps"), opts.get("fps"), p.get("default_fps")))
    res = _first(opts.get("target_resolution"), f.get("resolution"), opts.get("resolution"), p.get("default_resolution"))
    if not isinstance(res, str) or not fps:
        return None
    # An explicit source formula needs the selected tier's own frame limit.
    limits = p.get("frame_limits_by_resolution")
    frames = _positive(_dict(limits).get(res)) if f.get("sourceJob") else pick_by_res(limits, res, p.get("default_resolution"))
    supported = p.get("supported_fps")
    if not frames or frames <= 2 or (isinstance(supported, list) and not any(_num(x) == fps for x in supported)):
        return None
    multiplier = _positive(p.get("high_fps_multiplier")) if fps == 60 else 1
    if not multiplier:
        return None
    billed = min(seconds, (frames - 2) / fps)
    return {"seconds": math.ceil(billed) if math.isfinite(billed) else billed, "multiplier": multiplier,
            "resolution": res}


def _clip_source_usd(p, f, seconds, tier):
    """Return the base price. The request's sample count is applied once by _sample_count."""
    job = f["sourceJob"]
    if job == "clip_tiers":
        short, long = p.get("up_to_5s_by_resolution"), p.get("over_5s_up_to_10s_by_resolution")
        rate = tier(short if seconds <= 5 else long)
        limit = _positive(p.get("maximum_duration_seconds"))
        return rate if rate and limit and seconds <= 10 and seconds <= limit else None
    if job == "clip_frames":
        bill = frame_limited_billing(p, f, seconds)
        rate = bill and _positive(_dict(p.get("per_second_by_resolution")).get(bill["resolution"]))
        return rate * bill["seconds"] * bill["multiplier"] if rate else None
    if job == "clip_longer":
        rate = tier(p.get("price_per_second"))
        low, high = _positive(p.get("minimum_seconds")), _positive(p.get("maximum_seconds"))
        reserve = _positive(p.get("reservation_seconds"))
        if (not rate or not low or not high or not reserve or not low <= seconds <= high <= reserve
                or p.get("rounding") != "ceil_whole_seconds"):
            return None
        if math.ceil(seconds) < high:
            _guess(f"the provider reserves {js_string(reserve)} seconds and bills the longer of source and output. "
                   "Only the source length is known")
        return rate * math.ceil(seconds)
    rate = _positive(p.get("per_second"))
    if not rate:
        return None
    if job == "clip_sound":
        billed, choices = math.ceil(seconds), p.get("supported_durations")
        if not _truthy(p.get("num_samples")) or not isinstance(choices, list):
            return None
        return rate * billed if any(_num(d) == billed for d in choices) else None
    output = _positive(_first(f.get("duration"), p.get("default_duration")))
    low, high = _positive(p.get("min_duration")), _positive(p.get("max_duration"))
    if (p.get("multiplier_parameter") != "num_samples" or not low or not high or not output
            or seconds < low or not low <= output <= high):
        return None
    return rate * min(seconds, output)


LTX_SOURCES = ("lightricks/ltx-2.5/upscale", "lightricks/ltx-2.5/shot-edit")
_LTX_BANDS = {
    "shot-edit": (720, 1080), "layout-to-render": (720, 1080, 1920),
    "hdr": (2073600, 3686400, 8294400), "alpha-gen": (1080, 1440, 2160),
    "compositing": (720, 1080, 1440, 2176),
}


def ltx_second_rate(p, f, sp):
    """Compositing's pixel-area table limits frames. Only the short side sets the price."""
    shot = f.get("sourceJob") == "lightricks/ltx-2.5/shot-edit"
    default = _dict(_dict(sp.get("parameters")).get("mode")).get("default")
    mode = "shot-edit" if shot else _first(_dict(f.get("modelOpts")).get("mode"), _dict(sp.get("defaults")).get("mode"), default)
    # A missing mode leaves the outer table behind. Its default upscale
    # price cannot cover that job.
    if p.get("modes") is not None or not isinstance(mode, str):
        return None
    if mode in ("upscale", "reframe"):
        res = f.get("resolution")
        table = _dict(p.get("per_second_by_output_resolution"))
        return _positive(table.get(res)) if isinstance(res, str) else None
    bands = _LTX_BANDS.get(mode)
    if not bands or (mode == "shot-edit" and not shot):
        return None
    output, pixels = mode == "layout-to-render", mode == "hdr"
    key = ("per_second_by_output_short_side" if output else
           "per_second_by_input_pixel_count" if pixels else "per_second_by_input_short_side")
    table = _dict(p.get(key))
    size = _dict(f.get("inputVideoSize"))
    w, h = _positive(size.get("width")), _positive(size.get("height"))
    if output or not (w and h and w.is_integer() and h.is_integer()):
        rates = [_positive(table.get(f"up_to_{n}")) for n in bands]
        if not all(rates):
            return None
        kind = "rendered" if output else "source"
        _guess(f"the {kind} video size is unknown, so the highest rate for this mode is used")
        return max(rates)
    if shot and max(w, h) > 1920:
        return None
    amount = w * h if pixels else min(w, h)
    bound = next((n for n in bands if amount <= n), None)
    return _positive(table.get(f"up_to_{bound}")) if bound else None


def _whole_seconds(n, low, high):
    return float(n).is_integer() and low is not None and high is not None and low <= n <= high


# These edits have no output duration setting. Other models with similarly
# named rates charge for generated seconds, so opt in by model.
_CLIP_PRICING = {
    "grok-imagine-video-edit": "multiplier", "pruna-ai/p-video/edit": "draft",
    "video-music-remover": "flat", "seedvr2-video-upscaler": "resolution",
    "pruna-ai/p-video/animate": "resolution", "pixverse/motion-control/mimic": "motion",
    "openjutsu": "images", "black-forest-labs/flux-3/video-upscale": "upscale",
}


OPENJUTSU_IMAGES = ("image", "imageUrl", "image_url", "imageDataUrl", "images")


def _openjutsu_count(opts):
    """The single-image aliases and the list supply the same input."""
    keys = [key for key in OPENJUTSU_IMAGES if opts.get(key) not in (None, "", [])]
    if not keys:
        return 0
    if len(keys) != 1:
        return None
    pictures = opts[keys[0]] if keys[0] == "images" else [opts[keys[0]]]
    if not isinstance(pictures, list) or not all(isinstance(s, str) and s.strip() for s in pictures):
        return None
    return len(pictures)


def _clip_usd(rule, p, fields, seconds, tier, sp):
    low = _positive(p.get("minimum_billable_duration"))
    high = _positive(p.get("maximum_billable_duration"))
    if not low or not high or high < low:
        return None
    if (rule == "motion" and seconds < low) or (seconds > high and rule in ("motion", "upscale", "draft")):
        return None
    opts = _dict(fields.get("modelOpts"))

    def setting(key):
        param = _dict(_dict(_dict(sp).get("parameters")).get(key))
        return _first(opts.get(key), param.get("default"), _dict(_dict(sp).get("defaults")).get(key))

    extra = 0
    if rule == "multiplier":
        base, factor = _positive(p.get("base_price_per_second")), tier(p.get("resolution_multipliers"))
        if not base or not factor:
            return None
        rate = base * factor
    elif rule == "draft":
        draft = _first(setting("draft"), False)
        if not isinstance(draft, bool) and draft not in ("true", "false"):
            return None
        reduced, full = p.get("draft_per_second"), p.get("full_per_second")
        rate = _positive(reduced if draft is True or draft == "true" else full)
    elif rule == "flat":
        rate = _positive(p.get("per_second"))
    elif rule == "upscale":
        mode = setting("creativity")
        if isinstance(mode, bool) or mode not in (0, 1, "0", "1"):
            return None
        key = "creative" if mode in (1, "1") else "precise"
        table = _dict(_dict(p.get("per_second_by_mode_and_resolution")).get(key))
        # The provider picks a tier from the scaled clip. A resolution saved
        # from another model is never sent to this one.
        rates = [_positive(table.get(t)) for t in ("1080p", "2k", "4k")]
        if not all(rates):
            return None
        _guess("the upscaled output size is unknown, so the highest rate for this mode is used")
        rate = max(rates)
    else:
        rate = tier(p.get("per_second_by_resolution"))
        if rule == "images":
            fee = _positive(p.get("per_image"))
            count = 1 if fields.get("sourceImage") else _openjutsu_count(opts)
            limits = p.get("object_images" if opts.get("swap_type") == "object" else "character_images")
            limit = _num(_dict(limits).get("max"))
            if not fee or count is None or (limit is not None and count > limit):
                return None
            extra = count * fee
    return rate * max(low, min(high, math.ceil(seconds))) + extra if rate else None


_LANGUAGE_VIDEO_JOBS = ("veed/dubbing", "veed/dubbing/pro", "veed/reframe", "veed/subtitles",
                        "ai-video-editor/video-translator", "ai-video-editor/video-captioner")


def _above_1080p(size):
    """Use the source's short side in either orientation, never the edit's output setting."""
    w, h = _positive(size.get("width")), _positive(size.get("height"))
    if w and h:
        return min(w, h) > 1080
    tier = size.get("resolution")
    tier = js_trim(tier).lower() if isinstance(tier, str) else ""
    if re.fullmatch(r"[1-9][0-9]*p", tier):
        return float(tier[:-1]) > 1080
    return True if tier in ("2k", "4k", "8k") else None


def _language_video_usd(p, f, seconds, sp):
    job, minimum = f["sourceJob"], _num(_first(p.get("minimum"), 0))
    if minimum is None or minimum < 0:
        return None
    if job != "veed/subtitles":
        minutes, reframe = job.startswith("ai-video-editor/"), job == "veed/reframe"
        limit = _positive(p.get("maxMinutes" if minutes else "maxSeconds"))
        rate = _positive(p.get("pricePerMinute" if minutes or reframe else "pricePerSecond"))
        if not limit or not rate:
            return None
        if seconds > limit * (60 if minutes else 1) and job != "ai-video-editor/video-captioner":
            return None
        # Only Captioner truncates long clips. Reframe rounds seconds before counting started minutes.
        if minutes:
            units = min(limit, math.ceil(seconds / 60))
        elif reframe:
            units = max(1, math.ceil(math.floor(seconds + 0.5) / 60))
        else:
            units = math.ceil(seconds)
        return max(minimum, rate * units)

    low, high = _positive(p.get("minimum_billable_seconds")), _positive(p.get("maximum_billable_seconds"))
    base, large = _positive(p.get("base_price_per_minute")), _positive(p.get("above_1080p_multiplier"))
    animated, extra = _positive(p.get("dynamic_preset_multiplier")), _positive(p.get("translation_surcharge_per_minute"))
    if not (low and high and low <= high and seconds <= high and base and large and large >= 1
            and animated and animated >= 1 and extra):
        return None
    param, opts = _dict(_dict(sp.get("parameters")).get("preset")), _dict(f.get("modelOpts"))
    defaults = _dict(sp.get("defaults"))
    preset = _first(opts.get("preset"), defaults.get("preset"), param.get("default"))
    options = param.get("options")
    label = None
    if isinstance(options, list):
        label = next((_dict(o).get("label") for o in options if _dict(o).get("value") == preset), None)
    dynamic = bool(re.search(r"\bdynamic\b", label, re.I | re.ASCII)) if isinstance(label, str) and js_trim(label) else None
    above = _above_1080p(_dict(f.get("inputVideoSize")))
    translation = _first(opts.get("translation_language"), defaults.get("translation_language"), "")
    if not isinstance(translation, str):
        return None
    if above is None:
        _guess("the source video size is unknown, so the above-1080p rate is priced")
    if dynamic is None:
        _guess("the subtitle preset has no catalog label, so the dynamic rate is priced")
    rate = base * (1 if above is False else large) * (1 if dynamic is False else animated)
    return max(minimum, max(low, math.ceil(seconds)) * (rate + (extra if js_trim(translation) else 0)) / 60)


def _measured_usd(p, job, seconds, tier):
    """Source and driving clips. Some models refuse long clips, others trim them."""
    low = _positive(p.get("min_seconds" if job == "rounded" else "minimum_billable_duration"))
    high = _positive(p.get("max_seconds" if job == "rounded" else "maximum_billable_duration"))
    if not low or not high or high < low:
        return None
    if job == "prorated":
        # Aleph 2 quotes each of these figures for the same prorated price.
        rate = _positive(p.get("price_per_second"))
        if not rate or not low <= seconds <= high:
            return None
        for key, length in (("price_per_5_seconds", 5), ("minimum", low), ("maximum", high)):
            if key in p:
                listed = _positive(p.get(key))
                if listed is None or abs(listed - length * rate) > 1e-10:
                    return None
        return seconds * rate
    if seconds > high and (job == "driving" or "are refused" in _text(p.get("billing"))):
        return None
    if job == "measured":
        rate = tier(p.get("per_second_by_resolution"))
    else:
        rate = _positive(p.get("price_per_second" if job == "driving" else "per_second"))
    return rate * max(low, min(high, math.ceil(seconds))) if rate else None


def _flash_usd(p, job, seconds, dur, tier):
    """Seedance 2.5 Flash accepts only whole source seconds. Only extensions add output seconds."""
    p.get("per_second_by_resolution")
    p.get("video_reference_per_second_by_resolution")
    edit = p.get("video_edit_per_second_by_resolution")
    own = _dict(p.get(job))
    if job == "video_edit":
        low, high = _positive(p.get("min_duration")), _positive(p.get("max_duration"))
        rate = tier(edit)
    else:
        low, high = _positive(own.get("min_source_duration")), _positive(own.get("max_source_duration"))
        rate = tier(own.get("per_second_by_resolution"))
    if not rate or not _whole_seconds(seconds, low, high):
        return None
    if job != "video_extend":
        return rate * seconds
    least = _positive(own.get("minimum_billable_source_seconds"))
    if (not least or own.get("minimum_source_fraction_of_output") != "2/3"
            or not _whole_seconds(dur, _positive(own.get("min_duration")), _positive(own.get("max_duration")))):
        return None
    return rate * (dur + max(seconds, least, math.ceil(2 * dur / 3)))


def video_source_usd(p, f, dur, sp=None):
    """Charge for the source on its own terms, using the output duration only when the job bills it."""
    seconds = _positive(f.get("inputVideoSeconds"))
    job = f["sourceJob"]
    default = p.get("default_resolution")
    resolution = "source" if default == "source" else f.get("resolution") or default

    def tier(table):
        return _positive(_dict(table).get(resolution)) if isinstance(resolution, str) else None

    if f.get("inputJob"):
        return _video_input_usd(p, f, tier, dur)
    if seconds is None:
        return None
    if job in _CLIP_PRICING:
        return _clip_usd(_CLIP_PRICING[job], p, f, seconds, tier, sp)
    if job in _TOPAZ_VIDEO_JOBS:
        return _topaz_video_usd(p, job, seconds, resolution)
    if job.startswith("clip_"):
        return _clip_source_usd(p, f, seconds, tier)
    if job == "input_output":
        opts = _dict(f.get("modelOpts"))
        mode = opts.get("mode")
        selected = _first(opts.get("task"), "") if mode in (None, "", "auto") else mode
        if selected not in ("", "auto", "edit", "video-edit"):
            return None
        rate = tier(p.get("video_edit_per_second_by_resolution"))
        output = _positive(_first(f.get("duration"), p.get("default_duration")))
        low = _positive(_first(p.get("min_duration"), 1))
        high = _positive(_first(p.get("max_duration"), 2 ** 53 - 1))
        if not rate or not output or not _whole_seconds(output, low, high):
            return None
        # The edit rate replaces generation and all reference-video charges.
        p.get("per_second_by_resolution")
        p.get("video_reference_per_second_by_resolution")
        p.get("video_reference_input_per_second")
        p.get("video_reference_output_per_second_by_resolution")
        p.get("video_reference_minimum_per_output_second_by_resolution")
        if not seconds.is_integer():
            _guess("the catalog does not say how fractional source seconds are rounded")
        return rate * (seconds + output)
    if job == "added":
        least, rate = _positive(p.get("min_source_seconds")), _positive(p.get("per_second"))
        if (not rate or not least or seconds < least
                or not _whole_seconds(dur, _positive(p.get("min_seconds")), _positive(p.get("max_seconds")))):
            return None
        return rate * dur
    if job in _LANGUAGE_VIDEO_JOBS:
        return _language_video_usd(p, f, seconds, _dict(sp))
    if job in ("measured", "driving", "rounded", "prorated"):
        return _measured_usd(p, job, seconds, tier)
    source = math.ceil(seconds)
    if job in ("source_output", "variant"):
        if not float(dur).is_integer() or dur <= 0:
            return None
        if job == "source_output":
            rate = _positive(p.get("source_video_per_second"))
            output = tier(p.get("output_per_second_by_resolution"))
            floor = tier(p.get("minimum_per_second_by_resolution"))
            if not (rate and output and floor):
                return None
            source = max(2, source)
            return max(rate * source + output * dur, floor * (source + dur))
        sp = _dict(sp)
        variant = _first(_dict(f.get("modelOpts")).get("variant"), _dict(sp.get("defaults")).get("variant"),
                         _dict(_dict(sp.get("parameters")).get("variant")).get("default"))
        standard, turbo = p.get("standard_per_second_by_resolution"), p.get("turbo_per_second_by_resolution")
        if variant not in ("standard", "turbo"):
            return None
        rate = tier(standard if variant == "standard" else turbo)
        return rate * (dur + max(2 if variant == "standard" else 1, source)) if rate else None
    if p.get("type") == "seedance25-flash":
        return _flash_usd(p, job, seconds, dur, tier)
    # Seedance 2.6: the selected job replaces generation, reference and generic edit rates.
    own = _dict(p.get(job))
    rate = tier(own.get("per_second_by_resolution"))
    if not rate:
        return None
    p.get("per_second_by_resolution")
    p.get("with_video_reference")
    p.get("video_edit")
    if job == "with_video_reference":
        limit = _positive(own.get("max_reference_seconds"))
        output = _positive(_first(f.get("duration"), p.get("default_duration")))
        if (not limit or seconds > limit or not output or f.get("ref_videos")
                or not _whole_seconds(output, _positive(p.get("min_duration")), _positive(p.get("max_duration")))):
            return None
        return rate * (output + max(math.ceil(2 * output / 3), 2, source))
    if job != "video_extend":
        return rate * max(4, source)
    low, high = _num(p.get("min_duration")), _num(p.get("max_duration"))
    if not float(dur).is_integer() or dur < (low or 1) or (high is not None and dur > high):
        return None
    return rate * (dur + max(math.ceil(2 * dur / 3), min(30, source)))


def video_job_usd(p, f, dur, clip):
    """The price of a video with a source clip or references, or None when the entry has no rule for them, so
    that the new video alone is billed. Without a source formula, each input clip counts as long as the
    new video (``dur``), up to the combined seconds the entry states. ``clip`` says whether a source is wired."""
    def at(v):
        if isinstance(v, dict):
            return pick_by_res(v.get("per_second_by_resolution") or v, f.get("resolution"), p.get("default_resolution"))
        return _num(v)
    opts = _dict(f.get("modelOpts"))
    job = _text(opts.get("mode") if _truthy(opts.get("mode")) and opts["mode"] != "auto" else opts.get("task"))
    longer, refs = "extend" in job, "reference" in job
    edit_rate = _first_of(p, "video_edit", "video_edit_per_second_by_resolution")
    if clip:
        moved = at(_first_of(p, "motion_control", "motion_control_per_second_by_resolution")) if "motion" in job else None
        if moved is not None:
            guess_clip_length()
            return moved * dur
        if longer:
            own = _first_of(p, "video_extend", "video_extend_per_second_by_resolution")
            both = re.search("source", _text(_dict(own).get("billing")), re.I)
        else:
            # MiniMax H3 bills "auto" by its output rate, so its edit and extend rates wait until the job is named.
            own = edit_rate if not refs and (p.get("output_per_second") is None or "edit" in job) else None
            both = re.search("input plus output", _text(p.get("video_edit_billing")), re.I)
        rate = at(own)
        if rate is not None:
            if longer:
                new_only = re.search("only new seconds", _text(p.get("note")), re.I)
            else:
                rule = p.get("video_edit_billing")
                new_only = _OUTPUT_ONLY_RE.fullmatch(
                    _text(_dict(p.get("mode_billing")).get("video_edit") if rule is None else rule))
            if not new_only:
                guess_clip_length()
            return rate * dur * (2 if both else 1)
        if own is None and _truthy(edit_rate) and not longer and not refs:
            _guess("the catalog has a rate for an edit, and the run does not name its job")
    # Without an edit rate the clip is one more reference video.
    clips = int(bool(clip and (refs or not _truthy(edit_rate)))) + (f.get("ref_videos") or 0)
    if not (clips or f.get("refs")) or (p.get("lora") and video_lora_on(f)):
        return None
    named = None if longer else at(_dict(p.get("reference_mode")).get("per_second"))
    if named is not None:
        if clips:
            guess_clip_length()
        return named * dur
    # "5 reference seconds plus generated output seconds", "first up to 5 seconds of input video plus …"
    rule = _text(_dict(p.get("mode_billing")).get(
        "reference_to_video_with_video" if clips else "reference_to_video_image_only"))
    more = re.search(r"([0-9]+)[^.]* seconds.* plus ", rule)
    rate = at(p.get("per_second_by_resolution"))
    if more and rate is not None:
        if not _OUTPUT_ONLY_RE.fullmatch(rule):
            guess_clip_length()
        return rate * (dur + (min(int(more[1]), dur) if "up to" in rule else int(more[1])))
    if not clips:
        return None

    says = " ".join(_text(p.get(key)) for key in ("billing", "note", "formula", "video_reference_billing",
                                                  "reference_video_billing"))
    cap = _CAP_RE.search(says)
    most = _first_of(p, "max_reference_video_seconds", "maximum_reference_video_seconds")
    if most is None:
        most = _dict(p.get("with_video_reference")).get("max_reference_seconds")
    if most is None and cap:
        most = cap[1] or cap[2]
    secs = min(clips * dur, _num(most) or math.inf)
    counted = None if longer else at(p.get("video_input_per_counted_second_by_resolution"))
    if counted is not None:
        guess_clip_length()
        return counted * (dur + max(dur, secs))
    mixed = at(_first_of(p, "with_video_reference", "video_reference_per_second_by_resolution"))
    if mixed is not None:
        guess_clip_length()
        return mixed * (dur + max(math.ceil(2 * dur / 3) if _truthy(p.get("with_video_reference")) else 0, secs))
    own = "text_to_video_with_reference_video_"
    both = (at(_first_of(p, "per_second", "per_second_by_resolution"))
            if not longer and re.search(r"\+[^.]*reference[ -]video", says, re.I) else None)
    taken = both if both is not None else at(_first_of(
        p, "reference_video_input_per_second", own + "input_per_second", "input_video_per_second_by_resolution"))
    made = both if both is not None else at(_first_of(
        p, own + "output_per_second", "output_per_second", "per_second_by_resolution"))
    if taken is None or made is None:
        return None
    guess_clip_length()
    return max(taken * secs + made * dur, (at(p.get(own + "minimum_per_output_second")) or 0) * dur)


def video_ref_fee_usd(p, f):
    """What wired reference pictures add to the bill: a fee for each, or only for those past the included ones."""
    pictures = f.get("ref_images") or 0
    if not pictures:
        return 0
    each = p.get("reference_image_price")
    each = _num(_dict(p.get("reference_mode")).get("per_reference_image") if each is None else each)
    if each is not None:
        return each * pictures
    if p.get("extra_reference_image") is None or video_lora_on(f):
        return 0
    return (_num(p.get("extra_reference_image")) or 0) * max(
        0, pictures - (_num(p.get("included_reference_images")) or 0))


_CLIP_PRICE_RE = re.compile(r"_per_duration\Z|^per_duration_by_resolution\Z|^with(?:out)?_audio\Z")
_UP_TO_RE = re.compile(r"up_to_([0-9]+)s_by_resolution\Z")
_RATE_RE = re.compile(r"^(?!.*(?:minimum|maximum|transition|source|input)).*per_(?:requested_)?second"
                      r"(?:_by_resolution|_by_mode_and_resolution)?\Z|^pricePerSecond\Z")


def video_listed_usd(p, f, dur, *, audio, image, video, refs, ref_videos):
    """The price that an entry lists under the name of what it covers, or None: price_per_second {480p, 1080p},
    turbo_image_to_video_per_second, without_audio_per_second_by_resolution, up_to_5s_by_resolution.
    ``dur`` seconds, ``audio`` on, starts from an ``image`` or a ``video``, and how many references are wired.
    A wired clip counts as long as the new one."""
    opts = _dict(f.get("modelOpts"))
    tier = _text(next(filter(_truthy, (opts.get("variant"), opts.get("mode"))), None) or p.get("default_mode"))

    def by_res(table):
        return pick_by_res(table, f.get("resolution"), p.get("default_resolution"))

    def rate(v):
        if not isinstance(v, dict):
            return _num(v)
        if not all(isinstance(x, dict) for x in v.values()):
            return by_res(v)
        # { precise: { 1080p: … }, creative: … }
        chosen = next((v[key] for key in map(js_string, map(opts.get, _js_keys(opts))) if key in v), None)
        return by_res(next((v[key] for key in _js_keys(v)), None) if chosen is None else chosen)

    def by_length(v):
        lengths = sorted(_js_keys(v), key=js_parse_float)
        return _key(v, next((k for k in lengths if js_parse_float(k) >= dur), lengths[-1] if lengths else None))

    def listed(rx):
        """The listed names that fit. All are read: the run decides between them."""
        return [k for k in p if rx.search(k) and p[k] is not None]

    def pick(rx):
        """One of them, narrowed by the words that describe this run."""
        keys = listed(rx)
        for word, on in (("reference_video", ref_videos > 0 or video), ("with_audio", audio), ("fast", tier == "fast"),
                         ("turbo", tier == "turbo"), ("image_to_video", image)):
            keys = [k for k in keys if (word in k) == bool(on)] or keys
        if len(keys) > 1:
            _guess("the catalog has several rate tables and the request does not pick one")
        return keys[0] if keys else None

    def least(usd):
        return None if usd is None else max(usd, _num(p.get("minimum")) or 0)

    pictures = _dict(_dict(p.get("reference_to_video")).get("per_image_count")) if refs > 0 else {}
    if pictures:
        counts = _js_keys(pictures)
        return _num(pictures[next((k for k in counts if js_number(k) >= refs), counts[-1])])
    clips = _key(p, pick(_CLIP_PRICE_RE))
    if isinstance(clips, dict):
        if re.fullmatch("[0-9]+s?", next(iter(_js_keys(clips)), "")):
            return least(rate(by_length(clips)))
        return least(_num(by_length(pick_obj_by_res(clips, f.get("resolution"), p.get("default_resolution")) or {})))
    steps = sorted((int(_UP_TO_RE.search(k)[1]), k) for k in listed(_UP_TO_RE))
    if steps:
        return least(rate(p[next((k for top, k in steps if top >= dur), steps[-1][1])]))
    minute = _num(_first_of(p, "pricePerMinute", "base_price_per_minute"))
    if minute is not None:
        return minute * math.ceil(dur / 60)

    key = pick(_RATE_RE)
    each = rate(p[key]) if key else None
    if each is None:
        return None
    shortest = _first_of(p, "minimum_seconds", "minimum_billable_duration",
                         *(["reference_video_minimum_billable_duration"] if "reference_video" in key else []))
    longest = _num(_first_of(p, "maximum_seconds", "maximum_billable_duration"))
    secs = max(_num(shortest) or 0, min(dur, longest or dur))
    source = rate(_first_of(p, "source_video_per_second", "input_video_per_second")) if video else None
    both = video and re.search(r"\(source-video seconds \+ output", _text(p.get("billing")), re.I)
    if source is not None and _truthy(p.get("video_edit_billing")):
        return least(source * secs)     # an edit is billed by the clip alone
    floor = None
    if ref_videos > 0:
        floor_key = key.replace("output_per_second", "minimum_per_output_second", 1)
        floor = rate(p.get(floor_key)) if floor_key != key else None
        if floor:
            guess_clip_length()
    elif video:
        floor = 2 * (rate(p.get("minimum_per_second_by_resolution")) or 0)
    return least(max(each * secs * (2 if both else 1) + (source or 0) * dur, (floor or 0) * secs))
