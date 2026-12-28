"""Particle backdrop and Animate 2D. The shared cases also check pixels, sprite clips and a director's edits."""
import hashlib
import os
import random
import shutil
import tempfile
import time
import unittest

from nanoodle import NanoodleError, Workflow
from nanoodle.chromium import open_page
from nanoodle.motion import check_motion
from nanoodle.page_drawing import ASSETS

_LAYOUT = {"cell": [32, 32], "clips": {"run": {"row": 0, "frames": 2, "seconds": 0.5}}}


def check(fields, *, kind="animate2d", later=(), image=True, wires=None):
    check_motion(kind, fields, known=lambda name: name not in later, has=lambda port: port == "image" and image,
                 sources=lambda port: (wires or {}).get(port, []))


class CheckMotionTest(unittest.TestCase):
    def test_unknown_wires_replace_the_saved_value(self):
        check({"plan": "bad", "effect": "snow", "layout": "{", "clip": "run"}, later=("plan", "effect", "layout"))
        check({"plan": " ", "path": "bad"}, later=("path",))
        check({"layout": _LAYOUT, "clip": "bad"}, later=("clip",))
        with self.assertRaisesRegex(NanoodleError, "Connect a sprite sheet") as caught:
            check({"layout": "{"}, image=False, later=("layout",))
        self.assertEqual(caught.exception.code, "missing-input")

    def test_particle_settings_matter_only_when_particles_are_possible(self):
        check({"plan": {"effect": "stars"}, "effect": "None", "cycles": 0})
        check({"plan": "orbit", "seed": "x", "density": "?"})
        for later in (("plan",), ("effect",)):
            with self.subTest(later=later), self.assertRaisesRegex(NanoodleError, "seed") as caught:
                check({"seed": True}, later=later)
            self.assertEqual(caught.exception.code, "invalid-setting")
        check({"effect": "  NEON RAIN ", "duration": True, "cycles": "0x4", "seed": "0"}, kind="particles")

    def test_draw_2d_sheet_and_layout_travel_together(self):
        rows = [("d", "layout", "draw2d")]
        with self.assertRaisesRegex(NanoodleError, "Connect the sprite sheet output"):
            check({}, later=("layout",), wires={"layout": rows, "image": [("d", "image", "draw2d")]})
        with self.assertRaisesRegex(NanoodleError, "Connect the layout output"):
            check({}, wires={"image": [("d", "sheet", "draw2d")]})
        check({"layout": _LAYOUT}, wires={"layout": rows, "image": [("d", "sheet", "draw2d")]})

    def test_all_clips_are_checked_in_the_editors_order(self):
        clips = {"run": {"row": 0, "frames": 1, "seconds": .05, "loop": False},
                 "z": {"row": 0, "frames": True, "seconds": .2},
                 "2": {"row": 0, "frames": 2, "seconds": 1}}
        layout = {"cell": [8192, 1], "clips": clips}
        with self.assertRaisesRegex(NanoodleError, "doesn’t fit"):
            check({"layout": layout, "clip": "run"})
        del clips["2"]
        with self.assertRaisesRegex(NanoodleError, "row, frames"):
            check({"layout": layout, "clip": "run"})
        del clips["z"]
        check({"layout": layout, "clip": " run "})
        with self.assertRaisesRegex(NanoodleError, "too long"):
            check({"layout": "😃" * 8193})


@unittest.skipUnless(os.environ.get("NANOODLE_TEST_RENDER3D"), "requires Chromium")
class MotionPageTest(unittest.TestCase):
    def test_python_preflight_agrees_with_the_packaged_editor_card(self):
        # A picture on both sides. The layout can be checked even though its sheet is not drawn yet.
        settings = ["effect", "density", "seed", "cycles", "aspect", "duration", "backdrop", "color"]
        values = [None, "", " ", 0, 1, 2.5, 31, -1, True, False, " 2 ", "0x4", [], {}, ["1"], "16:9", "1:1",
                  "light", "Light", " rain ", "Silk current", "none", "plan", "sea", "Sea", "#aabbcc", "aabbcc",
                  " Orbit ", "custom", "{", "[]", '{"effect":"rain"}', {"path": "still", "x": 101}, _LAYOUT, "run"]
        rng, cases = random.Random(7), []
        for kind in ("particles", "animate2d"):
            names = settings if kind == "particles" else [*settings, "path", "plan", "layout", "clip"]
            cases.extend((kind, {key: value}) for key in names for value in values)
            cases.extend((kind, {rng.choice(names): rng.choice(values) for _ in range(3)}) for _ in range(300))
        with tempfile.TemporaryDirectory() as folder, open_page(
                "Motion", ASSETS, "page.html", {}, folder, cancel_check=lambda: None,
                deadline=time.monotonic() + 60) as page:
            messages = page.evaluate("""async cases => {
                const { blocked } = await import("./motion/card.mjs");
                const loadMedia = async () => ({ media: { animationReady() {} } });
                const links = [{ from: { node: "u", port: "image" }, to: { node: "n", port: "image" } }];
                return Promise.all(cases.map(async ([type, fields]) => {
                    const nodes = [{ id: "u", type: "upload" }, { id: "n", type, fields }];
                    const stop = await blocked({nodes, links}, new Set(["n"]), {loadMedia});
                    return stop?.message ?? null;
                }));
            }""", cases)
        for (kind, fields), message in zip(cases, messages, strict=True):
            with self.subTest(kind=kind, fields=fields):
                if message is None:
                    check(fields, kind=kind)
                else:
                    with self.assertRaises(NanoodleError) as caught:
                        check(fields, kind=kind)
                    self.assertEqual(str(caught.exception), message)
                    code = "missing-input" if message.startswith("Connect ") else "invalid-setting"
                    self.assertEqual(caught.exception.code, code)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires ffmpeg")
    def test_same_seed_and_settings_repeat_the_film_without_a_model(self):
        graph = {"nodes": [{"id": "f", "name": "Film", "type": "animate2d",
                            "fields": {"duration": 1, "aspect": "1:1", "effect": "Fireflies", "seed": 9}}], "links": []}
        workflow = Workflow.from_dict(graph, api_key="")
        events = []
        result = workflow.run(on_progress=events.append)
        self.assertEqual((result.cost_usd, result.cost_exact), (0, True))
        self.assertTrue(any(e["type"] == "node-note" and e.get("percent", 0) > 0 for e in events))
        first, second = result["Film"].bytes(), workflow.run()["Film"].bytes()
        self.assertEqual(first[4:8], b"ftyp")
        self.assertEqual(hashlib.sha256(first).hexdigest(), hashlib.sha256(second).hexdigest())


if __name__ == "__main__":
    unittest.main()
