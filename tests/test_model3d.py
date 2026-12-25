"""🧊 3D model and 📦 3D input. Video-job submit + poll, mocked. No live calls."""

import os
import tempfile
import unittest

from tests._util import FAST, MockedTest

from nanoodle import MediaRef, NanoodleError, RunError, estimate_graph_cost
from nanoodle.media import media_from_file, sniff_mime


def _status(output, status="COMPLETED"):
    return {"status": 200, "json": {"data": {"status": status, "output": output}}}


class Model3dRunTest(MockedTest):
    def test_modality_guards_make_no_request(self):
        catalog = {"model3d": [
            {"id": "text-only", "modalities": ["text"]},
            {"id": "both", "architecture": {"input_modalities": ["image", "text"]}},
        ]}
        # image-only default, nothing connected
        wf = self.wf_dict({"nodes": [
            {"id": "m", "type": "model3d", "fields": {"model": "tripo3d/v2.5"}},
        ]}, catalog=catalog, **FAST)
        image = [s for s in wf.inputs if s.field == "image"]
        self.assertEqual(len(image), 1)
        self.assertFalse(image[0].optional)
        self.assertFalse(any(s.field == "prompt" for s in wf.inputs))
        with self.assertRaises(Exception) as ctx:
            wf.run()
        self.assertIn("missing required input", str(ctx.exception))
        self.assertEqual(self.mock.requests, [])

        # text-only, empty prompt wired in (join with nothing to glue yields "")
        wf = self.wf_dict({"nodes": [
            {"id": "j", "type": "join", "fields": {}},
            {"id": "m", "type": "model3d", "fields": {"model": "text-only"}},
        ], "links": [
            {"id": "l", "from": {"node": "j", "port": "text"}, "to": {"node": "m", "port": "prompt"}},
        ]}, catalog=catalog, **FAST)
        with self.assertRaises(RunError) as ctx:
            wf.run()
        self.assertIn("Add a prompt first.", str(ctx.exception))
        self.assertEqual(self.mock.requests, [])

        # both modalities, neither supplied
        wf = self.wf_dict({"nodes": [
            {"id": "m", "type": "model3d", "fields": {"model": "both"}},
        ]}, catalog=catalog, **FAST)
        self.assertTrue(all(s.optional for s in wf.inputs))
        with self.assertRaises(NanoodleError) as ctx:
            wf.run()
        self.assertIn("Add a prompt or connect an image first.", str(ctx.exception))
        self.assertEqual(self.mock.requests, [])

    def test_choice_wire_selects_generator(self):
        self.mock.script("POST", "/api/generate-video",
                         {"status": 200, "json": {"runId": "chosen", "cost": 0.2}})
        self.mock.script("GET", "/api/video/status",
                         _status({"kind": "3d", "model_url": "https://cdn/kettle.glb"}))
        wf = self.wf_dict({"nodes": [
            {"id": "c", "type": "choice", "fields": {"options": "text-only"}},
            {"id": "m", "type": "model3d", "fields": {"model": "unused", "prompt": "small kettle"}},
        ], "links": [
            {"id": "l", "from": {"node": "c", "port": "text"}, "to": {"node": "m", "port": "model"}},
        ]}, catalog={"model3d": [{"id": "text-only", "architecture": {"input_modalities": ["text"]}}]}, **FAST)
        wf.run()
        body = self.mock.requests_to("/api/generate-video")[0].json
        self.assertEqual(body["model"], "text-only")
        self.assertEqual(body["prompt"], "small kettle")
        self.assertNotIn("model_url", body)

    def test_image_only_omits_empty_prompt_and_polls_model_url(self):
        self.mock.script("POST", "/api/generate-video",
                         {"status": 200, "json": {"runId": "3d-1", "cost": 0.04}})
        self.mock.script("GET", "/api/video/status",
                         _status({"kind": "3d", "model_url": "https://cdn/cup.glb"}))
        wf = self.wf_dict({"nodes": [
            {"id": "u", "type": "upload", "fields": {"image": "https://cdn/photo.png"}},
            {"id": "m", "type": "model3d", "name": "Mesh",
             "fields": {"model": "tripo3d/v2.5", "prompt": "", "modelOpts": {"texture": "yes"}}},
        ], "links": [
            {"id": "l", "from": {"node": "u", "port": "image"}, "to": {"node": "m", "port": "image"}},
        ]}, **FAST)
        result = wf.run()
        body = self.mock.requests_to("/api/generate-video")[0].json
        self.assertEqual(body["model"], "tripo3d/v2.5")
        self.assertEqual(body["imageDataUrl"], "https://cdn/photo.png")
        self.assertEqual(body["texture"], "yes")
        self.assertNotIn("prompt", body)
        mesh = result["Mesh"]
        self.assertIsInstance(mesh, MediaRef)
        self.assertEqual(mesh.url, "https://cdn/cup.glb")
        self.assertEqual(mesh.suggested_extension(), "glb")
        self.assertAlmostEqual(result.cost_usd, 0.04)
        self.assertIn("requestId=3d-1", self.mock.requests_to("/api/video/status")[0].query)

    def test_text_prompt_is_sent_and_format_glb_counts(self):
        self.mock.script("POST", "/api/generate-video",
                         {"status": 200, "json": {"runId": "3d-2"}})
        self.mock.script("GET", "/api/video/status",
                         _status({"format": "glb", "video": {"url": "https://cdn/from-format.glb"}}))
        wf = self.wf_dict({"nodes": [
            {"id": "m", "type": "model3d",
             "fields": {"model": "wavespeed-ai/hunyuan-3d-v3.1-rapid", "prompt": "a ceramic cup"}},
        ]}, **FAST)
        self.assertEqual(wf.run()["3D model"].url, "https://cdn/from-format.glb")
        body = self.mock.requests_to("/api/generate-video")[0].json
        self.assertEqual(body["prompt"], "a ceramic cup")
        self.assertNotIn("imageDataUrl", body)

    def test_bare_video_url_is_not_a_model(self):
        self.mock.script("POST", "/api/generate-video",
                         {"status": 200, "json": {"runId": "3d-3"}})
        self.mock.script("GET", "/api/video/status",
                         _status({"video": {"url": "https://cdn/not-a-model.mp4"}}))
        wf = self.wf_dict({"nodes": [
            {"id": "m", "type": "model3d",
             "fields": {"model": "tripo3d/v2.5", "image": "https://cdn/photo.png"}},
        ]}, **FAST)
        with self.assertRaises(RunError) as ctx:
            wf.run()
        self.assertIn("completed but no model url", str(ctx.exception))

    def test_failed_job_and_oversize_photo(self):
        self.mock.script("POST", "/api/generate-video",
                         {"status": 200, "json": {"runId": "3d-4"}})
        self.mock.script("GET", "/api/video/status",
                         {"status": 200, "json": {"data": {"status": "FAILED", "error": "no mesh"}}})
        wf = self.wf_dict({"nodes": [
            {"id": "m", "type": "model3d",
             "fields": {"model": "tripo3d/v2.5", "image": "https://cdn/photo.png"}},
        ]}, **FAST)
        with self.assertRaises(RunError) as ctx:
            wf.run()
        self.assertIn("3D failed: no mesh", str(ctx.exception))

        from nanoodle.media import MEDIA_INLINE_MAX
        huge = "data:image/png;base64," + ("A" * (MEDIA_INLINE_MAX + 10))
        wf = self.wf_dict({"nodes": [
            {"id": "m", "type": "model3d",
             "fields": {"model": "tripo3d/v2.5", "image": huge}},
        ]}, **FAST)
        before = len(self.mock.requests)
        with self.assertRaises(RunError) as ctx:
            wf.run()
        self.assertIn("too large to send inline", str(ctx.exception))
        self.assertEqual(ctx.exception.code, "body-too-large")
        self.assertEqual(len(self.mock.requests), before)

    def test_model_id_is_not_scrubbed_and_upload_placeholder_is(self):
        wf = self.wf_dict({"nodes": [
            {"id": "m", "type": "model3d", "fields": {"model": "tripo3d/v2.5", "prompt": "cup"}},
            {"id": "u", "type": "mupload", "fields": {"model": "drop a glb here"}},
        ]})
        self.assertEqual(wf.graph.node("m").fields["model"], "tripo3d/v2.5")
        self.assertEqual(wf.graph.node("u").fields["model"], "")
        self.assertTrue(any("fields.model" in w for w in wf.warnings))

    def test_mupload_passes_the_file_through(self):
        wf = self.wf_dict({"nodes": [
            {"id": "u", "type": "mupload", "name": "Mesh in",
             "fields": {"model": "https://cdn/in.glb"}},
        ]}, **FAST)
        ref = wf.run()["Mesh in"]
        self.assertIsInstance(ref, MediaRef)
        self.assertEqual(ref.url, "https://cdn/in.glb")
        self.assertEqual(ref.suggested_extension(), "glb")
        self.assertEqual(self.mock.requests, [])

        wf = self.wf_dict({"nodes": [
            {"id": "u", "type": "mupload", "fields": {"optional": True}},
        ]}, **FAST)
        self.assertEqual(wf.run()["3D input"], "")

    def test_per_run_estimate_and_glb_mime(self):
        catalogs = {"model3d": [{"id": "tripo3d/v2.5", "pricing": {
            "per_run": 0.02,
            "per_run_by_variant": {"low": 0.02, "high": 0.08},
        }}]}
        est = estimate_graph_cost({"nodes": [
            {"id": "m", "type": "model3d", "fields": {"model": "tripo3d/v2.5"}},
            {"id": "u", "type": "mupload", "fields": {}},
            {"id": "t", "type": "text", "fields": {"text": "hi"}},
        ]}, catalogs)
        self.assertAlmostEqual(est.usd, 0.02)
        self.assertFalse(est.exact)
        self.assertEqual(est.priced, 1)
        self.assertEqual(est.unpriced, 0)
        self.assertEqual(sniff_mime(b"glTFrest-of-header"), "model/gltf-binary")
        fd, path = tempfile.mkstemp(suffix=".glb")
        os.write(fd, b"glTF\x02\x00\x00\x00")
        os.close(fd)
        try:
            ref = media_from_file(path)
        finally:
            os.remove(path)
        self.assertEqual(ref.mime, "model/gltf-binary")
        self.assertTrue(ref.url.startswith("data:model/gltf-binary;base64,"))


