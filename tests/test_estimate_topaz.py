"""Topaz prices apply to the source clip, never the saved output duration."""

import base64
import unittest
from pathlib import Path

from nanoodle import estimate_graph_cost
from tests import fixture

DEPTH = {
    "currency": "USD", "unit": "job", "minimum_price": 0.3,
    "note": "USD 0.10 per started processing credit. Bill ceil(measured input seconds) × 30 processing frames, divided by 13.0208 at 720p/1080p or 5.9589 at 2K/4K, then round credits up once per job. Minimum USD 0.30 (1-second job at 720p/1080p); maximum 300 seconds.",
}
COLOR = {
    "currency": "USD", "unit": "job", "minimum_price": 0.1,
    "note": "USD 0.10 per started processing credit. Bill ceil(measured input seconds) × 30 processing frames, divided by 518 at 1080p or 129 at 2K/4K, then round credits up once per job. Maximum 15 seconds.",
}
CREATIVE = {
    "currency": "USD", "unit": "job", "minimum_price": 0.1,
    "note": "USD 0.10 per started processing credit, rounded once per job. Credits depend on actual input frames, dimensions, algorithm and output settings. Input metadata must be measured before billing.",
}


def cost(job, pricing, duration, resolution, *, strict=False, video=None, source="vupload"):
    model = "topaz/video/" + job
    sizes = ["1080p", "2k", "4k", "8k"] + (["720p"] if job == "bit-depth" else [])
    parameters = {"resolution": {"default": "1080p", "options": [{"value": value} for value in sizes]}}
    graph = {
        "nodes": [
            {"id": "src", "type": source, "fields": {"duration": duration, "video": video}},
            {"id": "out", "type": "vedit", "fields": {"model": model, "duration": "7", "resolution": resolution}},
        ],
        "links": [{"from": {"node": "src", "port": "video"}, "to": {"node": "out", "port": "video"}}],
    }
    catalog = {"video": [{"id": model, "pricing": pricing, "supported_parameters": {"parameters": parameters}}]}
    estimate = estimate_graph_cost(graph, catalog, strict=strict)
    return next(item for item in estimate.items if item["node_id"] == "out")


class TopazEstimateTests(unittest.TestCase):
    def test_source_seconds_then_whole_job_credits(self):
        for seconds, tier, usd in ((1, "720p", 0.3), (1.01, None, 0.5), (4.01, "2k", 2.6),
                                   (300, "1080p", 69.2), (300, "4k", 151.1)):
            self.assertEqual(cost("bit-depth", DEPTH, seconds, tier)["usd"], usd)
        for seconds, tier, usd in ((15, None, 0.1), (4.01, "2k", 0.2), (15, "4k", 0.4)):
            self.assertEqual(cost("colorize", COLOR, seconds, tier)["usd"], usd)

    def test_measured_metadata_overrides_guessed_duration(self):
        video = "data:video/mp4;base64," + base64.b64encode(Path(fixture("media/clipSilent.mp4")).read_bytes()).decode()
        self.assertEqual(cost("bit-depth", DEPTH, 300, "4k")["basis"], "catalog")
        self.assertEqual(cost("bit-depth", DEPTH, 300, "4k", source="tvideo")["basis"], "guess")
        self.assertIsNone(cost("bit-depth", DEPTH, 300, "4k", source="tvideo", strict=True)["usd"])
        known = cost("bit-depth", DEPTH, 300, "4k", video=video, strict=True)
        self.assertEqual(known["usd"], 0.6)
        self.assertEqual(known["basis"], "catalog")

    def test_no_floor_for_unknown_terms_unsupported_tiers_or_refused_lengths(self):
        for args in (
            ("bit-depth", DEPTH, None, "4k"), ("bit-depth", DEPTH, 300.01, "4k"),
            ("colorize", COLOR, 15.01, "2k"), ("colorize", COLOR, 5, "8k"),
            ("bit-depth", dict(DEPTH, currency="EUR"), 5, "4k"),
            ("bit-depth", dict(DEPTH, note=DEPTH["note"].replace("5.9589", "6")), 5, "4k"),
            ("upscale", {"unit": "job", "currency": "USD"}, 10, "4k"),
        ):
            with self.subTest(job=args[0], tier=args[3]):
                self.assertIsNone(cost(*args)["usd"])
        for job in ("upscale-creative", "upscale-generative", "denoise", "deblur", "hdr", "frame-interpolation"):
            with self.subTest(job=job):
                self.assertIsNone(cost(job, CREATIVE, 10, "4k")["usd"])
