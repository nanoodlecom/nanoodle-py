"""Local media steps that need ffmpeg: frames, joins, soundtracks, other sound formats, depth shift.

ffmpeg and ffprobe are looked up on PATH, a soft dependency (not a PyPI
package), as in nanoodle-js. What can be done without them is in pictures, wav
and mp4cat. Results are data: URLs for the MediaRef pipeline.
"""

from __future__ import annotations

import atexit
import bisect
import contextlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time

from . import mp4cat, wav
from .errors import NanoodleError
from .fields import is_blank, number_of, round_half_up
from .graph import MAX_FRAMES
from .media import as_url, make_data_url, media_bytes, sniff_mime
from .pictures import DepthShift, resize_crop_image, resize_plan   # noqa: F401 - resizing kept its old address


# ---- children must not outlive this interpreter -----------------------------
# _run() kills its ffmpeg child from the worker thread, in a `finally`. That is
# enough while the interpreter WAITS for the worker. Run-pool workers are now
# daemon threads (scheduler._DaemonPool), and a daemon thread is frozen at
# interpreter finalization, so that `finally` can simply never run: the parent
# exits and the ffmpeg child keeps going, holding a CPU and a temp file after
# the caller thinks the run ended.
#
# So every child this module starts is registered here, and an atexit hook kills
# whatever is still alive. atexit callbacks run BEFORE daemon threads are
# frozen, which is the same door engine.EXIT_MONEY_GRACE holds open. The hook is
# separate because the two do opposite things: money in flight is WAITED for,
# an abandoned ffmpeg is KILLED. The hook is hard-bounded (SIGKILL, then at most
# EXIT_CHILD_GRACE seconds of reaping in total) so it can never re-create the
# process hang this release removes.
EXIT_CHILD_GRACE = 2.0
# A browser is waited for instead: Playwright closes it and removes its files within a
# moment, and the program crashes when it exits while a thread is inside Playwright.
EXIT_BROWSER_GRACE = 5.0

_BROWSERS = set()
_CHILDREN = {}
_CHILDREN_LOCK = threading.Lock()
_FOLDERS = set()


def _track_child(p):
    with _CHILDREN_LOCK:
        _CHILDREN[id(p)] = p


def _forget_child(p):
    with _CHILDREN_LOCK:
        _CHILDREN.pop(id(p), None)


@contextlib.contextmanager
def browser_in_use():
    """While this lasts, a program that exits waits for it."""
    closed = threading.Event()
    _BROWSERS.add(closed)
    try:
        yield
    finally:
        _BROWSERS.discard(closed)
        closed.set()


def _kill_children_at_exit(timeout=EXIT_CHILD_GRACE):
    """Kill every ffmpeg/ffprobe child still running, reap it, wait for browsers, and remove what is left on disk.

    Returns the number of children it had to kill (0 on a clean exit, which is
    every exit where no worker was abandoned mid-render).
    """
    with _CHILDREN_LOCK:
        live = [p for p in _CHILDREN.values() if p.poll() is None]
        _CHILDREN.clear()
    for p in live:
        try:
            p.kill()
        except Exception:
            pass
    end = time.monotonic() + timeout
    for p in live:
        left = end - time.monotonic()
        if left <= 0:
            break
        try:
            p.wait(timeout=left)
        except Exception:
            pass
    end = time.monotonic() + EXIT_BROWSER_GRACE
    for closed in list(_BROWSERS):
        closed.wait(max(0, end - time.monotonic()))
    for folder in list(_FOLDERS):
        shutil.rmtree(folder, ignore_errors=True)
    return len(live)


atexit.register(_kill_children_at_exit)


_TEMP_PREFIX = "nanoodle-media-"
# A folder's name is new every time and means nothing to whoever reads an error.
_TEMP_PATH = re.compile(r"""[^\s'"\[]*%s[^/\\\s'"]+[/\\]""" % _TEMP_PREFIX)
_PROGRAM_TIMEOUT_S = 120


@contextlib.contextmanager
def work_folder():
    """A folder of its own for one step. The exit hook removes it when the step's thread cannot."""
    folder = tempfile.mkdtemp(prefix=_TEMP_PREFIX)
    _FOLDERS.add(folder)
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        _FOLDERS.discard(folder)


