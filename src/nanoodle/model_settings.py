"""The settings of paid steps that only some models take.

A step keeps them under one name (aspect, steps, fps, ...). The catalog row of its
model says whether the model takes them, under which key and with which values, as in
the editor. The steps send what is decided here and the estimate prices it, so the
two cannot differ.

Each function for a step returns (send, not_sent): the request keys, and every chosen
value that the model will not use as it is, for a warning. {"field", "value"} was left
out because nothing says that the model takes the setting. {"field", "value", "used"}
gave way to a value that the model offers. With "copy" the value stood in modelOpts and
gave way to the step's own; with "filled_in" nobody chose it. What a step saved for another
model than the one a wire names is taken out first (wired_model.py). With "opens" the value gave way to
what the next step can open, and "when" names the settings that it only counts beside (model3d_request.py).
"""

import math
import re
from collections import namedtuple
from decimal import ROUND_HALF_UP, Context, Decimal

from .catalog import supported
from .fields import (is_filled, is_scalar, is_true, is_word, json_text, number_of, round_half_up, tidy_number,
                     yes_no)
from .models import (AIR_MODEL_RE, ASPECT_RATIO_MODELS, AUDIO_FORMAT_MODELS, AUDIO_LANGUAGE_RE, CUSTOM_AIR_MODEL,
                     EXTRA_IMAGE_SIZES, FILLED_IN_LANGUAGES, SAMPLE_COUNT_MODELS, SOUND_EFFECT_RE,
                     TEMPERATURE_LOCKED_RE)
from .own_mask import OWN_MASK, lost_to_mask
from .source_shape import shape_of, sides_of, source_shape
from .steps import as_dict, model_of
from .unset import is_unset, js_number, js_parse_float, js_string, js_trim, js_truthy


def _clamp(n, low, high):
    return min(high, max(low, n))


def _rule_for(table, model):
    """The row of a table of (model pattern, rule), or None."""
    return next((rule for pattern, rule in table if pattern.match(model)), None)


# ---- values that a row offers ---------------------------------------------------

def range_of(entry):
    """(min, max) of a catalog entry that gives both, else None."""
    low, high = number_of(as_dict(entry).get("min")), number_of(as_dict(entry).get("max"))
    return (low, high) if low is not None and high is not None and low < high else None


def _far_apart(a, b):
    ratio = a / b if b else 0
    return abs(math.log(ratio)) if ratio > 0 else math.inf


def _unlike(shape, other):
    """How different two shapes are. The ratio counts four times as much as the pixels, which a bare ratio
    does not have."""
    pixels = _far_apart(shape[1], other[1]) if shape[1] and other[1] else 0
    return 4 * _far_apart(shape[0], other[0]) + pixels


def _first_number(text):
    m = re.search(r"-?[0-9]+(?:\.[0-9]+)?", text)
    return m and float(m[0])


def _closest(text, options):
    """The option closest in shape, else closest to the first number in the text, else the first one."""
    def nearest(measure, distance):
        want = measure(text)
        best, least = None, math.inf
        for option in options if want is not None else ():
            own = measure(option)
            far = math.inf if own is None else distance(want, own)
            if far < least:
                best, least = option, far
        return best
    return nearest(shape_of, _unlike) or nearest(_first_number, lambda a, b: abs(a - b)) or options[0]


def _is_same(value, other):
    """The same text, or the same number ("3.0" is 3)?"""
    n = number_of(value)
    return js_trim(js_string(value)) == js_trim(js_string(other)) or (n is not None and n == number_of(other))


def from_list(value, options, default):
    """What goes out for a chosen value: itself when it is in the list, else the default. When that is
    "auto", pixels of a listed shape keep their shape (older pictures were saved with pixels)."""
    text = js_trim(js_string(value))
    listed = next((option for option in options if _is_same(text, option)), None)
    if listed is not None:
        return listed if isinstance(value, str) else value
    if default == "auto" and re.match(r"[0-9]+\s*[xX×*]", text):
        ratio = (shape_of(text) or (None,))[0]
        same = next((o for o in options if ":" in o and (shape_of(o) or (None,))[0] == ratio), None)
        if same:
            return same
    return default if default in options else _closest(text, options)


# More steps than this in a range are too many for a list of choices: the value is a number then.
_LIST_STEPS = 120


