"""Media download hardening: retries, chunked streaming, atomic landing.

Regression coverage for the 2026-12-10 VibeMV proof run: the generation
COMPLETED and billed, then MediaRef.save lost the output to a single
HttpBodyReadError from the CDN. A paid generation's output must survive a
flaky download.
"""

import io
import os
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests._util import MockedTest

from nanoodle import MediaRef, NanoodleError
from nanoodle.engine import Engine
from nanoodle.transport import HttpBodyReadError, HttpResponse, download_to_file

PAYLOAD = (b"\x00\x00\x00\x18ftypmp42" + bytes(range(256)) * 3000)  # ~768 KB


class _FlakyServer(object):
    """HTTP server whose /asset responses truncate mid-body for the first
    `failures` hits (declares the full Content-Length, sends only
    `truncate_to` bytes — or half the body — then drops the connection).
    Honors Range with a proper 206 unless `honor_range` is False.
    /missing always 404s. Records the Range header of every /asset hit."""

    def __init__(self, failures, truncate_to=None, honor_range=True):
        self.failures = failures
        self.truncate_to = truncate_to
        self.honor_range = honor_range
        self.hits = 0
        self.ranges = []
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"   # connection closes per request

            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path == "/missing":
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path == "/moved":
                    self.send_response(302)
                    self.send_header("Location", "asset")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                range_header = self.headers.get("Range")
                with outer._lock:
                    outer.hits += 1
                    hit = outer.hits
                    outer.ranges.append(range_header)
                start = 0
                if range_header and outer.honor_range:
                    start = int(range_header.split("=")[1].split("-")[0])
                    body = PAYLOAD[start:]
                    self.send_response(206)
                    self.send_header("Content-Range", "bytes %d-%d/%d"
                                     % (start, len(PAYLOAD) - 1, len(PAYLOAD)))
                else:
                    body = PAYLOAD
                    self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    if hit <= outer.failures:
                        cut = outer.truncate_to
                        if cut is None:
                            cut = len(body) // 2
                        self.wfile.write(body[:cut])
                        self.wfile.flush()
                        self.close_connection = True   # drop mid-body
                    else:
                        self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._server.shutdown()
        self._server.server_close()

    @property
    def url(self):
        host, port = self._server.server_address[:2]
        return "http://%s:%d/asset" % (host, port)

    @property
    def missing_url(self):
        host, port = self._server.server_address[:2]
        return "http://%s:%d/missing" % (host, port)


def _leftovers(directory):
    return [n for n in os.listdir(directory) if n.endswith(".part")]


class _Response(io.BytesIO):
    def __init__(self, body, status=200, **headers):
        super().__init__(body)
        self.status = status
        self.headers = headers

    def getheader(self, name):
        return self.headers.get(name)


class DownloadToFileTest(unittest.TestCase):
    def test_bad_range_never_replaces_existing_file(self):
        # A partial response must describe exactly the bytes being appended.
        for headers in [
            {"Content-Range": "bytes 2-4/5"},             # total changed
            {"Content-Range": "bytes 2-4/6"},             # wrong span
            {"Content-Range": "bytes 2-5/6 trailing"},    # malformed
            {"Content-Range": "bytes 2-5/6", "ETag": '"new"'},
        ]:
            first = _Response(b"ab", **{"Content-Length": "6", "ETag": '"old"'})
            last = _Response(b"cdef", 206, **{"Content-Length": "4", **headers})
            with self.subTest(headers=headers), tempfile.TemporaryDirectory() as d, \
                    patch("nanoodle.transport._open_url", side_effect=[first, last]):
                dest = os.path.join(d, "existing")
                with open(dest, "wb") as f:
                    f.write(b"old")
                with self.assertRaises(HttpBodyReadError):
                    download_to_file("https://cdn.example/x", dest, attempts=2, backoff=0)
                with open(dest, "rb") as f:
                    self.assertEqual(f.read(), b"old")
                self.assertEqual(_leftovers(d), [])

    def test_range_restart_uses_new_type_and_if_range(self):
        first = _Response(b"ab", **{"Content-Length": "6", "Content-Type": "video/mp4", "ETag": '"old"'})
        replacement = _Response(b"new", **{"Content-Length": "3", "Content-Type": "video/webm", "ETag": '"new"'})
        with tempfile.TemporaryDirectory() as d, \
                patch("nanoodle.transport._open_url", side_effect=[first, replacement]) as request:
            dest = os.path.join(d, "result")
            self.assertEqual(download_to_file("https://cdn.example/x", dest, backoff=0), "video/webm")
            self.assertEqual(request.call_args.args[0].get_header("If-range"), '"old"')
            with open(dest, "rb") as f:
                self.assertEqual(f.read(), b"new")

    def test_unsolicited_partial_response_cannot_land(self):
        partial = _Response(b"cdef", 206, **{"Content-Length": "4", "Content-Range": "bytes 2-5/6"})
        with tempfile.TemporaryDirectory() as d, patch("nanoodle.transport._open_url", return_value=partial):
            dest = os.path.join(d, "result")
            with self.assertRaises(HttpBodyReadError):
                download_to_file("https://cdn.example/x", dest, attempts=1)
            self.assertFalse(os.path.exists(dest))
            self.assertEqual(_leftovers(d), [])

    def test_mid_body_drop_resumes_and_lands_whole(self):
        # Each of the first two responses delivers only 150 KB before the
        # connection drops; the download must RESUME from the banked offset
        # (Range), not restart — this is the live-CDN failure mode.
        with _FlakyServer(failures=2, truncate_to=150000) as srv, \
                tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "out.mp4")
            ctype = download_to_file(srv.url, dest, sleep=lambda s: None)
            self.assertEqual(ctype, "video/mp4")
            self.assertEqual(srv.hits, 3)
            self.assertEqual(srv.ranges, [None, "bytes=150000-",
                                          "bytes=300000-"])
            with open(dest, "rb") as f:
                self.assertEqual(f.read(), PAYLOAD)
            self.assertEqual(_leftovers(d), [])

    def test_range_ignored_restarts_from_scratch(self):
        with _FlakyServer(failures=1, honor_range=False) as srv, \
                tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "out.mp4")
            download_to_file(srv.url, dest, sleep=lambda s: None)
            self.assertEqual(srv.hits, 2)
            with open(dest, "rb") as f:
                self.assertEqual(f.read(), PAYLOAD)
            self.assertEqual(_leftovers(d), [])

    def test_exhausted_retries_raise_real_error_and_leave_no_file(self):
        # Every response delivers at most 1000 bytes: 3 attempts bank 3000
        # of ~768 KB, then the real body-read error surfaces.
        with _FlakyServer(failures=99, truncate_to=1000) as srv, \
                tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "out.mp4")
            with self.assertRaises(HttpBodyReadError):
                download_to_file(srv.url, dest, attempts=3,
                                 sleep=lambda s: None)
            self.assertEqual(srv.hits, 3)
            self.assertFalse(os.path.exists(dest))
            self.assertEqual(_leftovers(d), [])

    def test_http_404_is_final_not_retried(self):
        with _FlakyServer(failures=0) as srv, \
                tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "out.mp4")
            with self.assertRaises(NanoodleError) as ctx:
                download_to_file(srv.missing_url, dest, attempts=3,
                                 sleep=lambda s: None)
            self.assertIn("404", str(ctx.exception))
            self.assertFalse(os.path.exists(dest))

    def test_a_moved_file_is_resumed(self):
        with _FlakyServer(failures=2) as srv, tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "out.mp4")
            self.assertEqual(download_to_file(srv.url.replace("asset", "moved"), dest, sleep=lambda s: None), "video/mp4")
            with open(dest, "rb") as f:
                self.assertEqual(f.read(), PAYLOAD)
            self.assertEqual([bool(asked) for asked in srv.ranges], [False, True, True])


