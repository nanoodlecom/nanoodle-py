"""What a step can take on a wire into a setting: the choices and ranges of the controls that the editor shows for
its model, read from the catalog row. wired_settings.py fits the text of a wire to them.
"""

import math
import re
from collections import namedtuple

from .catalog import MODEL_KINDS, catalog_item, supported
from .fields import number_of
from .graph import Node
from .model_settings import (catalog_format, choices_of, image_lists, image_settings, range_of, range_values,
                             sample_rule, track_modes, video_settings, word_list)
from .models import SOUND_EFFECT_RE, TEMPERATURE_LOCKED_RE
from .price_tables import video_lora_on
from .source_shape import source_shape
from .steps import as_dict, model_of
from .unset import _JS_SPACE, js_number, js_string, js_truthy
from .video_reference import Entry, show_when_ok, video_entry, video_job
from .wired_model import row_options

# The sizes offered for a picture model that lists none. Such a model gets any other size as well.
_PICTURE_SIZES = (("1024x1024", "square"), ("1024x1536", "portrait"), ("1536x1024", "landscape"), ("auto", "auto"))
# The same for a Text to video or Image to video model with a shape or a length that its row does not describe.
_CLIP_SHAPES, _CLIP_LENGTHS = ("16:9", "9:16", "1:1"), ("5", "10")
_SOUND_TYPES = ("mp3", "opus", "aac", "flac", "wav", "pcm")
# More samples than this are no list of choices.
_MOST_SAMPLES = 16

# One setting. ``options`` are the choices as (value, label), None for a number from ``low`` to ``high``, where
# ``whole`` is one without decimals and ``time`` a length. ``percent``: "30%" is the number 30. ``onoff`` is a switch.
# ``saved`` is what goes out for the value in the fields.
# ``match``: an edit can take the shape of its picture, "" or the choice that says so. ``free``: any text will do,
# ``own(text)``: this one will. ``locked``: the model leaves no choice.
Setting = namedtuple("Setting", "port label options low high time whole percent onoff saved match free own locked",
                     defaults=(None, None, None, False, False, False, False, None, None, False, None, False))


def _list(values):
    return [(value, value) for value in map(js_string, values)]


def _up_to(low, high):
    return _list(int(low) + i for i in range(int(high - low) + 1))


def _is_one_word(text):
    return not re.search("[%s]" % re.escape(_JS_SPACE), text)


def _picture_params(row):
    """The options that a picture model declares, in the form of a video entry."""
    params = {}
    for key, option in row_options(row).items():
        param = {"label": (key[0].upper() + key[1:]).replace("_", " "), "default": option.get("default"),
                 "hidden": option.get("hidden")}
        if "only" in option:
            param["showWhen"] = dict([option["only"]])
        if option.get("values"):
            param.update(type="select", options=[{"value": value} for value in option["values"]])
        elif option.get("min") is not None:
            param.update(type="integer" if option["int"] else "number", min=option["min"], max=option["max"])
        elif option.get("onoff"):
            param["type"] = "boolean"
        params[key] = param
    return params


def _picture_settings(node, row, _entry):
    params = as_dict(supported(row))
    sizes, shapes = image_lists(node, params)
    send = image_settings(node, row, as_dict(node.fields.get("modelOpts")))[0]
    out = [Setting("size", "size", _list(sizes) if sizes else _PICTURE_SIZES, free=not sizes, saved=send.get("size"))]
    if shapes:
        out.append(Setting("aspect", "aspect", _list(shapes), saved=send.get("aspect_ratio")))
    if node.type != "image":
        value, left_open = source_shape(shapes or sizes, None) if sizes else (None, None)
        if value or left_open:
            out[-1] = out[-1]._replace(match=value or "")
    fixed, most = number_of(params.get("fixed_image_count")), number_of(params.get("max_output_images"))
    converts = node.type != "image" and as_dict(node.fields.get("modelOpts")).get("vector_operation") == "convert"
    if fixed and fixed > 1:
        out.append(Setting("variations", "variations", _up_to(fixed, fixed), locked=True))
    elif most and most > 1 and not converts:
        out.append(Setting("variations", "variations", _up_to(1, most)))
    out.append(Setting("seed", "Seed", whole=True))
    return out