def _missing_tool(bin_name):
    return NanoodleError(
        "local media nodes need ffmpeg on PATH (not found: %s). "
        "Install ffmpeg, or run this graph in the nanoodle browser app." % bin_name, code="missing-tool")


def require_tool(bin_name):
    found = shutil.which(bin_name)
    if not found:
        raise _missing_tool(bin_name)
    return found


def _run(bin_name, args, timeout=_PROGRAM_TIMEOUT_S, cancel_check=None, deadline=None,
         stdout_to=subprocess.PIPE):
    """Run a program to its end: (stdout, stderr text). It is killed when the time is up
    or ``cancel_check`` raises, and this returns once it is gone."""
    check = cancel_check or (lambda: None)
    check()
    require_tool(bin_name)
    end = time.monotonic() + timeout
    if deadline is not None:
        end = min(end, deadline)
    try:
        p = subprocess.Popen([bin_name, *args], stdin=subprocess.DEVNULL, stdout=stdout_to, stderr=subprocess.PIPE)
    except FileNotFoundError:
        raise _missing_tool(bin_name) from None
    # From here the child exists, and this thread may be frozen at any moment
    # (daemon worker). The exit hook owns it until the finally below drops it.
    _track_child(p)
    try:
        while True:
            left = end - time.monotonic()
            if left <= 0:
                check()     # the run's own limit has its own words
                raise NanoodleError("%s timed out after %ss" % (bin_name, timeout), code="timeout")
            try:
                stdout, stderr = p.communicate(timeout=min(0.1, left))
                break
            except subprocess.TimeoutExpired:
                check()
    finally:
        if p.poll() is None:
            p.kill()
            with contextlib.suppress(Exception):
                p.communicate(timeout=2)
        _forget_child(p)
    said = (stderr or b"").decode("utf-8", "replace").strip()
    if p.returncode != 0:
        raise NanoodleError("%s failed (exit %s): %s" % (
            bin_name, p.returncode, _TEMP_PATH.sub("", said)[-400:] or "no message"), code="media-failed")
    return stdout, said


def _ffmpeg(args, **run_args):
    """Only errors are printed, so a failure's message holds the cause and not the build banner."""
    return _run("ffmpeg", ["-hide_banner", "-loglevel", "error", "-y", *args], **run_args)[0]


def _ffprobe(args, path, **run_args):
    data, _said = _run("ffprobe", ["-v", "error", *args, "-of", "json", path], **run_args)
    try:
        return json.loads(data)
    except ValueError:
        raise NanoodleError("ffprobe gave no readable answer about this file", code="media-failed") from None


# ---- H.264 ------------------------------------------------------------------------

def _by_bitrate(name):
    """For encoders without a constant quality we can rely on: a bit rate that suits the picture."""
    return lambda crf, preset, size, fps: [
        "-c:v", name, "-b:v", str(round(max(1e6, size[0] * size[1] * fps * 0.5)))]


# In order of preference. libopenh264 alone aims at 2 Mbit/s, which ruins large pictures.
_H264_ENCODERS = (
    ("libx264", lambda crf, preset, size, fps:
        ["-c:v", "libx264", *(["-preset", preset] if preset else []), "-crf", str(crf)]),
    ("libopenh264", lambda crf, preset, size, fps: ["-c:v", "libopenh264", "-rc_mode", "off"]),
    ("libopenh264", _by_bitrate("libopenh264")),      # ffmpeg builds from before rc_mode
    *((name, _by_bitrate(name)) for name in (
        "h264_videotoolbox", "h264_mf", "h264_nvenc", "h264_qsv", "h264_amf")),
)
_ENCODER_TRIAL_S = 20
_found_encoders = {}        # (ffmpeg file, its date) -> argument builder, or None when no encoder works
_encoder_search = threading.Lock()


def _working_encoder(run_args):
    """The first encoder that encodes a picture here. A build's list says nothing about that."""
    program = require_tool("ffmpeg")
    key = program, os.stat(program).st_mtime_ns      # a replaced ffmpeg is a new one
    check = run_args.get("cancel_check") or (lambda: None)
    while not _encoder_search.acquire(timeout=0.1):     # another step is finding out
        check()
    try:
        if key not in _found_encoders:
            _found_encoders[key] = None
            try:
                for _name, build in _H264_ENCODERS:
                    if _encodes(build(18, "ultrafast", (256, 256), 25), run_args):
                        _found_encoders[key] = build
                        break
            except BaseException:       # stopped before there was an answer
                del _found_encoders[key]
                raise
        return _found_encoders[key]
    finally:
        _encoder_search.release()


