"""Local Render 3D. No provider, public server or model generation."""
import io
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from nanoodle import NanoodleError, Workflow, media_from_file
from nanoodle.chromium import _browser, _serve_asset
from nanoodle.render3d import _ASSETS, _check_model, render_plan
from tests import fixture
from tests._util import tripwire_http


def workflow(fields=None, paid=False):
    source = ({"id": "m", "type": "model3d", "fields": {"model": "test", "prompt": "cat"}}
              if paid else {"id": "m", "type": "mupload",
                            "fields": {"model": media_from_file(fixture("media/sprite-knight.glb")).url}})
    return Workflow.from_dict({"nodes": [source, {"id": "r", "name": "Preview", "type": "render3d",
                                                  "fields": fields or {}}],
                               "links": [{"id": "l", "from": {"node": "m", "port": "model"},
                                          "to": {"node": "r", "port": "model"}}]},
                              api_key="test" if paid else "", http=tripwire_http)


class Render3DTest(unittest.TestCase):
    def test_inspection_without_browser(self):
        with patch("nanoodle.chromium._playwright", side_effect=AssertionError("launched while inspecting")):
            wf = workflow({"mode": "video"})
            self.assertEqual(wf.warnings, [])
            self.assertEqual(wf.outputs[0].ports[0], "video")
            self.assertIn("fps", [s.field for s in wf.settings])

    def test_missing_browser_or_ffmpeg_fails_before_generation(self):
        with patch("nanoodle.chromium._playwright", side_effect=NanoodleError("missing browser")):
            with self.assertRaisesRegex(NanoodleError, "missing browser"):
                workflow(paid=True).run()
        with patch("shutil.which", return_value=None):
            with self.assertRaisesRegex(NanoodleError, "ffmpeg"):
                workflow(paid=True).run(settings={"r.mode": "video"})

    @patch("nanoodle.chromium._INSTALLED_CHROME", ())
    def test_chromium_on_the_path_is_found(self):
        with tempfile.TemporaryDirectory() as folder:
            program = os.path.join(folder, "google-chrome")
            with open(program, "w", encoding="utf-8") as file:
                file.write("#!/bin/sh\n")
            os.chmod(program, 0o755)
            with patch.dict(os.environ, {"PATH": folder}):
                os.environ.pop("NANOODLE_CHROME", None)
                os.environ.pop("CHROME_PATH", None)
                self.assertEqual(_browser(Mock(chromium=Mock(executable_path="/none"))), program)
                os.environ["PATH"] = os.path.join(folder, "empty")
                with self.assertRaises(NanoodleError):
                    _browser(Mock(chromium=Mock(executable_path="/none")))

    def test_explicit_browser_then_installed_chrome_then_playwright(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {}, clear=True):
            installed, downloaded, chosen = [os.path.join(folder, name) for name in ("system", "cached", "chosen")]
            for path in (installed, downloaded, chosen):
                with open(path, "w", encoding="utf-8") as file:
                    file.write("#!/bin/sh\n")
                os.chmod(path, 0o755)
            pw = Mock(chromium=Mock(executable_path=downloaded))
            with patch("nanoodle.chromium._INSTALLED_CHROME", (installed,)):
                self.assertEqual(_browser(pw), installed)
                with patch.dict(os.environ, CHROME_PATH=chosen):
                    self.assertEqual(_browser(pw), chosen)
                    os.environ["NANOODLE_CHROME"] = downloaded
                    self.assertEqual(_browser(pw), downloaded)
                    os.environ["NANOODLE_CHROME"] = folder
                    with self.assertRaises(NanoodleError):
                        _browser(pw)
                os.unlink(installed)
                self.assertEqual(_browser(pw), downloaded)

    def test_only_scene_code_uses_playwright_routes(self):
        # The GLB must stay off Playwright's base64 control channel. Combined
        # with the real render below, this also exercises local file loading.
        for path in ["model.glb", "scene.html?extra", "other.js", "../model.glb"]:
            route = Mock()
            route.request.method = "GET"
            route.request.url = "https://render.invalid/" + path
            _serve_asset(_ASSETS, route)
            route.abort.assert_called_once()
            route.fulfill.assert_not_called()
        route = Mock()
        route.request.method = "GET"
        route.request.url = "https://render.invalid/scene.html"
        _serve_asset(_ASSETS, route)
        route.abort.assert_not_called()
        options = route.fulfill.call_args.kwargs
        self.assertEqual(options["content_type"], "text/html")
        self.assertIn("#local-file", options["path"].read_text(encoding="utf-8"))

    def test_rejects_external_assets_and_overlarge_video(self):
        for key in ("images", "buffers"):
            external = ('{"%s":[{"uri":"https://other.invalid/file.png"}]}' % key).encode()
            with self.assertRaisesRegex(NanoodleError, "external assets"):
                _check_model(external)
        for invalid in ({"width": "2049"}, {"duration": "11"}, {"fps": "0"},
                        {"width": "301"}, {"fps": 30, "duration": 9}, {"height": 2048, "width": 2048}):
            with self.subTest(invalid=invalid), self.assertRaises(NanoodleError):
                render_plan({"mode": "video", **invalid})

    def test_plan_article_shots(self):
        for width, height, duration, fps, count in [(720, 720, 6, 24, 144), (1184, 880, 2, 12, 24)]:
            plan = render_plan({"mode": "video", "width": width, "height": height,
                          "duration": duration, "fps": fps, "isolate": "2", "animClip": "Idle"})
            self.assertEqual(plan[3], count)
            self.assertEqual(plan[0]["isolate"], 2)
            self.assertEqual(plan[0]["animClip"], "Idle")

    @unittest.skipUnless(os.environ.get("NANOODLE_TEST_RENDER3D"), "requires Chromium and ffmpeg")
    def test_local_image_and_video(self):
        from PIL import Image
        wf = workflow({"width": "160", "height": "160", "duration": "1", "fps": "4"})
        still = wf.run()
        self.assertEqual(still.cost_usd, 0)
        with Image.open(io.BytesIO(still["Preview"].bytes())) as image:
            self.assertEqual(image.size, (160, 160))
            self.assertGreater(len(image.getcolors(maxcolors=160 * 160)), 16)
        motion = wf.run(settings={"r.mode": "video"})
        video = motion["Preview"].bytes()
        self.assertEqual(video[4:8], b"ftyp")
        self.assertIn(b"avc1", video)
        self.assertEqual(motion.cost_usd, 0)
