"""A plain `run` must not lose a picture it paid for.

Without --out the text output printed each media output's first 96 characters.
For an inline picture (every image model's answer) that was a cut data: URL, so
the picture was gone once the run ended. A folder that could not be written was
also found only after the models had been paid for.
"""

import base64
import json
import os
import tempfile
from pathlib import Path

from tests import fixture
from tests._util import MockedTest
from tests.harness import chat_response, image_response
from tests.test_cli import PNG_B64, run_cli


class KeepMediaTest(MockedTest):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)
        self.folder = Path(folder.name)
        self.mock.script("POST", "/api/v1/chat/completions", chat_response("a vivid prompt", cost_usd=0.01))
        self.mock.script("POST", "/v1/images/generations", image_response(b64_list=[PNG_B64], cost=0.04))

    def argv(self, *extra):
        return ["run", fixture("starter-graph.json"), "--input", "Text=x",
                "--api-key", "k", "--base-url", self.mock.base_url, *extra]

    def test_a_plain_run_saves_the_paid_picture_under_noodle_out(self):
        code, out, err = run_cli(self.argv())
        self.assertEqual(code, 0, err)
        saved = Path("noodle-out") / "Image.png"
        self.assertIn("Image: %s" % saved, out)
        self.assertNotIn("data:", out)
        self.assertEqual((self.folder / saved).read_bytes(), base64.b64decode(PNG_B64))
        self.assertIn("saving media under ./noodle-out", err)

    def test_json_without_out_still_returns_the_whole_url_and_writes_nothing(self):
        code, out, _ = run_cli(self.argv("--json"))
        self.assertEqual(code, 0)
        image = json.loads(out)["outputs"]["Image"]
        self.assertEqual(image, {"url": "data:image/png;base64," + PNG_B64, "mime": "image/png", "file": None})
        self.assertFalse((self.folder / "noodle-out").exists())

    def test_an_output_folder_that_cannot_be_written_is_refused_before_paying(self):
        (self.folder / "taken").write_text("a file, not a folder", encoding="utf-8")
        for extra in ((), ("--json",)):
            with self.subTest(extra=extra):
                code, out, err = run_cli(self.argv("--out", "taken", *extra))
                self.assertEqual(code, 1)
                self.assertIn("cannot save outputs under 'taken'", err)
                self.assertNotIn("Traceback", err)
                self.assertEqual(self.mock.requests, [])

    def test_a_hosted_picture_that_could_not_be_saved_prints_its_whole_link(self):
        asset = self.mock.base_url + "/files/" + "a" * 120 + ".png?signature=" + "b" * 60
        self.mock.script("POST", "/v1/images/generations", image_response(urls=[asset], cost=0.04))
        self.mock.script("GET", "/files/" + "a" * 120 + ".png", {"status": 404})
        code, out, err = run_cli(self.argv())
        self.assertEqual(code, 1)
        self.assertIn("Image: %s\n" % asset, out)
        self.assertIn("could not download media (404)", err)
