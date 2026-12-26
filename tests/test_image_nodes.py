"""Image-endpoint nodes: image / edit / inpaint — exact payloads, b64 mime
sniffing, multi-reference shapes, and the local media-size guards."""

import base64
import io
import unittest

from PIL import Image

from tests._util import MockedTest
from tests.harness import image_response

from nanoodle import NanoodleError, RunError
from nanoodle.media import make_data_url, parse_data_url



def png(color, size=(4, 3), mode="RGB"):
    out = io.BytesIO()
    Image.new(mode, size, color).save(out, "PNG")
    return make_data_url(out.getvalue(), "image/png")


SOURCE, MASK = png("red"), png("white")
BIG_DATA_URL = "data:image/png;base64," + "A" * (4_700_000)   # > 4.4MB inline cap


class ImageNodeTest(MockedTest):
    def test_variations_seed_and_jpeg_sniff(self):
        jpeg_b64 = base64.b64encode(b"\xff\xd8\xffmockjpeg").decode()
        self.mock.script("POST", "/v1/images/generations",
                         image_response(b64_list=[jpeg_b64, jpeg_b64]))
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "image",
             "fields": {"model": "m", "prompt": "p", "variations": "2", "seed": "42"}}]})
        result = wf.run()
        req = self.mock.requests_to("/v1/images/generations")[0]
        self.assertEqual(req.json, {"model": "m", "size": "1024x1024", "n": 2,
                                    "response_format": "b64_json", "prompt": "p",
                                    "seed": 42})
        self.assertTrue(result["Image"].url.startswith("data:image/jpeg;base64,"))
        self.assertEqual(len(result.nodes["n1"].out["images"]), 2)

    def test_an_image_input_that_a_set_is_wired_to_hands_on_its_first_picture(self):
        self.mock.script("POST", "/v1/images/generations", image_response(b64_list=["iVBORxxxx", "R0lGxxxx"]))
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "image", "fields": {"model": "m", "prompt": "p"}},
            {"id": "n2", "type": "upload", "fields": {}}],
            "links": [{"from": {"node": "n1", "port": "images"}, "to": {"node": "n2", "port": "image"}}]})
        self.assertEqual(wf.run()["Image input"].url, "data:image/png;base64,iVBORxxxx")

    def test_b64_sniff_table(self):
        # png / gif / webp prefixes + unknown default png (play.html table)
        for b64, mime in (("iVBORxxxx", "image/png"), ("R0lGxxxx", "image/gif"),
                          ("UklGRxxxx", "image/webp"), ("QUJDRA==", "image/png")):
            self.mock.reset()
            self.mock.script("POST", "/v1/images/generations", image_response(b64_list=[b64]))
            wf = self.wf_dict({"nodes": [
                {"id": "n1", "type": "image", "fields": {"model": "m", "prompt": "p"}}]})
            self.assertEqual(wf.run()["Image"].url, "data:%s;base64,%s" % (mime, b64))

    def test_url_entries_pass_through(self):
        self.mock.script("POST", "/v1/images/generations",
                         image_response(urls=["https://cdn.example/a.png"]))
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "image", "fields": {"model": "m", "prompt": "p"}}]})
        self.assertEqual(wf.run()["Image"].url, "https://cdn.example/a.png")

    def test_empty_data_is_no_image_error(self):
        self.mock.script("POST", "/v1/images/generations", {"status": 200, "json": {"data": []}})
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "image", "fields": {"model": "m", "prompt": "p"}}]})
        with self.assertRaises(RunError) as ctx:
            wf.run()
        self.assertIn("no image in response", str(ctx.exception))

    def test_missing_model_error_before_network(self):
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "image", "fields": {"prompt": "p"}}]})
        with self.assertRaises(NanoodleError) as ctx:
            wf.run()
        self.assertIn("pick a model first", str(ctx.exception))
        self.assertEqual(self.mock.requests, [])

    def test_custom_civitai_air_rides_in_body(self):
        self.mock.script("POST", "/v1/images/generations", image_response(urls=["https://x/y"]))
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "image",
             "fields": {"model": "custom-civitai", "prompt": "p",
                        "customCivitaiAir": "civitai:123@456"}}]})
        wf.run()
        req = self.mock.requests_to("/v1/images/generations")[0]
        self.assertEqual(req.json["customCivitaiAir"], "civitai:123@456")

    def test_custom_civitai_air_normalized_from_url_and_bare_forms(self):
        # play.html normalizeCustomCivitaiAir: civitai.com URL and bare ID@VER
        # forms are normalized to civitai:ID@VER before the request
        for raw, want in (
                ("https://civitai.com/models/123?modelVersionId=456", "civitai:123@456"),
                ("123@456", "civitai:123@456")):
            self.mock.reset()
            self.mock.script("POST", "/v1/images/generations",
                             image_response(urls=["https://x/y"]))
            wf = self.wf_dict({"nodes": [
                {"id": "n1", "type": "image",
                 "fields": {"model": "custom-civitai", "prompt": "p",
                            "customCivitaiAir": raw}}]})
            wf.run()
            req = self.mock.requests_to("/v1/images/generations")[0]
            self.assertEqual(req.json["customCivitaiAir"], want)

    def test_custom_civitai_empty_air_errors_before_the_paid_call(self):
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "image",
             "fields": {"model": "custom-civitai", "prompt": "p"}}]})
        with self.assertRaises(NanoodleError) as ctx:
            wf.run()
        self.assertIn("select an AIR model", str(ctx.exception))
        self.assertEqual(self.mock.requests, [])   # never charged

    def test_custom_civitai_malformed_air_errors_before_the_paid_call(self):
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "image",
             "fields": {"model": "custom-civitai", "prompt": "p",
                        "customCivitaiAir": "urn:air:sdxl:ckpt@1"}}]})
        with self.assertRaises(NanoodleError) as ctx:
            wf.run()
        self.assertIn("AIR must look like", str(ctx.exception))
        self.assertEqual(self.mock.requests, [])

    def test_baked_sel_picks_the_primary_image(self):
        # play.html: image: urls[clamp(parseInt(fields.sel))] — not always urls[0]
        self.mock.script("POST", "/v1/images/generations",
                         image_response(urls=["https://x/0.png", "https://x/1.png"]))
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "image",
             "fields": {"model": "m", "prompt": "p", "variations": "2", "sel": "1"}}]})
        self.assertEqual(wf.run()["Image"].url, "https://x/1.png")

    def test_out_of_range_or_junk_sel_clamped(self):
        for sel, want in (("7", "https://x/1.png"), ("-3", "https://x/0.png"),
                          ("junk", "https://x/0.png")):
            self.mock.reset()
            self.mock.script("POST", "/v1/images/generations",
                             image_response(urls=["https://x/0.png", "https://x/1.png"]))
            wf = self.wf_dict({"nodes": [
                {"id": "n1", "type": "image",
                 "fields": {"model": "m", "prompt": "p", "variations": "2", "sel": sel}}]})
            self.assertEqual(wf.run()["Image"].url, want)

    def test_non_numeric_seed_omitted(self):
        self.mock.script("POST", "/v1/images/generations", image_response(urls=["https://x/y"]))
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "image",
             "fields": {"model": "m", "prompt": "p", "seed": "random"}}]})
        wf.run()
        self.assertNotIn("seed", self.mock.requests_to("/v1/images/generations")[0].json)


