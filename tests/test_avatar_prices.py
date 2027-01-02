"""Catalog billing for a portrait driven by a sound, with no provider calls."""

import unittest

from nanoodle import estimate_graph_cost
from nanoodle.media import make_data_url
from tests.test_video_jobs import wav


def menu(*values):
    return {"type": "select", "default": values[0], "options": [{"value": v} for v in values]}


def avatar(row, seconds, *, strict=False, audio=None, **fields):
    nodes = [{"id": "job", "type": "lipsync", "fields": {"model": row["id"], **fields}},
             {"id": "audio", "type": "aupload", "fields": {"duration": seconds, "audio": audio}},
             {"id": "image", "type": "upload", "fields": {}}]
    links = [{"from": {"node": port, "port": port}, "to": {"node": "job", "port": port}}
             for port in ("audio", "image")]
    return estimate_graph_cost({"nodes": nodes, "links": links}, {"video": [row]}, strict=strict).items[0]


class AvatarPricesTest(unittest.TestCase):
    def priced(self, item, usd, basis="catalog"):
        self.assertEqual(item["basis"], basis, item)
        self.assertAlmostEqual(item["usd"], usd, 9)

    def test_ltx_audio_uses_the_1080p_rate_even_with_a_different_length_and_resolution(self):
        for tier, rate in (("fast", .14), ("pro", .17)):
            rates = {"720p": .10, "1080p": rate}
            row = {"id": "lightricks/ltx-2.5/" + tier,
                   "supported_parameters": {"parameters": {"resolution": menu("1080p", "720p"),
                                                            "duration": menu("6", "8", "10")}},
                   "pricing": {"per_second_by_resolution": rates, "default_duration": 6}}
            self.priced(avatar(row, 3, duration="10", resolution="720p"), 3 * rate)
            self.priced(avatar(row, 10.5), 11 * rate, "guess")
            self.assertIsNone(avatar(row, 10.5, strict=True)["usd"])
            self.assertIsNone(avatar(row, None)["usd"])
            del rates["1080p"]
            self.assertIsNone(avatar(row, 3)["usd"])

    def test_magihuman_uses_the_submitted_output_length_for_long_and_short_voices(self):
        row = {"id": "davinci-magihuman",
               "supported_parameters": {"parameters": {"resolution": menu("720p", "1080p"),
                                                        "duration": menu("5", "10")}},
               "pricing": {"per_second_by_resolution": {"720p": .04, "1080p": .06},
                           "billing": "Selected output duration multiplied by the resolution rate."}}
        for voice in (None, 2, 8, 12):
            self.priced(avatar(row, voice, duration="3"), .20)
            self.priced(avatar(row, voice, duration="10", resolution="1080p"), .60)

    def test_vibemv_measures_before_rounding_and_rejects_drift_in_reviewed_rates(self):
        resolution = menu("720p", "1080p")
        params = {"resolution": resolution, "audio_url": {"required": True}}
        pricing = {"minimum": .60, "currency": "USD"}
        row = {"id": "pixverse/music-video/vibemv", "pricing": pricing,
               "supported_parameters": {"parameters": params}}
        for voice in (None, 9.99, 360.01):
            self.assertIsNone(avatar(row, voice)["usd"])
        self.priced(avatar(row, 10), .60)
        self.priced(avatar(row, 360, resolution="1080p"), 32.40)
        self.priced(avatar(row, 3, audio=make_data_url(wav(10.25), "audio/wav")), .66)
        enriched = dict(pricing, per_second_by_resolution={"720p": .06, "1080p": .09},
                        default_duration=10, default_resolution="720p")
        self.priced(avatar(dict(row, pricing=enriched), 10.5), .66)
        for changed in ({"minimum": .75}, {"currency": "EUR"}, {"image_input_fee": .10}):
            self.assertIsNone(avatar(dict(row, pricing={**pricing, **changed}), 12)["usd"])
        resolution["options"][0]["label"] = "720p ($0.07/second)"
        self.assertIsNone(avatar(row, 12)["usd"])
