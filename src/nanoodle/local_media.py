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
import signal
import subprocess
import tempfile
import threading
import time
from typing import NamedTuple

from . import mp4cat, wav
from .errors import MediaProgramStopped, NanoodleError
from .fields import is_blank, number_of, round_half_up
from .graph import MAX_FRAMES
from .media import as_url, ext_for_mime, make_data_url, media_bytes, sniff_mime
from .pictures import DepthShift, resize_crop_image, resize_plan   # noqa: F401 - resizing kept its old address
from .sound_length import stated_seconds
from .unset import js_parse_float, js_string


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
def work_folder(*, parent=None):
    """A folder of its own for one step. The exit hook removes it when the step's thread cannot."""
    folder = tempfile.mkdtemp(prefix=_TEMP_PREFIX, dir=parent)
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


def _start(bin_name, args, **pipes):
    """Start a program. The exit hook owns it until _end: this thread may be frozen at any moment (daemon worker)."""
    require_tool(bin_name)
    try:
        p = subprocess.Popen([bin_name, *args], **pipes)
    except FileNotFoundError:
        raise _missing_tool(bin_name) from None
    _track_child(p)
    return p


def _end(p):
    """The program is gone when this returns, whether it had finished or not."""
    if p.poll() is None:
        p.kill()
        with contextlib.suppress(Exception):
            p.wait(timeout=2)
    for pipe in filter(None, (p.stdin, p.stdout, p.stderr)):
        with contextlib.suppress(OSError):
            pipe.close()
    _forget_child(p)


class _NoAudioStream(NanoodleError):
    """ffmpeg could open the file, but could not select its first sound track."""

    code = "media-failed"


_LOG_PREFIX = r"^(?:\[[^\]\r\n]+\][ \t]*)*"
_NO_AUDIO_MAP = re.compile(rf"{_LOG_PREFIX}Stream map '([01]:a:0)' matches no streams\.?\r?$", re.I | re.M)
# FFmpeg 8 can omit the selector. Only its adjacent option error identifies the missing stream.
_EMPTY_AUDIO_MAP = re.compile(
    rf"{_LOG_PREFIX}Stream map '' matches no streams\.?\r?\n"
    rf"(?:{_LOG_PREFIX}To ignore this, add a trailing '\?' to the map\.?\r?\n)?"
    rf"{_LOG_PREFIX}Failed to set value '([01]:a:0)' for option 'map': Invalid argument\.?\r?$", re.I | re.M)


