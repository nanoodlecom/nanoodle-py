"""Everything a run can know before its first request.

A run must not pay for early steps when a later one is certain to fail, so
whatever the graph, the inputs and the settings already show is checked here.
Steps that may never run are exempt: those behind a Decide gate or route, and
those whose failure the author chose to skip.
"""

import re
import time
from contextlib import contextmanager
from functools import partial
from typing import NamedTuple

from .branches import plan_branches, potentially_skipped_nodes
from .catalog import MODEL_KINDS
from .errors import NanoodleError, UnsupportedNodeError
from .fields import is_blank, timeout_ms
from .fitted_sound import Held, check_held, held_too_large
from .graph import (NODE_TYPES, PICTURE_STEPS, Graph, Node, WireIndex, classify_inbound, display_name, field_wires,
                    is_field_wire, locked_node, optional_node, picture_number, topo_order,
                    unconditional_competing_input_issues, wire_problem)
from .inputs import input_value, setting_value, stored_field, tidy_fields, wired_field
from .inline_images import inline_length
from .iodef import ENDPOINT_INPUTS, INPUT_SPECS, InputResolver, SettingResolver
from .known_picture import known_picture
from .long_recording import limits_matter
from .media import MEDIA_INLINE_MAX, as_url, is_data_url, is_svg_url
from .missing_outputs import check_still_render
from .model3d_request import move_views
from .models import SVG_MODELS
from .picture_sets import Settled, check_pictures_planned, counts_pictures, planned_list
from .planned_settings import (UNKNOWN, brought_to, known_texts, lacks_list, planned_model, planned_settings,
                               refuse_unread)
from .prompt_caps import SHORTEST_SPEECH, utf16_len
from .qr_code import or_plain, own_sides
from .requirements import (PORTRAIT_SHARE, UPLOAD_FIELDS, check_step, check_tool, mesh_source, needed_tools,
                           portrait_room, sound_too_long)
from .steps import model_of, text_field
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
# something else than the file, a smaller copy of it, or parts, or have a limit of their own. For avatars
# check_avatar_sounds looks.
_CHECKED_LATER = {"aupload": {"audio": ("trim", "mixaudio", "vlettering", "lipsync", "tts", "game", "transcribe", "remix",
                                        "vedit"),
                              "refaudio": ("tvideo", "ivideo", "vedit"),
                              "presenter_audio": ("tvideo", "vedit"), "guest_audio": ("tvideo", "vedit")},
                  "vupload": {"video": ("trimvideo", "extractaudio", "vframes", "vlettering"), "vid": ("game",)},
                  "mupload": {"mesh": ("game", "build3d")}}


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
    supplied = set()
    for spec, value in found:
        target = graph.node(spec.node_id)
        with blamed(target):
            target.fields[spec.field] = input_value(spec, value, paid and _has_to_fit(graph, spec, wires))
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
        # Spaces that are saved are the output of a Text step. Other steps say themselves that they are too
        # little. Spaces from the caller supply nothing.
        saved = spec.default is not None and spec.default != ""
        if not is_blank(value) or (saved and value and id(spec) not in supplied):
            continue
        # an EXPLICIT empty value clears an optional input (e.g. run with
        # no system prompt) — the default only backfills when the key
        # wasn't supplied at all (the app's prefilled textarea)
        if spec.optional and id(spec) in supplied:
            continue
        if saved:
            fields[spec.field] = spec.default
        elif not spec.optional:
            missing.append((spec, node))
    if missing:
        node = missing[0][1]
        raise NanoodleError("missing required input%s: %s"
                            % ("s" if len(missing) > 1 else "",
                               ", ".join("%s (%s.%s)" % (spec.key, spec.node_id, spec.field) for spec, _ in missing)),
                            code="missing-input", node_id=node.id, node_name=display_name(node))


def _check_locked_inputs(node, wired):
    """A locked step lists no inputs, so an empty stored prompt has nobody left to fill it."""
    if not locked_node(node) or optional_node(node) or "optional" in wired or node.type == "text":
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


# Steps whose sound or video is always a new file, made here, and no public link.
_MAKES_FILE = frozenset(("trim", "extractaudio", "mixaudio", "soundtrack", "combine", "vlettering", "depthshift",
                         "render3d", "sprite-stack-render", "videosound"))
