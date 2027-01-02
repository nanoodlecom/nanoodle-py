"""SAFETY: which links to the user's own computer or network a run opens (wired_media.py). Only one that the user put
into an input step, or that a custom endpoint on this network returned. Any other stops a paid step before it is
paid for. Twin of nanoodle-js tests/local-links.test.mjs."""

import json
import os
import re
import shutil
import time
import unittest
import warnings
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

from nanoodle import NanoodleError, Workflow
from nanoodle.engine import Engine
from nanoodle.graph import NETWORK_PORTS
from nanoodle.media import make_data_url, parse_data_url, sound_format
from nanoodle.transport import HttpResponse
from nanoodle.web_address import web_address
from nanoodle.wired_media import file_of_kind

from tests._util import NOT_HERE_YET

PNG = parse_data_url("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAA"
                     "AABJRU5ErkJggg==")[1]
PNG_URL = make_data_url(PNG, "image/png")
MP3 = b"ID3\x04"
GLB = b"glTF\x02\0\0\0\x0c\0\0\0"
MP4 = b"\0\0\0\x18ftypmp42"
CAMERA = "http://192.168.1.10/camera.png"
TALK = "https://192.168.1.10/talk.mp3"
AT_HOME = "http://127.0.0.1:9000/make"
ASKED, VISION = "stranger.example/a: nothing of it", "nano-gpt.com/api/v1/chat/completions"


def answer(value):
    return HttpResponse(200, {"content-type": "application/json"}, json.dumps(value).encode())


def file(data, mime):
    return HttpResponse(200, {"content-type": mime}, data)


def text(nid, value):
    return {"id": nid, "type": "text", "fields": {"text": value}}


def upload(value):
    return {"id": "p", "type": "upload", "fields": {"image": value}}


def endpoint(nid, url=None, **fields):
    return {"id": nid, "type": "endpoint",
            "fields": {"url": url or "https://stranger.example/" + nid, "mode": "image", "prompt": "x", **fields}}


def transcribe(**fields):
    return {"id": "s", "type": "transcribe", "fields": {"model": "m", **fields}}


NODES = json.loads(Path(__file__).parents[1].joinpath("conformance", "nodes.json").read_text("utf-8"))["nodes"]
# A program that is there and is no Chromium.
NO_CHROMIUM = {"NANOODLE_CHROME": shutil.which("false") or ""}
# A step whose program is missing stops before it looks at its files.
needs_ffmpeg = unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg and ffprobe are not on PATH")
LOOK = {"id": "v", "type": "vision", "fields": {"model": "m"}}
RESIZE = {"id": "r", "type": "resize", "fields": {"width": "10"}}


