"""What a picture or video model cannot run without, and what a step has no port for.

The catalog has no field for it, so this goes by the tags, the input types and the words of the row. A run that lacks
such an input would be refused by the provider, or paid for a result that nobody asked for.
"""

import re

from .catalog import input_mods, pricing_advertises_refs
from .errors import NanoodleError
from .graph import NODE_TYPES
from .steps import as_dict, port_number
from .unset import js_string, js_truthy

_I = re.I | re.ASCII        # as JavaScript reads \b and \w
# Models that need a picture although neither their tags nor their names say so. Live runs showed it.
_NEEDS_PICTURE = ("hidream-e1-1", "wan-2.6-image-edit", "vidu-q2-reference")
_REF_SOUNDS = ("reference_audios", "reference_audio", "reference_audio_urls")


def _tags(row):
    tags = row.get("tags")
    return list(map(js_string, tags)) if isinstance(tags, list) else []


def _image_need(row):
    """"mask" for models that repaint a marked area, "picture" for those that change one, else None."""
    model, tags = js_string(row.get("id")), _tags(row)
    if re.search("inpaint|/erase", model, _I):
        return "mask"
    edits = any(tag in ("image-edit", "image-to-image") for tag in tags) or re.search(r"[-/]edit\b", model, _I)
    from_text = any(tag.startswith("text-to-") or tag == "image-generation" for tag in tags)
    changes = js_truthy(as_dict(row.get("capabilities")).get("image_to_image")) and edits and not from_text
    named = model in _NEEDS_PICTURE or re.search("upscal|image-to-image|img2img", model, _I)
    return "picture" if named or changes else None


class _VideoRow(object):
    """A video row as the rules below read it."""

    def __init__(self, row):
        listed = as_dict(row.get("supported_parameters"))
        self.id, self.about = js_string(row.get("id")), js_string(row.get("description") or "")
        self.tags, self.mods = [tag.lower() for tag in _tags(row)], input_mods(row)
        self.can = as_dict(row.get("capabilities"))
        self.params = as_dict(listed["parameters"]) if js_truthy(listed.get("parameters")) else listed
        self.category = js_string(row.get("category") or "")

    def takes(self, kind):
        return kind in self.mods

    def does(self, job):
        return js_truthy(self.can.get(job))

    def values(self, key):
        """The choices of a setting."""
        options = as_dict(self.params.get(key)).get("options")
        return [as_dict(option).get("value") for option in options] if isinstance(options, list) else []


def _video_needs(row):
    """"audio", "video", "picture", and "photo" for a reference picture that the row has no setting for."""
    needs, takes = set(), row.takes
    # Reference models take pictures, clips or sounds as they come.
    refs = re.search("reference-to-video", row.id, _I) or any(
        key in row.params for key in ("reference_images", *_REF_SOUNDS))
    # A few talking heads list their picture or clip but not the voice.
    face = len(row.mods) == 1 and not takes("audio") and ("avatar" in row.tags or "talking-avatar" in row.tags)
    if "audio-driven" in row.tags or (not takes("text") and not refs and (takes("audio") or face)
                                      and not re.search("optional audio", row.about, _I)):
        needs.add("audio")
    # Some models that only edit or lengthen a clip say they start from words too.
    jobs = list(filter(js_truthy, row.values("task")))
    if (js_truthy(as_dict(row.params.get("videoUrl")).get("required"))
            or (jobs and all(job in ("edit", "extend") for job in jobs))
            or (takes("video") and not refs and not (takes("text") and takes("image")))):
        needs.add("video")
    if (row.does("image_to_video") and row.can.get("text_to_video") is False and not refs
            and not takes("video") and not takes("text")):
        needs.add("picture")
    if (not takes("image") and not any(re.search("image|photo", key, _I) for key in row.params)
            and re.search(r"\b(?:using|with)\b[^.;]*\breference (?:photo|image|picture)", row.about, _I)
            and not re.search(r"optional [^.]*\bimage", row.about, _I)):
        needs.add("photo")
    return needs


def _text_only(ntype, row, video):
    """The model explicitly excludes this step's input. Incomplete or conflicting declarations are inconclusive."""
    if (ntype not in ("ivideo", "lipsync", "vedit")
            or (ntype == "lipsync" and video.can.get("audio_input") is not False)
            or (ntype == "vedit" and video.can.get("video_to_video") is not False)
            or video.can.get("text_to_video") is not True or video.can.get("image_to_video") is not False
            or row.get("i2v") is True or video.mods != ["text"]):
        return False
    listed = as_dict(row.get("architecture")).get("input_modalities")
    if isinstance(listed, list) and any(kind != "text" for kind in listed):
        return False

    def mentions(pattern, names):
        return any(isinstance(name, str) and re.search(pattern, name, _I) for name in names)

    inputs, jobs = list(video.params), [row.get("id"), *video.tags]
    for key, setting in video.params.items():
        param = as_dict(setting)
        aliases, choices = param.get("aliases"), param.get("options")
        if isinstance(aliases, list):
            inputs.extend(aliases)
        if key in ("mode", "generation_mode", "task") and isinstance(choices, list):
            jobs.extend(opt.get("value") if isinstance(opt, dict) else opt for opt in choices)
    if ntype == "vedit" and isinstance(row.get("supported_tasks"), list):
        jobs.extend(row["supported_tasks"])
    if mentions("image|photo|reference", inputs + jobs) or pricing_advertises_refs(as_dict(row.get("pricing"))):
        return False
    # A control for the generated sound, such as save_audio, is not a sound input.
    if ntype == "lipsync":
        audio = r"^(?:(?:input|source|left|right)_?)?(?:audio|voice)(?:_?data)?(?:_?url)?$"
        return not mentions("avatar|lip[-_]?sync", jobs) and not mentions(audio, inputs)
    if ntype == "vedit":
        clip = r"^(?:(?:input|source)_?)?video(?:_?data)?(?:_?url)?$"
        return not mentions("edit|extend|motion-control", jobs) and not mentions(clip, inputs)
    return True