def _exit_error(bin_name, p, said):
    # A long output path can push the diagnostic out of the last 400 characters. Keep only the map.
    missing = (_NO_AUDIO_MAP.search(said) or _EMPTY_AUDIO_MAP.search(said)) if bin_name == "ffmpeg" else None
    detail = "Stream map '%s' matches no streams." % missing[1].lower() if missing else _TEMP_PATH.sub("", said)[-400:]
    message = "%s failed (exit %s): %s" % (bin_name, p.returncode, detail or "no message")
    # Popen reports a negative signal number. ffmpeg handles Ctrl-C and SIGTERM itself and exits with 255.
    if p.returncode == 255 or any(-p.returncode == getattr(signal, name, None)
                                  for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGQUIT")):
        return MediaProgramStopped(message)
    if missing:
        return _NoAudioStream(message)
    return NanoodleError(message, code="media-failed")


def _run(bin_name, args, timeout=_PROGRAM_TIMEOUT_S, cancel_check=None, deadline=None,
         stdout_to=subprocess.PIPE):
    """Run a program to its end: (stdout, stderr text). It is killed when the time is up
    or ``cancel_check`` raises, and this returns once it is gone."""
    check = cancel_check or (lambda: None)
    check()
    end = time.monotonic() + timeout
    if deadline is not None:
        end = min(end, deadline)
    p = _start(bin_name, args, stdin=subprocess.DEVNULL, stdout=stdout_to, stderr=subprocess.PIPE)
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
        _end(p)
    said = (stderr or b"").decode("utf-8", "replace").strip()
    if p.returncode != 0:
        raise _exit_error(bin_name, p, said)
    return stdout, said


_QUIET = ("-hide_banner", "-loglevel", "error", "-y")


def _ffmpeg(args, older=None, **run_args):
    """Only errors are printed, so a failure's message holds the cause and not the build banner.

    Before 5.1 -fps_mode was called -vsync, which newer versions have dropped. ``older`` is the
    whole command for such a version when more than that word differs."""
    def run(given):
        return _run("ffmpeg", [*_QUIET, *given], **run_args)[0]
    try:
        return run(args)
    except NanoodleError as error:
        if error.code != "media-failed" or "Unrecognized option 'fps_mode'" not in str(error):
            raise
    return run(older or ["-vsync" if arg == "-fps_mode" else arg for arg in args])


def _ffprobe(args, path, **run_args):
    data, _said = _run("ffprobe", ["-v", "error", *args, "-of", "json", path], **run_args)
    try:
        return json.loads(data)
    except ValueError:
        raise NanoodleError("ffprobe gave no readable answer about this file", code="media-failed") from None


# ---- H.264 ------------------------------------------------------------------------

class _Wanted(NamedTuple):
    """What h264_args is asked for."""
    size: tuple = (1280, 720)
    fps: float = 30
    crf: int = 18
    preset: str | None = None
    bitrate: int | None = None
    seconds: float | None = None


def _by_bitrate(name):
    """For encoders without a constant quality we can rely on: the wanted bit rate, or one that suits the picture."""
    def arguments(want):
        rate = want.bitrate or round(max(1e6, want.size[0] * want.size[1] * want.fps * 0.5))
        return ["-c:v", name, "-b:v", str(rate), *(["-bf", "0"] if want.bitrate else [])]
    return arguments


def _x264(want):
    out = ["-c:v", "libx264", *(["-preset", want.preset] if want.preset else [])]
    if not want.bitrate:
        return [*out, "-crf", str(want.crf)]
    if want.seconds:
        limit = str(round_half_up(want.bitrate * want.seconds / (want.seconds + 1)))
        out += ["-crf", str(want.crf), "-maxrate", limit, "-bufsize", limit]
    else:
        out += ["-b:v", str(want.bitrate)]
    # Without fps, a filter or an uneven clip can leave the pictures a second out.
    return [*out, "-profile:v", "baseline", "-x264-params", "fps=%d/1000" % round_half_up(want.fps * 1000)]


def _openh264(want):
    if want.bitrate:
        return [*_by_bitrate("libopenh264")(want), "-rc_mode", "bitrate"]
    return ["-c:v", "libopenh264", "-rc_mode", "off"]


# In order of preference. libopenh264 alone aims at 2 Mbit/s, which ruins large pictures.
_H264_ENCODERS = (
    ("libx264", _x264),
    ("libopenh264", _openh264),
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
                    if _encodes(build(_Wanted((256, 256), preset="ultrafast")), run_args):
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


def h264_args(size=(1280, 720), fps=30, crf=18, preset=None, bitrate=None, seconds=None, **run_args):
    """ffmpeg arguments that encode H.264 on this computer.

    ``crf`` and ``preset`` are for libx264, ``size`` and ``fps`` for encoders that need a bit rate. ``bitrate``:
    bits a second to aim at, without B-frames. With ``seconds``, the length of the clip, libx264 does not go
    over it: its buffer adds one second's worth.
    """
    build = _working_encoder(run_args)
    if build is None:
        raise NanoodleError(
            "this ffmpeg has no working H.264 encoder (tried %s). Install an ffmpeg build with libx264."
            % ", ".join(dict.fromkeys(name for name, _build in _H264_ENCODERS)), code="missing-tool")
    return build(_Wanted(size, fps, crf, preset, bitrate, seconds))


# ---- files --------------------------------------------------------------------------

def _is_playlist(data):
    """Whether this is a list of other files: HLS, DASH or ffmpeg's own. ffmpeg would open each one, whatever
    path or address it names. It looks for DASH in the first megabyte, up to a zero byte."""
    start = data[:1 << 20].partition(b"\0")[0].decode("utf-8-sig", "replace")
    return re.search(r"\A\s*(?:#EXTM3U|ffconcat)|<MPD", start, re.I) is not None


def _write_bytes(folder, name, data, url=""):
    """Write one input. The bytes decide the extension; the link only helps with unknown ones. ffmpeg runs an
    .avs file as a script."""
    if _is_playlist(data):
        raise NanoodleError("this is a playlist, a list of other files, and not the picture, sound or video itself",
                            code="media-failed")
    named = re.match(r"https?:[^?#]*\.([a-z0-9]{2,5})(?:[?#]|$)", as_url(url), re.I)
    extension = ext_for_mime(sniff_mime(data))
    if extension == "bin" and named and named[1].lower() != "avs":
        extension = named[1].lower()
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
    from .pictures import upright_bytes
    if cancel_check:
        cancel_check()
    ra = _run_args(cancel_check, deadline)
    with work_folder() as d:
        in_path = _write_bytes(d, "in", upright_bytes(media_bytes(url, fetcher), **ra), url)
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
                    # Colours are scaled by their opacity, or the edge of a cut-out gets a dark line.
                    "color=c=white:s=%dx%d[bg];[0:v]format=gbrap16le,premultiply=inplace=1,scale=%d:%d,format=rgba[fg];"
                    "[bg][fg]overlay=shortest=1:format=rgb:alpha=premultiplied,format=yuvj420p" % (w, h, w, h),
                    "-frames:v", "1", "-q:v", str(q), out_path], **ra)
                result = _data_url_from_file(out_path, "image/jpeg")
                if len(result) <= budget:
                    return result
            s *= 0.75
        raise NanoodleError("couldn't shrink an image small enough for the decision model", code="body-too-large")


# ---- sound ----------------------------------------------------------------------------

