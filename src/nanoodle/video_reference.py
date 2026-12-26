"""The extra inputs of a video step.

A video model can take more than the picture or clip its step always sends: an end frame, reference
pictures, clips and sounds, a sound for the lips, a second voice, named people. Its catalog entry says
which ones and under what name, and often which job it does with them. The same rules decide what a run
sends, what it refuses before paying and what the estimate counts.

``wired`` is always the list of ports that bring something, ``opts`` the options for the model.
"""

import math
import re
from collections import namedtuple

from .catalog import catalog_item, input_mods, pricing_advertises_refs
from .errors import NanoodleError
from .fields import json_text, strict_json
from .graph import REF_AUDIO_PORT_RE, REF_PORT_RE, REF_VIDEO_PORT_RE, Node, is_input_port
from .inline_images import inline_length
from .media import MEDIA_INLINE_MAX, as_url, request_too_large
from .model_needs import check_port_cap
from .sound_files import least_sound
from .steps import as_dict, port_number
from .unset import _JS_SPACE, js_number, js_string, js_trim, js_truthy

# The names under which entries list their references, by the word a port starts with.
REF_KEYS = {
    "ref": ("reference_images", "reference_image_urls", "referenceImages"),
    "refvideo": ("reference_videos", "reference_video_urls", "referenceVideos"),
    "refaudio": ("reference_audios", "reference_audio_urls", "reference_audio", "referenceAudios"),
}
# Settings that take a list as JSON text: shots, saved elements, pictures at set moments.
JSON_PORTS = ("multi_prompt", "element_list", "keyframes")
_PEOPLE_PORTS = ("presenter_image", "presenter_audio", "guest_image", "guest_audio")
# Ports whose value a step sends itself, whatever the model. The others come and go with it.
_OWN_PORTS = {"tvideo": (), "ivideo": ("image",), "vedit": ("video", "image", "keyframe", "background"),
              "lipsync": ("image", "audio")}
VIDEO_STEPS = frozenset(_OWN_PORTS)

_I = re.I | re.ASCII        # as JavaScript reads \b, \d and \w
_WS = "[%s]" % re.escape(_JS_SPACE)
# Models that take an end frame although their entry does not say so.
_LAST_FRAME_FAMILIES = re.compile(
    r"minimax-h3|minimax/h3-max|minimax/h3-max-turbo|alibaba/wan-3\.0-prime|alibaba/wan-3\.0/image-to-video"
    r"|google/gemini-omni-flash/v1\.1|google/gemini-omni-flash/v1\.2", _I)


def _is_list_port(port):
    return any(rx.fullmatch(port) for rx in (REF_PORT_RE, REF_VIDEO_PORT_RE, REF_AUDIO_PORT_RE))


def _port_word(port):
    return re.sub(r"[0-9]+\Z", "", port) if _is_list_port(port) else port


def _is_extra_port(ntype, port):
    return ntype in _OWN_PORTS and port not in _OWN_PORTS[ntype] and is_input_port(Node(None, ntype, {}), port)


def _port_type(port):
    """What an extra port takes: image, video, audio or text."""
    if port in JSON_PORTS:
        return "text"
    return "video" if REF_VIDEO_PORT_RE.match(port) else "audio" if "audio" in port else "image"


_PORT_NAMES = {
    "image": "character", "endframe": "end frame", "refvideo": "ref video", "refaudio": "ref audio",
    "audio2": "right voice",
    "multi_prompt": "shots (JSON)", "element_list": "elements (JSON)", "keyframes": "keyframes (JSON)",
    "presenter_image": "presenter", "presenter_audio": "presenter’s voice", "guest_image": "guest",
    "guest_audio": "guest’s voice"}


def port_name(port):
    """The port in words, as the editor shows it."""
    word = _port_word(port)
    return " ".join(filter(None, (_PORT_NAMES.get(word, word), port[len(word):])))


# ---- the catalog entry ------------------------------------------------------------

Entry = namedtuple("Entry", "id name params defaults pricing mods description start_end_frames t2v")


def _text(value):
    return js_string(value) if js_truthy(value) else ""


