"""Trim video: a part of a clip as an MP4, small enough for a request or at a chosen size.

A paid step after this one finds a job it already paid for by exactly what it sent. So the same part of the
same clip has the same bytes in every run: ffmpeg always encodes with the same number of threads, and the
file is written by mp4cat, without a date or the name of a program.
"""

import bisect
import math
import os

from . import mp4cat
from .errors import NanoodleError
from .fields import number_of, round_half_up
from .local_media import (_SLACK, _end_of, _failed, _ffmpeg, _probe_clip, _read_pictures, _run_args, _write_bytes,
                          h264_args, seek_to, work_folder)
from .media import make_data_url, media_bytes
from .unset import js_string, js_trim

# A request holds about 4.4 MB of text, and a file grows by a third in it. This leaves room for pictures and a prompt.
_SEND_BYTES = 3_000_000
_SIDES = (1920, 1280, 1024, 854, 640, 480, 360)
LONGEST = 10 * 60
_TOO_LONG = "This part is too long to fit in 3 MB. Choose a shorter length, or another size."
TICKS = 90000      # a second in the result
_ENCODE_S = 15 * 60
# Nothing in the file may say when or with what it was made.
_NO_NAMES = ("-map_metadata", "-1", "-map_chapters", "-1", "-fflags", "+bitexact")


def _read_size(size):
    """"send", "keep" or the longest side in pixels."""
    word = js_trim(js_string(size)).lower() if size is not None else ""
    if word in ("", "send", "keep"):
        return word or "send"
    side = number_of(word) or 0
    return side if side > 0 else 1280


def trim_plan(width, height, seconds, fps=30, size="send", sound=0, room=_SEND_BYTES):
    """(width, height, the most pictures a second, bits a second) of a result.

    ``fps``: pictures a second in the clip. ``sound``: the bytes its sound takes. ``room``: the bytes there
    are for "send".
    """
    def fit(side):
        k = min(1, side / max(width, height))
        return [max(2, 2 * round_half_up(length * k / 2)) for length in (width, height)]

    def good(at, rate, share):
        return min(4e7, max(2e5, at[0] * at[1] * rate * share))

    if size != "send":
        at = fit(4096 if size == "keep" else size)
        return *at, 60, round_half_up(good(at, min(60, fps), 0.2))
    # The largest picture that still looks right with the bits there are.
    rate, bits = min(30, fps), (room * 0.92 - sound) * 8 / seconds
    for side in _SIDES:
        at = fit(side)
        if bits >= at[0] * at[1] * rate * (0.03 if side == _SIDES[-1] else 0.07):
            return *at, 30, round_half_up(min(bits, good(at, rate, 0.5)))
    raise _failed(_TOO_LONG)


def _read_clip(path, ra):
    """What _probe_clip says, and when the pictures appear, when the last one ends, and the rate."""
    clip, pictures = _probe_clip(path, ra), []
    try:
        pictures = _read_pictures(path, ra)[1]
    except NanoodleError as error:
        if error.code != "media-failed":
            raise
    starts = [at for at, _length in pictures]
    end = _end_of(pictures) or (starts[-1] if starts else 0) + (clip["duration"] or clip["frame"])
    fps = 1 / clip["frame"]
    if starts:
        fps = len(starts) / (end - starts[0]) if end > starts[0] else math.inf
    return dict(clip, starts=starts, end=end, fps=fps)


# ---- sound ----------------------------------------------------------------------------

def _weight(sound):
    """The bytes a track takes in the file, with its share of the tables."""
    return sum(sample[1] + 16 for sample in sound[2]) if sound else 0


