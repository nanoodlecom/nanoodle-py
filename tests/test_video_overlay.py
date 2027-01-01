"""Overlay video: the plan, the same bytes in every run, and what the shared cases cannot see."""

import os
import subprocess
import tempfile
import threading
import unittest

from tests.harness.mp4 import assert_unmarked_mp4
from tests.test_local_programs import HAS_FFMPEG

from nanoodle import MediaRef, NanoodleError, Workflow, estimate_graph_cost, media_from_file
from nanoodle.video_overlay import overlay_moment, overlay_plan, overlay_times, overlay_video


class PlanTest(unittest.TestCase):
    def test_where_the_upper_video_goes(self):
        def plan(top=(320, 180), **fields):
            x, y, width, height = overlay_plan((640, 360), top, **fields)
            return "%dx%d at %d,%d" % (width, height, x, y)
        self.assertEqual(plan(), "192x108 at 448,252")
        self.assertEqual(plan(fit_inside=True), "192x108 at 448,252")
        self.assertEqual(plan((90, 160), scale=100, fit_inside="1", x=50), "203x360 at 219,0")
        self.assertEqual(plan(scale=200, fit_inside=True), "640x360 at 0,0")
        self.assertEqual(plan(scale=200, fit_inside="false"), "1280x720 at -640,-360")
        self.assertEqual(plan(place="top left", scale="50"), "320x180 at 0,0")
        self.assertEqual(plan(place="middle", y=0), "192x108 at 224,0")
        self.assertEqual(plan(x="0", y="12.5"), "192x108 at 0,32")
        self.assertEqual(plan((90, 160), scale=100, place="top"), "640x1138 at 0,0")
        self.assertEqual(plan(scale=900, x=500, y=-5), "2560x1440 at -1920,0")
        self.assertEqual(plan((4000, 10), scale=0.1, place="left"), "6x1 at 0,180")

    def test_half_pixel_positions_round_up_even_when_the_upper_clip_is_larger(self):
        frame = (64, 64)
        self.assertEqual(overlay_plan(frame, frame, scale=30, x=70, y=70), (32, 32, 19, 19))
        self.assertEqual(overlay_plan(frame, frame, scale=139, x=14, y=14), (-3, -3, 89, 89))

    def test_which_moment_of_the_upper_video_shows(self):
        def at(ending, *times):
            return [overlay_moment(time, 1, ending, 2) for time in times]
        self.assertEqual(at("stay", .9, 1, 2.5, 3, 9), [None, 0, 1.5, 2, 2])
        self.assertEqual(at("loop", 2.5, 3, 5.5), [1.5, 0, 0.5])
        self.assertEqual(at("leave", 2.5, 3), [1.5, None])

    def test_a_picture_for_each_one_below_and_more_when_the_upper_video_has_more_a_second(self):
        def begins(*given):
            return [round(begin, 4) for begin, _end in overlay_times(*given)]
        self.assertEqual(begins([0, .5], 1, 2), [0, .5])
        self.assertEqual(begins([0, .5], 1, 6), [0, .1667, .3333, .5, .6667, .8333])
        self.assertEqual(begins([.00005, .25, .25, .99995], 1, 1), [0, .25])    # too near to an end, or twice
        self.assertEqual(begins([.4], 1, 1), [0, .4])       # the first one shows from the start

    def test_the_step_is_free_and_says_what_it_misses(self):
        def step(*ports):
            return {"nodes": [{"id": "v", "type": "vupload", "fields": {"video": "https://cdn.example/v.mp4"}},
                              {"id": "x", "type": "overlayvideo", "fields": {}}],
                    "links": [{"id": port, "from": {"node": "v", "port": "video"}, "to": {"node": "x", "port": port}}
                              for port in ports]}
        estimate = estimate_graph_cost(step("video", "top"), {})
        self.assertEqual((estimate.usd or 0, estimate.items), (0, []))
        for port, message in (("top", "^Connect the video below\\."), ("video", "^Connect the video on top\\.")):
            with self.assertRaisesRegex(NanoodleError, message):
                Workflow.from_dict(step(port), api_key="test-key").run()


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg and ffprobe are not on PATH")
class OverlayTest(unittest.TestCase):
    def clip(self, source, size, rate, seconds):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "clip.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "%s=s=%s:r=%d:d=%s" % (source, size, rate, seconds),
                            "-c:v", "mpeg4", path], check=True, timeout=60)
            return media_from_file(path).url

    def test_the_same_file_in_every_run_with_no_name_of_a_program_in_it_and_progress_that_says_what_happens(self):
        below, top = self.clip("testsrc2", "320x180", 25, 1), self.clip("testsrc", "160x90", 30, .4)
        said = []
        first, second = (overlay_video(below, top, {"ending": "loop", "scale": "60"}, said.append) for _ in range(2))
        self.assertTrue(first == second)
        assert_unmarked_mp4(self, MediaRef(first).bytes())
        self.assertEqual(said[:2], ["reading the videos…", "putting the videos together: 25 pictures of 320×180…"])

    def test_a_stop_ends_the_step_also_in_the_middle_of_its_work(self):
        below, top = self.clip("testsrc2", "1280x720", 30, 8), self.clip("testsrc", "160x90", 30, .4)
        for when in ("reading", "putting"):
            stopped = threading.Event()

            def tell(text, when=when, stopped=stopped):
                if text.startswith(when):
                    threading.Timer(0.05, stopped.set).start()

            def check(stopped=stopped):
                if stopped.is_set():
                    raise NanoodleError("stop", code="cancelled")
            with self.subTest(when), self.assertRaisesRegex(NanoodleError, "^stop$"):
                overlay_video(below, top, {}, tell, cancel_check=check)


if __name__ == "__main__":
    unittest.main()
