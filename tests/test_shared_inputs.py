"""Two wires into one input, before a run (shared_inputs.py). What a run shows is in
conformance/cases/run/broken-joins.json. Twin of nanoodle-js tests/shared-inputs.test.mjs."""

import re
import unittest

from nanoodle.branches import plan_branches
from nanoodle.graph import Graph, Link, Node, WireIndex, topo_order
from nanoodle.shared_inputs import static_competing_input_issues

BOTH = ["a.text>end.prompt", "b.text>end.prompt"]
CLASH = ["input end.prompt has competing wires from a.text, b.text. Leave one active wire for this input."]


def nobody_knows(link):
    return None


def issues(wires, brings=None):
    """``wires``: "a.text>b.prompt". The type of a step is the start of its id, and llm for any other id."""
    ends = [re.split("[.>]", wire) for wire in wires]
    ids = dict.fromkeys(nid for start, _out, end, _port in ends for nid in (start, end))
    nodes = {nid: Node(nid, (re.match("text|compare", nid) or ["llm"])[0], {}) for nid in ids}
    graph = Graph(nodes, [Link("w%d" % i, *end) for i, end in enumerate(ends)], [])
    order = topo_order(graph)
    index = WireIndex(graph.links)
    return static_competing_input_issues(graph, order, index, plan_branches(graph, order, index), brings)


class SharedInputsTest(unittest.TestCase):
    def test_a_wire_that_opens_run_only_if_counts_as_soon_as_the_inputs_of_the_run_are_read(self):
        wires = ["text.text>a.runIf", "text.text>b.runIf", *BOTH]
        self.assertEqual(issues(wires, nobody_knows), CLASH)
        self.assertEqual(issues(wires, lambda link: True), CLASH)
        self.assertEqual(issues(wires, lambda link: False), [])     # the step that waits for both never runs
        self.assertEqual(issues(wires), [])     # loading a workflow does not judge texts that a run can replace

    def test_each_output_of_a_step_is_an_answer_of_its_own(self):
        self.assertEqual(issues(["w.text>a.runIf", "w.reasoning>b.runIf", *BOTH], nobody_knows), [])
        self.assertEqual(issues(["compare.yes>a.runIf", "compare.no>b.runIf", *BOTH], nobody_knows), [])
        self.assertEqual(issues(["compare.yes>a.runIf", "compare.yes>b.runIf", *BOTH], nobody_knows), CLASH)

    def test_the_work_does_not_grow_with_the_number_of_answers_in_the_workflow(self):
        many, wires = 3000, []
        for i in range(many):
            wires += ["text.text>compare%d.text" % i, "compare%d.yes>s%d.prompt" % (i, i)]
            if i:
                wires.append("s%d.text>s%d.system" % (i - 1, i))       # so the last step is behind all of them
        behind = "s%d.text>end.runIf" % (many - 1)
        self.assertEqual(issues([*wires, "compare7.yes>a.runIf", "compare7.yes>b.runIf", *BOTH], nobody_knows), CLASH)
        self.assertEqual(issues([*wires, behind, "compare7.yes>a.runIf", "compare7.no>b.runIf", *BOTH], nobody_knows), [])
        # Two results that always come are refused behind any number of answers.
        self.assertEqual(issues([*wires, behind, *BOTH], nobody_knows), CLASH)

    def test_one_input_with_very_many_wires_is_read_once_for_each_set_of_answers(self):
        wires = ["compare%d.%s>end.%s" % (i % 8, "yes" if i % 3 else "no", "prompt" if i % 2 else "runIf")
                 for i in range(20000)]
        # Each step before it brings either its yes or its no, so four values always come.
        self.assertEqual(len(issues(wires, nobody_knows)), 1)


if __name__ == "__main__":
    unittest.main()