def choices_of(param, size=None):
    """The choices that a video parameter lists, in options or else in enum, as (value, label). Some are only
    there for some sizes."""
    param, listed = as_dict(param), []
    for option in next((v for v in (param.get("options"), param.get("enum")) if isinstance(v, list) and v), ()):
        entry = as_dict(option)
        sizes, label = as_dict(entry.get("showWhen")).get("size"), entry.get("label")
        value = entry.get("value") if isinstance(option, (dict, list)) else option
        if value is not None and value != "" and (not isinstance(sizes, list) or size in sizes):
            listed.append((js_string(value), js_string(value if label is None else label)))
    return listed


def _list_of(param, size=None):
    return [value for value, _label in choices_of(param, size)]


def _step_of(param):
    step = number_of(param.get("step"))
    return step if step is not None and step > 0 else 1


def range_values(param):
    """Every value of a range that is short enough for a list, else []."""
    param = as_dict(param)
    low, high, step = number_of(param.get("min")), number_of(param.get("max")), _step_of(param)
    if low is None or high is None or high < low or (high - low) / step > _LIST_STEPS:
        return []
    values = []
    while low + len(values) * step <= high + 1e-9:
        values.append(js_string(round_half_up((low + len(values) * step) * 1000) / 1000))
    return values


def _choice_of(param, size):
    """How a video parameter of the catalog is chosen: (default, fit), fit(value) being what goes out
    for a chosen value."""
    param, listed = as_dict(param), _list_of(param, size)
    default, limits = param.get("default"), range_of(param)
    if not listed and not limits:
        return default, lambda value: value
    listed = listed or range_values(param)
    if not listed:
        (low, high), step = limits, _step_of(param)
        decimals = Decimal(1).scaleb(-len(js_string(step).partition(".")[2]))

        def on_step(n):
            n = _clamp(low + round_half_up((_clamp(n, low, high) - low) / step) * step, low, high)
            # As JavaScript's toFixed: a half goes away from zero, and round() would take the even digit.
            return tidy_number(float(Decimal(n).quantize(decimals, ROUND_HALF_UP, Context(prec=400))))

        start = number_of(default)
        fallback = on_step(low if start is None else start)

        def fit(value):
            n = js_parse_float(value)
            return on_step(n) if math.isfinite(n) else fallback
        return None if default is None else fallback, fit
    default = None if default is None else js_string(default)
    return default, lambda value: from_list(value, listed, default)


def _overruled(copies, send):
    """The entries of not_sent for values in modelOpts that give way to what the step itself sends."""
    return [{"field": key, "value": copies[key], "used": used, "copy": True} for key, used in send.items()
            if not is_unset(copies.get(key)) and not _is_same(copies[key], used)]


# ---- chat -----------------------------------------------------------------------

def temperature_limits(node, row):
    """The range shared by automatic routes, if the final Text model declares one."""
    if node.type != "llm" or TEMPERATURE_LOCKED_RE.search(model_of(node)):
        return None
    sampling = as_dict(as_dict(row).get("sampling_parameters"))
    names = sampling.get("supported_parameters")
    if (sampling.get("status") != "declared" or sampling.get("scope") != "automatic_routes"
            or not isinstance(names, list) or not all(isinstance(name, str) for name in names)
            or "temperature" not in names):
        return None
    limits = as_dict(as_dict(sampling.get("constraints")).get("temperature"))
    if "minimum" not in limits and "maximum" not in limits:
        return None
    low, high = limits.get("minimum", 0), limits.get("maximum", 2)
    # Saved fields accept numeric text. The catalog must give actual JSON numbers on both ends it supplies.
    if type(low) in (int, float) and type(high) in (int, float) and 0 <= low <= high <= 2:
        return tidy_number(low), tidy_number(high)
    return None


def chat_effort(node, row):
    """For an llm step. A blank effort is left to the provider, and thinking is never switched off for want of the
    chosen effort."""
    saved, row = node.fields.get("reasoningEffort"), as_dict(row)
    value = js_trim(js_string(saved)) if saved is not None and is_scalar(saved) else ""
    denied = js_truthy(row.get("capabilities")) and not js_truthy(as_dict(row["capabilities"]).get("reasoning"))
    if value in ("", "default") or denied:
        return {}, []
    listed = row.get("reasoning_efforts")
    efforts = [js_string(e) for e in listed] if isinstance(listed, list) and listed else [value]
    instead = next((effort for effort in (as_dict(row.get("reasoning")).get("default_effort"), "medium")
                    if effort in efforts), None if efforts[0] == "none" else efforts[0])
    used = next((effort for effort in efforts if _is_same(value, effort)), instead)
    return ({} if used is None else {"reasoning_effort": used},
            [] if used == value else [{"field": "reasoningEffort", "value": value, "used": used}])