class EditNodeTest(MockedTest):
    def test_multi_image_payload_is_array(self):
        self.mock.script("POST", "/v1/images/generations",
                         image_response(urls=["https://cdn.example/out.png"], cost=0.02))
        wf = self.wf("edit-multi.json")
        result = wf.run()
        req = self.mock.requests_to("/v1/images/generations")[0]
        self.assertEqual(req.json, {
            "model": "nano-banana-2",
            "size": "1k",
            "n": 1,
            "response_format": "b64_json",
            "prompt": "blend them",
            "imageDataUrl": ["data:image/png;base64,AAA=", "data:image/png;base64,BBB="],
        })
        self.assertEqual(result["Edit"].url, "https://cdn.example/out.png")

    def test_single_image_is_string_not_array(self):
        self.mock.script("POST", "/v1/images/generations", image_response(urls=["https://x/y.png"]))
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "upload", "fields": {"image": "data:image/png;base64,AAA="}},
            {"id": "n2", "type": "edit", "fields": {"model": "m", "prompt": "p"}},
        ], "links": [{"id": "l1", "from": {"node": "n1", "port": "image"},
                      "to": {"node": "n2", "port": "image"}}]})
        wf.run()
        req = self.mock.requests_to("/v1/images/generations")[0]
        self.assertEqual(req.json["imageDataUrl"], "data:image/png;base64,AAA=")

    def test_no_image_input_errors(self):
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "edit", "fields": {"model": "m", "prompt": "p"}}]})
        with self.assertRaises(NanoodleError) as ctx:
            wf.run()
        self.assertIn("no image input", str(ctx.exception))

    def test_empty_prompt_refused_for_normal_model(self):
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "upload", "fields": {"image": "data:image/png;base64,AAA="}},
            {"id": "n2", "type": "edit", "fields": {"model": "nano-banana-2", "prompt": ""}},
        ], "links": [{"id": "l1", "from": {"node": "n1", "port": "image"},
                      "to": {"node": "n2", "port": "image"}}]})
        with self.assertRaises(NanoodleError) as ctx:
            wf.run()
        self.assertIn("no edit instruction", str(ctx.exception))
        self.assertEqual(self.mock.requests, [])

    def test_upscaler_runs_with_empty_prompt_omitted_from_body(self):
        self.mock.script("POST", "/v1/images/generations", image_response(urls=["https://x/u.png"]))
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "upload", "fields": {"image": "data:image/png;base64,AAA="}},
            {"id": "n2", "type": "edit", "fields": {"model": "clarity-upscaler", "prompt": ""}},
        ], "links": [{"id": "l1", "from": {"node": "n1", "port": "image"},
                      "to": {"node": "n2", "port": "image"}}]})
        wf.run()
        req = self.mock.requests_to("/v1/images/generations")[0]
        self.assertNotIn("prompt", req.json)
        self.assertEqual(req.json["imageDataUrl"], "data:image/png;base64,AAA=")

    def test_combined_reference_size_guard_no_network(self):
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "upload", "fields": {"image": BIG_DATA_URL}},
            {"id": "n2", "type": "edit", "fields": {"model": "m", "prompt": "p"}},
        ], "links": [{"id": "l1", "from": {"node": "n1", "port": "image"},
                      "to": {"node": "n2", "port": "image"}}]})
        with self.assertRaises(RunError) as ctx:
            wf.run()
        self.assertIn("too large", str(ctx.exception))
        self.assertEqual(self.mock.requests, [])


