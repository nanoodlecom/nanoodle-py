"""Cut a piece out of a common WAV file as 16-bit WAV, without another program."""

import math
import struct
import sys

from .errors import NanoodleError
from .fields import round_half_up
from .inline_images import INLINE_IMAGE_BUDGET

MIN_SECONDS = 0.05
# What models that listen to speech take: mono at this rate, which is small to send.
SPEECH_RATE = 16000
# The most bytes of WAV that keep the clip's own sound: "full" for a file, "fit" to go out inside a request.
OWN_SOUND_BYTES = {"full": 256 * 1024 * 1024, "fit": math.floor(INLINE_IMAGE_BUDGET * 3 / 4)}
# (format, bits) -> (array type, value of silence, full scale). 1 is whole numbers, 3 is floating point.
_SAMPLES = {(1, 8): ("B", 128, 128.0), (1, 16): ("h", 0, 32768.0), (1, 32): ("i", 0, 2147483648.0),
            (3, 32): ("f", 0, 1.0), (3, 64): ("d", 0, 1.0)}
_CHUNK = 1 << 15    # samples between two looks at whether the run was stopped


def sound_for(takers):
    """The sound a Trim or Extract audio step writes, from the types of the steps that take it: a rate in Hz for
    mono, or a key of OWN_SOUND_BYTES. Steps that work here, and a result that nobody takes, get the clip's own
    rate with up to two channels."""
    if {"transcribe", "llm", "lipsync"} & set(takers):
        return SPEECH_RATE
    return "fit" if set(takers) - {"trim", "mixaudio", "soundtrack", "vlettering"} else "full"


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
            # A header may claim more than the file holds.
            return (*kind, channels, rate, memoryview(data)[body:body + size])
        at = body + size + size % 2
    return None


def _header(byte_count, rate, channels):
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + byte_count, b"WAVE", b"fmt ", 16, 1, channels, rate,
                       rate * channels * 2, channels * 2, 16, b"data", byte_count)


def _read(data):
    return _find_samples(data) if data[:4] == b"RIFF" and data[8:12] == b"WAVE" else None


def seconds_of(data):
    """How long a common WAV file is, None for any other."""
    found = _read(data)
    if found is None:
        return None
    kind, _silence, _scale, channels, rate, raw = found
    return len(raw) // (struct.calcsize(kind) * channels) / rate


def cut(data, start, length, sound, default=None, check_cancel=lambda: None):
    """The piece as WAV bytes, or None when ffmpeg has to read this file. ``sound`` as in sound_for: the clip's
    own sound when that is no more than allowed, else mono at another rate."""
    found = _read(data)
    if found is None or sys.byteorder != "little":
        return None
    kind, silence, scale, channels, source_rate, raw = found
    most = OWN_SOUND_BYTES.get(sound)
    if most and channels > 2:
        return None     # ffmpeg knows how to mix them down to two
    width = struct.calcsize(kind) * channels
    total = len(raw) // width
    start, seconds = piece(start, length, total / source_rate, default)
    first = math.floor(start * source_rate)
    count = min(max(1, math.floor(seconds * source_rate)), total - first)
    samples = raw[first * width:(first + count) * width].cast(kind)

    own = most is not None and count * channels * 2 <= most
    if own and kind == "h":
        return _header(samples.nbytes, source_rate, channels) + samples.tobytes()
    rate = source_rate if own else SPEECH_RATE if most else sound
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
        block = []
        places = range(begin, min(wanted, begin + _CHUNK))
        for value in samples[places.start:places.stop] if own else map(mean_at, places):
            value = value / share - silence / scale
            value = -1.0 if value < -1 else 1.0 if value > 1 else value if value == value else 0.0
            block.append(min(32767, math.floor(value * 32768 + 0.5)))
        out += struct.pack("<%dh" % len(block), *block)
    return _header(len(out), rate, channels if own else 1) + bytes(out)
