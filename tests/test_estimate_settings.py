"""The estimate follows the settings that only some models take, as the run sends them.

Twin of the price tests in nanoodle-js tests/model-settings.test.mjs, with those of
meshy-t3-estimate.test.mjs and of the size that LTX Reframe does not offer. What goes
out is checked by the kit (provider/image-settings and jobs/video-settings). No request
is sent.
"""

import copy
import unittest

from nanoodle import estimate_graph_cost


def _select(default, *values):
    return {"type": "select", "default": default, "options": [{"value": v} for v in values]}


# Public catalog rows, trimmed.
UPSCALE = {
    "id": "pruna-ai/p-video/upscale",
    "pricing": {"per_second_by_resolution": {"720p": 0.01, "1080p": 0.02}, "default_resolution": "1080p", "default_fps": 24,
                "frame_limits_by_resolution": {"720p": 2400, "1080p": 1200}, "supported_fps": [24, 30, 60],
                "high_fps_multiplier": 2, "billing": "rate × ceil(min(measured source seconds, (frame limit − 2) / fps)); "
                                                     "60 FPS doubles the rate; Turbo has no surcharge"},
    "supported_parameters": {"parameters": {"resolution": _select("1080p", "720p", "1080p"),
                                            "fps": _select(24, "24", "30", "60")}}}
SOUND = {
    "id": "mirelo-ai/sfx2.0",
    "pricing": {"per_second": 0.0165, "multiplier_parameter": "num_samples", "multiplier_default": 2,
                "multiplier_min": 1, "multiplier_max": 4},
    "supported_parameters": {"parameters": {"duration": {"type": "number", "min": 1, "max": 10, "step": 0.1, "default": 10},
                                            "num_samples": {"type": "integer", "min": 1, "max": 4, "default": 2}}}}
MESHY = {
    "id": "meshy/t3-preview",
    "pricing": {
        "currency": "USD", "per_run": 0.80, "default_variant": "textured-2k-4k:static",
        "per_run_by_variant": {
            "geometry:static": 0.40, "geometry:rigged": 0.60, "geometry:animated": 0.72,
            "textured-2k-4k:static": 0.80, "textured-2k-4k:rigged": 1, "textured-2k-4k:animated": 1.12,
            "textured-8k:static": 1, "textured-8k:rigged": 1.20, "textured-8k:animated": 1.32}},
    "supported_parameters": {"defaults": {"should_texture": True, "texture_resolution": "2k",
                                          "enable_rigging": False, "enable_animation": False}}}


def line(node, kind, row, strict=True, source=None, port=None, wired=None):
    """The price line of a step, whose ``port`` a source step feeds."""
    ntype, fields = node
    nodes = [{"id": "n", "type": ntype, "fields": dict({"model": row["id"], "prompt": "x"}, **fields)},
             {"id": "t", "type": "text", "fields": {"text": "4"}}]
    links = []
    if source:
        nodes.append({"id": "s", "type": source[0], "fields": source[1]})
        links.append({"from": {"node": "s", "port": port}, "to": {"node": "n", "port": port}})
    if wired:
        links.append({"from": {"node": "t", "port": "text"}, "to": {"node": "n", "port": wired}})
    items = estimate_graph_cost({"nodes": nodes, "links": links}, {kind: [row]}, strict=strict).items
    return next(i for i in items if i["node_id"] == "n")