# The bytes that a WAV header of ffmpeg can take before the sound.
_WAV_HEADER_ROOM = 128
# Long enough for ten hours of sound on a slow computer.
_CUT_S = 10 * 60
# ffmpeg begins to decode this many seconds before a cut: the first frames of an MP3 need the ones before them, and would
# be silent.
_RUN_UP = 1


def seek_to(seconds):
    """ffmpeg's option to begin reading at this second. None for the start: a jump to 0 drops the first packet of a clip
    whose sound begins a little before its picture, as Opus does in a WebM."""
    return ["-ss", "%.6f" % seconds] if seconds > 0 else []


def trim_audio_to_wav(url, start, length, sound=wav.SPEECH_RATE, fetcher=None, whole_if_blank=False,
                      cancel_check=None, deadline=None, on_reduced=lambda rate: None):
    """A piece of a sound as WAV. Without a length above 0 it is 30 seconds, or
    with ``whole_if_blank`` the rest of the clip. A common WAV file needs no ffmpeg.
    ``sound`` and ``on_reduced`` as in wav.cut."""
    check = cancel_check or (lambda: None)
    check()
    start, length = max(0, number_of(start) or 0), number_of(length) or 0
    default = None if whole_if_blank else wav.DEFAULT_TRIM_SECONDS
    data = media_bytes(url, fetcher)
    cut = wav.cut(data, start, length, sound, default, check, on_reduced)
    if cut is None:
        try:
            cut = _cut_with_ffmpeg(data, url, start, length, sound, default, _run_args(cancel_check, deadline),
                                   on_reduced)
        except NanoodleError as error:
            # Without ffmpeg many channels become one.
            if error.code == "missing-tool":
                cut = wav.cut(data, start, length, wav.SPEECH_RATE, default, check)
            if cut is None:
                raise
    return make_data_url(cut, "audio/wav")


def _probed(path, run_args):
    """What ffprobe says about a file: (its seconds, how long after the picture its sound begins). (None, 0) without
    ffprobe, and for a file that does not say."""
    try:
        said = _ffprobe(["-select_streams", "a:0", "-show_entries", "format=duration,start_time:stream=start_time"], path,
                        **run_args)
    except NanoodleError as error:
        if error.code not in ("missing-tool", "media-failed"):
            raise
        return None, 0
    file, sound = said.get("format", {}), next(iter(said.get("streams") or ()), {})
    begins, file_begins = number_of(sound.get("start_time")), number_of(file.get("start_time"))
    return number_of(file.get("duration")), 0 if None in (begins, file_begins) else max(0, begins - file_begins)


def sound_seconds(data, url, run_args):
    """The length of a sound, None when nothing here can tell."""
    seconds = stated_seconds(data)
    if seconds is None:
        with work_folder() as folder:
            seconds, _late = _probed(_write_bytes(folder, "sound", data, url), run_args)
    return seconds


def _cut_with_ffmpeg(data, url, start, length, sound, default, ra, on_reduced):
    with work_folder() as folder:
        path = _write_bytes(folder, "sound", data, url)
        # When nothing says how long it is, ffmpeg still cuts what there is.
        whole, late = _probed(path, ra)
        stated = stated_seconds(data, only_sound=True)
        start, seconds = wav.piece(start, length, whole if stated is None else stated, default)
        # A place in the sound, which can begin later than the picture.
        out, place, early = os.path.join(folder, "piece.wav"), start + late, min(start, _RUN_UP)

        def write(*quality):
            _ffmpeg([*seek_to(place - early), "-i", path, "-ss", "%.6f" % early,
                     *(["-t", str(seconds)] if seconds is not None else []),
                     "-vn", *quality, "-c:a", "pcm_s16le", "-f", "wav", out], timeout=_CUT_S, **ra)

        def write_own():
            """The clip's own sound, or in mono at the best rate that is allowed."""
            # ffmpeg stops soon after this many bytes, so a file that is not longer is complete.
            most = math.floor((wav.MOST_CHARS.get(sound, wav.MOST_CHARS["full"]) - 100) * 3 / 4) + _WAV_HEADER_ROOM
            write("-af", "aformat=channel_layouts=mono|stereo", "-fs", str(most))
            rate, channels = wav.head_of(out)
            if sound == "speech" and os.path.getsize(out) / rate / channels / 2 > wav.LONG_SPEECH:
                write("-ac", "1", "-ar", str(wav.SPEECH_RATE))
                return
            smaller, used = [way.rate for way in wav.copies(0, rate, channels)[1:]], None
            while smaller and os.path.getsize(out) > most:
                used = smaller.pop(0)
                write("-ac", "1", "-ar", str(used), *(["-fs", str(most)] if smaller else []))
            if used and sound == "full":
                on_reduced(used)
        try:
            if isinstance(sound, str) and not (sound == "speech" and (seconds or 0) > wav.LONG_SPEECH):
                write_own()
            else:
                write("-ac", "1", "-ar", str(wav.SPEECH_RATE if isinstance(sound, str) else sound))
        except NanoodleError as error:
            if isinstance(error, _NoAudioStream) or re.search("does not contain any stream|no audio", str(error), re.I):
                raise _failed("this clip has no sound in it — pick one that has, or turn on audio in the step that "
                              "makes the video") from None
            if re.search("Invalid data|could not find codec", str(error), re.I):
                raise _failed("couldn't decode that audio for trimming (unsupported format?)") from None
            raise
        with open(out, "rb") as f:
            cut = f.read()
    if len(cut) <= 100:     # only a header
        raise _failed("there is no sound at the start point — pick an earlier start")
    return cut


