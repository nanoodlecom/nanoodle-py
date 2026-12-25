"""Everything a run can know before its first request.

A run must not pay for early steps when a later one is certain to fail, so
whatever the graph, the inputs and the settings already show is checked here.
Steps that may never run are exempt: those behind a Decide gate or route, and
those whose failure the author chose to skip.
"""

import re
from contextlib import contextmanager
from functools import partial

from .branches import plan_branches, potentially_skipped_nodes
from .errors import NanoodleError, UnsupportedNodeError
from .fields import choice_options, chosen_option, is_blank, timeout_ms
from .graph import (NODE_TYPES, Node, classify_inbound, display_name, is_field_wire, locked_node, optional_node,
                    topo_order, unconditional_competing_input_issues, wire_problem)
from .inputs import input_value, setting_value, tidy_fields, wired_field
from .inline_images import inline_length
from .iodef import ENDPOINT_INPUTS, INPUT_SPECS, InputResolver, SettingResolver
from .known_picture import known_picture
from .media import MEDIA_INLINE_MAX, as_url, is_svg_url
from .missing_outputs import check_still_render
from .models import SVG_MODELS
from .qr_code import or_plain
from .requirements import (PORTRAIT_SHARE, UPLOAD_FIELDS, check_step, check_tool, mesh_source, needed_tools,
                           planned_pictures, portrait_room, sound_too_long)
from .transport import check_api_key, check_base_url
from .unset import js_string, js_trim
from .video_reference import JSON_PORTS


# Words with a time, such as 0:12, may all start after the film ends.
TIME_RE = re.compile("[0-9]:[0-9]")


@contextmanager
def blamed(node):
    """An error raised inside names ``node`` as the step to blame, also in its message."""
    try:
        yield
    except NanoodleError as error:
        message, nid = str(error), re.escape(node.id)
        if not re.search(r"node %s(?![\w-])|(?<![\w-])%s\.\w" % (nid, nid), message):
            message += " (node %s)" % node.id
        raise NanoodleError(message, code=error.code, node_id=node.id, node_name=display_name(node)) from None


def needs_network(graph):
    return any((NODE_TYPES.get(n.type) or {}).get("network") for n in graph.nodes.values())


def check_structure(graph):
    """Refuse steps this library cannot run and wires that lead nowhere."""
    for node in graph.nodes.values():
        if node.type not in NODE_TYPES:
            raise UnsupportedNodeError(
                node.id, node.type,
                "unknown node type '%s' (node %s '%s') — this workflow needs a newer "
                "library or the nanoodle browser app" % (node.type, node.id, display_name(node)))
    for link in graph.links:
        problem = wire_problem(graph, link)
        if problem:
            raise NanoodleError(problem[1], code=problem[0])
    graph.wires_checked = True


def resolve_inputs(graph, specs, unlisted, inputs):
    """The caller's inputs as (spec, value). Raises on a name that fits none, or several."""
    if not inputs:
        return []
    resolver = InputResolver(specs, graph, unlisted)
    return [(resolver.resolve(key), value) for key, value in inputs.items()]


# Input step -> port of the next step, without its number -> the steps that need no small file there: they send
# something else than the file, or have a limit of their own. For avatars check_avatar_sounds looks.
_CHECKED_LATER = {"aupload": {"audio": ("trim", "mixaudio", "vlettering", "lipsync")},
                  "vupload": {"video": ("trimvideo", "extractaudio", "vframes", "vlettering")}}


def _has_to_fit(graph, spec, wires):
    """Is a file for this input to be refused when it is too large for a request? It is, unless it only feeds
    the steps above."""
    outbound, ports = wires.outbound(spec.node_id), _CHECKED_LATER.get(graph.node(spec.node_id).type, {})
    return not outbound or not all(
        link.from_port == spec.field
        and graph.node(link.to_node).type in ports.get(re.sub("[0-9]+$", "", link.to_port), ())
        for link in outbound)


