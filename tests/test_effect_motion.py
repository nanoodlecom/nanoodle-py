"""Particle morph and Ink transition use the same plans on the card, in preflight and in the director."""
import io
import os
import shutil
import subprocess
import tempfile
import time
import unittest

from PIL import Image

from nanoodle import NanoodleError, Workflow
from nanoodle.chromium import open_page
from nanoodle.media import make_data_url
from nanoodle.motion import check_motion, read_transition_plan
from nanoodle.motion_plan import write_plan
from nanoodle.page_drawing import ASSETS


def check(kind, fields, *, later=(), end=False, writers=()):
    check_motion(kind, fields, known=lambda key: key not in later, has=lambda port: port == "image2" and end,
                 sources=lambda port: [(str(i), "text", t) for i, t in enumerate(writers)] if port == "plan" else [])


class TransitionPlanTest(unittest.TestCase):
    def test_a_partial_plan_overrides_only_the_named_controls(self):
        fields = {"detail": "41.5", "direction": "up", "duration": "broken", "playback": "once", "seed": "0x4"}
        plan = read_transition_plan("inktransition", '```json\n{"duration":1.5, "hold":0}\n```', fields)
        self.assertEqual(list(plan), ["detail", "direction", "duration", "playback", "hold", "seed"])
        self.assertEqual(plan, {"detail": 41.5, "direction": "up", "duration": 1.5, "playback": "once",
                                "hold": 0, "seed": 4})
        self.assertEqual(read_transition_plan("particlemorph", {"seed": 0}),
                         {"scatter": 83, "duration": 8, "playback": "loop", "hold": 10, "seed": 0})

    def test_invalid_manual_plans_and_unusable_edits_keep_their_own_codes(self):
        for value in ({"direction": "left"}, {"word": "BLOOM"}, {"duration": "1"}, {"seed": True}, {"seed": 1.5},
                      {"scatter": -1}, {"playback": "repeat"}, {"hold": 41}, False, [], "null", "bad", "😃" * 8193):
            for code in ("invalid-setting", "empty-result"):
                with self.subTest(value=value, code=code), self.assertRaises(NanoodleError) as caught:
                    read_transition_plan("particlemorph", value, code=code)
                self.assertEqual(caught.exception.code, code)
        for value in ({"scatter": 0}, {"detail": 151}, {"direction": "diagonal"}):
            with self.assertRaises(NanoodleError):
                read_transition_plan("inktransition", value)

    def test_only_directors_guarantee_a_complete_plan(self):
        fields = {"plan": "{", "seed": -1, "duration": 0}
        check("particlemorph", fields, later=("plan",), writers=("motiondirector",))
        for writers in (("llm",), ("motiondirector", "llm")):
            with self.assertRaisesRegex(NanoodleError, "animation length"):
                check("particlemorph", fields, later=("plan",), writers=writers)
        with self.assertRaisesRegex(NanoodleError, "Fill frame"):
            check("inktransition", {**fields, "fit": "wrong"}, later=("plan",), writers=("motiondirector",))

    def test_picture_fit_is_used_only_if_an_end_picture_arrives(self):
        for fit in (None, "", "auto", "original"):
            check("particlemorph", {"fit": fit}, end=True)
        for fit in ("cover", "contain", "AUTO", ["auto"]):
            with self.subTest(fit=fit):
                check("particlemorph", {"fit": fit})
                check("particlemorph", {"fit": fit}, end=True, later=("fit",))
                with self.assertRaisesRegex(NanoodleError, "Choose Auto-fit both or Original"):
                    check("particlemorph", {"fit": fit}, end=True)
        with self.assertRaisesRegex(NanoodleError, "Only Morph uses"):
            check("particlemorph", {"fit": "bad", "mode": "scatter"}, end=True)

    def test_only_a_morph_without_an_end_image_needs_a_word(self):
        check("particlemorph", {"word": "\n" + "🌼" * 64 + "\r"})
        for word in ("🌼" * 65, "a" + " " * 256, "A\nB", True):
            with self.assertRaisesRegex(NanoodleError, "one line"):
                check("particlemorph", {"word": word})
            check("particlemorph", {"word": word}, end=True)
            check("particlemorph", {"word": word}, later=("mode",))
            check("particlemorph", {"word": word}, later=("word",))
            check("particlemorph", {"word": word, "mode": "gather"})
        with self.assertRaisesRegex(NanoodleError, "end image"):
            check("particlemorph", {"mode": "scatter"}, end=True)