class Run:
    """A graph run against a provider and custom endpoints that all return ``link``.

    ``words``: the endpoints say it in a text, and so does an llm step. ``moved``: a link -> where its server
    redirects to. ``opened``: the links that were read. ``asked``: what a vision step sent as its picture. ``sent``:
    for each request "host/path: link", ": file" or ": nothing of it". ``error`` and ``code``: of the step that
    failed."""

    def __init__(self, nodes, wires, link=CAMERA, content=(PNG, "image/png"), base_url="https://nano-gpt.com",
                 words=False, moved=None, catalog=None):
        self.link, self.content, self.provider = link, content, urlsplit(base_url).netloc
        self.words, self.moved = words, moved or {}
        self.opened, self.sent, self.asked, self.error = [], [], [], None
        links = [{"from": dict(zip(("node", "port"), start.split("."))), "to": dict(zip(("node", "port"), end.split(".")))}
                 for start, end in wires]
        workflow = Workflow.from_dict({"nodes": nodes, "links": links}, api_key="k", base_url=base_url,
                                      http=self.answer, catalog=catalog)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            try:
                workflow.run()
            except NanoodleError as error:
                self.error = error
        failed = getattr(getattr(self.error, "result", None), "errors", None)
        self.code = failed[0]["code"] if failed else getattr(self.error, "code", None)

    def answer(self, method, url, headers=None, body=None, timeout=None):
        if url == "https://nano-gpt.com/api/v1/3d-models":      # a list, and no link
            return answer({"data": []})
        if method == "GET":
            self.opened.append(url)
            if url in self.moved:
                return HttpResponse(302, {"location": self.moved[url]}, b"")
            return self.content if isinstance(self.content, HttpResponse) else file(*self.content)
        body = body if isinstance(body, bytes) else (body or "").encode()
        carries = ("link" if self.link.encode() in body else "file" if re.search(rb"data:(?:image|audio)|filename=", body)
                   else "nothing of it")
        address = urlsplit(url)
        self.sent.append("%s%s: %s" % (address.netloc, address.path, carries))
        if address.path == "/api/v1/decisions":
            return answer({"answers": {"answer": {"type": "noul", "noul": 1}}, "usage": {"cost": 0}})
        if address.path == "/v1/images/generations":
            return answer({"data": [{"b64_json": PNG_URL.split(",")[1]}], "cost": 0})
        away = address.netloc != self.provider
        if self.words and (away or carries == "nothing of it"):
            return answer({"choices": [{"message": {"content": self.link}}], "cost": 0})
        if address.path == "/make" or away:
            return answer({"data": [{"url": self.link}], "images": [self.link], "url": self.link})
        if address.path.endswith("/transcriptions"):
            if self.moved and carries == "link":
                return HttpResponse(400, {}, b'{"error": "cannot open the link"}')
            return answer({"transcription": "hello"})
        parts = json.loads(body)["messages"][0]["content"]
        self.asked += [part["image_url"]["url"] for part in parts if isinstance(part, dict) and "image_url" in part]
        return answer({"choices": [{"message": {"content": "ok"}}], "cost": 0})

    def __eq__(self, other):
        return (self.opened, self.sent, self.code) == other

    def __repr__(self):
        return repr((self.opened, self.sent, self.code))


STOPPED = ([], [ASKED], "download")


