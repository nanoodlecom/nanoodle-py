"""The fal-only limits follow the effective PixVerse V7 job, including settings and text wired at run time."""

import json
import unittest

from nanoodle import NanoodleError, Workflow
from nanoodle.transport import HttpResponse

MODEL = "pixverse-v7"
IMAGE = "https://files.example/first.png"
ROW = {"id": MODEL, "supported_parameters": {"parameters": {
    "provider": {"type": "string", "enum": ["auto", "fal"]},
    "mode": {"type": "select", "default": "auto", "options": [{"value": value} for value in
             ("auto", "text-to-video", "image-to-video", "reference-to-video")]},
    "imageUrl": {"type": "string"}, "reference_images": {"type": "array"},
    "reference_videos": {"type": "array"}, "reference_audios": {"type": "array"}}}}


class PixverseTest(unittest.TestCase):
    def submit(self, kind="tvideo", prompt="Move", opts=None, wires=None, writers=None, row=ROW, unrelated=False):
        """Text steps are known at preflight. Only the mock chat replies can fill the writers' wires."""
        nodes = [{"id": "job", "type": kind, "fields": {
            "model": MODEL, "prompt": prompt, "modelOpts": {"provider": "fal", **(opts or {})}}}]
        links = []
        if unrelated:
            nodes.insert(0, {"id": "writer", "type": "llm", "fields": {"model": "chat", "prompt": "other"}})
        for port, value in {**(wires or {}), **(writers or {})}.items():
            if port in (writers or {}):
                nodes.append({"id": port, "type": "llm", "fields": {"model": "chat", "prompt": port}})
            else:
                nodes.append({"id": port, "type": "text", "fields": {"text": value}})
            links.append({"from": {"node": port, "port": "text"}, "to": {"node": "job", "port": port}})
        self.requests, self.jobs = [], []

        def http(method, url, body=None, **kwargs):
            self.requests.append(url)
            if url.endswith("/chat/completions"):
                key = json.loads(body)["messages"][-1]["content"]
                reply = {"choices": [{"message": {"content": (writers or {}).get(key, "Other")}}]}
            elif url.endswith("/generate-video"):
                self.jobs.append(json.loads(body))
                reply = {"runId": "r"}
            else:
                self.assertTrue(url.endswith("/video/status?requestId=r"))
                reply = {"status": "COMPLETED", "output": {"url": "https://files.example/done.mp4"}}
            return HttpResponse(200, {"content-type": "application/json"}, json.dumps(reply).encode())

        Workflow.from_dict({"nodes": nodes, "links": links}, api_key="test-key", base_url="https://api.example",
                           http=http, catalog={"video": [row] if row else []}, poll_intervals={"video": 0.001}).run()
        self.assertEqual(len(self.jobs), 1)
        return self.jobs[0]

    def refused(self, code="unsupported-model-input", **options):
        with self.assertRaises(NanoodleError) as caught:
            self.submit(unrelated=True, **options)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.requests, [])

    def test_the_utf8_limit_counts_the_trimmed_prompt_the_step_will_send(self):
        for text in ("x" * 2048, "é" * 1024, "🎥" * 512):
            with self.subTest(first=text[0]):
                request = self.submit(prompt="  " + text + "\n", opts={"prompt": "ignored", "model": "stale"})
                self.assertEqual((request["prompt"], request["model"]), (text, MODEL))
                self.refused(prompt=text + "!")
                self.refused(wires={"prompt": text + "!"})
        self.refused(code="missing-input", kind="ivideo", prompt=" ", wires={"image": IMAGE})
        self.assertEqual(self.submit(prompt="x" * 3000, wires={"prompt": " Short "})["prompt"], "Short")

    def test_references_are_for_auto_including_saved_aliases_and_unlisted_rows(self):
        for key in ("reference_images", "referenceImages", "images", "image_urls", "reference_videos", "videos",
                    "referenceVideos", "video_urls", "videoUrl", "videoDataUrl", "reference_audios", "audios",
                    "referenceAudios", "audio_urls", "audioUrl", "audioDataUrl", "last_image"):
            with self.subTest(key=key):
                self.refused(opts={key: [IMAGE]})
        for port in ("ref1", "refvideo2", "refaudio3"):
            with self.subTest(port=port):
                self.refused(wires={port: IMAGE}, row=None)
        self.refused(kind="lipsync", wires={"image": IMAGE, "audio": "https://files.example/voice.wav"})
        self.assertEqual(self.submit(opts={"images": []})["provider"], "fal")

    def test_a_single_starting_image_and_the_effective_job(self):
        for key in ("imageUrl", "image_url", "image", "imageDataUrl"):
            with self.subTest(key=key):
                request = self.submit(opts={key: IMAGE, "provider": " FAL ", "mode": " Image-To-Video "})
                self.assertEqual((request["provider"], request["mode"], request[key]), ("fal", "image-to-video", IMAGE))
        self.refused(opts={"image": [IMAGE]})
        self.refused(opts={"image_url": IMAGE, "imageUrl": IMAGE})
        self.refused(opts={"mode": "text-to-video", "image": IMAGE})
        self.refused(kind="ivideo", opts={"mode": "text-to-video"}, wires={"image": IMAGE})
        body = self.submit(kind="ivideo", opts={"imageUrl": "stale", "image": "stale"}, wires={"image": IMAGE})
        self.assertEqual(body["imageDataUrl"], IMAGE)
        self.assertNotIn("imageUrl", body)
        self.assertNotIn("image", body)

    def test_empty_starts_are_omitted_and_unlisted_extra_ports_are_refused(self):
        opts = {"image": "  ", "imageUrl": None, "imageDataUrl": [], "mode": "text-to-video"}
        body = self.submit(opts=opts)
        self.assertTrue(set(body).isdisjoint({"image", "imageUrl", "imageDataUrl"}))
        self.refused(opts={"image": " ", "mode": "image-to-video"})
        self.refused(wires={"presenter_audio": "https://files.example/voice.wav"}, row=None)
        self.refused(kind="ivideo", wires={"image": IMAGE, "middle1": IMAGE}, row=None)

    def test_provider_wire_wins_over_both_known_and_pending_options(self):
        for pending in (False, True):
            for provider, other in (("fal", "auto"), ("auto", "fal")):
                wires = {"ref1": IMAGE, "modelOpts.provider": provider}
                writers = {}
                target = writers if pending else wires
                target["modelOpts"] = json.dumps({"provider": other})
                with self.subTest(provider=provider, pending=pending):
                    if provider == "fal":
                        self.refused(wires=wires, writers=writers, opts={"provider": other})
                    else:
                        body = self.submit(wires=wires, writers=writers, opts={"provider": other})
                        self.assertEqual((body["provider"], body["reference_images"]), ("auto", [IMAGE]))
        # Only the provider survives. A stale mode from the saved object cannot rule out a valid reply.
        body = self.submit(opts={"mode": "reference-to-video", "images": [IMAGE]},
                           wires={"modelOpts.provider": "fal"}, writers={"modelOpts": '{"provider":"auto"}'})
        self.assertEqual(body["provider"], "fal")
        self.assertNotIn("images", body)
        self.assertNotIn("mode", body)

    def test_pending_provider_or_prompt_is_checked_after_the_writer_replies(self):
        for port, auto, fal in (("modelOpts.provider", "auto", "fal"),
                                ("modelOpts", '{"provider":"auto"}', '{"provider":"fal"}')):
            with self.subTest(port=port):
                request = self.submit(wires={"ref1": IMAGE}, writers={port: auto}, prompt="🎥" * 513)
                self.assertEqual((request["provider"], request["reference_images"]), ("auto", [IMAGE]))
                with self.assertRaisesRegex(NanoodleError, "one starting image"):
                    self.submit(opts={"provider": "auto"}, wires={"ref1": IMAGE}, writers={port: fal})
                self.assertEqual(self.jobs, [])
                self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.submit(prompt="x" * 3000, writers={"prompt": "Nod"})["prompt"], "Nod")
        with self.assertRaisesRegex(NanoodleError, "2048 UTF-8 bytes"):
            self.submit(writers={"prompt": "é" * 1025})
        self.assertEqual(self.jobs, [])
        self.assertEqual(len(self.requests), 1)