# What voice models take: mono at this rate.
_SAMPLE_RATE = 24000
# This much more than the limit still goes out whole.
_SPARE_SECONDS = 0.5


def _is_mp3(data):
    """AAC in a bare stream starts almost like an MP3, but names no layer."""
    return sniff_mime(data) == "audio/mpeg" and (data[0] != 0xff or data[1] & 0x06 != 0)


def sample_file(url, seconds, most, fetcher=None, cancel_check=None, deadline=None):
    """(a recording as a data: URL for a model that copies its voice, whether a part was left out). An MP3 or WAV that
    is short enough and has at most ``most`` characters stays as it is. Anything else becomes a mono WAV of its first
    ``seconds``."""
    data = media_bytes(url, fetcher)
    file, length = make_data_url(data), sound_seconds(data, url, _run_args(cancel_check, deadline))
    fits = length is not None and length <= seconds + _SPARE_SECONDS
    if fits and len(file) <= most and (_is_mp3(data) or sniff_mime(data) == "audio/wav"):
        return file, False
    piece = trim_audio_to_wav(file, 0, seconds, _SAMPLE_RATE, cancel_check=cancel_check, deadline=deadline)
    is_full = len(piece) * 3 / 4 >= seconds * _SAMPLE_RATE * 2
    return piece, is_full if length is None else not fits


def extract_audio_to_wav(url, start, length, sound=wav.SPEECH_RATE, **options):
    """The same for the sound of a video, up to its end unless a length is given."""
    return trim_audio_to_wav(url, start, length, sound, whole_if_blank=True, **options)


# ---- reading a clip -------------------------------------------------------------------

# Half a millisecond. Times in files are rounded, in WebM to whole milliseconds.
_SLACK = 0.0005
# Makes the pixels square, as a browser shows them: the shorter side grows.
_SQUARE = "scale=round(iw*max(sar\\,1)):round(ih/min(sar\\,1)),setsar=1"
# The pixel formats of ffmpeg that can have see-through parts, and what reads those of a WebM.
_WITH_ALPHA = re.compile(r"rgba|bgra|argb|abgr|gbrap|yuva|ya\d|ayuv|vuya|pal8", re.A)
_CLEAR_READERS = {"vp8": "libvpx", "vp9": "libvpx-vp9"}
_AS_JPEG = ["-pix_fmt", "yuvj420p", "-q:v", "2"]


def _probe_clip(path, ra):
    """What a file says about its picture: the size it is shown at, how many seconds it lasts (0 when it
    does not say) and how far apart the pictures are. ``even``: they are all that far apart, for sure.
    ``begins``: seconds from the start of the file to the first picture. ``colors``: how they are stored, None
    for what the file does not name. A browser then takes it as ``usual``, which goes by the height it is
    stored with, but not for VP9. ``sound_begins``: the same as ``begins`` for its first sound, None without one.
    ``mono``: has that one channel? ``clear``: None when no part of a picture can be see-through, else what ffmpeg
    needs before the file to read those parts."""
    result = _ffprobe([
        # Before 5.1 "stream_side_data=rotation" is an error.
        "-show_entries", "stream=codec_type,codec_name,pix_fmt,width,height,sample_aspect_ratio,color_space,"
        "color_primaries,color_transfer,start_time,duration,avg_frame_rate,r_frame_rate,channels:"
        "stream_disposition=attached_pic:stream_tags:stream_side_data_list:format=start_time,duration"], path, **ra)
    streams = result.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")), None)
    if not v or not v.get("width") or not v.get("height"):
        raise _failed("clip has no video track")

    def pair(text, separator):
        parts = [number_of(part) or 0 for part in str(text).split(separator)]
        return parts if len(parts) == 2 and min(parts) > 0 else None

    across, down = pair(v.get("sample_aspect_ratio"), ":") or (1, 1)
    width, height = (round_half_up(v["width"] * max(across / down, 1)),
                     round_half_up(v["height"] / min(across / down, 1)))
    if any(d.get("rotation", 0) % 180 == 90 for d in v.get("side_data_list", [])):
        width, height = height, width
    n, d = pair(v.get("avg_frame_rate"), "/") or (30, 1)
    stated, file = number_of(v.get("duration")) or 0, result.get("format", {})
    sound = next((s for s in streams if s.get("codec_type") == "audio"), None)

    def begins(stream):
        first, file_first = number_of(stream.get("start_time")), number_of(file.get("start_time"))
        return None if None in (first, file_first) else first - file_first

    def named(key):
        return None if v.get(key) in (None, "", "unknown", "reserved", "gbr") else v[key]
    # The readers that ffmpeg takes for VP8 and VP9 leave the see-through parts out.
    says = any(name.lower() == "alpha_mode" and value == "1" for name, value in v.get("tags", {}).items())
    reader = _CLEAR_READERS.get(v.get("codec_name")) if says else None

    return dict(width=width, height=height, frame=d / n,
                duration=stated or number_of(file.get("duration")) or 0,
                presentation=number_of(file.get("duration")) or 0,
                begins=begins(v) or 0, sound_begins=begins(sound or {}),
                colors=dict(usual="smpte170m" if v["height"] < 720 or v.get("codec_name") == "vp9" else "bt709",
                            matrix=named("color_space"), primaries=named("color_primaries"),
                            transfer=named("color_transfer")),
                # Matroska can state one rate for uneven pictures. It never states the length of a stream.
                even=stated > 0 and v.get("avg_frame_rate") == v.get("r_frame_rate"),
                audio=sound is not None, mono=sound is not None and sound.get("channels") == 1,
                clear=["-c:v", reader] if reader else [] if _WITH_ALPHA.match(v.get("pix_fmt", "")) else None)