def apply_inputs(graph, found):
    """Write the caller's inputs into the run's own copy of the graph.

    Returns the ids of the input specs the caller named, so that a default does
    not fill an explicit blank.
    """
    paid, wires = needs_network(graph), graph.wires()
    # Options that come by wire are not known yet: the saved ones say nothing about a choice.
    wired_options = {link.to_node for link in graph.links if link.to_port == "options"}
    supplied = set()
    for spec, value in found:
        target = graph.node(spec.node_id)
        with blamed(target):
            target.fields[spec.field] = input_value(spec, value, paid and _has_to_fit(graph, spec, wires),
                                                    spec.node_id not in wired_options)
        supplied.add(id(spec))
    return supplied


def _apply_settings(graph, resolver, settings):
    """Write the overrides. Values that cannot be used are reported together."""
    refused = []
    for key, value in settings.items():
        spec = resolver.resolve(key)
        target = graph.node(spec.node_id)
        if spec.locked:
            raise NanoodleError("setting %r targets locked node %s (%s)"
                                % (key, target.id, display_name(target)), code="locked",
                                node_id=target.id, node_name=display_name(target))
        try:
            with blamed(target):
                target.fields[spec.field] = setting_value(spec, value, target.fields.get(spec.field))
            if spec.field == "language":
                target.fields["languagePicked"] = target.fields[spec.field]     # a choice (audio_settings)
        except NanoodleError as error:
            refused.append(error)
    if len(refused) == 1:
        raise refused[0]
    if refused:
        first = refused[0]
        same = all(error.node_id == first.node_id for error in refused)
        raise NanoodleError("; ".join(map(str, refused)), code=first.code, node_id=first.node_id if same else None,
                            node_name=first.node_name if same else None)


def apply_defaults(graph, specs, supplied):
    """Fill empty inputs with their defaults (play.html run() applies it.def — e.g. the
    llm default system prompt), then refuse the run if a required one is still empty."""
    missing = []
    for spec in specs:
        node = graph.node(spec.node_id)
        fields = node.fields
        value = fields.get(spec.field)
        # Spaces saved in a Text step are its output, and a QR code says itself that they are too little; a
        # prompt of spaces is no prompt, and spaces from the caller supply nothing.
        saved_spaces = node.type in ("text", "qr") and isinstance(spec.default, str) and spec.default != ""
        if not is_blank(value) or (saved_spaces and value and id(spec) not in supplied):
            continue
        # an EXPLICIT empty value clears an optional input (e.g. run with
        # no system prompt) — the default only backfills when the key
        # wasn't supplied at all (the app's prefilled textarea)
        if spec.optional and id(spec) in supplied:
            continue
        if saved_spaces or not is_blank(spec.default):
            fields[spec.field] = spec.default
        elif not spec.optional and spec.kind != "choice":   # check_step reports a choice with no options
            missing.append((spec, node))
    if missing:
        node = missing[0][1]
        raise NanoodleError("missing required input%s: %s"
                            % ("s" if len(missing) > 1 else "",
                               ", ".join("%s (%s.%s)" % (spec.key, spec.node_id, spec.field) for spec, _ in missing)),
                            code="missing-input", node_id=node.id, node_name=display_name(node))


def _check_locked_inputs(node, wired):
    """A locked step lists no inputs, so an empty stored prompt has nobody left to fill it."""
    if not locked_node(node) or optional_node(node) or node.type == "text":
        return
    for field, label, _kind, optional, _default in INPUT_SPECS.get(node.type, ()):
        if not optional and field not in wired and is_blank(node.fields.get(field)) and not (
                node.type == "endpoint" and not wired.isdisjoint(ENDPOINT_INPUTS)):
            raise NanoodleError("%s is empty" % label, code="missing-input")


def certain_steps(graph, wires):
    """The steps that will run unless an earlier one fails, and whose failure ends the run, in file order."""
    may_skip = potentially_skipped_nodes(graph, wires.links)
    return [node for node in graph.nodes.values()
            if node.id not in may_skip and node.fields.get("onError") != "skip"]


def _held_media(graph, wires, source, port=None):
    """What a wire to ``port`` will bring, when that is known now: the clip or picture an upload step
    already holds, the list a Text step holds for a video step, or that a cut or mixed sound is a file and no link.
    None when only the run can tell."""
    node = graph.node(source[0])
    if node.type in ("trim", "extractaudio", "mixaudio"):
        return "data:audio/wav,"
    field = "text" if node.type == "text" and port in JSON_PORTS else UPLOAD_FIELDS.get(node.type)
    return as_url(node.fields.get(field)) if field and not wires.fed(node.id, field) else None


