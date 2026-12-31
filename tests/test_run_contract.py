"""What a run promises, the same in the three executors: checks before the first request,
skipped failures, time limits, cancellation, order, codes, events and an honest cost."""

import json
import queue
import threading
import time
import unittest
import warnings
from unittest import mock

from nanoodle import NanoodleError, RunError, Workflow, billing, workflow
from nanoodle.decide import decide_merge_orders
from nanoodle.engine import Engine
from nanoodle.fields import json_text
from nanoodle.graph import Node
from nanoodle.iodef import InputResolver
from nanoodle.transport import HttpResponse, RequestNotSent

IMG = "data:image/png;base64,iVBORw0KGgo="


def link(source, port, target, to_port):
    return {"from": {"node": source, "port": port}, "to": {"node": target, "port": to_port}}


def step(nid, ntype, **fields):
    return {"id": nid, "type": ntype, "fields": fields}


def llm(nid, **fields):
    return step(nid, "llm", **{"model": "m", "prompt": "hi", **fields})


def chat(text="ok", cost=0.01, status=200):
    body = {"choices": [{"message": {"content": text}}]}
    if cost is not None:
        body["cost"] = cost
    return HttpResponse(status, {"content-type": "application/json"}, json.dumps(body).encode())


def decision(yes):
    return HttpResponse(200, {}, json.dumps({
        "answers": {"answer": {"type": "noul", "noul": yes}}, "usage": {"cost": 0.002}}).encode())


class FakeProvider(object):
    """An http= callable: counts requests and answers by the prompt of a chat request."""

    def __init__(self, answer=None):
        self.bodies = []
        self.answer = answer or (lambda prompt: chat())

    def __call__(self, method, url, headers=None, body=None, timeout=None):
        body = json.loads(body) if body else {}
        self.bodies.append(body)
        messages = body.get("messages") or [{"content": ""}]
        return self.answer(messages[-1]["content"])


class RunCase(unittest.TestCase):
    def setUp(self):
        self.http = FakeProvider()
        self.events = []

    def workflow(self, nodes, links=(), key="k", **opts):
        return Workflow.from_dict({"nodes": list(nodes), "links": list(links)}, api_key=key, http=self.http, **opts)

    def run_graph(self, nodes, links=(), **opts):
        return self.workflow(nodes, links).run(on_progress=self.events.append, **opts)

    def fail_graph(self, nodes, links=(), **opts):
        with self.assertRaises(RunError) as ctx:
            self.run_graph(nodes, links, **opts)
        return ctx.exception


