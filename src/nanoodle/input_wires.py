"""Two wires into one input, and the steps that a run may never reach."""

import itertools

from .branches import answers_yes_no, is_answer, is_run_if, plan_branches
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


def conditional_nodes(graph, order, wires, brings=lambda link: None, active=None):
    """The ids of the steps that a run may never reach, because a closed gate, an unchosen branch or a blank wire into
    "run only if" can switch them off. The step that does the switching always runs, so it is not one of them.

    ``brings(link)``: does a wire that is no yes or no open "run only if"? None when only the run can tell. ``active``:
    when every yes or no is given, a step -> the wires into it that deliver then, None for one that is switched off.
    """
    conditional, gates = set(), set()
    for nid in order:
        node, links = graph.node(nid), wires.arriving(nid) if active is None else active[nid] or []
        opens = [link for link in links if is_run_if(link)]

        def answers(link):
            return is_answer(link, graph.node(link.from_node))
        asked = opens and not any(active is not None if answers(link) else brings(link) for link in opens)
        routed = active is None and any(not is_run_if(link) and answers(link) for link in links)
        if asked or routed or any(link.from_node in gates or link.from_node in conditional for link in links):
            conditional.add(nid)
        elif node.type == "decide" and not answers_yes_no(node):
            fed = {link.to_port for link in links}
            if (is_true(node.fields.get("gate")) or "gate" in fed) and (
                    is_word(node.fields.get("mode"), "yesno") or "mode" in fed):
                gates.add(nid)
    return conditional


# With more steps that answer yes or no than this, a broken join is only found when the run gets there.
_MAX_ROUTERS = 8


def _broken_joins(graph, order, wires, sure, brings):
    """Two wires may share an input when a yes or no runs only one of them. Steps where both are active
    whatever is answered stop with "competing wires" once the steps before them are paid for. Each set of
    answers is tried the way a run reads it. Steps behind a gate are left alone, because they may not run
    at all, and so are those that only a wire that can turn out blank opens. ``sure`` are the wires that always bring
    something."""
    routers = [nid for nid in order if answers_yes_no(graph.node(nid))]
    if len(routers) > _MAX_ROUTERS or not competing_input_issues(sure):
        return []
    blank = {link.from_node for link in wires.links if is_run_if(link) and brings(link) is False}
    stuck, fine = {}, set()
    for answers in itertools.product(("no", "yes"), repeat=len(routers)):
        given = {nid: {} for nid in blank}
        given.update((nid, {"decision": {"branch": answer}}) for nid, answer in zip(reversed(routers), answers))
        branches = plan_branches(graph, order, wires)
        active = {nid: branches.active_links(nid, given.get) for nid in order}
        unsure = conditional_nodes(graph, order, wires, brings, active)
        for nid, links in active.items():
            if links is None or not branches.is_routed(nid):
                continue
            issues = competing_input_issues(link for link in links if link in sure)
            if not issues:
                fine.add(nid)
            elif nid not in unsure:
                stuck[nid] = issues[0]
    return [issue for nid, issue in stuck.items() if nid not in fine]


def unconditional_competing_input_issues(graph, order, brings=lambda link: None):
    """Inputs that are sure to get two values. Branches and optional outputs resolve at run time. ``brings`` as for
    conditional_nodes."""
    wires = graph.wires()
    if not competing_input_issues(wires.links):
        return []

    def always_brings(link):
        source = graph.node(link.from_node)
        # A step that is skipped when it fails can have a fallback on the same input.
        return bool(source.spec()) and source.fields.get("onError") != "skip" and not can_omit_output(
            source, link.from_port)
    sure = {link for link in wires.links if always_brings(link)}
    maybe_skipped = conditional_nodes(graph, order, wires, brings)
    issues = competing_input_issues(link for link in sure if link.to_node not in maybe_skipped)
    if plan_branches(graph, order, wires):
        issues += _broken_joins(graph, order, wires, sure, brings)
    return sorted(issues)
