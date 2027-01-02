"""Offline source-length and reference billing checks for the video catalog."""

import json
import unittest

from nanoodle import estimate_graph_cost
from tests import fixture


def catalog(model_id):
    with open(fixture("audit-1214-catalog.json"), encoding="utf-8") as stream:
        return next(row for row in json.load(stream)["video"] if row["id"] == model_id)


PARAMS = {"duration": {"default": 5}, "resolution": {"default": "720p"},
          "reference_videos": {"type": "array", "max_items": 2}}
WAN = {
    "id": "alibaba/happy-wan/prime", "supported_parameters": {"parameters": PARAMS},
    "pricing": {
        "per_second_by_resolution": {"480p": 0.068, "720p": 0.14},
        "input_video_per_second_by_resolution": {"480p": 0.0408, "720p": 0.084},
        "motion_control_per_second_by_resolution": {"480p": 0.112, "720p": 0.224},
        "minimum_billable_duration": 2, "maximum_billable_duration": 45,
        "billing": "input/reference videos bill at 60% of the output rate ($0.0408/$0.084/$0.168/s)."
                   " Motion control bills $0.112/$0.224/$0.448 per source video second (2–45s).",
    },
}


def quote(row, inputs, opts=None, strict=False, **fields):
    settings = {"model": row["id"], "resolution": "720p", "duration": "5", "prompt": "A ferry",
                "modelOpts": opts or {}, **fields}
    ntype = "vedit" if "video" in inputs else "ivideo" if "image" in inputs else "tvideo"
    nodes = [{"id": "v", "type": ntype, "fields": settings}]
    links = []
    for port, duration in inputs.items():
        media = "video" if "video" in port else "audio" if "audio" in port else "image"
        upload = {"video": "vupload", "audio": "aupload", "image": "upload"}[media]
        nodes.append({"id": port, "type": upload, "fields": {"duration": duration}})
        links.append({"from": {"node": port, "port": media}, "to": {"node": "v", "port": port}})
    return estimate_graph_cost({"nodes": nodes, "links": links}, {"video": [row]}, strict=strict).items[0]


def pixverse():
    media = {"type": "array", "max_items": 5}
    parameters = dict(PARAMS, reference_images=media, reference_audios=media)
    return {"id": "pixverse-v7", "supported_parameters": {"parameters": parameters}, "pricing": {
        "formula": "(requested duration in seconds + ceil(sum of reference video durations in seconds)) * resolution rate",
        "billing": "Reference videos add ceil(total reference video seconds) up to 30s total.",
        "minimum_billable_duration": 3, "maximum_billable_duration": 60, "per_second": {"720p": 0.08},
        "providers": {"auto": {"per_second": {"720p": 0.08}},
                      "fal": {"per_second": {"720p": 0.07104}, "modes": ["text-to-video", "image-to-video"]}}}}