class PreflightTest(RunCase):
    """A paid step comes first in every graph here, so a request means money was lost."""

    def refuse(self, code, text, nodes, links=(), key="k", inputs=None, settings=None):
        with self.assertRaises(NanoodleError) as ctx:
            self.workflow([llm("paid"), *nodes], links, key=key).run(inputs, settings)
        self.assertNotIsInstance(ctx.exception, RunError)
        self.assertIn(text, str(ctx.exception))
        self.assertEqual(ctx.exception.code, code)
        self.assertEqual(self.http.bodies, [])

    def test_no_model(self):
        self.refuse("no-model", "pick a model first (node b)", [llm("b", model=" ")])

    def test_missing_media(self):
        for ntype, text in (("vision", "no image input"), ("ivideo", "no image input"),
                            ("vedit", "no video input"), ("edit", "no image input"),
                            ("remix", "no audio"), ("lipsync", "no image input")):
            with self.subTest(ntype=ntype):
                self.refuse("missing-input", text, [step("b", ntype, model="m", prompt="p", q="q")])

    def test_a_prompt_of_spaces(self):
        """The step says so itself, after what else it misses. In the other executors too."""
        for ntype, text in (("llm", "no prompt"), ("image", "no prompt"), ("tvideo", "no prompt"),
                            ("music", "describe the track"), ("tts", "something to say")):
            with self.subTest(ntype=ntype):
                self.refuse("missing-input", text, [step("b", ntype, model="m", prompt=" \n")])
        self.refuse("no-model", "pick a model first (node c)",
                    [step("c", "image", model="", prompt="p"), step("b", "image", model="m", prompt=" ")])

    def test_choice_without_options(self):
        for fields in ({}, {"onError": "skip"}):      # nobody can pick, so no step before it is paid for
            self.refuse("missing-input", "Choice", [step("c", "choice", options=" \n", **fields)])

    def test_a_wired_time_limit_of_a_film_is_read_before_the_run_or_when_its_turn_comes(self):
        """A Text step holds it already. What a Split text step brings only the run can tell."""
        held, film = [step("t", "text", text="16:9"), step("x", "vlettering", text="Hi")], link("t", "text", "x", "timeoutMs")
        self.refuse("invalid-timeout", "timeoutMs", held, [film])
        held[0]["fields"]["text"] = '{"limit": "16:9"}'
        wf = Workflow.from_dict({"nodes": [*held, step("s", "split", names="limit")],
                                 "links": [link("t", "text", "s", "text"), link("s", "limit", "x", "timeoutMs")]})
        with mock.patch("nanoodle.preflight.check_tool"), self.assertRaises(RunError) as ctx:
            wf.run()
        nodes = ctx.exception.result.nodes
        self.assertEqual((nodes["s"].status, nodes["x"].code), ("done", "invalid-timeout"))

    def test_decide_without_enough_to_decide(self):
        self.refuse("missing-input", "at least two labels",
                    [step("d", "decide", model="m", mode="choose", question="q", options="one")],
                    [link("paid", "text", "d", "text")])
        self.refuse("missing-input", "2 to 10 levels",
                    [step("d", "decide", model="m", mode="score", question="q", levels="one")],
                    [link("paid", "text", "d", "text")])
        self.refuse("missing-input", "2 or more", [
            step("u", "upload", image=IMG), step("d", "decide", model="m", mode="pick", question="q")],
            [link("u", "image", "d", "img")])

    def test_no_key(self):
        self.refuse("no-key", "no API key", [], key="")

    def test_no_ffmpeg(self):
        nodes = [step("u", "vupload", video="data:video/mp4;base64,AAAA"), step("r", "vframes")]
        with mock.patch("nanoodle.local_media.shutil.which", return_value=None):
            self.refuse("missing-tool", "need ffmpeg", nodes, [link("u", "video", "r", "video")])

    def test_a_list_in_a_text_field(self):
        self.refuse("invalid-input", "expects text", [llm("b", system=["a"])])

    def test_bad_values_from_the_caller(self):
        self.refuse("unknown-input", "nope", [], inputs={"nope": "x"})
        self.refuse("invalid-input", "expects text", [], inputs={"paid.prompt": {"a": 1}})
        self.refuse("unknown-setting", "nope", [], settings={"nope": "x"})
        self.refuse("invalid-setting", "expects a number", [], settings={"paid.temperature": "hot"})
        self.refuse("invalid-setting", "single value", [], settings={"paid.temperature": [1]})

    def test_bad_limits(self):
        self.refuse("invalid-timeout", "node b timeoutMs expects milliseconds", [llm("b", timeoutMs=-1)])
        with self.assertRaises(NanoodleError) as ctx:
            self.workflow([llm("a")]).run(timeout_ms="soon")
        self.assertEqual(ctx.exception.code, "invalid-timeout")
        for value in (0, 1.5, True, "4"):
            with self.subTest(value=value), self.assertRaisesRegex(NanoodleError, "max_concurrency"):
                self.workflow([llm("a")]).run(max_concurrency=value)
        self.assertEqual(self.http.bodies, [])

    def test_graph_errors(self):
        self.refuse("cycle", "cycle", [step("a", "join"), step("b", "join")],
                    [link("a", "text", "b", "a"), link("b", "text", "a", "a")])
        self.refuse("competing-input-wires", "", [step("x", "text", text="1"), step("y", "text", text="2")],
                    [link("x", "text", "paid", "prompt"), link("y", "text", "paid", "prompt")])
        self.refuse("missing-wire-node", "", [], [link("gone", "text", "paid", "prompt")])
        self.refuse("unknown-node-type", "unknown node type", [step("z", "from-the-future")])

    def test_steps_that_may_not_run_are_exempt(self):
        """A bad step behind a gate, or one whose failure is skipped, does not stop the run."""
        result = self.run_graph([llm("a"), llm("b", model="", onError="skip")])
        self.assertEqual(result.nodes["a"].status, "done")
        self.assertEqual((result.nodes["b"].status, result.nodes["b"].code), ("skipped", "no-model"))

        gate = step("d", "decide", model="judge", mode="yesno", question="q", gate=True)
        self.http.answer = lambda _prompt: decision(0.1)
        result = self.run_graph([step("t", "text", text="x"), gate, llm("b", model="")],
                                [link("t", "text", "d", "text"), link("d", "text", "b", "prompt")])
        self.assertEqual((result.nodes["b"].status, result.nodes["b"].gated_by), ("skipped", "d"))

    def test_a_wired_model_is_not_missing(self):
        self.run_graph([step("t", "text", text="chosen"), llm("a", model="")], [link("t", "text", "a", "model")])
        self.assertEqual(self.http.bodies[0]["model"], "chosen")


class OnErrorTest(RunCase):
    def setUp(self):
        super().setUp()
        self.http.answer = lambda prompt: chat(cost=None, status=500) if prompt == "bad" else chat(prompt.upper())

    def test_a_skipped_failure_leaves_its_input_empty_and_the_run_goes_on(self):
        result = self.run_graph(
            [llm("bad", prompt="bad", onError="skip"), step("t", "text", text="b"), step("j", "join", sep="-")],
            [link("bad", "text", "j", "a"), link("t", "text", "j", "b")])
        self.assertEqual(result["j"], "b")
        bad = result.nodes["bad"]
        self.assertEqual((bad.status, bad.skip_reason, bad.code, bad.out), ("skipped", "error", "http", {}))
        self.assertEqual([(e["node_id"], e["code"]) for e in result.errors], [("bad", "http")])
        self.assertFalse(result.cost_exact)
        event = next(e for e in self.events if e["node_id"] == "bad" and e["type"] != "node-start")
        self.assertEqual((event["type"], event["reason"], event["code"]), ("node-skipped", "error", "http"))

    def test_a_fallback_shares_the_input(self):
        nodes = [llm("a", prompt="bad", onError="skip"), llm("b", prompt="good"), llm("c", prompt="")]
        links = [link("a", "text", "c", "prompt"), link("b", "text", "c", "prompt")]
        self.assertEqual(self.run_graph(nodes, links)["c"], "GOOD")
        nodes[0]["fields"]["prompt"] = "fine"
        error = self.fail_graph(nodes, links)
        self.assertEqual(error.result.nodes["c"].code, "competing-input-wires")

    def test_all_inputs_skipped_fails_the_step(self):
        error = self.fail_graph([llm("a", prompt="bad", onError="skip"), llm("b", prompt="")],
                                [link("a", "text", "b", "prompt")])
        self.assertEqual(error.code, "http")
        run = error.result.nodes["b"]
        self.assertEqual((run.code, run.error), ("inputs-skipped", "all inputs were skipped after failing: LLM"))
        self.assertEqual(len(self.http.bodies), 1)

    def test_every_output_skipped_is_a_failed_run(self):
        error = self.fail_graph([llm("a", prompt="bad", onError="skip")])
        self.assertIn("every output was skipped", str(error))
        self.assertEqual(error.code, "http")

    def test_errors_are_ordered_by_the_graph_and_name_the_cause(self):
        def answer(prompt):
            time.sleep(0.15 if prompt == "slow" else 0)
            return chat(cost=None, status=500)
        self.http.answer = answer
        error = self.fail_graph([llm("a", prompt="slow"), llm("b", prompt="quick"), llm("c", prompt="")],
                                [link("a", "text", "c", "prompt")])
        self.assertEqual([(e["node_id"], e["code"]) for e in error.result.errors],
                         [("a", "http"), ("b", "http"), ("c", "upstream-failed")])
        self.assertTrue(error.result.nodes["c"].error.startswith("upstream failed: "))
        self.assertIn("root cause", str(error))
        self.assertEqual(error.code, "http")


