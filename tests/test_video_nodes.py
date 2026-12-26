"""Video family (tvideo / ivideo / vedit / lipsync): submit payloads, the
poll loop (pending -> completed / failed / timeout / garbage), url extraction."""

import re
import unittest

from tests._util import FAST, MockedTest
from tests.harness import video_status

from nanoodle import MediaRef, NanoodleError, RunError


class TvideoSubmitAndPollTest(MockedTest):
    def test_submit_payload_poll_loop_and_url(self):
        self.mock.script("POST", "/api/generate-video",
                         {"status": 200, "json": {"runId": "r-77", "cost": 0.25,
                                                  "remainingBalance": 3.75}})
        self.mock.script("GET", "/api/video/status", [
            {"status": 200, "json": {"status": "PENDING"}},
            {"status": 200, "json": {"status": "processing"}},   # case-insensitive
            video_status("COMPLETED", url="https://cdn/v.mp4"),
        ])
        polls = []
        listed = {"parameters": {"resolution": {}, "aspect_ratio": {}, "duration": {}}}
        wf = self.wf("video-poll.json", catalog={"video": [{"id": "seedance-2.0", "supported_parameters": listed}]},
                     **FAST)
        result = wf.run(on_progress=lambda e: polls.append(e) if e["type"] == "poll" else None)
        submit = self.mock.requests_to("/api/generate-video")[0]
        self.assertEqual(submit.json, {
            "model": "seedance-2.0",
            "prompt": "a drifting paper boat",
            "duration": "5",
            "aspect_ratio": "16:9",   # aspect field -> aspect_ratio wire name
            "resolution": "720p",
            "seed": 7,                # fields.modelOpts merged verbatim
        })
        status_reqs = self.mock.requests_to("/api/video/status")
        self.assertEqual(len(status_reqs), 3)
        self.assertEqual(status_reqs[0].query, "requestId=r-77")
        # polls carry BOTH auth headers like every other call
        self.assertEqual(status_reqs[0].headers.get("authorization"), "Bearer test-key")
        self.assertEqual(status_reqs[0].headers.get("x-api-key"), "test-key")
        video = result["Text→Video"]
        self.assertIsInstance(video, MediaRef)
        self.assertEqual(video.url, "https://cdn/v.mp4")
        self.assertAlmostEqual(result.cost_usd, 0.25)
        self.assertEqual(result.remaining_balance, 3.75)
        self.assertGreaterEqual(len(polls), 2)

    def test_node_dims_win_over_stale_model_opts(self):
        self.mock.script("POST", "/api/generate-video", {"status": 200, "json": {"runId": "r"}})
        self.mock.script("GET", "/api/video/status",
                         video_status("COMPLETED", url="https://cdn/d.mp4", nested=False))
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "tvideo",
             "fields": {"model": "m", "prompt": "p", "resolution": "720p",
                        "modelOpts": {"resolution": "480p", "motion_strength": 3}}}]},
            catalog={"video": [{"id": "m", "supported_parameters": {"parameters": {"resolution": {}}}}]}, **FAST)
        wf.run()
        body = self.mock.requests_to("/api/generate-video")[0].json
        self.assertEqual(body["resolution"], "720p")        # node field wins
        self.assertEqual(body["motion_strength"], 3)        # other knobs merged verbatim

    def test_empty_dims_omitted(self):
        self.mock.script("POST", "/api/generate-video", {"status": 200, "json": {"runId": "r"}})
        self.mock.script("GET", "/api/video/status",
                         video_status("COMPLETED", url="https://cdn/x.mp4", nested=False))
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "tvideo",
             "fields": {"model": "m", "prompt": "p", "resolution": "", "aspect": "",
                        "duration": ""}}]}, **FAST)
        wf.run()
        body = self.mock.requests_to("/api/generate-video")[0].json
        self.assertEqual(body, {"model": "m", "prompt": "p"})

    def test_reference_images_ordered(self):
        self.mock.script("POST", "/api/generate-video", {"status": 200, "json": {"runId": "r"}})
        self.mock.script("GET", "/api/video/status",
                         video_status("COMPLETED", url="https://cdn/r.mp4", nested=False))
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "upload", "fields": {"image": "data:image/png;base64,ONE"}},
            {"id": "n2", "type": "upload", "fields": {"image": "data:image/png;base64,TWO"}},
            {"id": "n3", "type": "tvideo", "fields": {"model": "m", "prompt": "p"}},
        ], "links": [
            {"id": "l1", "from": {"node": "n2", "port": "image"}, "to": {"node": "n3", "port": "ref2"}},
            {"id": "l2", "from": {"node": "n1", "port": "image"}, "to": {"node": "n3", "port": "ref1"}},
        ]}, **FAST)
        wf.run()
        submit = self.mock.requests_to("/api/generate-video")[0]
        self.assertEqual(submit.json["reference_images"],
                         ["data:image/png;base64,ONE", "data:image/png;base64,TWO"])


