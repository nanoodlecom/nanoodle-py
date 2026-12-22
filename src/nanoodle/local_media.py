"""Local media ops (resize / vframes / combine / soundtrack / trim / extractaudio).

Headless path shells out to ffmpeg/ffprobe on PATH — a soft dependency (not a
PyPI package), matching nanoodle-js. Behaviour mirrors the browser (resizePlan,
trim defaults, vframes seek math, concat, soundtrack mux). Outputs are data:
URLs for the MediaRef pipeline.
"""

from __future__ import annotations

import atexit
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time

from .errors import NanoodleError
from .graph import MAX_FRAMES
from .media import MEDIA_INLINE_MAX, make_data_url, parse_data_url, sniff_mime


# ---- children must not outlive this interpreter -----------------------------
# _run() kills its ffmpeg child from the worker thread, in a `finally`. That is
# enough while the interpreter WAITS for the worker. Run-pool workers are now
# daemon threads (workflow._DaemonPool), and a daemon thread is frozen at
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

_CHILDREN = {}
_CHILDREN_LOCK = threading.Lock()


def _track_child(p):
    with _CHILDREN_LOCK:
        _CHILDREN[id(p)] = p


def _forget_child(p):
    with _CHILDREN_LOCK:
        _CHILDREN.pop(id(p), None)