class LimitsTest(RunCase):
    def setUp(self):
        super().setUp()
        self.release = threading.Event()
        self.addCleanup(self.release.set)

        def answer(prompt):
            if prompt == "hang":
                self.release.wait(5)
            return chat(prompt)
        self.http.answer = answer

    def test_a_step_limit_ends_only_that_step(self):
        started = time.monotonic()
        error = self.fail_graph([llm("a", prompt="hang", timeoutMs="100"), llm("b", prompt="fine")])
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual((error.result.nodes["a"].code, error.result.nodes["a"].error),
                         ("timeout", "node timed out after 100ms"))
        self.assertEqual(error.result["b"], "fine")
        self.assertFalse(error.result.cost_exact)

    def test_a_step_limit_can_be_skipped_and_comes_from_a_wire(self):
        result = self.run_graph([step("ms", "text", text="100"), llm("a", prompt="hang", onError="skip"), llm("b")],
                                [link("ms", "text", "a", "timeoutMs")])
        self.assertEqual((result.nodes["a"].status, result.nodes["a"].code), ("skipped", "timeout"))

    def test_a_run_limit_is_not_skipped(self):
        for limit in ({"timeout": 0.1}, {"timeout_ms": 100}, {"timeout": 60, "timeout_ms": 100}):
            with self.subTest(limit=limit):
                error = self.fail_graph([llm("a", prompt="hang", onError="skip"), llm("b", prompt="")],
                                        [link("a", "text", "b", "prompt")], **limit)
                self.assertEqual(error.code, "timeout")
                self.assertEqual({n.code for n in error.result.nodes.values()}, {"timeout"})
                self.assertIn("run timed out after 0.1s", str(error))

    def test_a_step_that_notices_the_end_of_the_run_first_is_not_skipped(self):
        cancel = threading.Event()

        def answer(_prompt):
            time.sleep(0.15)
            cancel.set()
            return chat(status=400)
        self.http.answer = answer
        for code, limit in (("timeout", {"timeout": 0.1}), ("cancelled", {"cancel": cancel})):
            with self.subTest(code), mock.patch("nanoodle.scheduler.GraphRun._wait_seconds", return_value=None):
                error = self.fail_graph([llm("a", onError="skip"), step("t", "text", text="done")], **limit)
                self.assertEqual((error.code, error.result.nodes["a"].status), (code, "error"))
            cancel.clear()

    def test_no_limit_and_no_work(self):
        self.assertEqual(self.run_graph([llm("a", prompt="x", timeoutMs=0)], timeout_ms=0)["a"], "x")
        self.http.bodies.clear()
        self.assertEqual(self.fail_graph([llm("a")], timeout=0).code, "timeout")
        self.assertEqual(self.http.bodies, [])

    def test_cancel_from_another_thread_keeps_what_was_paid(self):
        cancel = threading.Event()
        started = time.monotonic()
        threading.Timer(0.2, cancel.set).start()
        error = self.fail_graph([llm("a", prompt="fine"), llm("b", prompt="hang"), llm("c", prompt="")],
                                [link("b", "text", "c", "prompt")], cancel=cancel)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(error.code, "cancelled")
        self.assertEqual(error.result["a"], "fine")
        self.assertEqual({nid: run.code for nid, run in error.result.nodes.items()},
                         {"a": None, "b": "cancelled", "c": "cancelled"})
        self.assertAlmostEqual(error.result.cost_usd, 0.01)
        self.assertFalse(error.result.cost_exact)

    def test_a_run_cancelled_before_it_starts_sends_nothing(self):
        cancel = threading.Event()
        cancel.set()
        error = self.fail_graph([llm("a")], cancel=cancel)
        self.assertEqual((error.code, self.http.bodies, error.result.cost_exact), ("cancelled", [], True))

    def test_stopping_does_not_start_steps_that_wait_for_a_slot(self):
        # Hold the clock until both requests arrive. Let it run after 3 s even if a worker never starts.
        now = time.monotonic
        start = now()

        def clock():
            return start if len(self.http.bodies) < 2 and now() - start < 3 else now()

        with mock.patch.object(time, "monotonic", clock):
            error = self.fail_graph([llm("n%d" % i, prompt="hang") for i in range(6)],
                                    timeout=0.1, max_concurrency=2)
        self.assertEqual({n.code for n in error.result.nodes.values()}, {"timeout"})
        self.assertEqual(len(self.http.bodies), 2)
        ends = [e["node_id"] for e in self.events if e["type"] == "node-error"]
        self.assertEqual(sorted(ends), ["n%d" % i for i in range(6)])

    def test_max_concurrency(self):
        lock, state = threading.Lock(), {"now": 0, "most": 0}

        def answer(_prompt):
            with lock:
                state["now"] += 1
                state["most"] = max(state["most"], state["now"])
            time.sleep(0.02)
            with lock:
                state["now"] -= 1
            return chat()
        self.http.answer = answer
        for limit, most in ((1, 1), (3, 3), (None, 32)):
            state["most"] = 0
            options = {} if limit is None else {"max_concurrency": limit}
            self.run_graph([llm("n%d" % i) for i in range(40 if limit is None else 9)], **options)
            self.assertLessEqual(state["most"], most)
            self.assertGreater(state["most"], 0 if limit == 1 else 1)

    def test_an_unexpected_exception_is_that_steps_error(self):
        original = Engine.run_node

        def run_node(engine, node, inputs, on_cost):
            if node.id == "a":
                raise ZeroDivisionError("a bug")
            return original(engine, node, inputs, on_cost)
        with mock.patch.object(Engine, "run_node", run_node):
            error = self.fail_graph([llm("a"), llm("b", prompt="fine")], timeout=5)
        self.assertEqual((error.result.nodes["a"].error, error.result.nodes["a"].code), ("a bug", None))
        self.assertEqual(error.result["b"], "fine")

    def test_an_interrupt_carries_what_was_paid(self):
        def on_progress(event):
            if event["type"] == "node-done":
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt) as ctx:
            self.workflow([llm("a"), llm("b")]).run(on_progress=on_progress, max_concurrency=1)
        self.assertAlmostEqual(ctx.exception.result.cost_usd, 0.01)
        self.assertEqual(ctx.exception.result.nodes["b"].code, "cancelled")


