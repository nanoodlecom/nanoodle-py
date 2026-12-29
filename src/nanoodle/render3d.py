"""Optional local renderer. The scene and Three.js assets match nanoodle-js.

chromium.py opens the scene. Chromium reads the model as a local file.
"""
import base64
import json
from pathlib import Path
import re

from .chromium import open_page
from .errors import NanoodleError
from .fields import is_true, number_of, round_half_up
from .local_media import _data_url_from_file, _ffmpeg, frame_pattern, h264_args, work_folder
from .media import media_bytes
from .mesh_file import open_mesh

_ASSETS = Path(__file__).with_name("render3d_assets")


def _number(fields, key, default):
    value = number_of(fields.get(key))
    return default if value is None else value


def render_plan(fields):
    """(scene settings, fps, duration, frames), checked without a browser. A still has fps 0 and 1 frame."""
    scene = {key: _number(fields, key, default) for key, default in (
        ("azimuth", 35), ("elevation", 18), ("distance", 1.9), ("explode", 0), ("animTime", 0))}
    for key, default in (("width", 800), ("height", 600)):
        scene[key] = max(16, round_half_up(_number(fields, key, default)))
        if scene[key] > 2048:
            raise NanoodleError("Render 3D needs dimensions from 16 to 2048 pixels", code="invalid-setting")
    video = fields.get("mode") == "video"
    background = fields.get("background") or "dark"
    # A video has no transparency. Left clear, the soft edge of the model would come out jagged.
    scene["background"] = "#000000" if video and background == "transparent" else background
    axis = str(fields.get("clipAxis") or "none").strip()
    if axis not in ("", "none", "x", "y", "z"):
        raise NanoodleError("Render 3D slices along x, y or z, or none — got %s" % axis, code="invalid-setting")
    if axis in ("x", "y", "z"):
        scene["clipAxis"], scene["clipPos"] = axis, _number(fields, "clipPos", 0)
    for key in ("isolate", "animClip"):
        if fields.get(key) is not None and str(fields[key]).strip():
            value = str(fields[key]).strip()
            scene[key] = int(value) if re.fullmatch(r"-?\d{1,9}", value) else value
    if not video:
        return scene, 0, 0, 1
    fps, duration = round_half_up(_number(fields, "fps", 24)), _number(fields, "duration", 2)
    if not 1 <= fps <= 60 or not .1 <= duration <= 10 or fps * duration < 1:
        raise NanoodleError("Render 3D needs 1–60 fps, 0.1–10 seconds and at least one frame", code="invalid-setting")
    frames = round_half_up(fps * duration)
    width, height = scene["width"], scene["height"]
    if frames > 240 or width * height * frames > 200_000_000 or width % 2 or height % 2:
        raise NanoodleError("Render 3D video needs even dimensions, at most 240 frames and 200 million pixels",
                            code="invalid-setting")
    return scene, fps, duration, frames


def _check_model(data):
    if len(data) > 64 * 1024 * 1024:
        raise NanoodleError("Render 3D needs a model under 64 MiB")
    try:
        raw = data
        if data[:4] == b"glTF":
            if data[16:20] != b"JSON":
                raise ValueError
            raw = data[20:20 + int.from_bytes(data[12:16], "little")]
        gltf = json.loads(raw)
        for asset in [*gltf.get("buffers", []), *gltf.get("images", [])]:
            uri = asset.get("uri")
            if uri is not None and not str(uri).lower().startswith("data:"):
                raise NanoodleError("Render 3D needs a self-contained model without external assets")
    except (ValueError, AttributeError, TypeError) as error:
        raise NanoodleError("Render 3D needs a GLB or self-contained glTF model") from error


def render(url, fields, *, fetcher, cancel_check, deadline):
    plan = render_plan(fields)
    return open_mesh(url, ("glb", "gltf"), lambda source: media_bytes(source, fetcher),
                     lambda data: _render(data, fields, plan, cancel_check, deadline))


def _render(data, fields, plan, cancel_check, deadline):
    scene, fps, duration, frames = plan
    _check_model(data)

    with work_folder() as tmp:
        # Playwright encodes even path-based route responses as base64. Sending
        # a 25 MB GLB that way can use the entire render deadline before frame 1.
        model = Path(tmp) / "model.glb"
        model.write_bytes(data)
        with open_page("Render 3D", _ASSETS, "scene.html#local-file", {"model-file": model}, tmp,
                       cancel_check=cancel_check, deadline=deadline) as page:
            page.wait_for("window.__render3d?.ready || window.__render3d?.error || null")
            if page.evaluate("window.__render3d.error"):
                raise NanoodleError("Render 3D could not load the model")
            for index in range(frames):
                t = index / max(1, frames - 1)
                settings = dict(scene)
                if fps:
                    settings["azimuth"] += _number(fields, "turntable", 360) * t
                    settings["animTime"] = duration * t
                    settings["cycleTime"] = duration * index / frames
                    if is_true(fields.get("clipSweep")):
                        settings["clipPos"] = 1.05 - 2.1 * t
                png = page.evaluate("""fields => {
                    window.__render3d.apply(fields);
                    return document.getElementById('c').toDataURL('image/png');
                }""", settings)
                if not fps:
                    return "image", png
                (Path(tmp) / f"frame-{index:03}.png").write_bytes(base64.b64decode(png.split(",")[1]))
        result = str(Path(tmp) / "out.mp4")
        ra = {"cancel_check": cancel_check, "deadline": deadline}
        _ffmpeg(["-framerate", str(fps), "-i", frame_pattern(tmp, "frame-%03d.png"),
                 *h264_args((scene["width"], scene["height"]), fps, crf=20, **ra), "-pix_fmt", "yuv420p", result], **ra)
        return "video", _data_url_from_file(result, "video/mp4")
