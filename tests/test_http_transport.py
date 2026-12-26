"""The default transport and the redirect rules: connections are reused, a paid
request is never sent twice, and the key never leaves the configured host."""

import contextlib
import errno
import socket
import threading
import time
import unittest
from unittest import mock

from tests._util import FAST, MockedTest
from tests.harness import MockNanoGPT, chat_response

from nanoodle import NanoodleError, RunError, http_pool
from nanoodle.engine import Engine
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
        with mock.patch("nanoodle.transport._open_url") as opened, self.assertRaises(NanoodleError) as ctx:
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

    def test_a_paid_request_that_was_moved_counts_whatever_its_new_address_does(self):
        gone = MockNanoGPT().start()
        dead = gone.base_url
        gone.stop()
        for headers, new, cost, exact in (({"x-cost": "0.5"}, None, 0.5, True), ({}, None, 0, False),
                                          ({}, {"status": 404, "body": b"no"}, 0, False),
                                          ({"x-cost": "0.5"}, chat_response("ok"), 0.5, True),
                                          ({"x-cost": "0.5"}, chat_response("ok", cost_usd=0.2), 0.2, True)):
            self.mock.script("POST", self.CHAT, {"status": 303, "headers": {"Location": "/new", **headers}})
            self.mock.script("GET", "/new", new or {"status": 200})

            def http(method, url, **options):
                return default_http(method, url if new or method == "POST" else dead + "/new", **options)
            with self.subTest(headers=headers, new=new):
                try:
                    result = self.run_llm(http=http)
                except RunError as error:
                    result = error.result
                    self.assertEqual(result.nodes["n"].code, "http" if new else "network")
                self.assertEqual((result.cost_usd, result.cost_exact), (cost, exact))

    def test_an_address_that_cannot_be_read_is_a_refused_redirect(self):
        for location in ("https://[x", "//[x", "http://h:99999/"):
            self.mock.script("POST", self.CHAT, {"status": 307, "headers": {"Location": location}})
            with self.subTest(location=location), self.assertRaises(RunError) as ctx:
                self.run_llm()
            self.assertEqual(ctx.exception.code, "redirect")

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