class CostExactTest(RunCase):
    """The cost is exact unless a request that can bill went out and no price came back."""

    def exact(self, answer, **opts):
        self.http.answer = answer
        try:
            return self.run_graph([llm("a")], **opts).cost_exact
        except RunError as error:
            return error.result.cost_exact

    def test_what_was_sent_decides(self):
        def unreachable(_prompt):
            raise RequestNotSent("could not reach the server")

        def broken_off(_prompt):
            raise NanoodleError("could not reach the server (timed out)", code="network")
        for name, answer, exact in (
                ("priced", lambda _p: chat(), True), ("no price", lambda _p: chat(cost=None), False),
                ("server error", lambda _p: chat(cost=None, status=500), False),
                ("bad request", lambda _p: chat(cost=None, status=400), False),
                ("refused key", lambda _p: chat(cost=None, status=401), True),
                ("no money", lambda _p: chat(cost=None, status=402), True),
                ("no such model", lambda _p: chat(cost=None, status=404), True),
                ("never sent", unreachable, True), ("maybe sent", broken_off, False)):
            with self.subTest(name):
                self.assertIs(self.exact(answer), exact)

    def test_local_steps_are_exact(self):
        self.assertTrue(self.run_graph([step("t", "text", text="x")]).cost_exact)


class ValuesTest(RunCase):
    def test_text_is_text_in_javascript_spelling(self):
        result = self.run_graph([step("t", "text", text=5.0), step("j", "join", sep="")], [link("t", "text", "j", "a")])
        self.assertEqual(result["j"], "5")
        self.run_graph([llm("a", prompt=True)])
        self.assertEqual(self.http.bodies[0]["messages"][-1]["content"], "true")

    def test_a_stored_number_that_cannot_be_read_is_not_set(self):
        for stored, sent in (("abc", 0.8), ("1_0", 0.8), ("nan", 0.8), ("", 0.8), (" 1 ", 1), ("0x1", 1), (True, 0.8)):
            with self.subTest(stored=stored):
                self.http.bodies.clear()
                self.run_graph([llm("a", temperature=stored)])
                self.assertEqual(self.http.bodies[0]["temperature"], sent)

    def test_a_stored_setting_goes_out_as_it_is_written(self):
        self.http.answer = lambda _prompt: HttpResponse(400, {}, b"stop here")
        self.fail_graph([step("i", "image", model="m", prompt="p", size=" 1k ")])
        self.assertEqual(self.http.bodies[0]["size"], " 1k ", "only the link of a file is trimmed")

    def test_a_wired_number_that_cannot_be_read_is_an_error(self):
        nodes, links = [step("t", "text", text="abc"), llm("a")], [link("t", "text", "a", "maxTokens")]
        with self.assertRaises(NanoodleError) as ctx:
            self.run_graph([llm("paid"), *nodes], links)
        self.assertNotIsInstance(ctx.exception, RunError)
        self.assertEqual((ctx.exception.code, str(ctx.exception)),
                         ("invalid-setting", 'maxTokens expects a number — got "abc" (node a)'))
        self.assertEqual(self.http.bodies, [])
        nodes[0]["fields"]["text"] = " 25 "
        self.run_graph(nodes, links)
        self.assertEqual(self.http.bodies[0]["max_tokens"], 25)

    def test_a_run_leaves_the_loaded_graph_alone(self):
        wf = self.workflow([llm("a", temperature="0.2", prompt="saved")])
        wf.run({"a.prompt": "mine"}, {"a.temperature": 1})
        self.assertEqual(wf.graph.node("a").fields, {"model": "m", "prompt": "saved", "temperature": "0.2"})

    def test_media_inputs(self):
        wf = self.workflow([step("u", "upload")], key="")
        png = b"\x89PNG\r\n\x1a\n"
        expected = "data:image/png;base64,iVBORw0KGgo="
        for value in (png, bytearray(png), memoryview(png), {"data": png}, {"data": "iVBORw0KGgo="}, " %s " % expected):
            with self.subTest(kind=type(value).__name__):
                self.assertEqual(str(wf.run({"u.image": value})["u"]), expected)
        for value in ("photo.png", 5, {"data": "%%%"}, ["x"]):
            with self.subTest(value=value), self.assertRaises(NanoodleError) as ctx:
                wf.run({"u.image": value})
            self.assertEqual(ctx.exception.code, "invalid-input")


