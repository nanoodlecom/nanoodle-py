"""The default transport and the redirect rules: connections are reused, a paid
request is never sent twice, and the key never leaves the configured host."""

import contextlib
import socket
import threading
import unittest
from unittest import mock

from tests._util import FAST, MockedTest
from tests.harness import MockNanoGPT, chat_response

from nanoodle import NanoodleError, RunError
from nanoodle.http_pool import POOL
from nanoodle.transport import RequestNotSent, default_http, download_to_file

OK = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"
CLOSE = object()


class RawServer(object):
    """Counts connections and requests. ``script(n)`` gives the bytes that answer
    the n-th request (from 0); with CLOSE in a tuple the connection ends there."""

    def __init__(self, script=lambda n: (OK,)):
        self.script = script
        self.connections = 0
        self.requests = []
        self._lock = threading.Lock()
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.url = "http://127.0.0.1:%d" % self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                conn, _ = self._listener.accept()
            except OSError:
                return
            with self._lock:
                self.connections += 1
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        with conn, conn.makefile("rb") as lines, contextlib.suppress(OSError):
            while (first := lines.readline()):
                length = 0
                while (line := lines.readline().strip()):
                    name, _, value = line.partition(b":")
                    if name.lower() == b"content-length":
                        length = int(value)
                lines.read(length)
                with self._lock:
                    n = len(self.requests)
                    self.requests.append(first.split()[0].decode())
                for part in self.script(n):
                    if part is CLOSE:
                        return
                    conn.sendall(part)

    def close(self):
        with contextlib.suppress(OSError):      # closed before
            self._listener.shutdown(socket.SHUT_RDWR)     # wakes accept(), which would keep it open
        self._listener.close()


class PoolTest(unittest.TestCase):
    def server(self, *args):
        server = RawServer(*args)
        self.addCleanup(server.close)
        return server

    def test_the_number_of_connections_does_not_grow_with_the_number_of_requests(self):
        counts = []
        for requests in (10, 40):
            server = self.server()
            for i in range(requests):
                self.assertEqual(default_http("POST" if i % 2 else "GET", server.url, body=None, timeout=5).body, b"ok")
            self.assertEqual(len(server.requests), requests)
            counts.append(server.connections)
        self.assertEqual(counts, [1, 1])

    def test_a_post_that_dies_on_a_reused_connection_is_not_sent_again(self):
        server = self.server(lambda n: (OK,) if n == 0 else (CLOSE,))
        default_http("GET", server.url, timeout=5)
        with self.assertRaises(NanoodleError) as ctx:
            default_http("POST", server.url, body="{}", timeout=5)
        self.assertEqual(server.requests, ["GET", "POST"])
        self.assertEqual(server.connections, 1)
        self.assertEqual(ctx.exception.code, "network")
        self.assertNotIsInstance(ctx.exception, RequestNotSent)     # it may have been billed

    def test_a_get_that_dies_on_a_reused_connection_is_asked_again(self):
        server = self.server(lambda n: (CLOSE,) if n == 1 else (OK,))
        default_http("GET", server.url, timeout=5)
        self.assertEqual(default_http("GET", server.url, timeout=5).body, b"ok")
        self.assertEqual(server.requests, ["GET", "GET", "GET"])

    def test_a_connection_the_server_has_closed_is_not_used(self):
        closed = threading.Event()

        def script(n):
            yield OK
            if n == 0:
                closed.set()
                yield CLOSE
        server = self.server(script)
        default_http("GET", server.url, timeout=5)
        closed.wait(5)
        conn = POOL._idle[("http", "127.0.0.1", int(server.url.rpartition(":")[2]))][0][0]
        conn.sock.settimeout(5)
        self.assertEqual(conn.sock.recv(1, socket.MSG_PEEK), b"")   # the close has arrived
        self.assertEqual(default_http("POST", server.url, body="{}", timeout=5).body, b"ok")
        self.assertEqual(server.connections, 2)

    def test_a_cut_off_answer_is_not_followed_by_another_on_its_connection(self):
        server = self.server(lambda n: (b"HTTP/1.1 200 OK\r\nx-cost: 0.5\r\nContent-Length: 9\r\n\r\nshort", CLOSE)
                             if n == 0 else (OK,))
        cut = default_http("POST", server.url, body="{}", timeout=5)
        self.assertEqual((cut.header("x-cost"), cut.complete), ("0.5", False))
        self.assertEqual(default_http("POST", server.url, body="{}", timeout=5).body, b"ok")

    def test_an_environment_proxy_is_used(self):
        proxy = MockNanoGPT().start()
        self.addCleanup(proxy.stop)
        proxy.script("GET", "/x", {"status": 200, "body": b"by proxy"})
        with mock.patch.dict("os.environ", {"http_proxy": proxy.base_url, "no_proxy": ""}):
            self.assertEqual(default_http("GET", "http://provider.invalid/x", timeout=5).body, b"by proxy")
        self.assertEqual(proxy.requests[0].headers["host"], "provider.invalid")

    def test_nothing_can_be_billed_when_the_server_was_never_reached(self):
        server = self.server()
        server.close()
        for url in (server.url, "file:///etc/hostname", "http://a..b/"):
            with self.subTest(url=url), self.assertRaises(RequestNotSent):
                default_http("POST", url, body="{}", timeout=5)

    def test_a_header_error_does_not_show_the_key(self):
        with self.assertRaises(RequestNotSent) as ctx:
            default_http("GET", self.server().url, {"x-api-key": "se\ncret"}, timeout=5)
        self.assertNotIn("cret", str(ctx.exception))

    def test_a_local_file_is_no_download(self):
        with mock.patch("urllib.request.urlopen") as opened, self.assertRaises(NanoodleError) as ctx:
            download_to_file("file:///etc/hostname", "/nonexistent/x")
        self.assertEqual(ctx.exception.code, "download")
        opened.assert_not_called()