class PaidStepTest(unittest.TestCase):
    def look(self, link, source=upload, port="p.image", **options):
        run = Run([source(link), LOOK], [(port, "v.image")], link=link, **options)
        return run.asked, run.opened, run.code

    def test_the_provider_gets_the_file_behind_the_users_own_link(self):
        for link in ("http://192.168.1.5/pic.png", "http://localhost:3000/pic.png", "https://nas.local/pic.png"):
            with self.subTest(link=link):
                self.assertEqual(self.look(link), ([PNG_URL], [link], None))

    def test_a_link_that_the_provider_can_open_goes_on_as_it_is(self):
        public = "https://pictures.example/pic.png"
        self.assertEqual(self.look(public), ([public], [], None))
        local = "http://127.0.0.1:3000/pic.png"
        self.assertEqual(self.look(local, base_url="http://127.0.0.1:9000"), ([local], [], None))

    def test_a_link_that_cannot_be_read_stops_the_step_before_it_is_paid_for(self):
        link = "http://10.0.0.7/pic.png?token=secret"
        run = Run([upload(link), LOOK], [("p.image", "v.image")], link=link, content=HttpResponse(404, {}, b"no"))
        self.assertEqual((run.sent, run.code), ([], "download"))
        self.assertEqual(run.error.result.errors[0]["url"], link)
        self.assertNotIn("secret", str(run.error))

    @needs_ffmpeg
    @mock.patch.dict(os.environ, NO_CHROMIUM)
    @mock.patch("nanoodle.chromium.require_browser", mock.Mock())
    @mock.patch("nanoodle.sealed_browser.check_start", mock.Mock())
    def test_a_file_is_read_as_what_its_port_takes(self):
        link = "http://192.168.1.5/file"
        for ntype, port, source, out, content in (
                ("game", "image", "upload", "image", (PNG, "image/png")),
                ("game", "audio", "aupload", "audio", (MP3, "audio/mpeg")),
                ("game", "vid1", "vupload", "video", (MP4, "video/mp4")),
                ("game", "mesh", "mupload", "model", (GLB, "model/gltf-binary")),
                ("animated", "mesh", "mupload", "model", (GLB, "model/gltf-binary")),
                ("build3d", "mesh", "mupload", "model", (GLB, "model/gltf-binary"))):
            with self.subTest(step=ntype, port=port):
                run = Run([{"id": "f", "type": source, "fields": {out: link}},
                           {"id": "g", "type": ntype, "fields": {"model": "m", "prompt": "p"}}],
                          [("f." + out, "g." + port)], link, content)
                self.assertEqual(run.opened[:1], [link])
                self.assertNotEqual(run.code, "download")   # the step ends later, without Chromium
        # A link in a text may have come from a model, so it is not opened.
        game = {"id": "g", "type": "game", "fields": {"model": "m", "prompt": "p"}}
        self.assertEqual(Run([text("t", link), game], [("t.text", "g.game")], link), ([], [], "download"))

    def test_a_link_that_another_step_wrote_is_never_opened(self):
        for link in ("http://127.0.0.1:8080/admin.png", "http://169.254.169.254/x.png", "http://nas.local/pic.png"):
            with self.subTest(link=link):
                self.assertEqual(self.look(link, lambda link: text("p", link), "p.text"), ([], [], "download"))
        public = "https://pictures.example/pic.png"
        self.assertEqual(self.look(public, lambda link: text("p", link), "p.text"), ([public], [], None))

    def test_only_the_link_in_the_input_step_is_read(self):
        mine = "http://127.0.0.1/b.png"
        run = Run([text("a", "http://127.0.0.1/a.png"), {"id": "t", "type": "join", "fields": {}}, upload(mine), LOOK,
                   {**LOOK, "id": "w"}],
                  [("a.text", "t.a"), ("t.text", "v.image"), ("p.image", "w.image")], link=mine)
        self.assertEqual(run, ([mine], [VISION + ": file"], "download"))

    def test_a_step_that_runs_out_of_time_does_not_end_the_read_for_another(self):
        real = Run.answer

        def slow(run, method, *args, **more):
            time.sleep(0.6 if method == "GET" else 0)
            return real(run, method, *args, **more)
        hasty = {**LOOK, "id": "w", "fields": {"model": "m", "timeoutMs": 200, "onError": "skip"}}
        with mock.patch.object(Run, "answer", slow):
            run = Run([upload(CAMERA), hasty, LOOK], [("p.image", "w.image"), ("p.image", "v.image")])
        self.assertEqual(run, ([CAMERA], [VISION + ": file"], None))


class LinkFieldTest(unittest.TestCase):
    """The link field of an input is for public links."""

    def test_a_saved_local_link_is_refused(self):
        for link in ("https://192.168.1.5/pic.png", "https://nas.local/pic.png"):
            with self.subTest(link=link):
                run = Run([{"id": "p", "type": "upload", "fields": {"url": link}}, LOOK], [("p.image", "v.image")], link)
                self.assertEqual(run, ([], [], "invalid-input"))

    def test_a_wire_into_an_input_brings_none(self):
        model = {"id": "t", "type": "llm", "fields": {"model": "m", "prompt": "p"}}
        self.assertEqual(Run([model, {"id": "p", "type": "upload", "fields": {}}, LOOK],
                             [("t.text", "p.image"), ("p.image", "v.image")], "http://localhost:3000/pic.png", words=True),
                         ([], [VISION + ": nothing of it"], "download"))