class EditInputRoleTest(MockedTest):
    """flux vto and friends need a fixed, ORDERED pair of images (IMG_INPUT_ROLES)."""

    def _wf(self, ports):
        nodes = [{"id": "u%d" % (i + 1), "type": "upload",
                  "fields": {"image": "data:image/png;base64,AAA%d" % (i + 1)}}
                 for i in range(len(ports))]
        nodes.append({"id": "e1", "type": "edit",
                      "fields": {"model": "flux-pro/v1/vto", "prompt": "try it on"}})
        links = [{"id": "l%d" % i, "from": {"node": "u%d" % (i + 1), "port": "image"},
                  "to": {"node": "e1", "port": p}} for i, p in enumerate(ports)]
        return self.wf_dict({"nodes": nodes, "links": links})

    def test_missing_garment_is_refused_before_any_paid_call(self):
        with self.assertRaises(NanoodleError) as ctx:
            self._wf(["image"]).run()
        self.assertIn("flux-pro/v1/vto needs 2 images: person (image), garment (image2)"
                      " — 1 wired (missing: garment)", str(ctx.exception))
        self.assertEqual(self.mock.requests, [])

    def test_only_image2_wired_is_refused_not_silently_promoted(self):
        # _collect_ports compacts, so the garment would land in the person slot and buy a
        # silently wrong (but charged) result — the guard reads the RAW port keys instead.
        with self.assertRaises(NanoodleError) as ctx:
            self._wf(["image2"]).run()
        self.assertIn("missing: person", str(ctx.exception))
        self.assertEqual(self.mock.requests, [])

    def test_both_slots_wired_sends_person_first(self):
        self.mock.script("POST", "/v1/images/generations",
                         image_response(urls=["https://x/vto.png"], cost=0.04))
        self._wf(["image", "image2"]).run()
        req = self.mock.requests_to("/v1/images/generations")[0]
        self.assertEqual(req.json["imageDataUrl"],
                         ["data:image/png;base64,AAA1", "data:image/png;base64,AAA2"])

    def test_a_model_without_declared_roles_is_untouched(self):
        self.mock.script("POST", "/v1/images/generations", image_response(urls=["https://x/y.png"]))
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "upload", "fields": {"image": "data:image/png;base64,AAA="}},
            {"id": "n2", "type": "edit", "fields": {"model": "nano-banana-2", "prompt": "p"}},
        ], "links": [{"id": "l1", "from": {"node": "n1", "port": "image"},
                      "to": {"node": "n2", "port": "image"}}]})
        wf.run()
        self.assertEqual(len(self.mock.requests_to("/v1/images/generations")), 1)