_NEW_FILE = {"audio": "data:audio/wav,", "video": "data:video/mp4,"}


def _is_saved(url):
    """Is this a file that the graph holds, and none that is still to be made?"""
    return is_data_url(url) and url not in _NEW_FILE.values()


def _held_media(graph, wires, source, port=None):
    """What a wire to ``port`` will bring, when that is known now: the clip or picture an upload step
    already holds, the list a Text step holds for a video step, or that a sound or a video is a file and no link.
    None when only the run can tell."""
    node = graph.node(source[0])
    if node.type in _MAKES_FILE:
        return _NEW_FILE.get(source[1])
    if source[1] == "text":     # words, no file
        field = "text" if node.type == "text" and port in JSON_PORTS else None
    else:
        field = UPLOAD_FIELDS.get(node.type)
    return as_url(node.fields.get(field)) if field and not wires.fed(node.id, field) else None


def _brings_nothing(graph, wires, source):
    """Is it the wire of an optional file step that was left empty?"""
    field = UPLOAD_FIELDS.get(graph.node(source[0]).type)
    return bool(field) and not wires.fed(source[0], field) and is_blank(graph.node(source[0]).fields.get(field))


def _known_lists(graph, wires, node, settled, catalog):
    """The ports that a list of pictures is wired to -> how many it will bring, 0 as long as nobody knows. ``settled``
    as for check_pictures_planned."""
    lists = {}
    for link in wires.inbound(node.id):
        # Two sides of a Decide can share the port: then one that nobody knows leaves it open.
        if link.from_port == "images" and lists.get(link.to_port) != 0 and not is_field_wire(
                node, link, graph.node(link.from_node)):
            lists[link.to_port] = planned_list(settled[link.from_node], catalog)
    return lists


class PlannedStep(NamedTuple):
    """What is known of a step before the run."""

    node: Node          # with what is sure to be wired into its fields
    ports: list         # the inputs that get something
    blank: set          # those whose wire brings nothing
    later: set          # the fields that only the run can tell
    media: dict         # port -> what will arrive there, None when only the run can tell
    svg: dict           # port -> _svg_from
    spoken: str         # the text of a Speech step, as far as it is known
    taken: set          # the outputs that lead to another step
    held: Held | None   # what is too large for its request, unless a smaller copy of its sound can go out


class Plan(NamedTuple):
    """A run that nothing speaks against yet."""

    graph: Graph
    order: list
    wires: WireIndex
    steps: list         # a PlannedStep for each one that is certain to run
    missing: list       # the model lists to ask for: some wires cannot be read without them


def _brought_fields(node, links, text_of):
    """What these wires are sure to put into the fields of a step."""
    brought = {}
    for port in dict.fromkeys(link.to_port for link in links):
        text = brought_to(port, links, text_of)
        if text is not UNKNOWN:
            brought[port] = stored_field(node, port) if text is None else wired_field(node, port, text)
    return brought


