"""How many paid requests a Speech or Transcribe step makes of a long text or recording (speech_parts.py,
long_recording.py), as far as the graph tells it before a run. Opus is taken for granted: a computer whose ffmpeg cannot
write it needs more.
"""

import math
from typing import NamedTuple

from .errors import NanoodleError
from .graph import Node
from .long_recording import check_count, request_count, sound_type
from .media import is_data_url, parse_data_url
from .paid_parts import MOST_PARTS
from .planned_settings import UNKNOWN, brought_to, sure_text
from .sound_length import held_seconds
from .speech_parts import character_too_wide, check_speech_texts, speech_input, takes_speech_input, texts_to_speak
from .steps import as_dict, model_of
from .transcript import QWEN_ASR
from .unset import is_unset, js_parse_float, js_string
from .wav import about, cut_length


class Length(NamedTuple):
    seconds: float | None       # None when nothing tells it
    known: bool


class Requests(NamedTuple):
    seconds: float | None
    known: bool
    count: int
    most: int                   # when the provider cannot open the link


def known_text(node, wiring, port):
    """The text that wires are sure to bring to this port, as brought_to says it."""
    def text_of(link):
        source = wiring.step(link.from_node)
        return UNKNOWN if source is None else sure_text(source, link.from_port, source.fields, bool(wiring.into(source)))
    return brought_to(port, wiring.wires(node), text_of)


class SpeechPlan(NamedTuple):
    texts: list[str]
    extra: dict
    error: str | None = None
    unknown: bool = False


def speech_plan(node, row, wiring):
    """The input of each Speech request and the remaining parameters that accompany it."""
    from .audio_nodes import extra_json
    supplied = known_text(node, wiring, "extraJson")
    if supplied is UNKNOWN:
        if takes_speech_input(node):
            return SpeechPlan([], {}, unknown=True)
        supplied = ""
    if supplied is not None:
        node = Node(node.id, node.type, {**node.fields, "extraJson": supplied})
    try:
        extra = extra_json(node)
    except NanoodleError:
        extra = {}   # invalid JSON is reported by the run
    try:
        override = speech_input(node, extra)
    except NanoodleError as error:
        return SpeechPlan([], {}, str(error))
    if override is not None:
        extra = {key: value for key, value in extra.items() if key != "input"}
    held = known_text(node, wiring, "prompt")
    # An empty optional input leaves the step's own text.
    text = node.fields.get("prompt") if held is None else "" if held is UNKNOWN else held
    parts = texts_to_speak(node, "" if text is None else js_string(text), {"audio": [row]}, override=override)
    return SpeechPlan(parts or [], extra, character_too_wide(row) if parts is None else None,
                      unknown=held is UNKNOWN and override is None)


def _held_file(source):
    port = {"aupload": "audio", "vupload": "video"}.get(source.type)
    file = source.fields.get(port)
    return file if is_data_url(file) else None


def length_of(source, wiring, read_duration=js_parse_float, *, video_info=None):
    """The length of what the step ``source`` hands on. It is as long as its ``duration`` says, a file as its bytes say,
    and a cut as long as it is set to, if its source is not shorter. For a direct upload, replace a size hint in
    ``video_info`` with its display size, or None if ambiguous."""
    cuts = {}
    while source and source.type in ("trim", "extractaudio") and source.id not in cuts:
        cuts[source.id] = source
        source = wiring.before(source, "audio", "video")
    seconds, known = _own_length(source, wiring, read_duration, None if cuts else video_info) if source else (None, False)
    for cut in reversed(cuts.values()):
        seconds = cut_length(cut.type, cut.fields.get("start"), cut.fields.get("length"),
                             math.inf if seconds is None else seconds)
        seconds = seconds if 0 < seconds < math.inf else None
        known = known and all(known_text(cut, wiring, port) is not UNKNOWN for port in ("start", "length"))
    return Length(seconds, known)


def _own_length(source, wiring, read_duration, video_info):
    file = _held_file(source)
    if file and not wiring.into(source):
        if video_info is not None:
            video_info["size"] = None
        held = held_seconds(file, video_info=video_info)
        if held:
            return held, True
    length = source.fields.get("duration")
    seconds = None if is_unset(length) else read_duration(length)
    return (seconds, wiring.keeps_length(source)) if seconds is not None and seconds > 0 else (None, False)


def recording_parts(node, row, wiring):
    """What a Transcribe step sends."""
    source = wiring.before(node, "audio")
    length = length_of(source, wiring)
    if length.seconds is None or math.isinf(length.seconds):
        return Requests(*length, 1, 1)
    model = model_of(node)

    def count(mime, size):
        try:
            return request_count(length.seconds, model, row, mime, size)
        except NanoodleError:
            return 0    # the recording cannot fit the model's upload limits
    if source.type in ("trim", "extractaudio"):
        size = length.seconds * 32000
        return Requests(*length, count("audio/wav", size + 44) if model == QWEN_ASR else count("", size), 1)
    file = source.fields.get("audio")
    if is_data_url(file):
        try:
            mime, data = parse_data_url(file)
        except NanoodleError:       # the run says what is wrong with it
            return Requests(*length, 1, 1)
        if model == QWEN_ASR:
            return Requests(*length, count("audio/wav" if about(data, pcm_only=True) else "", len(data)), 1)
        return Requests(*length, count(sound_type(data, mime), len(data)), 1)
    if model == QWEN_ASR:
        # Even a public link must be uploaded. Only a known duration can force a split here.
        return Requests(*length, count("audio/wav", 0), 1)
    is_link = js_string(file or "")[:6].lower() == "https:" and as_dict(
        as_dict(row).get("supported_parameters")).get("supports_remote_url") is not False
    return Requests(*length, 1, count("", math.inf) if is_link else 1)


def parts_note(node, row, wiring):
    """What to say about it: {"requests" or "requests_at_most", "note"}, or nothing for a step that sends one request."""
    if node.type == "tts":
        plan = speech_plan(node, row, wiring)
        if plan.error:
            return {"note": plan.error}
        return _told(len(plan.texts), "This text goes in %d parts, one paid request each.",
                     lambda: check_speech_texts(plan.texts, row))
    if node.type != "transcribe":
        return {}
    seconds, _known, count, most = recording_parts(node, row, wiring)
    if 1 < most <= MOST_PARTS:
        return {"requests_at_most": most,
                "note": "NanoGPT opens this link itself, in one request. If it can’t, the recording goes in up to %d "
                        "parts, one paid request each." % most}
    return _told(count, "This recording goes in %d parts, one paid request each.", lambda: check_count(count, seconds))


def _told(count, note, check):
    if count < 2:
        return {}
    try:
        check()
    except NanoodleError as error:      # the run refuses it before the first request
        return {"requests": count, "note": str(error)}
    return {"requests": count, "note": note % count}