def video_entry(catalog, model):
    """A catalog row as the functions here read it. A model without a row has no ``params``: it gets
    every wire under its usual name, because the wires were made for it on purpose."""
    row = catalog_item(catalog, "video", model)
    if row is None:
        return Entry(model, None, None, {}, {}, (), "", False, False)
    listed, can = as_dict(row.get("supported_parameters")), as_dict(row.get("capabilities"))
    mods = input_mods(row)
    params = as_dict(listed["parameters"]) if js_truthy(listed.get("parameters")) else listed
    return Entry(row.get("id"), _text(row.get("name")) or row.get("id"), params, as_dict(listed.get("defaults")),
                 as_dict(row.get("pricing")), mods, _text(row.get("description")), js_truthy(can.get("start_end_frames")),
                 js_truthy(can.get("text_to_video")) and not ("video" in mods and "image" not in mods))


def _ref_max_for(model, pricing):
    """The most reference pictures of a model whose entry gives no number."""
    model = js_string(model or "")
    if re.search("seedance|minimax-h3", model, _I):
        return 9        # of minimax-h3, 5 are included and the others cost extra_reference_image each
    if re.search(r"gemini-omni-flash/v1\.2", model, _I):
        return 6
    if re.search("luma|ray", model, _I):
        return 4
    included = js_number(pricing.get("included_reference_images"))
    return included if included > 0 else 4


def _is_set(value):
    return value is not None and value != ""


def _given(*values):
    """The first value that is not None."""
    return next((value for value in values if value is not None), None)


def _param(entry, key):
    return as_dict(entry.params.get(key))


def _option_values(descriptor):
    options = as_dict(descriptor).get("options")
    values = (as_dict(o).get("value") for o in (options if isinstance(options, list) else ()))
    return [js_string(value) for value in values if _is_set(value)]


def _says(entry, key):
    return _text(_param(entry, key).get("description"))


def _list_key(entry, word):
    return next((key for key in REF_KEYS[word] if key in entry.params), None)


def _is_alias(entry, key, name):
    """Is ``name`` another name for this parameter?"""
    return key == name or name in (_param(entry, key).get("aliases") or ())


def show_when_ok(show_when, opts, entry):
    """Does this parameter apply with these options? showWhen names other settings and the values they
    may have: the stored one, else the catalog default, else the first option of a list. A setting the
    entry does not describe cannot be judged, so it hides nothing."""
    for key, allowed in as_dict(show_when).items():
        param, options = _param(entry, key), _param(entry, key).get("options")
        kind = param.get("type")
        value = opts.get(key)
        if not _is_set(value):
            listed = (as_dict(options[0]).get("value") if kind in ("select", "string", "text")
                      and isinstance(options, list) and options else None)
            value = _given(entry.defaults.get(key), param.get("default"), listed,
                           False if kind in ("switch", "boolean") else None)
        allowed = allowed if isinstance(allowed, list) else [allowed]
        if value is not None and js_string(value) not in map(js_string, allowed):
            return False
    return True


# ---- the job ------------------------------------------------------------------------

def _mode_ok(ntype, entry, key, value):
    """Can this step feed this value of a setting that picks the job (mode, generation_mode, task) or
    the number of people?"""
    edit = ntype == "vedit"
    if key == "task":
        return edit or value not in ("edit", "extend")
    if key not in ("mode", "generation_mode", "people"):
        return True
    if value in ("two", "multi", "talking-avatar", "lipsync"):
        return ntype == "lipsync"
    if value in ("edit", "video-edit", "extend", "video-extend", "motion-control", "hdr"):
        return edit     # these start from a clip
    if value == "image":
        return not edit
    if value == "layout-to-render":
        return False    # no step has a port for its look picture
    if value == "text-to-video":
        return ntype != "ivideo" and not edit
    if value == "image-to-video":
        return ntype == "ivideo"
    if value not in ("reference", "reference-to-video"):
        return True
    if not edit:
        return _takes_refs(ntype, entry)
    # On Video edit the clip is what such a mode refers to, unless the entry keeps its clip and its references apart.
    clips = _list_key(entry, "refvideo")
    return not ("videoUrl" in entry.params and clips and not _is_alias(entry, clips, "videoUrl"))


# Modes that start from a sound, a clip or a look picture.
_OTHER_START = re.compile("talking-avatar|lipsync|(?:video-)?(?:edit|extend)|motion-control|hdr|layout-to-render")