class Model3dRiggingTest(MockedTest):
    """Mesh-processing models (Hyper3D Rigging): an existing model on the
    `model` wire is sent as the `model_url` parameter."""

    CATALOG = {"model3d": [
        {"id": "hyper3d/rigging",
         "architecture": {"modality": "3d+image->3d", "input_modalities": ["3d", "image"]}},
        {"id": "tripo3d/v2.5",
         "architecture": {"modality": "image->3d", "input_modalities": ["image"]}},
    ]}

    def test_mesh_processor_uses_existing_model_without_catalog(self):
        for model in ("hyper3d/rigging", "tripo3d/segment", "hyper3d/lowpoly"):
            self.mock.script("POST", "/api/generate-video",
                             {"status": 200, "json": {"runId": "mesh", "cost": 0.2}})
            self.mock.script("GET", "/api/video/status",
                             _status({"kind": "3d", "model_url": "https://cdn/output.glb"}))
            opts = {"input_mode": "mesh"} if model == "hyper3d/lowpoly" else {}
            wf = self.wf_dict({"nodes": [
                {"id": "m", "type": "mupload", "fields": {"model": "https://cdn/hero.glb"}},
                {"id": "r", "type": "model3d", "fields": {"model": model, "modelOpts": opts}},
            ], "links": [
                {"id": "l", "from": {"node": "m", "port": "model"}, "to": {"node": "r", "port": "model"}},
            ]}, **FAST)
            self.assertEqual([s.node_id for s in wf.inputs if not s.optional], ["m"])
            wf.run()
            body = self.mock.requests_to("/api/generate-video")[-1].json
            self.assertEqual(body["model_url"], "https://cdn/hero.glb")
            self.assertEqual(body["model"], model)
            self.assertNotIn("imageDataUrl", body)

    def test_mupload_mesh_wire_sent_as_model_url(self):
        self.mock.script("POST", "/api/generate-video",
                         {"status": 200, "json": {"runId": "rig-1", "cost": 0.2}})
        self.mock.script("GET", "/api/video/status",
                         _status({"kind": "3d", "model_url": "https://cdn/rigged.glb"}))
        wf = self.wf_dict({"nodes": [
            {"id": "u", "type": "mupload", "fields": {"model": "https://cdn/hero.glb"}},
            {"id": "r", "type": "model3d", "name": "Rigged",
             "fields": {"model": "hyper3d/rigging",
                        "modelOpts": {"bone_template": "human", "geometry_file_format": "glb"}}},
        ], "links": [
            {"id": "l", "from": {"node": "u", "port": "model"}, "to": {"node": "r", "port": "model"}},
        ]}, catalog=self.CATALOG, **FAST)
        result = wf.run()
        body = self.mock.requests_to("/api/generate-video")[0].json
        self.assertEqual(body["model"], "hyper3d/rigging")
        self.assertEqual(body["model_url"], "https://cdn/hero.glb")
        self.assertEqual(body["bone_template"], "human")
        self.assertEqual(body["geometry_file_format"], "glb")
        self.assertNotIn("prompt", body)
        self.assertEqual(result["Rigged"].url, "https://cdn/rigged.glb")

    def test_chain_generated_mesh_is_rigged(self):
        # one script() call per route with a list — a second call replaces the queue
        self.mock.script("POST", "/api/generate-video", [
            {"status": 200, "json": {"runId": "gen-1", "cost": 0.3}},
            {"status": 200, "json": {"runId": "rig-1", "cost": 0.2}},
        ])
        self.mock.script("GET", "/api/video/status", [
            _status({"kind": "3d", "model_url": "https://cdn/statue.glb"}),
            _status({"kind": "3d", "model_url": "https://cdn/rigged.glb"}),
        ])
        wf = self.wf_dict({"nodes": [
            {"id": "u", "type": "upload", "fields": {"image": "https://cdn/photo.png"}},
            {"id": "g", "type": "model3d", "fields": {"model": "tripo3d/v2.5"}},
            {"id": "r", "type": "model3d", "name": "Rigged",
             "fields": {"model": "hyper3d/rigging"}},
        ], "links": [
            {"id": "l1", "from": {"node": "u", "port": "image"}, "to": {"node": "g", "port": "image"}},
            {"id": "l2", "from": {"node": "g", "port": "model"}, "to": {"node": "r", "port": "model"}},
        ]}, catalog=self.CATALOG, **FAST)
        result = wf.run()
        rig_body = self.mock.requests_to("/api/generate-video")[1].json
        self.assertEqual(rig_body["model_url"], "https://cdn/statue.glb")
        self.assertEqual(result["Rigged"].url, "https://cdn/rigged.glb")

    def test_no_mesh_wired_fails_before_any_request(self):
        wf = self.wf_dict({"nodes": [
            {"id": "r", "type": "model3d", "fields": {"model": "hyper3d/rigging"}},
        ]}, catalog=self.CATALOG, **FAST)
        with self.assertRaises(NanoodleError) as ctx:
            wf.run()
        self.assertIn("Connect a model first.", str(ctx.exception))
        self.assertEqual(self.mock.requests, [])

    def test_generation_model_ignores_model_wire(self):
        self.mock.script("POST", "/api/generate-video",
                         {"status": 200, "json": {"runId": "gen-1", "cost": 0.3}})
        self.mock.script("GET", "/api/video/status",
                         _status({"kind": "3d", "model_url": "https://cdn/gen.glb"}))
        wf = self.wf_dict({"nodes": [
            {"id": "u", "type": "mupload", "fields": {"model": "https://cdn/hero.glb"}},
            {"id": "p", "type": "upload", "fields": {"image": "https://cdn/photo.png"}},
            {"id": "g", "type": "model3d", "fields": {"model": "tripo3d/v2.5"}},
        ], "links": [
            {"id": "l1", "from": {"node": "u", "port": "model"}, "to": {"node": "g", "port": "model"}},
            {"id": "l2", "from": {"node": "p", "port": "image"}, "to": {"node": "g", "port": "image"}},
        ]}, catalog=self.CATALOG, **FAST)
        wf.run()
        body = self.mock.requests_to("/api/generate-video")[0].json
        self.assertNotIn("model_url", body)
        self.assertEqual(body["imageDataUrl"], "https://cdn/photo.png")


if __name__ == "__main__":
    unittest.main()
