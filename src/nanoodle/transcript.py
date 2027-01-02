"""Transcribe: which sound goes out, what is asked for, and how the answer becomes text. The requests are in
audio_nodes.py."""

import math
import re

from .errors import NanoodleError
from .fields import is_deep, json_text, round_half_up, wired_text
from .steps import as_dict, model_of, text_field
from .unset import js_parse_float, js_string, js_trim, js_truthy

OUTPUTS = ("text", "times", "srt", "speakers")
QWEN_ASR = "qwen-audio-4-asr"
# Its list says only JSON, yet its finished job has the times of each word. It needs no key for them.
_JOB_TIMES = "Elevenlabs-STT"
_LINK = re.compile(r"https://\S+", re.I)
# A finished job wants these keys of the first answer with every status check.
_JOB_KEYS = ("cost", "paymentSource", "isApiRequest", "fileName", "fileSize", "chargedDuration")


def output_of(node):
    saved = node.fields.get("output")
    return "text" if saved is None else js_trim(js_string(saved)) or "text"


def transcript_source(audio, url):
    """The sound to transcribe: the wired one, else the step's public link."""
    if audio:
        return audio
    link = "" if url is None else js_trim(js_string(url))
    if not link:
        raise NanoodleError("no audio input — wire a sound in, or give a public link to one", code="missing-input")
    if not _LINK.fullmatch(link):
        raise NanoodleError("the public link must start with https://", code="invalid-input")
    return link


def transcript_language(node):
    """The effective language after overrides and wires."""
    language = js_trim(text_field(node, "language")) or "auto"
    if model_of(node) != QWEN_ASR:
        return language
    if language.lower() != "auto":
        raise NanoodleError("Qwen Audio 4 ASR detects the language automatically. Set language to auto.",
                            code="invalid-setting")
    return "auto"


def transcript_fields(output, row, model):
    """The request keys that an output needs. Qwen returns only text, even without a catalog row."""
    if output not in OUTPUTS:
        raise NanoodleError("output must be one of %s — got %s" % (", ".join(OUTPUTS), json_text(output[:40])),
                            code="invalid-setting")
    if output == "text":
        return {}
    row = as_dict(row)
    listed, can, by_speaker = row.get("supported_parameters"), row.get("capabilities"), output == "speakers"
    timed = listed is None or "verbose_json" in (as_dict(listed).get("response_formats") or ())
    unavailable = (can and not as_dict(can).get("diarization")) if by_speaker else (
        not timed and row.get("id") != _JOB_TIMES)
    if model == QWEN_ASR or unavailable:
        raise NanoodleError("this model cannot return %s — set the output to text, or pick another model"
                            % ("who speaks" if by_speaker else "times"), code="invalid-setting")
    granularities = as_dict(listed).get("timestamp_granularities") or []
    if not by_speaker and "segment" in granularities:
        granularities = ["segment"]
    return {**({"response_format": "verbose_json"} if timed else {}),
            **({"timestamp_granularities": granularities} if granularities else {}),
            **({"diarize": True} if by_speaker else {})}


def transcript_job(answer, diarize=None):
    """The job that an answer names, as the status check wants it, or None when the answer is the transcript."""
    run_id = answer.get("run_id") or answer.get("runId")
    if not run_id or _plain_text(answer) is not None:
        return None
    job = {"runId": run_id, **{key: answer[key] for key in _JOB_KEYS if answer.get(key) is not None}}
    speakers = answer["diarize"] if answer.get("diarize") is not None else diarize
    return job if speakers is None else {**job, "diarize": speakers}


def _plain_text(answer):
    """The text of an answer, or None when it has none."""
    nested = as_dict(answer.get("data"))
    text = next((v for v in (answer.get("transcription"), answer.get("text"), nested.get("transcription"),
                             nested.get("text")) if v is not None), None)
    if text is None or is_deep(text):
        return None
    return js_string(text) if isinstance(text, list) else wired_text(text)


def _words_of(answer):
    """The words of an answer, or None when it has none."""
    if not isinstance(answer, list):
        return _plain_text(answer)
    texts = [_plain_text(reply) for _start, reply in answer]
    if all(text is None for text in texts):
        return None
    joined = ""
    for text in filter(None, (js_trim(text or "") for text in texts)):
        # Japanese and Chinese are written without spaces.
        joined += ("" if not joined or re.search("[\u3040-\u30ff\u3400-\u9fff。！？]\\Z", joined) else " ") + text
    return joined


def transcript_text(answer, output, none=None):
    """(an answer as the text that a step hands on, what was asked for and did not come or None). The answer is
    paid for, so its plain text stands in. A recording that went out in parts has a list of answers: (where the part
    begins, in seconds, the answer). ``none`` is the text of an answer without one. Without it that is an error."""
    by_speaker = output == "speakers"
    if by_speaker and isinstance(answer, list) and len(answer) > 1:
        return _speakers_by_part(answer, output)
    if output != "text":
        lines = _spoken_lines(answer, by_speaker)
        if by_speaker:
            if any(line["who"] is not None for line in lines):
                return _with_speakers(lines), None
        elif lines and all(math.isfinite(line["start"]) for line in lines):
            return (_subtitles if output == "srt" else _with_times)(lines), None
    text = _words_of(answer)
    if text is None and none is None:
        raise NanoodleError("no transcription in response", code="empty-result")
    if text is None or output == "text":
        return none if text is None else text, None
    return text, "speakers" if by_speaker else "times"