def _brings_nothing(graph, wires, source):
    """Is it the wire of an optional file step that was left empty?"""
    field = UPLOAD_FIELDS.get(graph.node(source[0]).type)
    return bool(field) and not wires.fed(source[0], field) and is_blank(graph.node(source[0]).fields.get(field))


def _known_lists(graph, wires, node, catalog):
    """The ports that a list of pictures is wired to -> how many it will bring, 0 as long as nobody knows."""
    lists = {}
    for link in wires.inbound(node.id):
        # Two sides of a Decide can share the port: then one that nobody knows leaves it open.
        if link.from_port == "images" and not is_field_wire(node, link) and lists.get(link.to_port) != 0:
            wired_fields = {inbound.to_port for inbound in wires.inbound(link.from_node)}
            lists[link.to_port] = planned_pictures(graph.node(link.from_node), wired_fields, catalog)
    return lists


def _with_brought(graph, wires, node, wired_fields):
    """A film may stand behind steps that cost money, so the editor looks a step further than elsewhere: at what
    Text and Choice steps without a wire of their own bring. (The step with it, the fields still unknown)."""
    fields, unknown = dict(node.fields), set()
    for field, (source, _port) in wired_fields.items():
        held = graph.node(source)
        if wires.inbound(source) or held.type not in ("text", "choice"):
            unknown.add(field)
            continue
        text = held.fields.get("text") if held.type == "text" else chosen_option(
            choice_options(held.fields.get("options")), held.fields.get("selected"))
        # An optional text that was left empty leaves the field alone (quiet_wires.py).
        if not (held.type == "text" and optional_node(held) and is_blank(text)):
            fields[field] = wired_field(node, field, text)
    return Node(node.id, node.type, fields, node.name), unknown


def check_steps(graph, steps, wires, catalog):
    """Refuse what is certain to fail: no model, no media, too few options, too large a clip. The films that
    only the page can judge come back, as (step, its known fields, the names of its other wires)."""
    def is_still(nid):
        node = graph.node(nid)
        return node.type == "render3d" and not wires.fed(nid, "mode") and node.fields.get("mode") != "video"

    films = []
    for node in steps:
        ports, wired_fields = classify_inbound(node, wires.inbound(node.id))
        blank = {port for port, source in ports.items() if _brings_nothing(graph, wires, source)}
        ports = {port: source for port, source in ports.items() if port not in blank}
        media = {port: _held_media(graph, wires, source, port) for port, source in ports.items()}
        picture = (known_picture(node.id, graph, wires, partial(_held_media, graph, wires))
                   if node.type in ("mask", "qr") else None)
        with blamed(node):
            if node.type == "vlettering":
                node, wired_fields = _with_brought(graph, wires, node, wired_fields)
            check_step(node, ports, wired_fields, catalog, media, blank, _known_lists(graph, wires, node, catalog),
                       picture)
            check_still_render(wires.inbound(node.id), is_still)
            _check_locked_inputs(node, {*ports, *wired_fields})
        if node.type == "vlettering" and "text" not in wired_fields and TIME_RE.search(node.fields["text"]):
            known = {field: value for field, value in node.fields.items() if field not in wired_fields}
            films.append((node, known, [*ports, *blank, *wired_fields]))
    return films


def check_avatar_sounds(graph, steps, wires, supplied):
    """Refuse the first avatar whose sound no request can carry, where that is known now.

    A sound ``supplied`` for this run (the ids of its steps) counts even for an avatar that may
    not run, or whose failure would be skipped.
    """
    sure = {node.id for node in steps}
    for node in graph.nodes.values():
        if node.type != "lipsync":
            continue
        inbound = wires.inbound(node.id)
        held = {link.from_node: _held_media(graph, wires, (link.from_node, link.from_port)) for link in inbound}
        sounds = [link.from_node for link in inbound if link.to_port == "audio"]
        too_long = [source for source in sounds if inline_length(held[source]) > MEDIA_INLINE_MAX]
        if not too_long or not (supplied.intersection(too_long) or (node.id in sure and too_long == sounds)):
            continue
        picture = next((held[link.from_node] for link in inbound if link.to_port == "image"), "")
        with blamed(node):
            raise sound_too_long(PORTRAIT_SHARE if picture is None else portrait_room(picture))


