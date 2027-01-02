"""Cut a piece out of a common WAV file as 16-bit WAV, without another program, and how good such a piece has to be."""

import math
import struct
import sys
from array import array
from typing import NamedTuple

from .errors import NanoodleError
from .fields import number_of, round_half_up
from .inline_images import INLINE_IMAGE_BUDGET

MIN_SECONDS = 0.05
DEFAULT_TRIM_SECONDS = 30
# What models that listen to speech take: mono at this rate, which is small to send.
SPEECH_RATE = 16000
# The most characters that a cut may have as a data: URL: in a file, and inside a request.
MOST_CHARS = {"full": 256 * 1024 * 1024 * 4 / 3, "fit": INLINE_IMAGE_BUDGET}
# A cut for speech that is longer than this many seconds is small from the start.
LONG_SPEECH = 600
# (format, bits) -> (array type, value of silence, full scale). 1 is whole numbers, 3 is floating point.
_SAMPLES = {(1, 8): ("B", 128, 128.0), (1, 16): ("h", 0, 32768.0), (1, 32): ("i", 0, 2147483648.0),
            (3, 32): ("f", 0, 1.0), (3, 64): ("d", 0, 1.0)}
_CHUNK = 1 << 15    # samples between two looks at whether the run was stopped


def sound_for(takers):
    """The sound a Trim or Extract audio step writes, from the types of the steps that take it: the clip's own rate with
    up to two channels ("full"), for listening, saving and steps that work here. A request gets a smaller copy
    (fitted_sound.py). "speech" is the same, but small when it is long. A game carries its sound inside it, so there it
    has to "fit"."""
    if "game" in takers:
        return "fit"
    return "speech" if takers and {"transcribe", "llm", "lipsync"}.issuperset(takers) else "full"


class Copy(NamedTuple):
    """One way to write a sound, and the characters that it then takes in a request."""

    rate: int
    channels: int
    chars: float


def copies(seconds, rate, channels):
    """The ways to write so many seconds of a sound, the best one first: as they are, then in mono."""
    mono = [(low, 1) for low in (min(rate, 44100), 24000, SPEECH_RATE) if low <= rate]
    return [Copy(*way, seconds * way[0] * way[1] * 2 * 4 / 3 + 100) for way in ((rate, channels), *mono)]


def that_fits(ways, room):
    """The best of these copies with at most this many characters, else the smallest."""
    return next((way for way in ways if way.chars <= room), ways[-1])


def _quality_of(seconds, rate, channels, sound):
    """(rate, channels) for so many seconds of a clip. ``sound`` is a rate in Hz for mono, or a word of sound_for."""
    if not isinstance(sound, str) or (sound == "speech" and seconds > LONG_SPEECH):
        return SPEECH_RATE if isinstance(sound, str) else sound, 1
    return that_fits(copies(seconds, rate, channels), MOST_CHARS.get(sound, MOST_CHARS["full"]))[:2]


def piece(start, length, duration, default=None):
    """(start, seconds) of the part to take. ``seconds`` is None for "to the end" of a clip
    whose duration nobody knows. No ``length`` means ``default``, or all the rest."""
    if duration is not None and start >= duration:
        raise NanoodleError(
            "the start point (%gs) is past the end of this clip, which is only %.1fs long — pick an earlier start"
            % (round_half_up(start * 10) / 10, duration), code="media-failed")
    seconds = length if length > 0 else default
    if duration is None:
        return start, seconds
    start = min(start, max(0, duration - MIN_SECONDS))
    left = duration - start
    return start, max(MIN_SECONDS, left if seconds is None else min(seconds, left))


def cut_length(ntype, start, length, whole):
    """How long the piece of a step will be, of a sound of ``whole`` seconds."""
    asked = number_of(length) or 0
    return min(asked if asked > 0 else DEFAULT_TRIM_SECONDS if ntype == "trim" else math.inf,
               max(0, whole - max(0, number_of(start) or 0)))


