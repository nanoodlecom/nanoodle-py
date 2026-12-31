"""Overlay video: one video over another, as an MP4 that is as long and as large as the one below.

Which picture of each video shows when is worked out here, with exact times. ffmpeg only follows: it gets a clock, which
is a tiny film with one picture for each picture of the result, and lays on that what shows at its time. The same videos
and settings give the same bytes in every run, as with Trim video.
"""

import bisect
import math
import os
import re
import struct
from types import SimpleNamespace

from . import mp4cat
from .audio_mix import mix_video_sounds, start_of
from .errors import NanoodleError
from .fields import number_of, round_half_up
from .local_media import (_SLACK, _SQUARE, _end_of, _failed, _is_webm, _probe_clip, _read_pictures, _run_args,
                          _write_bytes, h264_args, no_clear_reader, work_folder)
from .media import make_data_url, media_bytes
from .sound_length import stated_seconds
from .unset import js_string, js_truthy
from .video_trim import LONGEST, TICKS, encoded_film, encoded_sound, kept_colors, kept_sound, trim_plan

_UNREAD = "Couldn’t read one of the videos. Use an MP4 file."
_TOO_LONG = "Each video can be 10 minutes long at most. Shorten it with a Trim video step."
_TOO_LATE = "The video on top starts after the other one has ended. Set an earlier start."
_ENCODE_S = 60 * 60
# ffmpeg rounds the times of a WebM to a thousandth of a second. A time this far from where a picture begins is sure to
# find the right one.
_SURE = 1e-3


def _micros(seconds):
    return round_half_up(seconds * 1e6)


# ---- what goes where, and when ---------------------------------------------------------

def check_overlay_start(start, below):
    """Refuse a start that is sure to be too late: the lower video, as far as the graph holds the file, says itself how
    long it is."""
    start = start_of(start)
    seconds = stated_seconds(media_bytes(below)) if start and below else None
    if seconds is not None and start >= seconds:
        raise _failed(_TOO_LATE)


def overlay_plan(below, top, place=None, x=None, y=None, scale=None, fit_inside=False):
    """Where the upper video goes on the lower one, in pixels: (x, y, width, height). ``below`` and ``top`` are the sizes
    of the two. ``scale`` is its width in percent of the frame, so a tall one may reach over the edge. ``place`` names one
    of nine spots. ``x`` and ``y`` take its place: 0 is the left or top edge, 50 the middle, 100 the other edge."""
    spot = js_string(place) if js_truthy(place) else "bottom right"

    def offset(room, value, low, high):
        value = number_of(value)
        if value is None:
            value = 0 if low in spot else 100 if high in spot else 50
        # Multiply first so a half pixel stays exact, e.g. 45 * 70 / 100 = 31.5.
        return round_half_up(room * min(100, max(0, value)) / 100)

    scale = number_of(scale)
    width = max(1, round_half_up(below[0] * min(400, max(1, 30 if scale is None else scale)) / 100))
    height = max(1, round_half_up(width * top[1] / top[0]))
    if js_string(fit_inside).lower() in ("true", "1") and (width > below[0] or height > below[1]):
        ratio = min(below[0] / top[0], below[1] / top[1])
        width, height = (max(1, round_half_up(side * ratio)) for side in top)
    return (offset(below[0] - width, x, "left", "right"),
            offset(below[1] - height, y, "top", "bottom"), width, height)


def overlay_moment(time, start, ending, seconds):
    """Which moment of the upper video shows at a time of the lower one, None when it is not there. After its end the last
    picture stays."""
    at = time - start
    if at < 0 or (at >= seconds and ending == "leave"):
        return None
    return at if at < seconds else math.fmod(at, seconds) if ending == "loop" else seconds


def overlay_times(starts, seconds, rate):
    """[(from when, to when), ...] for each picture of the result: one for every picture of the lower video, which begin
    at ``starts``, and more in between when ``rate``, the higher rate of the two, asks for them."""
    at = [0, *sorted({t for t in starts if 1e-4 < t < seconds - 1e-4})]
    times = []
    for begin, end in zip(at, [*at[1:], seconds]):
        length = end - begin
        parts = max(1, round_half_up(length * rate))
        times += [(begin + length * k / parts, begin + length * (k + 1) / parts) for k in range(parts)]
    return times