def kept_sound(data, start, end):
    """The AAC packets that are heard between two times, unchanged, as mp4cat.write takes them. The track says
    how far into the first one it begins. There are none when the sound ends before the part. None when they
    have to be encoded."""
    track = mp4cat.first_track(data, b"soun") if mp4cat.is_mp4(data) else None
    if not track or track.odd_edit or not mp4cat.is_plain_aac(track.entry):
        return None
    first = start * track.scale + track.start
    last = min(end * track.scale + track.start, math.inf if track.end is None else track.end)
    samples, at, begins = [], 0, 0
    for i, sample in enumerate(track.samples):
        following = track.samples[i + 1][2] if i + 1 < len(track.samples) else 0
        # One packet more in front: a decoder needs it to get the next one right.
        if at + sample[2] + following > first and at < last:
            if not samples:
                begins = at
            samples.append([*sample[:3], 0, True])
        at += sample[2]
    if samples and begins > first:      # it starts later than the part
        return None
    return track, round_half_up(first - begins), samples, mp4cat.packets_of(data, samples)


def encoded_sound(path, start, seconds, rate, folder, ra):
    """The sound of the part as AAC, None when there is none left. One that begins late has silence in front."""
    out = os.path.join(folder, "sound.m4a")
    layouts = "mono" if rate < 48000 else "mono|stereo"
    _ffmpeg([*seek_to(start), "-t", "%.6f" % seconds, "-i", path, "-map", "0:a:0",
             "-af", "aresample=48000:async=1:first_pts=0,aformat=channel_layouts=" + layouts,
             "-c:a", "aac", "-b:a", str(rate), *_NO_NAMES, "-flags:a", "+bitexact", out], timeout=_ENCODE_S, **ra)
    with open(out, "rb") as f:
        data = f.read()
    track = mp4cat.first_track(data, b"soun")
    return track and (track, track.start, track.samples, mp4cat.packets_of(data, track.samples))


def _part_of_sound(data, path, clip, start, end, most, folder, ra):
    """The packets of the part as they are, or encoded again when they would take more than ``most`` bytes."""
    if not clip["audio"]:
        return None
    kept = kept_sound(data, start, end)
    if kept and _weight(kept) <= most:
        return kept if kept[2] else None
    rate = round_half_up(min(128000, max(24000, most * 8 / (end - start))))
    try:
        return encoded_sound(path, start, end - start, rate, folder, ra)
    except NanoodleError as error:
        if error.code != "media-failed":
            raise
        if not kept:
            raise _failed("Couldn’t read this video’s sound. Save it as an MP4 file and try again.") from None
        return kept


# ---- pictures -------------------------------------------------------------------------

def kept_colors(colors):
    """What the scale filter needs to keep the colors of a clip, and the filter that names them all in the result: at another
    height a browser would take it for something else. The scale filter also drops the name of the matrix when it changes a
    full range."""
    usual = colors["usual"]
    scale = "out_range=tv" + ("" if colors["matrix"] else ":in_color_matrix=%s:out_color_matrix=%s" % (usual, usual))
    label = "setparams=colorspace=" + (colors["matrix"] or usual)
    label += "".join(":%s=%s" % (name, usual) for name, stated in (
        ("color_primaries", colors["primaries"]), ("color_trc", colors["transfer"])) if not stated)
    return scale, label


def encoded_film(given, encoder, threads, folder, ra, timeout=_ENCODE_S):
    """Pictures as H.264, as mp4cat.write takes them, at most 60 from one that can be shown by itself to the next.
    ``given``: the inputs, filters and maps for ffmpeg. ``encoder``: what h264_args says."""
    out = os.path.join(folder, "pictures.mp4")
    _ffmpeg([*given, "-fps_mode", "passthrough", "-enc_time_base", "1/%d" % TICKS, *encoder, "-g", "60",
             "-threads", threads,
             # The messages (SEI) in the stream hold the name and the settings of libx264.
             "-bsf:v", "filter_units=remove_types=6", *_NO_NAMES, "-flags:v", "+bitexact",
             "-video_track_timescale", str(TICKS), out], timeout=timeout, **ra)
    with open(out, "rb") as f:
        data = f.read()
    track = mp4cat.first_track(data, b"vide")
    if not track:
        raise _failed("Couldn’t read this video.")
    track.entry = track.entry[:66] + bytes(32) + track.entry[98:]       # the name of the encoder
    return track, track.start, track.samples, mp4cat.packets_of(data, track.samples)


