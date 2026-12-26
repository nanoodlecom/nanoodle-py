"""Public links in input steps, and where a download may lead. The kit pins the runs
(conformance/cases/interface/public-links.json)."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nanoodle import NanoodleError, Workflow
from nanoodle.public_link import checked_link
from nanoodle.transport import HttpResponse, download_to_file, follow_download
from nanoodle.web_address import web_address

FULL = "Use a full link that starts with https://."
OWN = "Only your own computer or network can open this link. Use a public one."
LINK = "https://files.example/a?sig=1"


def refusal(link):
    try:
        return checked_link(link)
    except NanoodleError as error:
        return "%s: %s" % (error.code, error)


class CheckedLinkTest(unittest.TestCase):
    def test_it_is_spelled_as_a_browser_does(self):
        for link in ("https://files.example/a.mp4?sig=a%2Fb&exp=1", "https://93.184.216.34/a.mp4", "https://172.32.0.1/a.mp4",
                     "https://100.128.0.1/a.mp4", "https://[2606:4700::1111]/a.mp4", "https://localhost.example/a.mp4",
                     "https://fc.example/a.mp4", "https://127.example/a.mp4"):
            self.assertEqual(checked_link(link), link)
        self.assertEqual(checked_link(" HTTPS://Files.Example:443/a b.mp4\n"), "https://files.example/a%20b.mp4")
        self.assertEqual(checked_link("https:\\\\bücher.example\\x\\..\\é"), "https://xn--bcher-kva.example/%C3%A9")
        for port, spelled in ((":", ""), (":00443", ""), (":00080", ":80"), (":0", ":0"), (":000", ":0")):
            self.assertEqual(checked_link("https://files.example%s/a" % port), "https://files.example%s/a" % spelled)

    def test_others_are_refused_in_any_spelling(self):
        for link in ("", None, "a.mp4", "files.example/a.mp4", "http://files.example/a.mp4", "ftp://files.example/a.mp4",
                     "javascript:alert(1)", "data:audio/wav;base64,AAAA", "file:///etc/passwd", "https://",
                     "https://1.2.3.256/a.mp4", "https://a.example:99999/", "https://a b.example/"):
            self.assertEqual(refusal(link), "invalid-input: " + FULL, link)
        for host in ("localhost", "localhost:8787", "localhost.", "app.localhost", "127.0.0.1", "127.9.9.9", "2130706433",
                     "0x7f.1", "0177.0.0.1", "0.0.0.0", "10.1.2.3", "10.1.2.3.", "172.16.0.1", "172.31.255.1", "192.168.1.20:9000",
                     "169.254.169.254", "100.64.0.1", "100.127.0.1", "[::1]", "[::]", "[::ffff:192.168.1.1]", "[fc00::1]",
                     "[fd00::1]", "[fe80::1]", "[febf::1]", "nas", "NAS.local", "nas.local.", "printer.lan", "db.internal",
                     "pc.home", "box.corp", "router.home.arpa", "１２７.0.0.1", "ⓛocalhost", "127。0。0。1", "%31%32%37.0.0.1",
                     "files.example@127.0.0.1", "local\thost"):
            self.assertEqual(refusal("https://%s/a.mp4" % host), "invalid-input: " + OWN, host)

    def test_a_relative_address(self):
        base = web_address("https://files.example/a/b?c#d")
        for text, expected in (("/x", "https://files.example/x"), ("x", "https://files.example/a/x"), ("?y", "https://files.example/a/b?y"),
                               ("//cdn.example/x", "https://cdn.example/x"), ("..\\x", "https://files.example/x"),
                               ("", "https://files.example/a/b?c")):
            self.assertEqual(web_address(text, base).href, expected, text)
        self.assertIsNone(web_address("ftp://files.example/", base))
        self.assertIsNone(web_address("/x"))


class Server:
    """Answers by address: a text, or {"to": where} for a redirect. ``asked`` are the addresses, in order."""

    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def __call__(self, url):
        self.asked.append(url)
        given = self.answers.get(url) or self.answers["*"]
        return HttpResponse(302, {"location": given["to"]}, b"") if isinstance(given, dict) else HttpResponse(200, {}, given.encode())

    def http(self, _method, url, **_options):
        return self(url)


class RedirectTest(unittest.TestCase):
    def refused(self, server, url=LINK):
        with self.assertRaises(NanoodleError) as ctx:
            follow_download(server, url)
        error = ctx.exception
        self.assertEqual((error.code, error.url), ("download", url))
        self.assertNotIn("sig=1", str(error))
        return str(error)

    def test_a_download_follows_redirects(self):
        server = Server({LINK: {"to": "/b"}, "https://files.example/b": {"to": "https://cdn.example/c"}, "https://cdn.example/c": "abc"})
        self.assertEqual(follow_download(server, LINK).body, b"abc")

    def test_not_to_the_own_computer_or_network(self):
        for to in ("http://127.0.0.1:8787/secret", "http://169.254.169.254/latest", "https://nas.local/a", "//localhost/x",
                   "http://[::ffff:7f00:1]/", "http://0x7f.1/", "http://localhost./"):
            server = Server({LINK: {"to": "https://cdn.example/c"}, "https://cdn.example/c": {"to": to}})
            with self.subTest(to=to):
                self.assertIn("files.example leads to your own computer or network", self.refused(server))
                self.assertEqual(server.asked, [LINK, "https://cdn.example/c"])

    def test_the_address_that_was_checked_is_the_one_that_is_opened(self):
        for link, opened in (("http://cdn.example\\@192.168.1.2/a", "http://cdn.example/@192.168.1.2/a"),
                             ("http://192.168.1.2\\@cdn.example/a", "http://192.168.1.2/@cdn.example/a"),
                             ("http://１０.0.0.1/a", "http://10.0.0.1/a"), ("HTTP:/CDN.example/x/../é", "http://cdn.example/%C3%A9"),
                             ("https://cdn.example/a%2Fb?sig=a%2Fb+c", "https://cdn.example/a%2Fb?sig=a%2Fb+c")):
            server = Server({"*": "abc"})
            with self.subTest(link):
                self.assertEqual((follow_download(server, link).body, server.asked), (b"abc", [opened]))

    def test_a_server_that_keeps_redirecting_or_does_not_say_where_to(self):
        server = Server({"*": {"to": "https://files.example/again"}})
        self.assertIn("more than 20 times", self.refused(server))
        self.assertEqual(len(server.asked), 21)
        self.refused(Server({"*": {"to": "https://"}}))

    def test_a_link_to_this_computer_that_somebody_typed_still_works(self):
        server = Server({"http://127.0.0.1:8787/a": {"to": "/b"}, "http://127.0.0.1:8787/b": "abc"})
        self.assertEqual(follow_download(server, "http://127.0.0.1:8787/a").body, b"abc")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg and ffprobe are not on PATH")
    def test_every_step_that_opens_a_linked_file_itself(self):
        for kind, field, step, ports, fields in (
                ("upload", "image", "resize", ["image"], {"width": 10}), ("upload", "image", "composite", ["image", "image2"], {}),
                ("upload", "image", "mask", ["image"], {}), ("upload", "image", "qr", ["image"], {"text": "x", "look": "plain"}),
                ("aupload", "audio", "trim", ["audio"], {}), ("vupload", "video", "extractaudio", ["video"], {}),
                ("vupload", "video", "vframes", ["video"], {})):
            server = Server({LINK: {"to": "https://192.168.1.20/a"}})
            graph = {"nodes": [{"id": "in", "type": kind, "fields": {field: "", "url": LINK}}, {"id": "s", "type": step, "fields": fields}],
                     "links": [{"from": {"node": "in", "port": field}, "to": {"node": "s", "port": port}} for port in ports]}
            with self.subTest(step=step), self.assertRaises(NanoodleError) as ctx:
                Workflow.from_dict(graph, api_key="", http=server.http).run()
            self.assertEqual((ctx.exception.code, set(server.asked)), ("download", {LINK}))

    def test_a_result_that_is_saved_to_a_file(self):
        server = Server({LINK: {"to": "http://127.0.0.1/a"}})
        with tempfile.TemporaryDirectory() as folder, patch(
                "nanoodle.transport._open_url", side_effect=lambda request, _timeout: server(request.full_url)):
            with self.assertRaises(NanoodleError) as ctx:
                download_to_file(LINK, Path(folder) / "out")
            self.assertEqual((ctx.exception.code, server.asked, list(Path(folder).iterdir())), ("download", [LINK], []))
