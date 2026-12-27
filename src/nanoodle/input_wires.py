"""Two wires into one input, and the steps that a run may never reach."""

from .branches import answers_yes_no, is_answer, is_run_if
from .fields import is_true, is_word


def competing_input_issues(links):
    """Name inputs with more than one source among the supplied eligible wires. "Run only if" takes several, because
    none of them brings a value."""
    sources = {}
    for link in links:
        if not is_run_if(link):
            sources.setdefault((link.to_node, link.to_port), set()).add((link.from_node, link.from_port))
    issues = []
    for (node, port), endpoints in sources.items():
        if len(endpoints) > 1:
            addresses = sorted("%s.%s" % endpoint for endpoint in endpoints)
            issues.append("input %s.%s has competing wires from %s. Leave one active wire for this input."
                          % (node, port, ", ".join(addresses)))
    return sorted(issues)


def can_omit_output(node, port):
    """Can this step finish without giving this output? The one of the two sides of a yes or no that was not taken does
    not count: there the steps behind it do not run."""
    if node.type in ("endpoint", "render3d", "vframes"):
        return True
    if node.type == "model3d":
        return port != "model"
    if node.type in ("tvideo", "ivideo", "vedit"):
        return port != "video"
    if node.type == "sprite-stack-render":
        return port == "video"
    return port == "layers" and node.type in ("edit", "inpaint")


def is_gate(node, links):
    """Can this step close a gate behind it? ``links``: the wires into it."""
    if node.type != "decide" or answers_yes_no(node):
        return False
    fields, fed = node.fields, {link.to_port for link in links}
    return (is_true(fields.get("gate")) or "gate" in fed) and (is_word(fields.get("mode"), "yesno") or "mode" in fed)


def conditional_nodes(graph, order, wires, brings=lambda link: None):
    """The ids of the steps that a run may never reach, because a closed gate, an unchosen branch or a blank wire into
    "run only if" can switch them off. The step that does the switching always runs, so it is not one of them.

    ``brings(link)``: does a wire that is no yes or no open "run only if"? None when only the run can tell.
    """
    conditional, gates = set(), set()
    for nid in order:
        node, links = graph.node(nid), wires.arriving(nid)
        opens = [link for link in links if is_run_if(link)]

        def answers(link):
            return is_answer(link, graph.node(link.from_node))
        asked = opens and not any(not answers(link) and brings(link) for link in opens)
        routed = any(not is_run_if(link) and answers(link) for link in links)
        if asked or routed or any(link.from_node in gates or link.from_node in conditional for link in links):
            conditional.add(nid)
        elif is_gate(node, links):
            gates.add(nid)
    return conditional