@unittest.skipUnless(os.environ.get("NANOODLE_TEST_RENDER3D"), "requires Chromium")
class TransitionPageTest(unittest.TestCase):
    def test_checked_controls_and_plans_match_the_editor(self):
        cases = []
        values = [None, "", " ", True, False, [], {}, 0, 1, 1.5, 30, 40, 150, 151, 9999, 10000, " 2 ", "0xf",
                  "loop", "once", "center", "down", "solid", "night", "morph", "scatter", "cover", "contain",
                  "A\nB", "🌼" * 64, "1:1", "#fffaba"]
        for kind in ("inktransition", "particlemorph"):
            for name in (*read_transition_plan(kind), "aspect", "color", "fit", "mode", "word", "backdrop"):
                for value in values:
                    cases.append([kind, {name: value}])
                    cases.append([kind, {"plan": {name: value}}])
        with tempfile.TemporaryDirectory() as folder, open_page(
                "Transitions", ASSETS, "page.html", {}, folder, cancel_check=lambda: None,
                deadline=time.monotonic() + 60) as page:
            results = page.evaluate("""async cases => {
                const { transitionPreview } = await import("./motion/card.mjs");
                const { readTransitionPlan } = await import("./motion/plan.mjs");
                return cases.map(([type, fields]) => {
                    try {
                        transitionPreview({type, fields});
                        return {plan: JSON.stringify(readTransitionPlan(type, fields.plan, fields), null, 2)};
                    } catch ({ message }) { return {message}; }
                });
            }""", cases)
        for (kind, fields), result in zip(cases, results, strict=True):
            with self.subTest(kind=kind, fields=fields):
                if "message" in result:
                    with self.assertRaises(NanoodleError) as caught:
                        check(kind, fields)
                    self.assertEqual(caught.exception.code, "invalid-setting")
                    self.assertEqual(str(caught.exception), result["message"])
                else:
                    check(kind, fields)
                    plan = read_transition_plan(kind, fields.get("plan"), fields)
                    self.assertEqual(write_plan(plan), result["plan"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires ffmpeg")
    def test_both_picture_ports_and_playback_in_the_finished_films(self):
        def picture(key, color):
            png = io.BytesIO()
            Image.new("RGB", (32, 32), color).save(png, "PNG")
            return {"id": key, "type": "upload", "fields": {"image": make_data_url(png.getvalue(), "image/png")}}

        nodes = [picture("start", "red"), picture("end", "blue")]
        links = []
        for kind, playback in (("particlemorph", "once"), ("inktransition", "loop")):
            nodes.append({"id": kind, "name": kind, "type": kind,
                          "fields": {"aspect": "1:1", "plan": {"duration": 1, "playback": playback}}})
            for source, port in (("start", "image"), ("end", "image2")):
                links.append({"from": {"node": source, "port": "image"}, "to": {"node": kind, "port": port}})
        result = Workflow.from_dict({"nodes": nodes, "links": links}, api_key="").run()
        self.assertEqual((result.cost_usd, result.cost_exact), (0, True))
        for kind in ("particlemorph", "inktransition"):
            with self.subTest(kind=kind):
                # Keep the four pixels at the center of each decoded frame.
                data = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-vf", "crop=2:2",
                                       "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"],
                                      input=result[kind].bytes(), capture_output=True, check=True).stdout
                self.assertEqual(len(data), 24 * 12)
                # Red at the start, blue at the destination. Only the loop returns to red.
                red_minus_blue = [data[i] - data[i + 2] for i in range(0, len(data), 12)]
                self.assertGreater(red_minus_blue[0], 200)
                self.assertLess(red_minus_blue[12 if kind == "inktransition" else 23], -200)
                if kind == "inktransition":
                    self.assertGreater(red_minus_blue[-1], 200)


if __name__ == "__main__":
    unittest.main()
