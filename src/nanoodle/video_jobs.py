"""What a video model can do beside a plain clip: a portrait that talks, new lips for a clip, the video of a 3D layout in
the look of a picture. Its catalog entry says how to ask for such a job, which settings it has and what it costs. Asked for
wrongly, the model makes another clip, at full price.

An ``entry`` is an Entry of video_reference.py, or anything else with ``params`` and ``defaults``.
"""

import re
from collections import namedtuple

from . import magixx
from .steps import as_dict
from .unset import js_string, js_truthy

# The settings of a catalog row, for the questions below.
Described = namedtuple("Described", "params defaults")


def is_set(value):
    return value is not None and value != ""


def first_given(*values):
    """The first value that is not None."""
    return next((value for value in values if value is not None), None)


def params_of(row):
    """The settings that a catalog row lists."""
    listed = as_dict(as_dict(row).get("supported_parameters"))
    return as_dict(listed["parameters"]) if js_truthy(listed.get("parameters")) else listed


def described(row):
    return Described(params_of(row), as_dict(as_dict(as_dict(row).get("supported_parameters")).get("defaults")))


def param_of(entry, key):
    return as_dict(entry.params.get(key))


def is_alias(entry, key, name):
    """Is ``name`` another name for this parameter?"""
    return key == name or name in (param_of(entry, key).get("aliases") or ())


def option_values(descriptor):
    options = as_dict(descriptor).get("options")
    values = (as_dict(o).get("value") for o in (options if isinstance(options, list) else ()))
    return [js_string(value) for value in values if is_set(value)]


def show_when_ok(show_when, opts, entry):
    """Does this parameter apply with these options? showWhen names other settings and the values they
    may have: the stored one, else the catalog default, else the first option of a list. A setting the
    entry does not describe cannot be judged, so it hides nothing."""
    for key, allowed in as_dict(show_when).items():
        param, options = param_of(entry, key), param_of(entry, key).get("options")
        kind = param.get("type")
        value = opts.get(key)
        if not is_set(value):
            listed = (as_dict(options[0]).get("value") if kind in ("select", "string", "text")
                      and isinstance(options, list) and options else None)
            value = first_given(entry.defaults.get(key), param.get("default"), listed,
                                False if kind in ("switch", "boolean") else None)
        allowed = allowed if isinstance(allowed, list) else [allowed]
        if value is not None and js_string(value) not in map(js_string, allowed):
            return False
    return True


# The same switch has two spellings across different video models.
SOUND_SWITCHES = ("generate_audio", "generateAudio")


def with_named_switch(entry, opts):
    """Use the model's spelling only when it lists just one as a switch. A value under that name wins."""
    if entry.params:
        for key, other in (SOUND_SWITCHES, SOUND_SWITCHES[::-1]):
            if (param_of(entry, key).get("type") not in ("switch", "boolean")
                    or js_truthy(entry.params.get(other)) or opts.get(other) is None):
                continue
            named = dict(opts)
            named[key] = first_given(named.get(key), named.pop(other))
            return named
    return opts


def mode_of(entry, opts):
    """The mode that these options ask for: the saved one, else the default of the entry."""
    return first_given(opts.get("mode"), entry.defaults.get("mode"), param_of(entry, "mode").get("default"))


TALK, LAYOUT = "talking-avatar", "layout-to-render"
MODE_KEYS = ("generation_mode", "mode")


def talk_key(entry):
    """The setting in which a model that makes plain clips offers to make a portrait talk, or None. An avatar step always
    asks for that."""
    return next((key for key in MODE_KEYS if TALK in option_values(entry.params.get(key))), None)


def is_other_talk(entry, key, value):
    """Is this the job of another model? It never stands for a setting of the same name that means something else here."""
    return value == TALK and key != talk_key(entry)


def is_sound_job(opts, entry=None):
    """Does the job work on one sound? A mode that the model does not list was saved for another one, and asks for
    nothing."""
    listed = entry is not None and entry.params is not None
    return any(js_string(opts.get(key)) in (TALK, "lipsync") and (
        not listed or opts[key] in option_values(entry.params.get(key))) for key in MODE_KEYS)


def is_layout_job(opts):
    return opts.get("mode") == LAYOUT


# Models that make plain clips and can make a portrait talk. A step saved without the mode is known by these while there
# is no list.
_TALK_MODELS = re.compile(r"bytedance/seedance-2\.6(?:-flash)?|alibaba/happy-wan(?:/prime)?"
                          r"|pruna-ai/p-video-2-pro(?:/text-to-video)?")
# These have jobs that a request must name explicitly.
NAMED_JOB_MODELS = ("kling-4.0", "vidu-q4", magixx.MODEL)


def needs_video_list(ntype, model, opts):
    """Can only the entry of the model tell how to ask for what this step wants? ``model``: None as long as a wire still
    has to name it."""
    if ntype not in ("tvideo", "ivideo", "vedit", "lipsync"):
        return False
    # A writer may still choose MAGIXX. Fetch the list before that writer can be charged.
    return (model is None or model == magixx.MODEL or is_sound_job(opts) or is_layout_job(opts)
            or (ntype == "lipsync" and _TALK_MODELS.fullmatch(model) is not None))


# ---- the entry for one job --------------------------------------------------------