class SharedShapesTest(RunCase):
    """Values and events that a caller, or another executor's twin of a graph, relies on."""

    def test_a_decision_travels_as_compact_json(self):
        self.http.answer = lambda prompt: decision(0.9) if prompt == "" else chat()
        self.run_graph([step("t", "text", text="x"), step("d", "decide", model="judge", mode="yesno", question="q"),
                        llm("a", prompt="")], [link("t", "text", "d", "text"), link("d", "decision", "a", "prompt")])
        prompt = self.http.bodies[-1]["messages"][-1]["content"]
        self.assertEqual(json.loads(prompt)["mode"], "yesno")
        self.assertEqual(prompt, json.dumps(json.loads(prompt), separators=(",", ":"), ensure_ascii=False))

    def test_a_gate_is_on_for_true_only(self):
        self.http.answer = lambda prompt: decision(0.1) if prompt == "" else chat()
        for gate, status in ((1, "done"), ("true", "skipped"), (True, "skipped")):
            with self.subTest(gate=gate):
                result = self.run_graph(
                    [step("t", "text", text="x"), step("d", "decide", model="j", mode="yesno", question="q", gate=gate),
                     llm("a", prompt="")], [link("t", "text", "d", "text"), link("d", "text", "a", "prompt")])
                self.assertEqual(result.nodes["a"].status, status)

    def test_the_first_wire_names_the_closed_gate(self):
        self.http.answer = lambda _prompt: decision(0.1)
        gate = {"model": "j", "mode": "yesno", "question": "q", "gate": True}
        result = self.run_graph(
            [step("t", "text", text="x"), step("g", "decide", **gate), step("g2", "decide", **gate), step("j", "join")],
            [link("t", "text", "g", "text"), link("t", "text", "g2", "text"),
             link("g2", "text", "j", "b"), link("g", "text", "j", "a")])
        self.assertEqual(result.nodes["j"].gated_by, "g2")
        self.assertEqual({g["node_id"]: g["skipped"] for g in result.gated}, {"g": [], "g2": ["j"]})

    def test_each_step_ends_with_one_event(self):
        self.http.answer = lambda _prompt: chat(status=500)
        self.fail_graph([llm("a"), llm("b", prompt=""), llm("s", onError="skip"), step("t", "text", text="x"),
                         {"id": "c", "type": "comment"}], [link("a", "text", "b", "prompt")])
        ends = {}
        for event in self.events:
            if event["type"] != "node-start":
                ends.setdefault(event["node_id"], []).append((event["type"], event.get("code")))
        self.assertEqual(ends, {"a": [("node-error", "http")], "b": [("node-error", "upstream-failed")],
                                "s": [("node-skipped", "http")], "t": [("node-done", None)]})

    def test_poll_events_and_the_job_of_a_step_that_ran_out_of_time(self):
        def http(method, url, headers=None, body=None, timeout=None):
            answer = {"runId": "r1", "cost": 0.4} if method == "POST" else {"data": {"status": "IN_PROGRESS"}}
            return HttpResponse(200, {}, json.dumps(answer).encode())
        self.http = http
        with self.assertRaises(RunError) as ctx:
            self.workflow([step("v", "tvideo", model="m", prompt="p", timeoutMs=200)],
                          poll_intervals={"video": 0.02}).run(on_progress=self.events.append)
        poll = next(e for e in self.events if e["type"] == "poll")
        self.assertEqual(poll["run_id"], "r1")
        self.assertIsInstance(poll["elapsed_ms"], int)
        run = ctx.exception.result.nodes["v"]
        self.assertEqual((run.code, run.run_id, run.cost_usd), ("timeout", "r1", 0.4))
        self.assertTrue(ctx.exception.result.cost_exact)

    def test_a_model_id_is_trimmed(self):
        self.run_graph([llm("a", model=" m ")])
        self.assertEqual(self.http.bodies[0]["model"], "m")

    def test_a_choice_selected_by_number(self):
        self.assertEqual(self.run_graph([step("c", "choice", options="1\n2", selected=2)])["c"], "2")

    def test_a_local_media_failure_has_a_code(self):
        error = self.fail_graph([step("u", "mupload", model="data:model/gltf-binary;base64,AAAA"), step("s", "slice-3d")],
                                [link("u", "model", "s", "model")])
        self.assertEqual(error.code, "media-failed")


class ViewsTest(RunCase):
    """Several wired views of one object go to a 3D model as one list, where it takes one."""

    def run_views(self, params, ports):
        self.http.answer = lambda _prompt: HttpResponse(400, {}, b"stop here")
        catalog = {"model3d": [{"id": "m", "modalities": ["image"], "supported_parameters": params}]}
        nodes = [step(p, "upload", image=IMG) for p in ports] + [
            step("m", "model3d", model="m", modelOpts={"image_url": "https://x/old.png"})]
        workflow = self.workflow(nodes, [link(p, "image", "m", p) for p in ports], catalog=catalog)
        with self.assertRaises(RunError, msg="refused at the provider"):
            workflow.run()
        return self.http.bodies[-1]

    def test_views(self):
        listed = {"images": {"type": "array", "maxItems": 2}}
        body = self.run_views(listed, ["image", "image2"])
        self.assertEqual(body["images"], [IMG, IMG])
        self.assertNotIn("image_url", body)
        self.assertNotIn("imageDataUrl", body)
        sides = {"images": {"type": "array", "description": "Ordered views: front, left, back."}}
        for params, ports, message in ((listed, ["image", "image2", "image3"], "takes at most 2 pictures"),
                                       ({}, ["image", "image2", "image3"], "takes one picture, and 3 are wired"),
                                       (sides, ["image2"], "connect the front view to the image port too")):
            with self.assertRaisesRegex(NanoodleError, message):
                self.run_views(params, ports)