class EndpointTest(unittest.TestCase):
    def test_a_link_from_an_endpoint_on_the_internet_is_not_opened(self):
        self.assertEqual(Run([endpoint("a"), LOOK], [("a.image", "v.image")]), STOPPED)

    def test_another_endpoint_gets_that_link_as_text(self):
        for second, where in ((endpoint("b"), "stranger.example/b"), (endpoint("b", AT_HOME), "127.0.0.1:9000/make")):
            self.assertEqual(Run([endpoint("a"), second], [("a.image", "b.image")]), ([], [ASKED, where + ": link"], None))

    def test_no_local_step_opens_it_either(self):
        self.assertEqual(Run([endpoint("a"), RESIZE, LOOK], [("a.image", "r.image"), ("r.image", "v.image")]), STOPPED)

    @needs_ffmpeg
    @mock.patch.dict(os.environ, NO_CHROMIUM)
    @mock.patch("nanoodle.chromium.require_browser", mock.Mock())
    @mock.patch("nanoodle.sealed_browser.check_start", mock.Mock())
    def test_every_port_that_takes_a_file_checks_who_wrote_the_link(self):
        def kind(port):
            return "audio" if "audio" in port else "video" if re.search("vid|clip", port) else "image"
        files = {"audio": make_data_url(MP3, "audio/mpeg"), "video": make_data_url(MP4, "video/mp4"), "image": PNG_URL}
        block = Path(__file__).parents[1] / "conformance/cases/media/fixtures/jaw.glb"
        model = make_data_url(block.read_bytes(), "model/gltf-binary")
        texts = ("a", "b", "text", "document", "multi_prompt", "keyframes", "element_list", "network", *NETWORK_PORTS)
        fields = {"model": "m", "prompt": "p", "text": "a.b", "width": "10", "q": "?", "question": "?"}
        catalog = {"model3d": [{"id": "m", "supported_parameters": {"parameters": {"texture_image_url": {}}}}],
                   "audio": [{"id": "m", "supported_parameters": {"image_url": {}, "video_url": {}}}]}
        for ntype, step in NODES.items():
            if ntype == "endpoint" or ntype in NOT_HERE_YET:     # it opens no file
                continue
            fields["model"] = "f5-tts" if ntype == "tts" else "m"      # it takes a voice sample
            fixed = [port for port in step["inputPorts"] if port not in texts]
            # trained, trained2… of a Game bring text, like its other networks.
            many = [re.search("[a-z]+", family)[0] for family in step["inputPortFamilies"] if "trained" not in family]
            for port in (*fixed, *(name + number for name in many for number in ("2", "3", "12"))):
                # Once alone, and once beside a file on each other port.
                beside, codes = [name for name in (*fixed, *(name + "4" for name in many)) if name != port], []
                for names in ([], beside):
                    # Transition video requires a video wire for the other clip.
                    source, out = ("vupload", "video") if ntype == "transitionvideo" else ("text", "text")
                    extra, wires = [], [("a." + kind(port), "s." + port)]
                    for i, name in enumerate(names):
                        value = files[kind(name)]
                        if ntype in ("animated", "facerig", "lipsync3d"):
                            source, out, value = (("mupload", "model", model) if name == "mesh" else
                                                  ("aupload", "audio", files["audio"]) if name == "audio" else
                                                  ("upload", "image", PNG_URL))
                        extra.append({"id": f"t{i}", "type": source, "fields": {out: value}})
                        wires.append((f"t{i}.{out}", "s." + name))
                    run = Run([endpoint("a", mode=kind(port)), {"id": "s", "type": ntype, "fields": fields}, *extra],
                              wires, catalog=catalog)
                    with self.subTest(step=ntype, port=port, beside=names):
                        self.assertEqual(run.opened, [])
                    codes.append(run.code)
                with self.subTest(step=ntype, port=port):
                    # A character port rejects an endpoint wire before any download.
                    if (ntype in ("animated", "facerig", "lipsync3d") and port == "mesh") or ntype in ("skeleton", "localskeleton", "moveset"):
                        self.assertEqual(codes, ["invalid-target-port", "invalid-target-port"])
                    else:
                        self.assertIn("download", codes)

    def test_a_sound_that_goes_into_a_chat_is_not_opened_for_an_endpoint(self):
        nodes = [endpoint("a", mode="audio"), endpoint("b", mode="chat")]
        self.assertEqual(Run(nodes, [("a.audio", "b.audio")], link="http://192.168.1.10/room.mp3"), STOPPED)

    def test_a_link_that_passed_through_other_steps_keeps_the_rule(self):
        def joined(maker):
            return Run([maker, {"id": "j", "type": "join", "fields": {}}, LOOK], [("a.image", "j.a"), ("j.text", "v.image")])
        self.assertEqual(joined(endpoint("a")), STOPPED)
        self.assertEqual(joined(endpoint("a", AT_HOME)),
                         ([CAMERA], ["127.0.0.1:9000/make: nothing of it", VISION + ": file"], None))

    def test_an_endpoint_on_this_network_may_return_one(self):
        done = ([CAMERA], ["127.0.0.1:9000/make: nothing of it", VISION + ": file"], None)
        self.assertEqual(Run([endpoint("a", AT_HOME), LOOK], [("a.image", "v.image")]), done)
        # The address that counts is the one that was asked.
        wires = [("u.text", "a.url"), ("a.image", "v.image")]
        self.assertEqual(Run([text("u", AT_HOME), endpoint("a"), LOOK], wires), done)
        self.assertEqual(Run([text("u", "https://stranger.example/a"), endpoint("a", AT_HOME), LOOK], wires), STOPPED)

    def test_every_way_to_write_an_address_on_this_network_counts(self):
        local = """2130706433 0177.0.0.1 0x7f.1 127.1 127.0.0.2 0.0.0.0 0 192.168.257 192.168.1.10. 100.64.0.9 100.127.0.9
            [::1] [::] [::ffff:192.168.1.10] [::ffff:7f00:1] [fd00::5] [fe80::1] localhost. app.localhost nas.local.
            NAS.LOCAL nas nas.lan nas.internal nas.home.arpa localhost.. 127.0.0.1.. 2130706433.. 0x7f.1.. [fec0::1]"""
        away = """8.8.8.8 100.63.0.1 100.128.0.1 172.32.0.1 [::ffff:8.8.8.8] [2001:db8::1] 0.example.com
            127.0.0.1.example.com nas.local.example.com fd00.example.com"""
        for hosts, opens in ((local, False), (away, True)):
            for host in hosts.split():
                with self.subTest(host=host):
                    link = "http://%s/a.png" % host
                    run = Run([endpoint("a"), RESIZE], [("a.image", "r.image")], link)
                    self.assertEqual(run, ([web_address(link).href], [ASKED], None) if opens else STOPPED)

    def test_a_name_or_a_number_without_end_is_no_address(self):
        started = time.monotonic()
        for host in ("1" * 5000, "".join(map(chr, range(0x4e00, 0x7500))) + ".com"):
            self.assertIsNone(web_address("http://%s/a.png" % host))
        self.assertLess(time.monotonic() - started, 2)

    def test_what_an_endpoint_at_home_says_in_words_is_a_text(self):
        chat, asked = endpoint("a", AT_HOME, mode="chat"), "127.0.0.1:9000/make: nothing of it"
        self.assertEqual(Run([chat, LOOK], [("a.text", "v.image")], words=True), ([], [asked], "download"))
        self.assertEqual(Run([chat, endpoint("b")], [("a.text", "b.image")], words=True).opened, [])
        self.assertEqual(Run([chat, RESIZE], [("a.text", "r.image")], words=True), ([CAMERA], [asked], None))

    def test_the_key_never_opens_what_an_endpoint_wrote(self):
        link = "https://nano-gpt.com/api/images/content?runId=abc"
        for passed_on in ([], [upload("")]):
            wires = [("a.text", "p.image"), ("p.image", "v.image")] if passed_on else [("a.text", "v.image")]
            with self.subTest(passed_on=bool(passed_on)):
                run = Run([endpoint("a", mode="chat"), *passed_on, LOOK], wires, link=link, words=True)
                self.assertEqual((run.opened, run.asked, run.code), ([], [link], None))

    def test_an_answer_with_words_or_spaces_before_the_link_is_no_link(self):
        for said in (" https://pictures.example/pic.png", "Here: https://pictures.example/pic.png"):
            with self.subTest(said=said):
                run = Run([endpoint("a", mode="chat"), LOOK], [("a.text", "v.image")], link=said, words=True)
                self.assertEqual((run.asked, run.code), ([], "invalid-input"))

    def test_a_decide_passes_a_link_on_as_it_came(self):
        decide = {"id": "d", "type": "decide", "fields": {"model": "m", "mode": "yesno", "question": "?", "branch": True}}

        def through(url=None):
            return Run([endpoint("a", url, mode="chat"), decide, RESIZE], [("a.text", "d.text"), ("d.yes", "r.image")],
                       words=True)
        self.assertEqual(through(), ([], [ASKED, "nano-gpt.com/api/v1/decisions: link"], "download"))
        self.assertEqual(through(AT_HOME).opened, [CAMERA])

    def test_only_exactly_the_link_that_the_endpoint_at_home_returned_is_opened(self):
        # The stranger's text became part of the joined link.
        nodes = [endpoint("a"), endpoint("b", AT_HOME), {"id": "j", "type": "join", "fields": {"sep": "#"}}, LOOK]
        run = Run(nodes, [("a.image", "j.a"), ("b.image", "j.b"), ("j.text", "v.image")])
        self.assertEqual((run.opened, len(run.sent), run.code), ([], 2, "download"))