# The options that switch the sound of a clip on. ASCII only when ignoring case, as in JavaScript: without re.ASCII the
# long s ("ſ") matches "s", and "ſound" would be the switch.
SOUND_SWITCH = re.compile(r"audio|^(?:(?:generate|with|enable)_?)?sound\Z", re.I | re.ASCII)
# A portrait talks for as long as the sound, in the shape of the picture.
_NOT_FOR_TALK = ("duration", "seconds", "aspect_ratio", "orientation", "resolution_ratio", "size")


def _talk_rates(pricing):
    """The rates that a model lists for a talking portrait, or None."""
    rates = as_dict(pricing.get("talking_avatar")).get("per_second_by_resolution") or pricing.get(
        "talking_avatar_per_second_by_resolution")
    return rates if js_truthy(rates) else None


def _talk_pricing(pricing):
    """What a talking portrait costs: its own rates, else those of a plain clip, for the length of the sound."""
    own, rates = as_dict(pricing.get("talking_avatar")), _talk_rates(pricing)
    if rates is None:
        return {**pricing, "minimum_billable_duration": None, "maximum_billable_duration": None}
    least = re.search(r"\bmax\(([0-9]+)", js_string(own.get("billing") or ""), re.A)
    return {"per_second_by_resolution": rates, "default_resolution": pricing.get("default_resolution"),
            "minimum_billable_duration": (int(least[1]) if least else 0) or pricing.get("minimum_billable_duration"),
            "maximum_billable_duration": first_given(own.get("max_duration"), pricing.get("maximum_billable_duration"))}


def _mode_pricing(entry, pricing, opts):
    """What the mode costs where each mode has prices of its own (LTX-2.5 Upscale). The new video is as long as its
    clip."""
    own = as_dict(pricing.get("modes")).get(js_string(mode_of(entry, opts)))
    if as_dict(own).get("unit") == "output_video_second":
        return {**own, "unit": "input_video_second"}
    return own


def video_job_row(ntype, row, opts):
    """The catalog row as this step uses it: with the settings of its job, and with the prices of that job where it has
    its own. The row itself for all other jobs. ``opts`` are the model options, with the job that the wires ask for."""
    pricing, entry = as_dict(as_dict(row).get("pricing")), described(row)
    if ntype == "vedit" and as_dict(row).get("id") == magixx.MODEL:
        # The source determines the shape. An edit also keeps its length.
        params = dict(entry.params)
        params.pop("aspect_ratio", None)
        if magixx.mode(ntype, opts) == "video-edit":
            params.pop("duration", None)
        return {**row, "supported_parameters": {**as_dict(row.get("supported_parameters")), "parameters": params}}
    talks = talk_key(entry) if ntype == "lipsync" else None
    dubs = ntype == "vedit" and is_sound_job(opts, entry)
    if not talks and ntype != "vedit":
        return row
    own = _talk_pricing(pricing) if talks else pricing.get("lipsync") if dubs else _mode_pricing(entry, pricing, opts)
    if not talks and not dubs and not is_layout_job(opts):
        return {**row, "pricing": own} if js_truthy(own) else row
    now = {**opts, talks: TALK} if talks else opts

    def counts(key):
        param = param_of(entry, key)
        return show_when_ok(param.get("showWhen"), now, entry) and not (talks and key != talks and (
            key in _NOT_FOR_TALK or (param.get("type") in ("switch", "boolean") and SOUND_SWITCH.search(key))))
    params = {key: value for key, value in entry.params.items() if counts(key)}
    rates = _talk_rates(pricing) if talks else None
    if rates is not None and js_truthy(params.get("resolution")):
        options = params["resolution"].get("options")
        params["resolution"] = {**params["resolution"], "options": [
            option for option in (options if isinstance(options, list) else ())
            if js_string(as_dict(option).get("value")) in as_dict(rates)]}
    return {**as_dict(row), "pricing": own if js_truthy(own) else pricing,
            "supported_parameters": {**as_dict(as_dict(row).get("supported_parameters")), "parameters": params}}


def job_options(row, job, opts):
    """The saved options that the job has a use for: ``job`` is the row of video_job_row. The others were chosen for
    another job."""
    listed, own = params_of(row), params_of(job)
    return {key: value for key, value in opts.items()
            if own.get(key) is listed.get(key) or js_string(value) in option_values(own.get(key))}


def sound_job(entry, saved, sent):
    """(saved, sent) for a job on one sound. P-Video 2 Pro reads videoUrl and audioUrl as references, and takes this clip
    and sound as video and audio. ``sent`` is what the wires and the step bring, ``saved`` the model options."""
    if entry.params is None or not is_sound_job(saved, entry):
        return saved, sent
    saved, sent = dict(saved), dict(sent)
    for word in ("video", "audio"):
        names = (word + "Url", word + "DataUrl")
        if not js_truthy(entry.params.get(word)) or not any(
                key != word and is_alias(entry, key, names[0]) for key in entry.params):
            continue

        def named(keys):
            return next((keys[name] for name in names if is_set(keys.get(name))), None)
        # A wired one before a saved one.
        file = first_given(named(sent), sent.get(word), saved.get(word), named(saved))
        for name in names:
            saved.pop(name, None)
            sent.pop(name, None)
        if js_truthy(file):
            sent[word] = file
    return saved, sent