def _lost_mode(ntype, entry, opts):
    """A saved mode that needs an input this step has no port for, by its name in the menu, or "". It stays as it is and
    stops the run: the model would make a plain clip instead. Other modes give way to the one that the step does."""
    for key in ("generation_mode", "mode"):
        saved, menu = js_string(_given(opts.get(key), "")), _param(entry, key).get("options")
        option = _OTHER_START.fullmatch(saved) and next((as_dict(o) for o in (menu if isinstance(menu, list) else ())
                                                         if js_string(as_dict(o).get("value")) == saved), None)
        if option and not _mode_ok(ntype, entry, key, saved):
            return _text(option.get("label")) or saved
    return ""


Job = namedtuple("Job", "key value default")


def video_job(ntype, entry, opts, refs=False):
    """The setting that picks the job, or None. ``refs``: something is wired into a reference port.

    A catalog default this step cannot feed gives way to the job a saved task names, else to the first
    job the step can feed, and wired references to the job that uses them.
    """
    if ntype == "lipsync" or entry.params is None:
        return None
    key = next((k for k in ("generation_mode", "mode") if any(
        re.search(r"-to-video\Z|^(?:reference|edit|extend)\Z", v) for v in _option_values(entry.params.get(k)))), None)
    if not key:
        return None
    kept = [v for v in _option_values(entry.params[key]) if _mode_ok(ntype, entry, key, v)]
    default = js_string(_given(entry.defaults.get(key), _param(entry, key).get("default"), ""))
    saved, task = js_string(_given(opts.get(key), "")), _text(opts.get("task"))
    if saved and _lost_mode(ntype, entry, opts):
        return Job(key, saved, default)
    value = default
    if saved in kept:
        value = saved
    elif default not in kept and kept:
        def named(job):
            return not job.endswith(("edit", "extend")) if task == "generate" else job.endswith(task)
        # No such job: the task goes out alone.
        value = next(filter(named, kept), default) if task else kept[0]
    if refs and ntype != "vedit" and not value.startswith(("auto", "reference")):
        value = next((v for v in kept if v.startswith("reference")), value)
    return Job(key, value, default)


def _has_reference_mode(entry):
    return any(re.match(r"reference\b", v, _I) for v in _option_values(entry.params.get("mode")))


_START_PICTURE_RE = re.compile(r"\b(?:first|start)[^.]*\b(?:references?|counts?)\b|\binclud[^.]*\b(?:first|start)"
                               r"|combined with reference", _I)


def _takes_refs(ntype, entry):
    """Does this step take the model's references? Image→Video only where the entry says what becomes of
    the start picture then, or where no other step lists the model."""
    keys = [key for key in (_list_key(entry, word) for word in REF_KEYS) if key]
    # A mode called "reference" hints at pictures too, but an entry that names its media would list them.
    hinted = _has_reference_mode(entry) and not any(
        re.fullmatch("(?:image|video|audio)_?(?:data)?_?url", key, _I) for key in entry.params)
    if not keys and not pricing_advertises_refs(entry.pricing) and not hinted:
        return False
    if ntype != "ivideo":
        return ntype in ("tvideo", "vedit")
    return (not entry.t2v and bool(keys)) or any(
        js_truthy(entry.params.get(key)) and _START_PICTURE_RE.search(_says(entry, key))
        for key in ("imageUrl", "image_url", "start_image", *keys))


# ---- which inputs a model takes -------------------------------------------------------

_NUMBER_WORDS = ("two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_LIMIT_RE = re.compile(r"(?:up to|[–-]|\bor){0}*(\d+|{1}){0}+(?:[\w/]+{0}+){{0,3}}?"
                       r"(?:images?|photos?|videos?|clips?|files?|audios?|urls?)\b".format(_WS, "|".join(_NUMBER_WORDS)), _I)


def _list_max(entry, key):
    """How many files the entry allows for a list: a number of its own, or one in the text ("Up to 30
    reference images")."""
    named = [_param(entry, k) for k in entry.params if _is_alias(entry, k, key)]
    for param in named:
        most = js_number(_given(param.get("maxItems"), param.get("max_items"),
                                0 if param.get("type") in ("text", "string") else param.get("max")))
        if most >= 1:
            return math.floor(most) if math.isfinite(most) else most
    for param in named:
        found = _LIMIT_RE.search(_text(param.get("description")))
        word = found[1].lower() if found else "0"
        most = _NUMBER_WORDS.index(word) + 2 if word in _NUMBER_WORDS else int(word)
        if most:
            return most
    whole = key == _list_key(entry, "ref") and re.search(r"\bup to (\d+) (?:reference )?images\b", entry.description, _I)
    return int(whole[1]) if whole else None


