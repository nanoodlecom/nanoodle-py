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

from nanoodle import NanoodleError, PaidParts, PartsFolder, RunError, Workflow, estimate_graph_cost, prompt_cap, wav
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


class SpeechTest(unittest.TestCase):
    MODEL = "qwen-audio-4-tts"
    RULE = "Han characters count twice. Other Unicode code points count once."

    def speech(self, text, cap=20000, wired=False, rule=RULE):
        fields = {"model": self.MODEL, "prompt": "A" if wired else text}
        graph = {"nodes": [{"id": "s", "type": "tts", "fields": fields}], "links": []}
        if wired:
            graph["nodes"].insert(0, {"id": "t", "type": "text", "fields": {"text": text}})
            graph["links"].append({"from": {"node": "t", "port": "text"}, "to": {"node": "s", "port": "prompt"}})
        return graph, {"audio": [{"id": self.MODEL, "pricing": {"per_thousand_chars": 0.02},
                                  "supported_parameters": {"max_chars": cap, "character_weighting": rule}}]}


class WeightedSpeechTest(SpeechTest):
    def test_the_run_and_the_forecast_count_the_same_spoken_text(self):
        prefix = "汉" * 9999 + "😀"
        for text, parts, units in (("  汉𠀀😀  ", ["汉𠀀😀"], 5), (prefix + "Z", [prefix + "Z"], 20000),
                                   (prefix + "𠀀A", [prefix, "𠀀A"], 20002)):
            for wired in (False, True):
                with self.subTest(units=units, wired=wired):
                    graph, catalog = self.speech(text, wired=wired)
                    provider = Provider()
                    wf = workflow(provider, graph, catalog=catalog)
                    item, = wf.estimate(strict=True).items
                    self.assertAlmostEqual(item["usd"], units * 0.02 / 1000)
                    self.assertEqual(item.get("requests", 1), len(parts))
                    if len(parts) > 1:
                        self.assertEqual(item["note"], "This text goes in 2 parts, one paid request each.")
                    wf.run()
                    self.assertEqual(provider.sent, parts)

    def test_the_declaration_controls_the_split_and_the_price(self):
        for rule, expected, units in ((self.RULE, ["汉。", "ab😀c", "汉"], 9), ("other", ["汉。", "ab😀", "c汉"], 8)):
            graph, catalog = self.speech("汉。ab😀c汉", 4, rule=rule)
            provider = Provider()
            workflow(provider, graph, catalog=catalog).run()
            self.assertEqual(provider.sent, expected)
            self.assertAlmostEqual(estimate_graph_cost(graph, catalog).usd, units * 0.02 / 1000)

    def test_sentence_threshold_uses_weighted_units_even_with_a_learned_cap(self):
        _, catalog = self.speech("")
        node = Node("s", "tts", {"model": self.MODEL})
        learned = {"audio:" + self.MODEL: 10}
        self.assertEqual(texts_to_speak(node, "汉汉。abcdefg", catalog, learned), ["汉汉。", "abcdefg"])
        self.assertEqual(texts_to_speak(node, "😀😀😀😀😀😀😀😀😀😀Z", catalog, learned), ["😀" * 10, "Z"])

    def test_one_han_character_must_fit_before_any_request(self):
        graph, catalog = self.speech("ab汉", 1, wired=True)
        provider = Provider()
        with self.assertRaises(NanoodleError) as caught:
            workflow(provider, graph, catalog=catalog).run()
        self.assertEqual(provider.sent, [])
        self.assertEqual(caught.exception.code, "unsupported-model-input")
        item, = estimate_graph_cost(graph, catalog).items
        self.assertIsNone(item["usd"])
        self.assertIn("A Han character needs two units", item["note"])

    def test_part_limit_counts_the_actual_units_without_inserted_spaces(self):
        graph, catalog = self.speech("汉" * 41, 2)
        provider = Provider()
        with self.assertRaises(NanoodleError) as caught:
            workflow(provider, graph, catalog=catalog).run()
        self.assertEqual(provider.sent, [])
        self.assertEqual(caught.exception.code, "unsupported-model-input")
        item, = estimate_graph_cost(graph, catalog).items
        self.assertEqual(item["requests"], 41)
        self.assertIn("82 characters, and at most about 80", item["note"])

    def test_unreadable_part_reports_only_the_billed_units_read_out(self):
        graph, catalog = self.speech("汉𠀀😀A汉汉", 4, wired=True)

        def answer(k, _what):
            if k is None:
                return HttpResponse(403, {}, b"no")
            return as_json({"url": "https://files.example/2.wav", "cost": 0.01}) if k == 2 else None

        provider = Provider(answer)
        result = workflow(provider, graph, catalog=catalog).run()
        self.assertEqual(provider.sent, ["汉𠀀", "😀A汉"])
        note, = [notice["message"] for notice in result.notices if notice["code"] == "text-cut"]
        self.assertIn("only the first 4 of 10 characters", note)


