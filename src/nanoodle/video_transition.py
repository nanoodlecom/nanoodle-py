"""Join two clips on a 30 fps clock. Each frame lasts exactly 1,600 samples at 48 kHz."""

import os

from .errors import NanoodleError
from .fields import number_of, round_half_up
from .local_media import (_AAC, _SQUARE, _data_url_from_file, _failed, _ffmpeg, _measure_clip, _run_args,
                          _write_input, h264_args, work_folder)
from .video_trim import LONGEST, trim_plan


def video_effect(effect):
    """Only these names can go into the filter graph."""
    if effect is None or effect in ("", "crossfade"):
        return "fade"
    if effect not in ("wipeleft", "wiperight", "wipeup", "wipedown"):
        raise NanoodleError("Choose Crossfade or a wipe direction.", code="invalid-setting")
    return effect


def video_overlap(value):
    seconds = 1 if value is None or value == "" else number_of(value)
    if seconds is None or not 0.1 <= seconds <= 10:
        raise NanoodleError("duration must be between 0.1 and 10", code="invalid-setting")
    return seconds


def _filters(clips, size, frames, overlap, effect, audio):
    """Match time bases and display sizes. Shorter soundtracks end in silence."""
    w, h = size
    filters = []
    for i, c in enumerate(clips):
        sound_start = c["sound_begins"]
        offset = 0 if sound_start is None else sound_start - c["begins"]
        hold = min(frames[i], round_half_up(max(0, -offset) * 30))
        filters.append(f"[{i}:V:0]setpts=PTS-STARTPTS,{_SQUARE},"
                       f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                       f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv444p,fps=30,"
                       f"tpad=start_mode=clone:start={hold}:stop_mode=clone:stop=-1,trim=end_frame={frames[i]}[v{i}]")
        if audio:
            samples = frames[i] * 1600
            if c["audio"]:
                wait = min(samples, round_half_up(max(0, offset) * 48000))
                stereo = "pan=stereo|c0=c0|c1=c0" if c["mono"] else "aformat=channel_layouts=stereo"
                src = f"[{i}:a:0]asetpts=PTS-STARTPTS,aresample=48000,{stereo},adelay={wait}S:all=1,apad"
            else:
                src = "anullsrc=r=48000:cl=stereo"
            filters.append(f"{src},atrim=end_sample={samples}[a{i}]")
    filters.append(f"[v0][v1]xfade=transition={effect}:duration={overlap / 30:.6f}:"
                   f"offset={(frames[0] - overlap) / 30:.6f},format=yuv420p[v]")
    if audio:
        filters.append(f"[a0][a1]acrossfade=ns={overlap * 1600}[a]")
    return ";".join(filters)


def transition_video(first, second, fields, progress, fetcher=None, cancel_check=None, deadline=None):
    effect = video_effect(fields.get("effect"))
    duration = video_overlap(fields.get("duration"))
    ra = _run_args(cancel_check, deadline)
    with work_folder() as folder:
        args = ["-filter_complex_threads", "1"]
        clips, frames = [], []
        for index, url in enumerate((first, second)):
            if cancel_check:
                cancel_check()
            progress(f"reading clip {index + 1}/2…")
            path = _write_input(folder, f"clip{index}", url, fetcher)
            clip = _measure_clip(path, ra)
            # Players count sound before the first picture and after the last.
            length = max(clip["duration"], clip["presentation"]) if clip["audio"] else clip["duration"]
            if length > LONGEST:
                raise _failed("Each video can be 10 minutes long at most. Shorten it with a Trim video step.")
            if not length >= 1.5 / 30:
                raise _failed("Use two clips at least two frames long.")
            frames.append(round_half_up(30 * length))
            clips.append(clip)
            args.extend(["-threads", "2", "-i", path])
        overlap = min(round_half_up(30 * duration), min(frames) - 1)
        size = trim_plan(clips[0]["width"], clips[0]["height"], sum(frames) / 30, size=1920)[:2]
        audio = any(c["audio"] for c in clips)
        filters = _filters(clips, size, frames, overlap, effect, audio)
        encoder = h264_args(size, 30, preset="veryfast", **ra)
        sound = ["-map", "[a]", *_AAC] if audio else []
        out = os.path.join(folder, "out.mp4")
        progress("joining the clips…")
        _ffmpeg([*args, "-filter_complex", filters, "-map", "[v]", *encoder, "-threads", "4", *sound,
                 "-movflags", "+faststart", out], timeout=3600, **ra)
        return _data_url_from_file(out, "video/mp4")