def _encodes(encoder, run_args):
    try:
        _ffmpeg(["-f", "lavfi", "-i", "color=s=256x256:d=0.1", "-frames:v", "1", "-pix_fmt", "yuv420p",
                 *encoder, "-f", "null", "-"], timeout=_ENCODER_TRIAL_S, **run_args)
        return True
    except NanoodleError as error:
        if error.code != "media-failed":
            raise
        return False


def h264_args(size=(1280, 720), fps=30, crf=18, preset=None, **run_args):
    """ffmpeg arguments that encode H.264 on this computer."""
    build = _working_encoder(run_args)
    if build is None:
        raise NanoodleError(
            "this ffmpeg has no working H.264 encoder (tried %s). Install an ffmpeg build with libx264."
            % ", ".join(dict.fromkeys(name for name, _build in _H264_ENCODERS)), code="missing-tool")
    return build(crf, preset, size, fps)


# ---- files --------------------------------------------------------------------------

_EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif",
               "audio/wav": "wav", "audio/mpeg": "mp3", "audio/ogg": "ogg", "audio/flac": "flac",
               "video/mp4": "mp4", "video/webm": "webm"}


def _write_bytes(folder, name, data, url=""):
    """Write one input. The bytes decide the extension; the link only helps with unknown ones."""
    named = re.match(r"https?:[^?#]*\.([a-z0-9]{2,5})(?:[?#]|$)", as_url(url), re.I)
    extension = _EXTENSIONS.get(sniff_mime(data)) or (named[1].lower() if named else "bin")
    path = os.path.join(folder, "%s.%s" % (name, extension))
    with open(path, "wb") as f:
        f.write(data)
    return path


def _write_input(folder, name, url, fetcher=None):
    return _write_bytes(folder, name, media_bytes(url, fetcher), url)


def _data_url_from_file(path, mime):
    with open(path, "rb") as f:
        return make_data_url(f.read(), mime)


def _run_args(cancel_check=None, deadline=None):
    return {"cancel_check": cancel_check, "deadline": deadline}


def _failed(message):
    return NanoodleError(message, code="media-failed")


def fit_image_jpeg(url, max_dim, budget, fetcher=None, cancel_check=None, deadline=None):
    """Shrink an image to fit a decision model's limits (⚖️ Decide).

    Long edge <= max_dim and the data: URL <= budget characters. JPEG on white (a
    transparent PNG can't turn black), stepping quality down, then size, until it fits —
    the twin of nanoodle-js fitImageJpeg and the browser's canvas decideFitImage.
    Needs ffmpeg (decisions without images never touch this).
    """
    if cancel_check:
        cancel_check()
    ra = _run_args(cancel_check, deadline)
    with work_folder() as d:
        in_path = _write_input(d, "in", url, fetcher)
        stream = next(iter(_ffprobe(["-select_streams", "v:0", "-show_entries", "stream=width,height"],
                                    in_path, **ra).get("streams") or ()), {})
        sw, sh = stream.get("width") or 0, stream.get("height") or 0
        if not (sw > 0 and sh > 0):
            raise _failed("couldn't read an image to judge")
        s = min(1.0, float(max_dim) / max(sw, sh))
        qs = (3, 5, 8, 12)   # mjpeg -q:v (2 = best … 31 = worst) ≈ canvas quality 0.85 → 0.48
        for rnd in range(6):
            w = max(2, round_half_up(sw * s / 2) * 2)
            h = max(2, round_half_up(sh * s / 2) * 2)
            for q in qs:
                if cancel_check:
                    cancel_check()
                out_path = os.path.join(d, "fit-%d-%d.jpg" % (rnd, q))
                _ffmpeg([
                    "-i", in_path, "-filter_complex",
                    "color=c=white:s=%dx%d[bg];[0:v]scale=%d:%d,format=rgba[fg];"
                    "[bg][fg]overlay=shortest=1,format=yuvj420p" % (w, h, w, h),
                    "-frames:v", "1", "-q:v", str(q), out_path], **ra)
                result = _data_url_from_file(out_path, "image/jpeg")
                if len(result) <= budget:
                    return result
            s *= 0.75
        raise NanoodleError("couldn't shrink an image small enough for the decision model", code="body-too-large")