class ByteSpeechTest(SpeechTest):
    MODEL = "kotoba-technologies/kotoba-tts/v2/tts/ws"

    def byte_speech(self, text, cap=12000, wired=False):
        graph, _ = self.speech(text, wired=wired)
        return graph, {"audio": [{"id": self.MODEL, "pricing": {"per_thousand_utf8_bytes": 0.0255},
                                  "supported_parameters": {"max_input_bytes": cap}}]}

    def test_utf8_split_and_quote_follow_the_sent_bytes(self):
        prefix = "日" * 3998 + "😀"
        for text, expected in (("  é日😀  ", ["é日😀"]), (prefix + "é", [prefix + "é"]),
                               (prefix + "本A", [prefix, "本A"])):
            for wired in (True, False):
                with self.subTest(wired=wired, parts=len(expected)):
                    graph, catalog = self.byte_speech(text, wired=wired)
                    provider = Provider()
                    wf = workflow(provider, graph, catalog=catalog)
                    item, = wf.estimate(strict=True).items
                    self.assertEqual(item.get("requests", 1), len(expected))
                    self.assertAlmostEqual(item["usd"], sum(len(s.encode()) for s in expected) * 0.0255 / 1000)
                    wf.run()
                    self.assertEqual(provider.sent, expected)

    def test_byte_limits_require_a_rate_and_keep_existing_character_limits(self):
        graph, catalog = self.byte_speech("abc")
        node, row = graph["nodes"][0], catalog["audio"][0]
        self.assertEqual(prompt_cap(node, catalog), 12000)
        self.assertEqual(prompt_cap(node, catalog, {"audio:" + self.MODEL: 10}), 10)
        self.assertIsNone(prompt_cap(dict(node, type="music"), catalog))
        for bad in (None, 0, -1, "invalid", False, float("inf")):
            row["pricing"]["per_thousand_utf8_bytes"] = bad
            self.assertIsNone(prompt_cap(node, catalog))
            self.assertIsNone(estimate_graph_cost(graph, catalog).items[0]["usd"])
        row["pricing"]["per_thousand_utf8_bytes"] = 0.0255
        for bad in (None, 0, -1, "invalid", True, 5.5, 2 ** 53, float("inf")):
            row["supported_parameters"]["max_input_bytes"] = bad
            self.assertIsNone(prompt_cap(node, catalog))
            self.assertIsNone(estimate_graph_cost(graph, catalog).items[0]["usd"])
        row["supported_parameters"] = {"max_input_bytes": "5"}
        self.assertEqual(prompt_cap(node, catalog), 5)
        row["supported_parameters"] = {"max_input_bytes": 5, "max_chars": "3"}
        self.assertEqual(prompt_cap(node, catalog), 3)
        self.assertEqual(texts_to_speak(node, "日本語", catalog), ["日本語"])
        row["supported_parameters"] = {"max_input_bytes": 5, "character_weighting": self.RULE}
        self.assertIsNone(prompt_cap(node, catalog))
        self.assertEqual(texts_to_speak(node, "日本語", catalog), ["日本語"])

    def test_missing_wired_text_is_a_guess_only_if_the_price_depends_on_it(self):
        for port in ("prompt", "extraJson"):
            graph, catalog = self.byte_speech("A", wired=True)
            graph["nodes"][0] = {"id": "t", "type": "llm", "fields": {"model": "writer", "prompt": "hi"}}
            graph["links"][0]["to"]["port"] = port
            item = estimate_graph_cost(graph, catalog).items[-1]
            self.assertAlmostEqual(item["usd"], 0.0255 * 600 / 1000)
            self.assertEqual(item["basis"], "guess")
            self.assertIn("600 units are priced", item["guesses"][0])
            self.assertIsNone(estimate_graph_cost(graph, catalog, strict=True).items[-1]["usd"])
            if port == "prompt":
                catalog["audio"][0]["pricing"] = {"per_generation": 0.42}
                self.assertEqual(estimate_graph_cost(graph, catalog, strict=True).items[-1]["usd"], 0.42)

    def test_unreadable_parts_disclose_the_bytes_spoken(self):
        graph, catalog = self.byte_speech("日😀é", 4)

        def answer(k, _what):
            if k is None:
                return HttpResponse(403, {}, b"no")
            return as_json({"url": "https://files.example/2.wav", "cost": 0.01}) if k == 2 else None

        provider = Provider(answer)
        with self.assertWarnsRegex(RuntimeWarning, "only the first 3 of 9 UTF-8 bytes"):
            workflow(provider, graph, catalog=catalog).run()
        self.assertEqual(provider.sent, ["日", "😀"])

    def test_learned_limits_word_boundaries_and_advanced_input_count_bytes(self):
        graph, catalog = self.byte_speech("ignored", cap=12)
        node = graph["nodes"][0]
        self.assertEqual(texts_to_speak(node, "日。abcdefg", catalog, {"audio:" + self.MODEL: 10}), ["日。", "abcdefg"])
        self.assertEqual(texts_to_speak(node, "a\ud800b", catalog, {"audio:" + self.MODEL: 4}), ["a�", "b"])
        node["fields"]["extraJson"] = json.dumps({"input": "😀" * 4})
        provider = Provider()
        wf = workflow(provider, graph, catalog=catalog)
        self.assertAlmostEqual(wf.estimate().usd, 0.0255 * 16 / 1000)
        wf.run()
        self.assertEqual(provider.sent, ["😀" * 3, "😀"])

    def test_too_wide_or_too_many_parts_stop_before_any_request(self):
        for text, message in (("abc😀", "A character needs more UTF-8 bytes"),
                              ("日" * 41, "123 UTF-8 bytes, and at most about 120")):
            graph, catalog = self.byte_speech(text, 3, wired=True)
            provider = Provider()
            wf = workflow(provider, graph, catalog=catalog)
            with self.assertRaisesRegex(NanoodleError, message) as caught:
                wf.run()
            self.assertEqual(provider.sent, [])
            self.assertEqual(caught.exception.code, "unsupported-model-input")
            item, = wf.estimate().items
            self.assertIn(message, item["note"])
            if text == "abc😀":
                self.assertIsNone(item["usd"])


