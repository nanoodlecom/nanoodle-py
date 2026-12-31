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

from .price_tables import (_dict, _first_of, _guess, _js_keys, _key, _num, _truthy, pick_by_res, pick_obj_by_res,
                           video_lora_on)
from .unset import _JS_SPACE, js_number, js_parse_float, js_string

_BILLING_SPACE_RE = re.compile("[%s]" % re.escape(_JS_SPACE))
_OUTPUT_ONLY_RE = re.compile(r"(?:[0-9]+ reference seconds plus )?generated output seconds", re.I)
_CAP_RE = re.compile(r"([0-9]+) ?s(?:econds)? (?:combined|total)|capped at ([0-9]+)", re.I)


def guess_clip_length():
    """The length of a wired clip is not known before the run."""
    _guess("the catalog bills the length of an input the estimate cannot measure")


def _text(value):
    return js_string(value) if _truthy(value) else ""


def video_source_job(p, opts):
    """Seedance 2.6 lists a formula per job. Older entries use different terms for the same mode names."""
    opts = _dict(opts)
    mode = opts.get("mode")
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
    rule = _dict(p.get(key)).get("billing")
    expected = ("new+max(ceil(2*new/3),min(30,ceil(source)))" if key == "video_extend"
                else "max(4,ceil(source))")
    return key if isinstance(rule, str) and _BILLING_SPACE_RE.sub("", rule) == expected else None


def video_source_usd(p, f, dur):
    """The output length sets only the new segment. Never use it as a substitute for the clip."""
    table = _dict(_dict(p.get(f["sourceJob"])).get("per_second_by_resolution"))
    rate = _num(_key(table, f.get("resolution") or p.get("default_resolution")))
    seconds = _num(f.get("inputVideoSeconds"))
    if not (rate and rate > 0 and seconds and seconds > 0):
        return None
    # Read: the selected job replaces generation, reference and generic edit rates.
    p.get("per_second_by_resolution")
    p.get("with_video_reference")
    p.get("video_edit")
    source = math.ceil(seconds)
    if f["sourceJob"] != "video_extend":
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