class PollLoopTest(MockedTest):
    def test_failed_status_raises_with_error(self):
        self.mock.script("POST", "/api/generate-video", {"status": 200, "json": {"id": "r-1"}})
        self.mock.script("GET", "/api/video/status",
                         video_status("FAILED", error="nsfw filter"))
        wf = self.wf("video-poll.json", **FAST)
        with self.assertRaises(RunError) as ctx:
            wf.run()
        self.assertIn("video failed: nsfw filter", str(ctx.exception))

    def test_canceled_status_raises_status_name(self):
        self.mock.script("POST", "/api/generate-video", {"status": 200, "json": {"runId": "r"}})
        self.mock.script("GET", "/api/video/status", video_status("CANCELED"))
        wf = self.wf("video-poll.json", **FAST)
        with self.assertRaises(RunError) as ctx:
            wf.run()
        self.assertIn("video failed: CANCELED", str(ctx.exception))

    def test_poll_timeout(self):
        self.mock.script("POST", "/api/generate-video", {"status": 200, "json": {"runId": "r-2"}})
        self.mock.script("GET", "/api/video/status", {"status": 200, "json": {"status": "PENDING"}})
        wf = self.wf("video-poll.json", poll_intervals={"video": 0.01},
                     timeouts={"video": 0.05})
        with self.assertRaises(RunError) as ctx:
            wf.run()
        self.assertIn("timed out", str(ctx.exception))

    def test_poll_garbage_and_500s_are_skipped(self):
        self.mock.script("POST", "/api/generate-video", {"status": 200, "json": {"runId": "r-3"}})
        self.mock.script("GET", "/api/video/status", [
            {"status": 500, "body": b"boom"},
            {"status": 200, "body": b"not json"},
            video_status("SUCCEEDED", url="https://cdn/x.mp4", nested=False),
        ])
        wf = self.wf("video-poll.json", **FAST)
        result = wf.run()
        self.assertEqual(result["Text→Video"].url, "https://cdn/x.mp4")

    def test_submit_without_run_id_errors(self):
        self.mock.script("POST", "/api/generate-video", {"status": 200, "json": {"ok": True}})
        wf = self.wf("video-poll.json", **FAST)
        with self.assertRaises(RunError) as ctx:
            wf.run()
        self.assertIn("no runId", str(ctx.exception))
        self.assertEqual(self.mock.requests_to("/api/video/status"), [])

    def test_completed_without_url_errors(self):
        self.mock.script("POST", "/api/generate-video", {"status": 200, "json": {"runId": "r"}})
        self.mock.script("GET", "/api/video/status", video_status("COMPLETED"))
        wf = self.wf("video-poll.json", **FAST)
        with self.assertRaises(RunError) as ctx:
            wf.run()
        self.assertIn("completed but no video url", str(ctx.exception))

    def test_video_list_url_shape(self):
        self.mock.script("POST", "/api/generate-video", {"status": 200, "json": {"runId": "r"}})
        self.mock.script("GET", "/api/video/status",
                         video_status("COMPLETED", url="https://cdn/l.mp4", video_list=True))
        wf = self.wf("video-poll.json", **FAST)
        self.assertEqual(wf.run()["Text→Video"].url, "https://cdn/l.mp4")