class EstimateSettingsTest(unittest.TestCase):
    def near(self, item, usd, msg=None):
        """A certain price, or one of normal mode."""
        self.assertIsNotNone(item["usd"], msg)
        self.assertAlmostEqual(item["usd"], usd, 9, msg)

    def unpriced(self, item, msg=None):
        self.assertIsNone(item["usd"], msg)

    def edit(self, row, strict=True, wired=None, **fields):
        return line(("vedit", fields), "video", row, strict, ("vupload", {"duration": 5}), "video", wired)

    def test_source_edit_uses_only_the_selected_tier_and_requires_a_clip(self):
        row = {"id": "pruna-ai/p-video/edit",
               "supported_parameters": {"parameters": {"draft": {"type": "boolean", "default": False}}},
               "pricing": {"minimum_billable_duration": 1, "maximum_billable_duration": 15,
                           "draft_per_second": 0.025, "full_per_second": 0.045}}
        self.near(self.edit(row, duration=3), 0.225)
        self.near(self.edit(row, strict=False, duration=3, modelOpts={"draft": True}), 0.125)
        self.unpriced(line(("vedit", {"duration": 3}), "video", row, strict=False))
        del row["pricing"]["draft_per_second"]
        self.unpriced(self.edit(row, strict=False, duration=3, modelOpts={"draft": True}))
        self.near(self.edit(row, duration=3), 0.225)

    def test_flux_video_upscale_prices_the_highest_tier_in_its_mode_as_a_guess(self):
        rates = {"precise": {"1080p": 0.084, "2k": 0.15, "4k": 0.33},
                 "creative": {"1080p": 0.12, "2k": 0.21, "4k": 0.474}}
        row = {"id": "black-forest-labs/flux-3/video-upscale",
               "supported_parameters": {"parameters": {"creativity": _select("1", "0", "1")}},
               "pricing": {"minimum_billable_duration": 1, "maximum_billable_duration": 20,
                           "per_second_by_mode_and_resolution": rates}}
        self.unpriced(self.edit(row))
        self.near(self.edit(row, strict=False, resolution="1080p", duration=3), 2.37)
        self.near(self.edit(row, strict=False, modelOpts={"creativity": "0"}), 1.65)
        del rates["creative"]["4k"]
        self.unpriced(self.edit(row, strict=False))

    def test_openjutsu_cannot_count_an_ambiguous_or_malformed_image_list(self):
        row = {"id": "openjutsu", "supported_parameters": {"parameters": {"images": {"type": "array"}}},
               "pricing": {"minimum_billable_duration": 3, "maximum_billable_duration": 15, "per_image": 0.01,
                           "default_resolution": "768p", "per_second_by_resolution": {"768p": 0.1},
                           "character_images": {"min": 1, "max": 4}}}
        image = "https://example.invalid/face.png"
        for options in ({"images": [image, {}]}, {"images": [image], "imageUrl": image}, {"images": [image] * 5}):
            self.unpriced(self.edit(row, strict=False, modelOpts=options))

    def test_ltx_uses_the_selected_modes_own_timing_and_size(self):
        terms = {"unit": "input_video_second"}
        output = {"1080p": 0.08}
        modes = {
            "upscale": dict(terms, per_second_by_output_resolution=output),
            "reframe": dict(terms, maximum_seconds=60, per_second_by_output_resolution={"1080p": 0.2}),
            "hdr": dict(terms, per_second_by_input_pixel_count={"up_to_2073600": 0.2, "up_to_3686400": 0.4, "up_to_8294400": 0.8}),
            "alpha-gen": dict(terms, per_second_by_input_short_side={"up_to_1080": 0.1, "up_to_1440": 0.25, "up_to_2160": 1}),
            "compositing": dict(terms, minimum_billable_seconds=1, maximum_seconds=20, per_second_by_input_short_side={
                "up_to_720": 0.2, "up_to_1080": 0.4, "up_to_1440": 0.8, "up_to_2176": 1.6}),
            "layout-to-render": {"unit": "output_video_second", "minimum_billable_seconds": 1,
                                 "per_second_by_output_short_side": {"up_to_720": 0.15, "up_to_1080": 0.2, "up_to_1920": 0.3}},
        }
        params = {"mode": _select("upscale", *modes), "resolution": _select("1080p", "1080p"), "reference_image_url": {}}
        row = {"id": "lightricks/ltx-2.5/upscale", "pricing": dict(terms, modes=modes, per_second_by_output_resolution=output),
               "supported_parameters": {"parameters": params}}
        shot = {"id": "lightricks/ltx-2.5/shot-edit", "supported_parameters": {"parameters": {"keyframes": {"type": "array"}}},
                "pricing": dict(terms, minimum_billable_seconds=1, per_second_by_input_short_side={"up_to_720": 0.12, "up_to_1080": 0.17})}

        def quote(mode, width=None, height=None, seconds=3.1, strict=False):
            model = shot if mode == "shot-edit" else row
            still = {"time": 0, "image_url": "https://example.invalid/look.png"}
            options = {"keyframes": [still]} if model is shot else {"mode": mode}
            fields = {"duration": 999, "resolution": "1080p", "modelOpts": options}
            source = ("vupload", {"duration": seconds, "width": width, "height": height})
            return line(("vedit", fields), "video", model, strict, source, "video")

        for mode, usd in (("upscale", 0.248), ("reframe", 0.62), ("hdr", 1.24), ("alpha-gen", 0.775), ("compositing", 3.2)):
            item = quote(mode, 1440, 2560)
            self.near(item, usd, mode)
            self.assertEqual(item["basis"], "catalog")
        self.near(quote("compositing", 4096, 720), 0.8)
        shot_item = quote("shot-edit", 720, 1280)
        self.near(shot_item, 0.48)
        self.assertEqual(shot_item["basis"], "catalog")
        for mode, usd in (("shot-edit", 0.68), ("layout-to-render", 1.2), ("compositing", 6.4)):
            w = 1280 if mode == "layout-to-render" else None
            item = quote(mode, w, 720)
            self.near(item, usd)
            self.assertEqual(item["basis"], "guess")
            self.unpriced(quote(mode, w, 720, strict=True))
        for invalid in (quote("bad"), quote("reframe", seconds=60.01), quote("compositing", seconds=20.01),
                        quote("hdr", 3841, 2160), quote("shot-edit", 1921, 720), quote("alpha-gen", seconds=None)):
            self.unpriced(invalid)

    def test_a_frame_rate_that_doubles_the_rate_doubles_the_price(self):
        for fields, usd in (({"fps": "60"}, 0.20), ({"fps": 60}, 0.20), ({"fps": "30"}, 0.10), ({}, 0.10),
                            ({"fps": "50"}, 0.10),                                      # not offered, so 24 goes out
                            ({"fps": "30", "modelOpts": {"fps": "60"}}, 0.10),          # the step wins
                            ({"modelOpts": {"fps": "60"}}, 0.20)):                      # a blank frame rate leaves the copy
            self.near(self.edit(UPSCALE, strict="modelOpts" not in fields, resolution="1080p", **fields), usd, fields)

    def test_every_sample_is_billed(self):
        sample = self.edit(SOUND, duration="5.5", num_samples="1")
        self.assertEqual(sample["basis"], "catalog")
        for asked, count in (("4", 4), (3, 3), ("9", 4), ("", 2), (None, 2), ("many", 2)):
            self.near(self.edit(SOUND, duration="5.5", num_samples=asked), sample["usd"] * count, asked)

    def test_a_wire_into_a_setting_that_changes_the_price_leaves_the_step_unpriced(self):
        self.assertEqual(self.edit(SOUND, duration="5.5")["basis"], "catalog")
        for wired in ("num_samples", "fps"):
            self.unpriced(self.edit(SOUND, wired=wired, duration="5.5"), wired)

    def test_a_picture_is_priced_at_the_size_that_goes_out(self):
        row = {"id": "m", "supported_parameters": {"resolutions": ["1k", "2k"]},
               "pricing": {"per_image": {"1k": 0.02, "2k": 0.06}}}
        for size, usd in (("2k", 0.06), ("1k", 0.02), ("", 0.02), (None, 0.02), ("1536x1024", 0.02)):
            self.near(line(("image", {"size": size}), "image", row), usd, size)
        # Without a list the size goes out as saved, and the price of one that has none is not known.
        self.unpriced(line(("image", {"size": "1536x1024"}), "image", dict(row, supported_parameters={})))

    def test_a_size_that_follows_the_source_video_is_no_known_price(self):
        row = {"id": "x/ltx",
               "supported_parameters": {"parameters": {"duration": {"default": "5"}, "resolution": _select("720p", "auto", "720p")}},
               "pricing": {"per_megapixel": 0.002, "megapixels_by_resolution": {"auto": 1, "720p": 0.9, "4k+": 8},
                           "default_resolution": "720p", "default_duration": 5, "default_frames_per_second": 24}}

        def item(ntype, resolution, strict=True):
            return line((ntype, {"resolution": resolution}), "video", row, strict)
        self.near(item("vedit", "auto", strict=False), 0.002 * 121 * 8, "the most that the source can cost")
        self.unpriced(item("vedit", "auto"))
        self.near(item("vedit", "720p"), 0.002 * 109, "a chosen size is known")
        self.near(item("tvideo", "auto"), 0.002 * 121, "without a source, auto has its own price")

    def test_a_size_that_an_edit_billed_by_source_seconds_does_not_offer(self):
        row = {"id": "lightricks/ltx-2-pro/reframe",
               "supported_parameters": {"parameters": {"resolution": _select("1080p", "720p", "1080p")}},
               "pricing": {"unit": "input_video_second", "per_second_by_output_resolution": {"720p": 0.1, "1080p": 0.2},
                           "default_resolution": "1080p", "maximum_seconds": 60}}
        self.near(self.edit(row, resolution="4k"), 1)
        # In modelOpts it goes out as written.
        self.unpriced(self.edit(row, strict=False, modelOpts={"resolution": "4k"}))

    def test_a_step_billed_by_its_clip_or_its_voice_has_no_known_price_until_that_length_is_known(self):
        plain = {"per_second_by_resolution": {"480p": 0.1}, "default_resolution": "480p", "default_duration": 5}
        length = {"duration": _select("5", "5", "10")}

        def edit(seconds, parameters=None, pricing=plain, strict=True):
            row = {"id": "m", "supported_parameters": {"parameters": parameters or {}}, "pricing": pricing}
            return line(("vedit", {}), "video", row, strict, ("vupload", {"duration": seconds}), "video")

        def avatar(seconds, parameters=None, strict=True, source=None):
            row = {"id": "m", "supported_parameters": {"parameters": parameters or {}}, "pricing": plain}
            return line(("lipsync", {}), "video", row, strict, source or ("aupload", {"duration": seconds}), "audio")
        # Nothing says how long the clip is: the default in the list is priced, as a guess.
        guess = edit(None, strict=False)
        self.near(guess, 0.5)
        self.assertEqual(guess["basis"], "guess")
        self.unpriced(edit(None))
        self.near(edit(12), 1.2, "a clip of a known length")
        self.near(edit(None, length), 0.5, "a length that the run sends")
        self.near(edit(None, pricing={"per_video": 0.3}), 0.3, "one price for any length")

        self.near(avatar(20), 2)
        self.unpriced(avatar(None))
        self.unpriced(avatar(None, length), "an avatar follows the voice, whatever length it is sent")
        # Where a length goes out beside the voice, a voice that is shorter does not make it cheaper.
        self.near(avatar(2, length, strict=False), 0.5)
        self.unpriced(avatar(2, length))
        self.near(avatar(20, length), 2)
        # The words of a voice say about how long it is.
        speech = ("tts", {"prompt": "one two three four five six seven"})
        self.near(avatar(None, strict=False, source=speech), 0.3)
        self.unpriced(avatar(None, source=speech))

    def test_a_source_formula_uses_javascript_whitespace_and_a_text_job_name(self):
        edit = {"billing": "max(4,\ufeffceil(source))", "per_second_by_resolution": {"720p": 0.19}}
        row = {"id": "m", "pricing": {"video_edit": edit}, "supported_parameters": {"parameters": {
            "duration": _select("10", "10"), "resolution": _select("720p", "720p")}}}
        self.near(self.edit(row), 0.95, "five seconds of source despite ten requested")
        for opts in ({"mode": ["video-edit"]}, {"task": ["edit"]}):
            self.assertEqual(self.edit(row, strict=False, modelOpts=opts)["basis"], "guess", opts)
        edit["billing"] = "max(4,\x85ceil(source))"
        self.unpriced(self.edit(row), "U+0085 is not whitespace in a JavaScript formula")

    def test_a_reference_job_needs_one_unambiguous_video(self):
        rule = {"billing": "output+max(ceil(2*output/3), ceil(sum(max(2, clip))))",
                "max_reference_seconds": 30, "per_second_by_resolution": {"720p": 0.23}}
        row = {"id": "m", "pricing": {"with_video_reference": rule, "min_duration": 4, "max_duration": 30},
               "supported_parameters": {"parameters": {"duration": _select("5", "5"),
                                                       "resolution": _select("720p", "720p", "1080p")}}}

        def price(extra=None, wired=None, resolution="720p"):
            opts = {"mode": "reference-to-video", **(extra or {})}
            return self.edit(row, strict=False, wired=wired, modelOpts=opts, resolution=resolution)

        for port in ("refvideo", "refvideo2", "video"):
            self.unpriced(price(wired=port), port)
        for key in ("reference_videos", "reference_video_urls", "referenceVideos"):
            for value in (["x"], {"toString": "[]"}, 0, False, "more"):
                self.unpriced(price({key: value}), (key, value))
            for value in (None, [], " ", "[ ]"):
                self.near(price({key: value}), 2.30, (key, value))
        self.unpriced(price(resolution="1080p"))
        self.near(price({"videoUrl": "https://example.invalid/stale.mp4"}), 2.30)

    def test_input_plus_output_bills_measured_seconds_and_keeps_fractional_quotes_uncertain(self):
        pricing = {"video_edit_billing": "input plus output seconds", "video_edit_per_second_by_resolution": {"720p": 0.22},
                   "per_second_by_resolution": {"720p": 0.36, "1080p": 0.90}}
        row = {"id": "m", "pricing": pricing, "supported_parameters": {"parameters": {
            "duration": _select("5", "5", "10"), "resolution": _select("720p", "720p", "1080p")}}}

        def price(seconds, strict=False, resolution="720p", **opts):
            step = ("vedit", {"duration": "5", "resolution": resolution, "modelOpts": opts})
            return line(step, "video", row, strict, ("vupload", {"duration": seconds}), "video")

        self.near(price(10, strict=True), 3.30)
        self.near(price(5.1), 2.222)
        self.assertEqual(price(5.1)["basis"], "guess")
        self.unpriced(price(5.1, strict=True))
        self.unpriced(price(10, resolution="1080p"))
        self.unpriced(price("5 seconds"))
        for task in (False, 0, ["edit"]):
            self.unpriced(price(10, task=task), task)
        row["supported_parameters"]["parameters"]["duration"] = {"type": "number"}
        self.unpriced(line(("vedit", {"duration": "5 seconds"}), "video", row, False, ("vupload", {"duration": 10}), "video"))
        del pricing["video_edit_per_second_by_resolution"]
        self.unpriced(price(10))

    def test_a_measured_input_needs_a_known_source_for_strict_pricing(self):
        row = {"id": "m", "supported_parameters": {"parameters": {}}, "pricing": {
            "unit": "USD/input_video_second", "default_resolution": "source",
            "per_second_by_resolution": {"source": 0.01}, "minimum_billable_duration": 3, "maximum_billable_duration": 120}}
        step = ("vedit", {"duration": "25", "resolution": "720p", "inputVideoSeconds": 25})

        def price(source, seconds, strict=True):
            return line(step, "video", row, strict, (source, {"duration": seconds}), "video")

        self.near(price("vupload", 9.1), 0.10)
        self.unpriced(price("vupload", "9.1 seconds", strict=False))
        self.near(price("particles", 9.1, strict=False), 0.10)
        self.unpriced(price("particles", 9.1))

    def test_aleph_prorates_exact_source_seconds_within_the_listed_limits(self):
        pricing = {"unit": "USD/source_video_second", "price_per_second": 0.37, "price_per_5_seconds": 1.85,
                   "minimum_billable_duration": 2, "maximum_billable_duration": 30, "minimum": 0.74, "maximum": 11.1}
        row = {"id": "runwayml/aleph-2", "pricing": pricing, "supported_parameters": {"parameters": {
            "video": {"type": "string", "required": True}}}}
        step = ("vedit", {"duration": 29, "inputVideoSeconds": 24})

        def price(seconds, strict=True, source="vupload"):
            return line(step, "video", row, strict, (source, {"duration": seconds}), "video")

        for seconds, cost in ((2, 0.74), ("2.1", 0.777), (5.25, 1.9425), (30, 11.1)):
            self.near(price(seconds), cost)
        for seconds in (None, 0, 1.99, 30.01, "5 seconds", True):
            self.unpriced(price(seconds, strict=False), seconds)
        self.unpriced(line(step, "video", row, False))
        self.unpriced(line(("tvideo", {"duration": 8}), "video", row, False))
        self.near(price(5, False, "particles"), 1.85)
        self.unpriced(price(5, True, "particles"))
        for key, bad in (("price_per_second", 0), ("price_per_5_seconds", 1.86), ("minimum", 0.71),
                         ("maximum", 13), ("minimum_billable_duration", None)):
            row["pricing"] = {**pricing, key: bad}
            self.unpriced(price(5, False), key)
        # Another listing can set its own limits and rate without stating equivalent prices.
        row["pricing"] = {"unit": "USD/source_video_second", "price_per_second": 0.25,
                          "minimum_billable_duration": 3, "maximum_billable_duration": 14}
        self.near(price(12.5), 3.125)
        self.unpriced(price(2, False))
        self.unpriced(price(14.01, False))

    def test_an_edit_by_variant_uses_the_listed_default_and_only_its_own_rates(self):
        row = {"id": "m", "supported_parameters": {"parameters": {
            "variant": _select("turbo", "standard", "turbo"), "duration": _select("5", "5", "6"),
            "resolution": _select("720p", "720p", "1080p")}}, "pricing": {
            "billing": "rate x (source-video seconds + output seconds), rounded up; standard bills the source for at least 2 s",
            "standard_per_second_by_resolution": {"720p": 0.075, "1080p": 0.1875},
            "turbo_per_second_by_resolution": {"720p": 0.095}}}
        self.near(self.edit(row, duration="30"), 0.95, "the run sends five seconds at the default turbo rate")
        self.unpriced(self.edit(row, resolution="1080p", strict=False))
        self.unpriced(self.edit(row, modelOpts={"variant": ["turbo"]}, strict=False))

    def test_the_clip_of_a_video_edit_is_billed_as_the_reference_it_is(self):
        parameters = {"duration": _select("5", "5"), "resolution": _select("720p", "720p")}

        def item(ntype, pricing, strict=True, **more):
            row = dict(more, id="m", supported_parameters={"parameters": parameters},
                       pricing=dict({"default_duration": 5, "default_resolution": "720p"}, **pricing))
            return line((ntype, {}), "video", row, strict)
        # SkyReels V4: the rates with a reference video are higher. They are certain because the entry says what is billed.
        tiers = {"standard_per_second_by_resolution": {"720p": 0.14}, "fast_per_second_by_resolution": {"720p": 0.11},
                 "standard_reference_video_per_second_by_resolution": {"720p": 0.25},
                 "fast_reference_video_per_second_by_resolution": {"720p": 0.2}, "default_mode": "std",
                 "billing": "rate x output seconds; mode=fast uses the fast rates"}
        self.near(item("tvideo", tiers), 0.7)
        self.near(item("vedit", tiers), 1.25)
        # PixVerse V6 bills the reference by a length of its own.
        audio = {"without_audio_per_second_by_resolution": {"720p": 0.045},
                 "reference_video_without_audio_per_second_by_resolution": {"720p": 0.09},
                 "reference_video_minimum_billable_duration": 5}
        self.near(item("tvideo", audio), 0.225)
        self.near(item("vedit", audio, strict=False), 0.45)
        self.unpriced(item("vedit", audio))
        # MiniMax H3 Max bills a mode of its own, and what references add in tokens is not known.
        mode = {"per_second_by_resolution": {"720p": 0.04}, "reference_mode": {
            "per_second": {"720p": 0.08}, "included_reference_tokens": 4096, "per_1000_extra_reference_tokens": 0.016}}
        self.near(item("tvideo", mode), 0.2)
        self.near(item("vedit", mode, strict=False), 0.4)
        self.unpriced(item("vedit", mode))
        # Flux 3.1 says it in a note, and a model that lists no clip among its inputs has no price for one.
        note = {"per_second_by_resolution": {"720p": 0.13},
                "notes": "Per second of generated video; video-edit bills per rounded-up second of input video."}
        self.near(item("tvideo", note), 0.65)
        self.unpriced(item("vedit", note))
        plain = {"per_second_by_resolution": {"720p": 0.13}}
        self.near(item("vedit", plain), 0.65)
        self.unpriced(item("vedit", plain, architecture={"input_modalities": ["text", "image"]}))

    def test_flux_3_bills_an_extension_at_its_own_rate(self):
        row = {"id": "flux-3", "supported_parameters": {"parameters": {
                   "duration": _select("5", "5", "6"), "resolution": _select("720p", "720p", "1080p"),
                   "quality": _select("full", "full", "draft")}},
               "pricing": {"full_per_second_by_mode_and_resolution": {"standard": {"720p": 0.17, "1080p": 0.29},
                                                                      "extend": {"720p": 0.41, "1080p": 0.53}},
                           "draft_per_second_by_mode": {"standard": 0.06, "extend": 0.12}, "enhance_per_second": 0.29,
                           "default_duration": 5, "default_resolution": "720p"}}
        longer = {"duration": "6", "resolution": "1080p"}
        for step, usd in ((("tvideo", {}), 0.85), (("ivideo", longer), 1.74)):
            self.near(line(step, "video", row), usd, step)
        for ntype, opts, usd in (("tvideo", {"quality": "draft"}, 0.3), ("tvideo", {"quality": "enhance"}, 1.45),
                                 ("ivideo", {"mode": "extend"}, 2.05), ("ivideo", {"task": "extend"}, 0.85)):
            self.near(line((ntype, {"modelOpts": opts}), "video", row, strict=False), usd, opts)
        # Nobody says whether the seconds of the clip are billed too.
        for fields, usd in (({"duration": "6"}, 2.46), (longer, 3.18), ({"modelOpts": {"quality": "draft"}}, 0.6)):
            self.near(line(("vedit", fields), "video", row, strict=False), usd, fields)
            self.unpriced(line(("vedit", fields), "video", row))
        # An avatar makes a new clip. Nothing in it is extended.
        self.near(line(("lipsync", {}), "video", row, strict=False), 0.85)

    def test_a_step_is_priced_by_the_job_it_asks_for(self):
        row = {"id": "ltx-2.3-quality", "supported_parameters": {"parameters": {
                   "mode": _select("image-to-video", "image-to-video", "hdr"), "duration": _select("5", "5")}},
               "pricing": {"per_megapixel": 0.0024, "hdr_or_lora_per_megapixel": 0.0027,
                           "megapixels_by_resolution": {"720p": 0.9216}, "default_resolution": "720p",
                           "default_frames_per_second": 24}}
        hdr = {"modelOpts": {"mode": "hdr"}}        # 121 frames of 0.9216 megapixels
        self.near(line(("vedit", hdr), "video", row, strict=False), 0.0027 * 112)
        self.near(line(("ivideo", {}), "video", row, strict=False), 0.0024 * 112)

    def test_media_beside_a_measured_rate_can_cost_more(self):
        # The catalog gives only a minimum, and this package prices it from measured quotes for words alone.
        row = {"id": "grok-imagine-video-1.5-lite", "supported_parameters": {"parameters": {"duration": _select("6", "6")}},
               "pricing": {"minimum": 0.02, "note": "Output duration and resolution determine pricing. "
                                                    "Reference media may add charges."}}
        self.near(line(("tvideo", {}), "video", row), 0.18)
        self.near(line(("ivideo", {}), "video", row, strict=False), 0.18)
        self.unpriced(line(("ivideo", {}), "video", row))

    def test_a_lora_costs_only_where_the_model_takes_one(self):
        def item(**parameters):
            row = {"id": "minimax-h3", "supported_parameters": {"parameters": dict({"resolution": {}}, **parameters)},
                   "pricing": {"output_per_second": 0.1, "default_duration": 5,
                               "lora": {"text_or_image_per_second": {"480p": 0.3}}}}
            fields = {"resolution": "480p", "loras": [{"url": "https://files.example/a.safetensors"}]}
            return line(("tvideo", fields), "video", row, strict=False)
        self.near(item(), 0.5, "no lora_url parameter")
        self.near(item(lora_url_1={}), 1.5, "with one")

    def test_a_transcript_and_a_cleaned_recording_need_the_length_of_the_recording(self):
        for ntype in ("transcribe", "cleanvoice"):
            def item(pricing, seconds=None, strict=True):
                return line((ntype, {}), "audio", {"id": "m", "pricing": pricing}, strict,
                            ("aupload", {"duration": seconds}), "audio")
            # Ten minutes cost ten times what one minute costs, so one minute is no price to promise.
            guess = item({"per_minute": 0.01}, strict=False)
            self.near(guess, 0.01, ntype)
            self.assertEqual(guess["basis"], "guess", ntype)
            self.unpriced(item({"per_minute": 0.01}), ntype)
            self.near(item({"per_minute": 0.01}, 600), 0.1, ntype + ", ten minutes")
            self.near(item({"per_second": 0.002}, 45), 0.09, ntype + ", by the second")
            self.near(item({"per_generation": 0.07}), 0.07, ntype + ", one price for any length")