def _read_pictures(path, ra):
    """(where the file's own clock starts, [(when a picture appears, how long it stays), ...]) in seconds,
    counted from that start and in order. Nothing is decoded. The list is empty when a picture has no
    time, as in AVI files with B-frames."""
    found = _ffprobe(["-select_streams", "V:0", "-show_entries",
                      "packet=pts_time,duration_time,flags:format=start_time"], path, **ra)
    start = number_of((found.get("format") or {}).get("start_time")) or 0
    times = [(number_of(packet.get("pts_time")), number_of(packet.get("duration_time")) or 0)
             for packet in found.get("packets") or ()
             if "D" not in packet.get("flags", "")]     # left out by the file's edit list
    if any(at is None for at, _length in times):
        return start, []
    return start, sorted((at - start, length) for at, length in times)


def _end_of(pictures):
    """When the last of these pictures ends, None when that is not known. A stated length of 1 ms is only
    the tick of a recording's clock. Without a real one it stays as long as the one before."""
    if not pictures:
        return None
    last, length = pictures[-1]
    if length > 0.001:
        return last + length
    return last + last - pictures[-2][0] if len(pictures) > 1 else None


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


_NO_FRAMES = "No video frames in the requested range"


def _frames_on_screen(path, ticks, tick, count, gap, start, end, from_end, ra):
    """Picture numbers for a time range of a WebM: the picture on screen at each time. A browser gets no list of the
    pictures in such a file, so the page cannot count them, and this step gives the same ones."""
    clock, pictures = _read_pictures(path, ra)
    length = _probe_clip(path, ra)["duration"] or _end_of(pictures) or 0
    if length <= 0:
        raise _failed("video has no readable duration")
    start = start or 0
    last = min(length - 0.001, math.inf if end is None else end)     # inside the last picture
    if start > last:
        raise _failed(_NO_FRAMES)
    starts, picked = [at * tick - clock - _SLACK for at in ticks], []
    for i in range(count):
        time = last - i * gap if from_end else start + i * gap
        if not start - _TIME_TOLERANCE <= time <= last + _TIME_TOLERANCE:
            break
        picked.append(max(0, bisect.bisect_right(starts, time) - 1))
    return picked


def _is_webm(path):
    with open(path, "rb") as f:
        return f.read(4) == b"\x1a\x45\xdf\xa3"


def no_clear_reader(error):
    """The error to give when ffmpeg failed because it lacks the reader for see-through parts that _probe_clip names,
    else ``error`` itself."""
    found = re.search("unknown decoder '([^']+)'", str(error), re.I)
    return NanoodleError("this ffmpeg cannot read the see-through parts of the clip. Install an ffmpeg build with %s."
                         % found[1], code="missing-tool") if found else error


def _frames_in_range(ticks, tick, count, stride, gap, start, end, from_end):
    """Picture numbers in port order: every ``stride``th, or at least ``gap`` seconds apart."""
    times = [(at - ticks[0]) * tick for at in ticks]
    first = bisect.bisect_left(times, (start or 0) - _TIME_TOLERANCE)
    after = len(times) if end is None else bisect.bisect_right(times, end + _TIME_TOLERANCE)
    numbers = range(first, after)
    if not numbers:
        raise _failed(_NO_FRAMES)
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