class WholeExchangeTest(unittest.TestCase):
    """What a server can do between the request and the end of its answer."""

    server = PoolTest.server
    EARLY = b"HTTP/1.1 103 Early Hints\r\nLink: </a>; rel=preload\r\n\r\n"

    def test_an_interim_answer_is_not_the_answer(self):
        def script(n):
            yield self.EARLY + b"HTTP/1.1 102 Processing\r\n\r\n"
            time.sleep(0.2)
            body = b"answer %d" % n
            yield b"HTTP/1.1 200 OK\r\nx-cost: 0.5\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body)
        server = self.server(script)
        for n in range(2):
            answer = default_http("POST", server.url, body="{}", timeout=5)
            self.assertEqual((answer.status, answer.body, answer.header("x-cost")), (200, b"answer %d" % n, "0.5"))
        self.assertEqual(server.connections, 1)

    def test_a_connection_that_left_http_is_not_used_again(self):
        server = self.server(lambda n: (b"HTTP/1.1 101 Switching Protocols\r\n\r\n",) if n == 0 else (OK,))
        self.assertEqual(default_http("POST", server.url, body="{}", timeout=5).status, 101)
        self.assertEqual(default_http("POST", server.url, body="{}", timeout=5).body, b"ok")
        self.assertEqual(server.connections, 2)

    def drip(self, head):
        def script(n):
            yield head
            for _ in range(40):
                time.sleep(0.05)
                yield b" "
        return self.server(script)

    def test_the_limit_is_for_the_whole_answer_of_a_paid_request(self):
        for head in (b"", b"HTTP/1.1 200 OK\r\nContent-Length: 99\r\nx-cost: 0.5\r\n\r\n"):
            server = self.drip(head)
            started = time.monotonic()
            with self.subTest(head=head), self.assertRaises(NanoodleError) as ctx:
                answer = default_http("POST", server.url, body="{}", timeout=0.3)
                self.assertEqual(answer.header("x-cost"), "0.5")
                answer.text()
            self.assertEqual(ctx.exception.code, "timeout")
            self.assertLess(time.monotonic() - started, 1.5)

    def test_a_status_that_drips_in_is_a_failed_check(self):
        server = self.drip(b"HTTP/1.1 200 OK\r\nContent-Length: 99\r\n\r\n")
        engine = Engine("k", "http://127.0.0.1:9", default_http)
        started = time.monotonic()
        self.assertIsNone(engine._poll_once(server.url, 0.3, "job-7"))
        self.assertLess(time.monotonic() - started, 1.5)

    def test_an_answer_in_pieces_is_heard_as_it_comes_and_keeps_its_price_when_it_breaks_off(self):
        heard, in_time, charged = threading.Event(), [], []

        def script(n):
            yield (b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: 999\r\n\r\n"
                   b'data: {"choices":[{"delta":{"content":"half"}}],"cost":0.25}\n\n')
            in_time.append(heard.wait(3))
            yield CLOSE
        engine = Engine("k", self.server(script).url, default_http)
        with self.assertRaises(NanoodleError) as ctx:
            engine._streamed_json("/chat", {}, lambda text, _thought: heard.set() if text() == "half" else None,
                                  lambda usd, _balance: charged.append(usd))
        self.assertEqual((in_time, charged, ctx.exception.code), ([True], [0.25], "network"))

    def test_a_long_download_is_not_cut_off_while_it_makes_progress(self):
        def script(n):
            yield b"HTTP/1.1 200 OK\r\nContent-Length: 8\r\n\r\n"
            for _ in range(8):
                time.sleep(0.1)
                yield b"x"
        self.assertEqual(default_http("GET", self.server(script).url, timeout=0.4).body, b"x" * 8)
        self.assertFalse(default_http("GET", self.server(script).url, timeout=0.4, whole=True).complete)

    def test_no_more_of_a_file_is_read_than_was_asked_for(self):
        def script(n):
            yield b"HTTP/1.1 200 OK\r\nContent-Type: audio/mpeg\r\n%s\r\n" % (b"Content-Length: 9999\r\n" if n > 1 else b"")
            yield b"x" * (0 if n > 1 else 2000)
            time.sleep(1)       # whoever reads on runs out of time
        server = self.server(script)
        engine = Engine("k", "http://127.0.0.1:9", default_http, timeouts={"http": 0.3})
        self.assertEqual(engine.read_media(server.url, enough=1024), ("audio/mpeg", b"x" * 1024))
        for how in ("counted", "announced"):
            with self.subTest(how=how), self.assertRaises(NanoodleError) as ctx:
                engine.read_media(server.url, most=1000)
            self.assertEqual(ctx.exception.code, "body-too-large")
        self.assertEqual((server.connections, len(server.requests)), (3, 3))     # a broken off connection is not used again

    def test_a_proxy_follows_the_same_limits(self):
        proxy = self.drip(b"HTTP/1.1 200 OK\r\nContent-Length: 99\r\n\r\n")
        gone = self.server()
        gone.close()
        for url, kind in ((proxy.url, "timeout"), (gone.url, "network")):
            started = time.monotonic()
            with (self.subTest(kind=kind), mock.patch.dict("os.environ", {"http_proxy": url, "no_proxy": ""}),
                  self.assertRaises(NanoodleError) as ctx):
                default_http("POST", "http://provider.invalid/x", body="{}", timeout=0.3).text()
            self.assertEqual(ctx.exception.code, kind)
            self.assertEqual(isinstance(ctx.exception, RequestNotSent), kind == "network")
            self.assertLess(time.monotonic() - started, 1.5)

    def upload(self, serve):
        """Send more than the socket buffers hold to a server that reads only the start."""
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)

        def accept():
            conn, _ = listener.accept()
            with conn:
                conn.recv(1000)
                serve(conn)
        threading.Thread(target=accept, daemon=True).start()
        return default_http("POST", "http://127.0.0.1:%d" % listener.getsockname()[1], body=b"x" * 20_000_000,
                            timeout=0.5)

    def test_a_request_that_broke_off_halfway_may_have_been_delivered(self):
        done = threading.Event()
        self.addCleanup(done.set)
        for serve, code in ((lambda conn: None, "network"), (lambda conn: done.wait(5), "timeout")):
            with self.subTest(code=code), self.assertRaises(NanoodleError) as ctx:
                self.upload(serve)
            self.assertEqual(ctx.exception.code, code)
            self.assertNotIsInstance(ctx.exception, RequestNotSent)

    def test_a_refusal_before_the_whole_body_was_read_is_read(self):
        def refuse(conn):
            conn.sendall(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 2\r\nConnection: close\r\n\r\nno")
            conn.shutdown(socket.SHUT_WR)
            time.sleep(0.2)
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1)
        # Whether the answer survives the reset is up to the kernel, but it is never "not sent".
        try:
            self.assertEqual(self.upload(refuse).status, 401)
        except NanoodleError as error:
            self.assertNotIsInstance(error, RequestNotSent)

    def test_an_early_answer_is_returned_when_sending_fails(self):
        server = self.server(lambda n: (b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 2\r\n\r\nno",))
        send = http_pool.HttpConnection.send

        def broken(conn, data):
            send(conn, data)
            raise BrokenPipeError(32, "Broken pipe")
        with mock.patch.object(http_pool.HttpConnection, "send", broken):
            answer = default_http("POST", server.url, timeout=5)
        self.assertEqual((answer.status, answer.body), (401, b"no"))
        self.assertNotIn(http_pool.origin_of(server.url), POOL._idle)      # half a request is still on it

    def test_a_connection_the_system_gave_up_on_is_no_time_limit(self):
        server = self.server()
        for limit in (None, 1800):
            with (self.subTest(limit=limit), self.assertRaises(NanoodleError) as ctx,
                  mock.patch.object(http_pool.HttpConnection, "getresponse",
                                    side_effect=TimeoutError(errno.ETIMEDOUT, "Connection timed out"))):
                default_http("POST", server.url, body="{}", timeout=limit)
            self.assertEqual(ctx.exception.code, "network")
            self.assertIn("Connection timed out", str(ctx.exception))

    def test_idle_connections_to_other_hosts_are_closed_and_counted(self):
        class Idle(object):
            closed = False

            def close(self):
                self.closed = True
        pool, conns, now = http_pool.Pool(), [Idle() for _ in range(200)], [1000.0]
        with mock.patch.object(http_pool.time, "monotonic", lambda: now[0]):
            for i, conn in enumerate(conns[:-1]):
                pool.put(("http", "h%d" % i, 80), conn)
            self.assertEqual(sum(not c.closed for c in conns[:-1]), http_pool.MAX_IDLE)
            now[0] += http_pool.IDLE_GET_S + 1
            pool.put(("http", "last", 80), conns[-1])
        self.assertEqual([c for c in conns if not c.closed], conns[-1:])
        self.assertEqual(list(pool._idle), [("http", "last", 80)])


if __name__ == "__main__":
    unittest.main()