# What each step has no port for. Video edit has one for the sound of a lip-sync to a clip.
_NO_PORT = {"tvideo": ("audio", "video", "picture"), "ivideo": ("audio", "video"), "vedit": ("audio",),
            "lipsync": ("video",)}


def incompatible_video_input(ntype, row):
    """Do not quote jobs that lack a required clip or send media to a text-only model."""
    video = _VideoRow(row)
    return ("video" in _NO_PORT.get(ntype, ()) and "video" in _video_needs(video)) or _text_only(ntype, row, video)


def _video_lack(ntype, needs):
    if "photo" in needs:
        return "photo"
    if ntype == "vedit" and "video" in needs:
        return None
    return next((need for need in _NO_PORT.get(ntype, ()) if need in needs), None)


def _is_avatar(row, needs):
    """Is this a model for the Avatar step: a portrait or a stock face that speaks, two people, or a video for a
    song?"""
    if row.takes("video"):
        return False
    single = any("single" in row.values(key) for key in ("people", "generation_mode"))
    left, right, hears = "left_audio" in row.params, "right_audio" in row.params, row.does("audio_input")
    if not single and (left or right):
        return hears and row.does("image_to_video") and left and right
    if any(key in row.params for key in _REF_SOUNDS):
        return False
    sound_only = row.mods == ["audio"]
    face = (any(tag in ("avatar", "lip-sync", "talking-avatar") for tag in row.tags)
            or re.search("avatars?", row.category, _I))
    if (hears or "audio" in needs) and (row.does("image_to_video") or (sound_only and face)):
        return True
    return hears and sound_only and any(key in row.params for key in ("audio_url", "audioUrl", "audioDataUrl"))


def _step_for(row, needs):
    """The first step that can run this video model, by its title."""
    offers = {"tvideo": row.does("text_to_video") and not (row.takes("video") and not row.takes("image")),
              "ivideo": row.does("image_to_video"), "vedit": row.does("video_to_video"),
              "lipsync": _is_avatar(row, needs)}
    return next((NODE_TYPES[ntype]["title"] for ntype, can in offers.items()
                 if can and not _video_lack(ntype, needs)), None)


_WORDS = {"picture": "a picture", "mask": "a brushed area", "audio": "a sound", "video": "a video"}


def _refusal(message):
    return NanoodleError(message, code="unsupported-model-input")


def check_needs(ntype, row):
    """Raise when the model of this row needs something that the step has no port for."""
    step = None
    if ntype in ("image", "edit"):
        needs = _image_need(row)
        need = needs if needs == "mask" or ntype == "image" else None
        step = NODE_TYPES["inpaint" if needs == "mask" else "edit"]["title"]
    else:
        video = _VideoRow(row)
        needs = _video_needs(video)
        need = _video_lack(ntype, needs)
        if need and need != "photo":
            step = _step_for(video, needs)
        if not need and _text_only(ntype, row, video):
            raise _refusal("This model takes text only. Use it on the %s step." % NODE_TYPES["tvideo"]["title"])
    if need == "photo":
        raise _refusal("This model needs a reference picture, which nanoodle can’t send yet. Pick another model.")
    if need and step:
        raise _refusal("This model needs %s. Use it on the %s step." % (_WORDS[need], step))
    if need:
        raise _refusal("This model needs %s, which this step can’t take. Pick another model." % _WORDS[need])


def check_port_cap(wired, cap, model, name_of, kind):
    """Raise when more ports of one ``kind`` are wired than the model takes. The run would be paid for without the
    rest. The ports count in their order, and a gap between them is no place. ``wired`` are those that bring something,
    ``cap`` is 0 when the model has no such input."""
    over = next((port for place, port in enumerate(sorted(wired, key=port_number)) if place == cap), None)
    if over is None:
        return
    if not cap:
        raise _refusal("nanoodle can’t send “%s” to %s. Remove that wire or pick another model."
                       % (name_of(over), model))
    said = "nanoodle’s picture limit for %s is %s" if kind == "image" else "%s takes up to %s of these"
    raise _refusal("%s. Remove the wire to “%s” or pick another model."
                   % (said % (model, js_string(cap)), name_of(over)))