def _speakers_by_part(parts, output):
    """The model tells the speakers apart in each part on its own, so every part has a heading. A part in which nobody
    speaks costs the others nothing."""
    is_heard = any(_plain_text(reply) is not None or _spoken_lines(reply, True) for _start, reply in parts)
    texts = [transcript_text(reply, output, "" if is_heard else None) for _start, reply in parts]
    return ("\n\n".join("[Part %d, from %s]\n%s" % (i, _clock_text(math.floor(start)), text)
                        for i, ((start, _reply), (text, _missing)) in enumerate(zip(parts, texts), 1)),
            next((missing for _text, missing in texts if missing), None))


def _pieces(listed):
    """Segments or words in one shape, without the spaces and the empty ones among them."""
    pieces = []
    for item in listed if isinstance(listed, list) else ():
        item = as_dict(item)
        text = next((item[key] for key in ("text", "word") if item.get(key) is not None), "")
        if item.get("type") != "spacing" and not is_deep(item) and js_trim(js_string(text)):
            pieces.append({
                "start": js_parse_float(item.get("start")), "end": js_parse_float(item.get("end")),
                "text": js_trim(js_string(text)),
                "who": next((item[key] for key in ("speaker", "speaker_id", "speaker_label")
                             if item.get(key) is not None), None)})
    return pieces


def _lines_of_parts(parts, by_speaker):
    """The lines of all parts at their place in the recording. A part without times is one line."""
    own = [_spoken_lines(reply, by_speaker) for _start, reply in parts]
    if not any(own):
        return []
    lines = []
    for (start, reply), found in zip(parts, own):
        text = js_trim(_plain_text(reply) or "")
        for line in found or ([{"start": 0, "end": math.nan, "text": text, "who": None}] if text else ()):
            lines.append({**line, "start": line["start"] + start, "end": line["end"] + start})
    return lines


def _spoken_lines(answer, by_speaker):
    """The lines of an answer: its segments, or else its words put together. A finished job keeps both in
    ``metadata``."""
    if isinstance(answer, list):
        return _lines_of_parts(answer, by_speaker)
    found = next((part for part in (answer, as_dict(answer.get("data")), as_dict(answer.get("metadata")))
                  if part.get("segments") or part.get("words") or js_truthy(part.get("diarization"))), answer)
    for listed in (as_dict(found.get("diarization")).get("segments"), found.get("segments")):
        segments = _pieces(listed)
        if segments and (not by_speaker or any(segment["who"] is not None for segment in segments)):
            return segments
    lines = []
    for word in _pieces(found.get("words")):
        line = lines[-1] if lines else None
        if (line and line["who"] == word["who"] and not word["start"] - line["end"] > 1
                and not word["end"] - line["start"] > 6 and not re.search(r"[.!?。！？]\Z", line["text"])):
            # Japanese and Chinese are written without spaces, also around their commas.
            joined = (re.match(r"[,.!?;:%)、，。！？]", word["text"])
                      or re.search("[、，\u3040-\u30ff\u3400-\u9fff]\\Z", line["text"]))
            line["text"] += ("" if joined else " ") + word["text"]
            line["end"] = word["end"]
        else:
            lines.append(word)
    return lines


def _with_speakers(lines):
    """Speakers are numbered in the order in which they first speak."""
    known, turns = [], []
    for line in lines:
        if line["who"] not in known:
            known.append(line["who"])
        if turns and turns[-1][0] == line["who"]:
            turns[-1][1].append(line["text"])
        else:
            turns.append((line["who"], [line["text"]]))
    return "\n".join("Speaker %d: %s" % (known.index(who) + 1, " ".join(said)) for who, said in turns)


def _clock(seconds):
    ms = int(round_half_up(seconds * 1000))
    return ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000


def _clock_text(at):
    """14:32, and 1:02:07 from one hour on."""
    hours, minutes, seconds, _ms = _clock(at)
    return "%d:%02d:%02d" % (hours, minutes, seconds) if hours else "%d:%02d" % (minutes, seconds)


def _with_times(lines):
    return "\n".join("[%s] %s" % (_clock_text(line["start"]), line["text"]) for line in lines)


def _subtitles(lines):
    """SubRip. A line without an end lasts until the next one, and the last one for 3 seconds."""
    def stamp(at):
        return "%02d:%02d:%02d,%03d" % _clock(at)
    blocks = []
    for i, line in enumerate(lines):
        end = line["end"]
        if not math.isfinite(end):
            end = lines[i + 1]["start"] if i + 1 < len(lines) else line["start"] + 3
        blocks.append("%d\n%s --> %s\n%s" % (i + 1, stamp(line["start"]), stamp(end), line["text"]))
    return "\n\n".join(blocks) + "\n"