class ExtraImagesSurfaceTest(MockedTest):
    """Fixed-batch models (fixed_image_count: 4) return images edit/inpaint used
    to drop with a disclosure note. Now every returned image surfaces on the
    `images` output; `image` stays the first, and there is no drop to disclose."""

    def test_edit_surfaces_all_four(self):
        self.mock.script("POST", "/v1/images/generations",
                         image_response(urls=["https://x/1.png", "https://x/2.png",
                                              "https://x/3.png", "https://x/4.png"], cost=0.08))
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "upload", "fields": {"image": "data:image/png;base64,AAA="}},
            {"id": "n2", "type": "edit", "fields": {"model": "higgsfield-soul", "prompt": "restyle"}},
        ], "links": [{"id": "l1", "from": {"node": "n1", "port": "image"},
                      "to": {"node": "n2", "port": "image"}}]})
        events = []
        result = wf.run(on_progress=events.append)

        self.assertEqual(self.mock.requests_to("/v1/images/generations")[0].json["n"], 1,
                         "still asks for one — no probed model dishonours n:1")
        self.assertEqual([e for e in events if e["type"] == "node-note"], [])
        self.assertEqual(result["Edit"].url, "https://x/1.png")   # image stays the first
        out = result.nodes["n2"].out
        self.assertEqual([u.url for u in out["images"]],
                         ["https://x/1.png", "https://x/2.png", "https://x/3.png", "https://x/4.png"])
        self.assertNotIn("layers", out)   # no layer metadata in a variant batch

    def test_inpaint_surfaces_all(self):
        self.mock.script("POST", "/v1/images/generations",
                         image_response(urls=["https://x/1.png", "https://x/2.png"]))
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "inpaint",
             "fields": {"model": "higgsfield-soul", "prompt": "a hat",
                        "image": SOURCE,
                        "mask": MASK}}]})
        events = []
        result = wf.run(on_progress=events.append)
        self.assertEqual([e for e in events if e["type"] == "node-note"], [])
        self.assertEqual([u.url for u in result.nodes["n1"].out["images"]],
                         ["https://x/1.png", "https://x/2.png"])

    def test_one_image_says_nothing(self):
        self.mock.script("POST", "/v1/images/generations", image_response(urls=["https://x/1.png"]))
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "upload", "fields": {"image": "data:image/png;base64,AAA="}},
            {"id": "n2", "type": "edit", "fields": {"model": "m", "prompt": "p"}},
        ], "links": [{"id": "l1", "from": {"node": "n1", "port": "image"},
                      "to": {"node": "n2", "port": "image"}}]})
        events = []
        wf.run(on_progress=events.append)
        self.assertEqual([e for e in events if e["type"] == "node-note"], [])