# ---- sound ----------------------------------------------------------------------------

def trim_audio_to_wav(url, start, length, rate=16000, fetcher=None, whole_if_blank=False,
                      cancel_check=None, deadline=None):
    """A piece of a sound as mono WAV. Without a length above 0 it is 30 seconds, or
    with ``whole_if_blank`` the rest of the clip. A common WAV file needs no ffmpeg."""
    check = cancel_check or (lambda: None)
    check()
    start, length = max(0, number_of(start) or 0), number_of(length) or 0
    default = None if whole_if_blank else 30
    rate = int(rate or 16000)
    data = media_bytes(url, fetcher)
    cut = wav.cut(data, start, length, rate, default, check)
    if cut is None:
        cut = _cut_with_ffmpeg(data, url, start, length, rate, default, _run_args(cancel_check, deadline))
    return make_data_url(cut, "audio/wav")


def _cut_with_ffmpeg(data, url, start, length, rate, default, ra):
    with work_folder() as folder:
        path = _write_bytes(folder, "sound", data, url)
        duration = None
        try:
            duration = number_of(_ffprobe(["-show_entries", "format=duration"], path, **ra).get("format", {})
                                 .get("duration"))
        except NanoodleError as error:
            # Without ffprobe, or for a file that does not say, ffmpeg still cuts what there is.
            if error.code not in ("missing-tool", "media-failed"):
                raise
        start, seconds = wav.piece(start, length, duration, default)
        out = os.path.join(folder, "piece.wav")
        try:
            _ffmpeg(["-ss", str(start), "-i", path, *(["-t", str(seconds)] if seconds is not None else []),
                     "-vn", "-ac", "1", "-ar", str(rate), "-f", "wav", out], **ra)
        except NanoodleError as error:
            if re.search("does not contain any stream|no audio|matches no streams", str(error), re.I):
                raise _failed("this video is silent — generated videos usually have no audio track to extract") \
                    from None
            if re.search("Invalid data|could not find codec", str(error), re.I):
                raise _failed("couldn't decode that audio for trimming (unsupported format?)") from None
            raise
        with open(out, "rb") as f:
            cut = f.read()
    if len(cut) <= 100:     # only a header
        raise _failed("there is no sound at the start point — pick an earlier start")
    return cut


def extract_audio_to_wav(url, start, length, rate=16000, fetcher=None,
                         cancel_check=None, deadline=None):
    return trim_audio_to_wav(url, start, length, rate, fetcher=fetcher,
                             whole_if_blank=True, cancel_check=cancel_check,
                             deadline=deadline)


# ---- frames ---------------------------------------------------------------------------

_TIME_TOLERANCE = 1e-9
_FRAME_PROBE_LIMIT = 32 * 1024 * 1024
# Jumping to a frame costs about as much as reading this many seconds of a clip.
_SECONDS_PER_JUMP = 5


def frame_range(stride=None, start_sec=None, end_sec=None):
    """(stride, start, end), checked. None where nothing is set."""
    times = []
    for value, name in ((start_sec, "startSec"), (end_sec, "endSec")):
        seconds = number_of(value)
        if not is_blank(value) and (seconds is None or seconds < 0):
            raise NanoodleError("%s must be a non-negative time in seconds" % name, code="invalid-setting")
        times.append(seconds)
    start, end = times
    step = number_of(stride)
    if not is_blank(stride) and not (isinstance(step, int) and 1 <= step < 2 ** 53):
        raise NanoodleError("stride must be a positive integer", code="invalid-setting")
    if end is not None and end < (start or 0):
        raise NanoodleError("endSec must be at or after startSec", code="invalid-setting")
    return step, start, end