def chat_settings(node, row):
    """Fit the saved temperature or default after any setting wire has supplied its own fitted value."""
    send, not_sent = chat_effort(node, row)
    limits = temperature_limits(node, row)
    if limits:
        saved = number_of(node.fields.get("temperature"))
        used = _clamp(0.8 if saved is None else saved, *limits)
        send["temperature"] = used
        if saved is not None and saved != used:
            not_sent.append({"field": "temperature", "value": saved, "used": used})
    return send, not_sent


# ---- pictures -------------------------------------------------------------------

def _texts(values):
    return [v for v in values if isinstance(v, str) and not is_unset(v)] if isinstance(values, list) else []


def _own_mask_of(node):
    return OWN_MASK.get(model_of(node)) if node.type == "inpaint" else None


def image_lists(node, params):
    """What a picture model lists: its sizes, and the shapes it takes as aspect_ratio beside them, or None.
    A list that only repeats the sizes is none: then the size carries the shape."""
    if _own_mask_of(node):
        return ["auto"], None
    sizes, shapes = _texts(params.get("resolutions")), _texts(params.get("aspect_ratio"))
    beside = shapes if len(shapes) > 1 and any(shape not in sizes for shape in shapes) else None
    return [*sizes, *EXTRA_IMAGE_SIZES.get(model_of(node), ())] if sizes else sizes, beside


def shape_field(node, row):
    """The field of a picture step that holds the shape for the model of this row."""
    return "aspect" if image_lists(node, as_dict(supported(row)))[1] else "size"


def _as_chosen(value):
    return value


def _within(entry, read=_as_chosen):
    limits = range_of(entry)
    return limits and (lambda n: read(_clamp(n, *limits)))


def _is_air_model(node):
    """Is the model named by an AIR, on the step or in the catalog?"""
    model = model_of(node)
    return model == CUSTOM_AIR_MODEL or bool(AIR_MODEL_RE.match(model))


# Field, its key (in the row and in the request), how a value is read, and what goes out for it when
# the row lists it.
_IMAGE_KNOBS = (
    ("negativePrompt", "negative_prompt", lambda v: None if v is None else js_trim(js_string(v)) or None,
     lambda d: d is True and _as_chosen),
    ("steps", "num_inference_steps", number_of, lambda d: _within(d, round_half_up)),
    ("guidance", "guidance_scale", number_of, _within),
    ("promptExpansion", "enable_prompt_expansion", yes_no,
     lambda d: (d is True or isinstance(d, (dict, list))) and _as_chosen),
)


def image_settings(node, row, taken=None, source=None):
    """For a picture step, as (send, not_sent, open). A size always goes out. ``taken`` are the keys that
    already go out: modelOpts, LoRA and AIR parameters. ``open`` is None, or for an edit with matchSource
    (key, values): what can go out for that key once the (width, height) of its first picture is known and
    given as ``source``."""
    fields, params, send, not_sent = node.fields, supported(row), {}, []
    taken = taken or {}
    sizes, shapes = image_lists(node, as_dict(params))
    size = fields.get("size")
    if is_unset(size):
        send["size"] = "1024x1024" if not sizes or "1024x1024" in sizes else sizes[0]
    else:
        send["size"] = from_list(size, sizes, sizes[0]) if sizes else size
        if not _is_same(size, send["size"]):
            not_sent.append({"field": "size", "value": size, "used": send["size"]})

    aspect, copy, mask = fields.get("aspect"), taken.get("aspect_ratio"), _own_mask_of(node)
    if not is_unset(aspect) or is_unset(copy):
        own = ASPECT_RATIO_MODELS.get(model_of(node)) if params is None else None
        if shapes:
            # Older graphs keep their shape among the settings.
            default = copy if copy in shapes else shapes[0]
            used = send["aspect_ratio"] = default if is_unset(aspect) else from_list(js_string(aspect), shapes, default)
            if not is_unset(aspect) and not _is_same(aspect, used):
                not_sent.append({"field": "aspect", "value": aspect, "used": used})
        elif own:
            send["aspect_ratio"] = own if is_unset(aspect) else js_string(aspect)
        elif params is None and not mask and not is_unset(aspect) and is_unset(copy):
            not_sent.append({"field": "aspect", "value": aspect})

    choice = None
    if fields.get("matchSource") is True and node.type != "image":
        if params is None and not mask:
            not_sent.append({"field": "matchSource", "value": True})
        field, key, listed = ("aspect", "aspect_ratio", shapes) if shapes else ("size", "size", sizes)
        chosen = taken.get(key) if send.get(key) is None else send[key]
        matched, values = source_shape(listed, chosen, source)
        if matched:
            send[key] = matched
            not_sent = [entry for entry in not_sent if entry["field"] != field]
        elif values:
            choice = key, values
    not_sent.extend(_overruled(taken, send))
    if mask:
        not_sent.extend(lost_to_mask(mask, taken if is_unset(aspect) else {**taken, "aspect_ratio": aspect}))

    for field, key, read, offer in _IMAGE_KNOBS:
        value = read(fields.get(field))
        if value is None or key in taken:
            continue
        if params is None:
            # An AIR model of the FLUX family has no use for a negative prompt (lora.air_params).
            if field != "negativePrompt" or not _is_air_model(node):
                not_sent.append({"field": field, "value": value})
            continue
        fit = offer(params.get(key))
        if fit:
            send[key] = fit(value)
            if send[key] != value:
                not_sent.append({"field": field, "value": value, "used": send[key]})
    return send, not_sent, choice


