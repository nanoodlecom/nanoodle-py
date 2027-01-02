"""A recording that cannot go to a Transcribe model in one request goes in parts, cut where it is quiet, one paid request
each: 15 minutes of Opus in an OGG file for the models that read it, else under two minutes of 16 kHz WAV.
"""

import array
import hashlib
import math
import os
import re
from functools import reduce
from operator import add
from typing import NamedTuple

from . import wav
from .errors import NanoodleError
from .fields import number_of, round_half_up
from .local_media import _ffmpeg, _write_bytes, sound_seconds, work_folder
from .media import TRANSCRIBE_MAX_BYTES, is_data_url, media_bytes, sniff_mime
from .paid_parts import MOST_PARTS
from .sound_length import heard_seconds, stated_seconds
from .steps import as_dict
from .transcript import QWEN_ASR
from .wav import SPEECH_RATE

# Models that were tried with Opus in an OGG file and read it.
_READS_OGG = re.compile(r"nvidia/parakeet-tdt|gemini-transcribe-1\Z|voxtral-mini-transcribe|qwen/qwen3-asr-"
                        r"|elevenlabs/scribe-v3\Z|Whisper-Large-V3\Z|whisper-1\Z|microsoft/mai-transcribe-2\.5\Z")
# These refuse a kind of file that their catalog row does not list.
_ONLY_LISTED = re.compile("meta/muse-voice-transcribe|qwen/qwen3-asr-|voxtral-")
# Small files normally skip a duration check. Qwen also has a minimum.
_MEASURED_BYTES = 400000
_OGG_SECONDS, _WAV_SECONDS = 15 * 60, 110
# The most time that a cut may move to where it is quiet, half of it to either side.
_GIVE_SECONDS = 20
# Long enough for ten hours of sound on a slow computer.
_DECODE_S = 600
_TRY_S = 20
_KINDS = {"mpeg": "MP3", "mp4": "M4A", "opus": "OGG"}


def kind_of(mime):
    """What kind of sound file a media type names, as the catalog spells it, or ""."""
    found = re.search("wav|mpeg|mp3|ogg|opus|flac|webm|aac|m4a|mp4", mime or "")
    return _KINDS.get(found[0], found[0].upper()) if found else ""


def sound_type(data, mime=""):
    """The media type of a sound to send: the one it comes with, or else what its first bytes show. "" when neither
    tells."""
    both = (mime, sniff_mime(data))
    return next(filter(kind_of, both), None) or next((one for one in both if re.match("(?:audio|video)/.", one or "")), "")


def _longest(row):
    return number_of(as_dict(as_dict(row).get("supported_parameters")).get("max_duration_seconds")) or math.inf


class _QwenLimits(NamedTuple):
    minimum: float
    maximum: float
    size: int


def _qwen_limits(row):
    """Qwen accepts up to 4 MiB including the form. The catalog can tighten any of these limits."""
    params = as_dict(as_dict(row).get("supported_parameters"))

    def limit(name, default):
        value = number_of(params.get(name))
        return value if value is not None and value > 0 else default

    # Leave at least 1 KiB for the fixed field names, values and boundaries.
    size = min(TRANSCRIBE_MAX_BYTES, math.floor(min(4, limit("max_file_size_mb", 4)) * 1048576),
               math.floor(min(4, limit("max_request_body_mb", 4)) * 1048576) - 1024)
    return _QwenLimits(max(1, limit("min_duration_seconds", 1)), min(300, limit("max_duration_seconds", 300)), size)


def _cannot_fit():
    return NanoodleError("Qwen Audio 4 ASR cannot fit this recording into its upload limits. "
                         "Trim the audio or choose another model.", code="unsupported-model-input")


def _check_minimum(seconds, limits):
    if seconds < limits.minimum:
        raise NanoodleError("Qwen Audio 4 ASR needs at least %g second%s of audio."
                            % (limits.minimum, "" if limits.minimum == 1 else "s"), code="unsupported-model-input")


class Plan(NamedTuple):
    """How a recording goes out: ``length`` and ``give`` in seconds."""

    count: int
    length: float
    give: float
    ogg: bool