def _clip_length(param, size):
    """The lengths that a video model offers."""
    options = choices_of(param, size)
    limits = range_of(param)
    if not options:
        values = range_values(param) or ([] if limits else _CLIP_LENGTHS)
        options = [(value, value + " sec") for value in values]
    return {"options": options} if options else {"low": limits[0], "high": limits[1]}


def _clip_settings(node, row, entry):
    params, send, out = entry.params, video_settings(node, row)[0], []

    def add(port, key, options=None, **takes):
        out.append(Setting(port, port, options, saved=send.get(key), **takes))
    # A resolution that says it is for LoRAs does nothing without one.
    label = as_dict(params.get("resolution")).get("label")
    for_lora = (node.type != "vedit" and re.search(r"\blora\b", label if isinstance(label, str) else "", re.I | re.A)
                and not video_lora_on(node.fields))
    resolutions = [] if for_lora else choices_of(params.get("resolution"))
    if resolutions:
        add("resolution", "resolution", resolutions)
    shape_key = next((key for key in ("aspect_ratio", "orientation", "resolution_ratio") if js_truthy(params.get(key))),
                     None)
    shapes = choices_of(params.get(shape_key))
    if shapes or (shape_key and node.type in ("tvideo", "ivideo")):
        add("aspect", shape_key, shapes or _list(_CLIP_SHAPES))
    sizes = choices_of(params.get("size"))
    if sizes:
        add("size", "size", sizes)
    length_key = "duration" if js_truthy(params.get("duration")) else "seconds"
    if js_truthy(params.get(length_key)):
        size = send.get("size", as_dict(node.fields.get("modelOpts")).get("size"))
        add("duration", length_key, time=True, **_clip_length(params[length_key], size))
    rule = sample_rule(node, row)
    if rule and rule["max"] - rule["min"] <= _MOST_SAMPLES:
        out.append(Setting(rule["key"], "samples", _up_to(rule["min"], rule["max"])))
    rate_key = "fps" if js_truthy(params.get("fps")) else "frames_per_second"
    rates = choices_of(params.get(rate_key))
    if rates:
        add("fps", rate_key, rates)
    return out


def _languages(spoken):
    """The languages of a speech model as (value, label), its default among them."""
    values, default = word_list(spoken.get("values")), spoken.get("default")
    default = js_string(default) if default is not None else next((v for v in values if v.lower() == "auto"), "")
    return [(value, value or "Auto") for value in (values if default in values else [default, *values])]


def _sound_settings(node, row, catalog):
    params, out = as_dict(supported(row)), []

    def add(port, label, options=None, **takes):
        out.append(Setting(port, label, options, **takes))

    def add_range(port, label, limits, **takes):
        add(port, label, low=as_dict(limits).get("min"), high=as_dict(limits).get("max"), **takes)

    def is_own_voice(voice):
        """A voice that no model lists can be one of your own. Its id has no spaces."""
        listed = (as_dict(supported(as_dict(other))).get("voices") for other in catalog["audio"])
        return _is_one_word(voice) and not any(voice in names for names in listed if isinstance(names, (list, str)))
    if node.type == "transcribe":
        languages = word_list(params.get("supported_languages")) or []
        add("language", "language", _list(dict.fromkeys(["auto", *languages])),
            own=lambda word: not languages and _is_one_word(word))
        return out
    length = {"min": params.get("min_duration"), "max": params.get("max_duration")}
    has_length = None not in length.values()
    file_type = catalog_format(params)
    types = _list(file_type["values"] if file_type else _SOUND_TYPES)
    if node.type == "music":
        if has_length:
            add_range("duration", "Duration (sec)", length, time=True)
        rule = sample_rule(node, row) or {}
        most = rule["max"] if math.isfinite(rule.get("max", math.inf)) else rule.get("default")
        if rule.get("default") is not None and most - rule["min"] <= _MOST_SAMPLES:
            add(rule["key"], "Samples", _up_to(rule["min"], most))
        add("seed", "Seed", whole=True)
        add("response_format", "Format", types)
        if not SOUND_EFFECT_RE.search("%s %s" % (model_of(node), row.get("name") or "")):
            add("instrumental", "Instrumental (no vocals)", onoff=True)
    elif node.type == "tts":
        if word_list(params.get("voices")):
            add("voice", "Voice", _list(params["voices"]), own=is_own_voice)
        spoken = as_dict(params.get("language"))
        if word_list(spoken.get("values")):
            add("language", "Language", _languages(spoken))
        add("speed", "Speed", low=0.25, high=2)
        add("response_format", "Format", types)
    elif node.type == "remix":
        if has_length and js_number(as_dict(row.get("pricing")).get("per_second")) > 0:
            add_range("duration", "Duration (sec)", length, time=True)
        if file_type:
            add("response_format", "Format", types)
        if track_modes(row):
            add("music_mode", "What to do with the track", _list(track_modes(row)))
        for port, label, time in (("strength", "Strength", False),
                                  ("repainting_start", "Repaint or extend from (sec)", True),
                                  ("repainting_end", "Repaint or extend to (sec)", True)):
            if js_truthy(params.get(port)):
                add_range(port, label, params[port], time=time)
    return out


