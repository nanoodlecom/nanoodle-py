"""🔌 Custom endpoint. The request goes to the graph's URL, never to NanoGPT."""

import contextlib
import os
import shutil
import unittest
from unittest import mock

from tests._util import FAST, MockedTest
from tests.harness import binary_response, chat_response

from nanoodle import MediaRef, NanoodleError, RunError
from nanoodle.endpoint import endpoint_resolve_target, endpoint_url, endpoint_url_ok
from nanoodle.graph import Node


class EndpointUrlTest(unittest.TestCase):
    def test_http_is_local_only_and_credentials_are_refused(self):
        self.assertIs(endpoint_url_ok("https://example.com/v1/chat/completions"), True)
        self.assertIs(endpoint_url_ok("http://127.0.0.1:8787/v1"), True)
        self.assertIs(endpoint_url_ok("http://localhost/x"), True)
        self.assertIs(endpoint_url_ok("http://[::1]:8787/x"), True)
        self.assertIs(endpoint_url_ok("http://10.1.2.3/x"), True)
        self.assertIs(endpoint_url_ok("http://192.168.1.9/x"), True)
        self.assertIs(endpoint_url_ok("http://172.16.0.4/x"), True)
        self.assertIs(endpoint_url_ok("http://169.254.1.1/x"), True)
        self.assertIs(endpoint_url_ok("http://printer.local/x"), True)
        for bad, needle in (
            ("http://example.com/v1", "localhost"),
            ("http://user:pw@127.0.0.1/x", "credentials"),
            ("ftp://127.0.0.1/x", "isn"),
            ("", "URL required"),
        ):
            msg = endpoint_url_ok(bad)
            self.assertIsInstance(msg, str)
            self.assertIn(needle, msg)

    def test_a_url_is_checked_and_asked_in_the_same_spelling(self):
        for url, asked in (
                ("http://127.0.0.1:9/x", "http://127.0.0.1:9/x"),
                ("HTTP://LOCALHOST:9/x?q=1", "http://localhost:9/x?q=1"),
                ("http://127.1:9/x", "http://127.0.0.1:9/x"),
                ("http://2130706433:9/x", "http://127.0.0.1:9/x"),
                ("http://0x7f.0.0.1:9/x", "http://127.0.0.1:9/x"),
                ("http://%6cocalhost:9/x", "http://localhost:9/x"),
                ("http://@127.0.0.1:9/x", "http://127.0.0.1:9/x"),
                ("http:127.0.0.1:9/x", "http://127.0.0.1:9/x"),
                ("http://[0:0::1]:9/a b", "http://[::1]:9/a%20b"),
                ("http://box.local", "http://box.local/"),
                ("https://example.com\\x", "https://example.com/x")):
            with self.subTest(url=url):
                self.assertEqual(endpoint_url(url), asked)

    def test_near_misses_are_refused(self):
        for url in ("http://010.0.0.1/x", "http://1_0.0.0.1/x", "http://example.com\\@127.0.0.1/x",
                    "http://192.168.1.300/x", "http://127.0.0.2/x", "http://0.0.0.0/x", "http://localhost./x",
                    "http://box.local./x", "http://[::ffff:127.0.0.1]/x", "http://u@127.0.0.1/x",
                    "https://u:p@example.com/x", "http://100.64.0.1/x", "ftp://localhost/x", "http://127.0.0.1:99999/x",
                    "http://[::1/x", "https:///", "127.0.0.1:9/x", ""):
            with self.subTest(url=url):
                with self.assertRaises(NanoodleError) as ctx:
                    endpoint_url(url)
                self.assertEqual(ctx.exception.code, "invalid-setting")
                self.assertIsInstance(endpoint_url_ok(url), str)

    def test_choice_path_joins_the_authored_host(self):
        node = Node("e", "endpoint", {"url": "http://127.0.0.1:8787/v1/chat/completions", "mode": "chat"})
        got = endpoint_resolve_target(node, {"url": "/post"})
        self.assertEqual(got, {"url": "http://127.0.0.1:8787/post", "mode": "chat"})
        got = endpoint_resolve_target(node, {"url": "/post", "mode": "image"})
        self.assertEqual(got["url"], "http://127.0.0.1:8787/post")
        self.assertEqual(got["mode"], "image")
        got = endpoint_resolve_target(node, {"mode": "image"})
        self.assertEqual(got["url"], "http://127.0.0.1:8787/v1/chat/completions")
        self.assertEqual(got["mode"], "image")