def _frame_times(in_path, cancel_check, deadline):
    """(the timestamp of every picture in display order, seconds per tick)."""
    # The frame-by-frame probe can be much larger than a normal metadata probe.
    # Spool stdout to a temporary file and check its size while the child runs.
    with tempfile.TemporaryFile() as probe_file:
        def check_probe():
            if cancel_check:
                cancel_check()
            if os.fstat(probe_file.fileno()).st_size > _FRAME_PROBE_LIMIT:
                raise _failed("ffprobe frame timestamp output is too large")

        _run("ffprobe", [
            "-v", "error", "-select_streams", "V:0", "-show_frames",
            "-show_entries", "stream=time_base:frame=best_effort_timestamp",
            "-of", "json", in_path,
        ], cancel_check=check_probe, deadline=deadline, stdout_to=probe_file)
        check_probe()
        probe_file.seek(0)
        try:
            probe = json.load(probe_file)
            units, scale = map(int, probe["streams"][0]["time_base"].split("/"))
            ticks = [frame["best_effort_timestamp"] for frame in probe["frames"]]
            tick = units / scale
        except (ValueError, KeyError, IndexError, TypeError, ZeroDivisionError, RecursionError):
            raise _failed("video has no readable frame timestamps") from None
    if not ticks or tick <= 0:
        raise _failed("video has no readable frame timestamps")
    if any(later < earlier for earlier, later in zip(ticks, ticks[1:])):
        raise _failed("video frame timestamps are missing or out of order")
    return ticks, tick


def _frames_in_range(ticks, tick, count, stride, gap, start, end, from_end):
    """Picture numbers in port order: every ``stride``th, or at least ``gap`` seconds apart."""
    times = [(at - ticks[0]) * tick for at in ticks]
    first = bisect.bisect_left(times, (start or 0) - _TIME_TOLERANCE)
    after = len(times) if end is None else bisect.bisect_right(times, end + _TIME_TOLERANCE)
    numbers = range(first, after)
    if not numbers:
        raise _failed("no video frames in the requested time range")
    if from_end:
        numbers = numbers[::-1]
    if stride:
        return list(numbers[::stride][:count])
    picked = []
    for number in numbers:
        if not picked or abs(times[number] - times[picked[-1]]) + _TIME_TOLERANCE >= gap:
            picked.append(number)
            if len(picked) == count:
                break
    return picked


def frame_pattern(folder, name):
    """``name``, such as frame-%d.png, as ffmpeg numbers it. A % in the folder's own name is no number."""
    return os.path.join(str(folder).replace("%", "%%"), name)


def _save_frames(path, folder, numbers, ra):
    """Pictures by their number, in one pass over the clip. A number may come up more than once."""
    wanted = sorted(set(numbers))
    _ffmpeg(["-i", path, "-map", "0:V:0", "-vf", "select='%s'" % "+".join("eq(n,%d)" % n for n in wanted),
             "-fps_mode", "passthrough", "-frames:v", str(len(wanted)), "-pix_fmt", "yuvj420p", "-q:v", "2",
             "-start_number", "0", frame_pattern(folder, "frame-%d.jpg")], **ra)
    saved = {}
    for i, number in enumerate(wanted):
        frame = os.path.join(folder, "frame-%d.jpg" % i)
        if not os.path.isfile(frame):
            raise _failed("a video frame could not be read")
        saved[number] = _data_url_from_file(frame, "image/jpeg")
    return [saved[number] for number in numbers]


def _jump_to_frame(path, folder, seconds, ra):
    """The picture at a time, or None when the clip shows nothing from there on."""
    frame = os.path.join(folder, "jump.jpg")
    _ffmpeg(["-ss", str(seconds), "-i", path, "-map", "0:V:0",
             # FFmpeg 8 needs an explicit JPEG format when a late
             # seek returns no picture to negotiate one from.
             "-frames:v", "1", "-pix_fmt", "yuvj420p", "-q:v", "2", frame], **ra)
    if not os.path.isfile(frame) or not os.path.getsize(frame):
        return None
    result = _data_url_from_file(frame, "image/jpeg")
    os.unlink(frame)
    return result


def extract_video_frames(url, count=1, gap=0.5, dir="end", fetcher=None,
                         cancel_check=None, deadline=None, *, stride=None,
                         start_sec=None, end_sec=None):
    """{"frame1": JPEG data URL, ...}. With a stride or a range the real display times
    decide; without them the clip's stated length does, as in the browser."""
    stride, start, end = frame_range(stride, start_sec, end_sec)
    n = max(1, min(MAX_FRAMES, int(number_of(count) or 1)))
    gap = number_of(gap)
    gap = 0.5 if gap is None else max(0, gap)
    from_end = (dir or "end") == "end"
    if cancel_check:
        cancel_check()
    ra = _run_args(cancel_check, deadline)
    with work_folder() as folder:
        path = _write_input(folder, "video", url, fetcher)
        if stride is not None or start is not None or end is not None:
            ticks, tick = _frame_times(path, cancel_check, deadline)
            frames = _save_frames(
                path, folder, _frames_in_range(ticks, tick, n, stride, gap, start, end, from_end), ra)
        else:
            frames = _spaced_frames(path, folder, n, gap, from_end, ra)
    return {"frame%d" % i: frame for i, frame in enumerate(frames, 1)}