_JOBS_IN_TEXT_RE = re.compile(r"((?:text|image|reference|edit|extend)"
                              r"(?:(?:/| or | and )(?:text|image|reference|edit|extend))*) mode\b", _I)

# An extra input that a model takes. ``key`` is the name in the request; None is the request's own field
# for a sound (audioUrl or audioDataUrl). ``cap`` is the most files of a list.
Port = namedtuple("Port", "key cap required", defaults=(None, False))


def _ports(ntype, entry, opts):
    """{port: Port} of the extra inputs that this model takes on this step with these options. A list
    port is there under its word (ref, refvideo, refaudio)."""
    out, edit, params, mods = {}, ntype == "vedit", entry.params, entry.mods
    if params is None:
        return out
    job = video_job(ntype, entry, opts)

    def shown(key):
        return show_when_ok(_param(entry, key).get("showWhen"), opts, entry)

    def fits(key):
        """"Reference/edit mode", "in image or extend mode": an input for some jobs only."""
        only = _JOBS_IN_TEXT_RE.search(_says(entry, key))
        if not only or not job or not job.value or job.value == "auto":
            return True
        jobs, now = only[1].lower(), re.sub(r"^video-|-to-video\Z", "", job.value)
        return now in jobs or ("reference" in jobs and not edit
                               and _mode_ok(ntype, entry, job.key, "reference-to-video"))

    # One picture the clip ends on. An editor takes it when it lengthens clips; a model that also starts from a
    # picture has to say so.
    last = next((key for key in ("last_image", "end_image", "lastImageUrl") if key in params), None)
    last_key = "last_image" if last == "lastImageUrl" and _is_alias(entry, last, "last_image") else last
    if ntype == "ivideo":
        ends = last_key or entry.start_end_frames or _LAST_FRAME_FAMILIES.fullmatch(js_string(entry.id or ""))
    else:
        ends = edit and last and ("text" not in mods or "image" not in mods or (
            re.search(r"\bextend", _says(entry, last), _I) and job and "extend" in job.value))
    if ends and (not last or (shown(last) and fits(last))):
        out["endframe"] = Port(last_key or "last_image")

    for word in REF_KEYS if _takes_refs(ntype, entry) else ():
        key = _list_key(entry, word)
        if not key and word == "ref" and (pricing_advertises_refs(entry.pricing) or _has_reference_mode(entry)):
            key = "reference_images"
        if not key or not shown(key) or not fits(key):
            continue
        # Video edit sends its clip as videoUrl. Where that is another name for the list, a second clip would replace
        # the first.
        if edit and word == "refvideo" and any(
                _is_alias(entry, k, "videoUrl") and _is_alias(entry, k, key) for k in params):
            continue
        cap = _list_max(entry, key) or (_ref_max_for(entry.id, entry.pricing) if word == "ref" else 3)
        if word == "ref" and ntype == "ivideo":     # the start picture can be one of them, and so can the end frame
            text = " ".join(_says(entry, k) for k in params if _is_alias(entry, k, key))
            if re.search(r"images and [^.]*(?:start|end)[^.]*\bshare\b", text, _I):
                cap -= 2 if "endframe" in out else 1
            elif re.search(r"\binclud[^.]*\b(?:first|start)|\bstart[^.]*\bcount", _says(entry, key), _I):
                cap -= 1
        if word == "refvideo" and edit and re.search("alongside source", _says(entry, key), _I):
            cap -= 1
        out[word] = Port(key, max(0, cap), js_truthy(_param(entry, key).get("required")))

    # Not a list that has to replace the prompt: these steps always send one.
    for key in JSON_PORTS:
        if (_is_extra_port(ntype, key) and _param(entry, key).get("type") in ("text", "string") and shown(key)
                and not re.search(r"\beither prompt or\b", _says(entry, key), _I)):
            out[key] = Port(key)
    for key in _PEOPLE_PORTS:
        if _is_extra_port(ntype, key) and key in params:
            out[key] = Port(key)
    if edit and "refaudio" not in out:
        own = next((key for key in ("audio", "audioUrl", "audio_url") if key in params), None)
        if own:
            if shown(own):
                out["audio"] = Port(None if _is_alias(entry, own, "audioUrl") else own,
                                    required=js_truthy(_param(entry, own).get("required")))
        elif "image" not in mods and (
                ("audio" in mods and not re.search("audio references?", entry.description, _I))
                or "input_audio" in _text(entry.pricing.get("unit"))):
            out["audio"] = Port(None, required="text" not in mods)
    if (ntype == "lipsync" and js_truthy(params.get("left_audio")) and js_truthy(params.get("right_audio"))
            and shown("right_audio")):
        people = next((key for key in ("people", "generation_mode") if "single" in _option_values(params.get(key))), None)
        if not people or not show_when_ok({people: "single"}, opts, entry):
            out["audio2"] = Port("right_audio", required=True)
    return out