def _encoded_pictures(path, clip, start, end, plan, send, folder, ra):
    """The pictures of the part as H.264, as mp4cat.write takes them."""
    width, height, most, rate = plan
    seconds, starts = end - start, clip["starts"]
    # The picture that is on screen at the start is the first one, also when it began earlier.
    shown = starts[max(0, bisect.bisect_right(starts, start + 0.001) - 1)] if starts else start
    if max(shown, start) >= end - 0.001:
        raise _failed("There is no picture in this part of the video. Choose another start or a longer part.")
    seek = max(0, shown - _SLACK)
    # At 60 pictures a second, times in whole milliseconds are 16 or 17 ms apart.
    apart = 0.97 / most - _SLACK
    # Under a limit, libx264 with several threads gives other bytes every time. What fits in a request is soon
    # done with one.
    preset, threads = ("medium", "1") if send else ("veryfast", "4")
    encoder = h264_args((width, height), min(most, clip["fps"]), preset=preset, bitrate=rate,
                        seconds=seconds if send else None, **ra)
    film = encoded_film(
        ["-ss", "%.6f" % seek, "-t", "%.6f" % (end - 0.001 - seek), "-i", path, "-map", "0:V:0",
         "-vf", "select=isnan(prev_selected_t)+gte(t-max(prev_selected_t\\,%.6f)\\,%.6f),"
         "scale=%d:%d:%s,setsar=1,format=yuv420p,%s" % (
             max(0, start - seek), apart, width, height, *kept_colors(clip["colors"]))], encoder, threads, folder, ra)
    # The first picture counts from the start of the part, and the last one stays until its end.
    samples = film[2]
    samples[0][2] = max(1, samples[0][2] - round_half_up((start - shown) * TICKS))
    samples[-1][2] = max(TICKS // 1000, round_half_up(seconds * TICKS) - sum(sample[2] for sample in samples[:-1]))
    return film


# ---- the step -------------------------------------------------------------------------

def trim_video(url, start=None, length=None, size=None, fetcher=None, cancel_check=lambda: None, deadline=None):
    """Seconds [start, start + length) of a clip as an MP4. No length, or 0, means up to the end. ``size`` is
    "send", "keep" or the longest side in pixels. An MP4 of which nothing is cut and that already fits comes
    back as it was given."""
    cancel_check()
    ra, size = _run_args(cancel_check, deadline), _read_size(size)
    send = size == "send"
    data = media_bytes(url, fetcher)
    with work_folder() as folder:
        path = _write_bytes(folder, "video", data, url)
        clip = _read_clip(path, ra)
        start, length = max(0, number_of(start) or 0), number_of(length) or 0
        if start >= clip["end"] - 0.01:
            raise _failed("The start is after the end of this video.")
        end = min(clip["end"], start + length) if length > 0 else clip["end"]
        uncut = start < 0.01 and end > clip["end"] - 0.01
        fits = size == "keep" or (len(data) <= _SEND_BYTES if send else max(clip["width"], clip["height"]) <= size)
        if uncut and fits and mp4cat.is_mp4(data):
            return url
        if end - start > LONGEST:
            raise _failed("The result would be longer than 10 minutes. Choose a shorter length.")
        sound = _part_of_sound(data, path, clip, start, end, _SEND_BYTES / 4 if send else math.inf, folder, ra)
        room = _SEND_BYTES
        for _try in range(4):
            plan = trim_plan(clip["width"], clip["height"], end - start, clip["fps"], size, _weight(sound), room)
            pictures = _encoded_pictures(path, clip, start, end, plan, send, folder, ra)
            out = mp4cat.write([pictures, sound] if sound else [pictures], tables_first=True)
            if not send or len(out) <= _SEND_BYTES:
                return make_data_url(out, "video/mp4")
            room *= 0.92 * _SEND_BYTES / len(out)
        raise _failed(_TOO_LONG)