class RedirectTest(MockedTest):
    CHAT = "/api/v1/chat/completions"

    def run_llm(self, **opts):
        return self.wf_dict({"nodes": [{"id": "n", "type": "llm", "fields": {"model": "m", "prompt": "p"}}]},
                            **opts).run()

    def test_the_key_and_the_prompt_do_not_follow_a_redirect_to_another_host(self):
        other = MockNanoGPT().start()
        self.addCleanup(other.stop)
        for status in (302, 307, 308):
            self.mock.script("POST", self.CHAT, {"status": status, "headers": {"Location": other.base_url + "/x"}})
            with self.subTest(status=status), self.assertRaises(RunError) as ctx:
                self.run_llm()
            result = ctx.exception.result
            self.assertEqual(result.nodes["n"].code, "redirect")
            self.assertFalse(result.cost_exact)
        self.assertEqual(other.requests, [])

    def test_a_hop_on_the_same_host_keeps_method_body_and_key(self):
        self.mock.script("POST", self.CHAT, {"status": 307, "headers": {"Location": "/moved"}})
        self.mock.script("POST", "/moved", chat_response("ok", cost_usd=0.01))
        self.assertEqual(self.run_llm()["LLM"], "ok")
        first, second = self.mock.requests
        self.assertEqual(first.body, second.body)
        self.assertEqual(second.headers["authorization"], "Bearer test-key")

    def test_a_custom_endpoint_may_move_the_request_only_within_its_host(self):
        endpoint = MockNanoGPT().start()
        self.addCleanup(endpoint.stop)
        path = "/v1/chat/completions"
        graph = {"nodes": [{"id": "n", "type": "endpoint", "fields": {
            "url": endpoint.base_url + path, "mode": "chat", "prompt": "p", "model": "m"}}]}
        endpoint.script("POST", "/moved", chat_response("ok"))
        for status, target, followed in ((308, "/moved", True), (302, "/moved", False),
                                         (307, self.mock.base_url + "/x", False)):
            endpoint.reset()
            endpoint.script("POST", path, {"status": status, "headers": {"Location": target}})
            with self.subTest(status=status, target=target):
                if followed:
                    self.wf_dict(graph).run()
                    self.assertEqual([r.method for r in endpoint.requests], ["POST", "POST"])
                    continue
                with self.assertRaises(RunError) as ctx:
                    self.wf_dict(graph).run()
                node = ctx.exception.result.nodes["n"]
                self.assertEqual(node.code, "redirect")
                self.assertIn(self.mock.base_url if target.startswith("http") else endpoint.base_url, node.error)
                self.assertEqual(len(endpoint.requests), 1)
            self.assertFalse(any("test-key" in str(r.headers) for r in endpoint.requests))
        self.assertEqual(self.mock.requests, [])

    def test_a_redirect_loop_ends_after_five_requests(self):
        self.mock.script("POST", self.CHAT, {"status": 307, "headers": {"Location": self.CHAT}})
        with self.assertRaises(RunError):
            self.run_llm()
        self.assertEqual(len(self.mock.requests), 5)

    def test_a_poll_never_follows_to_another_host_and_the_job_is_not_lost(self):
        other = MockNanoGPT().start()
        self.addCleanup(other.stop)
        self.mock.script("POST", "/api/v1/audio/speech", {"status": 200, "json": {"runId": "j1", "cost": 0.1}})
        self.mock.script("GET", "/api/tts/status", [
            {"status": 302, "headers": {"Location": other.base_url + "/x"}},
            {"status": 200, "json": {"status": "completed", "audioUrl": "https://cdn/a.mp3"}}])
        result = self.wf_dict({"nodes": [{"id": "n", "type": "music", "fields": {"model": "m", "prompt": "p"}}]},
                              **FAST).run()
        self.assertEqual(result["Music"].url, "https://cdn/a.mp3")
        self.assertEqual(other.requests, [])


class SubmitLimitTest(MockedTest):
    def test_a_submit_that_gets_no_answer_in_time_is_not_repeated_and_may_have_been_billed(self):
        self.mock.script("POST", "/api/v1/chat/completions", dict(chat_response("late"), delay=1))
        wf = self.wf_dict({"nodes": [{"id": "n", "type": "llm", "fields": {"model": "m", "prompt": "p"}}]},
                          timeouts={"submit": 0.1})
        with self.assertRaises(RunError) as ctx:
            wf.run()
        node = ctx.exception.result.nodes["n"]
        self.assertEqual(node.code, "timeout")
        self.assertIn("may have been billed", node.error)
        self.assertFalse(ctx.exception.result.cost_exact)
        self.assertEqual(len(self.mock.requests), 1)

    def test_submits_wait_longer_than_everything_else(self):
        wf = self.wf_dict({"nodes": []})
        engine = wf._make_engine(None)
        self.assertEqual((engine.submit_timeout, engine.http_timeout), (1800.0, 120.0))
        wf.timeouts = {"http": 7}
        engine = wf._make_engine(None)
        self.assertEqual((engine.submit_timeout, engine.http_timeout), (7, 7))


if __name__ == "__main__":
    unittest.main()