def _run_ports(ntype, entry, opts):
    """The same for a run: a model without a catalog entry gets every wire under its usual name."""
    if entry.params is not None:
        return _ports(ntype, entry, opts)
    return {"endframe": Port("last_image"), "ref": Port("reference_images", _ref_max_for(entry.id, {})),
            "refvideo": Port("reference_videos", 3), "refaudio": Port("reference_audios", 3),
            "audio": Port(None), "audio2": Port("right_audio"),
            **{key: Port(key) for key in (*JSON_PORTS, *_PEOPLE_PORTS)}}


# ---- what the wires make of a request --------------------------------------------------

def _takes_picture(entry):
    """Does Video edit take a picture of whoever takes over the clip? Models do that read a picture and a clip but no
    text."""
    return "image" in entry.mods and "video" in entry.mods and "text" not in entry.mods


def _needs_picture(entry, opts):
    """They cannot do without it, except when they change an object, or take their references as they come."""
    return (_takes_picture(entry) and not re.search("reference-to-video", entry.id, _I)
            and js_string(_given(opts.get("swap_type"), "")) != "object"
            and not any(js_truthy(opts.get(key)) for key in ("image", "images", "imageUrl", "image_url", "imageDataUrl")))


def _port_cap(ntype, entry, opts, port):
    """How many ports of this kind the model takes, for those that come and go with it."""
    if ntype == "vedit" and port == "image":
        return int(_takes_picture(entry))
    if ntype == "vedit" and port == "background":
        return int(js_truthy(entry.params.get("background_image")))
    if ntype == "vedit" and port == "keyframe":
        return int("keyframes" in entry.params)
    takes = _ports(ntype, entry, opts).get(port)
    return 0 if takes is None else math.inf if takes.cap is None else takes.cap


def video_filled(inp):
    """The wires that bring something. An optional input that was left empty brings "", and counts as
    not wired."""
    return [port for port, value in inp.items() if _is_set(value)]


def video_job_opts(ntype, entry, opts, wired):
    """The model options to send. They name the job when the catalog's default is one this step cannot
    feed, or when wired references need another one. A task that was saved on Video edit is left out on the other steps,
    which make a new clip. Otherwise they are the saved options, untouched."""
    if entry.params is not None and not _mode_ok(ntype, entry, "task", opts.get("task")):
        opts = {key: value for key, value in opts.items() if key != "task"}

    def job_opts(refs):
        job = video_job(ntype, entry, opts, refs)
        if job is None or job.value == js_string(_given(opts.get(job.key), job.default)):
            return opts
        return {**opts, job.key: job.value}
    # A reference that the model does not take even for that job is not sent, so it asks for none.
    with_refs = job_opts(True)
    takes = _ports(ntype, entry, with_refs)
    return with_refs if any(_is_list_port(port) and _port_word(port) in takes for port in wired) else job_opts(False)


def video_sent_keys(ntype, entry, opts, wired):
    """The names under which the wired extra inputs replace a saved setting."""
    takes = _ports(ntype, entry, opts)
    return {takes[_port_word(port)].key for port in wired if _port_word(port) in takes} - {None}