def _svg_from(graph, wires, source):
    """Is this wire sure to bring an SVG? "file" when an upload step holds it, "result" when a model makes
    nothing else, which can come as a link."""
    node, port = graph.node(source[0]), source[1]
    if node.type == "upload":
        return "file" if is_svg_url(_held_media(graph, wires, source)) else None
    makes = (node.type in ("image", "edit", "inpaint") and port in ("image", "images")
             and not wires.fed(node.id, "model") and js_trim(js_string(node.fields.get("model"))) in SVG_MODELS)
    return "result" if makes else None


def check_programs(graph, steps, wires):
    """Refuse the run when a step that will run lacks a program."""
    checked = set()
    for node in steps:
        ports, wired_fields = classify_inbound(node, wires.inbound(node.id))
        svg = {port: held for port, source in ports.items() if (held := _svg_from(graph, wires, source))}
        for tool in needed_tools(node, ports, wired_fields, svg):
            if tool in checked:
                continue
            checked.add(tool)
            try:
                check_tool(tool)
            except NanoodleError as error:
                error = or_plain(error) if node.type == "qr" else error
                raise NanoodleError("%s (node %s, %s)" % (error, node.id, display_name(node)), code=error.code,
                                    node_id=node.id, node_name=display_name(node)) from None


def check_films(films, deadline, cancel):
    """Refuse the run when a film that is sure to be drawn has all its words after its end."""
    for node, fields, wired in films:
        from .vlettering import check_film
        with blamed(node):
            check_film(fields, wired, deadline, cancel)


def _step_limit(node, wires):
    try:
        return timeout_ms(node.fields.get("timeoutMs"), "node %s timeoutMs" % node.id)
    except NanoodleError:
        if wires.fed(node.id, "timeoutMs"):     # the wire replaces it, or it is not set
            return None
        raise


def prepare(graph, *, specs, unlisted, setting_specs, inputs, settings, catalog, can_pay, api_key=None,
            base_url=None, deadline=None, cancel=None):
    """Apply the caller's values to ``graph`` (a copy owned by this run) and check the whole
    run. Returns (order, wires). Raises before any request when the run cannot work. At
    ``deadline``, or once ``cancel`` is set, a check that takes long ends, and the run finds out by itself."""
    check_structure(graph)
    # The order of these checks is that of the other executors, so that a graph with
    # several problems is refused for the same one.
    found = resolve_inputs(graph, specs, unlisted, inputs)
    if settings:
        _apply_settings(graph, SettingResolver(setting_specs, graph), settings)
    order = topo_order(graph)
    plan_branches(graph, order, graph.wires())
    issues = unconditional_competing_input_issues(graph, order)
    if issues:
        raise NanoodleError(issues[0], code="competing-input-wires")
    supplied = apply_inputs(graph, found)
    wires = graph.wires()
    for node in graph.nodes.values():
        with blamed(node):
            tidy_fields(node, wires)
    for node in graph.nodes.values():
        if node.type == "mupload" and not wires.fed(node.id, "model"):
            with blamed(node):
                source = mesh_source(node.fields)
            # An empty value given for this run also takes the link away.
            if all(spec.node_id != node.id for spec, _value in found):
                node.fields["model"] = source
            node.fields["url"] = ""
    apply_defaults(graph, specs, supplied)
    for node in graph.nodes.values():
        with blamed(node):
            node.fields["timeoutMs"] = _step_limit(node, wires)
    steps = certain_steps(graph, wires)
    films = check_steps(graph, steps, wires, catalog)
    check_avatar_sounds(graph, steps, wires, {spec.node_id for spec, _value in found})
    if needs_network(graph):
        if not can_pay:
            raise NanoodleError("no API key — pass api_key=, set the NANOGPT_API_KEY "
                                "environment variable, or pass payment= for accountless "
                                "x402 runs (this workflow calls NanoGPT)", code="no-key")
        check_api_key(api_key)
        if base_url is not None:
            check_base_url(base_url)
    check_programs(graph, steps, wires)
    check_films(films, deadline, cancel)
    return order, wires