def _schedule(low, high, start, ending):
    """The pictures of the result, [(from when, the time at which ffmpeg finds the two that show, does the upper one
    show?), ...]. No more than 60 a second."""
    parts, begins = [], [_micros(t) / 1e6 for t in high.starts]
    for begin, end in overlay_times(low.starts, low.seconds, min(60, max(low.fps, high.fps))):
        if parts and begin - parts[-1][0] < 0.97 / 60 - _SLACK:
            continue
        # The middle: a start that is off by a thousandth of a second, as in a WebM, picks no other picture.
        middle = (begin + end) / 2
        moment = overlay_moment(middle, start, ending, high.seconds)
        if moment is None:
            parts.append((begin, middle, False))
            continue
        passes = round_half_up((middle - start - moment) / high.seconds) if ending == "loop" else 0
        base = start + passes * _micros(high.seconds) / 1e6
        i = max(0, bisect.bisect_right(begins, moment) - 1)
        first = base + (begins[i] if i else 0) + _SURE
        last = base + begins[i + 1] - _SURE if i + 1 < len(begins) else (
            base + high.seconds - _SURE if ending == "loop" else math.inf)
        parts.append((begin, min(last, max(first, middle)), True))
    return parts


# ---- reading ----------------------------------------------------------------------------

def _rate(count, seconds):
    return count / seconds if seconds else math.inf


def _table_of(data):
    """(when the pictures of an MP4 show, when the last one ends, their rate) by its own table, which is exact. None for
    another file."""
    film = mp4cat.first_track(data, b"vide") if mp4cat.is_mp4(data) else None
    if not film or film.odd_edit:
        return None
    zero = film.start if film.has_edit else film.samples[0][3]
    at, starts = 0, []
    for _offset, _size, duration, later, _key in film.samples:
        starts.append((at + later - zero) / film.scale)
        at += duration
    seconds = at / film.scale
    played = math.inf if film.end is None else (film.end - film.start) / film.scale
    return starts, min(seconds, played), _rate(len(starts), seconds)


def _times_of(start, pictures, clip, webm):
    """The same for any other file. A WebM counts from its first picture and ends one average step after its last one. What
    it states itself counts only when that is over a step more: a sound can go on for a moment, and then a loop would
    drift."""
    if not pictures:        # no picture has a time
        count = math.ceil(clip["duration"] / clip["frame"])
        if count < 1:
            raise _failed(_UNREAD)
        return [i * clip["frame"] for i in range(count)], clip["duration"], 1 / clip["frame"]
    starts = [at for at, _length in pictures]
    first, last = starts[0], starts[-1]
    step = (last - first) / (len(starts) - 1) if len(starts) > 1 else clip["frame"]
    if webm:
        end, stated = last - first + step, clip["duration"] - start - first
        return [at - first for at in starts], stated if stated > end + step else end, _rate(1, step)
    end = _end_of(pictures) or last + step
    return starts, end, _rate(len(starts), end - first)


def _or_unread(read, path, ra):
    try:
        return read(path, ra)
    except NanoodleError as error:
        raise _failed(_UNREAD) if error.code == "media-failed" else error from None


def _open_film(folder, name, url, fetcher, ra):
    """One of the two videos: its ``data``, ``path`` and ``clip``, when its pictures begin (``starts``) and it ends, in
    seconds, its rate, and how ``late`` its sound begins, None without one."""
    data = media_bytes(url, fetcher)
    path = _write_bytes(folder, name, data, url)
    clip, webm = _or_unread(_probe_clip, path, ra), _is_webm(path)
    if clip["duration"] > 2 * LONGEST:      # the list of its pictures could be too much to read
        raise _failed(_TOO_LONG)
    starts, seconds, fps = _table_of(data) or _times_of(*_or_unread(_read_pictures, path, ra), clip, webm)
    starts = [at for at in sorted(starts) if -1e-4 < at < seconds - 1e-3]
    if not starts:
        raise _failed(_UNREAD)
    late = clip["sound_begins"]
    if late is not None:
        late = max(0, late - (clip["begins"] if webm else 0))
    return SimpleNamespace(data=data, path=path, clip=clip, size=(clip["width"], clip["height"]), starts=starts,
                           seconds=seconds, fps=fps, late=late)


