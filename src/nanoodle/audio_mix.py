"""Adding sounds up: Mix audio, and the soundtrack that keeps the video's own sound.

ffmpeg decodes every sound to a file of 32-bit samples and adds these files up, so a long sound costs
no memory. In between, Pillow looks for the loudest sample.
"""

import os
import struct
from typing import NamedTuple

from .errors import NanoodleError
from .fields import number_of, round_half_up
from .local_media import _data_url_from_file, _failed, _ffmpeg, _run_args, _write_bytes, work_folder
from .media import media_bytes
from .sound_length import heard_seconds
from .unset import js_string

LONGEST_MIX = 20 * 60       # seconds
NO_SOUND = "Connect at least one sound."
MIX_TOO_LONG = "The result would be longer than 20 minutes. Use shorter sounds."
_NO_SOUND = "the audio input has no sound in it"
_SILENT = "matches no streams"      # what ffmpeg says of a file without a sound track
_MIX_RATE, _VIDEO_RATE = 44100, 48000
# A video's sound may start late or have holes. Silence fills them, so that it stays with the pictures.
_WITH_PICTURES = "aresample=async=1:first_pts=0"
_BLOCK = 1 << 22    # bytes read in one go
_WAV = ("-c:a", "pcm_f32le", "-fflags", "+bitexact")


def loudness(percent):
    """A volume in percent as a factor. What is no number is 100."""
    percent = number_of(percent)
    return max(0, min(400, 100 if percent is None else percent)) / 100


def start_of(seconds):
    """When a sound of a mix, or the upper of two videos, starts, in seconds."""
    return max(0, number_of(seconds) or 0)


class _Sound(NamedTuple):
    path: str       # a WAV of 32-bit samples
    channels: int   # 1 or 2
    first: int      # the byte where its samples start
    frames: int     # samples of each channel


def _decode(path, rate, seconds, ra, clock="asetpts=N/SR/TB"):
    """The first sound in a file. One channel stays one, more than two become two. ``clock`` is a filter for
    the times of the samples."""
    out = path + ".wav"
    _ffmpeg(["-i", path, "-map", "0:a:0", "-af",
             "aformat=sample_fmts=flt:sample_rates=%d:channel_layouts=mono|stereo,%s" % (rate, clock),
             # More digits than ffmpeg reads: rounded up, a sound could get one sample too many.
             "-t", "%.9f" % seconds, *_WAV, out], **ra)
    return _opened(out)