class SourceMediaTest(MockedTest):
    def _complete(self):
        self.mock.script("POST", "/api/generate-video", {"status": 200, "json": {"runId": "r"}})
        self.mock.script("GET", "/api/video/status",
                         video_status("COMPLETED", url="https://cdn/out.mp4", nested=False))

    def test_ivideo_sources_and_endframe(self):
        self._complete()
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "upload", "fields": {"image": "data:image/png;base64,FIRST"}},
            {"id": "n2", "type": "upload", "fields": {"image": "data:image/png;base64,LAST"}},
            {"id": "n3", "type": "ivideo", "fields": {"model": "m", "prompt": "morph"}},
        ], "links": [
            {"id": "l1", "from": {"node": "n1", "port": "image"}, "to": {"node": "n3", "port": "image"}},
            {"id": "l2", "from": {"node": "n2", "port": "image"}, "to": {"node": "n3", "port": "endframe"}},
        ]}, **FAST)
        wf.run()
        submit = self.mock.requests_to("/api/generate-video")[0]
        self.assertEqual(submit.json["imageDataUrl"], "data:image/png;base64,FIRST")
        self.assertEqual(submit.json["last_image"], "data:image/png;base64,LAST")

    def test_ivideo_without_image_errors(self):
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "ivideo", "fields": {"model": "m", "prompt": "p"}}]}, **FAST)
        with self.assertRaises(NanoodleError) as ctx:
            wf.run()
        self.assertIn("no image input", str(ctx.exception))
        self.assertEqual(self.mock.requests, [])

    def test_vedit_data_source(self):
        self._complete()
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "vupload", "fields": {"video": "data:video/mp4;base64,VID"}},
            {"id": "n2", "type": "vedit", "fields": {"model": "m", "prompt": "p"}},
        ], "links": [{"id": "l1", "from": {"node": "n1", "port": "video"},
                      "to": {"node": "n2", "port": "video"}}]}, **FAST)
        wf.run()
        submit = self.mock.requests_to("/api/generate-video")[0]
        self.assertEqual(submit.json["videoDataUrl"], "data:video/mp4;base64,VID")
        self.assertNotIn("videoUrl", submit.json)

    def test_vedit_https_source(self):
        self._complete()
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "vupload", "fields": {"video": "https://host/in.mp4"}},
            {"id": "n2", "type": "vedit", "fields": {"model": "m", "prompt": "p"}},
        ], "links": [{"id": "l1", "from": {"node": "n1", "port": "video"},
                      "to": {"node": "n2", "port": "video"}}]}, **FAST)
        wf.run()
        submit = self.mock.requests_to("/api/generate-video")[0]
        self.assertEqual(submit.json["videoUrl"], "https://host/in.mp4")
        self.assertNotIn("videoDataUrl", submit.json)

    # Keyframe still (LTX-2.5 Shot Edit family): the catalog declares a
    # `keyframes` array param, so a still wired into the keyframe port rides
    # as keyframes=[{time, image_url}] and beats a stored modelOpts copy.
    # A model without the param never receives a stale wire. Mirror of the
    # nanoodle-js payload test.
    KEYFRAME_CATALOG = {"video": [
        {"id": "ltx-shot-edit",
         "supported_parameters": {"parameters": {
             "keyframes": {"type": "array", "required": True},
             "effect_strength": {"type": "number"}}}},
        {"id": "plain-v2v",
         "supported_parameters": {"parameters": {"prompt": {"type": "string"}}}},
    ]}

    def _keyframe_graph(self, model, fields=None):
        f = {"model": model, "prompt": "make it gingerbread", "keyframeTime": 3}
        f.update(fields or {})
        return {"nodes": [
            {"id": "n1", "type": "vupload", "fields": {"video": "https://host/in.mp4"}},
            {"id": "n2", "type": "upload", "fields": {"image": "https://host/key.png"}},
            {"id": "n3", "type": "vedit", "fields": f},
        ], "links": [
            {"id": "l1", "from": {"node": "n1", "port": "video"},
             "to": {"node": "n3", "port": "video"}},
            {"id": "l2", "from": {"node": "n2", "port": "image"},
             "to": {"node": "n3", "port": "keyframe"}},
        ]}

    def test_vedit_character_and_references(self):
        catalog = {"video": [
            {"id": "swap", "architecture": {"input_modalities": ["video", "image"]}},
            {"id": "angle", "pricing": {"included_reference_images": 5}},
            {"id": "alternate", "supported_parameters": {"referenceImages": {"maxItems": 1}}},
            {"id": "plain"}]}

        def run(model, port, **opts):
            graph = self._keyframe_graph(model)
            graph["links"][1]["to"]["port"] = port
            if port == "ref2":
                graph["nodes"].append({"id": "n4", "type": "upload", "fields": {"image": "https://host/first.jpg"}})
                graph["links"].append({"id": "l3", "from": {"node": "n4", "port": "image"},
                                       "to": {"node": "n3", "port": "ref1"}})
            wf = self.wf_dict(graph, **opts, **FAST)
            self.assertFalse(wf.warnings)
            self._complete()
            wf.run()
            body = self.mock.requests_to("/api/generate-video")[-1].json
            self.assertEqual(body["videoUrl"], "https://host/in.mp4")
            return body

        for opts in ({}, {"catalog": catalog}):
            self.assertEqual(run("swap", "image", **opts)["imageDataUrl"], "https://host/key.png")
            self.assertEqual(run("angle", "ref2", **opts)["reference_images"],
                             ["https://host/first.jpg", "https://host/key.png"])
        self.assertEqual(run("alternate", "ref1", catalog=catalog)["referenceImages"], ["https://host/key.png"])
        paid = len(self.mock.requests)
        for model, port, message in (("alternate", "ref2", "picture limit for alternate is 1. Remove the wire to “ref 2”"),
                                     ("plain", "image", "can’t send “character” to plain."),
                                     ("plain", "ref2", "can’t send “ref 1” to plain.")):
            with self.subTest(model=model, port=port), self.assertRaisesRegex(NanoodleError, re.escape(message)) as ctx:
                run(model, port, catalog=catalog)
            self.assertEqual((ctx.exception.code, ctx.exception.node_id), ("unsupported-model-input", "n3"))
        self.assertEqual(len(self.mock.requests), paid)

    def test_public_background_on_mp4_only(self):
        catalog = {"video": [
            {"id": "replace", "supported_parameters": {"parameters": {"background_image": {"type": "text"}}}},
            {"id": "plain"}]}

        def make(model, fmt="mp4", image="examples/field-notes/media/11-background.png"):
            graph = self._keyframe_graph(model, {"modelOpts": {
                "output_format": fmt, "background_image": "https://host/old.png"}})
            graph["nodes"][0]["fields"]["video"] = "examples/field-notes/media/11-clip.mp4"
            graph["nodes"][1]["fields"]["image"] = image
            graph["links"][1]["to"]["port"] = "background"
            return self.wf_dict(graph, catalog=catalog, **FAST)

        self._complete()
        make("replace").run()
        with self.assertRaisesRegex(NanoodleError, "can’t send “background” to plain"):
            make("plain").run()
        with self.assertRaisesRegex(NanoodleError, "MP4"):
            make("replace", fmt="webm").run()
        with self.assertRaisesRegex(NanoodleError, "HTTPS"):
            make("replace", image="data:image/png;base64,TEST").run()
        [swap] = self.mock.requests_to("/api/generate-video")
        self.assertEqual(swap.json["videoUrl"], "https://nanoodle.com/examples/field-notes/media/11-clip.mp4")
        self.assertEqual(swap.json["background_image"], "https://nanoodle.com/examples/field-notes/media/11-background.png")
        self.assertNotIn("imageDataUrl", swap.json)

    def test_vedit_keyframe_wire_rides_as_keyframes(self):
        self._complete()
        wf = self.wf_dict(self._keyframe_graph("ltx-shot-edit", {"modelOpts": {
            "keyframes": [{"time": 0, "image_url": "https://host/stale.jpg"}],
            "effect_strength": 1}}), catalog=self.KEYFRAME_CATALOG, **FAST)
        wf.run()
        submit = self.mock.requests_to("/api/generate-video")[0]
        self.assertEqual(submit.json["keyframes"],
                         [{"time": 3, "image_url": "https://host/key.png"}])
        self.assertEqual(submit.json["effect_strength"], 1)

    def test_vedit_keyframe_wire_never_sent_without_param(self):
        # The wire is refused, and a stored modelOpts copy stays home.
        graph = self._keyframe_graph("plain-v2v", {"modelOpts": {
            "keyframes": [{"time": 0, "image_url": "https://host/stale.jpg"}]}})
        with self.assertRaisesRegex(NanoodleError, "can’t send “keyframe” to plain-v2v"):
            self.wf_dict(graph, catalog=self.KEYFRAME_CATALOG, **FAST).run()
        self.assertEqual(self.mock.requests, [])
        self._complete()
        graph["links"].pop()
        self.wf_dict(graph, catalog=self.KEYFRAME_CATALOG, **FAST).run()
        submit = self.mock.requests_to("/api/generate-video")[0]
        self.assertNotIn("keyframes", submit.json)

    def test_lipsync_data_audio(self):
        self._complete()
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "upload", "fields": {"image": "data:image/png;base64,FACE"}},
            {"id": "n2", "type": "aupload", "fields": {"audio": "data:audio/mpeg;base64,VOX"}},
            {"id": "n3", "type": "lipsync", "fields": {"model": "m", "prompt": ""}},
        ], "links": [
            {"id": "l1", "from": {"node": "n1", "port": "image"}, "to": {"node": "n3", "port": "image"}},
            {"id": "l2", "from": {"node": "n2", "port": "audio"}, "to": {"node": "n3", "port": "audio"}},
        ]}, **FAST)
        wf.run()
        submit = self.mock.requests_to("/api/generate-video")[0]
        self.assertEqual(submit.json["imageDataUrl"], "data:image/png;base64,FACE")
        self.assertEqual(submit.json["audioDataUrl"], "data:audio/mpeg;base64,VOX")
        self.assertNotIn("audioUrl", submit.json)

    def test_lipsync_https_audio(self):
        self._complete()
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "upload", "fields": {"image": "data:image/png;base64,FACE"}},
            {"id": "n2", "type": "aupload", "fields": {"audio": "https://host/vox.mp3"}},
            {"id": "n3", "type": "lipsync", "fields": {"model": "m"}},
        ], "links": [
            {"id": "l1", "from": {"node": "n1", "port": "image"}, "to": {"node": "n3", "port": "image"}},
            {"id": "l2", "from": {"node": "n2", "port": "audio"}, "to": {"node": "n3", "port": "audio"}},
        ]}, **FAST)
        wf.run()
        submit = self.mock.requests_to("/api/generate-video")[0]
        self.assertEqual(submit.json["audioUrl"], "https://host/vox.mp3")
        self.assertNotIn("audioDataUrl", submit.json)

    def test_lipsync_missing_audio_errors(self):
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "upload", "fields": {"image": "data:image/png;base64,FACE"}},
            {"id": "n2", "type": "lipsync", "fields": {"model": "m"}},
        ], "links": [{"id": "l1", "from": {"node": "n1", "port": "image"},
                      "to": {"node": "n2", "port": "image"}}]}, **FAST)
        with self.assertRaises(NanoodleError) as ctx:
            wf.run()
        self.assertIn("no audio input", str(ctx.exception))

    # Audio-only models (catalog image_to_video:false — preset-only avatars like
    # HeyGen Avatar V, song→video generators like PixVerse VibeMV) run from the
    # track alone when the opt-in catalog is supplied. Mirror of nanoodle-js
    # avatarNeedsPortrait; without a catalog the portrait requirement stands.
    VIBEMV_CATALOG = {"video": [{
        "id": "pixverse/music-video/vibemv",
        "capabilities": {"image_to_video": False, "audio_input": True},
        "supported_parameters": {"parameters": {"resolution": {}, "aspect_ratio": {}}},
    }]}
    AVATAR_CATALOG = {"video": [{
        "id": "some/talking-avatar",
        "capabilities": {"image_to_video": True, "audio_input": True},
    }]}

    def _vibemv_graph(self, with_image=False):
        nodes = [
            {"id": "n1", "type": "aupload", "fields": {"audio": "https://host/song.wav"}},
            {"id": "n3", "type": "lipsync", "fields": {
                "model": "pixverse/music-video/vibemv", "prompt": "",
                "resolution": "720p", "aspect": "16:9",
                "modelOpts": {"style": "Woolen Felt", "music_style": "Pop",
                              "lyrics": "Rain, rain, carry me home",
                              "lip_sync_switch": True}}},
        ]
        links = [{"id": "l2", "from": {"node": "n1", "port": "audio"},
                  "to": {"node": "n3", "port": "audio"}}]
        if with_image:
            nodes.append({"id": "n0", "type": "upload",
                          "fields": {"image": "data:image/png;base64,FACE"}})
            links.append({"id": "l1", "from": {"node": "n0", "port": "image"},
                          "to": {"node": "n3", "port": "image"}})
        return {"nodes": nodes, "links": links}

    def test_lipsync_audio_only_model_runs_without_image(self):
        self._complete()
        wf = self.wf_dict(self._vibemv_graph(), catalog=self.VIBEMV_CATALOG, **FAST)
        wf.run()
        submit = self.mock.requests_to("/api/generate-video")[0]
        self.assertEqual(submit.json["audioUrl"], "https://host/song.wav")
        self.assertNotIn("imageDataUrl", submit.json)
        self.assertEqual(submit.json["style"], "Woolen Felt")
        self.assertEqual(submit.json["music_style"], "Pop")
        self.assertEqual(submit.json["lyrics"], "Rain, rain, carry me home")
        self.assertEqual(submit.json["lip_sync_switch"], True)
        self.assertEqual(submit.json["resolution"], "720p")
        self.assertEqual(submit.json["aspect_ratio"], "16:9")

    def test_lipsync_audio_only_model_leaves_a_wired_portrait_out_with_a_warning(self):
        self._complete()
        wf = self.wf_dict(self._vibemv_graph(with_image=True),
                          catalog=self.VIBEMV_CATALOG, **FAST)
        notices = wf.run().notices
        self.assertNotIn("imageDataUrl", self.mock.requests_to("/api/generate-video")[0].json)
        self.assertEqual([(notice["code"], notice["node_id"]) for notice in notices], [("input-dropped", "n3")])

    def test_lipsync_catalog_i2v_model_still_needs_image(self):
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "aupload", "fields": {"audio": "https://host/vox.mp3"}},
            {"id": "n2", "type": "lipsync", "fields": {"model": "some/talking-avatar"}},
        ], "links": [{"id": "l1", "from": {"node": "n1", "port": "audio"},
                      "to": {"node": "n2", "port": "audio"}}]},
            catalog=self.AVATAR_CATALOG, **FAST)
        with self.assertRaises(NanoodleError) as ctx:
            wf.run()
        self.assertIn("no image input", str(ctx.exception))
        self.assertEqual(self.mock.requests, [])


