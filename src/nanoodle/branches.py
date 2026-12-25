"""Conditional routing, in parity with nanoodle-js src/branches.mjs."""

from .errors import NanoodleError
from .fields import is_true, is_word

PORTS = ("yes", "no")


def is_branch_decider(node):
    return node.type == "decide" and node.fields.get("branch") is True


def potentially_skipped_nodes(graph, links, routes=True):
    """Nodes that may skip through a branch or legacy gate, for static preflight. Without ``routes``
    only those behind a gate."""
    fed = {(link.to_node, link.to_port) for link in links}
    gates = {
        node.id for node in graph.nodes.values()
        if node.type == "decide" and not is_branch_decider(node)
        and (is_true(node.fields.get("gate")) or (node.id, "gate") in fed)
        and (is_word(node.fields.get("mode"), "yesno") or (node.id, "mode") in fed)
    }
    downstream = {}
    skipped = set()
    for link in links:
        source = graph.node(link.from_node)
        downstream.setdefault(link.from_node, set()).add(link.to_node)
        if link.from_node in gates or (routes and is_branch_decider(source) and link.from_port in PORTS):
            skipped.add(link.to_node)
    pending = list(skipped)
    while pending:
        for target in downstream.get(pending.pop(), ()):
            if target not in skipped:
                skipped.add(target)
                pending.append(target)
    return skipped


class _Branches(object):
    """The branches of one run."""

    def __init__(self, wires, direct, selectors):
        self._wires = wires
        self._direct = direct
        self._selectors = selectors
        self._skipped = set()

    def is_routed(self, nid):
        return nid in self._selectors

    def active_links(self, nid, out_for):
        """Today's inbound links of a step, or None when its branch was not taken. Ask in run order."""
        def closed(link):
            if link.from_node in self._skipped:
                return True
            if link not in self._direct:
                return False
            branch = ((out_for(link.from_node) or {}).get("decision") or {}).get("branch")
            return branch in PORTS and branch != link.from_port

        controls = self._selectors.get(nid)
        if controls and all(closed(link) for link in controls):
            self._skipped.add(nid)
            return None
        return [link for link in self._wires.inbound(nid) if not closed(link)]


def plan_branches(graph, order, wires):
    """The branches for one run over the steps in ``order``, or None when no wire leaves a yes or no."""
    direct = set()
    for link in wires.links:
        source = graph.node(link.from_node)
        if source.type != "decide" or link.from_port not in PORTS:
            continue
        if not is_branch_decider(source):
            raise NanoodleError("node %s: enable branching on Decide to wire %s"
                                % (source.id, link.from_port), code="decide-branch")
        direct.add(link)
    if not direct:
        return None

    selectors = {}
    for nid in order:
        links = wires.inbound(nid)
        controls = ([link for link in links if link in direct]
                    or [link for link in links if link.from_node in selectors])
        if controls:
            selectors[nid] = controls
    return _Branches(wires, direct, selectors)