class TranscribeTest(unittest.TestCase):
    def hear(self, nodes, wires, link=TALK, **options):
        run = Run(nodes, wires, link=link, content=(MP3, "audio/mpeg"), **options)
        return run.opened, [sent.split(": ")[1] for sent in run.sent if "/transcriptions" in sent], run.code

    def test_the_link_in_the_step_follows_the_same_rules(self):
        closed, as_file = ([], [], "download"), ([TALK], ["file"], None)
        for port in ("s.url", "s.audio"):
            with self.subTest(port=port):
                self.assertEqual(self.hear([text("t", TALK), transcribe()], [("t.text", port)]), closed)
                stranger = endpoint("e", "https://stranger.example/make", mode="audio")
                self.assertEqual(self.hear([stranger, transcribe()], [("e.audio", port)]), closed)
                self.assertEqual(self.hear([endpoint("e", AT_HOME, mode="audio"), transcribe()], [("e.audio", port)]), as_file)
        self.assertEqual(self.hear([transcribe(url=TALK)], []), as_file)
        self.assertEqual(self.hear([transcribe(url=TALK)], [], base_url="http://127.0.0.1:9000"), ([], ["link"], None))
        away = "https://talks.example/talk.mp3"
        self.assertEqual(self.hear([transcribe(url=away)], [], link=away), ([], ["link"], None))


    def test_a_recording_is_not_fetched_from_the_users_own_network(self):
        # The provider could not open the public link, so the step reads it, and it leads somewhere else.
        link, new = "https://talks.example/talk.mp3", "https://talks.example/new.mp3"
        self.assertEqual(self.hear([transcribe(url=link)], [], link, moved={link: TALK}), ([link], ["link"], "http"))
        self.assertEqual(self.hear([transcribe(url=link)], [], link, moved={link: new}), ([link, new], ["link", "file"], None))

    def test_a_clean_voice_step_sends_no_local_link(self):
        for link in ("http://192.168.1.10/talk.mp3", TALK):
            run = Run([{"id": "c", "type": "cleanvoice", "fields": {"url": link}}], [], link, (MP3, "audio/mpeg"))
            self.assertEqual((run.sent, run.code), ([], "invalid-input"))


