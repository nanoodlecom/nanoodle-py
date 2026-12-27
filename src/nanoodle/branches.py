"""Which steps of a run are switched off: by a yes or no, or by "run only if"."""

import re

from .errors import NanoodleError
from .fields import is_blank

PORTS = ("yes", "no")
# The input port that only says whether a step runs. Its wires bring no value and set no field.
RUN_IF = "runIf"


def is_run_if(link):
    return link.to_port == RUN_IF


def takes_run_if(ntype):
    """The steps that hold what the user puts in always run."""
    return re.fullmatch("text|choice|upload|[avmd]upload|comment", ntype) is None


def answers_yes_no(node):
    """Does this step answer on one of its two ports, yes and no?"""
    return node.type == "compare" or (node.type == "decide" and node.fields.get("branch") is True)


def is_answer(link, source):
    """Is this a wire from such an answer?"""
    return link.from_port in PORTS and answers_yes_no(source)


def _is_empty(value):
    """Nothing, a blank text, or a list of nothing else."""
    return all(map(_is_empty, value)) if isinstance(value, list) else is_blank(value)


class _Branches(object):
    """The branches of one run."""

    def __init__(self, wires, answers, selectors):
        self._wires = wires
        self._answers = answers
        self._selectors = selectors
        self._skipped = {}

    def is_routed(self, nid):
        return nid in self._selectors

    def selectors_of(self, nid):
        """The sets of wires of a step that each need an open one."""
        return self._selectors.get(nid, ())

    def by_run_if(self, nid):
        """Of a step that active_links passed over: was it "run only if" that said no, and not its branch?"""
        return self._skipped.get(nid) is True

    def active_links(self, nid, out_for, value_of=lambda link: None):
        """Today's inbound links of a step, or None when it is switched off. Ask in run order. ``out_for(node id)`` is
        None for a step without a result: one that failed is left to those who handle failed steps. ``value_of(link)``
        is what a wire brings."""
        def closed(link):
            if link.from_node in self._skipped:
                return True
            out = out_for(link.from_node)
            if link in self._answers:
                branch = ((out or {}).get("decision") or {}).get("branch")
                return branch in PORTS and branch != link.from_port
            return is_run_if(link) and out is not None and _is_empty(value_of(link))

        shut = next((links for links in self._selectors.get(nid, ()) if all(map(closed, links))), None)
        if shut:
            self._skipped[nid] = is_run_if(shut[0])
            return None
        return [link for link in self._wires.arriving(nid) if not closed(link)]


def plan_branches(graph, order, wires):
    """The branches for one run over the steps in ``order``, or None when no wire can switch a step off.

    A step has up to two sets of wires that can keep it from running, and needs an open one in each: its "run only
    if" wires, and, of the others, the yes/no wires. Further downstream, where no yes/no wire arrives, any active
    routed input opens a join.
    """
    answers = set()
    for link in wires.links:
        source = graph.node(link.from_node)
        if link.from_port not in PORTS or source.type not in ("decide", "compare"):
            continue
        if not answers_yes_no(source):
            raise NanoodleError("node %s: enable branching on Decide to wire %s"
                                % (source.id, link.from_port), code="decide-branch")
        answers.add(link)
    if not answers and not any(map(is_run_if, wires.links)):
        return None

    selectors = {}
    for nid in order:
        links = wires.arriving(nid)
        others = [link for link in links if not is_run_if(link)]
        routes = ([link for link in others if link in answers]
                  or [link for link in others if link.from_node in selectors])
        sets = [found for found in ([link for link in links if is_run_if(link)], routes) if found]
        if sets:
            selectors[nid] = sets
    return _Branches(wires, answers, selectors)