class _Planner(object):
    def __init__(self, graph, wires, catalog, is_last):
        self.graph, self.wires, self.catalog, self.is_last = graph, wires, catalog, is_last
        self.text_of = known_texts(graph, wires)

    def _fills(self, node):
        return field_wires(self.graph, node, self.wires.inbound(node.id))

    def _model(self, node):
        return planned_model(node, self._fills(node), self.text_of)

    def _is_blank(self, link):
        return _brings_nothing(self.graph, self.wires, (link.from_node, link.from_port))

    def _spoken(self, node):
        """The text of a Speech step, or "" while only the run can tell. A blank optional input leaves the step's own."""
        if node.type != "tts":
            return ""
        brought = brought_to("prompt", self._fills(node), self.text_of)
        return "" if brought is UNKNOWN else text_field(node, "prompt") if brought is None else brought

    def _is_long(self, node):
        """A long text or recording goes out in parts, and the list says how long they are."""
        if node.type == "tts":
            return utf16_len(self._spoken(node)) > SHORTEST_SPEECH
        if node.type != "transcribe":
            return False
        model, sounds = self._model(node), (
            _held_media(self.graph, self.wires, (link.from_node, link.from_port))
            for link in self.wires.inbound(node.id) if link.to_port == "audio")
        heard = next(filter(_is_saved, sounds), "")
        return bool(heard) and limits_matter("" if model is UNKNOWN else model, len(heard) * 3 / 4)

    def lacks_list(self, node):
        links = [link for link in self.wires.inbound(node.id) if not self._is_blank(link)]
        counts = counts_pictures(node, self.wires.outbound(node.id)) or self._is_long(node)
        return lacks_list(node.type, self._model(node), links, self.catalog, counts)

    def missing(self):
        """The kinds of the lists that some step waits for."""
        return list(dict.fromkeys(MODEL_KINDS[node.type] for node in self.graph.nodes.values()
                                  if self.lacks_list(node)))

    def _brings_text(self, link):
        """Is this wire sure to bring one? A Decide can pass on nothing but its answer, an optional text can be
        blank, and an endpoint can return something else."""
        source, text = self.graph.node(link.from_node), self.text_of(link)
        if text is not UNKNOWN:
            return text is not None
        return (source.type not in ("decide", "endpoint") and not optional_node(source)
                and source.fields.get("onError") != "skip")

    def _fields(self, node):
        """(the fields of a step as they will run, the names of those that only the run can tell)."""
        fills, model, unlisted = self._fills(node), self._model(node), self.lacks_list(node)
        # The editor looks this far ahead for a film, which may stand behind steps that cost money. The other two are
        # free, and what they cannot do is certain.
        ahead = node.type in ("vlettering", "dupload", "split")
        brought = _brought_fields(node, fills, self.text_of) if ahead else {}
        fields, known = node.fields, set()
        if unlisted and self.is_last:
            refuse_unread(node.type, fills, self._brings_text)
        waits = unlisted and not self.is_last
        if model is not UNKNOWN and not waits:
            fields, known = planned_settings(node, model, fills, self.text_of, self.catalog)
        later = {link.to_port for link in fills} - brought.keys() - known
        # The list is asked for next, and then all this is checked again.
        return {**fields, **brought}, later | {"model"} if waits else later

    def step(self, node):
        graph, wires, inbound = self.graph, self.wires, self.wires.inbound(node.id)
        sources, _wired = classify_inbound(node, inbound, graph.node)
        svg = {port: held for port, source in sources.items() if (held := _svg_from(graph, wires, source))}
        if node.type == "split":
            texts = {link.to_port: self.text_of(link) for link in inbound if link.to_port in sources}
            media = {port: None if text is UNKNOWN else text or "" for port, text in texts.items()}
        else:
            media = {port: _held_media(graph, wires, source, port) for port, source in sources.items()}
        fields, later = self._fields(node)
        ready = Node(node.id, node.type, fields, node.name)
        filled = {port: not _brings_nothing(graph, wires, source) for port, source in sources.items()}
        if node.type == "model3d":      # the ports show the sides of the saved model
            filled = move_views(filled, model_of(node), model_of(ready), self.catalog)
        ports = [port for port, is_filled in filled.items() if is_filled]
        return PlannedStep(ready, ports, filled.keys() - ports, later, media, svg, self._spoken(node),
                           {link.from_port for link in wires.outbound(node.id)},
                           None if later & {"model", "extraJson"} else held_too_large(
                               ready, {port: url for port, url in media.items() if _is_saved(url)}, self.catalog))


def check_steps(planner, steps):
    """Refuse what is certain to fail: no model, no media, too few options, too large a clip. A PlannedStep for each
    of the ``steps``."""
    graph, wires, catalog, planned = planner.graph, planner.wires, planner.catalog, []
    # The settings of all steps first: what one step needs can depend on what another one makes.
    for node in steps:
        with blamed(node):
            planned.append(planner.step(node))
    settled = {node.id: Settled(node, {link.to_port for link in field_wires(graph, node, wires.inbound(node.id))})
               for node in graph.nodes.values()}
    settled.update((step.node.id, Settled(step.node, step.later)) for step in planned)

    def is_still(nid):
        node = graph.node(nid)
        return node.type == "render3d" and not wires.fed(nid, "mode") and node.fields.get("mode") != "video"

    for step in planned:
        node = step.node
        picture = (known_picture(node.id, settled, wires, partial(_held_media, graph, wires))
                   if node.type in ("mask", "qr") else None)
        with blamed(node):
            check_step(node, step.ports, step.later, catalog, step.media, step.blank,
                       _known_lists(graph, wires, node, settled, catalog), picture, "text" in step.taken, step.spoken)
            check_still_render(wires.inbound(node.id), is_still)
            _check_locked_inputs(node, {*step.ports, *step.blank, *step.later})
    for step in planned:
        with blamed(step.node):
            check_pictures_planned(wires.inbound(step.node.id), settled, lambda nid: display_name(graph.node(nid)),
                                   catalog)
    return planned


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
    makes = ((picture_number(node.type, port) or (node.type in PICTURE_STEPS and port in ("image", "images")))
             and not wires.fed(node.id, "model") and js_trim(js_string(node.fields.get("model"))) in SVG_MODELS)
    return "result" if makes else None