def _find_samples(data):
    """(array type, silence, scale, channels, rate, raw samples), or None for a WAV of another kind."""
    kind, at = None, 12
    while at + 8 <= len(data):
        name, size = struct.unpack_from("<4sI", data, at)
        body = at + 8
        if name == b"fmt ":
            if size < 16 or body + 16 > len(data):
                return None
            code, channels, rate, _bytes, _align, bits = struct.unpack_from("<HHIIHH", data, body)
            kind = _SAMPLES.get((code, bits))
        elif name == b"data":
            if kind is None or not channels or not rate:
                return None
            # A header may claim more than the file holds, and one that was streamed says 0.
            return (*kind, channels, rate, memoryview(data)[body:body + size if size else None])
        at = body + size + size % 2
    return None


def header(byte_count, rate, channels):
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + byte_count, b"WAVE", b"fmt ", 16, 1, channels, rate,
                       rate * channels * 2, channels * 2, 16, b"data", byte_count)


def _read(data):
    return _find_samples(data) if data[:4] == b"RIFF" and data[8:12] == b"WAVE" else None


def about(data, *, pcm_only=False):
    """(seconds, rate, channels) of a common WAV file. ``pcm_only`` excludes floating point samples."""
    found = _read(data)
    if found is None:
        return None
    kind, _silence, _scale, channels, rate, raw = found
    if pcm_only and kind in ("f", "d"):
        return None
    return len(raw) // (struct.calcsize(kind) * channels) / rate, rate, channels


def seconds_of(data):
    """How long a common WAV file is, None for any other."""
    found = about(data)
    return found and found[0]


def head_of(path):
    """(rate, channels) in the header of a WAV that ffmpeg wrote."""
    with open(path, "rb") as f:
        channels, rate = struct.unpack_from("<HI", f.read(28), 22)
    return rate, channels


def cut(data, start, length, sound, default=None, check_cancel=lambda: None, on_reduced=lambda rate: None):
    """The piece as WAV bytes, or None when ffmpeg has to read this file. ``sound`` is a rate in Hz for mono, or a word of
    sound_for. ``on_reduced(rate)`` is told when a "full" cut is too long for that and becomes mono."""
    found = _read(data)
    if found is None or sys.byteorder != "little":
        return None
    kind, silence, scale, channels, source_rate, raw = found
    if isinstance(sound, str) and channels > 2:
        return None     # ffmpeg knows how to mix them down to two
    width = struct.calcsize(kind) * channels
    total = len(raw) // width
    start, seconds = piece(start, length, total / source_rate, default)
    first = math.floor(start * source_rate)
    count = min(max(1, math.floor(seconds * source_rate)), total - first)
    samples = raw[first * width:(first + count) * width].cast(kind)

    rate, kept = _quality_of(count / source_rate, source_rate, channels, sound)
    if kept < channels and sound == "full":
        on_reduced(rate)
    own = rate == source_rate and kept == channels
    if own and kind == "h":
        return header(samples.nbytes, source_rate, channels) + samples.tobytes()
    step = source_rate / rate
    wanted = count * channels if own else max(1, math.floor(count / step))
    share = scale * (1 if own else channels)

    def mean_at(i):
        """Linear between the two nearest moments, over the mean of the channels."""
        at = i * step
        left = int(at)
        weight = at - left
        value = sum(samples[left * channels:(left + 1) * channels])
        if weight:
            right = min(count - 1, left + 1)
            value += (sum(samples[right * channels:(right + 1) * channels]) - value) * weight
        return value

    out = bytearray()
    for begin in range(0, wanted, _CHUNK):
        check_cancel()
        block = array("f")      # as JavaScript holds them, which decides what is halfway between two numbers
        places = range(begin, min(wanted, begin + _CHUNK))
        for value in samples[places.start:places.stop] if own else map(mean_at, places):
            value = value / share - silence / scale
            block.append(-1.0 if value < -1 else 1.0 if value > 1 else value if value == value else 0.0)
        out += array("h", [min(32767, math.floor(value * 32768 + 0.5)) for value in block]).tobytes()
    return header(len(out), rate, channels if own else 1) + bytes(out)