class InpaintNodeTest(MockedTest):
    def assert_white_mask(self, url, size=(4, 3)):
        image = Image.open(io.BytesIO(parse_data_url(url)[1]))
        self.assertEqual((image.format, image.size, image.getextrema()), ("PNG", size, ((255, 255),) * 3))

    def test_field_source_and_mask_pass_through(self):
        self.mock.script("POST", "/v1/images/generations", image_response(urls=["https://x/o.png"]))
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "inpaint",
             "fields": {"model": "m", "prompt": "a hat",
                        "image": SOURCE,
                        "mask": MASK}}]})
        wf.run()
        req = self.mock.requests_to("/v1/images/generations")[0]
        self.assertEqual(req.json["imageDataUrl"], SOURCE)
        self.assert_white_mask(req.json["maskDataUrl"])
        self.assertEqual(req.json["prompt"], "a hat")

    def test_wired_source_and_mask_win_over_fields(self):
        self.mock.script("POST", "/v1/images/generations", image_response(urls=["https://x/o.png"]))
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "upload", "fields": {"image": SOURCE}},
            {"id": "n2", "type": "upload", "fields": {"image": MASK}},
            {"id": "n3", "type": "inpaint",
             "fields": {"model": "m", "prompt": "p",
                        "image": "data:image/png;base64,STALE",
                        "mask": "data:image/png;base64,STALE"}},
        ], "links": [
            {"id": "l1", "from": {"node": "n1", "port": "image"}, "to": {"node": "n3", "port": "image"}},
            {"id": "l2", "from": {"node": "n2", "port": "image"}, "to": {"node": "n3", "port": "mask"}},
        ]})
        wf.run()
        req = self.mock.requests_to("/v1/images/generations")[0]
        self.assertEqual(req.json["imageDataUrl"], SOURCE)
        self.assert_white_mask(req.json["maskDataUrl"])

    def test_missing_mask_is_upfront_named_error(self):
        # image wired, mask not: the mask is a required derived input -> named upfront
        from nanoodle import NanoodleError
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "upload", "fields": {"image": SOURCE}},
            {"id": "n2", "type": "inpaint", "fields": {"model": "m", "prompt": "p"}},
        ], "links": [{"id": "l1", "from": {"node": "n1", "port": "image"},
                      "to": {"node": "n2", "port": "image"}}]})
        with self.assertRaises(NanoodleError) as ctx:
            wf.run()
        self.assertIn("missing required input", str(ctx.exception))
        self.assertIn("Mask", str(ctx.exception))
        self.assertEqual(self.mock.requests, [])

    def test_neither_wired_both_image_and_mask_supplied_as_run_inputs(self):
        # regression: with nothing wired BOTH image and mask are derived inputs
        # (the mask used to be underivable, making such workflows unrunnable)
        self.mock.script("POST", "/v1/images/generations", image_response(urls=["https://x/o.png"]))
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "inpaint", "fields": {"model": "m", "prompt": "p"}}]})
        wf.run({"n1.image": SOURCE,
                "n1.mask": MASK})
        req = self.mock.requests_to("/v1/images/generations")[0]
        self.assertEqual(req.json["imageDataUrl"], SOURCE)
        self.assert_white_mask(req.json["maskDataUrl"])

    def test_neither_wired_nothing_baked_is_upfront_missing_error(self):
        from nanoodle import NanoodleError
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "inpaint", "fields": {"model": "m", "prompt": "p"}}]})
        with self.assertRaises(NanoodleError) as ctx:
            wf.run()
        self.assertIn("missing required input", str(ctx.exception))
        self.assertIn("Mask", str(ctx.exception))
        self.assertEqual(self.mock.requests, [])   # fails before spending

    def test_mask_supplied_as_run_input(self):
        self.mock.script("POST", "/v1/images/generations", image_response(urls=["https://x/o.png"]))
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "upload", "fields": {"image": SOURCE}},
            {"id": "n2", "type": "inpaint", "fields": {"model": "m", "prompt": "p"}},
        ], "links": [{"id": "l1", "from": {"node": "n1", "port": "image"},
                      "to": {"node": "n2", "port": "image"}}]})
        wf.run({"Mask (white = repaint)": MASK})
        req = self.mock.requests_to("/v1/images/generations")[0]
        self.assert_white_mask(req.json["maskDataUrl"])