def _chat_settings(model, row):
    """A chat model has these with or without a list that knows it."""
    can = as_dict(row).get("capabilities")
    out = [] if TEMPERATURE_LOCKED_RE.search(model) else [Setting("temperature", "temperature", low=0, high=2)]
    if not js_truthy(can) or js_truthy(as_dict(can).get("reasoning")):
        out.append(Setting("showThinking", "show thinking", onoff=True))
    return out


_PIECE = [Setting("start", "start (sec)", low=0, time=True), Setting("length", "length (sec)", low=0, time=True)]
_SIDES = [Setting("width", "width (px)", low=1, whole=True), Setting("height", "height (px)", low=1, whole=True)]
_SPOT = [Setting("x", "Left to right (%)", low=0, high=100, percent=True),
         Setting("y", "Top to bottom (%)", low=0, high=100, percent=True)]
_PLACED = [Setting("scale", "Size (%)", low=1, high=400, percent=True), *_SPOT, Setting("start", "Start (s)", low=0, time=True)]
# Of the steps without a model. The others cut a piece.
_LOCAL = {"resize": _SIDES, "overlayvideo": _PLACED, "lettering": _SPOT, "vlettering": _SPOT}


class SettingKit(object):
    """The settings of a step with its model. ``entry`` has its options and their defaults (video_reference.Entry),
    None for a step without ports for them. ``job_key`` is the option that follows from what is wired in."""

    def __init__(self, node, catalog=None, row=None):
        self._node, self._catalog, self._row, self._kind = node, catalog, row, MODEL_KINDS.get(node.type)
        self.entry = self.job_key = None
        if self._kind == "video":
            self.entry = video_entry(catalog, model_of(node))
            job = video_job(node.type, self.entry, {})
            self.job_key = job and job.key
        elif self._kind == "image":
            self.entry = Entry(None, None, _picture_params(row), {}, as_dict(row.get("pricing")), (), "", False, False)

    def _with(self, fields):
        return Node(self._node.id, self._node.type, fields)

    def settings(self, fields):
        """The plain ones that the model has beside these ``fields``. One can change which choices another has."""
        if not self._kind:
            return _LOCAL.get(self._node.type, _PIECE)
        if self._kind == "chat":
            return _chat_settings(model_of(self._node), self._row)
        if self._kind == "audio":
            return _sound_settings(self._with(fields), self._row, self._catalog)
        read = _clip_settings if self._kind == "video" else _picture_settings
        return read(self._with(fields), self._row, self.entry)

    def applies(self, show_when, fields):
        """Are the other choices such that an option with this showWhen counts?"""
        opts = as_dict(fields.get("modelOpts"))
        if self._kind == "image":
            opts = {"size": image_settings(self._with(fields), self._row)[0].get("size"), **opts}
        return show_when_ok(show_when, opts, self.entry)

    def elsewhere(self, key):
        """Does another model of the list have this option?"""
        def options(row):
            if self._kind == "image":
                return row_options(as_dict(row))
            listed = as_dict(as_dict(row).get("supported_parameters"))
            return listed if listed.get("parameters") is None else as_dict(listed["parameters"])
        return any(key in options(row) for row in self._catalog[self._kind])


def setting_kit(node, catalog):
    """The SettingKit of a step with its fields, its model among them. None when no list has the model, so that no
    text can be read. A chat model needs none."""
    kind = MODEL_KINDS.get(node.type)
    row = kind and catalog_item(catalog, kind, model_of(node))
    return None if kind and kind != "chat" and not row else SettingKit(node, catalog, row)