class StoppedRunTest(RunCase):
    """MONEY: a run that is stopped reports what it paid for until its result is made."""

    def stopped_by(self, how, cost=0.5):
        """One paid request is answered while the stopped run waits for a slow local step."""
        release, asked, local = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def answer(_prompt):
            asked.set()
            release.wait(5)
            return chat("late", cost)
        self.http.answer = answer
        original = Engine.run_node

        def run_node(engine, node, inputs, on_cost):
            if node.id != "slow":
                return original(engine, node, inputs, on_cost)
            local.set()
            release.wait(5)
            time.sleep(0.3)
            return {"text": "x"}
        with mock.patch.object(Engine, "run_node", run_node):
            return how(self.workflow([llm("a"), step("slow", "text", text="x")]), asked, local, release)

    def test_a_price_that_comes_while_the_run_is_ending_counts(self):
        def cancelled(wf, asked, local, release):
            cancel = threading.Event()

            def stop():
                asked.wait(5)
                local.wait(5)
                cancel.set()
                time.sleep(0.2)
                release.set()
            threading.Thread(target=stop, daemon=True).start()
            with self.assertRaises(RunError) as ctx:
                wf.run(cancel=cancel)
            return ctx.exception.result
        for cost, exact in ((0.5, True), (None, False)):
            result = self.stopped_by(cancelled, cost)
            self.assertEqual((result.cost_usd, result.cost_exact), (cost or 0, exact))

    def test_a_price_that_comes_after_the_result_leaves_it_inexact(self):
        engine = Engine("k", "http://127.0.0.1:9", lambda *a, **k: chat())
        node = Node("a", "llm", {"model": "m", "prompt": "hi"})
        engine.run_node(node, {}, lambda usd, balance: False)
        self.assertEqual(engine.unpriced_requests(), 1)
        engine.run_node(node, {}, lambda usd, balance: None)
        self.assertEqual(engine.unpriced_requests(), 1)

    def test_a_second_interrupt_keeps_what_was_paid(self):
        def interrupted(wf, asked, local, release):
            waits = []

            def wait(futures, timeout):
                waits.append(timeout)
                raise KeyboardInterrupt

            def on_progress(event):
                if event["type"] == "node-start" and event["node_id"] == "slow":
                    release.set()
                if event["type"] == "node-done":
                    raise KeyboardInterrupt
            with mock.patch("nanoodle.scheduler.wait", wait), self.assertRaises(KeyboardInterrupt) as ctx:
                wf.run(on_progress=on_progress)
            self.assertEqual(len(waits), 1)
            return ctx.exception.result
        result = self.stopped_by(interrupted)
        self.assertAlmostEqual(result.cost_usd, 0.5)
        self.assertEqual(result["a"], "late")
        self.assertNotIn("pending", {run.status for run in result.nodes.values()})

    def test_an_interrupt_that_the_queue_hides_is_still_one(self):
        class Interrupted(queue.Queue):
            def get(self, block=True, timeout=None):
                if threading.current_thread() is not threading.main_thread():
                    return super().get(block, timeout)
                with self.not_empty:
                    self.mutex.release()        # as Ctrl-C leaves it when a wait has just ended
                    raise KeyboardInterrupt
        wf = Workflow({"nodes": [{"id": "a", "type": "llm", "fields": {"model": "m", "prompt": "hi"}}], "links": []},
                      api_key="test-key", http=lambda *a, **k: chat())
        with mock.patch("nanoodle.scheduler.queue.Queue", Interrupted), self.assertRaises(KeyboardInterrupt) as ctx:
            wf.run()
        self.assertEqual(list(ctx.exception.result.nodes), ["a"])


class ScarceThreadsTest(RunCase):
    def run_with(self, allowed, nodes):
        start, started = threading.Thread.start, []

        def limited(thread):
            if len(started) >= allowed:
                raise RuntimeError("can't start new thread")
            started.append(thread)
            start(thread)
        with mock.patch.object(threading.Thread, "start", limited):
            try:
                return self.workflow(nodes).run()
            except RunError as error:
                return error.result

    def test_steps_share_the_threads_there_are(self):
        result = self.run_with(2, [llm("n%d" % i) for i in range(6)])
        self.assertEqual({run.status for run in result.nodes.values()}, {"done"})
        self.assertAlmostEqual(result.cost_usd, 0.06)

    def test_without_any_thread_the_steps_fail_and_not_the_program(self):
        result = self.run_with(0, [llm("a"), step("t", "text", text="x")])
        self.assertEqual({run.error for run in result.nodes.values()}, {"can't start new thread"})
        self.assertEqual((self.http.bodies, result.cost_exact), ([], True))

    def test_both_questions_of_a_pick_are_asked(self):
        engine = Engine("k", "http://127.0.0.1:9", None)
        with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            self.assertEqual(engine.together([lambda: 1, lambda: 2]), [1, 2])