def _spaced_frames(path, folder, count, gap, from_end, ra):
    # Audio can outlast the picture. FFmpeg selects the first frame
    # at or after a seek, so aim halfway between the last two frames.
    # A fixed 40 ms offset misses 20 fps video and skips a frame at 60.
    clip = _probe_clip(path, ra)
    if not 0 < clip["duration"] < math.inf:
        raise _failed("video has no readable duration")
    last = max(0.0, clip["duration"] - 1.5 * clip["frame"])
    times = [max(0.0, min(last, last - i * gap if from_end else i * gap)) for i in range(count)]
    frames = []
    if count <= max(2, clip["duration"] / _SECONDS_PER_JUMP):
        for seconds in times:
            frame = _jump_to_frame(path, folder, seconds, ra)
            if frame is None:
                break
            frames.append(frame)
        times = times[len(frames):]
    if not times:
        return frames
    # Many frames, or a variable frame rate or missing video duration that put
    # a time past the final picture: use the actual display timestamps.
    ticks, tick = _frame_times(path, ra["cancel_check"], ra["deadline"])
    numbers = [bisect.bisect_left(ticks, round_half_up((clip["start"] + seconds) / tick)) for seconds in times]
    if (missing := next((i for i, number in enumerate(numbers) if number >= len(ticks)), None)) is not None:
        # Counting back goes on from the real last picture; forward repeats it.
        left = len(numbers) - missing
        tail = _frames_in_range(ticks, tick, left if from_end and gap else 1, None, gap, None, None, True)
        numbers[missing:] = tail + tail[-1:] * (left - len(tail))
    return frames + _save_frames(path, folder, numbers, ra)


# ---- clips ------------------------------------------------------------------------------