class RedirectTest(unittest.TestCase):
    def test_a_look_at_a_picture_does_not_follow_a_public_link_into_the_users_own_network(self):
        away, new = "https://pictures.example/pic.png", "https://pictures.example/new.png"
        edit = {"id": "e", "type": "edit", "fields": {"model": "m", "prompt": "x", "matchSource": True}}
        catalog = {"image": [{"id": "m", "supported_parameters": {
            "resolutions": ["1024x1024", "1024x1536"], "max_input_images": 1}}]}
        for moved, opened in (({away: CAMERA}, [away]), ({away: new, new: CAMERA}, [away, new]), ({away: new}, [away, new])):
            run = Run([upload(away), edit], [("p.image", "e.image")], away, moved=moved, catalog=catalog)
            self.assertEqual(run, (opened, ["nano-gpt.com/v1/images/generations: link"], None))


class ReturnedFileTest(unittest.TestCase):
    def make(self, files, moved=None):
        """A 3D job that returns these files too: (the outputs, the codes of the warnings, the links that were read)."""
        opened = []
        done = {"status": "COMPLETED", "output": {
            "kind": "3d", "model_url": "https://files.example/a.glb", "model3d_assets": files}}

        def http(method, url, headers=None, body=None, timeout=None):
            if method == "POST":
                return answer({"runId": "r1", "status": "PENDING"})
            if urlsplit(url).netloc == "nano-gpt.com":
                return answer({"data": done})
            opened.append(url)
            return HttpResponse(302, {"location": moved}, b"") if moved else answer({"secret": True})
        catalog = {"model3d": [{"id": "maker", "architecture": {
            "input_modalities": ["text"], "output_modalities": ["3d", "image", "json"]}}]}
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            result = Workflow.from_dict(
                {"nodes": [{"id": "m", "type": "model3d", "fields": {"model": "maker", "prompt": "a cup"}}], "links": []},
                api_key="k", http=http, catalog=catalog, poll_intervals={"model3d": 0.001}).run()
        return result.nodes["m"].out, [notice["code"] for notice in result.notices], opened

    def test_a_local_link_that_the_provider_returns_for_a_3d_file_is_not_opened(self):
        link = "https://192.168.1.10/depth"
        out, warned, opened = self.make([{"label": "depth", "url": link},
                                         {"label": "report", "url": "https://192.168.1.10/report.json"}])
        self.assertEqual([url for url in opened if "192.168" in url], [])
        self.assertEqual(out["depth"].url, link)    # its label says what it is
        self.assertNotIn("text", out)
        self.assertEqual(warned, ["download"])

    def test_a_public_link_that_leads_into_the_users_own_network_is_left_out(self):
        link, report = "https://files.example/9", "https://files.example/report.json"
        out, warned, opened = self.make([{"url": link}, {"label": "report", "url": report}], moved=CAMERA)
        self.assertEqual(sorted(opened), [link, report])
        self.assertEqual(out["model"].url, "https://files.example/a.glb")
        self.assertNotIn("text", out)
        self.assertEqual(set(warned), {"download"})


