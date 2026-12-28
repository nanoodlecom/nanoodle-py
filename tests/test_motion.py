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
from nanoodle.motion_plan import read_plan
from nanoodle.page_drawing import ASSETS
from tests.harness import MockNanoGPT

_LAYOUT = {"cell": [32, 32], "clips": {"run": {"row": 0, "frames": 2, "seconds": 0.5}}}


def check(fields, *, kind="animate2d", later=(), image=True, wires=None):
    check_motion(kind, fields, known=lambda name: name not in later, has=lambda port: port == "image" and image,
                 sources=lambda port: (wires or {}).get(port, []))


class CheckMotionTest(unittest.TestCase):
    def test_partial_plans_override_only_the_fields_they_name(self):
        fields = {"path": " Orbit ", "size": "39", "travel": "12.5", "cycles": "4", "effect": "rain"}
        base = {**read_plan("orbit"), "size": 39, "travel": 12.5}
        self.assertEqual(read_plan("  ", fields), base)
        self.assertEqual(read_plan(" Bounce ", fields), {**base, "path": "bounce"})
        for plan in ({"size": 65}, '{"size":65}', '```json\n{"size":65}\n```'):
            with self.subTest(plan=plan):
                self.assertEqual(read_plan(plan, {**fields, "size": -1}), {**base, "size": 65})
        self.assertEqual(read_plan({"travel": 0}, fields), {**base, "travel": 0})
        self.assertEqual(read_plan({}, {"size": "", "travel": "0x10", "path": " "}),
                         {**read_plan(), "travel": 16})
        for name, value in (("size", 0), ("travel", " "), ("size", True), ("travel", 46), ("size", 101),
                            ("path", "climb")):
            with self.subTest(name=name, value=value), self.assertRaises(NanoodleError):
                read_plan({}, {name: value})
        with self.assertRaisesRegex(NanoodleError, "Set size"):
            read_plan({"size": "65"}, fields)

    def test_a_generated_plan_has_to_allow_for_partial_results(self):
        fields = {"size": -1, "travel": "broken", "plan": "stale"}
        director = ("director", "text", "motiondirector")
        text = ("answer", "text", "llm")
        check(fields, later=("plan",), wires={"plan": [director]})
        check(fields, later=("plan", "size", "travel"), wires={"plan": [text]})
        for writers in ([text], [director, text]):
            with self.subTest(writers=writers), self.assertRaisesRegex(NanoodleError, "Set size"):
                check(fields, later=("plan",), wires={"plan": writers})

    def test_a_path_wire_can_still_choose_custom_but_the_points_must_work(self):
        points = [[0, 20, 70], [50, 40, 90]]
        check({"plan": {"points": points}}, later=("path",))
        with self.assertRaisesRegex(NanoodleError, "2 to 16"):
            check({"plan": {"points": points[:1]}}, later=("path",))
        with self.assertRaisesRegex(NanoodleError, "Only a custom path"):
            check({"plan": {"path": "orbit", "points": points}}, later=("path",))

    def test_bad_fallback_controls_refuse_the_graph_before_a_paid_step(self):
        with MockNanoGPT() as mock:
            for source, port, fields, message in (
                    ("llm", "plan", {"size": 0}, "Set size"),
                    ("text", "plan", {"size": -1, "travel": 46}, "Set travel"),
                    ("text", "size", {"size": 42}, "Set size"),
                    ("choice", "travel", {}, "Set travel")):
                text = '{"size":65}' if port == "plan" else "too far"
                paid = {"id": "llm", "type": "llm", "fields": {"model": "chat", "prompt": "Move"}}
                film = {"id": "film", "type": "animate2d", "fields": fields}
                nodes = [paid, film]
                if source != "llm":
                    nodes.append({"id": source, "type": source, "fields": {"text": text, "options": text}})
                link = {"from": {"node": source, "port": "text"}, "to": {"node": "film", "port": port}}
                wf = Workflow.from_dict({"nodes": nodes, "links": [link]}, api_key="test-key", base_url=mock.base_url)
                with self.subTest(port=port, source=source), self.assertRaisesRegex(NanoodleError, message) as caught:
                    wf.run()
                self.assertEqual((caught.exception.code, caught.exception.node_id), ("invalid-setting", "film"))
                self.assertEqual(mock.requests, [])

    def test_unknown_wires_replace_the_saved_value(self):
        check({"plan": "bad", "effect": "snow", "layout": "{", "clip": "run"}, later=("plan", "effect", "layout"))
        check({"plan": " ", "path": "bad"}, later=("path",))
        check({"layout": _LAYOUT, "clip": "bad"}, later=("clip",))
        with self.assertRaisesRegex(NanoodleError, "Connect a sprite sheet") as caught:
            check({"layout": "{"}, image=False, later=("layout",))
        self.assertEqual(caught.exception.code, "missing-input")

    def test_a_plan_can_replace_one_motion_control_or_every_one(self):
        controls = {"size": "0", "travel": "3", "path": "orbit"}
        with self.assertRaisesRegex(NanoodleError, "Set size"):
            check({**controls, "plan": {"travel": 30}})
        check({**controls, "plan": {"size": 30}})
        with self.assertRaisesRegex(NanoodleError, "Set size"):
            check(controls, later=("plan",))
        check(controls, later=("plan",), wires={"plan": [("d", "text", "motiondirector")]})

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
            names = settings if kind == "particles" else [*settings, "path", "size", "travel", "plan", "layout", "clip"]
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