def video_ref_counts(ntype, entry, opts, wired):
    """The references a price depends on: refs (pictures and sounds), ref_images and ref_videos. Those
    over the limit are not sent."""
    takes = _ports(ntype, entry, opts)

    def sent(word):
        files = sum(_is_list_port(port) and _port_word(port) == word for port in wired)
        return min(files, takes[word].cap) if word in takes else 0
    return {"refs": sent("ref") + sent("refaudio"), "ref_images": sent("ref"), "ref_videos": sent("refvideo")}


def video_hears(ntype, entry, opts, wired):
    """Does a wired sound go out for the lips of a clip?"""
    return "audio" in wired and "audio" in _ports(ntype, entry, opts)


def _is_saved(port, takes, opts):
    """Does a saved setting bring what this port is for? Without its wire it goes out as it is."""
    if port == "audio2":
        return _is_set(opts.get("left_audio")) and _is_set(opts.get("right_audio"))
    names = ("audio", "audioUrl", "audio_url", "audioDataUrl") if port == "audio" else (takes.key,)
    return any(_is_set(opts.get(name)) for name in names)


def check_quote(entry, opts):
    """The provider refuses such a model without the token of a price quote. A saved one that has a token still goes
    out."""
    if js_truthy(as_dict((entry.params or {}).get("quote_token")).get("required")) and not js_trim(
            _text(opts.get("quote_token"))):
        raise NanoodleError("This model needs a price quote, which nanoodle can’t ask for yet. Pick another model.",
                            code="invalid-setting")


def check_video_ports(ntype, entry, opts, wired):
    """Raise for a wire into a port that this model does not have, or past the number that it takes."""
    if entry.params is None:
        return
    words = {}
    for port in wired:
        if _is_extra_port(ntype, port) or (ntype == "vedit" and port != "video"):
            words.setdefault(_port_word(port), []).append(port)
    for word, ports in words.items():
        check_port_cap(ports, _port_cap(ntype, entry, opts, word), entry.name, port_name, _port_type(word))


def _check_needed(ntype, entry, opts, wired):
    """Raise when the saved mode is not for this step, an input the model cannot do without is missing, or two rule each
    other out."""
    if entry.params is None:
        return
    mode, ports = _lost_mode(ntype, entry, opts), _ports(ntype, entry, opts)
    if mode:
        raise NanoodleError("This step can’t do “%s”. Pick another mode or model." % mode, code="invalid-setting")
    given = set(map(_port_word, wired))
    missing = next((port for port, takes in ports.items()
                    if takes.required and port not in given and not _is_saved(port, takes, opts)), None)
    if missing and _is_list_port(missing):
        missing += "1"
    if not missing and ntype == "vedit" and _needs_picture(entry, opts) and "image" not in wired:
        missing = "image"
    if missing:
        raise NanoodleError("This model needs “%s”. Connect it or pick another model." % port_name(missing),
                            code="missing-input")
    if ("endframe" in ports and "endframe" in wired
            and any(_is_list_port(port) and _port_word(port) in ports for port in wired)
            and not re.search("combined with reference", _says(entry, "end_image"), _I)):
        raise NanoodleError("This model takes an end frame or references, not both. Remove one of them.",
                            code="unsupported-model-input")


def check_video_wires(ntype, entry, opts, wired, values):
    """Raise when the step cannot run with these wires: _check_needed says so, or a value that is known already
    cannot be sent. Asked before anything is paid for. ``opts`` are the saved options, ``values`` what the ports
    bring, where that is known."""
    _check_needed(ntype, entry, opts, wired)
    # A file that is not known yet takes its place in a list, as a link. A text that is not known yet is read later.
    inp = {port: values[port] if _is_set(values.get(port)) else "" if _port_type(port) == "text" else "https:"
           for port in wired}
    opts = video_job_opts(ntype, entry, opts, wired)
    check_video_ports(ntype, entry, opts, wired)        # references can ask for a job that lacks another input
    wires = video_wires(ntype, entry, opts, inp, lambda message: None)
    sizes = {"video": inline_length(inp.get("video")) if ntype == "vedit" else 0}
    for wire in wires:
        if wire.kind != "image":
            least = least_sound if wire.kind == "audio" and ntype != "lipsync" else inline_length
            sizes[wire.kind] = sizes.get(wire.kind, 0) + least(wire.value)
    if sum(sizes.values()) > MEDIA_INLINE_MAX:
        raise request_too_large(sizes)