class VideoInputPricesTest(unittest.TestCase):
    def priced(self, item, expected, basis="catalog"):
        self.assertEqual(item["basis"], basis, item)
        self.assertAlmostEqual(item["usd"], expected, 9)
        self.assertFalse(item["exact"])

    def test_edit_and_motion_follow_the_source_but_extension_bills_the_new_output(self):
        clip = {"video": 12}
        self.priced(quote(WAN, clip, {"mode": "edit"}, resolution="480p"), 1.3056)
        self.priced(quote(WAN, clip, {"mode": "motion-control"}, resolution="480p"), 1.344)
        self.priced(quote(WAN, dict(clip, refvideo1=4), {"mode": "extend"}), 2.044)
        self.priced(quote(WAN, {"video": 8.2}, {"mode": "extend"}), 1.3888, "guess")
        for video in (None, 1, 45.1):
            self.assertIsNone(quote(WAN, {"video": video}, {"mode": "edit"})["usd"])
        self.assertIsNone(quote(WAN, {"video": 43, "refvideo1": 4}, {"mode": "extend"})["usd"])
        self.assertIsNone(quote(WAN, clip, {"mode": "motion-control"}, resolution="1080p")["usd"])

    def test_active_references_replace_saved_lists_and_respect_numeric_order_and_limit(self):
        opts = {"mode": "reference-to-video", "reference_videos": ["https://example.invalid/saved.mp4"]}
        self.priced(quote(WAN, {"refvideo3": 31, "refvideo1": 4, "refvideo2": 7}, opts), 1.624)
        self.priced(quote(WAN, {"refvideo1": 4.5, "refvideo2": 6.5}, opts), 1.624, "guess")
        self.assertIsNone(quote(WAN, {}, opts)["usd"])
        self.assertIsNone(quote(WAN, {"refvideo1": 4, "refvideo2": None}, opts)["usd"])

    def test_kling_4_counts_combined_input_seconds_and_only_bills_new_seconds_on_extension(self):
        row, edit = catalog("kling-4.0"), {"mode": "video-edit"}
        self.priced(quote(row, {"video": 12}, edit), 1.7578)
        self.priced(quote(row, {"video": 12}, edit, duration="auto"), 2.4816, "guess")
        self.priced(quote(row, {"refvideo1": 6.1, "refvideo2": 4.2}), 1.6544)
        self.priced(quote(row, {"refvideo1": 25, "refvideo2": 12}), 3.619)
        self.priced(quote(row, {"video": None}, {"mode": "video-extend"}), 0.8635)
        del row["pricing"]["video_input_per_counted_second_by_resolution"]["720p"]
        self.assertIsNone(quote(row, {"video": 10}, edit)["usd"])

    def test_kling_selects_source_or_output_and_honors_edit_limits_and_requested_floor(self):
        o3 = {"id": "kling-o3-4k", "supported_parameters": {"parameters": PARAMS}, "pricing": {
            "generated_per_second": 0.42, "source_video_per_second": 0.462,
            "video_edit_billing": "verified source-video seconds, rounded up and clamped to 3-16",
            "video_reference_billing": "generated seconds, clamped to 3-15"}}
        for video, usd in ((0.3, 1.386), (11.1, 5.544), (25, 7.392)):
            self.priced(quote(o3, {"video": video}), usd)
        self.priced(quote(o3, {"video": None}, {"source_video_mode": "video-reference"}), 2.31)
        self.assertIsNone(quote(o3, {"video": 12}, {"source_video_mode": ["video-edit"]})["usd"])
        o1 = catalog("kling-video-o1")
        self.priced(quote(o1, {"video": 11.1}), 1.68, "guess")
        self.priced(quote(o1, {"video": 5.1}, {"mode": "video-edit"}), 1.008)
        self.priced(quote(o1, {"video": 3}, {"mode": "video-edit"}, duration="10"), 1.68)
        self.priced(quote(o1, {"video": 11.1}, {"mode": "reference-to-video"}), 0.84)

    def test_wan_prime_enforces_input_and_combined_limits(self):
        row, opts = catalog("alibaba/wan-3.0-prime"), {"mode": "reference-to-video"}
        self.priced(quote(row, {"video": 9.1}, opts), 2.25)
        self.assertIsNone(quote(row, {"video": 15.1}, opts)["usd"])
        self.assertIsNone(quote(row, {"video": 13.1}, opts, duration="17")["usd"])

    def test_pixverse_direct_generation_uses_the_provider_rate_only_for_text_or_one_starting_image(self):
        row, fal = pixverse(), {"provider": "fal"}
        for inputs in ({}, {"image": None}):
            self.priced(quote(row, inputs), 0.4)
            self.priced(quote(row, inputs, {"provider": "auto"}), 0.4)
            self.priced(quote(row, inputs, fal), 0.3552)
            self.assertIsNone(quote(row, inputs, fal, strict=True)["usd"])  # Strict mode excludes free-form settings.
            mode = "image-to-video" if "image" in inputs else "text-to-video"
            self.priced(quote(row, inputs, dict(fal, mode=mode), duration="3"), 0.21312)
        for inputs in ({"ref1": None}, {"refaudio1": 4}, {"refvideo1": 5}, {"video": 10},
                       {"image": None, "endframe": None}):
            self.assertIsNone(quote(row, inputs, fal)["usd"])
        url = "https://example.invalid/pic.png"
        self.assertAlmostEqual(quote(row, {"image": None}, dict(fal, imageUrl=url))["usd"], 0.3552)
        self.assertAlmostEqual(quote(row, {}, dict(fal, imageUrl=url))["usd"], 0.3552)
        self.assertIsNone(quote(row, {}, dict(fal, imageUrl=url, image_url=url))["usd"])
        self.assertIsNone(quote(row, {}, dict(fal, last_image=url))["usd"])
        self.priced(quote(row, {}, {"provider": " FAL ", "mode": " Text-to-Video ", "task": " Generate "}), 0.3552)
        self.assertIsNone(quote(row, {}, {"provider": ["fal"]})["usd"])
        self.assertIsNone(quote(row, {}, dict(fal, task="edit"))["usd"])
        self.assertIsNone(quote(row, {}, dict(fal, mode="reference-to-video"))["usd"])
        self.assertIsNone(quote(row, {}, dict(fal, referenceImages=["https://example.invalid/image.png"]))["usd"])
        row["pricing"]["providers"]["fal"]["modes"] = ["text-to-video"]
        self.assertIsNone(quote(row, {"image": None}, fal)["usd"])
        del row["pricing"]["providers"]["fal"]["per_second"]["720p"]
        self.assertIsNone(quote(row, {}, fal)["usd"])

    def test_pixverse_direct_estimates_use_the_actual_prompt_and_inputs(self):
        row, fal, limit = pixverse(), {"provider": "fal"}, "🎥" * 512
        self.priced(quote(row, {}, fal, prompt="  " + limit + "  "), 0.3552)
        self.assertIsNone(quote(row, {}, fal, prompt=limit + "!")["usd"])
        self.priced(quote(row, {}, {"provider": "auto"}, prompt="x" * 3000), 0.40)
        self.assertIsNone(quote(row, {}, dict(fal, reference_images="[]"))["usd"])
        self.assertIsNone(quote(row, {"image": None, "middle1": None}, fal)["usd"])
        self.assertIsNone(quote(row, {"presenter_image": None}, fal)["usd"])

    def test_pixverse_known_wires_replace_saved_values_before_the_quote(self):
        row, long = pixverse(), "é" * 1024 + "!"
        row["supported_parameters"]["parameters"]["provider"] = {"type": "string", "enum": ["auto", "fal"]}

        def wired(wires, prompt="Move", provider="fal", strict=False):
            nodes = [{"id": "v", "type": "tvideo", "fields": {"model": row["id"], "prompt": prompt,
                      "modelOpts": {"provider": provider}, "duration": "5", "resolution": "720p"}}]
            links = []
            for port, value in wires.items():
                nodes.append({"id": port, "type": "llm" if value is None else "text", "fields": {"text": value}})
                links.append({"from": {"node": port, "port": "text"}, "to": {"node": "v", "port": port}})
            return estimate_graph_cost({"nodes": nodes, "links": links}, {"video": [row]}, strict=strict).items[0]

        self.assertIsNone(wired({"prompt": long})["usd"])
        for replacement in ("Move", None):
            self.priced(wired({"prompt": replacement}, prompt=long), 0.3552)
        direct = {"modelOpts": '{"provider":"fal"}'}
        self.priced(wired(direct, provider="auto"), 0.3552, "guess")
        self.assertIsNone(wired(direct, provider="auto", prompt=long)["usd"])
        self.assertIsNone(wired(direct, provider="auto", strict=True)["usd"])
        for provider, other, usd in (("fal", "auto", 0.3552), ("auto", "fal", 0.40)):
            choices = {"modelOpts": json.dumps({"provider": other}), "modelOpts.provider": provider}
            self.priced(wired(choices, provider=other), usd, "guess")
        self.priced(wired({"modelOpts": "{}"}), 0.40, "guess")
        self.priced(wired({"modelOpts": "  "}), 0.40, "guess")
        self.priced(wired({"modelOpts": None}), 0.3552, "guess")

    def test_pixverse_sums_reference_lengths_before_rounding_and_keeps_the_single_frame_route_separate(self):
        row = pixverse()
        opts = {"mode": "reference-to-video"}
        self.priced(quote(row, {"video": 10}, opts), 1.2)
        self.priced(quote(row, {"refvideo1": 2.1, "refvideo2": 4.2}, opts), 0.96)
        self.priced(quote(row, {"video": 30}, opts, duration=60), 7.2)
        self.assertIsNone(quote(row, {"video": 30.1}, opts)["usd"])
        self.assertIsNone(quote(row, {"video": 10}, dict(opts, provider="fal"))["usd"])
        self.assertIsNone(quote(row, {}, dict(opts, videoUrl="https://example.invalid/clip.mp4"))["usd"])

    def test_checking_the_requested_avatar_length_does_not_add_a_source_clip(self):
        row = pixverse()
        for length in ("5", 5):
            for voice, usd, basis in ((6, .48, "catalog"), (5, .40, "catalog"), (3, .40, "guess")):
                fields = {"model": row["id"], "duration": length, "resolution": "720p", "prompt": "Sing"}
                nodes = [{"id": "v", "type": "lipsync", "fields": fields},
                         {"id": "sound", "type": "aupload", "fields": {"duration": voice}},
                         {"id": "face", "type": "upload", "fields": {}}]
                links = [{"from": {"node": source, "port": port}, "to": {"node": "v", "port": port}}
                         for source, port in (("sound", "audio"), ("face", "image"))]
                with self.subTest(length=length, voice=voice):
                    item = estimate_graph_cost({"nodes": nodes, "links": links}, {"video": [row]}).items[0]
                    self.priced(item, usd, basis)

    def test_extension_quotes_are_guesses_only_for_minimum_only_rows(self):
        for model_id, minimum, usd in (("minimax/h3-max/extend-video", 0.25, 0.4),
                                       ("minimax/h3-max-turbo/extend-video", 0.025, 0.2)):
            row = {"id": model_id, "pricing": {"minimum": minimum}, "supported_parameters": {"parameters": PARAMS}}
            clip = {"video": 8.1}
            self.priced(quote(row, clip, resolution="768p"), usd, "guess")
            self.assertIsNone(quote(row, clip, resolution="768p", strict=True)["usd"])
            row["pricing"]["per_second_by_resolution"] = {"768p": 0.12}
            self.priced(quote(row, clip, resolution="768p"), 0.60)