def _opened(path):
    """What the header of a WAV of 32-bit samples says."""
    channels, at = 0, 12
    with open(path, "rb") as f:
        while True:
            f.seek(at)
            chunk = f.read(12)
            if len(chunk) < 8:
                raise _failed("ffmpeg wrote no sound")
            kind, length = struct.unpack_from("<4sI", chunk)
            if kind == b"data":
                return _Sound(path, channels, at + 8, (os.path.getsize(path) - at - 8) // (4 * channels))
            if kind == b"fmt ":
                channels, = struct.unpack_from("<H", chunk, 10)
            at += 8 + length


def _repeated(sound, frames):
    """A sound over and over for so many frames, each time right after the last sample of the time before."""
    path, wanted = sound.path + ".loop.wav", frames * 4 * sound.channels
    with open(sound.path, "rb") as f, open(path, "wb") as out:
        head = bytearray(f.read(sound.first))
        struct.pack_into("<I", head, sound.first - 4, wanted)
        out.write(head)
        once = f.read(sound.frames * 4 * sound.channels)
        once *= max(1, _BLOCK // len(once))
        for at in range(0, wanted, len(once)):
            out.write(once[:wanted - at])
    return _Sound(path, sound.channels, sound.first, frames)


def _loudest(sound, ra):
    """The largest sample of a file, whatever its sign."""
    from PIL import Image
    most = 0.0
    with open(sound.path, "rb") as f:
        f.seek(sound.first)
        while block := f.read(_BLOCK):
            ra["cancel_check"]()
            size = len(block) // 4, 1
            low, high = Image.frombytes("F", size, block[:4 * size[0]], "raw", "F;32F").getextrema()
            most = max(most, -low, high)
    return most


def _mix(parts, channels, frames, folder, ra):
    """Add sounds up to a file of 16-bit samples: its path. A part is (sound, the frame where it starts, factor).

    A sound with one channel is as loud in both. A sum over full scale makes the whole mix quieter.
    """
    filters, inputs = [], []
    for i, (sound, start, volume) in enumerate(parts):
        inputs += ["-i", sound.path]
        both = "pan=stereo|c0=c0|c1=c0," if sound.channels < channels else ""
        filters.append("[%d]%svolume=%r:precision=float,adelay=%dS:all=1[p%d]" % (i, both, float(volume), start, i))
    filters.append("%samix=inputs=%d:duration=longest:normalize=0,apad=whole_len=%d,atrim=end_sample=%d" % (
        "".join("[p%d]" % i for i in range(len(parts))), len(parts), frames, frames))
    added, out = (os.path.join(folder, name) for name in ("added.wav", "mix.wav"))
    _ffmpeg([*inputs, "-filter_complex", ";".join(filters), *_WAV, added], **ra)
    peak = max(1.0, _loudest(_opened(added), ra))
    _ffmpeg(["-i", added, "-af", "volume=%r:precision=double" % (32767 / 32768 / peak), "-c:a", "pcm_s16le",
             "-fflags", "+bitexact", out], **ra)
    return out


def mix_sounds(sounds, sequence, fetcher=None, cancel_check=lambda: None, deadline=None):
    """One WAV at 44.1 kHz from (url, factor, start in seconds) in port order, all at their own start or, with
    ``sequence``, one after the other."""
    ra = _run_args(cancel_check, deadline)
    if not sounds:
        raise NanoodleError(NO_SOUND, code="missing-input")
    parts, frames = [], 0
    with work_folder() as folder:
        for i, (url, volume, start) in enumerate(sounds, 1):
            cancel_check()
            data = media_bytes(url, fetcher)
            path = _write_bytes(folder, "sound%d" % i, data, url)
            try:
                sound = _decode(path, _MIX_RATE, min(LONGEST_MIX + 1, heard_seconds(data)), ra)
                if not sound.frames:
                    raise _failed("the file is empty")
            except NanoodleError as error:
                raise _failed("Couldn’t read one of the sounds. Use an MP3 or WAV file.") \
                    if error.code == "media-failed" else error
            begin = frames if sequence else round_half_up(start * _MIX_RATE)
            frames = max(frames, begin + sound.frames)
            if frames > LONGEST_MIX * _MIX_RATE:
                raise _failed(MIX_TOO_LONG)
            parts.append((sound, begin, volume))
        channels = max(sound.channels for sound, _begin, _volume in parts)
        return _data_url_from_file(_mix(parts, channels, frames, folder, ra), "audio/wav")


def mix_soundtrack(video, audio, seconds, loop, volumes, folder, ra):
    """A video's own sound and a new one, ``seconds`` long: the path of a WAV. ``volumes`` are the factors of
    both. A video without sound gives the new one alone."""
    if seconds > LONGEST_MIX:
        raise _failed("This video is longer than 20 minutes. Use a shorter one to keep its own sound.")
    parts, frames = [], max(1, round_half_up(seconds * _VIDEO_RATE))
    try:
        own = _decode(video, _VIDEO_RATE, seconds, ra, clock=_WITH_PICTURES)
        if not own.frames:
            raise _failed("the sound track is empty")
        parts.append((own, 0, volumes[0]))
    except NanoodleError as error:
        if error.code != "media-failed":
            raise
        if _SILENT not in str(error):
            raise _failed("Couldn’t read the video’s own sound. Turn off “keep the video’s own sound”, "
                          "or use an MP4 file.") from None
    with open(audio, "rb") as f:
        length = min(seconds, heard_seconds(f.read()))
    try:
        added = _decode(audio, _VIDEO_RATE, length, ra)
    except NanoodleError as error:
        raise _failed(_NO_SOUND) if _SILENT in str(error) else error
    if not added.frames:
        raise _failed(_NO_SOUND)
    parts.append((_repeated(added, frames) if loop else added, 0, volumes[1]))
    return _mix(parts, 2, frames, folder, ra)


def mix_video_sounds(videos, seconds, folder, ra):
    """The sounds of videos added up, ``seconds`` long: the path of a WAV. A video is (its file, how many seconds of it
    are heard each time, how long after its start its sound begins, [when it plays, ...])."""
    parts = []
    for path, most, late, starts in videos:
        try:
            sound = _decode(path, _VIDEO_RATE, most, ra, "asetpts=PTS-STARTPTS+%s/TB,%s" % (js_string(late), _WITH_PICTURES))
        except NanoodleError as error:
            raise _failed("Couldn’t read this video’s sound. Save it as an MP4 file and try again.") \
                if error.code == "media-failed" else error
        parts += [(sound, round_half_up(start * _VIDEO_RATE), 1) for start in starts]
    channels = max(sound.channels for sound, _begin, _volume in parts)
    return _mix(parts, channels, max(1, round_half_up(seconds * _VIDEO_RATE)), folder, ra)
