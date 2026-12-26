"""Sound files as they are on disk: the samples of a WAV and the frames of an MP3, and several files as one, without
another round of compression where they are alike.
"""

import os
import struct
from typing import NamedTuple

from . import mp4cat, wav
from .errors import NanoodleError
from .inline_images import INLINE_IMAGE_BUDGET
from .media import is_data_url, media_bytes, sniff_mime

_JOIN_RATE = 48000
# How far to look for the first frame, and past something that is none.
_MP3_SEARCH = 65536
_KBPS_1 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)
_KBPS_2 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0)


# ---- MP3 ----------------------------------------------------------------------------

class _Frame(NamedTuple):
    """What an MP3 frame says about itself. ``first``: MPEG 1, whose frames are twice as long."""

    rate: int
    samples: int
    first: bool
    mono: bool
    size: int

    def tag_place(self):
        """Where the frame that describes a file has its mark."""
        return 4 + (17 if self.mono else 32) if self.first else 4 + (9 if self.mono else 17)


class _Mp3(NamedTuple):
    head: _Frame
    silence: int    # samples that the encoder put around the sound
    frames: list


def _frame_at(data, at):
    """The frame that begins here, or None."""
    if at + 4 > len(data) or data[at] != 0xff or data[at + 1] & 0xe6 != 0xe2:   # the marker of an MPEG frame, Layer III
        return None
    version = data[at + 1] >> 3 & 3
    first = version == 3
    kbps = (_KBPS_1 if first else _KBPS_2)[data[at + 2] >> 4]
    hz = (44100, 48000, 32000, 0)[data[at + 2] >> 2 & 3]
    if version == 1 or not kbps or not hz:
        return None
    rate, samples = (hz, 1152) if first else (hz // 2 if version == 2 else hz // 4, 576)
    return _Frame(rate, samples, first, data[at + 3] >> 6 == 3,
                  samples // 8 * kbps * 1000 // rate + (data[at + 2] >> 1 & 1))


def _silence(data, mark):
    """The samples that an encoder put around the sound, as the frame that describes the file has them behind its own
    fields."""
    flags = data[mark + 7]
    own = mark + 8 + sum(size for bit, size in ((1, 4), (2, 4), (4, 100), (8, 4)) if flags & bit)
    if data[own:own + 2] not in (b"LA", b"La"):     # LAME, or Lavf and Lavc of ffmpeg
        return 0
    a, b, c = data[own + 21:own + 24]
    return (a << 4 | b >> 4) + ((b & 15) << 8 | c)


def _mp3_of(data):
    """The frames of an MP3, or None. A first frame that only describes the file is left out."""
    at = 0
    if data[:3] == b"ID3" and len(data) > 10:
        at = 10 + (data[6] << 21 | data[7] << 14 | data[8] << 7 | data[9]) + (10 if data[5] & 16 else 0)

    def alike(one, other):
        return one is not None and other is not None and one[:3] == other[:3]
    head = None
    for at in range(at, min(len(data), at + _MP3_SEARCH)):
        found = _frame_at(data, at)
        if found and alike(found, _frame_at(data, at + found.size)):
            head = found
            break
    if head is None:
        return None
    mark = at + head.tag_place()
    is_tagged = data[mark:mark + 4] in (b"Xing", b"Info")
    silence = _silence(data, mark) if is_tagged else 0
    if is_tagged or data[at + 36:at + 40] == b"VBRI":
        at += head.size
    frames, lost = [], 0
    while at < len(data) and lost < _MP3_SEARCH:
        frame = _frame_at(data, at)
        if not alike(head, frame) or at + frame.size > len(data):
            at, lost = at + 1, lost + 1
            continue
        frames.append(data[at:at + frame.size])
        at, lost = at + frame.size, 0
    return _Mp3(head, silence, frames) if frames else None


def _mp3_file(sounds):
    """The frames of several MP3s, with a first one that tells players how long it all is and where to find a place in
    it."""
    frames = [frame for sound in sounds for frame in sound.frames]
    mark, head = sounds[0].head.tag_place(), bytearray(frames[0][:4])
    head[1] |= 1    # no checksum
    for kbps in range(1, 15):
        head[2] = kbps << 4 | head[2] & 12
        if _frame_at(head, 0).size >= mark + 116:
            break
    top = bytearray(_frame_at(head, 0).size)
    size = len(top) + sum(map(len, frames))
    top[:4] = head
    struct.pack_into(">4sIII", top, mark, b"Info", 7, len(frames), size)    # 7: frames, bytes and places follow
    done, at = 0, len(top)
    for i in range(100):
        while done < i * len(frames) // 100:
            at, done = at + len(frames[done]), done + 1
        top[mark + 16 + i] = min(255, at * 256 // size)
    return b"".join((top, *frames))


# ---- how long a file plays ----------------------------------------------------------

def _ogg_seconds(data):
    """How long an OGG file with Opus or Vorbis plays: its last page counts the samples."""
    if len(data) < 27:
        return None
    at = 27 + data[26]      # the first packet, behind the header of its page
    is_opus = data[at:at + 8] == b"OpusHead"
    if at + 19 > len(data) or not (is_opus or data[at + 1:at + 7] == b"vorbis"):
        return None
    last = max(0, data.rfind(b"OggS", 0, len(data) - 23))
    samples, = struct.unpack_from("<q", data, last + 6)
    if is_opus:
        samples -= struct.unpack_from("<H", data, at + 10)[0]
    rate = 48000 if is_opus else struct.unpack_from("<I", data, at + 12)[0]
    return samples / rate if samples > 0 and rate else None


def stated_seconds(data):
    """How long a WAV, an MP3, an MP4, a FLAC or an OGG plays, as its own bytes say. None when they do not, and for any
    other file."""
    kind = sniff_mime(data)
    if kind == "audio/wav":
        return wav.seconds_of(data)
    if mp4cat.is_mp4(data):
        return mp4cat.seconds_of(data)
    if kind == "audio/flac" and len(data) >= 26:
        rate = int.from_bytes(data[18:21], "big") >> 4
        return ((data[21] & 15) * 2 ** 32 + int.from_bytes(data[22:26], "big")) / rate or None if rate else None
    if data[:4] == b"OggS":
        return _ogg_seconds(data)
    mp3 = _mp3_of(data)
    return mp3 and max(1, len(mp3.frames) * mp3.head.samples - mp3.silence) / mp3.head.rate


# The longest sound that fits into a request at all.
LONGEST_SOUND = INLINE_IMAGE_BUDGET / (wav.SPEECH_RATE * 2 * 4 / 3)


def held_seconds(url):
    """The same for a data: URL. What is wrong with a damaged one, its step says."""
    try:
        return stated_seconds(media_bytes(url))
    except NanoodleError:
        return None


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
    mp3s = [None if sound else _mp3_of(data) for sound, (data, _mime) in zip(wavs, sounds)]
    if all(mp3s) and len({(sound.head.rate, sound.head.first, sound.head.mono) for sound in mp3s}) == 1:
        return _mp3_file(mp3s), "audio/mpeg"
    try:
        return _decoded_together(sounds, ra), "audio/wav"
    except NanoodleError as error:
        if error.code not in ("missing-tool", "media-failed"):
            raise
        return b"".join(data for data, _mime in sounds), sounds[0][1]