# ---- video ----------------------------------------------------------------------

# Field and the keys that catalogs use for it.
_VIDEO_KEYS = (
    ("resolution", ("resolution",)),
    ("aspect", ("aspect_ratio", "orientation", "resolution_ratio")),
    ("duration", ("duration", "seconds")),
    ("fps", ("fps", "frames_per_second")),
)


_VIDEO_SHAPES = {"landscape": "16:9", "portrait": "9:16", "square": "1:1"}
FABRIC = "veed-fabric-1.0"


def fabric_version(node, row, copies):
    """The selected Fabric price row. None means no version table, {} an unknown version."""
    if node.type != "lipsync" or model_of(node) != FABRIC:
        return None
    pricing = as_dict(as_dict(row).get("pricing"))
    versions = as_dict(pricing.get("versions"))
    if not versions:
        return None
    params = as_dict(as_dict(supported(row)).get("parameters"))
    default = pricing.get("default_version") or as_dict(params.get("version")).get("default") or "1.0"
    version = copies.get("version", default)
    return as_dict(versions.get(version)) if isinstance(version, str) else {}


def _size_parts(text):
    """(tier, shape, area) of "1080p_9:16", "720*1280" or "portrait". The area is 0 where no pixels are named."""
    tier, rest = re.fullmatch(r"([0-9]+p|)_?(.*)", js_trim(text), re.S).groups()
    width, height, bare = sides_of(_VIDEO_SHAPES.get(rest.lower(), rest)) or (0, 1, True)
    return tier, width / height, 0 if bare else width * height


def _size_in_shape(value, sizes, default):
    """The listed size with the shape of ``value``, a size or an aspect, that is otherwise as large as the default."""
    (_tier, shape, _area), (tier, _shape, area) = _size_parts(value), _size_parts(default)
    return shape and next((size for size in sizes if _size_parts(size) == (tier, shape, area)), None)