def _save_frames(path, folder, clip, count, numbers, ra):
    """Pictures by their number, in one pass over the clip. A number may come up more than once. ``count`` of them were
    asked for."""
    wanted, clear, usual = sorted(set(numbers)), clip["clear"], clip["colors"]["usual"]

    def save(ending, square, as_picture):
        select = "select='%s',%s" % ("+".join("eq(n,%d)" % n for n in wanted), square)
        _ffmpeg([*(clear or ()), "-i", path, "-map", "0:V:0", "-vf", select, "-fps_mode", "passthrough",
                 "-frames:v", str(len(wanted)), *as_picture, "-start_number", "0",
                 frame_pattern(folder, "frame-%d" + ending)], **ra)
        paths = [os.path.join(folder, "frame-%d%s" % (i, ending)) for i in range(len(wanted))]
        if not all(map(os.path.isfile, paths)):
            raise _failed("a video frame could not be read")
        return paths
    if clear is None:
        frames = [_data_url_from_file(frame, "image/jpeg") for frame in save(".jpg", _SQUARE, _AS_JPEG)]
    else:
        # A PNG holds red, green and blue, and ffmpeg would count every unnamed matrix as that of a small clip.
        square = _SQUARE if clip["colors"]["matrix"] else _SQUARE.replace(",setsar", ":in_color_matrix=%s,setsar" % usual)
        try:
            paths = save(".png", square, ["-pix_fmt", "rgba"])
        except NanoodleError as error:
            raise no_clear_reader(error) from None
        frames = _clear_stills(paths, _MOST_CLEAR / count, ra)
    saved = dict(zip(wanted, frames))
    return [saved[number] for number in numbers]


# Characters that pictures with see-through parts can take together.
_MOST_CLEAR = 64 * 1024 * 1024


def _clear_stills(paths, share, ra):
    """The PNG files of a clip that can have see-through parts, as data: URLs. A JPEG would paint those parts, so only a
    picture without any becomes one. One that takes more than its ``share`` of the room becomes a WebP."""
    from PIL import Image

    def drawn_as(path, kind, *args):
        _ffmpeg(["-i", path, *args, "%s.%s" % (path, kind)], **ra)
        return _data_url_from_file("%s.%s" % (path, kind), "image/" + kind)
    urls = []
    for path in paths:
        url = _data_url_from_file(path, "image/png")
        with Image.open(path) as picture:
            is_clear = picture.getextrema()[3][0] < 255
        if not is_clear:
            url = drawn_as(path, "jpeg", *_AS_JPEG)
        elif len(url) > share:
            try:
                url = drawn_as(path, "webp", "-c:v", "libwebp", "-quality", "90")
            except NanoodleError as error:      # not every ffmpeg writes WebP
                if error.code != "media-failed":
                    raise
        urls.append(url)
        if sum(map(len, urls)) > _MOST_CLEAR and not all(one.startswith("data:image/jpeg") for one in urls):
            raise _failed("These frames are larger than 64 MB together. Take fewer frames or use a smaller video.")
    return urls


def _jump_to_frame(path, folder, seconds, ra):
    """The picture at a time, or None when the clip shows nothing from there on."""
    frame = os.path.join(folder, "jump.jpg")

    def grab(at):
        _ffmpeg(["-ss", str(at), "-i", path, "-map", "0:V:0", "-vf", _SQUARE,
                 # FFmpeg 8 needs an explicit JPEG format when a late
                 # seek returns no picture to negotiate one from.
                 "-frames:v", "1", *_AS_JPEG, frame], **ra)

    try:
        grab(seconds)
    except NanoodleError as error:
        if error.code != "media-failed" or seconds <= 0:
            raise
        # The last pictures of a damaged file cannot be decoded: step back once before giving up.
        grab(max(0, seconds - 0.5))
    if not os.path.isfile(frame) or not os.path.getsize(frame):
        return None
    result = _data_url_from_file(frame, "image/jpeg")
    os.unlink(frame)
    return result


def extract_video_frames(url, count=1, gap=0.5, dir="end", fetcher=None,
                         cancel_check=None, deadline=None, *, stride=None,
                         start_sec=None, end_sec=None):
    """{"frame1": data URL, ...}, JPEG but where a picture has see-through parts. With a stride or a range the
    real display times decide; without them the clip's stated length does, as in the browser."""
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
        clip = _probe_clip(path, ra)
        if stride is not None or start is not None or end is not None:
            ticks, tick = _frame_times(path, cancel_check, deadline)
            if stride is None and (gap > 0 or n == 1) and _is_webm(path):
                numbers = _frames_on_screen(path, ticks, tick, n, gap, start, end, from_end, ra)
            else:
                numbers = _frames_in_range(ticks, tick, n, stride, gap, start, end, from_end)
            frames = _save_frames(path, folder, clip, n, numbers, ra)
        else:
            frames = _spaced_frames(path, folder, clip, n, gap, from_end, ra)
    return {"frame%d" % i: frame for i, frame in enumerate(frames, 1)}


