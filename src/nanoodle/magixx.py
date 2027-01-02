"""MAGIXX's five jobs share one model id. The request and its estimate must pick the same one."""

import math
import re

from .errors import NanoodleError
from .fields import is_blank, safe_json, yes_no
from .graph import REF_AUDIO_PORT_RE, REF_PORT_RE, REF_VIDEO_PORT_RE
from .media import as_url, holds_file
from .models import LEGACY_MAGIXX, MAGIXX as MODEL
from .price_tables import _dict, _first, _guess, _num
from .sound_length import held_seconds
from .unset import js_trim
from .web_address import is_local_link, web_address

_REFS = (
    (REF_PORT_RE, "reference_images", "referenceImages", "images"),
    (REF_VIDEO_PORT_RE, "reference_videos", "referenceVideos", "videos"),
    (REF_AUDIO_PORT_RE, "reference_audios", "referenceAudios", "audios"),
)
_FIRST = ("imageUrl", "image", "image_url", "imageDataUrl")
_LAST = ("lastImageUrl", "last_image", "end_image", "lastImageDataUrl")
_SOURCE = ("videoUrl", "video", "video_url", "videoDataUrl")
MEDIA_KEYS = {*_FIRST, *_LAST, *_SOURCE, *(key for _, *names in _REFS for key in names)}
AUDIO_LINK = "Use a public HTTPS link for each reference sound."
PICTURE_OR_CLIP = "Use public HTTPS links or uploaded files for reference images and videos."


def without_model_override(model, opts):
    """Only the video step's model selector can switch to or from MAGIXX."""
    override = opts.get("model")
    names_magixx = isinstance(override, str) and js_trim(override) in (MODEL, LEGACY_MAGIXX)
    if "model" in opts and (model == MODEL or names_magixx):
        return {key: value for key, value in opts.items() if key != "model"}
    return opts


def mode(ntype, opts, refs=False):
    """The source needs an explicit mode. A first frame would otherwise hide references in auto."""
    saved = opts.get("mode")
    if not is_blank(saved) and saved != "auto":
        return saved
    if ntype == "vedit":
        return "video-extend" if opts.get("task") == "extend" else "video-edit"
    return "reference-to-video" if refs else "auto"


def options(ntype, saved, wired):
    """A wired list replaces every alias of the saved list. The provider prepends imageDataUrl in reference mode."""
    opts, refs = dict(saved), False
    # The video step supplies the fitted prompt.
    opts.pop("prompt", None)
    for port, key, *aliases in _REFS:
        value = _first(*(opts.pop(k, None) for k in (key, *aliases)))
        if any(map(port.fullmatch, wired)):
            refs = True
        elif not is_blank(value):
            if isinstance(value, str):
                try:
                    value = safe_json(value)
                except (ValueError, RecursionError):
                    pass   # check() will report a malformed list
            if value != []:
                opts[key], refs = value, True
    for port, names in (("image", _FIRST), ("endframe", _LAST), ("video", _SOURCE)):
        if port in wired:
            for key in names:
                opts.pop(key, None)
    selected = mode(ntype, opts, refs)
    if selected != "auto":
        opts["mode"] = selected
    for key in ("task", "mode", "seed", "generate_audio"):
        if is_blank(opts.get(key)):
            opts.pop(key, None)
    sound = yes_no(opts.get("generate_audio"))
    if sound is not None:
        opts["generate_audio"] = sound
    seed = opts.get("seed")
    if not isinstance(seed, str) or re.fullmatch(r"[+-]?[0-9]+", seed.strip()):
        value = _num(seed)
        if value is not None and value.is_integer():
            opts["seed"] = int(value)
    return opts


def check(ntype, opts, wired):
    """Validate the effective mode and any references that did not come through an input port."""
    selected, task = mode(ntype, opts), opts.get("task")
    expected = "extend" if selected == "video-extend" else "edit" if ntype == "vedit" else "generate"
    allowed = (("video-edit", "video-extend") if ntype == "vedit" else
               ("auto", "reference-to-video", "image-to-video" if ntype == "ivideo" else "text-to-video"))
    if ntype == "lipsync" or selected not in allowed or (not is_blank(task) and task != expected):
        raise NanoodleError("Choose a mode and task that match this step.", code="invalid-setting")
    seed = opts.get("seed", -1)
    if type(seed) is not int or not -1 <= seed <= 2147483647:
        raise NanoodleError("Choose a seed from -1 to 2147483647.", code="invalid-setting")
    if "generate_audio" in opts and not isinstance(opts["generate_audio"], bool):
        raise NanoodleError("Turn Generate sound on or off.", code="invalid-setting")
    if any(not is_blank(opts.get(key)) for key in (*_FIRST, *_SOURCE)):
        raise NanoodleError("Use a matching step for the source video or first frame.", code="unsupported-model-input")
    counts = []
    for (port, key, *_), limit in zip(_REFS, (9 if ntype == "ivideo" else 10, 3, 3)):
        items = opts.get(key, [])
        if (not isinstance(items, list) or len(items) > limit
                or any(not isinstance(v, str) or not v.strip() for v in items)):
            raise NanoodleError("Use up to %d entries in %s." % (limit, key), code="invalid-setting")
        counts.append(len(items) + sum(bool(port.fullmatch(p)) for p in wired))
    images, clips, sounds = counts
    last = "endframe" in wired or any(not is_blank(opts.get(key)) for key in _LAST)
    if last and (selected == "reference-to-video" or any(counts)):
        raise NanoodleError("This model takes an end frame or references, not both. Remove one of them.",
                            code="unsupported-model-input")
    if last and ntype != "ivideo":
        raise NanoodleError("Use a matching step for the source video or first frame.", code="unsupported-model-input")
    if selected == "reference-to-video" and ntype != "ivideo" and not any(counts):
        raise NanoodleError("Reference-to-video needs a reference image, video or sound.", code="missing-input")
    if selected in ("image-to-video", "text-to-video") and any(counts):
        raise NanoodleError("This mode does not take references. Pick reference-to-video or remove the references.",
                            code="unsupported-model-input")
    if ntype == "vedit" and (clips or (sounds and selected == "video-edit")):
        raise NanoodleError("This mode does not take those references.", code="unsupported-model-input")
    for _port, key, *_aliases in _REFS:
        for item in opts.get(key, []):
            _check_reference(item, key == "reference_audios")
    return images, clips, sounds


