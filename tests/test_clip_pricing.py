"""Offline prices of Video edits from the public video catalog. Twin of clip-pricing.test.mjs."""

import unittest

from nanoodle import estimate_graph_cost


def select(default, *values):
    return {"default": default, "options": [{"value": value} for value in values]}


def clip(pricing, parameters, seconds, strict=False, **fields):
    row = {"id": "video", "pricing": pricing, "supported_parameters": {"parameters": parameters}}
    graph = {"nodes": [
        {"id": "clip", "type": "vupload", "fields": {"duration": seconds}},
        {"id": "edit", "type": "vedit", "fields": {"model": row["id"], "duration": 3, **fields}}],
        "links": [{"from": {"node": "clip", "port": "video"}, "to": {"node": "edit", "port": "video"}}]}
    return estimate_graph_cost(graph, {"video": [row]}, strict=strict).items[0]


class ClipPricingTest(unittest.TestCase):
    def price(self, item, usd, basis="catalog"):
        if usd is None:
            self.assertIsNone(item["usd"])
        else:
            self.assertEqual(item["basis"], basis)
            self.assertAlmostEqual(item["usd"], usd, 10)

    def test_pixverse_uses_the_tier_of_the_clip(self):
        p = {"unit": "USD/video_clip", "maximum_duration_seconds": 10, "minimum": 0.15,
             "up_to_5s_by_resolution": {"360p": 0.15, "540p": 0.15, "720p": 0.20},
             "over_5s_up_to_10s_by_resolution": {"360p": 0.30, "540p": 0.30, "720p": 0.40}}

        def at(s, resolution=None):
            return clip(p, {"resolution": select("720p", "360p", "540p", "720p")}, s, resolution=resolution)

        self.price(at(5), 0.20)
        self.price(at(5.01), 0.40)
        self.price(at(10, "540p"), 0.30)
        self.price(at(1.2, "360p"), 0.15)
        for s in [10.01, None, 0]:
            self.price(at(s), None)
        del p["over_5s_up_to_10s_by_resolution"]["720p"]
        self.price(at(8.1), None)

    def test_p_video_caps_the_source_at_the_selected_resolution_and_output_fps(self):
        p = {"per_second_by_resolution": {"1080p": 0.02, "4k": 0.08}, "default_resolution": "1080p",
             "frame_limits_by_resolution": {"1080p": 1200, "4k": 300}, "default_fps": 24, "supported_fps": [24, 30, 60],
             "high_fps_multiplier": 2, "billing": "rate × ceil(min(measured source seconds, (frame limit − 2) / fps)); "
                                                 "60 FPS doubles the rate; Turbo has no surcharge"}
        args = {"resolution": select("1080p", "1080p", "4k"), "fps": select(24, "24", "30", "60")}

        def at(**fields):
            return clip(p, args, 8.1, **fields)

        self.price(at(), 0.18)
        self.price(at(fps=60), 0.36)
        self.price(at(modelOpts={"resolution": "4k"}), 0.72)
        self.price(at(resolution="1080p", modelOpts={"resolution": "4k"}), 0.18)
        self.price(at(fps=30, modelOpts={"fps": 60}), 0.18)
        self.price(at(modelOpts={"target_resolution": "4k", "fps": 60, "turbo": True}), 0.80)
        self.price(at(modelOpts={"fps": 47}), None)
        del p["frame_limits_by_resolution"]["4k"]
        self.price(at(resolution="4k"), None)

    def test_recast_bills_at_least_the_source_and_reserves_the_maximum(self):
        p = {"unit": "video_second", "duration_basis": "max_source_output", "rounding": "ceil_whole_seconds",
             "price_per_second": {"720p": 0.24}, "minimum_seconds": 5, "maximum_seconds": 45,
             "reservation_seconds": 45, "reference_photos_free": True}

        def at(s, strict=False):
            return clip(p, {"resolution": select("720p", "720p")}, s, strict,
                        modelOpts={"reference_image_urls": ["https://example.invalid/photo.jpg"]})

        self.price(at(8.1), 2.16, "guess")
        self.assertRegex(" ".join(at(8.1)["guesses"]), "reserves 45 seconds.*longer of source and output")
        self.price(at(8.1, True), None)
        self.price(at(5), 1.20, "guess")
        self.price(at(44.1), 10.80)
        self.price(at(45), 10.80)
        self.price(at(45, True), None)  # Strict mode leaves out every step with modelOpts.
        for s in (4.99, 45.01, None):
            self.price(at(s), None)

    def test_mirelo_16_rounds_the_source_and_bills_samples_sent_in_options(self):
        p = {"per_second": 0.01, "num_samples": {"min": 1, "max": 4, "default": 1},
             "supported_durations": list(range(1, 61)),
             "billing": "per generated second (source length rounded up to whole seconds), multiplied by num_samples"}
        self.price(clip(p, {}, 8.1, duration=3.5, num_samples=3), 0.09)
        self.price(clip(p, {}, 8.1, modelOpts={"num_samples": 3}), 0.27)
        self.price(clip(p, {}, 8.1, modelOpts={"num_samples": 9}), 0.36, "guess")
        self.price(clip(p, {}, 60), 0.60)
        self.price(clip(p, {}, 60.01), None)
        self.price(clip(p, {}, None), None)

    def test_mirelo_20_caps_each_sample_at_the_precise_source_length(self):
        p = {"per_second": 0.0165, "min_duration": 1, "max_duration": 600, "default_duration": 10, "duration_step": 0.1,
             "multiplier_parameter": "num_samples", "multiplier_min": 1, "multiplier_max": 4, "multiplier_default": 2,
             "billing": "Output sound seconds per sample. Video sound duration clamps to source length verified from "
                        "media bytes. Fractional seconds are preserved."}
        params = {"duration": {"type": "number", "min": 1, "max": 600, "default": 10, "step": 0.1}}
        self.price(clip(p, params, 3.2, duration=10), 0.1056)
        self.price(clip(p, params, 8.1, duration=3), 0.099)
        self.price(clip(p, params, 3.25, duration=None, num_samples=4, modelOpts={"num_samples": 2}), 0.2145)
        self.price(clip(p, params, 9, duration=2.26, modelOpts={"num_samples": 3}), 0.11385)
        self.price(clip(p, params, 9, duration=3, modelOpts={"num_samples": 2.5}), 0.198, "guess")
        self.price(clip(p, params, 9, duration=3, num_samples=2.5), 0.1485)
        self.price(clip(p, params, 0.99), None)
        self.price(clip(p, params, None), None)