def _spaced_frames(path, folder, clip, count, gap, from_end, ra):
    """Pictures ``gap`` seconds apart. Forward it is the first one at or after each time, as ffmpeg finds
    it. Back from the last one it is the picture that is on screen at that time."""
    clock, pictures = _read_pictures(path, ra)
    starts = [at - _SLACK for at, _length in pictures]
    last = starts[-1] if starts else _last_by_length(path, ra)
    times = [last - i * gap if from_end else min(i * gap, last) for i in range(count)]
    if from_end and starts:
        times = [starts[max(0, bisect.bisect_right(starts, time + _SLACK) - 1)] for time in times]
    times = [max(0, time) for time in times]
    frames = []
    if clip["clear"] is None and count <= max(2, last / _SECONDS_PER_JUMP):
        for seconds in times:
            frame = _jump_to_frame(path, folder, seconds, ra)
            if frame is None:
                break
            frames.append(frame)
        times = times[len(frames):]
    if not times:
        return frames
    # Many frames, or a file whose pictures end before it says: count the pictures. A time past the
    # last one means the last one.
    ticks, tick = _frame_times(path, ra["cancel_check"], ra["deadline"])
    numbers = [bisect.bisect_left(ticks, round_half_up((clock + seconds) / tick), 0, len(ticks) - 1)
               for seconds in times]
    return frames + _save_frames(path, folder, clip, count, numbers, ra)


STILLS = 16


def video_stills(url, cancel_check=None, deadline=None):
    """What a video shows, for a model that writes a program with it: its size as a viewer sees it, its seconds,
    whether it has a sound, and up to 16 pictures, each from the middle of its share of the clip."""
    ra = _run_args(cancel_check, deadline)
    with work_folder() as folder:
        path = _write_input(folder, "video", url)
        found = _ffprobe(["-show_entries", "stream=codec_type,width,height,duration:stream_disposition=attached_pic:"
                                           "format=duration"], path, **ra)
        streams = found.get("streams") or []
        picture = next((stream for stream in streams if stream.get("codec_type") == "video"
                        and not (stream.get("disposition") or {}).get("attached_pic")), None)
        if picture is None:
            raise _failed("the file has no picture track")
        lengths = [js_parse_float(value) for value in (picture.get("duration"), found.get("format", {}).get("duration"))]
        seconds = min((length for length in lengths if length > 0), default=math.inf)
        if math.isinf(seconds):
            raise _failed("video has no readable duration")
        _ffmpeg(["-i", path, "-map", "0:V:0", "-vf",
                 "fps=%d/%s:round=near,scale=480:480:force_original_aspect_ratio=decrease:force_divisible_by=2"
                 % (STILLS, js_string(seconds)), "-frames:v", str(STILLS), "-pix_fmt", "yuvj420p", "-q:v", "4",
                 "-start_number", "0", os.path.join(folder, "still-%d.jpg")], **ra)
        paths = [os.path.join(folder, "still-%d.jpg" % i) for i in range(STILLS)]
        stills = [_data_url_from_file(still, "image/jpeg") for still in paths
                  if os.path.exists(still) and os.path.getsize(still)]
        if not stills:
            raise _failed("no picture could be read from the video")
        still = _ffprobe(["-select_streams", "v:0", "-show_entries", "stream=width,height"], paths[0], **ra)["streams"][0]
    width, height = picture["width"], picture["height"]
    if (width - height) * (still["width"] - still["height"]) < 0:
        width, height = height, width       # a phone stores an upright clip lying down
    return {"width": width, "height": height, "seconds": round_half_up(seconds * 100) / 100,
            "sound": any(stream.get("codec_type") == "audio" for stream in streams), "stills": stills}


def _last_by_length(path, ra):
    """Just before the last picture, for a file that gives no times: a full picture before the end,
    and a little more."""
    clip = _probe_clip(path, ra)
    if clip["duration"] <= 0:
        raise _failed("video has no readable duration")
    return clip["duration"] - 1.5 * clip["frame"]


# ---- clips ------------------------------------------------------------------------------

_AAC = ("-c:a", "aac", "-b:a", "128k")


def _measure_clip(path, ra):
    """A clip as a join needs it: with how long its first and last picture stay. ``first`` is 0 when there
    is no other. ``fps`` is the mean. Only a clip that may be uneven, or does not state its length, is read for this."""
    clip = _probe_clip(path, ra)
    duration, frame = clip["duration"], clip["frame"]
    pictures = [] if clip["even"] else _read_pictures(path, ra)[1]
    if not pictures:
        return dict(clip, fps=1 / frame, first=frame if duration > frame else 0, last=frame)
    begin = pictures[0][0]
    # An uneven MP4 with B-frames can state a length that ends before its last picture.
    length = max(duration, (_end_of(pictures) or begin) - begin)
    return dict(clip, duration=length, fps=len(pictures) / length if length > 0 else 1 / frame,
                first=pictures[1][0] - begin if len(pictures) > 1 else 0,
                last=max(0, length - (pictures[-1][0] - begin)) or frame,
                even=all(abs(at - begin - i * frame) < 3 * _SLACK for i, (at, _length) in enumerate(pictures)))