def video_settings(node, row, copies=None):
    """For a video step: tvideo, ivideo, vedit or lipsync. ``copies`` are its modelOpts, with the job that
    its wires ask for (video_reference.py)."""
    fields, listed, send, not_sent = node.fields, supported(row), {}, []
    copies = as_dict(fields.get("modelOpts")) if copies is None else copies
    params = as_dict(as_dict(listed).get("parameters"))
    # Text→Video and Image→Video always have a length, and an aspect when no row says anything. Those go
    # out unlisted too.
    makes_clip = node.type in ("tvideo", "ivideo")
    # One list of sizes can hold the shape, and the resolution too: "720*1280", "720p_9:16". It takes the
    # place of an aspect.
    sizes = _list_of(params.get("size"))
    if sizes:
        field = "aspect" if is_unset(fields.get("size")) else "size"
        value, default = fields.get(field), as_dict(params["size"]).get("default")
        default = js_string(sizes[0] if default is None else default)
        if not is_unset(value):
            same = (next((size for size in sizes if _is_same(value, size)), None)
                    or _size_in_shape(js_string(value), sizes, default))
            send["size"] = same or default
            if not (_is_same(value, send["size"]) if field == "size" else same):
                not_sent.append({"field": field, "value": value, "used": send["size"]})
        elif is_unset(copies.get("size")):
            send["size"] = default
    elif listed is None and not is_unset(fields.get("size")) and "size" not in copies:
        not_sent.append({"field": "size", "value": fields["size"]})
    for field, keys in _VIDEO_KEYS:
        value, always = fields.get(field), field in ("aspect", "duration")
        key = next((key for key in keys if js_truthy(params.get(key))), None)
        param = params[key] if key else None
        if key == "resolution" and (version := fabric_version(node, row, copies)):
            # Fabric's shared selector lists both versions. Only its default changes with the version.
            if version.get("default_resolution"):
                param = dict(as_dict(param), default=version["default_resolution"])
        default, fit = _choice_of(param, send.get("size", copies.get("size"))) if key else (None, None)
        if is_unset(value):
            if not is_unset(default) and (always or is_unset(copies.get(key))):
                send[key] = default
        elif key:
            used = send[key] = fit(value)
            if not _is_same(value, used):
                not_sent.append({"field": field, "value": value, "used": used})
        elif makes_clip and (field == "duration" or (field == "aspect" and listed is None)):
            send[keys[0]] = value
        elif listed is None and not any(k in copies for k in keys):
            not_sent.append({"field": field, "value": value})
    samples = samples_of(node, row)
    if samples.count is not None:
        send[samples.key] = samples.count
    elif samples.default is not None and is_unset(copies.get(samples.key)):
        send[samples.key] = samples.default
    if samples.warning and (samples.count is not None or samples.key not in copies):
        not_sent.append(samples.warning)
    not_sent.extend(_overruled(copies, send))
    return send, not_sent


# ---- video and music ------------------------------------------------------------

# How many samples a step asks for, each of which is billed: the request key, the number (None when it
# asks for none), the model's default, and an entry for not_sent.
Samples = namedtuple("Samples", "key count default warning", defaults=(None, None, None))


def sample_rule(node, row):
    """How the number of samples is set: {key, min, max, default}, None when the model has none, {}
    when nothing says."""
    row = as_dict(row)
    if not js_truthy(row.get("supported_parameters")) and not js_truthy(row.get("pricing")):
        return _rule_for(SAMPLE_COUNT_MODELS, model_of(node)) or {}
    pricing = as_dict(row.get("pricing"))
    key = pricing.get("multiplier_parameter")
    if not isinstance(key, str) or not key:
        return None
    entry = as_dict(as_dict(as_dict(row.get("supported_parameters")).get("parameters")).get(key))

    def stated(name):
        value = pricing.get("multiplier_" + name)
        return number_of(entry.get(name) if value is None else value)
    low, high = stated("min"), stated("max")
    low = 1 if low is None else max(1, low)
    return {"key": key, "min": low, "max": math.inf if high is None else max(low, high), "default": stated("default")}


def samples_of(node, row):
    rule = sample_rule(node, row)
    key, default = (rule or {}).get("key", "num_samples"), (rule or {}).get("default")
    asked = node.fields.get(key)
    asked = None if is_unset(asked) else number_of(asked)
    if asked is None or rule is None:
        return Samples(key, default=default)
    if not rule:
        return Samples(key, warning={"field": key, "value": asked})
    count = _clamp(round_half_up(asked), rule["min"], rule["max"])
    return Samples(key, count, default, None if count == asked else {"field": key, "value": asked, "used": count})


# ---- music, speech and remix ----------------------------------------------------

def word_list(values):
    return values if isinstance(values, list) and values and all(isinstance(v, str) for v in values) else None


def catalog_format(params, *, speech=False):
    """The file types a catalog row lists, and the request key they go out under."""
    upload = as_dict(params.get("upload_audio_format"))
    options = upload.get("options") if isinstance(upload.get("options"), list) else ()
    options = [o.get("value") if isinstance(o, dict) else o for o in options]
    values = [v for v in options if v and isinstance(v, str)]
    if values:
        default = upload.get("default")
        return {"key": "upload_audio_format", "values": values,
                "default": default if default in values else values[0]}
    # Yue2 lists the file type as output_format and ignores the usual response_format, so a wav or
    # flac choice came back as mp3.
    listed = as_dict(params.get("output_format"))
    values, default = word_list(listed.get("values")), listed.get("default")
    if values:
        return {"key": "output_format", "values": values, "default": "mp3" if default is None else default}
    if speech:
        listed = as_dict(params.get("response_format"))
        values, default = word_list(listed.get("values")), listed.get("default")
        if values and all(js_trim(v) for v in values):
            return {"key": "response_format", "values": values, "default": default if default in values else None}
    return None