class LoraParamsTest(MockedTest):
    """Authored LoRAs must ride on image-family requests
    (SPEC-engine image section '+ LoRA params'; play.html imgExtra→loraParams)."""

    def _image_body(self, model, fields_extra):
        self.mock.script("POST", "/v1/images/generations", image_response(urls=["https://x/y"]))
        fields = {"model": model, "prompt": "p"}
        fields.update(fields_extra)
        wf = self.wf_dict({"nodes": [{"id": "n1", "type": "image", "fields": fields}]})
        wf.run()
        return self.mock.requests_to("/v1/images/generations")[0].json

    def test_flux_lora_single_slot_keys(self):
        body = self._image_body("flux-lora", {"loraUrl": "https://host/a.safetensors",
                                              "loraStrength": "0.7"})
        self.assertEqual(body["lora_url"], "https://host/a.safetensors")
        self.assertEqual(body["lora_strength"], 0.7)

    def test_flux2_multi_lora_numbered_keys(self):
        body = self._image_body("flux-2-dev-lora", {"loras": [
            {"url": "https://host/a.safetensors", "strength": "1"},
            {"url": "https://host/b.safetensors", "strength": "0.5"}]})
        self.assertEqual(body["lora_url_1"], "https://host/a.safetensors")
        self.assertEqual(body["lora_scale_1"], 1)
        self.assertEqual(body["lora_url_2"], "https://host/b.safetensors")
        self.assertEqual(body["lora_scale_2"], 0.5)

    def test_pimage_lora_weights_keys_and_blank_strength_defaults_to_1(self):
        body = self._image_body("pruna-ai/p-image/edit-lora",
                                {"loraUrl": "https://host/a.safetensors"})
        self.assertEqual(body["lora_weights"], "https://host/a.safetensors")
        self.assertEqual(body["lora_scale"], 1)

    def test_hf_blob_url_normalized_to_resolve(self):
        body = self._image_body("flux-lora",
                                {"loraUrl": "https://huggingface.co/u/r/blob/main/a.safetensors"})
        self.assertEqual(body["lora_url"],
                         "https://huggingface.co/u/r/resolve/main/a.safetensors")

    def test_non_lora_model_sends_no_lora_keys(self):
        body = self._image_body("nano-banana-2", {"loraUrl": "https://host/a.safetensors"})
        self.assertFalse([k for k in body if "lora" in k.lower()])

    def test_civitai_lora_link_rejected_before_the_paid_call(self):
        wf = self.wf_dict({"nodes": [{"id": "n1", "type": "image",
                                      "fields": {"model": "flux-lora", "prompt": "p",
                                                 "loraUrl": "https://civitai.com/models/9"}}]})
        with self.assertRaises(NanoodleError) as ctx:
            wf.run()
        self.assertIn("CivitAI links", str(ctx.exception))
        self.assertEqual(self.mock.requests, [])


if __name__ == "__main__":
    unittest.main()
