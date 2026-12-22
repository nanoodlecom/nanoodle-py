"""Optional local renderer. The scene and Three.js assets match nanoodle-js.

Only bundled scene code loads through the intercepted browser context. Chromium
reads the model as a local file. No web server, CDN or provider is involved.
"""
import base64
import json
import os
from pathlib import Path
import re
import shutil
import time

from .errors import NanoodleError
from .fields import is_true, number_of, round_half_up
from .local_media import _data_url_from_file, _ffmpeg, frame_pattern, h264_args, work_folder
from .media import media_bytes

_ASSETS = Path(__file__).with_name("render3d_assets")
_ORIGIN = "https://render.invalid/"
_FILES = {"scene.html", "three.module.js", "addons/loaders/GLTFLoader.js",
          "addons/environments/RoomEnvironment.js", "addons/utils/BufferGeometryUtils.js"}
_INSTALL = ("Render 3D needs Chromium. Run python -m pip install 'nanoodle[render3d]' "
            "and python -m playwright install chromium, or open this workflow in the editor.")


def _playwright():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as error:
        raise NanoodleError(_INSTALL, code="missing-tool") from error
    return sync_playwright()


def _browser(pw):
    path = (os.environ.get("NANOODLE_CHROME") or os.environ.get("CHROME_PATH")
            or pw.chromium.executable_path)
    if not os.path.isfile(path) or not os.access(path, os.X_OK):
        found = [shutil.which(name) for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable")]
        path = next(filter(None, found), None)
    if path is None:
        raise NanoodleError(_INSTALL, code="missing-tool")
    return path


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
    scene["background"] = fields.get("background") or "dark"
    axis = str(fields.get("clipAxis") or "none").strip()
    if axis not in ("", "none", "x", "y", "z"):
        raise NanoodleError("Render 3D slices along x, y or z, or none — got %s" % axis, code="invalid-setting")
    if axis in ("x", "y", "z"):
        scene["clipAxis"], scene["clipPos"] = axis, _number(fields, "clipPos", 0)
    for key in ("isolate", "animClip"):
        if fields.get(key) is not None and str(fields[key]).strip():
            value = str(fields[key]).strip()
            scene[key] = int(value) if re.fullmatch(r"-?\d{1,9}", value) else value
    if fields.get("mode") != "video":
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


def require_browser():
    with _playwright() as pw:
        _browser(pw)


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


def _serve_asset(route):
    path = route.request.url.removeprefix(_ORIGIN)
    if route.request.method == "GET" and path in _FILES:
        mime = "text/html" if path == "scene.html" else "text/javascript"
        route.fulfill(path=_ASSETS / path, content_type=mime)
    else:
        route.abort()


def render(url, fields, *, fetcher, cancel_check, deadline):
    scene, fps, duration, frames = render_plan(fields)
    limit = time.monotonic() + 120
    if deadline is not None:
        limit = min(limit, deadline)

    def remaining_ms():
        cancel_check()
        if time.monotonic() >= limit:
            raise NanoodleError("Render 3D timed out", code="timeout")
        return max(1, int((limit - time.monotonic()) * 1000))

    remaining_ms()
    data = media_bytes(url, fetcher)
    _check_model(data)

    with _playwright() as pw, work_folder() as tmp:
        # Playwright encodes even path-based route responses as base64. Sending
        # a 25 MB GLB that way can use the entire render deadline before frame 1.
        model = Path(tmp) / "model.glb"
        model.write_bytes(data)
        del data
        from playwright.sync_api import Error as BrowserError
        try:
            # Playwright answers every request itself. The other flags keep Chromium from
            # looking up or connecting to the page's made-up host first.
            browser = pw.chromium.launch(
                executable_path=_browser(pw), headless=True, timeout=remaining_ms(),
                args=["--enable-unsafe-swiftshader", "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND"])
            try:
                context = browser.new_context(service_workers="block")
                context.route("**/*", _serve_asset)
                page = context.new_page()
                page.goto(_ORIGIN + "scene.html#local-file", timeout=remaining_ms())
                page.locator("#model-file").set_input_files(model, timeout=remaining_ms())
                page.wait_for_function("() => window.__render3d?.ready || window.__render3d?.error",
                                       timeout=remaining_ms())
                if page.evaluate("window.__render3d.error"):
                    raise NanoodleError("Render 3D could not load the model")
                for index in range(frames):
                    remaining_ms()
                    t = index / max(1, frames - 1)
                    settings = dict(scene)
                    if fps:
                        settings["azimuth"] += _number(fields, "turntable", 360) * t
                        if "animClip" in scene:
                            settings["animTime"] = duration * t
                        if is_true(fields.get("clipSweep")):
                            settings["clipPos"] = 1.05 - 2.1 * t
                    png = page.evaluate("""fields => {
                        window.__render3d.apply(fields);
                        return document.getElementById('c').toDataURL('image/png');
                    }""", settings)
                    if not fps:
                        return "image", png
                    (Path(tmp) / f"frame-{index:03}.png").write_bytes(base64.b64decode(png.split(",")[1]))
            finally:
                browser.close()
        except BrowserError as error:
            raise NanoodleError("Render 3D could not render the model in Chromium. " + _INSTALL) from error
        result = str(Path(tmp) / "out.mp4")
        ra = {"cancel_check": cancel_check, "deadline": limit}
        _ffmpeg(["-framerate", str(fps), "-i", frame_pattern(tmp, "frame-%03d.png"),
                 *h264_args((scene["width"], scene["height"]), fps, crf=20, **ra), "-pix_fmt", "yuv420p", result], **ra)
        return "video", _data_url_from_file(result, "video/mp4")