class SpeechInputTest(SpeechTest):
    @staticmethod
    def override(graph, value, wired):
        speech = graph["nodes"][-1]
        extra = json.dumps({"input": value, "seed": 12})
        if wired:
            speech["fields"]["extraJson"] = '{"input":"stale"}'
            graph["nodes"].insert(0, {"id": "e", "type": "text", "fields": {"text": extra}})
            graph["links"].append({"from": {"node": "e", "port": "text"}, "to": {"node": "s", "port": "extraJson"}})
        else:
            speech["fields"]["extraJson"] = extra

    def test_override_sets_the_parts_and_their_prices(self):
        for prompt, override, rule, expected, units in (
                ("x" * 180, " XY ", None, [" XY "], 4),
                ("x", "  xy  ", self.RULE, ["xy"], 2),
                ("x", "汉𠀀😀AB", self.RULE, ["汉𠀀", "😀AB"], 7),
                ("x", "汉汉𠀀A", None, ["汉汉𠀀", "A"], 5)):
            for wired in (False, True):
                with self.subTest(override=override, rule=rule, wired=wired):
                    graph, catalog = self.speech(prompt, 4, wired=True, rule=rule)
                    self.override(graph, override, wired)
                    provider = Provider()
                    wf = workflow(provider, graph, catalog=catalog)
                    item, = wf.estimate().items
                    self.assertAlmostEqual(item["usd"], units * 0.02 / 1000)
                    self.assertEqual(item["basis"], "guess" if wired else "catalog")
                    self.assertEqual(item.get("requests", 1), len(expected))
                    self.assertIsNone(wf.estimate(strict=True).items[0]["usd"])
                    wf.run()
                    self.assertEqual(provider.sent, expected)

    def test_explicit_input_must_be_nonblank_text(self):
        for value in (None, False, 4, [], {}, "", " \t "):
            for wired in (False, True):
                with self.subTest(value=value, wired=wired):
                    graph, catalog = self.speech("valid prompt", 4)
                    self.override(graph, value, wired)
                    provider = Provider()
                    wf = workflow(provider, graph, catalog=catalog)
                    with self.assertRaisesRegex(NanoodleError, "The extraJson.input setting for Speech") as caught:
                        wf.run()
                    self.assertEqual(caught.exception.code, "invalid-setting")
                    self.assertEqual(provider.sent, [])
                    item, = wf.estimate().items
                    self.assertIsNone(item["usd"])
                    self.assertIn("must be a nonempty string", item["note"])

    def test_a_long_override_checks_the_list_before_another_step_can_be_paid(self):
        graph, catalog = self.speech("short", 10)
        self.override(graph, "汉" * 205, wired=True)
        graph["nodes"].insert(0, {"id": "l", "type": "llm", "fields": {"model": "m", "prompt": "hello"}})
        calls = []

        def http(method, url, **_kwargs):
            calls.append((method, url.split("/")[-1]))
            return as_json({"data": catalog["audio"]})

        with self.assertRaises(NanoodleError) as caught:
            workflow(http, graph, catalog={}).run()
        self.assertEqual(caught.exception.code, "unsupported-model-input")
        self.assertEqual(calls, [("GET", "audio-models")])

    def test_an_override_still_requires_a_prompt_and_voice_design_remains_one_request(self):
        graph, catalog = self.speech("", 4)
        self.override(graph, "ABCDEFGHI", wired=False)
        provider = Provider()
        with self.assertRaises(NanoodleError) as caught:
            workflow(provider, graph, catalog=catalog).run()
        self.assertEqual(caught.exception.code, "missing-input")
        self.assertEqual(provider.sent, [])
        graph["nodes"][0]["fields"].update(model="voice-design", prompt="hi")
        catalog["audio"][0]["id"] = "voice-design"
        workflow(provider, graph, catalog=catalog).run()
        self.assertEqual(provider.sent, ["ABCDEFGHI"])

    def test_a_learned_limit_applies_before_another_request_can_be_paid(self):
        for explicit in (False, True):
            for listed, learned in ((10, 500), (500, 10)):
                with self.subTest(explicit=explicit, listed=listed):
                    text = "x" * 410 if explicit else "汉" * 205
                    graph, catalog = self.speech("p" if explicit else text, listed, rule=None if explicit else self.RULE)
                    if explicit:
                        self.override(graph, text, wired=False)
                    provider = Provider()
                    wf = workflow(provider, graph, catalog=catalog)
                    wf._prompt_caps["audio:" + self.MODEL] = learned
                    if learned == 10:
                        with self.assertRaises(NanoodleError) as caught:
                            wf.run()
                        self.assertEqual(caught.exception.code, "unsupported-model-input")
                        self.assertEqual(provider.sent, [])
                    else:
                        wf.run()
                        self.assertEqual(provider.sent, [text])

    def test_unknown_wired_advanced_settings_leave_the_number_of_parts_open(self):
        graph, catalog = self.speech("abcdef", 2)
        self.override(graph, "ok", wired=True)
        graph["nodes"][0].update(type="llm", fields={"model": "m", "prompt": "p"})
        item = next(i for i in estimate_graph_cost(graph, catalog).items if i["node_id"] == "s")
        self.assertNotIn("requests", item)
        self.assertEqual(item["basis"], "guess")
        self.assertAlmostEqual(item["usd"], 600 * 0.02 / 1000)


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
