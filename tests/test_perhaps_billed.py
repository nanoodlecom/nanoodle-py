"""What a run may repeat, what it counts, and what it still knows after something was lost.
The twin of nanoodle-js tests/perhaps-billed.test.mjs, and what only a process can show."""

import contextlib
import io
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import warnings
from pathlib import Path
from unittest import mock

import nanoodle
from nanoodle import MediaRef, NanoodleError, NodeRun, RunError, RunResult, Workflow
from nanoodle.billing import cost_from_headers, cost_from_json
from nanoodle.cli import run as cli_run
from nanoodle.cli.report import put, say
from nanoodle.cli.save import ResultSaver
from nanoodle.decide import decide_run
from nanoodle.engine import Engine
from nanoodle.errors import LoadWarning
from nanoodle.local_media import _end_of, _read_pictures
from nanoodle.media import make_data_url
from nanoodle.scheduler import GraphRun
from nanoodle.transport import HttpResponse, RequestNotSent
from tests.test_http_transport import RawServer
from tests.test_video_jobs import wav

STUB = "https://stub.invalid"
LLM = {"nodes": [{"id": "w", "type": "llm", "fields": {"model": "m", "prompt": "x"}}], "links": []}
CHAT = {"choices": [{"message": {"content": "ok"}}]}
LONG = 60       # for what must happen: only a hang gets near it


def reply(body, status=200, **headers):
    return HttpResponse(status, {"content-type": "application/json",
                                 **{k.replace("_", "-"): v for k, v in headers.items()}}, json.dumps(body).encode())


def load(graph=LLM, **options):
    return Workflow.from_dict(graph, **{"api_key": "test-key", "base_url": STUB, **options})