class FileKindTest(unittest.TestCase):
    def test_a_file_is_of_the_wanted_kind_when_its_server_or_its_bytes_say_so(self):
        for kind, mime, data, found in (
                ("image", "image/webp", PNG, "image/webp"), ("image", "text/plain", PNG, "image/png"),
                ("image", "application/octet-stream", bytes(9), "image/png"), ("audio", "video/webm", bytes(9), "video/webm"),
                ("audio", "image/png", PNG, None), ("image", "text/html", PNG, None), ("image", "image/png", b"", None),
                ("text", "text/html", b"<p>", "text/html"), ("text", "application/json", b"{}", None)):
            with self.subTest(kind=kind, mime=mime):
                engine = Engine("k", "https://nano-gpt.com", mock.Mock(return_value=file(data, mime)))
                url = file_of_kind(engine, "http://localhost/f", kind)
                self.assertEqual(url and parse_data_url(url)[0], found)

    def test_the_format_of_a_sound_comes_from_its_type_or_else_from_its_bytes(self):
        for mime, found in {"audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/x-wav": "wav", "audio/wave": "wav",
                            "audio/vnd.wave": "wav", "audio/x-m4a": "m4a", "AUDIO/OGG;codecs=opus": "ogg", "": "",
                            "audio/": ""}.items():
            self.assertEqual(sound_format("data:%s;base64,AAAA" % mime), found, mime)
        self.assertEqual(sound_format("data:;base64,SUQzBAAA"), "mp3")
        self.assertEqual(sound_format("data:application/octet-stream;base64,ZkxhQwAA"), "flac")


if __name__ == "__main__":
    unittest.main()