def source_key(kind, url):
    """The request's own field for a clip or a sound: a link or the file itself."""
    return kind + ("Url" if re.match("https?:", url, re.I) else "DataUrl")


# The place of an avatar's own sound when it speaks with two voices.
_LEFT_VOICE = Port("left_audio")


def _is_link_only(entry, key):
    """The provider opens some sounds and clips itself. Their entry asks for a public link, and mentions no data in the
    request."""
    param = as_dict((entry.params or {}).get(key))
    text = "%s %s" % (_text(param.get("label")), _text(param.get("description")))
    return re.search(r"\b(?:https|public)\b", text, _I) and not re.search("data[ -]ur[il]", text, _I)


def video_port_with_file(ntype, entry, opts, wired, is_file):
    """The first of these ports that takes nothing but a link and gets a file, by its name on the step, or ""."""
    ports = _run_ports(ntype, entry, opts)
    if ntype == "lipsync" and "audio2" in ports:
        ports["audio"] = _LEFT_VOICE
    for port in wired:
        takes = ports.get(_port_word(port))
        if takes and _port_type(port) != "image" and _is_link_only(entry, takes.key) and is_file(port):
            return "left voice" if ntype == "lipsync" and port == "audio" else port_name(port)
    return ""


def _json_list(port, param, value):
    """The list as the model takes it (JSON text), or an error that shows what to write. An LLM may
    fence its answer."""
    try:
        found = strict_json(re.sub(r"^```\w*{0}*|{0}*```\Z".format(_WS), "", js_trim(js_string(value)), flags=re.ASCII))
    except (ValueError, RecursionError):
        found = None
    if isinstance(found, list) and found:
        return json_text(found)
    example = _text(param.get("placeholder")) or (
        '[{"image_url":"https://…","frame_index":0}]' if port == "keyframes"
        else '[{"prompt":"Shot 1"},{"prompt":"Shot 2"}]')
    raise NanoodleError("“%s” needs a JSON list, such as %s. Fix the text and run again." % (port_name(port), example),
                        code="invalid-input")


# ``enables`` is the switch that has to be on for this sound, None when there is none.
Wire = namedtuple("Wire", "port key kind is_list value enables")


def video_wires(ntype, entry, opts, inp, note):
    """The extra wires a request carries, one Wire for each file, in port order. ``opts`` are the model
    options to send, from video_job_opts. ``note(message)`` is told what is left out."""
    wired = sorted((port for port in video_filled(inp) if _is_extra_port(ntype, port)), key=port_number)
    ports, out, files = _run_ports(ntype, entry, opts), [], {}
    if ntype == "lipsync" and "audio2" in ports and wired:
        # Two people: the avatar's own sound is the left voice.
        ports["audio"] = _LEFT_VOICE
        wired.insert(0, "audio")
    for port in wired:
        word, kind, is_list = _port_word(port), _port_type(port), _is_list_port(port)
        takes, given = ports[word], inp.get(port)
        param = as_dict((entry.params or {}).get(takes.key))
        # "Enable generate_audio": the sound counts only with that switch on.
        switch = re.search(r"\bEnable (\w+)", _text(param.get("description")), re.A) if kind == "audio" else None
        enables = switch[1] if switch and js_truthy(entry.params.get(switch[1])) else None
        for file in filter(None, given if isinstance(given, list) else [given]):
            value = _json_list(port, param, as_url(file)) if kind == "text" else as_url(file)
            if is_list:
                files[word] = files.get(word, 0) + 1
            if not is_list or files[word] <= takes.cap:
                out.append(Wire(port, takes.key or source_key("audio", value), kind, is_list, value, enables))
            if not is_list:
                break
    for word, count in files.items():
        cap = ports[word].cap
        if count > cap:
            note("dropped %s reference %s over this model's limit of %s" % (
                js_string(count - cap), "image(s)" if word == "ref" else "file(s)", js_string(cap)))
    return out


def wire_keys(wires):
    """The request keys of these wires, each under the name the model lists."""
    out = {}
    for wire in wires:
        if wire.enables:
            out[wire.enables] = True
        if wire.is_list:
            out.setdefault(wire.key, []).append(wire.value)
        else:
            out[wire.key] = wire.value
    return out