def speech_speed(params):
    """The speed range and default, only for a complete pair of positive numbers."""
    speed = as_dict(params.get("speed"))
    limits = range_of(speed)
    if not limits or limits[0] <= 0:
        return None
    low, high = limits
    default = number_of(speed.get("default"))
    return low, high, default if default is not None and low <= default <= high else 1


def track_modes(row):
    """What a remix model can do with a track. "text" is not among it: that writes a new song from the prompt."""
    modes = as_dict(supported(row)).get("music_mode")
    return [mode for mode in modes if mode != "text"] if isinstance(modes, list) else []


def audio_settings(node, row):
    """For a Music, Speech or Remix step, without its advanced parameters (audio_nodes.audio_params).

    A row without supported_parameters says nothing. The entries of not_sent also have the request
    "key" where it differs from the field.
    """
    fields, model, params, send, not_sent = node.fields, model_of(node), supported(row), {}, []
    row, known = as_dict(row), as_dict(params)
    unlisted = params is None
    has_range = unlisted or None not in (known.get("min_duration"), known.get("max_duration"))
    billed_by_second = unlisted or js_number(as_dict(row.get("pricing")).get("per_second")) > 0
    voices = known.get("voices")
    file_type = _rule_for(AUDIO_FORMAT_MODELS, model) if unlisted else catalog_format(params, speech=node.type == "tts")

    def put_text(field):
        if is_filled(fields.get(field)):
            send[field] = fields[field]

    def put_listed(field, key, values, default, is_default):
        """One of a list. What the model does without the key is not sent, and a value that is not in
        the list is left out."""
        chosen = fields[field]
        listed = next((v for v in values if _is_same(chosen, v)), None)
        if listed is None and not is_default(chosen):
            not_sent.append({"field": field, "key": key, "value": chosen, "used": default or None})
        elif listed is not None and listed != default:
            send[key] = listed

    def put_duration():
        # A zero or false length (is_unset) is no length: left out, as the estimate prices it.
        # One outside the model's range goes out as the nearest end of it.
        asked = None if is_unset(fields.get("duration")) else number_of(fields["duration"])
        if asked is None:
            return
        low, high = number_of(known.get("min_duration")), number_of(known.get("max_duration"))
        used = send["duration"] = _clamp(asked, -math.inf if low is None else low, math.inf if high is None else high)
        if used != asked:
            not_sent.append({"field": "duration", "value": asked, "used": used})

    def put_format():
        chosen = fields.get("response_format")
        if not is_filled(chosen):
            return
        if file_type:
            put_listed("response_format", is_default=lambda value: value == "mp3", **file_type)
        elif chosen != "mp3":
            send["response_format"] = chosen

    # Until December 2026 the editor filled in the first language of the list where the row names no
    # default, or says that the model detects the language by itself: "ar" for HeyGen. Nobody chose that
    # one, and an English text must not be read as Arabic. So it goes out only when it was picked: the
    # editor saves a picked language as languagePicked too, and a wire or a setting counts.
    def put_language():
        chosen = js_trim(fields["language"]) if isinstance(fields.get("language"), str) else ""
        listed = as_dict(known.get("language"))
        values, default = word_list(listed.get("values")), listed.get("default")
        if not chosen or (not unlisted and not values) or chosen == default:
            return
        if values:
            filled_in = values[0] if default is None or listed.get("autodetect_when_omitted") is True else None
        else:
            filled_in = _rule_for(FILLED_IN_LANGUAGES, model)
        mark = fields.get("languagePicked")
        picked = chosen != filled_in or (mark is not None and js_trim(js_string(mark)) == chosen)
        if is_word(chosen, "auto") and (not values or not picked):
            return
        if not picked:
            not_sent.append({"field": "language", "value": chosen, "filled_in": True})
        elif values:
            put_listed("language", "language", values, default, lambda value: is_word(value, "auto"))
        elif AUDIO_LANGUAGE_RE.search(model):
            send["language"] = chosen
        else:
            not_sent.append({"field": "language", "value": chosen})

    # What a Remix step does with its track. audio_params adds the mode of a step that has none.
    def put_track_work():
        modes = track_modes(row)
        mode = js_trim(js_string(fields["music_mode"])) if is_filled(fields.get("music_mode")) else ""
        if mode in modes:
            send["music_mode"] = mode
        elif mode and (modes or unlisted):
            not_sent.append({"field": "music_mode", "value": mode, **({"used": modes[0]} if modes else {})})
        for field in ("strength", "repainting_start", "repainting_end"):
            asked, limits = number_of(fields.get(field)), known.get(field)
            if asked is None or not (limits or unlisted):
                continue
            if limits:
                low, high = (number_of(as_dict(limits).get(end)) for end in ("min", "max"))
                send[field] = _clamp(asked, -math.inf if low is None else low, math.inf if high is None else high)
            if send.get(field) != asked:
                not_sent.append({"field": field, "value": asked, **({"used": send[field]} if limits else {})})

    if node.type == "music":
        # Nothing is sung in a sound effect.
        name = row.get("name")
        if not SOUND_EFFECT_RE.search("%s %s" % (model, "" if name is None else js_string(name))):
            put_text("lyrics")
            if is_true(fields.get("instrumental")):
                send["instrumental"] = True
        if has_range:
            put_duration()
        samples = samples_of(node, row)
        if samples.count is not None and samples.count != samples.default:
            send[samples.key] = samples.count
        if samples.warning:
            not_sent.append(samples.warning)
        put_text("negative_prompt")
        seed = number_of(fields.get("seed"))
        if seed is not None:
            send["seed"] = seed
        put_format()
    elif node.type == "tts":
        if unlisted or (isinstance(voices, list) and voices):
            put_text("voice")
        put_language()
        speed = number_of(fields.get("speed"))
        if speed is not None:
            limits = speech_speed(known)
            used = _clamp(speed, *limits[:2]) if limits else speed
            if used != speed:
                not_sent.append({"field": "speed", "value": speed, "used": used})
            if used != (limits[2] if limits else 1):
                send["speed"] = used
        put_text("instructions")
        put_format()
    elif node.type == "remix":
        put_text("lyrics")
        if has_range and billed_by_second:
            put_duration()
        # A cover model whose catalog row lists no formats must not receive a stale response_format.
        if unlisted or file_type:
            put_format()
        put_track_work()
    return send, not_sent