def _probe_clip(path, ra):
    result = _ffprobe([
        "-show_entries", "stream=codec_type,width,height,duration,avg_frame_rate:"
        "stream_disposition=attached_pic:stream_side_data=rotation:format=duration,start_time"], path, **ra)
    streams, fmt = result.get("streams", []), result.get("format", {})
    v = next((s for s in streams if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")), None)
    if not v or not v.get("width") or not v.get("height"):
        raise _failed("clip has no video track")
    width, height = v["width"], v["height"]
    if any(d.get("rotation", 0) % 180 == 90 for d in v.get("side_data_list", [])):
        width, height = height, width
    n, d = map(int, v.get("avg_frame_rate", "0/0").split("/"))
    return dict(width=width, height=height, frame=d / n if n > 0 and d > 0 else 1 / 30,
                duration=number_of(v.get("duration")) or number_of(fmt.get("duration")) or 0,
                start=number_of(fmt.get("start_time")) or 0,
                audio=any(s.get("codec_type") == "audio" for s in streams))


_AAC = ("-c:a", "aac", "-b:a", "128k")


def _concat_filtered(paths, dedup, out_path, ra):
    # The concat demuxer can succeed with truncated audio when sample rates differ.
    # Decode each input on its own clock, then join equal-sized pictures and PCM.
    clips = [_probe_clip(path, ra) for path in paths]
    args = ["-filter_complex_threads", "1"]
    for path in paths:
        args.extend(["-threads", "2", "-i", path])
    w, h = clips[0]["width"], clips[0]["height"]
    w, h = w + w % 2, h + h % 2
    audio = any(c["audio"] for c in clips)
    filters, parts = [], []
    for i, c in enumerate(clips):
        skip = c["frame"] if dedup and i > 0 and c["duration"] > c["frame"] else 0
        trim = "trim=start_frame=1," if skip else ""
        filters.append(f"[{i}:V:0]{trim}setpts=PTS-STARTPTS,"
                       f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                       f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v{i}]")
        parts.append(f"[v{i}]")
        if audio:
            if not 0 < c["duration"] < math.inf:
                raise _failed("clip has no readable duration")
            if c["audio"]:
                trim = f"atrim=start={skip:.6f}," if skip else ""
                src = (f"[{i}:a:0]{trim}asetpts=PTS-STARTPTS,"
                       "aresample=48000,aformat=channel_layouts=stereo,apad")
            else:
                # A silent clip must still occupy its place on the audio timeline.
                src = "anullsrc=r=48000:cl=stereo"
            filters.append(f"{src},atrim=duration={c['duration'] - skip:.6f}[a{i}]")
            parts.append(f"[a{i}]")
    filters.append("".join(parts) + f"concat=n={len(clips)}:v=1:a={int(audio)}[v]" + ("[a]" if audio else ""))
    args.extend(["-filter_complex", ";".join(filters), "-map", "[v]"])
    # setpts drops the length of each picture. With one rate for all clips ffmpeg can fill it
    # in; otherwise the last picture would get none and be lost, so give it its own.
    frame = clips[0]["frame"]
    if 1 / 240 <= frame <= 1 and all(c["frame"] == frame for c in clips):
        args.extend(["-r", str(1 / frame)])
    else:
        args.extend(["-fps_mode", "vfr", "-bsf:v",
                     f"setts=duration=if(eq(NEXT_PTS\\,NOPTS)\\,{clips[-1]['frame']}/TB\\,NEXT_PTS-PTS)"])
    args.extend([*h264_args((w, h), 1 / frame, preset="ultrafast", **ra), "-threads", "4"])
    if audio:
        args.extend(["-map", "[a]", *_AAC])
    _ffmpeg([*args, "-movflags", "+faststart", out_path], **ra)


def drops_seam(value):
    """Does a join leave out the first picture of each later clip? Yes unless the step says no."""
    return is_blank(value) or str(value).strip().lower() in ("true", "1")


def concat_videos(urls, dedup=True, fetcher=None, cancel_check=None, deadline=None):
    """Clips after each other as one MP4. Matching MP4s are copied when every picture stays."""
    if not urls or len(urls) < 2:
        raise NanoodleError("wire at least two clips to combine", code="missing-input")
    ra = _run_args(cancel_check, deadline)
    check = cancel_check or (lambda: None)

    def load(url):
        check()
        return media_bytes(url, fetcher)

    clips = []
    if not dedup:
        clips = [load(url) for url in urls]
        joined = mp4cat.join(clips)
        if joined is not None:
            return make_data_url(joined, "video/mp4")
    with work_folder() as folder:
        paths = []
        for i, url in enumerate(urls):
            # With seams to drop, one clip in memory at a time.
            paths.append(_write_bytes(folder, "clip%d" % (i + 1), clips[i] if clips else load(url), url))
        clips.clear()
        out_path = os.path.join(folder, "out.mp4")
        _concat_filtered(paths, dedup, out_path, ra)
        return _data_url_from_file(out_path, "video/mp4")


def _last_picture_end(path, ra):
    """When the last picture ends, from the start of the file, or None when its pictures carry no
    times. Streaming Matroska has no duration header, and what a decode reports can be the time
    at which its last picture starts."""
    found = _ffprobe(["-select_streams", "V:0", "-show_entries",
                      "packet=pts_time,duration_time:format=start_time"], path, **ra)
    times = sorted((at, number_of(packet.get("duration_time"))) for packet in found.get("packets") or ()
                   if (at := number_of(packet.get("pts_time"))) is not None)
    if not times:
        return None
    last, length = times[-1]
    if not length or length <= 0:
        if len(times) < 2:
            return None
        length = last - times[-2][0]
    return last + length - (number_of((found.get("format") or {}).get("start_time")) or 0)


def _picture_duration(path, ra):
    # The old audio track can outlast the picture. Ignore attached covers.
    try:
        streams = _ffprobe(["-select_streams", "V:0", "-show_entries", "stream=duration"], path, **ra).get("streams")
        duration = number_of(streams[0].get("duration")) if streams else None
        if duration is None or duration <= 0:
            duration = _last_picture_end(path, ra)
        if duration and duration > 0:
            return duration
    except NanoodleError as error:
        if error.code not in ("missing-tool", "media-failed"):
            raise
    # Pictures without times (or no ffprobe). Only in that case read the final time of a video-only decode.
    data = _ffmpeg(["-i", path, "-map", "0:V:0", "-fps_mode", "passthrough",
                    "-f", "null", "-", "-progress", "pipe:1"], **ra)
    times = re.findall(rb"^out_time_us=(\d+)", data, re.M)
    if not times or int(times[-1]) <= 0:
        raise _failed("video has no readable duration")
    return int(times[-1]) / 1_000_000


def mux_soundtrack(video_url, audio_url, loop=False, fetcher=None,
                   cancel_check=None, deadline=None):
    """Keep the complete picture. After the new track ends, loop it or play silence."""
    ra = _run_args(cancel_check, deadline)
    with work_folder() as folder:
        v_path = _write_input(folder, "video", video_url, fetcher)
        a_path = _write_input(folder, "audio", audio_url, fetcher)
        out_path = os.path.join(folder, "out.mp4")
        duration = str(_picture_duration(v_path, ra))
        # Count decoded samples. Repeating MP3 timestamps can add a gap
        # for the encoder delay at every seam. Pad one-shot audio instead.
        clock = "asettb=1/sr,asetpts=N" + ("" if loop else ",apad=whole_dur=" + duration)

        def mux(*picture):
            _ffmpeg(["-i", v_path, *(["-stream_loop", "-1"] if loop else []),
                     "-i", a_path, "-map", "0:V:0", "-map", "1:a:0", *picture,
                     "-af", clock, *_AAC, "-t", duration, "-movflags", "+faststart", out_path], **ra)

        try:
            mux("-c:v", "copy")
        except NanoodleError as error:
            if error.code != "media-failed":
                raise
            if "matches no streams" in str(error):
                raise _failed("the audio input has no sound in it") from None
            # MP4 cannot hold this picture format, so encode it. H.264 needs even sides.
            clip = _probe_clip(v_path, ra)
            mux("-vf", "%s,format=yuv420p" % _EVEN, *h264_args(
                (clip["width"], clip["height"]), 1 / clip["frame"], preset="ultrafast", **ra))
        return _data_url_from_file(out_path, "video/mp4")


_EVEN = "pad=ceil(iw/2)*2:ceil(ih/2)*2"


# ---- depth shift ------------------------------------------------------------------------

def depth_shift_plan(shift_x=None, shift_y=None, frames=None, fps=None):
    """(shift x, shift y, frames, fps), each moved into its limits."""
    def within(value, default, low, high):
        n = number_of(value)
        return max(low, min(high, default if n is None else n))

    shift_x, shift_y = within(shift_x, 24, -512, 512), within(shift_y, 0, -512, 512)
    if not shift_x and not shift_y:
        raise NanoodleError("depthshift needs a non-zero shiftX or shiftY", code="invalid-setting")
    return (shift_x, shift_y, within(round_half_up(number_of(frames) or 24), 24, 2, 240),
            within(round_half_up(number_of(fps) or 24), 24, 1, 60))


def depth_shift_video(image_url, depth_url, shift_x=None, shift_y=None, frames=None, fps=None,
                      fetcher=None, cancel_check=None, deadline=None):
    """A seamless loop in which near parts of a picture sway one way and far parts the other.

    ``depth_url`` is white where the picture is near. White moves the whole
    shift, black the same way back and middle grey stays.
    """
    shift_x, shift_y, frames, fps = depth_shift_plan(shift_x, shift_y, frames, fps)
    check = cancel_check or (lambda: None)
    check()
    ra = _run_args(cancel_check, deadline)
    # Two frames at sin(0) and sin(pi) would both stand still.
    ways = [1.0, -1.0] if frames == 2 else [round(math.sin(2 * math.pi * t / frames), 9) for t in range(frames)]
    picture = DepthShift(image_url, depth_url, (shift_x, shift_y), fetcher)
    with work_folder() as folder:
        made = {}       # a sine passes nearly every value twice
        for t, way in enumerate(ways):
            path = os.path.join(folder, "frame-%03d.png" % t)
            if way in made:
                shutil.copyfile(made[way], path)
                continue
            picture.shifted(shift_x * way, shift_y * way, check).save(path, compress_level=1)
            made[way] = path
        out = os.path.join(folder, "out.mp4")
        _ffmpeg(["-framerate", str(fps), "-i", frame_pattern(folder, "frame-%03d.png"), "-vf", _EVEN,
                 *h264_args(picture.size, fps, **ra), "-pix_fmt", "yuv420p", out], **ra)
        return _data_url_from_file(out, "video/mp4")
