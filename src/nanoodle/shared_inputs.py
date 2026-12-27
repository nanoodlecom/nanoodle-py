"""Two wires into one input, before a run. They may share it when a yes or no, or "run only if", lets only one of them
through. A step where two are open whatever is answered would stop once the steps before it are paid for.
"""

from collections import namedtuple

from .branches import is_answer, is_run_if
from .input_wires import can_omit_output, competing_input_issues, conditional_nodes, is_gate

# With more open answers than this before a step, they are not tried in all their combinations.
_MAX_ASKED = 8
# What a step or a wire does for one set of answers. _MAYBE: a gate, or a wire that nobody has read yet, can still switch
# it off.
_OFF, _ON, _MAYBE = 0, 1, 2

# What a step does for every set of the open answers before it: ``does[set]``, and ``wires[link][set]`` for its wires. Bit
# i of the set is the answer number ``asked[i]``: 1 for yes, or for a wire that opens "run only if". With too many answers
# there is only ``unsure``: whether something that is no answer can switch the step off.
_Plan = namedtuple("_Plan", "asked does wires unsure gate")


def static_competing_input_issues(graph, order, wires, branches, brings=None, conditional=None):
    """The messages for the inputs that are sure to get two values. ``branches``: branches.plan_branches. ``brings``: as for
    conditional_nodes, or None while the inputs of the run have not been read. ``conditional``: what that returns, where it
    is known. A wire that may bring nothing and a step that a gate may switch off are left to the run."""
    if not competing_input_issues(wires.links):
        return []
    if conditional is None:
        conditional = conditional_nodes(graph, order, wires, brings or (lambda link: None))

    def is_sure(link):
        source = graph.node(link.from_node)
        # A step that is skipped when it fails can have a fallback on the same input.
        return bool(source.spec()) and source.fields.get("onError") != "skip" and not can_omit_output(
            source, link.from_port)
    sure = list(filter(is_sure, wires.links))
    issues = competing_input_issues(link for link in sure if link.to_node not in conditional)
    if branches and competing_input_issues(sure):
        issues += _never_one_wire(graph, order, wires, branches, is_sure, conditional, brings)
    return sorted(issues)


def _never_one_wire(graph, order, wires, branches, is_sure, conditional, brings):
    """The same for the steps on a route: two wires into one input for every set of answers with which the step runs. Only
    the open answers before a step count, so the work is 2 ** _MAX_ASKED looks at each wire at most, however large the
    graph."""
    def answers(link):
        return is_answer(link, graph.node(link.from_node))
    numbers, plans, issues = _open_answers(order, wires, answers, brings), {}, []
    for nid in order:
        links = wires.arriving(nid)
        plan = _plan_step(links, branches.selectors_of(nid), plans, numbers, answers, brings)
        plans[nid] = plan._replace(gate=is_gate(graph.node(nid), links))
        if not branches.is_routed(nid) or nid not in conditional:
            continue
        sure = list(filter(is_sure, links))
        if plan.does is not None:
            issue = _clash_of(sure, plan)
        else:
            clashes = [] if plan.unsure else competing_input_issues(
                link for link in sure if not answers(link) and link.from_node not in conditional)
            issue = clashes[0] if clashes else None
        if issue:
            issues.append(issue)
    return issues


def _open_answers(order, wires, answers, brings):
    """What only the run can tell: the side that a step answers, and whether a wire that is no yes or no opens "run only
    if". link -> the number of its answer."""
    numbers, by_key = {}, {}
    for nid in order:
        for link in wires.outbound(nid):
            if answers(link):
                key = (nid,)
            elif brings and is_run_if(link) and brings(link) is None:
                key = (nid, link.from_port)
            else:
                continue
            numbers[link] = by_key.setdefault(key, len(by_key))
    return numbers


def _seen_by(own, asked):
    """For every set of the answers ``asked``: the same answers as a step counts them that has only ``own`` before it."""
    seen = [0]
    for number in asked:
        bit = 1 << own.index(number) if number in own else 0
        seen += [before | bit for before in seen]
    return seen


def _plan_step(links, selectors, plans, numbers, answers, brings):
    def is_unread(link):
        return brings is None and is_run_if(link) and not answers(link)
    before, every = [plans[link.from_node] for link in links], set()
    for link, source in zip(links, before):
        if link in numbers:
            every.add(numbers[link])
        every.update(source.asked)
        if source.does is None or len(every) > _MAX_ASKED:
            return _Plan((), None, {}, any(map(is_unread, links)) or any(
                plan.gate or (plan.unsure if plan.does is None else _MAYBE in plan.does) for plan in before), False)
    asked = sorted(every)
    sets, does, states = range(1 << len(asked)), [_ON] * (1 << len(asked)), {}
    for link, source in zip(links, before):
        place, opens = asked.index(numbers[link]) if link in numbers else None, int(not (
            answers(link) and link.from_port == "no"))
        is_shut = is_run_if(link) and not answers(link) and brings is not None and brings(link) is False
        states[link] = [
            _OFF if is_shut or not source.does[seen] or (place is not None and (chosen >> place) & 1 != opens)
            else _MAYBE if source.gate else source.does[seen]
            for chosen, seen in zip(sets, _seen_by(source.asked, asked))]
        does = [_MAYBE if state == _MAYBE else done for state, done in zip(states[link], does)]
    for some in selectors:
        for chosen in sets:
            lets = [link for link in some if states[link][chosen]]
            if not lets:
                does[chosen] = _OFF
            elif does[chosen] and all(map(is_unread, lets)):
                does[chosen] = _MAYBE
    return _Plan(asked, does, states, False, False)


def _clash_of(links, plan):
    """The message for a step that never runs with one open wire into each input, or None."""
    inputs = {}
    for link in links:
        if not is_run_if(link):
            inputs.setdefault(link.to_port, {})[link.from_node, link.from_port] = plan.wires[link]
    clashes = [any(sum(1 for wire in suppliers.values() if wire[chosen]) > 1 for suppliers in inputs.values())
               for chosen in range(len(plan.does))]
    if any(does != _OFF and not clash for does, clash in zip(plan.does, clashes)) or _ON not in plan.does:
        return None
    last = max(chosen for chosen, does in enumerate(plan.does) if does == _ON)
    return next(iter(competing_input_issues(link for link in links if plan.wires[link][last])), None)