class VideoLoraTest(MockedTest):
    """Authored LoRAs ride on tvideo/ivideo/vedit submits — but NOT lipsync
    (play.html passes opts.lora only from those three run()s)."""

    def _complete(self):
        self.mock.script("POST", "/api/generate-video", {"status": 200, "json": {"runId": "r"}})
        self.mock.script("GET", "/api/video/status",
                         video_status("COMPLETED", url="https://cdn/out.mp4", nested=False))

    def test_ltx_lora_rides_on_tvideo_submit(self):
        self._complete()
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "tvideo",
             "fields": {"model": "ltx-2", "prompt": "p",
                        "loraUrl": "https://host/v.safetensors", "loraStrength": "0.8"}}]},
            **FAST)
        wf.run()
        body = self.mock.requests_to("/api/generate-video")[0].json
        self.assertEqual(body["lora_url_1"], "https://host/v.safetensors")
        self.assertEqual(body["lora_scale_1"], 0.8)

    def test_lipsync_never_sends_lora(self):
        self._complete()
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "upload", "fields": {"image": "data:image/png;base64,IMG="}},
            {"id": "n2", "type": "aupload", "fields": {"audio": "data:audio/mpeg;base64,AUD="}},
            {"id": "n3", "type": "lipsync",
             "fields": {"model": "ltx-avatar", "loraUrl": "https://host/v.safetensors"}},
        ], "links": [
            {"id": "l1", "from": {"node": "n1", "port": "image"}, "to": {"node": "n3", "port": "image"}},
            {"id": "l2", "from": {"node": "n2", "port": "audio"}, "to": {"node": "n3", "port": "audio"}},
        ]}, **FAST)
        wf.run()
        body = self.mock.requests_to("/api/generate-video")[0].json
        self.assertFalse([k for k in body if "lora" in k.lower()])


class PollTransportFailureTest(MockedTest):
    def test_transient_poll_transport_failure_is_skipped(self):
        # regression: a network blip on a status GET must NOT abort the paid
        # in-flight job — SPEC-engine: poll failures silently continue
        from nanoodle import NanoodleError
        from nanoodle.transport import default_http
        state = {"fails": 0}

        def flaky(method, url, headers=None, body=None, timeout=None):
            if method == "GET" and "/api/video/status" in url and state["fails"] == 0:
                state["fails"] += 1
                raise NanoodleError("connection reset")
            return default_http(method, url, headers=headers, body=body, timeout=timeout)

        self.mock.script("POST", "/api/generate-video", {"status": 200, "json": {"runId": "r"}})
        self.mock.script("GET", "/api/video/status",
                         video_status("COMPLETED", url="https://cdn/v.mp4"))
        wf = self.wf("video-poll.json", http=flaky, **FAST)
        self.assertEqual(wf.run()["Text→Video"].url, "https://cdn/v.mp4")
        self.assertEqual(state["fails"], 1)   # the blip really happened


if __name__ == "__main__":
    unittest.main()
