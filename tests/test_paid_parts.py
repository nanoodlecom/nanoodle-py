"""Parts of a long text or recording: what is paid for is used, never bought twice and never given to two takes. The
shared cases show it for the command line, one run after another. Twin of nanoodle-js tests/paid-parts.test.mjs."""

import json
import os
import socket
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from nanoodle import NanoodleError, PaidParts, PartsFolder, RunError, Workflow, wav
from nanoodle.engine import Engine
from nanoodle.graph import Node
from nanoodle.media import media_bytes
from nanoodle.paid_parts import in_parts
from nanoodle.speech_parts import texts_to_speak
from nanoodle.transport import HttpResponse

THREE = "One two three four. Five six seven. Eight nine ten."
CATALOG = {"audio": [{"id": "m1", "supported_parameters": {"max_chars": 20, "voices": ["nova", "echo"]}}]}
SPEECH = {"nodes": [{"id": "s", "type": "tts", "name": "Voice", "fields": {"model": "m1", "prompt": THREE}}], "links": []}


def sound(level, count=800, rate=8000):
    samples = int(level * 32767).to_bytes(2, "little", signed=True) * count
    return wav.header(len(samples), rate, 1) + samples


def spoken(level):
    return HttpResponse(200, {"content-type": "audio/wav", "x-cost": "0.01"}, sound(level))


def as_json(body, status=200):
    return HttpResponse(status, {"content-type": "application/json"}, json.dumps(body).encode())


def broken():
    return as_json({"error": "broken"}, 500)


def levels(result):
    data = media_bytes(result.nodes["s"].out["audio"])[44:]
    return [round(int.from_bytes(data[at:at + 2], "little", signed=True) / 32767, 2) for at in range(800, len(data), 1600)]


class Provider:
    """Numbers its answers: the sound of request k has the level k / 100. ``answer(k, input)`` can replace one; k is None
    for a request that buys nothing."""

    def __init__(self, answer=lambda k, what: None):
        self.answer, self.sent, self.lock = answer, [], threading.Lock()

    def __call__(self, method, url, headers=None, body=None, timeout=None):
        if method != "POST":
            return self.answer(None, url)
        with self.lock:
            self.sent.append(json.loads(body)["input"])
            k = len(self.sent)
        return self.answer(k, self.sent[k - 1]) or spoken(k / 100)

    def starts(self):
        return [text[:4] for text in self.sent]


def workflow(http, graph=SPEECH, **options):
    return Workflow.from_dict(graph, **{"api_key": "test-key", "catalog": CATALOG, "http": http,
                                        "poll_intervals": {"audio": 0.001}, **options})


def at_once(*works):
    with ThreadPoolExecutor(len(works)) as pool:
        return [future.result() for future in [pool.submit(work) for work in works]]


def attempt(work):
    try:
        return work()
    except RunError as error:
        return error