# ---- the warning ----------------------------------------------------------------

def nothing_says(entry):
    """Was the setting dropped only because no list says that the model takes it?"""
    return "used" not in entry and not (entry.get("filled_in") or entry.get("opens") or entry.get("when"))


def not_sent_message(entry, model):
    """The warning for one entry of not_sent. A "used" that is None is the model's own default, which
    the catalog does not name."""
    def quoted(value):
        return json_text(js_string(value))
    field, used, shown = entry["field"], entry.get("used"), quoted(js_string(entry["value"])[:60])
    # A step has no field that sends a language against the list.
    by_hand = (' To ask for it all the same, put {"language": %s} into extraJson.' % quoted(entry["value"])
               if field == "language" else "")
    if entry.get("filled_in"):
        return "%s %s was not sent, because the editor used to fill it in by itself. %s detects the language.%s" % (
            field, shown, model, by_hand)
    if entry.get("opens"):
        return "%s %s was not sent, because the next step opens only %s. Remove its wire to get %s." % (
            field, shown, entry["opens"], shown)
    if entry.get("when"):
        beside = " and ".join("%s %s" % (key, " or ".join(map(js_string, values if isinstance(values, list) else [values])))
                              for key, values in entry["when"].items())
        return "%s was not sent, because %s takes it only with %s. Set that too, or clear %s." % (
            field, model, beside, field)
    if nothing_says(entry):
        return ("%s was not sent, because nothing says that %s takes it. "
                "Pass a model catalog that has this model with --catalog.%s" % (field, model, by_hand))
    if entry.get("copy"):
        return "%s %s in modelOpts gave way to %s, the step's own value. Remove it there, or change the step." % (
            field, shown, quoted(used))
    return "%s %s is not offered by %s, so %s is used. Change or clear the setting.%s" % (
        field, shown, model, "its default" if used is None else quoted(used), by_hand)