class AbsentWireTest(RunCase):
    """A wire that brings nothing leaves the stored value, read like any other."""

    def feed(self, field, stored):
        self.http.answer = lambda prompt: chat(status=500) if prompt == "bad" else chat("fine")
        result = self.run_graph([llm("a", prompt="bad", onError="skip"), step("t", "text", text="go"),
                                 llm("b", **{"prompt": "x", field: stored})],
                                [link("a", "text", "b", field), link("t", "text", "b", "prompt")])
        self.assertEqual(result["b"], "fine")
        return self.http.bodies[-1]

    def test_a_stored_time_limit(self):
        for stored in ("5000", 5000, "soon", {"a": 1}):
            with self.subTest(stored=stored):
                self.feed("timeoutMs", stored)

    def test_other_stored_values(self):
        self.assertEqual(self.feed("temperature", "0.5")["temperature"], 0.5)
        self.assertEqual(self.feed("temperature", "warm")["temperature"], 0.8)
        self.assertEqual(self.feed("model", " m2 ")["model"], "m2")
        for stored in (["no", "text"], "", None):      # nothing usable: the default, as without the wire
            self.assertEqual([m["role"] for m in self.feed("system", stored)["messages"]], ["system", "user"])
        self.assertEqual(self.feed("system", "Be brief.")["messages"][0]["content"], "Be brief.")