class MeshyT3Test(unittest.TestCase):
    BEETLE = {"topology": "quad", "target_polycount": 7500, "should_texture": True, "texture_model": "meshy-7",
              "texture_resolution": "4k", "enable_pbr": True, "target_formats": ["glb", "obj", "fbx"]}

    def estimate(self, opts=None, row=MESHY, strict=False):
        fields = {"model": row["id"], "modelOpts": opts}
        return estimate_graph_cost({"nodes": [{"id": "mesh", "type": "model3d", "fields": fields}], "links": []},
                                   {"model3d": [row]}, strict=strict)

    def test_textures_rigs_and_animations_are_priced_from_their_own_rows(self):
        self.assertEqual(self.estimate().usd, 0.80)
        self.assertEqual(self.estimate(self.BEETLE).usd, 0.80)
        for surface, prices in (({"should_texture": False}, (0.40, 0.60, 0.72)), ({"texture_resolution": "2k"}, (0.80, 1, 1.12)),
                                (self.BEETLE, (0.80, 1, 1.12)), ({"texture_resolution": "8k"}, (1, 1.20, 1.32))):
            for i, usd in enumerate(prices):
                r = self.estimate(dict(surface, enable_rigging=i > 0, enable_animation=i == 2))
                self.assertEqual((r.usd, r.items[0]["basis"], r.exact), (usd, "catalog", True), surface)
        changed = copy.deepcopy(MESHY)
        changed["pricing"]["per_run_by_variant"]["textured-2k-4k:static"] = 0.71
        self.assertEqual(self.estimate(self.BEETLE, changed).usd, 0.71)
        changed["supported_parameters"] = {"parameters": {
            "should_texture": {"default": True}, "texture_resolution": {"default": "8k"},
            "enable_rigging": {"default": False}, "enable_animation": {"default": False}}}
        self.assertEqual(self.estimate({}, changed).usd, 1)

    def test_unknown_variants_stay_at_the_dearest_and_strict_mode_prices_no_free_settings(self):
        for opts in ({"texture_resolution": "16k"}, {"enable_animation": True}, {"enable_rigging": "false"},
                     {"should_texture": None}, {"unknown": 10}, {"model": "other"}, {"image_url": "https://example.test"}):
            r = self.estimate(opts)
            self.assertEqual((r.usd, r.exact, r.items[0]["basis"]), (1.32, False, "guess"), opts)
        missing = copy.deepcopy(MESHY)
        del missing["pricing"]["per_run_by_variant"]["textured-2k-4k:static"]
        self.assertIs(self.estimate(self.BEETLE, missing).exact, False)
        del missing["pricing"]["per_run_by_variant"]
        self.assertIs(self.estimate(self.BEETLE, missing).exact, False)
        self.assertIs(self.estimate(self.BEETLE, dict(MESHY, id="meshy/other")).exact, False)
        self.assertEqual(self.estimate(self.BEETLE, strict=True).unpriced, 1)


if __name__ == "__main__":
    unittest.main()