class EndpointRunTest(MockedTest):
    def reply(self, mode, response, **fields):
        self.mock.script("POST", "/x", response)
        graph = {"nodes": [{"id": "n", "type": "endpoint", "name": "Out", "fields": dict(
            {"url": self.mock.base_url + "/x", "mode": mode, "prompt": "p"}, **fields)}]}
        return self.wf_dict(graph).run()

    def test_links_belong_to_the_endpoint_and_must_be_http(self):
        for link, full in (("files/v.mp4", self.mock.base_url + "/files/v.mp4"),
                           (" //cdn.example/v.mp4 ", "http://cdn.example/v.mp4"),
                           ("https://cdn.example/a/../v .mp4", "https://cdn.example/a/../v .mp4")):     # stays as it is
            self.assertEqual(self.reply("video", {"status": 200, "json": {"url": link}})["Out"].url, full)
        with self.assertRaises(RunError) as ctx:
            self.reply("video", {"status": 200, "json": {"url": "file:///etc/hostname"}})
        self.assertEqual(ctx.exception.result.nodes["n"].code, "download")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
    def test_a_link_to_nanogpt_from_an_endpoint_is_never_asked_for_with_the_key(self):
        # Not by the step itself, and not by a later one that is given the link.
        link = "/api/images/content?id=1"
        self.mock.script("POST", "/x", {"status": 200, "json": {"data": [{"url": self.mock.base_url + link}]}})
        self.mock.script("POST", "/api/v1/decisions", {"status": 200, "json": {
            "answers": {"answer": {"type": "noul", "noul": 0.9}}, "usage": {"cost": 0.001}}})
        self.mock.script("GET", "/api/images/content", {"status": 200, "body": b"junk"})
        graph = {"nodes": [
            {"id": "e", "type": "endpoint", "fields": {"url": self.mock.base_url + "/x", "mode": "image", "prompt": "p"}},
            {"id": "d", "type": "decide", "fields": {"model": "m", "mode": "yesno"}}],
            "links": [{"id": "l", "from": {"node": "e", "port": "image"}, "to": {"node": "d", "port": "img1"}}]}
        with contextlib.suppress(RunError):
            self.wf_dict(graph).run()
        asked = self.mock.requests_to("/api/images/content")
        self.assertTrue(asked)
        self.assertFalse([r for r in asked if "authorization" in r.headers or "x-api-key" in r.headers])

    def test_a_wired_path_cannot_move_the_request_to_another_host(self):
        node = Node("e", "endpoint", {"url": "http://127.0.0.1:8787/v1/x", "mode": "chat"})
        for path, url in (("//evil.example/y", "http://127.0.0.1:8787/evil.example/y"),
                          ("/\\evil.example/y", "http://127.0.0.1:8787/evil.example/y"),
                          ("/a/../b#c?d=1", "http://127.0.0.1:8787/b%23c?d=1"), ("/post;", "http://127.0.0.1:8787/post;")):
            self.assertEqual(endpoint_resolve_target(node, {"url": path})["url"], url)

    def test_a_path_without_a_host_to_join_leaves_the_wired_mode(self):
        self.assertEqual(endpoint_resolve_target(Node("e", "endpoint", {"url": "json", "mode": "video:/post"}), {}),
                         {"url": "json", "mode": "video"})

    def test_json_answers_are_written_as_javascript_writes_them(self):
        for text, out in (('{"data": {"a": 1.0, "b": [], "c": [true, 1e-7, null]}}',
                           '{\n  "a": 1,\n  "b": [],\n  "c": [\n    true,\n    1e-7,\n    null\n  ]\n}'),
                          ('\ufeff{"text": false}', "false"), ('{"data": null}', "")):
            self.assertEqual(self.reply("json", {"status": 200, "body": text})["Out"], out)

    def test_an_answer_without_a_result_has_a_code(self):
        for mode, body in (("chat", "[]"), ("image", "{}"), ("video", "[1]"), ("audio", "{}"), ("json", "{}"),
                           ("chat", "<html>"), ("chat", "")):
            with self.subTest(mode=mode, body=body), self.assertRaises(RunError) as ctx:
                self.reply(mode, {"status": 200, "body": body, "headers": {"Content-Type": "application/json"}})
            self.assertEqual(ctx.exception.result.nodes["n"].code, "empty-result")

    def test_the_submit_limit_covers_endpoints_and_the_cost_is_about_nanogpt_only(self):
        self.mock.script("POST", "/x", dict(chat_response("late"), delay=1))
        wf = self.wf_dict({"nodes": [{"id": "n", "type": "endpoint", "fields": {
            "url": self.mock.base_url + "/x", "mode": "chat", "prompt": "p"}}]}, timeouts={"submit": 0.1})
        with self.assertRaises(RunError) as ctx:
            wf.run()
        self.assertEqual(ctx.exception.result.nodes["n"].code, "timeout")
        self.assertTrue(ctx.exception.result.cost_exact)
        self.assertEqual(len(self.mock.requests), 1)

    def test_chat_does_not_send_the_nanogpt_key(self):
        self.mock.script("POST", "/v1/chat/completions", chat_response("pong", cost_usd=9))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NANOGPT_API_KEY", None)
            wf = self.wf_dict({"nodes": [
                {"id": "e", "type": "endpoint", "name": "Hook", "fields": {
                    "url": self.mock.base_url + "/v1/chat/completions",
                    "mode": "chat", "prompt": "ping", "model": "local",
                    "system": "be brief",
                }},
            ]}, api_key="test-key", **FAST)
            result = wf.run()
        req = self.mock.requests[0]
        self.assertEqual(req.path, "/v1/chat/completions")
        self.assertNotIn("x-api-key", req.headers)
        self.assertNotIn("authorization", req.headers)
        self.assertEqual(req.json["model"], "local")
        self.assertEqual(req.json["messages"][0], {"role": "system", "content": "be brief"})
        self.assertEqual(req.json["messages"][1], {"role": "user", "content": "ping"})
        self.assertEqual(result["Hook"], "pong")
        self.assertEqual(result.cost_usd, 0.0)  # the custom server's price is not NanoGPT's
        self.assertTrue(result.cost_exact)
        self.assertEqual(wf.outputs[0].ports, ["text"])

    def test_choice_path_is_posted_and_auth_is_a_bearer(self):
        self.mock.script("POST", "/post", chat_response("joined"))
        wf = self.wf_dict({"nodes": [
            {"id": "ch", "type": "choice", "fields": {"options": "/post\n/other", "selected": "/post"}},
            {"id": "e", "type": "endpoint", "fields": {
                "url": self.mock.base_url + "/v1/chat/completions",
                "mode": "chat", "prompt": "hi", "auth": "sekrit",
            }},
        ], "links": [
            {"id": "l", "from": {"node": "ch", "port": "text"}, "to": {"node": "e", "port": "url"}},
        ]}, api_key="test-key", **FAST)
        # the authored host survives; only the path came from the Choice
        self.assertTrue(wf.graph.node("e").fields["url"].endswith("/v1/chat/completions"))
        self.assertEqual(wf.run()["Custom endpoint"], "joined")
        req = self.mock.requests_to("/post")[0]
        self.assertEqual(req.headers.get("authorization"), "Bearer sekrit")
        self.assertNotIn("x-api-key", req.headers)
        # a wired url is an input port, so the setting is hidden and the field is untouched
        self.assertFalse(any(s.field == "url" and s.node_id == "e" for s in wf.settings))
        self.assertTrue(wf.graph.node("e").fields["url"].endswith("/v1/chat/completions"))

    def test_image_mode_output_port_and_404_hint(self):
        self.mock.script("POST", "/img",
                         {"status": 200, "json": {"data": [{"url": "https://cdn/out.png"}]}})
        wf = self.wf_dict({"nodes": [
            {"id": "e", "type": "endpoint", "fields": {
                "url": self.mock.base_url + "/img", "mode": "image", "prompt": "a cup",
            }},
        ]}, api_key="", **FAST)
        self.assertEqual(wf.outputs[0].ports, ["image"])
        image = wf.run()["Custom endpoint"]
        self.assertIsInstance(image, MediaRef)
        self.assertEqual(image.url, "https://cdn/out.png")
        body = self.mock.requests_to("/img")[0].json
        self.assertEqual(body["prompt"], "a cup")
        self.assertEqual(body["response_format"], "b64_json")

        self.mock.reset()
        self.mock.script("POST", "/missing",
                         {"status": 404, "json": {"error": "no such route"}})
        wf = self.wf_dict({"nodes": [
            {"id": "e", "type": "endpoint", "fields": {
                "url": self.mock.base_url + "/missing", "mode": "json", "prompt": "x",
            }},
        ]}, api_key="", **FAST)
        with self.assertRaises(RunError) as ctx:
            wf.run()
        self.assertIn("no such route", str(ctx.exception))
        self.assertIn("check the custom endpoint URL", str(ctx.exception))

    def test_choice_mode_publishes_the_resolved_terminal_port(self):
        self.mock.script("POST", "/convert", [
            {"status": 200, "json": {"url": "https://cdn.test/out.mp4"}},
            {"status": 200, "json": {"data": [{"url": "https://cdn.test/out.png"}]}},
            chat_response("converted"),
        ])
        wf = self.wf_dict({"nodes": [
            {"id": "ch", "type": "choice", "name": "Format", "fields": {"options": "chat\nvideo\nimage"}},
            {"id": "e", "type": "endpoint", "name": "Output", "fields": {
                "url": self.mock.base_url + "/convert", "mode": "chat", "prompt": "hi",
            }},
        ], "links": [
            {"id": "l", "from": {"node": "ch", "port": "text"}, "to": {"node": "e", "port": "mode"}},
        ]}, api_key="", **FAST)

        for mode, url in (("video", "https://cdn.test/out.mp4"), ("image", "https://cdn.test/out.png")):
            with self.subTest(mode=mode):
                result = wf.run({"Format": mode})
                self.assertEqual(result.nodes["e"].status, "done")
                self.assertIs(result["Output"], result.nodes["e"].out[mode])
                self.assertIs(result["e"], result["Output"])
                self.assertIsInstance(result["Output"], MediaRef)
                self.assertEqual(result["Output"].url, url)
        self.assertEqual(wf.run({"Format": "chat"})["Output"], "converted")
        self.assertEqual(wf.outputs[0].ports, ["text"])

    def test_only_emitted_endpoint_output_supplies_shared_prompt(self):
        clip = "https://cdn.example/clip.mp4"
        self.mock.script("POST", "/convert", [chat_response("converted text"),
                                              {"status": 200, "json": {"url": clip}}])
        self.mock.script("POST", "/api/v1/chat/completions", chat_response("ok"))
        wf = self.wf_dict({"nodes": [
            {"id": "route", "type": "endpoint", "fields": {
                "url": self.mock.base_url + "/convert", "mode": "chat", "prompt": "convert",
            }},
            {"id": "sink", "type": "llm", "fields": {"model": "m", "prompt": "stored fallback"}},
        ], "links": [
            {"from": {"node": "route", "port": port}, "to": {"node": "sink", "port": "prompt"}}
            for port in ("text", "video")
        ]})
        self.assertEqual(wf.warnings, [])
        self.assertEqual(wf.run()["sink"], "ok")
        self.assertEqual(wf.run(settings={"route.mode": "video"})["sink"], "ok")
        requests = self.mock.requests_to("/api/v1/chat/completions")
        self.assertEqual([req.json["messages"][-1]["content"] for req in requests],
                         ["converted text", clip])

    def test_audio_binary_and_json_mode(self):
        self.mock.script("POST", "/wav", binary_response(b"ID3fake", mime="audio/mpeg"))
        wf = self.wf_dict({"nodes": [
            {"id": "e", "type": "endpoint", "fields": {
                "url": self.mock.base_url + "/wav", "mode": "audio", "prompt": "say hi",
            }},
        ]}, api_key="", **FAST)
        self.assertEqual(wf.outputs[0].ports, ["audio"])
        audio = wf.run()["Custom endpoint"]
        self.assertEqual(audio.bytes(), b"ID3fake")
        self.assertEqual(audio.mime, "audio/mpeg")

        self.mock.script("POST", "/j", {"status": 200, "json": {"data": {"ok": True}}})
        wf = self.wf_dict({"nodes": [
            {"id": "t", "type": "text", "fields": {"text": "wired"}},
            {"id": "e", "type": "endpoint", "fields": {
                "url": self.mock.base_url + "/j", "mode": "json",
            }},
        ], "links": [
            {"id": "l", "from": {"node": "t", "port": "text"}, "to": {"node": "e", "port": "text"}},
        ]}, api_key="", **FAST)
        prompt = [s for s in wf.inputs if s.field == "prompt"]
        self.assertEqual(len(prompt), 1)
        self.assertTrue(prompt[0].optional)
        text = wf.run()["Custom endpoint"]
        self.assertIn('"ok": true', text)
        self.assertEqual(self.mock.requests_to("/j")[0].json, {"text": "wired"})

    def test_a_sound_can_have_a_name_that_only_the_server_knows(self):
        self.mock.script("POST", "/chat", {"status": 200, "json": {"choices": [{"message": {"content": "heard"}}]}})
        for name, kind in (("song-7", "wav"), ("take 2.wav", "wav"), ("file:///srv/song.mp3", "wav"), ("[1", "wav"),
                           ("Data: 7, roughly", "wav"), ("SUQzBAAAAAAAI1RTU0U", "mp3")):
            with self.subTest(name):
                self.mock.requests.clear()
                wf = self.wf_dict({"nodes": [
                    {"id": "t", "type": "text", "fields": {"text": name}},
                    {"id": "e", "type": "endpoint", "fields": {"url": self.mock.base_url + "/chat", "prompt": "what is it?"}},
                ], "links": [
                    {"id": "l", "from": {"node": "t", "port": "text"}, "to": {"node": "e", "port": "audio"}},
                ]}, api_key="", **FAST)
                self.assertEqual(wf.run()["Custom endpoint"], "heard")
                [request] = self.mock.requests_to("/chat")
                self.assertEqual(request.json["messages"][-1]["content"][-1],
                                 {"type": "input_audio", "input_audio": {"data": name, "format": kind}})

    def test_a_key_with_a_character_that_a_header_cannot_hold_is_not_sent(self):
        proxy = {"http_proxy": self.mock.base_url, "no_proxy": ""}
        for key in ("a\x0bb", "a\x00b", "a\x7fb", "a\r\nX-More: 1", "a€"):
            for env in ({"no_proxy": "127.0.0.1"}, proxy):
                with self.subTest(key=key, env=env), mock.patch.dict(os.environ, env), \
                        self.assertRaises(RunError) as ctx:
                    self.reply("json", {"status": 200, "json": {"a": 1}}, auth=key)
                self.assertEqual(ctx.exception.result.nodes["n"].code, "network")
                self.assertNotIn("X-More", str(ctx.exception))
        self.assertEqual(self.mock.requests, [])

    def test_public_http_is_refused_before_a_request(self):
        wf = self.wf_dict({"nodes": [
            {"id": "e", "type": "endpoint", "fields": {
                "url": "http://example.com/v1", "mode": "chat", "prompt": "hi",
            }},
        ]}, api_key="test-key", **FAST)
        with self.assertRaises(NanoodleError) as ctx:       # before the run, so not a RunError
            wf.run()
        self.assertEqual((ctx.exception.code, ctx.exception.node_id), ("invalid-setting", "e"))
        self.assertIn("localhost", str(ctx.exception))
        self.assertEqual(self.mock.requests, [])


if __name__ == "__main__":
    unittest.main()