# ---- pictures ---------------------------------------------------------------------------

def _clock_file(times):
    """An MP4 whose pictures, all the same black one, begin at these times after the first."""
    side = 2
    black, begins = bytes(side * side * 3), [_micros(time) for time in times]
    entry = struct.pack(">6xH16xHHIIIH32xHH", 1, side, side, 0x480000, 0x480000, 0, 1, 24, 0xffff)
    entry = struct.pack(">I4s", 8 + len(entry), b"raw ") + entry
    table = struct.pack(">I4sII", 16 + len(entry), b"stsd", 0, 1) + entry
    samples = [[0, len(black), end - begin, 0, True] for begin, end in zip(begins, [*begins[1:], begins[-1] + 1])]
    track = SimpleNamespace(kind=b"vide", scale=1_000_000, entry=table, size=(side << 16, side << 16))
    return mp4cat.write([(track, 0, samples, [black] * len(samples))])


def _in_frame(at, size, own, frame):
    """What of the upper picture lies in the frame, along one side: (the first of its own pixels, how many, the place and
    the size that they take), with a few pixels more for the scaler. A picture four times as wide as the frame would take
    too much memory."""
    k = size / own
    first = max(0, 2 * math.floor(-at / k / 2) - 4) if at < 0 else 0
    end = min(own, 2 * math.ceil((frame - at) / k / 2) + 4) if at + size > frame else own
    return first, end - first, at + round_half_up(first * k), max(1, round_half_up((end - first) * k))


def _matrix_name(colors):
    """The name that the scale filter has for the matrix of a clip."""
    matrix = colors["matrix"] or colors["usual"]
    return "bt2020" if "2020" in matrix else matrix if matrix in ("bt709", "fcc", "smpte240m") else "smpte170m"


def _lay_over(folder, low, high, fields, start, ending, tell, ra):
    """The pictures of the result as H.264, as mp4cat.write takes them."""
    parts = _schedule(low, high, start, ending)
    shown = [clock for _begin, clock, on in parts if on]
    width, height, _most, bitrate = trim_plan(*low.size, low.seconds, max(low.fps, high.fps), "keep")
    x, y, wide, tall = overlay_plan((width, height), high.size, *(
        fields.get(name) for name in ("place", "x", "y", "scale", "fitInside")))
    tell("putting the videos together: %d pictures of %d×%d…" % (len(parts), width, height))
    clock, first = os.path.join(folder, "clock.mp4"), _micros(parts[0][1])
    with open(clock, "wb") as f:
        f.write(_clock_file([time for _begin, time, _on in parts]))

    # Every pass of a video that starts again begins at its exact time.
    passes = math.ceil((low.seconds - start) / high.seconds) if ending == "loop" else 1
    upper = ["-i", high.path]
    if passes > 1:
        again = os.path.join(folder, "list.txt")
        with open(again, "w", encoding="utf-8") as f:
            f.write("ffconcat version 1.0\n"
                    + "file %s\nduration %.6f\n" % (os.path.basename(high.path), high.seconds) * passes)
        upper = ["-f", "concat", "-i", again]

    def on_time(film, begin):
        """The first picture counts from the start, also when it comes a moment later."""
        return "settb=1/1000000,setpts=%d+if(N\\,PTS-STARTPTS+%d)" % (_micros(begin), _micros(film.starts[0]))
    scale, label = kept_colors(low.clip["colors"])
    recolor = "in_color_matrix=%s:out_color_matrix=%s:out_range=tv" % (
        _matrix_name(high.clip["colors"]), _matrix_name(low.clip["colors"]))
    from_x, cut_x, x, wide = _in_frame(x, wide, high.size[0], width)
    from_y, cut_y, y, tall = _in_frame(y, tall, high.size[1], height)
    crop = "" if (cut_x, cut_y) == high.size else "crop=%d:%d:%d:%d:exact=1," % (cut_x, cut_y, from_x, from_y)
    # The colors in clear parts must not bleed over the edge when the picture is scaled, so they are multiplied by the
    # opacity meanwhile.
    before, after = ("", ":%s,format=yuva444p" % recolor) if high.clip["clear"] is None else (
        "scale=%s,format=yuva444p,premultiply=inplace=1," % recolor, ",unpremultiply=inplace=1")
    # Out of the frame, at W, it is not drawn. One that starts within the last picture never shows.
    left = "if(between(t\\,%.6f\\,%.6f)\\,%d\\,W)" % (
        (_micros(shown[0]) - first) / 1e6 - _SURE, (_micros(shown[-1]) - first) / 1e6 + _SURE, x) if shown else "W"
    graph = [
        "[0:V:0]scale=%d:%d:flags=neighbor,format=yuv420p,settb=1/1000000[clock]" % (width, height),
        "[1:V:0]%s,scale=%d:%d:%s[low]" % (on_time(low, -first / 1e6), width, height, scale),
        "[2:V:0]%s,%s%s,%sscale=%d:%d%s[high]" % (
            on_time(high, start - first / 1e6), before, _SQUARE, crop, wide, tall, after),
        "[clock][low]overlay=format=yuv420,format=yuv444p[both]",
        "[both][high]overlay=x=%s:y=%d:format=yuv444,setsar=1,format=yuv420p,%s[out]" % (left, y, label)]
    encoder = h264_args((width, height), len(parts) / low.seconds, preset="veryfast", bitrate=bitrate, **ra)
    film = encoded_film(
        ["-i", clock, *(low.clip["clear"] or ()), "-i", low.path, *(high.clip["clear"] or ()), *upper,
         "-filter_complex", ";".join(graph), "-map", "[out]", "-frames:v", str(len(parts))],
        encoder, "4", folder, ra, _ENCODE_S)
    samples = film[2]
    if len(samples) != len(parts):
        raise _failed(_UNREAD)
    begins = [round_half_up(time * TICKS) for time in (*(begin for begin, _clock, _on in parts), low.seconds)]
    for sample, begin, end in zip(samples, begins, begins[1:]):
        sample[2] = max(1, end - begin)
    return film


