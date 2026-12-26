""""Run only if" and Compare: what the shared cases (run/run-only-if, run/compare, run/switch-wires) cannot show."""

import time
import unittest

from nanoodle import NanoodleError, estimate_graph_cost
from nanoodle.branches import plan_branches
from nanoodle.compare import compare_text
from nanoodle.graph import Graph, Link, Node, WireIndex
from tests._util import MockedTest
from tests.harness import chat_response


def step(nid, ntype, **fields):
    return {"id": nid, "type": ntype, "fields": fields}


def wire(path):
    ends = [dict(zip(("node", "port"), end.split("."))) for end in path.split(" > ")]
    return {"from": ends[0], "to": ends[1]}


GRAPH = {
    "nodes": [step("l", "llm", model="m", prompt="rate"), step("c", "compare", op="at least", value="7"),
              step("a", "llm", model="m", prompt="good"), step("b", "llm", model="m", prompt="bad"),
              step("n", "llm", model="m"), step("s", "join")],
    "links": [wire(path) for path in ("l.text > c.text", "c.yes > a.runIf", "c.no > b.runIf", "a.text > n.prompt",
                                      "c.yes > s.a")],
}


def branches_of(nodes, links):
    """(the ids in run order, their plan) for steps {id: type}, which are given in run order."""
    graph = Graph({nid: Node(nid, ntype, {}) for nid, ntype in nodes.items()}, [], [])
    wires = WireIndex([Link("w%d" % i, *link["from"].values(), *link["to"].values())
                       for i, link in enumerate(map(wire, links))])
    return plan_branches(graph, list(nodes), wires)


class RunOnlyIfTest(MockedTest):
    def test_each_run_asks_again_which_step_runs(self):
        self.mock.script("POST", "/api/v1/chat/completions", [
            chat_response(text, cost_usd=0.01) for text in ("8", "GOOD", "GOOD!", "Score: 3", "BAD")])
        workflow, said = self.wf_dict(GRAPH), []

        def on_progress(event):
            if event["type"] == "node-skipped":
                said.append((event["node_id"], event["reason"], event.get("by_run_if")))
        good = workflow.run(on_progress=on_progress)
        self.assertEqual((good["n"], good["s"], good.nodes["c"].out["decision"]),
                         ("GOOD!", "8", {"branch": "yes", "bare": False, "saw": "8"}))
        bad = workflow.run(on_progress=on_progress)
        self.assertEqual(bad["b"], "BAD")
        asked = [request.json["messages"][-1]["content"] for request in self.mock.requests_to("/api/v1/chat/completions")]
        self.assertEqual(asked, ["rate", "good", "GOOD", "rate", "bad"])
        # The step whose own port was closed says so. The ones after it, and those on a route, were not chosen.
        self.assertEqual(said[0], ("b", "branch", True))
        self.assertCountEqual(said[1:], [("a", "branch", True), ("s", "branch", None), ("n", "branch", None)])
        self.assertAlmostEqual(good.cost_usd, 0.03)
        self.assertAlmostEqual(bad.cost_usd, 0.02)


class PlanTest(unittest.TestCase):
    def test_it_tells_what_is_passed_over_and_by_which_wires(self):
        nodes = {"l": "llm", "c": "compare", "a": "llm", "b": "llm", "n": "llm", "s": "join"}
        plan = branches_of(nodes, ["l.text > c.text", "c.yes > a.runIf", "c.no > b.runIf", "a.text > n.prompt",
                                   "c.yes > s.a"])
        out = {"l": {"text": "8"}, "c": {"yes": "8", "decision": {"branch": "yes"}}, "a": {"text": "x"}}.get
        self.assertEqual([nid for nid in nodes if plan.is_routed(nid)], ["a", "b", "n", "s"])
        self.assertEqual(len(plan.active_links("a", out)), 1)
        self.assertIsNone(plan.active_links("b", out))
        self.assertEqual((plan.by_run_if("a"), plan.by_run_if("b")), (False, True))
        self.assertIsNone(branches_of({"l": "llm", "n": "llm"}, ["l.text > n.prompt"]))

    def test_a_list_opens_a_step_when_one_of_its_items_is_there(self):
        def opened(images):
            plan = branches_of({"i": "image", "a": "llm"}, ["i.images > a.runIf"])
            return plan.active_links("a", {"i": {}}.get, lambda link: images) is not None
        self.assertTrue(opened(["", "data:,x"]))
        self.assertFalse(opened(["", " "]))
        self.assertFalse(opened([]))


class CompareTest(unittest.TestCase):
    def test_the_forecast_counts_both_sides_and_compare_is_free(self):
        catalog = {"chat": [{"id": "m", "pricing": {"prompt": 1, "completion": 1, "unit": "per_million_tokens"}}]}
        models = {"nodes": [node for node in GRAPH["nodes"] if node["type"] == "llm"],
                  "links": [wire("a.text > n.prompt")]}
        both = estimate_graph_cost(GRAPH, catalog)
        self.assertGreater(both.usd, 0)
        self.assertAlmostEqual(both.usd, estimate_graph_cost(models, catalog).usd, places=12)
        self.assertEqual((both.priced, both.unpriced), (4, 0))

    def test_the_text_of_a_model_may_be_anything_and_is_compared_in_a_moment(self):
        def long(part):
            return part * 100_000
        since = time.process_time()
        for text in ("a%sa" % long("*"), long("\"'"), "a%sa" % long(" "), long("1,"), long("1."), long("1 "),
                     long("%") + "5", "5" + long("0"), long(".") + "5", long("- "), long("😀"), "a%sb" % long(".,;!")):
            for op in ("at least", "at most", "equals", "contains"):
                for value in ("7", "yes"):
                    if op.startswith("at ") and value == "yes":
                        continue
                    try:
                        decision = compare_text({"op": op, "value": value}, text)["decision"]
                        self.assertIn(decision["branch"], ("yes", "no"))
                        self.assertLessEqual(len(decision["saw"]), 61)
                    except NanoodleError as error:
                        self.assertEqual(error.code, "invalid-input")
                        self.assertLess(len(str(error)), 200)
        self.assertLess(time.process_time() - since, 60)    # a pattern that starts over at every character takes minutes

    def test_a_way_that_does_not_exist_is_at_least(self):
        for op in ("constructor", "", None, {}, ["at most"]):
            self.assertEqual(compare_text({"op": op, "value": "7"}, "8")["decision"]["branch"], "yes", op)