def check_programs(steps, catalog):
    """Refuse the run when a step that will run lacks a program."""
    checked = set()
    for step in steps:
        node = step.node
        shrinks = ("ffmpeg",) if step.held else ()
        for tool in (*shrinks, *needed_tools(node, step.ports, step.later, step.svg, step.blank, step.media.get("audio"),
                                             catalog, step.taken)):
            if tool in checked:
                continue
            checked.add(tool)
            try:
                check_tool(tool)
            except NanoodleError as error:
                error = or_plain(error) if node.type == "qr" and not own_sides(node.fields, step.ports) else error
                raise NanoodleError("%s (node %s, %s)" % (error, node.id, display_name(node)), code=error.code,
                                    node_id=node.id, node_name=display_name(node)) from None


def check_films(steps, deadline, cancel):
    """Refuse the run when a film that is sure to be drawn has all its words after its end. At ``deadline``, or once
    ``cancel`` is set, this ends, and the run finds out by itself."""
    for node, ports, blank, later, *_ in steps:
        if node.type != "vlettering" or "text" in later or not TIME_RE.search(node.fields["text"]):
            continue
        from .vlettering import check_film
        with blamed(node):
            check_film({field: value for field, value in node.fields.items() if field not in later},
                       [*ports, *blank, *later], deadline, cancel)


def check_sounds(steps, catalog, deadline, cancel):
    """Refuse the run when the sounds that the graph holds cannot be made small enough for their step. ``deadline`` and
    ``cancel`` as for check_films."""
    def is_over():
        return (deadline is not None and time.monotonic() >= deadline) or (cancel is not None and cancel.is_set())

    def cancel_check():
        if is_over():
            raise NanoodleError("nobody waits for this check", code="cancelled")
    for step in steps:
        try:
            if step.held:
                with blamed(step.node):
                    check_held(step.node, step.held, catalog, {"cancel_check": cancel_check, "deadline": deadline})
        except NanoodleError:
            if is_over():
                return
            raise


def check_access(graph, can_pay, api_key, base_url):
    """Refuse a run that NanoGPT would not answer."""
    if not needs_network(graph):
        return
    if not can_pay:
        raise NanoodleError("no API key — pass api_key=, set the NANOGPT_API_KEY "
                            "environment variable, or pass payment= for accountless "
                            "x402 runs (this workflow calls NanoGPT)", code="no-key")
    check_api_key(api_key)
    check_base_url(base_url)


def plan_run(graph, *, specs, unlisted, setting_specs, inputs, settings, catalog, is_last=False):
    """Apply the caller's values to ``graph`` (a copy owned by this run) and check the whole run. Raises when it
    cannot work. ``is_last``: the model lists that were missing have been asked for."""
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
            tidy_fields(node, {link.to_port for link in field_wires(graph, node, wires.inbound(node.id))})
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
        if not wires.fed(node.id, "timeoutMs"):
            with blamed(node):
                node.fields["timeoutMs"] = timeout_ms(node.fields.get("timeoutMs"), "node %s timeoutMs" % node.id)
    steps, planner = certain_steps(graph, wires), _Planner(graph, wires, catalog, is_last)
    planned = check_steps(planner, steps)
    check_avatar_sounds(graph, steps, wires, {spec.node_id for spec, _value in found})
    return Plan(graph, order, wires, planned, planner.missing())