# ---- the step ---------------------------------------------------------------------------

def _sound_of(folder, low, high, sound, start, ending, ra):
    """The sound of the lower video as it is, or the upper one or both written again. The upper one is heard while it
    shows."""
    heard = sound in ("top", "both") and high.late is not None and high.late < high.seconds
    videos = []
    if sound != "top" and low.clip["audio"]:
        kept = None if heard else kept_sound(low.data, 0, low.seconds)
        if kept:
            return kept if kept[2] else None
        videos.append((low.path, low.seconds, low.late or 0, [0]))
    if heard:
        passes = math.ceil((low.seconds - start) / high.seconds) if ending == "loop" else 1
        videos.append((high.path, high.seconds, high.late, [start + i * high.seconds for i in range(passes)]))
    if not videos:
        return None
    return encoded_sound(mix_video_sounds(videos, low.seconds, folder, ra), 0, low.seconds, 128000, folder, ra)


def overlay_video(below, top, fields, on_progress=lambda message: None, fetcher=None, cancel_check=lambda: None,
                  deadline=None):
    """One video over another, as an MP4. ``fields`` are place, x, y, scale, fitInside, start, ``ending`` ("stay", "loop" or "leave")
    and ``sound`` ("below", "top" or "both"). Nothing has to be set."""
    cancel_check()
    ra = _run_args(cancel_check, deadline)
    ending, sound = (js_string(fields[name]) if js_truthy(fields.get(name)) else usual
                     for name, usual in (("ending", "stay"), ("sound", "below")))
    with work_folder() as folder:
        on_progress("reading the videos…")
        low, high = _open_film(folder, "below", below, fetcher, ra), _open_film(folder, "top", top, fetcher, ra)
        if max(low.seconds, high.seconds) > LONGEST:
            raise _failed(_TOO_LONG)
        start = start_of(fields.get("start"))
        if start >= low.seconds - 0.01:
            raise _failed(_TOO_LATE)
        heard = _sound_of(folder, low, high, sound, start, ending, ra)
        try:
            pictures = _lay_over(folder, low, high, fields, start, ending, on_progress, ra)
        except NanoodleError as error:
            raise no_clear_reader(error)
        return make_data_url(mp4cat.write([pictures, heard] if heard else [pictures], tables_first=True), "video/mp4")