def outcome(work):
    """(the result or None, the error or None)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            return work(), None
        except NanoodleError as error:
            return getattr(error, "result", None), error


class LipsyncTest(unittest.TestCase):
    def lipsync(self, answer, track=None):
        self.submits = 0

        def http(method, url, headers=None, body=None, timeout=None):
            if track and url == track:
                return reply({}, 403)
            if method == "GET":
                return reply({"data": {"status": "COMPLETED", "output": {"video": {"url": "https://cdn.invalid/v.mp4"}}}})
            if not url.endswith("/next"):
                self.submits += 1
            return answer(url) if url.endswith("/next") or self.submits == 1 else reply({"runId": "r", "cost": 0.5})
        graph = {"nodes": [{"id": "i", "type": "text", "fields": {"text": "https://cdn.invalid/i.png"}},
                           {"id": "a", "type": "text", "fields": {"text": track or make_data_url(wav(20), "audio/wav")}},
                           {"id": "v", "type": "lipsync", "fields": {"model": "m"}}],
                 "links": [{"from": {"node": n, "port": "text"}, "to": {"node": "v", "port": port}}
                           for n, port in (("i", "image"), ("a", "audio"))]}
        return outcome(load(graph, http=http, poll_intervals={"video": 0.001}).run)

    def test_it_is_sent_again_only_when_a_refusal_names_the_longest_length(self):
        for message, submits in (
                ("INVALID_AUDIO_DURATION: up to 10 seconds", 2), ("audio duration must be up to 9.5 seconds", 2),
                ("the payload is too large", 1), ("FUNCTION_PAYLOAD_TOO_LARGE", 1), ("MEDIA_INLINE limit", 1),
                ("over the ~4 MB limit", 1), ("the audio duration is too long", 1), ("video of up to 10 seconds", 1),
                ("cannot enlarge the face", 1)):
            with self.subTest(message=message):
                self.lipsync(lambda _url, message=message: reply({"error": message}, 400))
                self.assertEqual(self.submits, submits)

    def test_only_a_refusal_that_started_nothing_is_sent_again(self):
        large = {"error": "audio duration may be up to 10 seconds"}

        def moved(url):
            return reply(large, 400) if url.endswith("/next") else HttpResponse(307, {"location": "/next"}, b"")
        for name, answer in (("redirect", moved),
                             ("price", lambda _url: reply({**large, "x_nanogpt_pricing": {"costUsd": 0.2}}, 400)),
                             ("job", lambda _url: reply({**large, "id": "job-7"}, 400)),
                             ("conflict", lambda _url: reply(large, 409))):
            with self.subTest(name):
                result, error = self.lipsync(answer)
                self.assertEqual((error.code, self.submits), ("http", 1))
                if name == "job":
                    self.assertEqual(result.nodes["v"].run_id, "job-7")
                if name == "price":
                    self.assertEqual((result.cost_usd, result.cost_exact), (0.2, True))

    def test_a_track_that_cannot_be_downloaded_to_trim_keeps_its_link(self):
        link = "https://cdn.invalid/song.wav?sig=s3cret"
        refusal = {"error": "audio duration may be up to 10 seconds"}
        result, error = self.lipsync(lambda _url: reply(refusal, 400), track=link)
        entry = result.errors[0]
        self.assertEqual((entry["code"], entry["url"], self.submits), ("download", link, 1))
        self.assertNotIn("s3cret", str(error))


class NeverLeftTest(unittest.TestCase):
    """What the bill knows about a request that was still connecting, and one that was not."""

    def silent(self):
        """An address that takes connections and never says a word, so TLS never starts."""
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)
        return "https://127.0.0.1:%d" % server.getsockname()[1], server

    def raw(self, *args):
        server = RawServer(*args)
        self.addCleanup(server.close)
        return server

    def test_a_run_stopped_while_it_connects_has_sent_nothing(self):
        url, server = self.silent()
        stop = threading.Event()

        def stop_when_connected():
            self.kept = server.accept()[0]
            stop.set()
        threading.Thread(target=stop_when_connected, daemon=True).start()
        result, error = outcome(lambda: load(base_url=url).run(cancel=stop))
        self.addCleanup(self.kept.close)
        self.assertEqual((error.code, result.cost_exact), ("cancelled", True))

    def test_one_stopped_later_may_have_been_billed(self):
        stop, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def script(_n):
            stop.set()
            release.wait(LONG)
            return ()
        result, error = outcome(lambda: load(base_url=self.raw(script).url).run(cancel=stop))
        self.assertEqual((error.code, result.cost_exact), ("cancelled", False))

    def test_a_connection_that_opens_too_late_carries_no_request(self):
        # The step gave up while it was connecting. The connection opens after all.
        server, opened, go_on = self.raw(), threading.Event(), threading.Event()
        stop, connect = threading.Event(), nanoodle.http_pool.connect

        def slowly(origin, timeout):
            stop.set()
            go_on.wait(LONG)
            conn = connect(origin, timeout)
            threading.Timer(0.5, opened.set).start()
            return conn
        with mock.patch.object(nanoodle.http_pool, "connect", slowly):
            result, error = outcome(lambda: load(base_url=server.url).run(cancel=stop))
            go_on.set()
            self.assertTrue(opened.wait(LONG))
        self.assertEqual((error.code, result.cost_exact, server.requests), ("cancelled", True, []))

    def test_the_submit_limit_says_whether_anything_was_sent(self):
        url, _server = self.silent()
        result, error = outcome(load(base_url=url, timeouts={"submit": 0.5}).run)
        self.assertEqual((result.errors[0]["code"], result.cost_exact), ("timeout", True))
        self.assertIn("nothing was sent", str(error))

    def test_a_failed_hop_after_a_redirect_is_perhaps_billed(self):
        def http(method, url, headers=None, body=None, timeout=None):
            if url.endswith("/next"):
                raise RequestNotSent("refused")
            return HttpResponse(307, {"location": "/next"}, b"")
        result, _error = outcome(load(http=http).run)
        self.assertFalse(result.cost_exact)

    def test_a_stopped_step_does_not_follow_a_redirect(self):
        stop, urls, given_up, done = threading.Event(), [], threading.Event(), threading.Event()

        def http(method, url, headers=None, body=None, timeout=None):
            urls.append(url)
            stop.set()
            given_up.wait(LONG)
            threading.Timer(0.5, done.set).start()
            return HttpResponse(307, {"location": "/next"}, b"")
        outcome(lambda: load(http=http).run(cancel=stop))
        given_up.set()
        self.assertTrue(done.wait(LONG))
        self.assertEqual(len(urls), 1)

    def test_a_price_in_the_headers_counts_once_whether_or_not_the_body_comes(self):
        whole = b'{"choices":[{"message":{"content":"ok"}}]}'
        head = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nx-cost: 0.25\r\nContent-Length: %d\r\n\r\n" % len(whole)
        release = threading.Event()
        self.addCleanup(release.set)

        def never_ends(_n):
            yield head + whole[:5]
            release.wait(LONG)
        result, error = outcome(lambda: load(base_url=self.raw(never_ends).url).run(timeout=3))
        self.assertEqual((error.code, result.cost_usd, result.cost_exact, result.nodes["w"].cost_usd),
                         ("timeout", 0.25, True, 0.25))
        result, error = outcome(load(base_url=self.raw(lambda _n: (head + whole,)).url).run)
        self.assertIsNone(error)
        self.assertEqual((result.cost_usd, result.cost_exact), (0.25, True))


class DownloadTest(unittest.TestCase):
    def server(self, parts, pause, hang):
        release = threading.Event()
        self.addCleanup(release.set)

        def script(_n):
            yield b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: %d\r\n\r\n" % (parts + hang)
            for _ in range(parts):
                yield b"x"
                time.sleep(pause)
            if hang:
                release.wait(LONG)
        server = RawServer(script)
        self.addCleanup(server.close)
        return server

    def engine(self, base_url=STUB, seconds=2.0, key="test-key", **options):
        return Engine(key, base_url, nanoodle.transport.default_http, timeouts={"http": seconds}, **options)

    def test_a_download_may_take_long_but_not_be_silent(self):
        slow = self.server(8, 0.4, hang=False)      # 3.2 s in all, never 2 s of silence
        self.assertEqual(len(self.engine().fetch_media(slow.url + "/a.png")[0]), 8)

    def test_silence_ends_it_and_is_not_tried_again(self):
        def save(engine, url):
            with tempfile.TemporaryDirectory() as folder:
                engine.download_media(url, os.path.join(folder, "a.png"))
        for read in (lambda engine, url: engine.fetch_media(url), save,
                     lambda engine, url: engine.resolve_content_url(url)):
            server = self.server(1, 0, hang=True)
            engine = self.engine(server.url, seconds=0.5)
            with self.assertRaises(NanoodleError) as ctx:
                read(engine, server.url + "/v1/media/content?id=a&sig=s3cret")
            self.assertEqual((ctx.exception.code, len(server.requests)), ("download", 1))
            self.assertNotIn("s3cret", str(ctx.exception))

    def test_five_minutes_is_the_default(self):
        engine = Engine("k", STUB, None)
        self.assertEqual((engine.download_timeout, engine.http_timeout), (300.0, 120.0))

    def test_a_content_download_carries_the_authorization_and_nothing_else(self):
        for key, payment, names in (("test-key", None, {"Authorization", "User-Agent"}),
                                    (None, print, {"User-Agent"}), (None, None, {"User-Agent"})):
            seen = []

            def http(method, url, headers=None, body=None, timeout=None, seen=seen):
                seen.append(headers)
                return HttpResponse(200, {"content-type": "image/png"}, b"x")
            Engine(key, STUB, http, payment=payment).resolve_content_url("/v1/media/content?id=a")
            self.assertEqual(set(seen[0]), names)


class X402Test(unittest.TestCase):
    def invoice(self, seconds=600, **more):
        accepted = {"scheme": "nano", "network": "nano-mainnet", "amount": "1000000", "payTo": "nano_1test",
                    "paymentId": "pay_1", "expiresAt": time.time() + seconds,
                    "statusUrl": STUB + "/api/x402/status/pay_1", "completeUrl": STUB + "/api/x402/complete/pay_1", **more}
        return reply({"error": "pay", "payment": {**accepted, "accepted": [accepted]}}, 402)

    def run_paid(self, quote, complete, replay=None):
        self.asked = self.posts = 0
        paid = []

        def http(method, url, headers=None, body=None, timeout=None):
            if "/complete/" in url:
                self.asked += 1
                return complete()
            self.posts += 1
            return replay() if "x-x402-payment-id" in headers else quote()
        result, error = outcome(load(api_key="", payment=paid.append, http=http, poll_intervals={"x402": 0.02}).run)
        return result, error, len(paid)

    def lost(self):
        raise NanoodleError("connection lost", code="network")

    def test_a_failing_completion_is_asked_again_until_the_invoice_ends(self):
        for complete in (lambda: reply({}, 500), lambda: reply({}, 409), self.lost):
            invoice = self.invoice(seconds=3)
            result, _error, paid = self.run_paid(lambda invoice=invoice: invoice, complete)
            entry = result.errors[0]
            self.assertEqual((entry["code"], entry["payment_id"]), ("x402", "pay_1"))
            self.assertGreater(self.asked, 5)
            self.assertEqual((paid, self.posts, result.cost_exact), (1, 1, False))

    def test_a_deposit_that_is_never_seen_expires(self):
        invoice = self.invoice(seconds=2)
        result, _error, _paid = self.run_paid(lambda: invoice, lambda: reply({}, 402))
        self.assertEqual((result.errors[0]["code"], result.errors[0]["payment_id"]), ("x402-expired", "pay_1"))

    def test_whatever_goes_wrong_with_the_paid_request_names_the_payment(self):
        settled = {"status": "completed", "paymentId": "pay_1"}
        for replay, usd in ((lambda: reply({}, 500), 0), (lambda: reply({}, 402), 0), (self.lost, 0),
                            (lambda: reply({}, 500, x_cost="0.2"), 0.2)):
            result, _error, paid = self.run_paid(self.invoice, lambda: reply(settled), replay)
            entry = result.errors[0]
            self.assertEqual((entry["code"], entry["payment_id"], paid, self.posts), ("x402", "pay_1", 1, 2))
            self.assertEqual((result.cost_usd, result.cost_exact), (usd, usd > 0))

    def test_nobody_pays_for_an_answer_that_could_not_be_collected(self):
        for url in ("http://", "ftp://stub.invalid/x", "javascript:0", 7, "https://user:pw@stub.invalid/x"):
            with self.subTest(url=url):
                result, _error, paid = self.run_paid(lambda url=url: self.invoice(completeUrl=url), lambda: reply({}))
                self.assertEqual((result.errors[0]["code"], paid, self.asked, result.cost_exact), ("x402", 0, 0, True))
        result, error, _paid = self.run_paid(lambda: self.invoice(statusUrl="http://"), lambda: reply({**CHAT, "cost": 0.1}))
        self.assertIsNone(error, "a status link that nobody can open does not matter")
        self.assertEqual(result.cost_usd, 0.1)


class ValuesTest(unittest.TestCase):
    def test_figures_that_are_no_numbers_are_unknown(self):
        self.assertIsNone(cost_from_headers(HttpResponse(200, {"x-remaining-balance": "Infinity"}, b""))[1])
        endless = float("inf")
        self.assertEqual(cost_from_json({"cost": endless, "remainingBalance": endless,
                                         "x_nanogpt_pricing": {"remainingBalance": float("nan")}}), (None, None))

    def test_the_library_trims_the_key_and_the_address_and_refuses_bad_ones_before_the_run(self):
        seen = []

        def http(method, url, headers=None, body=None, timeout=None):
            seen.append((url, headers["Authorization"]))
            return reply(CHAT)
        load(http=http, api_key=" test-key \n", base_url="  https://stub.invalid/ \n").run()
        self.assertEqual(seen, [(STUB + "/api/v1/chat/completions", "Bearer test-key")])
        for options, code in ([({"base_url": url}, "invalid-setting") for url in (
                "ftp://s3cret.invalid", "s3cret", "https:s3cret", "https://user:s3cret@stub.invalid")]
                + [({"api_key": key}, "auth") for key in ("s3cret\nx", "s3cr\u00e9t", "s3cret\x01x")]):
            with self.subTest(options=options):
                wf = load(http=http, **options)
                for work in (wf.run, wf.check_balance):
                    _result, error = outcome(work)
                    self.assertEqual((error.code, isinstance(error, RunError)), (code, False))
                    self.assertNotIn("s3cr", str(error))
        self.assertEqual(len(seen), 1)
        local = {"nodes": [{"id": "t", "type": "text", "fields": {"text": "hi"}}], "links": []}
        self.assertEqual(load(local, base_url="nowhere", api_key="\u00e9").run()["t"], "hi")

    def test_decide_refuses_an_answer_that_lacks_what_its_mode_reads(self):
        def ask(fields, answer, images=()):
            return decide_run({"question": "ok?", **fields}, "m", "x", list(images),
                              {"maxImages": 4, "maxDimension": 512, "maxEncodedBytes": 1000},
                              lambda _body: {"answers": {"answer": answer}}, lambda url, *_: url)
        labels, score, yes, pick = ({"mode": "choose", "options": "a\nb"}, {"mode": "score"}, {"mode": "yesno"},
                                    {"mode": "pick"})
        two = ("data:,a", "data:,b")
        for fields, answer, images in (
                (yes, {"type": "noul"}, ()), (yes, {"type": "noul", "noul": "maybe"}, ()),
                (yes, {"type": "noul", "noul": None}, ()), (yes, ["noul"], ()), (yes, "yes", ()), (yes, None, ()),
                (labels, {"type": "choice"}, ()), (labels, {"type": "choice", "choice": ""}, ()),
                (score, {"type": "score"}, ()), (score, {"type": "score", "score": {}}, ()),
                (pick, {"type": "choice", "choice": "image_1", "probabilities": {}}, two),
                (pick, {"type": "choice", "probabilities": {"image_1": "high"}}, two)):
            with self.subTest(fields=fields, answer=answer), self.assertRaises(NanoodleError) as ctx:
                ask(fields, answer, images)
            self.assertEqual(ctx.exception.code, "empty-result")
        with self.assertRaises(NanoodleError) as ctx:
            ask({**yes, "branch": True}, "yes")
        self.assertEqual(ctx.exception.code, "decide-branch")
        self.assertEqual(ask(score, {"type": "score", "score": 0})["text"], "1", "zero is an answer")
        self.assertEqual(ask(yes, {"type": "noul", "noul": 0})["text"], "no")

    def test_the_last_picture_counts_whole(self):
        def packets(*times, start="0"):
            found = {"packets": [{"pts_time": at, **({"duration_time": length} if length else {})} for at, length in times],
                     "format": {"start_time": start}}
            with mock.patch("nanoodle.local_media._ffprobe", return_value=found):
                return _end_of(_read_pictures("x", {})[1])
        self.assertAlmostEqual(packets(("0.0", "0.1"), ("0.2", "0.1"), ("0.1", "0.1")), 0.3)
        self.assertAlmostEqual(packets(("1.0", None), ("1.25", None), start="1.0"), 0.5)
        self.assertAlmostEqual(packets(("0.0", "0.04"), ("0.2", "0.001")), 0.4, msg="1 ms is no length")
        self.assertIsNone(packets(("N/A", None)))


class InterruptTest(unittest.TestCase):
    """What a second Ctrl-C, a hangup and a lost terminal leave of a run that was paid for."""

    def test_a_second_ctrl_c_still_reports_everything(self):
        real, state = GraphRun._result, {"hits": 0}

        def interrupted_once(self):
            state["hits"] += 1
            if state["hits"] == 1:
                raise KeyboardInterrupt
            return real(self)
        with mock.patch.object(GraphRun, "_result", interrupted_once), self.assertRaises(KeyboardInterrupt) as ctx:
            load(http=lambda *a, **k: reply({**CHAT, "cost": 0.3})).run()
        result = ctx.exception.result
        self.assertEqual((result["w"], result.cost_usd, result.cost_exact), ("ok", 0.3, True))

    @unittest.skipUnless(hasattr(signal, "raise_signal"), "needs signals")
    def test_only_the_second_signal_raises(self):
        with cli_run._Interrupts() as interrupts:
            interrupts.phase = interrupts.RUN
            signal.raise_signal(signal.SIGINT)
            self.assertTrue(interrupts.stop_run.is_set())
            with self.assertRaises(KeyboardInterrupt):
                signal.raise_signal(signal.SIGINT)
            signal.raise_signal(signal.SIGINT)      # the report is being made
            interrupts.start_saving()
            self.assertGreater(interrupts.seconds_left(), 0)

    @unittest.skipUnless(hasattr(signal, "SIGHUP"), "needs SIGHUP")
    def test_an_ignored_hangup_stays_ignored(self):
        before = signal.signal(signal.SIGHUP, signal.SIG_IGN)
        try:
            with cli_run._Interrupts():
                self.assertEqual(signal.getsignal(signal.SIGHUP), signal.SIG_IGN)
            signal.signal(signal.SIGHUP, signal.SIG_DFL)
            with cli_run._Interrupts() as interrupts:
                interrupts.phase = interrupts.RUN
                signal.raise_signal(signal.SIGHUP)
                self.assertEqual(interrupts.source, "SIGHUP")
            self.assertEqual(signal.getsignal(signal.SIGHUP), signal.SIG_DFL)
        finally:
            signal.signal(signal.SIGHUP, before)

    def test_a_result_that_hangs_is_left_and_the_others_are_saved(self):
        release = threading.Event()
        self.addCleanup(release.set)

        def hang(url, path):
            release.wait(LONG)
            return ""
        graph = {"nodes": [{"id": i, "type": "upload", "name": i, "fields": {"image": "data:image/png;base64,iVBORw0KGgo="}}
                           for i in ("a", "b")], "links": []}
        link = "https://cdn.invalid/a.png?sig=s3cret"
        runs = {i: NodeRun() for i in ("a", "b")}
        for node_id, ref in (("a", MediaRef(link, downloader=hang)), ("b", MediaRef(graph["nodes"][1]["fields"]["image"]))):
            runs[node_id].status, runs[node_id].out = "done", {"image": ref}
        result = RunResult({i: run.out["image"] for i, run in runs.items()}, runs, [], 0.3, True, None)
        with tempfile.TemporaryDirectory() as folder:
            saved = ResultSaver(load(graph), result, folder, seconds_left=lambda: 0.0)
            saved.save_outputs()
            self.assertEqual([p.name for p in Path(folder).iterdir()], ["b.png"])
        (error,) = saved.errors
        self.assertEqual((error["node_id"], error["code"], error["url"]), ("a", "output-save-failed", link))
        self.assertNotIn("s3cret", error["message"])


@unittest.skipUnless(os.path.exists("/dev/full"), "needs /dev/full")
class LostStreamsTest(unittest.TestCase):
    def program(self, **streams):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "g.json"
            path.write_text(json.dumps({"nodes": [{"id": "u", "type": "upload", "name": "Pic", "fields": {
                "image": "data:image/png;base64,iVBORw0KGgo="}}], "links": []}))
            env = {**os.environ, "PYTHONPATH": str(Path(nanoodle.__file__).parents[1])}
            done = subprocess.run([sys.executable, "-m", "nanoodle", "run", str(path), "--out", folder + "/out", "--json"],
                                  env=env, timeout=300, **{"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, **streams})
            return done, [p.name for p in Path(folder, "out").iterdir()]

    def test_the_exit_code_says_whether_the_report_arrived(self):
        with open("/dev/full", "wb") as full:
            done, files = self.program(stdout=full)
            self.assertEqual((done.returncode, files), (1, ["Pic.png"]))
            self.assertIn(b"stdout", done.stderr)
            done, files = self.program(stderr=full)
            self.assertEqual((done.returncode, files), (0, ["Pic.png"]))
            self.assertIn("Pic", json.loads(done.stdout)["outputs"])

    def test_a_stream_that_is_not_there(self):
        with mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
            say("nobody hears this")
            self.assertFalse(put("x"))
        out = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
        with contextlib.redirect_stdout(out):
            self.assertTrue(put("\u5b57"))


class ReportTest(unittest.TestCase):
    def test_a_lost_link_is_only_in_url(self):
        from nanoodle.cli.report import _warning_entry
        entry = _warning_entry({"code": "download", "message": "left out", "node_id": "i", "name": "I", "url": "https://x?sig=1"})
        self.assertEqual(entry, {"code": "download", "message": "left out", "nodeId": "i", "url": "https://x?sig=1"})
        self.assertNotIn("url", _warning_entry(LoadWarning("odd", "graph")))


if __name__ == "__main__":
    unittest.main()