def _check_reference(url, audio):
    if isinstance(url, str):
        if not audio and holds_file(url):
            return
        address = web_address(url) if re.fullmatch(r"https://\S+", url, re.I) else None
        if address and not address.login and not is_local_link(url):
            return
    raise NanoodleError(AUDIO_LINK if audio else PICTURE_OR_CLIP, code="invalid-input")


def check_references(ports, value_at):
    """Check known references before a run and the actual media once the wires have values."""
    for port in ports:
        audio = REF_AUDIO_PORT_RE.fullmatch(port) is not None
        if audio or REF_PORT_RE.fullmatch(port) or REF_VIDEO_PORT_RE.fullmatch(port):
            value = value_at(port)
            for item in value if isinstance(value, list) else [value]:
                if item:
                    _check_reference(as_url(item), audio)


def check_links(wired, link):
    """An upload is allowed for a picture or video. Reference audio must already be hosted."""
    for port in wired:
        if REF_AUDIO_PORT_RE.fullmatch(port) and link(port) in ("file", "http", "drawn"):
            raise NanoodleError(AUDIO_LINK, code="invalid-input")
        if (REF_PORT_RE.fullmatch(port) or REF_VIDEO_PORT_RE.fullmatch(port)) and link(port) == "http":
            raise NanoodleError(PICTURE_OR_CLIP, code="invalid-input")


def _reference_seconds(opts, wired, length_at):
    """Apply the two-second floor to each clip, then round the total once. An unknown length can only
    be ignored when the other clips and the floor already guarantee the 30-second cap."""
    lengths = [length_at(p) for p in wired if REF_VIDEO_PORT_RE.fullmatch(p)]
    lengths.extend((held_seconds(url), True) for url in opts.get("reference_videos", []))
    least = sum(max(2, seconds or 0) if known else 2 for seconds, known in lengths)
    if least > 29:
        return 30
    if any(not seconds for seconds, _ in lengths):
        return None
    if any(not known for _, known in lengths):
        _guess("the length of the reference video is uncertain")
    return math.ceil(min(30, sum(max(2, seconds) for seconds, _ in lengths)))


def price(p, ntype, run, sent, length_at):
    """Price only the settings and references this job sends. No link is fetched for an estimate."""
    opts, wired = run.job_opts, run.ports
    selected = mode(ntype, opts)
    if ntype == "vedit" and "video" not in wired:
        return None
    try:
        images, clips, sounds = check(ntype, opts, wired)
    except NanoodleError:
        return None
    # One wire can bring an entire list of pictures. The first frame costs extra only as @image_1.
    images = max(images, run.counts["ref_images"])
    if ntype == "ivideo" and selected == "reference-to-video":
        images += 1
    if images > 10 or clips > 3 or sounds > 3:
        return None
    resolution = _first(sent.get("resolution"), opts.get("resolution"), p.get("default_resolution"))
    standard, edit = p.get("per_second_by_resolution"), p.get("video_edit_per_second_by_resolution")
    table = edit if selected == "video-edit" else standard
    rate = _num(_dict(table).get(resolution)) if isinstance(resolution, str) else None
    low, high = _num(p.get("minimum_duration")), _num(p.get("maximum_duration"))
    if rate is None or rate <= 0 or low is None or high is None or not 0 < low <= high:
        return None
    if selected == "video-edit":
        seconds, known = length_at("video")
        if not seconds:
            return None
        if not known:
            _guess("the length of the source video is uncertain")
        billed = max(low, min(high, math.ceil(seconds)))
    else:
        duration = _num(_first(sent.get("duration"), opts.get("duration"), p.get("default_duration")))
        if not duration or not duration.is_integer() or not low <= duration <= high:
            return None
        extra = (_num(p.get("video_extend_read_surcharge_seconds")) if selected == "video-extend"
                 else _reference_seconds(opts, wired, length_at))
        if extra is None or extra < 0:
            return None
        billed = duration + extra
    image_fee, audio_fee = _num(p.get("reference_image_usd")), _num(p.get("reference_audio_usd"))
    if (images and (image_fee is None or image_fee < 0)) or (sounds and (audio_fee is None or audio_fee < 0)):
        return None
    return rate * billed + images * (image_fee or 0) + sounds * (audio_fee or 0)
