"""How long a sound file plays, by its own bytes: without what an encoder put in front of it and behind it, which ffprobe
counts and a player does not play. The files come from anybody, so nothing here makes a list of their parts.
"""

import math
import struct
from functools import lru_cache
from typing import NamedTuple

from . import mp4cat, wav
from .errors import NanoodleError
from .media import media_bytes, sniff_mime

_KBPS_1 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)
_KBPS_2 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0)
_AAC_HZ = (96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350, 0, 0, 0)
# How far to look for the first frame of an MP3, and past something that is none.
_MP3_SEARCH = 65536
# The most bytes that a page of an OGG file has.
_OGG_PAGE = 27 + 255 + 255 * 255


# ---- MP3 ----------------------------------------------------------------------------

class Frame(NamedTuple):
    """What an MP3 frame says about itself. ``first``: MPEG 1, whose frames are twice as long."""

    rate: int
    samples: int
    first: bool
    mono: bool
    size: int

    def tag_place(self):
        """Where the frame that describes a file has its mark."""
        return 4 + (17 if self.mono else 32) if self.first else 4 + (9 if self.mono else 17)


def frame_at(data, at):
    """The frame that begins here, or None."""
    return _frame_of(bytes(data[at:at + 4]))


@lru_cache(maxsize=256)
def _frame_of(head):
    if len(head) < 4 or head[0] != 0xff or head[1] & 0xe6 != 0xe2:   # the marker of an MPEG frame, Layer III
        return None
    version = head[1] >> 3 & 3
    first = version == 3
    kbps = (_KBPS_1 if first else _KBPS_2)[head[2] >> 4]
    hz = (44100, 48000, 32000, 0)[head[2] >> 2 & 3]
    if version == 1 or not kbps or not hz:
        return None
    rate, samples = (hz, 1152) if first else (hz // 2 if version == 2 else hz // 4, 576)
    return Frame(rate, samples, first, head[3] >> 6 == 3, samples // 8 * kbps * 1000 // rate + (head[2] >> 1 & 1))


def _alike(one, other):
    return one is not None and other is not None and one[:3] == other[:3]


class Mp3(NamedTuple):
    head: Frame
    silence: int    # samples that the encoder put around the sound
    data: bytes
    begin: int      # where the first frame is

    def frames(self):
        """(from, to) of one frame after another."""
        data, at, lost = self.data, self.begin, 0
        while at < len(data) and lost < _MP3_SEARCH:
            frame = frame_at(data, at)
            if _alike(self.head, frame) and at + frame.size <= len(data):
                yield at, at + frame.size
                at, lost = at + frame.size, 0
                continue
            following = data.find(b"\xff", at + 1)
            following = len(data) if following < 0 else following
            at, lost = following, lost + following - at


def _silence(data, mark):
    """The samples that an encoder put around the sound, as the frame that describes the file has them behind its own
    fields."""
    flags = int.from_bytes(data[mark + 7:mark + 8], "big")
    own = mark + 8 + sum(size for bit, size in ((1, 4), (2, 4), (4, 100), (8, 4)) if flags & bit)
    if data[own:own + 4] not in (b"LAME", b"Lavf", b"Lavc"):
        return 0
    a, b, c = data[own + 21:own + 24].ljust(3, b"\0")
    return (a << 4 | b >> 4) + ((b & 15) << 8 | c)


def _behind_tag(data):
    """Where the sound begins behind a tag with the title and the pictures."""
    if data[:3] != b"ID3":
        return 0
    flags, *size = data[5:10].ljust(5, b"\0")
    return 10 + sum(part << shift for part, shift in zip(size, (21, 14, 7, 0))) + (10 if flags & 16 else 0)


def open_mp3(data):
    """An MP3, or None. A first frame that only describes the file is left out."""
    begin = _behind_tag(data)
    for at in range(begin, min(len(data), begin + _MP3_SEARCH)):
        head = frame_at(data, at)
        if head and _alike(head, frame_at(data, at + head.size)):
            break
    else:
        return None
    mark = at + head.tag_place()
    is_tagged = data[mark:mark + 4] in (b"Xing", b"Info")
    silence = _silence(data, mark) if is_tagged else 0
    return Mp3(head, silence, data, at + head.size if is_tagged or data[at + 36:at + 40] == b"VBRI" else at)


def _mp3_seconds(data):
    """None for a file with something long behind the last frame, which can hold more sound."""
    mp3, count, end = open_mp3(data), 0, 0
    for _begin, end in mp3.frames() if mp3 else ():
        count += 1
    return max(1, count * mp3.head.samples - mp3.silence) / mp3.head.rate if end and len(data) - end < _MP3_SEARCH \
        else None


# ---- others ---------------------------------------------------------------------------

def _aac_seconds(data):
    """AAC in a bare stream: each of its frames says how many samples it has. None when something else is among them."""
    at, blocks, hz = _behind_tag(data), 0, 0
    while at + 7 <= len(data):
        size = (data[at + 3] & 3) << 11 | data[at + 4] << 3 | data[at + 5] >> 5
        own = _AAC_HZ[data[at + 2] >> 2 & 15]
        if data[at] != 0xff or data[at + 1] & 0xf6 != 0xf0 or not own or own != (hz or own) or size < 7:
            return None
        hz, at = own, at + size
        if at <= len(data):
            blocks += (data[at - size + 6] & 3) + 1
    return blocks * 1024 / hz if blocks else None


def _box(data, parent, *path):
    """(body, end) of the first box with this path, or None."""
    for kind in path:
        parent = next(((body, end) for name, _start, body, end in mp4cat.walk(data, *parent) if name == kind), None)
        if parent is None:
            return None
    return parent


def _track_seconds(data, track, clock, video):
    """How long a track plays. Its edit list leaves out what the encoder put in front of the sound and behind it."""
    media = _box(data, track, b"mdia")
    head, _end = _box(data, media, b"mdhd")
    table = _box(data, media, b"minf", b"stbl")
    times, end = _box(data, table, b"stts")
    scale, = struct.unpack_from(">I", data, head + (20 if data[head] == 1 else 12))
    count = min(struct.unpack_from(">I", data, times + 4)[0], max(0, end - times - 8) // 8)
    ticks = sum(samples * length for samples, length in struct.iter_unpack(
        ">II", memoryview(data)[times + 8:times + 8 + count * 8]))
    first, last, _odd = mp4cat.played_part(data, _box(data, track, b"edts", b"elst"), clock, scale)
    # For reordered frames the edit already accounts for the delay before the first picture.
    if video and first > 0 and last is not None and _box(data, table, b"ctts"):
        return min(ticks, last - first) / scale
    return ((ticks if last is None else min(ticks, last)) - first) / scale


def _track_size(data, track):
    """The last two 16.16 fields of a complete track header are the display size."""
    head = _box(data, track, b"tkhd")
    if not head or head[0] >= head[1]:
        return None
    body, end = head
    version = data[body]
    if version > 1 or end - body != (96 if version else 84):
        return None
    width, height = struct.unpack_from(">II", data, end - 8)
    if not width or not height or (width | height) & 0xffff:
        return None
    return {"width": width >> 16, "height": height >> 16}


def _mp4_seconds(data, only_sound, video_info):
    movie, longest = None, 0
    for kind, _start, body, end in mp4cat.walk(data, 0, len(data)):
        if kind == b"moof":     # its times stand in many places
            return None
        if kind == b"moov":
            movie = movie or (body, end)
    clock = _box(data, movie, b"mvhd")
    picture, pictures = None, 0
    for kind, _start, body, end in mp4cat.walk(data, *movie):
        handler = _box(data, (body, end), b"mdia", b"hdlr") if kind == b"trak" else None
        media = handler and data[handler[0] + 8:handler[0] + 12]
        if not media or (only_sound and media != b"soun"):
            continue
        if video_info is not None and media == b"vide":
            picture, pictures = (body, end), pictures + 1
        longest = max(longest, _track_seconds(data, (body, end), clock, media == b"vide"))
        if only_sound:
            break
    if pictures == 1 and longest > 0:
        video_info["size"] = _track_size(data, picture)
    return longest or None


def _ogg_seconds(data):
    """How long an OGG file with Opus or Vorbis plays: its last page counts the samples."""
    if len(data) < 27:
        return None
    at = 27 + data[26]      # the first packet, behind the header of its page
    is_opus = data[at:at + 8] == b"OpusHead"
    if at + 19 > len(data) or not (is_opus or data[at + 1:at + 7] == b"vorbis"):
        return None
    last = data.rfind(b"OggS\0", max(0, len(data) - _OGG_PAGE), len(data) - 22)
    if last < 0:
        return None
    samples, = struct.unpack_from("<q", data, last + 6)
    if is_opus:
        samples -= struct.unpack_from("<H", data, at + 10)[0]
    return max(0, samples) / (48000 if is_opus else struct.unpack_from("<I", data, at + 12)[0]) or None


def _flac_seconds(data):
    if len(data) < 26:
        return None
    rate = int.from_bytes(data[18:21], "big") >> 4
    return ((data[21] & 15) * 2 ** 32 + int.from_bytes(data[22:26], "big")) / rate or None


def stated_seconds(data, only_sound=False, *, video_info=None):
    """How long a WAV, an MP3, an MP4, a FLAC, an OGG or a bare AAC plays, as its own bytes say. None when they do not, and
    for any other file. An MP4 plays as long as its longest track; ``only_sound``: its first sound, however long the
    picture is."""
    kind = sniff_mime(data)
    try:
        if mp4cat.is_mp4(data):
            return _mp4_seconds(data, only_sound, video_info)
        if kind == "audio/flac":
            return _flac_seconds(data)
        if kind == "audio/ogg":
            return _ogg_seconds(data)
        if kind in ("audio/mpeg", "application/octet-stream"):      # a few other bytes can come first
            seconds = _mp3_seconds(data)
            return _aac_seconds(data) if seconds is None else seconds
        return wav.seconds_of(data)
    except (struct.error, IndexError, TypeError, ZeroDivisionError):
        return None     # it ends in the middle of what it says, or lacks a box that has to be there


def heard_seconds(data):
    """The seconds of a file that are sound, without limit when it does not say. ffmpeg also decodes the silence that
    fills the last packet."""
    seconds = stated_seconds(data, only_sound=True)
    return math.inf if seconds is None else seconds


def held_seconds(url, *, video_info=None):
    """stated_seconds of a data: URL. What is wrong with a damaged one, its step says."""
    try:
        return stated_seconds(media_bytes(url), video_info=video_info)
    except NanoodleError:
        return None
