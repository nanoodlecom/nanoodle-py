"""Sound files as they are on disk: the samples of a WAV and the frames of an MP3, and several files as one, without
another round of compression where they are alike.
"""

import os
import struct
from typing import NamedTuple

from . import wav
from .errors import NanoodleError
from .inline_images import INLINE_IMAGE_BUDGET
from .media import is_data_url
from .sound_length import frame_at, held_seconds, open_mp3

_JOIN_RATE = 48000


# ---- MP3 ----------------------------------------------------------------------------

def mp3_frames(data):
    """(the head of an MP3, its frames as bytes), or None."""
    mp3 = open_mp3(data)
    frames = [data[begin:end] for begin, end in mp3.frames()] if mp3 else None
    return (mp3.head, frames) if frames else None


def _mp3_file(sounds):
    """The frames of several MP3s, with a first one that tells players how long it all is and where to find a place in
    it."""
    frames = [frame for _head, own in sounds for frame in own]
    mark, head = sounds[0][0].tag_place(), bytearray(frames[0][:4])
    head[1] |= 1    # no checksum
    for kbps in range(1, 15):
        head[2] = kbps << 4 | head[2] & 12
        if frame_at(head, 0).size >= mark + 116:
            break
    top = bytearray(frame_at(head, 0).size)
    size = len(top) + sum(map(len, frames))
    top[:4] = head
    struct.pack_into(">4sIII", top, mark, b"Info", 7, len(frames), size)    # 7: frames, bytes and places follow
    done, at = 0, len(top)
    for i in range(100):
        while done < i * len(frames) // 100:
            at, done = at + len(frames[done]), done + 1
        top[mark + 16 + i] = min(255, at * 256 // size)
    return b"".join((top, *frames))


# ---- what a request can hold ----------------------------------------------------------

# The longest sound that fits into a request at all.
LONGEST_SOUND = INLINE_IMAGE_BUDGET / (wav.SPEECH_RATE * 2 * 4 / 3)


def fits_alone(seconds):
    return seconds is not None and 0 < seconds <= LONGEST_SOUND


def least_sound(url, seconds=None):
    """The fewest characters that this sound can go out in. When its bytes do not say how long it is, it counts as small:
    it is measured before the run."""
    if not is_data_url(url) or not url.partition(",")[2]:
        return 0
    seconds = held_seconds(url) if seconds is None else seconds
    if seconds is None:
        return 0
    return min(len(url), wav.copies(seconds, wav.SPEECH_RATE, 1)[-1].chars) if fits_alone(seconds) else len(url)


# ---- several files as one -----------------------------------------------------------

class _Wav(NamedTuple):
    head: bytes     # its fmt chunk
    channels: int
    data: bytes


def _wav_parts(data):
    """The format and the samples of a WAV, or None. A header may claim more than there is."""
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None
    head, at = None, 12
    while at + 8 <= len(data):
        name, size = struct.unpack_from("<4sI", data, at)
        if name == b"fmt " and size >= 16:
            head = data[at:at + 8 + size]
        if name == b"data":     # a streamed WAV may state no size
            samples = data[at + 8:at + 8 + size if size else None]
            return head and _Wav(head, struct.unpack_from("<H", head, 10)[0], samples)
        at += 8 + size + size % 2
    return None


def _wav_file(head, pieces):
    size = sum(map(len, pieces))
    return b"".join((b"RIFF", struct.pack("<I", 12 + len(head) + size), b"WAVE", head, b"data", struct.pack("<I", size),
                     *pieces))


def _decoded_together(sounds, ra):
    """Sounds of different kinds as one WAV. A sound with one channel is as loud in both."""
    from .local_media import _ffmpeg, _write_bytes, work_folder
    decoded = []
    with work_folder() as folder:
        for i, (data, _mime) in enumerate(sounds):
            path = _write_bytes(folder, "sound%d" % i, data, "")
            out = os.path.join(folder, "decoded.wav")
            _ffmpeg(["-i", path, "-map", "0:a:0",
                     "-af", "aformat=sample_fmts=s16:sample_rates=%d:channel_layouts=mono|stereo" % _JOIN_RATE,
                     "-c:a", "pcm_s16le", "-fflags", "+bitexact", "-f", "wav", out], **ra)
            with open(out, "rb") as f:
                decoded.append(_wav_parts(f.read()))
    channels, pieces = max(sound.channels for sound in decoded), []
    for sound in decoded:
        samples = sound.data[:len(sound.data) // 2 * 2]
        if sound.channels < channels:
            both = bytearray(2 * len(samples))
            once, twice = memoryview(samples).cast("h"), memoryview(both).cast("h")
            twice[0::2] = twice[1::2] = once
            samples = both
        pieces.append(samples)
    return wav.header(sum(map(len, pieces)), _JOIN_RATE, channels) + b"".join(pieces)


def join_sounds(sounds, ra):
    """Sounds one after another as one file. ``sounds`` and the result: (bytes, type). MP3s and WAVs that match are put
    together as they are. Others are decoded and become a WAV. What nothing here can read is still all handed on, one file
    behind the other."""
    if len(sounds) == 1:
        return sounds[0]
    wavs = [_wav_parts(data) for data, _mime in sounds]
    if all(wavs) and len({sound.head for sound in wavs}) == 1:
        return _wav_file(wavs[0].head, [sound.data for sound in wavs]), "audio/wav"
    mp3s = [None if sound else mp3_frames(data) for sound, (data, _mime) in zip(wavs, sounds)]
    if all(mp3s) and len({(head.rate, head.first, head.mono) for head, _frames in mp3s}) == 1:
        return _mp3_file(mp3s), "audio/mpeg"
    try:
        return _decoded_together(sounds, ra), "audio/wav"
    except NanoodleError as error:
        if error.code not in ("missing-tool", "media-failed"):
            raise
        return b"".join(data for data, _mime in sounds), sounds[0][1]
