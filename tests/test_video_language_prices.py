"""Offline video catalog excerpts. An old edit length cannot override the wired clip."""

import base64
import unittest
from pathlib import Path

from tests.test_estimate_settings import line

DUB = {"id": "veed/dubbing", "pricing": {"pricePerSecond": 0.11, "maxSeconds": 600}}
PRO = {"id": "veed/dubbing/pro", "pricing": {"pricePerSecond": 0.18, "maxSeconds": 600}}
REFRAME = {"id": "veed/reframe", "pricing": {"pricePerMinute": 0.5, "maxSeconds": 600}}
TRANSLATE = {"id": "ai-video-editor/video-translator", "pricing": {"pricePerMinute": 0.425, "maxMinutes": 120}}
CAPTION = {"id": "ai-video-editor/video-captioner", "pricing": {"pricePerMinute": 0.08, "maxMinutes": 120}}
SUBTITLES = {
    "id": "veed/subtitles",
    "pricing": {"unit": "USD/input_video_second", "base_price_per_minute": 0.1, "minimum_billable_seconds": 60,
                "maximum_billable_seconds": 600, "above_1080p_multiplier": 2, "dynamic_preset_multiplier": 2,
                "translation_surcharge_per_minute": 0.2},
    "supported_parameters": {"parameters": {"preset": {"default": "simple", "options": [
        {"value": "simple", "label": "simple"}, {"value": "glass", "label": "glass (dynamic, 2x)"}, {"value": "new"}]}}},
}


def quote(row, seconds, source=None, strict=False, **opts):
    step = ("vedit", {"duration": "3", "modelOpts": opts})
    return line(step, "video", row, strict, ("vupload", {"duration": seconds, **(source or {})}), "video")


class LanguagePriceTest(unittest.TestCase):
    def check(self, item, usd, basis="catalog"):
        self.assertEqual(item["basis"], basis)
        self.assertAlmostEqual(item["usd"], usd)

    def test_each_job_uses_the_source_and_its_own_rounding_and_limits(self):
        self.check(quote(DUB, 8.1), 0.99)
        self.check(quote(PRO, 8.1), 1.62)
        self.check(quote(REFRAME, 60.1), 0.5)
        self.check(quote(REFRAME, 60.5), 1)
        self.check(quote(TRANSLATE, 60.1), 0.85)
        self.check(quote(CAPTION, 7200.1), 9.6)
        clip = (Path(__file__).parent / "fixtures/media/clipSilent.mp4").read_bytes()
        video = "data:video/mp4;base64," + base64.b64encode(clip).decode("ascii")
        self.check(quote(DUB, 95, {"video": video}, strict=True), 0.11)
        for row in (DUB, PRO, REFRAME, SUBTITLES, TRANSLATE, CAPTION):
            for seconds in (0, None, "5 sec"):
                self.assertIsNone(quote(row, seconds)["usd"])
            if row is not CAPTION:
                self.assertIsNone(quote(row, 7200.1 if row is TRANSLATE else 600.1)["usd"])
        self.assertIsNone(quote(dict(DUB, pricing=dict(DUB["pricing"], pricePerSecond=False)), 3)["usd"])

    def test_subtitles_count_started_seconds_and_add_translation_after_multipliers(self):
        portrait = {"width": 1080, "height": 1920}
        self.check(quote(SUBTITLES, 1, portrait, strict=True), 0.10)
        self.check(quote(SUBTITLES, 60.1, portrait), 61 * 0.10 / 60)
        self.check(quote(SUBTITLES, 123, {"resolution": "4k"}, preset="glass", translation_language="es"), 1.23)
        self.check(quote(SUBTITLES, 123), 0.41, "guess")
        self.check(quote(SUBTITLES, 123, portrait, preset="new"), 0.41, "guess")
        self.assertIsNone(quote(SUBTITLES, 123, strict=True)["usd"])