def parts_of(seconds, model, row, ogg):
    ogg = bool(ogg and _READS_OGG.match(model))
    limits = _qwen_limits(row) if model == QWEN_ASR else None
    if limits:
        _check_minimum(seconds, limits)
        most = min(_WAV_SECONDS, limits.maximum, ((limits.size - 44) // 2) / SPEECH_RATE)
        if most < limits.minimum:
            raise _cannot_fit()
    else:
        most = min(_OGG_SECONDS if ogg else _WAV_SECONDS, _longest(row))
    give = min(_GIVE_SECONDS, most / 10) if seconds > most else 0
    count = math.ceil(seconds / (most - give) - 1e-9) if give else 1
    if limits:
        # A tight range may leave room for fewer cuts, or no room to shift a cut.
        count = min(count, math.floor(seconds / limits.minimum))
        if seconds / count > most:
            raise _cannot_fit()
        give = max(0, min(give, most - seconds / count, seconds / count - limits.minimum))
    return Plan(count, seconds / count, give, ogg)


def goes_in_parts(model, row, mime, size, seconds):
    """Can this file not go out as it is? ``seconds`` is None when nobody knows it."""
    kind, listed = kind_of(mime), as_dict(as_dict(row).get("supported_parameters")).get("supported_formats")
    if model == QWEN_ASR:
        limits = _qwen_limits(row)
        return kind != "WAV" or size > limits.size or (seconds or 0) > limits.maximum
    unread = kind and _ONLY_LISTED.match(model) and isinstance(listed, list) and listed and kind not in listed
    return size > TRANSCRIBE_MAX_BYTES or (seconds or 0) > _longest(row) or bool(unread)


def limits_matter(model, size):
    """Is it worth fetching a missing list? Qwen's upload rules also work without a list."""
    return size > _MEASURED_BYTES or _ONLY_LISTED.match(model) is not None


def request_count(seconds, model, row, mime, size):
    """How many uploads to expect, assuming Opus is available."""
    if model == QWEN_ASR:
        _check_minimum(seconds, _qwen_limits(row))
    return parts_of(seconds, model, row, True).count if goes_in_parts(model, row, mime, size, seconds) else 1


def check_count(count, seconds):
    """Refuse a recording that would take too many requests."""
    if count > MOST_PARTS:
        raise NanoodleError(
            "This recording is too long for this model: %d minutes, and at most %d go in one run. Shorten it with Trim "
            "audio, or choose another model." % (math.ceil(seconds / 60), math.floor(MOST_PARTS * seconds / count / 60)),
            code="unsupported-model-input")


def check_held_recording(url, model, row, seconds=None):
    """The same for a file that the graph holds. Without ``seconds``, as far as its bytes tell how long it plays."""
    if not is_data_url(url) or (model != QWEN_ASR and len(url) <= TRANSCRIBE_MAX_BYTES):
        return
    data = media_bytes(url)
    seconds = seconds or stated_seconds(data, only_sound=model == QWEN_ASR)
    if seconds is None:
        return
    mime = "audio/wav" if model == QWEN_ASR and wav.about(data, pcm_only=True) else None
    check_count(request_count(seconds, model, row, mime, len(data)), seconds)


def _quiet_place(samples):
    """The middle of the quietest third of a second. Of several that are as quiet, the one nearest to the middle of the
    samples."""
    step = SPEECH_RATE // 20
    loud = [sum(one * one for one in samples[at:at + step]) / 2 ** 30 / step
            for at in range(0, len(samples) - step + 1, step)]
    best, least, far = len(samples) // 2, math.inf, math.inf
    for i in range(len(loud) - 5):
        total = max(1e-7, reduce(add, loud[i:i + 6]))   # below that everything counts as silence
        off = abs(i + 3 - len(loud) / 2)
        if (total, off) < (least, far):
            least, far, best = total, off, (i + 3) * step
    return best


class _Decoded:
    """A recording as ffmpeg decodes it, once and into a file, so that an hour of it takes no memory."""

    def __init__(self, data, url, folder, ra):
        path = _write_bytes(folder, "sound", data, url)
        try:
            _ffmpeg(["-i", path, "-map", "0:a:0", "-ac", "1", "-ar", str(SPEECH_RATE), "-c:a", "pcm_s16le", "-f", "s16le",
                     path + ".raw"], timeout=_DECODE_S, **ra)
        except NanoodleError as error:
            raise error if error.code != "media-failed" else NanoodleError(
                "Couldn’t read this sound. Use an MP3 or WAV file.", code="media-failed") from None
        self._path = path + ".raw"
        # Without the silence that fills the last packet.
        self.seconds = min(os.path.getsize(self._path) / 2 / SPEECH_RATE, heard_seconds(data))

    def read(self, first, count):
        with open(self._path, "rb") as f:
            f.seek(first * 2)
            data = f.read(count * 2)
        return data[:len(data) // 2 * 2]


class _Wav:
    """A WAV without ffmpeg."""

    def __init__(self, data, check_cancel):
        self._data, self._check = data, check_cancel
        self.seconds = wav.seconds_of(data)

    def read(self, first, count):
        cut = wav.cut(self._data, first / SPEECH_RATE, count / SPEECH_RATE, SPEECH_RATE, None, self._check)
        return cut[len(wav.header(0, SPEECH_RATE, 1)):]


def _open_recording(data, url, folder, ra):
    """Any recording as mono at 16 kHz: ``seconds``, and ``read(first sample, count)``."""
    try:
        return _Decoded(data, url, folder, ra)
    except NanoodleError as error:
        if error.code != "missing-tool" or wav.about(data) is None:
            raise
        return _Wav(data, ra["cancel_check"])


def _to_ogg(source, path, **options):
    _ffmpeg([*source, "-c:a", "libopus", "-b:a", "24k", "-vbr", "constrained", "-frame_duration", "20",
             "-map_metadata", "-1", "-f", "ogg", path], **options)


def _writes_ogg(folder, ra):
    """Can this computer write Opus?"""
    try:
        _to_ogg(["-f", "lavfi", "-i", "anullsrc=r=%d:cl=mono" % SPEECH_RATE, "-t", "0.1"],
                os.path.join(folder, "try.ogg"), timeout=_TRY_S, **ra)
        return True
    except NanoodleError:
        ra["cancel_check"]()
        return False


def transcribe_in_parts(engine, node, data, mime, url, row, fields, ask):
    """Send a file that a Transcribe model does not take as it is, in parts: [(where the part starts, in seconds, the
    answer), ...], or None when it goes as it is.

    ``row``: the model's catalog row. ``fields``: what else the request says. ``ask(data, mime, job)`` buys the
    transcript of one part, or waits for the ``job`` that it became, which needs no file.
    """
    model, ra = fields["model"], engine.program_limits()
    if model == QWEN_ASR:
        # A data URL or server can label float WAV or even FLAC as WAV.
        pcm = wav.about(data, pcm_only=True)
        mime, seconds = ("audio/wav", pcm[0]) if pcm else ("", None)
        if pcm:
            _check_minimum(seconds, _qwen_limits(row))
    else:
        measured = len(data) > TRANSCRIBE_MAX_BYTES or (len(data) > _MEASURED_BYTES and _longest(row) < math.inf)
        seconds = sound_seconds(data, url, ra) if measured else None
    if not goes_in_parts(model, row, mime, len(data), seconds):
        return None
    with work_folder() as folder:
        sound = _open_recording(data, url, folder, ra)
        plan = parts_of(sound.seconds, model, row, _READS_OGG.match(model) and _writes_ogg(folder, ra))
        check_count(plan.count, sound.seconds)

        def cut(i):
            """The first sample of a part: always the same place, so a part can be made again."""
            if i <= 0 or i >= plan.count:
                return 0 if i <= 0 else round_half_up(sound.seconds * SPEECH_RATE)
            if not plan.give:
                return round_half_up(i * plan.length * SPEECH_RATE)
            first = round_half_up((i * plan.length - plan.give / 2) * SPEECH_RATE)
            return first + _quiet_place(array.array("h", sound.read(first, round_half_up(plan.give * SPEECH_RATE))))

        def make(i, start, end):
            samples = sound.read(start, end - start)
            made = wav.header(len(samples), SPEECH_RATE, 1) + samples
            if model == QWEN_ASR:
                duration = len(samples) / 2 / SPEECH_RATE
                _check_minimum(duration, _qwen_limits(row))
                if goes_in_parts(model, row, "audio/wav", len(made), duration):
                    raise _cannot_fit()
            if not plan.ogg:
                return made, "audio/wav"
            path = _write_bytes(folder, "part%d" % (i + 1), made)
            _to_ogg(["-i", path], path + ".ogg", timeout=_DECODE_S, **ra)
            with open(path + ".ogg", "rb") as f:
                return f.read(), "audio/ogg"

        def send(i, job):
            start = cut(i)
            part = (None, None) if job else make(i, start, cut(i + 1))
            engine.check_cancel()
            return [start / SPEECH_RATE, ask(*part, job)]

        def step(i):
            if plan.count > 1:
                engine.note_going(node, "transcribing part %d/%d…" % (i + 1, plan.count))
        return engine.in_parts(node, ["transcribe", hashlib.sha256(data).hexdigest(), fields, plan], plan.count, send,
                               lambda parts, _replace: parts, shared=True, step=step)