def _join_graph(clips, size, dedup, closing=""):
    """The filters that join these clips as [v], and [a] when one has sound. ``closing`` are more
    filters for the last picture."""
    w, h = size
    audio = any(c["audio"] for c in clips)
    filters, parts = [], []
    for i, c in enumerate(clips):
        skip = c["first"] if dedup and i > 0 else 0
        trim = "trim=start_frame=1," if skip else ""
        filters.append(f"[{i}:V:0]{trim}{closing if i == len(clips) - 1 else ''}setpts=PTS-STARTPTS,{_SQUARE},"
                       f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                       f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v{i}]")
        parts.append(f"[v{i}]")
        if audio:
            if not 0 < c["duration"] < math.inf:
                raise _failed("clip has no readable duration")
            if c["audio"]:
                trim = f"atrim=start={skip:.6f}," if skip else ""
                # One channel goes to both sides as loud as it is. By itself ffmpeg takes 3 dB off.
                stereo = "pan=stereo|c0=c0|c1=c0" if c["mono"] else "aformat=channel_layouts=stereo"
                src = f"[{i}:a:0]{trim}asetpts=PTS-STARTPTS,aresample=48000,{stereo},apad"
            else:
                # A silent clip must still occupy its place on the audio timeline.
                src = "anullsrc=r=48000:cl=stereo"
            filters.append(f"{src},atrim=duration={c['duration'] - skip:.6f}[a{i}]")
            parts.append(f"[a{i}]")
    filters.append("".join(parts) + f"concat=n={len(clips)}:v=1:a={int(audio)}[v]" + ("[a]" if audio else ""))
    return ";".join(filters)


def _concat_filtered(paths, dedup, out_path, ra):
    # The concat demuxer can succeed with truncated audio when sample rates differ.
    # Decode each input on its own clock, then join equal-sized pictures and PCM.
    clips = [_measure_clip(path, ra) for path in paths]
    args = ["-filter_complex_threads", "1"]
    for path in paths:
        args.extend(["-threads", "2", "-i", path])
    w, h = clips[0]["width"], clips[0]["height"]
    size = w + w % 2, h + h % 2
    frame, last = clips[0]["frame"], clips[-1]["last"]
    encoder = h264_args(size, 1 / frame, preset="ultrafast", **ra)
    sound = ["-map", "[a]", *_AAC] if any(c["audio"] for c in clips) else []

    def join(graph, *timing):
        return [*args, "-filter_complex", graph, "-map", "[v]", *timing, *encoder, "-threads", "4", *sound,
                "-movflags", "+faststart", out_path]

    # setpts drops the length of each picture. With one rate for all clips ffmpeg can fill it
    # in; otherwise the last picture would get none and be lost, so give it its own.
    if 1 / 240 <= frame <= 1 and all(c["even"] and c["frame"] == frame for c in clips):
        _ffmpeg(join(_join_graph(clips, size, dedup), "-r", str(1 / frame)), **ra)
        return
    # An older setts cannot set lengths. Show the last picture twice there: only the copy is lost.
    # The copy of a picture without a length comes at the same time, so move it.
    copied = f"tpad=stop=1:stop_mode=clone,setpts=PTS+eq(PTS\\,PREV_INPTS)*{last}/TB,"
    _ffmpeg(join(_join_graph(clips, size, dedup), "-fps_mode", "vfr", "-bsf:v",
                 f"setts=duration=if(eq(NEXT_PTS\\,NOPTS)\\,{last}/TB\\,NEXT_PTS-PTS)"),
            older=join(_join_graph(clips, size, dedup, copied), "-vsync", "vfr", "-enc_time_base", "1/90000"), **ra)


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


def _picture_duration(path, late, ra):
    # The old audio track can outlast the picture. Count only the pictures, without attached covers, and
    # read them unless they are even: other files can state a length that ends before the last, or none.
    # Sound can begin before the pictures. With ``late`` that time counts for every file.
    try:
        clip = _probe_clip(path, ra)
        if clip["even"]:
            duration = clip["duration"] + (clip["begins"] if late else 0)
        else:
            duration = _end_of(_read_pictures(path, ra)[1])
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
                   cancel_check=None, deadline=None, *, volumes=None):
    """Keep the complete picture. After the new track ends, loop it or play silence. ``volumes``: keep the
    video's own sound too, both at these factors, (video, new sound)."""
    ra = _run_args(cancel_check, deadline)
    with work_folder() as folder:
        v_path = _write_input(folder, "video", video_url, fetcher)
        a_path = _write_input(folder, "audio", audio_url, fetcher)
        out_path = os.path.join(folder, "out.mp4")
        seconds = _picture_duration(v_path, volumes is not None, ra)
        if volumes:
            from .audio_mix import mix_soundtrack
            a_path, loop = mix_soundtrack(v_path, a_path, seconds, loop, volumes, folder, ra), False
        duration = str(seconds)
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
            if isinstance(error, _NoAudioStream):
                raise _failed("the audio input has no sound in it") from None
            # MP4 cannot hold this picture format, so encode it. H.264 needs even sides.
            clip = _probe_clip(v_path, ra)
            mux("-vf", "%s,format=yuv420p" % _EVEN, "-fps_mode", "vfr", *h264_args(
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
    picture = DepthShift(image_url, depth_url, (shift_x, shift_y), fetcher, **ra)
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