class SharedWorkflowTest(unittest.TestCase):
    def test_first_use_from_several_threads(self):
        nodes = [step("m", "model3d", model="tripo")]
        ready = threading.Barrier(4)
        original = workflow.derive_inputs

        def slow(graph, catalog, unlisted):
            ready.wait(5)       # every thread finds nothing derived yet
            return original(graph, catalog, unlisted)
        wf = Workflow.from_dict({"nodes": nodes}, api_key="k")
        with mock.patch.object(workflow, "derive_inputs", slow):
            threads = [threading.Thread(target=lambda: wf.inputs) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        InputResolver(wf.inputs, wf.graph, wf._unlisted_inputs).resolve("image")


class HostileAnswerTest(RunCase):
    """Whatever a server answers, the step fails with a code, and a paid result is kept."""

    def answers(self, *replies):
        replies = list(replies)
        self.http.answer = lambda _prompt: replies.pop(0) if len(replies) > 1 else replies[0]

    @staticmethod
    def json(body, status=200, **headers):
        return HttpResponse(status, {"content-type": "application/json", **headers}, json.dumps(body).encode())

    def test_a_link_that_cannot_be_read_names_the_job(self):
        for url in ("https://[bad/v.mp4", "//[bad/v.mp4", "https://h:99999/v.mp4"):
            self.answers(self.json({"runId": "job-7", "cost": 0.4}),
                         self.json({"data": {"status": "COMPLETED", "output": {"video": {"url": url}}}}))
            with self.subTest(url=url):
                error = self.fail_graph([step("v", "tvideo", model="m", prompt="p")])
                self.assertEqual((error.code, error.result.cost_usd), ("download", 0.4))
                self.assertIn("job-7", str(error))

    def test_a_decision_of_any_shape(self):
        answer = {"type": "noul", "noul": 1e999}
        for body in ("x", [1], 5, None, {"answers": "x"}, {"answers": {"answer": [1]}, "usage": "x"}):
            self.answers(self.json(body))
            for mode in ({"mode": "yesno"}, {"mode": "score"}, {"branch": True}):
                with self.subTest(body=body, mode=mode):
                    error = self.fail_graph([step("d", "decide", model="m", question="ok?", **mode)])
                    self.assertEqual(error.code, "decide-branch" if "branch" in mode else "empty-result")
        for probabilities in ([1], "x", 5):
            js = {"answers": {"answer": {"type": "choice", "probabilities": probabilities}}}
            with self.assertRaises(NanoodleError) as ctx:
                decide_merge_orders([js, js], [[0, 1], [1, 0]])
            self.assertEqual(ctx.exception.code, "empty-result")
        for mode, endless in (("yesno", answer), ("score", {"type": "score", "score": 10 ** 400})):
            self.answers(self.json({"answers": {"answer": endless}, "usage": "x"}))
            error = self.fail_graph([step("d", "decide", model="m", question="ok?", mode=mode)])
            self.assertEqual(error.code, "empty-result")

    def test_json_text_spells_numbers_as_javascript_does(self):
        self.assertEqual(json_text([1.0, 0.000004, 1e-7, 1e21, 0.1, True, float("nan")]),
                         "[1,0.000004,1e-7,1e+21,0.1,true,null]")

    def test_half_a_character_goes_on_to_an_endpoint(self):
        self.assertEqual(json_text({"a": "\ud83d é"}), '{"a":"\\ud83d é"}')
        sent = []

        def http(method, url, headers=None, body=None, timeout=None):
            sent.append(body.encode("utf-8"))
            return chat("\ud83d")
        nodes = [llm("a"), step("e", "endpoint", url="http://127.0.0.1:9/v1/chat/completions", mode="chat")]
        Workflow.from_dict({"nodes": nodes, "links": [link("a", "text", "e", "text")]}, api_key="k", http=http).run()
        self.assertIn(b"\\ud83d", sent[1])

    def test_a_balance_that_is_no_amount(self):
        for value in ("inf", "nan", "x"):
            self.answers(HttpResponse(200, {"x-remaining-balance": value}, chat().body))
            self.assertIsNone(self.run_graph([llm("a")]).remaining_balance)
        for value in (float("inf"), 10 ** 400):
            self.assertIsNone(billing.cost_from_json({"remainingBalance": value})[1])


class LostFileTest(RunCase):
    """A secondary file that cannot be collected does not take the paid result with it."""

    def run_step(self, nodes, answer, missing, links=()):
        def http(method, url, headers=None, body=None, timeout=None):
            if "/content?" in url:
                return HttpResponse(404, {}, b"") if missing in url else HttpResponse(200, {"content-type": "image/png"},
                                                                                    b"png")
            if method == "GET":
                return self.json({"data": {"status": "COMPLETED", **answer}})
            return self.json({"cost": 0.4, **answer, "runId": "job-7"})
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return Workflow.from_dict({"nodes": nodes, "links": list(links)}, api_key="k", http=http,
                                      poll_intervals={"video": 0.001}).run()

    json = staticmethod(HostileAnswerTest.json)

    def test_a_companion_of_a_video(self):
        answer = {"output": {"video": {"url": "https://cdn.test/v.mp4"},
                             "processing_assets": [{"url": "/v1/media/content?id=matte1", "label": "matte",
                                                    "contentType": "video/mp4"}]}}
        result = self.run_step([step("v", "tvideo", model="m", prompt="p")], answer, "matte1")
        self.assertEqual(result["v"].url, "https://cdn.test/v.mp4")
        self.assertNotIn("matte", result.nodes["v"].out)
        (notice,) = result.notices
        self.assertEqual((notice["code"], notice["node_id"]), ("download", "v"))
        self.assertTrue(notice["url"].endswith("/v1/media/content?id=matte1"))
        self.assertIn("matte", notice["message"])
        self.assertIn("job-7", notice["message"])

    def test_one_of_several_pictures_and_its_layer(self):
        answer = {"data": [{"url": "/api/images/content?id=p%d&sig=secret" % i, "layer": {"name": "l%d" % i}}
                           for i in range(3)]}
        result = self.run_step([step("i", "image", model="m", prompt="p")], answer, "id=p1")
        self.assertEqual((len(result.nodes["i"].out["images"]), result.cost_usd), (2, 0.4))
        self.assertIn("id p1", result.notices[0]["message"])
        (notice,) = result.notices
        self.assertNotIn("secret", notice["message"])
        self.assertTrue(notice["url"].endswith("/api/images/content?id=p1&sig=secret"))
        nodes = [step("u", "upload", image=IMG), step("e", "edit", model="m", prompt="p")]
        out = self.run_step(nodes, answer, "id=p1", [link("u", "image", "e", "image")]).nodes["e"].out
        self.assertEqual([layer["name"] for layer in out["layers"]], ["l0", "l2"])
        self.assertEqual(len(out["images"]), 2)

    def test_another_picture_stands_in_for_a_chosen_one_that_is_lost(self):
        answer = {"data": [{"url": "/api/images/content?id=p0&sig=secret"}, {"url": "https://cdn.test/1.png"},
                           {"url": "https://cdn.test/2.png"}]}
        result = self.run_step([step("i", "image", model="m", prompt="p", sel=0)], answer, "id=p0")
        self.assertEqual((result["i"].url, len(result.notices)), ("https://cdn.test/1.png", 1))

    def test_the_result_itself_is_needed_and_can_be_found(self):
        answer = {"data": [{"url": "/api/images/content?id=p0&sig=secret"}]}
        with self.assertRaises(RunError) as ctx:
            self.run_step([step("i", "image", model="m", prompt="p")], answer, "id=p0")
        self.assertEqual(ctx.exception.code, "download")
        self.assertEqual(ctx.exception.result.notices, [])
        self.assertTrue(ctx.exception.result.errors[0]["url"].endswith("/api/images/content?id=p0&sig=secret"))
        self.assertIn("id p0", str(ctx.exception))
        self.assertNotIn("secret", str(ctx.exception))

    def test_a_link_of_the_provider_that_a_wire_brings_and_that_is_gone(self):
        nodes = [step("t", "text", text="https://nano-gpt.com/api/images/content?id=p0&sig=secret"),
                 step("v", "vision", model="m", q="what?")]
        with self.assertRaises(RunError) as ctx:
            self.run_step(nodes, {}, "id=p0", [link("t", "text", "v", "image")])
        (error,) = ctx.exception.result.errors
        self.assertEqual((error["code"], error["node_id"]), ("download", "v"))
        self.assertTrue(error["url"].endswith("/api/images/content?id=p0&sig=secret"))
        self.assertIn("id p0", error["message"])
        self.assertNotIn("secret", error["message"])


class ListOfPicturesTest(RunCase):
    """The ``images`` output holds a list. Every picture step can take it."""

    def sent(self, ntype, port, fields, source="images"):
        def http(method, url, headers=None, body=None, timeout=None):
            self.http.bodies.append(json.loads(body))
            if len(self.http.bodies) > 1:
                return chat()
            return HttpResponse(200, {}, json.dumps({"cost": 0.1, "data": [
                {"url": "https://cdn.test/a.png", "layer": {"n": 1}}, {"url": "https://cdn.test/b.png"}]}).encode())
        self.http.bodies.clear()
        nodes = [step("u", "upload", image=IMG), step("i", "edit", model="m", prompt="p"), step("x", ntype, **fields)]
        links = [link("u", "image", "i", "image"), link("i", source, "x", port)]
        try:
            Workflow.from_dict({"nodes": nodes, "links": links}, api_key="k", http=http,
                               catalog={"model3d": [{"id": "tripo"}]}).run()
        except RunError as error:
            return error.result.nodes["x"]
        return self.http.bodies[-1]

    def test_a_step_with_one_picture_takes_the_first(self):
        self.assertEqual(self.sent("vision", "image", {"model": "m"})["messages"][0]["content"][1]["image_url"]["url"],
                         "https://cdn.test/a.png")
        self.sent("model3d", "image", {"model": "tripo"})
        self.assertEqual(self.http.bodies[1]["imageDataUrl"], "https://cdn.test/a.png")

    def test_edit_takes_all(self):
        self.sent("edit", "image", {"model": "m", "prompt": "p"})
        self.assertEqual(self.http.bodies[1]["imageDataUrl"], ["https://cdn.test/a.png", "https://cdn.test/b.png"])

    def test_what_is_no_picture_is_refused(self):
        run = self.sent("vision", "image", {"model": "m"}, source="layers")
        self.assertEqual((run.code, len(self.http.bodies)), ("invalid-input", 1))


if __name__ == "__main__":
    unittest.main()