class MediaRefSaveTest(unittest.TestCase):
    def test_engine_save_respects_injected_http(self):
        def http(method, url, **kwargs):
            self.assertEqual(method, "GET")
            self.assertEqual(url, "https://cdn.example/x")
            return HttpResponse(200, {"Content-Type": "video/mp4"}, b"custom")

        engine = Engine("test", "https://example.test", http=http)
        ref = engine._media_ref("https://cdn.example/x")
        with tempfile.TemporaryDirectory() as d, \
                patch("nanoodle.transport._open_url", side_effect=AssertionError("unexpected network")):
            dest = ref.save(os.path.join(d, "result"))
            with open(dest, "rb") as f:
                self.assertEqual(f.read(), b"custom")
        self.assertEqual(ref.mime, "video/mp4")

    def test_save_prefers_downloader_and_fills_mime(self):
        calls = []

        def downloader(url, path):
            calls.append((url, path))
            with open(path, "wb") as f:
                f.write(b"streamed")
            return "video/mp4; charset=binary"

        ref = MediaRef("https://cdn.example/x.mp4", downloader=downloader)
        with tempfile.TemporaryDirectory() as d:
            p = ref.save(os.path.join(d, "x.mp4"))
            with open(p, "rb") as f:
                self.assertEqual(f.read(), b"streamed")
        self.assertEqual(len(calls), 1)
        self.assertEqual(ref.mime, "video/mp4")

    def test_save_fetcher_fallback_failure_leaves_no_file(self):
        def fetcher(url):
            raise NanoodleError("boom")

        ref = MediaRef("https://cdn.example/x.png", fetcher=fetcher)
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "x.png")
            with self.assertRaises(NanoodleError):
                ref.save(dest)
            self.assertFalse(os.path.exists(dest))
            self.assertEqual(_leftovers(d), [])


class EngineSaveTest(MockedTest):
    def test_result_ref_save_downloads_through_engine(self):
        # an https output URL saved via the engine's streaming downloader
        payload = b"\x89PNG\r\n\x1a\nremote-save"
        self.mock.script("POST", "/v1/images/generations",
                         {"status": 200,
                          "json": {"data": [{"url": self.mock.base_url + "/cdn/out.png"}]}})
        self.mock.script("GET", "/cdn/out.png",
                         {"status": 200, "body": payload,
                          "headers": {"Content-Type": "image/png"}})
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "image", "fields": {"model": "m", "prompt": "p"}}]})
        ref = wf.run()["Image"]
        with tempfile.TemporaryDirectory() as d:
            p = ref.save(os.path.join(d, "out.png"))
            with open(p, "rb") as f:
                self.assertEqual(f.read(), payload)
            self.assertEqual(_leftovers(d), [])
        self.assertEqual(ref.mime, "image/png")


if __name__ == "__main__":
    unittest.main()