class PaidPartsTest(unittest.TestCase):
    def assert_fails(self, work, code=None):
        with self.assertRaises(RunError) as caught:
            work()
        if code:
            self.assertEqual(caught.exception.code, code)
        return caught.exception

    def until(self, is_so):
        limit = time.monotonic() + 20
        while not is_so():
            self.assertLess(time.monotonic(), limit)
            time.sleep(0.005)

    def until_used_by(self, count, parts):
        """Whoever comes after a finished one buys its own."""
        self.until(lambda: [take.users for takes in list(parts._takes.values()) for take in takes] == [count])

    def folder(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return Path(temp.name) / "parts"

    def test_the_next_run_sends_only_the_parts_that_are_missing(self):
        provider = Provider(lambda k, what: broken() if k == 2 else None)
        wf = workflow(provider)
        error = self.assert_fails(wf.run)
        self.assertEqual(error.result.cost_usd, 0.01)
        self.assertRegex(str(error), r"broken.*Part 2 of 3 failed\. Run this step again: it sends only the parts that are "
                                     r"missing\.")
        self.assertEqual(levels(wf.run()), [0.01, 0.03, 0.04])
        self.assertEqual(provider.starts(), ["One ", "Five", "Five", "Eigh"])
        wf.run()
        self.assertEqual(len(provider.sent), 7, "a finished sound is not used again")

    def test_runs_at_the_same_time_never_share_the_parts_of_a_sound(self):
        provider = Provider()
        wf = workflow(provider)
        results = at_once(wf.run, wf.run)
        self.assertEqual(len(provider.sent), 6)
        self.assertEqual(len({level for result in results for level in levels(result)}), 6)

    def test_two_runs_that_failed_leave_a_part_each_and_each_is_used_once(self):
        fails, both = [True], threading.Barrier(2)

        def answer(_k, what):
            if fails[0] and what.startswith("One"):
                both.wait(20)       # so that neither run is over before the other begins
            return broken() if fails[0] and what.startswith("Five") else None
        provider = Provider(answer)
        wf = workflow(provider)
        for error in at_once(*[lambda: attempt(wf.run)] * 2):
            self.assertIsInstance(error, RunError)
        self.assertEqual(len(provider.sent), 4)
        fails[0] = False
        results = [wf.run(), wf.run()]
        self.assertEqual(len(provider.sent), 8)
        self.assertEqual(len({level for result in results for level in levels(result)}), 6)

    def test_other_settings_another_step_and_another_provider_have_parts_of_their_own(self):
        parts, provider = PaidParts(), Provider(lambda k, what: None if k % 2 else broken())
        for settings, options in (({}, {}), ({"s.voice": "echo"}, {}), ({}, {"base_url": "https://other.example"})):
            self.assert_fails(lambda s=settings, o=options: workflow(provider, parts=parts, **o).run({}, settings=s))
        self.assertEqual(provider.starts(), ["One ", "Five"] * 3)

    def stopped_run(self, **options):
        """A workflow whose run was stopped while the second part was on its way, and what lets that one arrive."""
        release, stop = threading.Event(), threading.Event()

        def answer(k, _what):
            if k == 2:
                stop.set()
                release.wait(20)
        provider = Provider(answer)
        wf = workflow(provider, **options)
        self.assert_fails(lambda: wf.run(cancel=stop), "cancelled")
        return wf, provider, release

    def test_a_stopped_run_ends_at_once_and_the_answer_that_comes_later_is_kept(self):
        parts = PaidParts()
        wf, provider, release = self.stopped_run(parts=parts)
        self.assertEqual(parts.sending, 1)
        self.assertTrue(parts.left)
        release.set()
        self.until(lambda: not parts.sending)
        self.assertEqual(levels(wf.run()), [0.01, 0.02, 0.03])
        self.assertEqual(len(provider.sent), 3)

    def test_a_step_that_was_not_waited_for_leaves_its_parts_too(self):
        """A second Ctrl-C makes the report while the step still runs."""
        for store in (PaidParts(), PartsFolder(self.folder())):
            left = []
            workflow(Provider(lambda k, what, left=left, store=store: left.append(store.left)), parts=store).run()
            self.assertEqual((left, store.left), ([True] * 3, False))

    def test_a_run_that_starts_while_that_answer_is_on_its_way_waits_for_it(self):
        wf, provider, release = self.stopped_run()
        threading.Timer(0.2, release.set).start()
        self.assertEqual(levels(wf.run()), [0.01, 0.02, 0.03])
        self.assertEqual(len(provider.sent), 3)

    def test_a_stop_ends_the_request_at_once_when_each_one_is_paid_on_its_own(self):
        parts = PaidParts()
        _wf, _provider, release = self.stopped_run(parts=parts, api_key="", payment=lambda _invoice: None)
        self.assertEqual(parts.sending, 0)
        release.set()

    def test_a_job_is_asked_for_again_after_a_stop_and_sent_again_only_when_it_failed(self):
        for ending, requests in (({"status": "failed", "error": "no luck"}, 4),
                                 ({"status": "completed", "audioUrl": "https://files.example/2.wav"}, 3)):
            stop, is_over, begun = threading.Event(), threading.Event(), []

            def hear(event, begun=begun):
                if event["type"] == "node-run-id":
                    begun.append(event["run_id"])

            def answer(k, what, ending=ending, stop=stop, is_over=is_over):
                if what.startswith("https://files.example"):
                    return spoken(0.5)
                if k is None:
                    stop.set()
                    return as_json(ending if is_over.is_set() else {"status": "pending"})
                return as_json({"runId": "r2", "status": "pending", "cost": 0.01}, 202) if k == 2 else None
            provider = Provider(answer)
            wf = workflow(provider)
            error = self.assert_fails(lambda wf=wf, stop=stop, hear=hear: wf.run(cancel=stop, on_progress=hear), "cancelled")
            self.assertEqual(error.result.nodes["s"].run_id, "r2")
            is_over.set()
            again = attempt(lambda wf=wf, hear=hear: wf.run(on_progress=hear))
            self.assertEqual((again.result if isinstance(again, RunError) else again).nodes["s"].run_id, "r2")
            self.assertEqual(begun, ["r2", "r2"], "the second run names the job that it goes on with")
            again = wf.run() if isinstance(again, RunError) else again
            self.assertEqual(len(provider.sent), requests)
            self.assertEqual(len(levels(again)), 3)

    def test_a_lone_half_of_an_emoji_goes_out_as_it_is_and_a_whole_one_is_not_cut(self):
        provider = Provider()
        text = "One \ud83d two three. Four five \U0001f600 six seven."
        workflow(provider, {"nodes": [{**SPEECH["nodes"][0], "fields": {**SPEECH["nodes"][0]["fields"], "prompt": text}}]}).run()
        self.assertGreater(len(provider.sent), 1)
        self.assertEqual(" ".join(provider.sent), text)

    def test_the_time_to_cut_a_text_grows_with_its_length_only(self):
        since = time.process_time()
        texts = texts_to_speak(Node("s", "tts", {"model": "m1"}), "слово " * 400_000, CATALOG)
        self.assertEqual((len(texts), texts[-1]), (133_334, "слово"))
        self.assertLess(time.process_time() - since, 8)

    def engine(self):
        return Engine("test-key", "https://api.example", http=None)

    def test_a_part_whose_job_is_gone_is_sent_again(self):
        for status in (404, 410):
            engine, store, take = self.engine(), PaidParts(), []

            def send(_i, job, engine=engine, take=take, status=status):
                take.append(job or "sent")
                if job:
                    raise NanoodleError("gone", status=status)
                if len(take) == 1:
                    engine._tls.sending.became("r1")
                    raise NanoodleError("lost")
                return "ok"

            def go(engine=engine, store=store, send=send):
                return in_parts(engine, store, "a", 1, send, lambda answers, _replace: answers[0])
            for message in ("lost", "gone"):
                with self.assertRaisesRegex(NanoodleError, message):
                    go()
            self.assertEqual(go(), "ok")
            self.assertEqual(take, ["sent", "r1", "sent"])

    def test_two_runs_of_a_recording_at_the_same_time_buy_its_parts_once(self):
        sent, parts = [], PaidParts()

        def http(*_args, **_options):
            sent.append(1)
            self.until_used_by(2, parts)
            return HttpResponse(200, {"content-type": "application/json", "x-cost": "0.01"},
                                json.dumps({"text": "part %d" % len(sent)}).encode())
        graph = {"nodes": [{"id": "a", "type": "aupload", "fields": {}},
                           {"id": "t", "type": "transcribe", "name": "Words", "fields": {"model": "m1"}}],
                 "links": [{"from": {"node": "a", "port": "audio"}, "to": {"node": "t", "port": "audio"}}]}
        wf = workflow(http, graph, catalog={"audio": [{"id": "m1"}]}, parts=parts)
        run = lambda: wf.run({"a": sound(0, 150 * 16000, 16000)})       # noqa: E731
        self.assertEqual([result["Words"] for result in at_once(run, run)], ["part 1 part 2"] * 2)
        self.assertEqual(len(sent), 2)

    def test_shared_parts_are_bought_once_by_runs_at_the_same_time(self):
        store, sent = PaidParts(), []

        def send(i, _job):
            sent.append(i)
            self.until_used_by(3, store)
            return i

        def go():
            return in_parts(self.engine(), store, "a", 3, send, lambda answers, _replace: answers, shared=True)
        self.assertEqual(at_once(go, go, go), [[0, 1, 2]] * 3)
        self.assertEqual(sent, [0, 1, 2])

    def test_a_sound_that_cannot_be_read_ends_the_purchase(self):
        def answer(k, _what):
            if k is None:
                return HttpResponse(403, {}, b"no")
            return as_json({"url": "https://files.example/2.wav", "cost": 0.01}) if k == 2 else None
        provider = Provider(answer)
        result = workflow(provider).run()
        self.assertEqual(len(provider.sent), 2)
        self.assertEqual(levels(result), [0.01])
        told, = [notice["message"] for notice in result.notices if notice["code"] == "text-cut"]
        self.assertIn("only the first 19 of 51 characters", told)

    # ---- in a folder ----

    def leave_parts(self, folder, failing=2):
        self.assert_fails(workflow(Provider(lambda k, what: broken() if k == failing else None),
                                   parts=PartsFolder(folder)).run)
        take, = folder.iterdir()
        return take

    def sent_by_the_next(self, folder):
        provider = Provider()
        self.result = workflow(provider, parts=PartsFolder(folder)).run()
        return provider.starts()

    def test_a_folder_keeps_the_parts_for_the_next_process_and_is_gone_when_they_are_used(self):
        folder = self.folder()
        take = self.leave_parts(folder)
        self.assertEqual([file.name for file in take.iterdir()], ["part-1.json"])
        self.assertNotIn("test-key", (take / "part-1.json").read_text())
        self.assertEqual(self.sent_by_the_next(folder), ["Five", "Eigh"])
        self.assertEqual(levels(self.result), [0.01, 0.01, 0.02])
        self.assertFalse(folder.exists())
        self.assert_fails(workflow(lambda *_args, **_options: broken(), parts=PartsFolder(folder)).run)
        self.assertFalse(folder.exists(), "nothing was paid for, so nothing is kept")

    def test_a_take_of_a_process_at_work_is_left_alone_and_one_of_a_process_that_is_gone_is_used(self):
        folder = self.folder()
        take = self.leave_parts(folder)

        def locked(pid, host, age):
            lock = take / "running"
            lock.write_text(json.dumps({"pid": pid, "host": host}))
            os.utime(lock, (time.time() - age,) * 2)
        locked(os.getppid(), socket.gethostname(), 0)
        self.assertEqual(len(self.sent_by_the_next(folder)), 3)
        locked(1, "elsewhere", 0)
        self.assertEqual(len(self.sent_by_the_next(folder)), 3)
        locked(1, "elsewhere", 60)
        self.assertEqual(len(self.sent_by_the_next(folder)), 2)

    def test_a_part_that_was_cut_off_on_disk_is_sent_again(self):
        folder = self.folder()
        (self.leave_parts(folder, 3) / "part-2.json").write_text('{"answer":"data:audio/wav;ba')
        self.assertEqual(self.sent_by_the_next(folder), ["Five", "Eigh"])

    def test_it_waits_for_an_answer_on_its_way_until_somebody_gives_up(self):
        parts = PartsFolder(self.folder())
        _wf, provider, release = self.stopped_run(parts=parts)
        threading.Timer(0.2, release.set).start()
        parts.wait()
        self.assertEqual(self.sent_by_the_next(Path(parts.folder)), ["Eigh"])
        parts = PartsFolder(self.folder())
        _wf, provider, release = self.stopped_run(parts=parts)
        parts.give_up()
        parts.wait()
        self.assertEqual(parts.sending, 1)
        release.set()
        self.until(lambda: not parts.sending)

    @unittest.skipIf(not hasattr(os, "getuid") or os.getuid() == 0, "needs a folder that nobody can write in")
    def test_without_a_folder_to_write_in_the_run_goes_on_and_the_parts_are_in_memory(self):
        folder, failures = self.folder(), []
        folder.mkdir(mode=0o500)
        provider = Provider(lambda k, what: broken() if k == 2 else None)
        wf = workflow(provider, parts=PartsFolder(folder, failures.append))
        self.assert_fails(wf.run)
        wf.run()
        self.assertEqual(len(provider.sent), 4)
        self.assertEqual([type(error) for error in failures], [PermissionError])