def _kill_children_at_exit(timeout=EXIT_CHILD_GRACE):
    """Kill every ffmpeg/ffprobe child still running, and reap it.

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
    return len(live)


atexit.register(_kill_children_at_exit)


def _effective_timeout(default, deadline=None):
    """Clamp a per-process timeout to the remaining workflow deadline (if any)."""
    if deadline is None:
        return default
    rem = deadline - time.monotonic()
    if rem <= 0:
        return 0
    return min(default, rem)


def _missing_tool(bin_name):
    return NanoodleError(
        "local media nodes need ffmpeg on PATH (not found: %s). "
        "Install ffmpeg, or run this graph in the nanoodle browser app." % bin_name, code="missing-tool")


def require_tool(bin_name):
    if not shutil.which(bin_name):
        raise _missing_tool(bin_name)


def _run(bin_name, args, timeout=120, cancel_check=None, deadline=None,
         stdout_to=subprocess.PIPE):
    if cancel_check:
        cancel_check()
    require_tool(bin_name)
    eff = _effective_timeout(timeout, deadline)
    if eff <= 0:
        if cancel_check:
            cancel_check()
        raise NanoodleError("%s timed out after %ss" % (bin_name, timeout), code="timeout")
    try:
        # Use Popen so a mid-run cancel/deadline can kill the child promptly
        # instead of waiting for the full process timeout.
        p = subprocess.Popen(
            [bin_name] + list(args),
            stdout=stdout_to, stderr=subprocess.PIPE)
    except FileNotFoundError:
        raise _missing_tool(bin_name) from None
    # From here the child exists, and this thread may be frozen at any moment
    # (daemon worker). The exit hook owns it until the finally below drops it.
    _track_child(p)
    end = time.monotonic() + eff
    stdout = stderr = None
    try:
        while True:
            try:
                remaining = max(0.05, end - time.monotonic())
                stdout, stderr = p.communicate(timeout=min(0.25, remaining))
                break
            except subprocess.TimeoutExpired:
                if cancel_check:
                    try:
                        cancel_check()
                    except Exception:
                        p.kill()
                        try:
                            p.communicate(timeout=2)
                        except Exception:
                            pass
                        raise
                if time.monotonic() >= end:
                    p.kill()
                    try:
                        p.communicate(timeout=2)
                    except Exception:
                        pass
                    raise NanoodleError("%s timed out after %ss" % (bin_name, timeout), code="timeout")
    finally:
        if p.poll() is None:
            p.kill()
            try:
                p.communicate(timeout=2)
            except Exception:
                pass
        _forget_child(p)
    if p.returncode != 0:
        err = (stderr or b"").decode("utf-8", "replace").strip()
        raise NanoodleError("%s failed (exit %s): %s" % (bin_name, p.returncode, err[-400:] or "no stderr"),
                            code="media-failed")
    return stdout, (stderr or b"").decode("utf-8", "replace")


def _as_url(url):
    if url is None:
        raise NanoodleError("no media input")
    if hasattr(url, "url"):
        return url.url
    return str(url)


def _url_bytes(url, fetcher=None):
    u = _as_url(url)
    if u.startswith("data:"):
        _mime, data = parse_data_url(u)
        return data
    if re.match(r"^https?://", u, re.I):
        if fetcher is None:
            raise NanoodleError("can't download media: no fetcher available")
        return fetcher(u)
    raise NanoodleError("media must be a data: or http(s) URL")


def _write_input(dirpath, name, url, fetcher=None):
    raw = _url_bytes(url, fetcher)
    mime = sniff_mime(raw)
    if "png" in mime:
        ext = ".png"
    elif "jpeg" in mime:
        ext = ".jpg"
    elif "webp" in mime:
        ext = ".webp"
    elif "gif" in mime:
        ext = ".gif"
    elif "wav" in mime:
        ext = ".wav"
    elif "mpeg" in mime or "mp3" in mime:
        ext = ".mp3"
    elif "mp4" in mime:
        ext = ".mp4"
    elif "webm" in mime:
        ext = ".webm"
    else:
        m = re.search(r"\.([a-z0-9]{2,5})(?:\?|$)", _as_url(url), re.I)
        ext = ("." + m.group(1).lower()) if m else ".bin"
    path = os.path.join(dirpath, name + ext)
    with open(path, "wb") as f:
        f.write(raw)
    return path


def _data_url_from_file(path, mime_hint=None):
    with open(path, "rb") as f:
        raw = f.read()
    mime = mime_hint or sniff_mime(raw)
    return make_data_url(raw, mime)


# ---------- resizePlan (verbatim from index.html) ----------------------------

def resize_plan(sw, sh, mode, tw, th):
    if not (tw > 0) and not (th > 0):
        return None
    if mode == "fit":
        if tw > 0 and th > 0:
            scale = min(tw / sw, th / sh)
        elif tw > 0:
            scale = tw / sw
        else:
            scale = th / sh
        if scale > 1:
            scale = 1
        w = max(1, int(round(sw * scale)))
        h = max(1, int(round(sh * scale)))
        return {"cw": w, "ch": h, "dx": 0, "dy": 0, "dw": w, "dh": h}
    bw = tw if tw > 0 else max(1, int(round(th * sw / sh)))
    bh = th if th > 0 else max(1, int(round(tw * sh / sw)))
    if mode == "exact":
        return {"cw": bw, "ch": bh, "dx": 0, "dy": 0, "dw": bw, "dh": bh}
    scale = max(bw / sw, bh / sh)
    dw, dh = sw * scale, sh * scale
    return {"cw": bw, "ch": bh, "dx": (bw - dw) / 2, "dy": (bh - dh) / 2, "dw": dw, "dh": dh}


def _run_args(cancel_check=None, deadline=None):
    return {"cancel_check": cancel_check, "deadline": deadline}


def resize_crop_image(url, mode, tw, th, fetcher=None, cancel_check=None, deadline=None):
    try:
        w = max(0, int(float(tw))) if tw not in (None, "") else 0
    except (TypeError, ValueError):
        w = 0
    try:
        h = max(0, int(float(th))) if th not in (None, "") else 0
    except (TypeError, ValueError):
        h = 0
    if not w and not h:
        raise NanoodleError("set a width or height to resize to")
    if cancel_check:
        cancel_check()
    m = mode or "fit"
    ra = _run_args(cancel_check, deadline)
    with tempfile.TemporaryDirectory(prefix="nanoodle-media-") as d:
        in_path = _write_input(d, "in", url, fetcher)
        out, _ = _run("ffprobe", [
            "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", in_path], **ra)
        parts = out.decode("utf-8", "replace").strip().split("x")
        try:
            sw, sh = int(parts[0]), int(parts[1])
        except (IndexError, ValueError):
            raise NanoodleError("couldn't read that image to resize")
        plan = resize_plan(sw, sh, m, w, h)
        if not plan:
            raise NanoodleError("set a width or height to resize to")
        src = _as_url(url)
        want_png = src.lower().startswith("data:image/png") or in_path.lower().endswith(".png")
        out_path = os.path.join(d, "out.png" if want_png else "out.jpg")
        if m in ("fit", "exact"):
            vf = "scale=%d:%d" % (plan["cw"], plan["ch"])
        else:
            vf = "scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d" % (
                plan["cw"], plan["ch"], plan["cw"], plan["ch"])
        args = ["-y", "-i", in_path, "-vf", vf, "-frames:v", "1"]
        if not want_png:
            args += ["-q:v", "2"]
        args.append(out_path)
        _run("ffmpeg", args, **ra)
        result = _data_url_from_file(out_path, "image/png" if want_png else "image/jpeg")
        if len(result) > MEDIA_INLINE_MAX:
            raise NanoodleError(
                "resized image is still over the ~4 MB inline limit — pick smaller dimensions")
        return result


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
    with tempfile.TemporaryDirectory(prefix="nanoodle-media-") as d:
        in_path = _write_input(d, "in", url, fetcher)
        out, _ = _run("ffprobe", [
            "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", in_path], **ra)
        parts = out.decode("utf-8", "replace").strip().split("x")
        try:
            sw, sh = int(parts[0]), int(parts[1])
        except (IndexError, ValueError):
            sw = sh = 0
        if not (sw > 0 and sh > 0):
            raise NanoodleError("couldn't read an image to judge")
        s = min(1.0, float(max_dim) / max(sw, sh))
        qs = (3, 5, 8, 12)   # mjpeg -q:v (2 = best … 31 = worst) ≈ canvas quality 0.85 → 0.48
        for rnd in range(6):
            w = max(2, int(round(sw * s / 2.0)) * 2)
            h = max(2, int(round(sh * s / 2.0)) * 2)
            for q in qs:
                if cancel_check:
                    cancel_check()
                out_path = os.path.join(d, "fit-%d-%d.jpg" % (rnd, q))
                _run("ffmpeg", [
                    "-y", "-i", in_path, "-filter_complex",
                    "color=c=white:s=%dx%d[bg];[0:v]scale=%d:%d,format=rgba[fg];"
                    "[bg][fg]overlay=shortest=1,format=yuvj420p" % (w, h, w, h),
                    "-frames:v", "1", "-q:v", str(q), out_path], **ra)
                result = _data_url_from_file(out_path, "image/jpeg")
                if len(result) <= budget:
                    return result
            s *= 0.75
        raise NanoodleError("couldn't shrink an image small enough for the decision model")


def trim_audio_to_wav(url, start, length, rate=16000, fetcher=None, whole_if_blank=False,
                      cancel_check=None, deadline=None):
    if cancel_check:
        cancel_check()
    ra = _run_args(cancel_check, deadline)
    with tempfile.TemporaryDirectory(prefix="nanoodle-media-") as d:
        in_path = _write_input(d, "in", url, fetcher)
        out_path = os.path.join(d, "out.wav")
        s = max(0.0, float(start or 0))
        dur = None
        try:
            out, _ = _run("ffprobe", [
                "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", in_path], **ra)
            dur = float(out.decode("utf-8", "replace").strip())
        except (NanoodleError, ValueError):
            pass
        if dur is not None and s >= dur:
            raise NanoodleError(
                "the start point (%ss) is past the end of this clip, which is only %ss long — pick an earlier start"
                % (round(s * 10) / 10, "%.1f" % dur))
        take = None
        if whole_if_blank and not (length and float(length) > 0):
            take = max(0.05, dur - s) if dur is not None else None
        else:
            L = float(length) if length not in (None, "") and float(length) > 0 else 30.0
            take = max(0.05, min(L, dur - s)) if dur is not None else L
        args = ["-y", "-ss", str(s), "-i", in_path]
        if take is not None:
            args += ["-t", str(take)]
        args += ["-vn", "-ac", "1", "-ar", str(rate or 16000), "-f", "wav", out_path]
        try:
            _run("ffmpeg", args, **ra)
        except NanoodleError as e:
            msg = str(e)
            if re.search(r"does not contain any stream|no audio|matches no streams", msg, re.I):
                raise NanoodleError(
                    "this video is silent — generated videos usually have no audio track to extract")
            if re.search(r"Invalid data|could not find codec", msg, re.I):
                raise NanoodleError("couldn't decode that audio for trimming (unsupported format?)")
            raise
        return _data_url_from_file(out_path, "audio/wav")


def extract_audio_to_wav(url, start, length, rate=16000, fetcher=None,
                         cancel_check=None, deadline=None):
    return trim_audio_to_wav(url, start, length, rate, fetcher=fetcher,
                             whole_if_blank=True, cancel_check=cancel_check,
                             deadline=deadline)


_MAX_SAFE_FRAME_NUMBER = 2**53 - 1
_FRAME_TIMESTAMP_TOLERANCE = 1e-9
_FRAME_PROBE_LIMIT = 32 * 1024 * 1024


def _frame_number(value):
    if value is None:
        return 0.0
    try:
        if isinstance(value, str):
            value = value.strip()
            if not value:
                return 0.0
            if not value.isascii() or "_" in value:
                return math.nan
            if value.lower().startswith(("0x", "0o", "0b")):
                return float(int(value, 0))
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return math.nan


def _frame_range_value(value, name):
    if value is None or value == "":
        return None
    seconds = _frame_number(value)
    if not 0 <= seconds < math.inf:
        raise NanoodleError(f"{name} must be a non-negative time in seconds")
    return seconds


def _read_frame_timestamps(in_path, cancel_check, deadline):
    # The frame-by-frame probe can be much larger than a normal metadata probe.
    # Spool stdout to a temporary file and check its size while the child runs.
    with tempfile.TemporaryFile() as probe_file:
        def check_probe():
            if cancel_check:
                cancel_check()
            if os.fstat(probe_file.fileno()).st_size > _FRAME_PROBE_LIMIT:
                raise NanoodleError("ffprobe frame timestamp output is too large")

        _run("ffprobe", [
            "-v", "error", "-select_streams", "V:0", "-show_frames",
            "-show_entries", "stream=time_base:frame=best_effort_timestamp",
            "-of", "json", in_path,
        ], cancel_check=check_probe, deadline=deadline, stdout_to=probe_file)
        check_probe()
        probe_file.seek(0)
        try:
            return json.load(probe_file)
        except (ValueError, RecursionError):
            raise NanoodleError("could not read the video frame timestamps") from None


def _frame_timestamp(frame):
    pts = frame.get("best_effort_timestamp") if isinstance(frame, dict) else None
    if type(pts) is int and abs(pts) <= _MAX_SAFE_FRAME_NUMBER:
        return pts
    return None


def _extract_indexed_frames(in_path, directory, count, stride, gap, start, end,
                            from_end, cancel_check, deadline):
    probe = _read_frame_timestamps(in_path, cancel_check, deadline)
    try:
        frames = probe["frames"]
        units, scale = map(int, probe["streams"][0]["time_base"].split("/"))
        origin = _frame_timestamp(frames[0])
    except (KeyError, IndexError, AttributeError, TypeError, ValueError):
        raise NanoodleError("video has no readable frame timestamps") from None
    if units <= 0 or scale <= 0 or origin is None:
        raise NanoodleError("video has no readable frame timestamps")

    first = last = None
    previous_pts = origin
    for index, frame in enumerate(frames):
        if cancel_check and index % 1024 == 0:
            cancel_check()
        pts = _frame_timestamp(frame)
        if pts is None or pts < previous_pts:
            raise NanoodleError("video frame timestamps are missing or out of order")
        previous_pts = pts
        timestamp = (pts - origin) * units / scale
        if timestamp > end + _FRAME_TIMESTAMP_TOLERANCE:
            break
        if timestamp + _FRAME_TIMESTAMP_TOLERANCE >= start:
            if first is None:
                first = index
            last = index
    if first is None:
        raise NanoodleError("no video frames in the requested time range")

    indices = range(first, last + 1)
    if from_end:
        indices = indices[::-1]
    if stride is not None:
        indices = indices[::stride]
    selected = []
    previous_time = None
    for offset, index in enumerate(indices):
        if cancel_check and offset % 1024 == 0:
            cancel_check()
        if stride is None:
            timestamp = (_frame_timestamp(frames[index]) - origin) * units / scale
            if previous_time is not None and abs(timestamp - previous_time) + _FRAME_TIMESTAMP_TOLERANCE < gap:
                continue
            previous_time = timestamp
        selected.append(index)
        if len(selected) == count:
            break

    # Both subprocesses use the first video stream in display order. FFmpeg
    # writes selected indices in that order, so number the outputs in reverse
    # when sampling from the end.
    expression = "+".join(f"eq(n,{index})" for index in selected)
    _run("ffmpeg", [
        "-y", "-i", in_path, "-map", "0:V:0", "-vf", f"select='{expression}'",
        "-fps_mode", "passthrough", "-frames:v", str(len(selected)), "-q:v", "2",
        "-start_number", "1", os.path.join(directory, "frame-%d.jpg"),
    ], **_run_args(cancel_check, deadline))
    result = {}
    for index in range(1, len(selected) + 1):
        if cancel_check:
            cancel_check()
        file_number = len(selected) - index + 1 if from_end else index
        frame_path = os.path.join(directory, f"frame-{file_number}.jpg")
        result[f"frame{index}"] = _data_url_from_file(frame_path, "image/jpeg")
    return result


def extract_video_frames(url, count=1, gap=0.5, dir="end", fetcher=None,
                         cancel_check=None, deadline=None, *, stride=None,
                         start_sec=None, end_sec=None):
    if cancel_check:
        cancel_check()
    try:
        n = max(1, min(MAX_FRAMES, int(count or 1)))
    except (TypeError, ValueError):
        n = 1
    from_end = (dir or "end") == "end"
    start = _frame_range_value(start_sec, "startSec")
    end = _frame_range_value(end_sec, "endSec")
    stride_n = None
    if stride is not None and stride != "":
        stride_n = _frame_number(stride)
        if not (1 <= stride_n <= _MAX_SAFE_FRAME_NUMBER and stride_n.is_integer()):
            raise NanoodleError("stride must be a positive integer")
        stride_n = int(stride_n)
    if end is not None and end < (start or 0):
        raise NanoodleError("endSec must be at or after startSec")
    ra = _run_args(cancel_check, deadline)
    with tempfile.TemporaryDirectory(prefix="nanoodle-media-") as d:
        in_path = _write_input(d, "in", url, fetcher)
        if stride_n is not None or start is not None or end is not None:
            indexed_gap = _frame_number(gap)
            return _extract_indexed_frames(
                in_path, d, n, stride_n, max(0.0, indexed_gap) if math.isfinite(indexed_gap) else 0.5,
                start or 0, end if end is not None else math.inf, from_end, cancel_check, deadline)
        try:
            step = max(0.0, float(gap))
        except (TypeError, ValueError):
            step = 0.5
        # Audio can outlast the picture. FFmpeg selects the first frame
        # at or after a seek, so aim halfway between the last two frames.
        # A fixed 40 ms offset misses 20 fps video and skips a frame at 60.
        clip = _probe_clip(in_path, ra)
        dur = clip["duration"]
        if not 0 < dur < math.inf:
            raise NanoodleError("video has no readable duration")
        eps = 1.5 * clip["frame"]
        result = {}
        for i in range(n):
            # Between frames: honour workflow timeout/cancel so a long vframes
            # loop does not run past the outer deadline after paid upstream work.
            if cancel_check:
                cancel_check()
            t = (dur - eps - i * step) if from_end else (i * step)
            t = max(0.0, min(max(0.0, dur - eps), t))
            frame_path = os.path.join(d, "f%d.jpg" % (i + 1))
            _run("ffmpeg", [
                "-y", "-ss", str(t), "-i", in_path, "-map", "0:V:0",
                # FFmpeg 8 needs an explicit JPEG format when a late
                # seek returns no picture to negotiate one from.
                "-frames:v", "1", "-pix_fmt", "yuvj420p", "-q:v", "2", frame_path], **ra)
            if not os.path.isfile(frame_path) or not os.path.getsize(frame_path):
                # A variable frame rate or a missing video duration can still
                # put the seek beyond the final image. FFmpeg exits 0 without
                # a file in this case. Use the actual display timestamps.
                tail = _extract_indexed_frames(
                    in_path, d, n - i if from_end and step else 1, None, step, 0, math.inf,
                    True, cancel_check, deadline)
                for offset in range(n - i):
                    result[f"frame{i + offset + 1}"] = tail[f"frame{min(offset + 1, len(tail))}"]
                break
            result["frame%d" % (i + 1)] = _data_url_from_file(frame_path, "image/jpeg")
        return result


def _probe_clip(path, ra):
    data, _ = _run("ffprobe", [
        "-v", "error", "-show_data_hash", "sha256", "-show_entries",
        "stream=codec_type,codec_name,width,height,duration,avg_frame_rate,time_base,"
        "sample_rate,channels,extradata_hash:stream_disposition=attached_pic:"
        "stream_side_data=rotation:format=duration,format_name", "-of", "json", path], **ra)
    result = json.loads(data)
    streams = result.get("streams", [])
    fmt = result.get("format", {})
    v = next((s for s in streams if s["codec_type"] == "video"
              and not s.get("disposition", {}).get("attached_pic")), None)
    a = next((s for s in streams if s["codec_type"] == "audio"), None)
    if not v or not v.get("width") or not v.get("height"):
        raise NanoodleError("clip has no video track")
    width, height = v["width"], v["height"]
    if any(d.get("rotation", 0) % 180 == 90 for d in v.get("side_data_list", [])):
        width, height = height, width
    duration = float(v.get("duration") or fmt.get("duration") or 0)
    n, d = map(int, v.get("avg_frame_rate", "0/0").split("/"))
    frame = d / n if n > 0 and d > 0 else 1 / 30

    # Stream copy can silently corrupt a mixed-rate soundtrack. Allow it only
    # for MP4s with the same streams in the same order, time bases and codecs.
    signature = None
    if ("mp4" in fmt.get("format_name", "").split(",") and v.get("codec_name") == "h264"
            and (not a or a.get("codec_name") == "aac")
            and len(streams) == (2 if a else 1)
            and all(s.get("extradata_hash") for s in streams)):
        signature = [{k: value for k, value in s.items() if k != "duration"} for s in streams]
    return dict(width=width, height=height, duration=duration, frame=frame,
                audio=a is not None, signature=signature)


def _concat_filtered(paths, clips, out_path, ra):
    args = ["-y", "-filter_complex_threads", "1"]
    for path in paths:
        args.extend(["-threads", "2", "-i", path])
    w, h = clips[0]["width"], clips[0]["height"]
    w, h = w + w % 2, h + h % 2
    audio = any(c["audio"] for c in clips)
    filters, parts = [], []
    for i, c in enumerate(clips):
        skip = c["skip"]
        trim = "trim=start_frame=1," if skip else ""
        filters.append(f"[{i}:V:0]{trim}setpts=PTS-STARTPTS,"
                       f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                       f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v{i}]")
        parts.append(f"[v{i}]")
        if audio:
            if not math.isfinite(c["duration"]) or c["duration"] <= 0:
                raise NanoodleError("clip has no readable duration")
            length = c["duration"] - skip
            if c["audio"]:
                trim = f"atrim=start={skip:.6f}," if skip else ""
                src = (f"[{i}:a:0]{trim}asetpts=PTS-STARTPTS,"
                       "aresample=48000,aformat=channel_layouts=stereo,apad")
            else:
                # A silent clip must still occupy its place on the audio timeline.
                src = "anullsrc=r=48000:cl=stereo"
            filters.append(f"{src},atrim=duration={length:.6f}[a{i}]")
            parts.append(f"[a{i}]")
    filters.append("".join(parts) + f"concat=n={len(clips)}:v=1:a={int(audio)}[v]" + ("[a]" if audio else ""))
    args.extend(["-filter_complex", ";".join(filters), "-map", "[v]"])
    frame = clips[0]["frame"]
    if 1 / 240 <= frame <= 1 and all(c["frame"] == frame for c in clips):
        args.extend(["-r", str(1 / frame)])
    else:
        args.extend(["-fps_mode", "vfr"])
    args.extend(["-c:v", "libx264", "-threads", "4", "-preset", "ultrafast", "-crf", "18"])
    if audio:
        args.extend(["-map", "[a]", "-c:a", "aac", "-b:a", "128k"])
    _run("ffmpeg", args + ["-movflags", "+faststart", out_path], **ra)


def concat_videos(urls, dedup=True, fetcher=None, cancel_check=None, deadline=None):
    if not urls or len(urls) < 2:
        raise NanoodleError("wire at least two clips to combine")
    if cancel_check:
        cancel_check()
    ra = _run_args(cancel_check, deadline)
    with tempfile.TemporaryDirectory(prefix="nanoodle-media-") as d:
        paths, clips = [], []
        for i, url in enumerate(urls):
            if cancel_check:
                cancel_check()
            path = _write_input(d, "c%d" % i, url, fetcher)
            c = _probe_clip(path, ra)
            c["skip"] = c["frame"] if dedup and i > 0 and c["duration"] > c["frame"] else 0
            paths.append(path)
            clips.append(c)
        out_path = os.path.join(d, "out.mp4")
        signature = clips[0]["signature"]
        if not dedup and signature and all(c["signature"] == signature for c in clips):
            list_path = os.path.join(d, "list.txt")
            with open(list_path, "w", encoding="utf-8") as f:
                for path in paths:
                    f.write("file '%s'\n" % path.replace("'", "'\\''"))
            _run("ffmpeg", [
                "-y", "-f", "concat", "-safe", "0", "-i", list_path,
                "-c", "copy", "-movflags", "+faststart", out_path], **ra)
        else:
            _concat_filtered(paths, clips, out_path, ra)
        return _data_url_from_file(out_path, "video/mp4")


def _picture_duration(path, ra):
    # The old audio track can outlast the picture. Ignore attached covers.
    try:
        data, _ = _run("ffprobe", [
            "-v", "error", "-select_streams", "V:0", "-show_entries", "stream=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", path], **ra)
        duration = float(data.strip())
        if math.isfinite(duration) and duration > 0:
            return duration
    except (NanoodleError, ValueError):
        pass
    # Streaming Matroska can have no duration header. Only in that case
    # (or without ffprobe), read the final time of a video-only decode.
    data, _ = _run("ffmpeg", [
        "-v", "error", "-i", path, "-map", "0:V:0", "-vsync", "0",
        "-f", "null", "-", "-progress", "pipe:1"], **ra)
    for line in reversed(data.splitlines()):
        key, _, value = line.partition(b"=")
        if key == b"out_time_us" and value.isdigit() and int(value) > 0:
            return int(value) / 1_000_000
    raise NanoodleError("video has no readable duration")


def mux_soundtrack(video_url, audio_url, loop=False, fetcher=None,
                   cancel_check=None, deadline=None):
    if cancel_check:
        cancel_check()
    ra = _run_args(cancel_check, deadline)
    with tempfile.TemporaryDirectory(prefix="nanoodle-media-") as d:
        v_path = _write_input(d, "v", video_url, fetcher)
        a_path = _write_input(d, "a", audio_url, fetcher)
        out_path = os.path.join(d, "out.mp4")
        duration = str(_picture_duration(v_path, ra))
        # Count decoded samples. Repeating MP3 timestamps can add a gap
        # for the encoder delay at every seam. Pad one-shot audio instead.
        clock = "asettb=1/sr,asetpts=N" + ("" if loop else ",apad=whole_dur=" + duration)

        def mux(*codec):
            inputs = ["-y", "-i", v_path]
            if loop:
                inputs += ["-stream_loop", "-1"]
            _run("ffmpeg", inputs + [
                "-i", a_path, "-map", "0:V:0", "-map", "1:a:0", "-c:v", *codec,
                "-af", clock, "-c:a", "aac", "-b:a", "128k", "-t", duration,
                "-movflags", "+faststart", out_path], **ra)

        try:
            mux("copy")
        except NanoodleError:
            mux("libx264", "-preset", "ultrafast", "-crf", "18")
        return _data_url_from_file(out_path, "video/mp4")
