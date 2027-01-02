"""Everything a run can know before its first request.

A run must not pay for early steps when a later one is certain to fail, so
whatever the graph, the inputs and the settings already show is checked here.
Steps that may never run are exempt: those behind a Decide gate or route, and
those whose failure the author chose to skip.
"""

import re
from contextlib import contextmanager
from functools import partial
from typing import NamedTuple

from . import magixx, pixverse
from .atelier import check_design_sources
from .audio_nodes import extra_json
from .branches import is_answer, is_run_if, plan_branches
from .catalog import MODEL_KINDS, catalog_item
from .content import absolute_link
from .errors import NanoodleError, UnsupportedNodeError
from .fields import is_blank, timeout_ms
from .fitted_sound import Held, check_held, held_too_large
from .graph import (ART_STEPS, GAME_NETWORKS, MOTION_STEPS, NODE_TYPES, PICTURE_STEPS, Graph, Node, WireIndex, display_name,
                    ensure_wired_frames, field_wires, locked_node, optional_node, picture_number, sources_of,
                    topo_order, wire_problem)
from .input_wires import can_omit_output, conditional_nodes
from .inputs import input_value, may_misread, setting_value, stored_field, takes_text, tidy_fields, wired_field
from .inline_images import inline_length
from .iodef import ENDPOINT_INPUTS, INPUT_SPECS, InputResolver, SettingResolver
from .known_picture import known_picture
from .link_only import sure_links
from .long_recording import limits_matter
from .media import MEDIA_INLINE_MAX, as_url, is_data_url, is_media_link, is_svg_url
from .missing_outputs import check_still_render, is_still_render
from .model3d_request import is_mesh_link, move_views, needs_model3d_entry, wired_meshes
from .model_settings import FABRIC
from .models import SVG_MODELS
from .motion_director import check_motion_targets
from .own_links import LINKED_SOUND_STEPS, check_written_link
from .picture_lists import takes_list
from .picture_sets import Settled, check_pictures_planned, counts_pictures, list_asked_for, planned_list
from .planned_settings import (UNKNOWN, brought_to, known_texts, lacks_list, planned_model, planned_settings,
                               refuse_answers, refuse_unread)
from .prompt_caps import SHORTEST_SPEECH, utf16_len
from .qr_code import or_plain, own_sides
from .requirements import (PORTRAIT_SHARE, SANDBOX, UPLOAD_FIELDS, check_step, check_tool, mesh_source, needed_tools,
                           portrait_room, sound_too_long)
from .run_only_if import opens_run_if
from .saved_settings import needs_entry
from .setting_ports import is_setting_port
from .shared_inputs import static_competing_input_issues
from .speech_parts import planned_speech, speech_input
from .steps import as_dict, model_of, text_field, until
from .trained_network import FROM_TRAINER, check_trained, has_saved_networks, trained_port
from .transcript import QWEN_ASR
from .transport import check_api_key, check_base_url
from .unset import js_string, js_trim
from .video_jobs import needs_video_list
from .video_reference import JSON_PORTS, VOICE_SELECTORS
from .web_address import is_local_link
from .wired_media import no_file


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
_CHECKED_LATER = {"aupload": {"audio": ("trim", "mixaudio", "vlettering", "lipsync", "lipsync3d", "tts", "game", "transcribe", "remix",
                                        "vedit"),
                              "refaudio": ("tvideo", "ivideo", "vedit"),
                              "presenter_audio": ("tvideo", "vedit"), "guest_audio": ("tvideo", "vedit")},
                  "vupload": {"video": ("trimvideo", "transitionvideo", "overlayvideo", "extractaudio", "vframes", "vlettering"),
                              "top": ("overlayvideo",), "vid": ("game",)},
                  "mupload": {"mesh": ("skeleton", "localskeleton", "moveset", "game", "build3d", "animated", "facerig", "lipsync3d")}}


def _has_to_fit(graph, spec, wires):
    """Is a file for this input to be refused when it is too large for a request? It is, unless it only feeds
    the steps above."""
    outbound, ports = wires.outbound(spec.node_id), _CHECKED_LATER.get(graph.node(spec.node_id).type, {})
    return not outbound or not all(
        is_run_if(link) or (link.from_port == spec.field and graph.node(link.to_node).type in ports.get(
            re.sub("[0-9]+$", "", link.to_port), ()))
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
    # A saved Particle morph accepts its old fit key even if this run switches
    # effects. Use the saved effects so option order cannot change the meaning.
    morphs = {n.id for n in graph.nodes.values()
              if n.type == "transitionimage" and n.fields.get("effect") == "particlemorph"}
    for key, value in settings.items():
        spec = resolver.resolve(key)
        target = graph.node(spec.node_id)
        if spec.field == "fit" and target.id in morphs and value in ("auto", "original"):
            spec = resolver.resolve(target.id + ".morphFit")
        if spec.locked:
            raise NanoodleError("setting %r targets locked node %s (%s)"
                                % (key, target.id, display_name(target)), code="locked",
                                node_id=target.id, node_name=display_name(target))
        try:
            with blamed(target):
                target.fields[spec.field] = setting_value(spec, value, target.fields.get(spec.field), node_type=target.type)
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
    llm default system prompt). Returns the required ones that are still empty."""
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
            missing.append(spec)
    return missing


def _refuse_missing(graph, missing):
    """Refuse the run when one of these input specs has no value."""
    if missing:
        node = graph.node(missing[0].node_id)
        raise NanoodleError("missing required input%s: %s" % ("s" if len(missing) > 1 else "", ", ".join(
            "%s (%s.%s)" % (spec.key, spec.node_id, spec.field) for spec in missing)),
            code="missing-input", node_id=node.id, node_name=display_name(node))


def _check_locked_inputs(node, wired):
    """A locked step lists no inputs, so an empty stored prompt has nobody left to fill it."""
    if not locked_node(node) or optional_node(node) or "optional" in wired or node.type == "text":
        return
    for field, label, _kind, optional, _default in INPUT_SPECS.get(node.type, ()):
        if not optional and field not in wired and is_blank(node.fields.get(field)) and not (
                node.type == "endpoint" and not wired.isdisjoint(ENDPOINT_INPUTS)):
            raise NanoodleError("%s is empty" % label, code="missing-input")


# The Avatar jobs whose audio limits and prices recognize a recording in a known Text or Choice.
_INLINE_AVATAR_AUDIO = {
    FABRIC, "pixverse/music-video/vibemv", "davinci-magihuman", "pruna-ai/p-video-2-pro/text-to-video",
    "lightricks/ltx-2.5/fast", "lightricks/ltx-2.5/pro", "heygen/avatar-6", "heygen/avatar-6/turbo",
}


def _held_media(graph, wires, source, port=None):
    """What a wire to ``port`` will bring, when that is known now: the clip or picture an upload step
    already holds, or the list a Text step holds for a video step. None when only the run can tell."""
    node = graph.node(source[0])
    if source[1] == "text":     # words, no file
        field = "text" if node.type == "text" and port in JSON_PORTS else None
    else:
        field = UPLOAD_FIELDS.get(node.type)
    return as_url(node.fields.get(field)) if field and not wires.fed(node.id, field) else None


def _brings_nothing(graph, wires, source):
    """Is it the wire of an optional file step that was left empty?"""
    field = UPLOAD_FIELDS.get(graph.node(source[0]).type)
    return bool(field) and not wires.fed(source[0], field) and is_blank(graph.node(source[0]).fields.get(field))


class PlannedStep(NamedTuple):
    """What is known of a step before the run."""

    node: Node          # with what is sure to be wired into its fields
    ports: list         # the inputs that get something
    blank: set          # those whose wire brings nothing
    later: set          # the fields that only the run can tell
    media: dict         # port -> what will arrive there, None when that is not known
    svg: dict           # port -> _svg_from
    lists: dict         # port that a list of pictures is wired to -> how many, 0 as long as nobody knows
    spoken: str         # the text of a Speech step, as far as it is known
    taken: set          # the outputs that lead to another step
    held: Held | None   # what is too large for its request, unless a smaller copy of its sound can go out
    saved_game: tuple[str, list[str]] | None = None  # the page and trained ports to check together


class Plan(NamedTuple):
    """A run that nothing speaks against yet."""

    graph: Graph
    order: list
    wires: WireIndex
    steps: list         # a PlannedStep for each one that is certain to run
    missing: list       # the model lists to ask for: some wires cannot be read without them


def _brought_fields(node, links, text_of):
    """What these wires are sure to put into the fields of a step. The settings that planned_settings reads are not among
    them."""
    brought = {}
    # As at run time, check the timeout after the other wired fields.
    ports = dict.fromkeys(link.to_port for link in links)
    for port in sorted(ports, key=lambda port: port == "timeoutMs"):
        text = UNKNOWN if is_setting_port(node.type, port) else brought_to(port, links, text_of)
        if text is not UNKNOWN:
            brought[port] = stored_field(node, port) if text is None else wired_field(node, port, text)
    return brought


class _Planner(object):
    def __init__(self, graph, order, wires, certain, catalog, is_last, base_url, prompt_caps=None):
        self.prompt_caps = prompt_caps
        self.graph, self.order, self.wires, self.catalog, self.is_last = graph, order, wires, catalog, is_last
        self.certain, self.base_url = certain, base_url     # certain: the ids of the steps that are sure to run
        self.text_of = known_texts(graph, wires)
        # Texts that bring a 3D file and no name of a model.
        self._mesh_links = {link for link in wires.links
                            if is_mesh_link(graph.node(link.to_node), link, partial(self.text_of, link))}
        self._opens_all = is_local_link(base_url)       # then the provider can open the links of the user's network
        self._link_at = None
        self.settled = {node.id: Settled(node, self._pending(node)) for node in graph.nodes.values()}

    def _fills(self, node):
        return [link for link in field_wires(self.graph, node, self.wires.inbound(node.id))
                if link not in self._mesh_links]

    def _pending(self, node):
        return {link.to_port for link in self._fills(node)}

    def _model(self, node):
        return planned_model(node, self._fills(node), self.text_of)

    def _brings(self, link):
        """Does this wire bring something? Not from an optional input that was left empty."""
        return not _brings_nothing(self.graph, self.wires, (link.from_node, link.from_port)) and (
            self.text_of(link) is not None)

    def _bringing(self, nid):
        return list(filter(self._brings, self.wires.inbound(nid)))

    def _speech_source(self, node):
        """The text known before the run, and whether it came from an explicit input."""
        if node.type != "tts":
            return "", False
        fills = self._fills(node)
        advanced = brought_to("extraJson", fills, self.text_of)
        if advanced is UNKNOWN:
            return "", False
        if advanced is None:
            advanced = node.fields.get("extraJson")
        if advanced:
            model = self._model(node)
            if model is UNKNOWN:
                return "", False
            ready = Node(node.id, node.type, {"model": model, "extraJson": advanced})
            try:
                override = speech_input(ready, extra_json(ready))
            except NanoodleError:
                return "", False   # check_step reports invalid settings for steps that will run
            if override is not None:
                return override, True
        brought = brought_to("prompt", fills, self.text_of)
        text = "" if brought is UNKNOWN else text_field(node, "prompt") if brought is None else brought
        return text, False

    def _is_long(self, node):
        """A long text or recording goes out in parts, and the list says how long they are."""
        if node.type == "tts":
            return utf16_len(self._speech_source(node)[0]) > SHORTEST_SPEECH
        if node.type != "transcribe":
            return False
        model, sounds = self._model(node), (
            _held_media(self.graph, self.wires, (link.from_node, link.from_port))
            for link in self.wires.inbound(node.id) if link.to_port == "audio")
        heard = next(filter(is_data_url, sounds), "")
        return bool(heard) and limits_matter("" if model is UNKNOWN else model, len(heard) * 3 / 4)

    def _is_joined(self, node):
        """Does this Speech step join the sounds of a text that it has to cut?"""
        model = self._model(node) if node.type == "tts" else UNKNOWN
        if model is UNKNOWN:
            return False
        text, explicit = self._speech_source(node)
        ready = Node(node.id, node.type, {"model": model})
        return len(planned_speech(ready, text, self.catalog, self.prompt_caps, text if explicit else None) or []) > 1

    def _is_listed_job(self, node, model, fills):
        """Only the entry of a model says how to ask for some jobs of a video, what becomes of the prompt beside a list of
        shots, and how a 3D model takes more than one picture."""
        if MODEL_KINDS.get(node.type) == "video" and brought_to("modelOpts", fills, self.text_of) is UNKNOWN:
            return True
        return needs_video_list(node.type, None if model is UNKNOWN else model, as_dict(node.fields.get("modelOpts"))) or any(
            (link.to_port == "multi_prompt" or (node.type == "model3d" and needs_model3d_entry(link))) and self._brings(link)
            for link in self.wires.inbound(node.id))

    def lacks_list(self, node, planned=None):
        fills, model = self._fills(node), self._model(node)
        if node.type == "transcribe" and model == QWEN_ASR:
            # The only language is auto. A large file can still benefit from tighter published limits.
            return not self.is_last and self._is_long(node) and not catalog_item(self.catalog, "audio", model)
        if planned is None:
            try:
                fields = {**node.fields, **self._brings_early(node, fills)}
                planned = Node(node.id, node.type, fields, node.name)
            except NanoodleError:
                planned = node  # settle reports the error if this step is certain to run
        counts = (counts_pictures(node, self.wires.outbound(node.id)) or self._is_long(node)
                  or self._is_listed_job(planned, model, fills) or needs_entry(planned, model, fills, self.text_of))
        return lacks_list(node.type, model, self._bringing(node.id), self.catalog, counts)

    def missing(self):
        """The kinds of the lists that some step waits for."""
        return list(dict.fromkeys(MODEL_KINDS[node.type] for node in self.graph.nodes.values()
                                  if self.lacks_list(node)))

    def _is_sure(self, link):
        """Is this wire not left without a value by a run that goes on? A game can lack each of its pictures."""
        source = self.graph.node(link.from_node)
        return link.from_node in self.certain and source.type != "game" and not can_omit_output(source, link.from_port)

    def _sure_picture(self, link):
        """An optional upload may have to wait for another step to supply its picture."""
        if not self._is_sure(link):
            return False
        source, later = self.settled[link.from_node]
        if source.type != "upload":
            return True
        if "image" in later:
            return not optional_node(source) and "optional" not in later
        return not is_blank(source.fields.get("image"))

    def sure_motion_port(self, nid, port):
        """One guaranteed picture activates fit. Every writer must be certain for a scalar control."""
        links = (link for link in self.wires.inbound(nid) if link.to_port == port)
        if port == "image2":
            return any(map(self._sure_picture, links))
        return all(map(self._is_sure, links))

    def _setting_text(self, link):
        """What a wire brings to a setting. A file that an input step holds is no text for one, which its base64 or its link
        tells before the run."""
        if not self._brings(link):
            return None
        text = self.text_of(link)
        if text is not UNKNOWN:
            return text
        held = _held_media(self.graph, self.wires, (link.from_node, link.from_port))
        return UNKNOWN if held is None else js_string(held)

    def _brings_text(self, link):
        """Is this wire sure to bring one? A Decide or Compare can pass on nothing but its answer, an optional text can
        be blank, and an endpoint can return something else."""
        source, text = self.graph.node(link.from_node), self.text_of(link)
        if text is not UNKNOWN:
            return text is not None
        return (source.type not in ("decide", "compare", "endpoint") and not optional_node(source)
                and source.fields.get("onError") != "skip")

    def _brings_early(self, node, fills):
        """Check known numbers, colors, JSON and blank texts before any paid step, plus all fields for these steps."""
        ahead = node.type in (*ART_STEPS, *GAME_NETWORKS, *MOTION_STEPS, "transitionvideo", "vlettering", "upload", "aupload",
                              "vupload", "dupload", "split", "compare")

        def is_blank_text(port):
            text = brought_to(port, fills, self.text_of)
            return isinstance(text, str) and not js_trim(text)
        # PixVerse's fal route can refuse a known prompt by its UTF-8 length.
        reads_prompt = MODEL_KINDS.get(node.type) == "video" and self._model(node) == pixverse.MODEL
        early = [link for link in fills if ahead or (reads_prompt and link.to_port == "prompt")
                 or may_misread(node.type, link.to_port) or is_blank_text(link.to_port)]
        brought = _brought_fields(node, early, self.text_of)
        if node.type == "vframes" and "frames" in brought:
            ensure_wired_frames(brought, self.wires, node.id)
        return brought

    def _fields(self, node):
        """(the fields of a step as they will run, the names of those that only the run can tell)."""
        fills = self._fills(node)
        brought = self._brings_early(node, fills)
        fields, known = {**node.fields, **brought}, set()
        planned = Node(node.id, node.type, fields, node.name)
        model, unlisted = self._model(node), self.lacks_list(node, planned)
        if unlisted and self.is_last:
            refuse_unread(node.type, fills, self._brings_text)
        waits = unlisted and not self.is_last
        if model is not UNKNOWN and not waits:
            fields, known = planned_settings(planned, model, fills, self._setting_text, self.catalog)
        later = {port for port in self._pending(node) - brought.keys() - known
                 if brought_to(port, fills, self.text_of) is not None}
        key = VOICE_SELECTORS.get(model) if node.type == "lipsync" else None
        if model in (pixverse.MODEL, FABRIC):
            key = "provider" if model == pixverse.MODEL else "version"
        if MODEL_KINDS.get(node.type) == "video" and key:
            # A writer replaces the saved options. An individual setting wire wins over that JSON.
            port = "modelOpts." + key
            if "modelOpts" in later:
                brought["modelOpts"] = {}
            if ("modelOpts" in brought and port in known
                    and brought_to(port, fills, self._setting_text) not in (UNKNOWN, None)):
                chosen = as_dict(fields.get("modelOpts"))
                brought["modelOpts"] = {**as_dict(brought["modelOpts"])}
                if key in chosen:
                    brought["modelOpts"][key] = chosen[key]
                else:
                    brought["modelOpts"].pop(key, None)
        # The list is asked for next, and then all this is checked again.
        return {**fields, **brought}, later | {"model"} if waits else later

    def settle(self):
        """Fill in what is sure to be wired into the settings of the steps. All steps go first: what one of them needs can
        depend on what another one makes. What is wrong with a step that may never run is said at its turn."""
        for node in self.graph.nodes.values():
            try:
                with blamed(node):
                    fields, later = self._fields(node)
            except NanoodleError:
                if node.id in self.certain:
                    raise
                continue
            self.settled[node.id] = Settled(Node(node.id, node.type, fields, node.name), later)
        self._link_at = sure_links(self.order, self.settled, self._bringing,
                                   lambda link: not self._opens_all and is_local_link(link), self._is_joined, self._is_sure)

    def refuse_answers(self, node):
        """Refuse a yes or no that goes into a switch, also for a step that may not run."""
        answers = [link for link in self.wires.inbound(node.id) if is_answer(link, self.graph.node(link.from_node))]
        model = self._model(node) if answers else UNKNOWN
        if model is not UNKNOWN:
            refuse_answers(node, model, answers, self.catalog)

    def link_to(self, node):
        """What kind of link its ports get: a function of a port, for check_step."""
        return partial(self._link_at, node.id)

    def meshes_to(self, node):
        """The kinds of 3D file that its ports get from input steps: a function of a port, for check_step."""
        return lambda port: wired_meshes([link for link in self.wires.inbound(node.id)
                                          if link.to_port == port and self._brings(link)], self.graph, self.wires)

    def _as_file(self, node, link):
        """The text that comes where a file belongs, trimmed, None when no text is known to come there."""
        text = UNKNOWN if takes_text(node, link.to_port) else self.text_of(link)
        return None if text is UNKNOWN or text is None else js_trim(text)

    def check_words(self, node):
        """Refuse words that come where a file belongs. A server of its own can know a file by a name, and a link without a
        host belongs to the provider."""
        fills = self._fills(node)
        for link in self.wires.inbound(node.id) if node.type != "endpoint" else ():
            text = None if link in fills else self._as_file(node, link)
            if text and not is_media_link(absolute_link(text, self.base_url)):
                raise no_file(link.to_port, self.graph.node(link.from_node))

    def still_of(self, nid):
        """The type of a step that is sure to make a picture and no video, else None."""
        is_still = is_still_render(nid, self.graph, self._bringing, self.wires.fed)
        return self.graph.node(nid).type if is_still else None

    def _written_to(self, port, links):
        """What a text is sure to bring to this port, by itself or through an input step."""
        def text_of(link):
            source = self.graph.node(link.from_node)
            field = UPLOAD_FIELDS.get(source.type)
            if field and self.wires.fed(source.id, field):
                return brought_to(field, self._fills(source), self.text_of)
            return self.text_of(link)
        text = brought_to(port, links, text_of)
        return None if text is UNKNOWN else text

    def _check_written_links(self, node, ports, links):
        """Refuse a link to the user's own network that a text brings to a step at the provider. ``ports``: its inputs
        that get something. ``links``: the wires into its inputs."""
        steps = self.graph.nodes.values()
        if self._opens_all or not node.spec().get("network"):
            return
        for port in dict.fromkeys(link.to_port for link in links):
            if not takes_text(node, port):
                check_written_link(self._written_to(port, links), steps)
        stands_in = LINKED_SOUND_STEPS.get(node.type) if not ports else None
        sound = self._written_to("url", self._fills(node)) if stands_in else None
        if sound and stands_in.match(sound):
            check_written_link(sound, steps)

    def _lists(self, node, links):
        lists, count = {}, list_asked_for if node.type == "model3d" else planned_list
        for link in links:
            # Two sides of a Decide can share the port: then one that nobody knows leaves it open.
            if link.from_port == "images" and lists.get(link.to_port) != 0 and takes_list(node, link.to_port, self.catalog):
                lists[link.to_port] = count(self.settled[link.from_node], self.catalog)
        return lists

    def _saved_game(self, node, links, trained):
        """An unknown page can replace the saved one, so only check a definite page and definite new wires."""
        ports = [port for port, text in trained.items() if text]
        if not ports or any(link.to_port == "game" and not self._is_sure(link) for link in links):
            return None
        page = brought_to("game", links, self.text_of)
        if page is UNKNOWN:
            return None
        start = as_url(node.fields.get("game")) if is_blank(page) else js_trim(page)
        return (start, ports) if has_saved_networks(start) else None

    def step(self, node):
        """What is known of a step, once the settings of all of them are."""
        graph, wires, (ready, later) = self.graph, self.wires, self.settled[node.id]
        fills = self._fills(node)
        links = [link for link in wires.inbound(node.id) if link not in fills]
        saved_game = None
        if node.type in ("game", "trainnet"):
            trained = {}
            for link in links:
                if not trained_port(node.type, link.to_port) or not self._is_sure(link):
                    continue
                source = graph.node(link.from_node)
                if source.type == "trainnet":
                    trained[link.to_port] = FROM_TRAINER
                elif source.type == "text" and self.text_of(link) is not UNKNOWN:
                    # A data input keeps spaces, even from an optional Text step.
                    trained[link.to_port] = text_field(source, "text")
            check_trained(node.type, trained)
            if node.type == "game":
                saved_game = self._saved_game(ready, links, trained)
        sources = {link.to_port: link for link in links}
        svg, media = {}, {}
        for port, link in sources.items():
            source = (link.from_node, link.from_port)
            held = _svg_from(graph, wires, source)
            if held:
                svg[port] = held
            if node.type in ("split", "compare"):
                text = self.text_of(link)
                media[port] = None if text is UNKNOWN else text or ""
            elif node.type == "music":
                text = brought_to(port, links, self.text_of)
                media[port] = None if text is UNKNOWN else text
            else:
                media[port] = _held_media(graph, wires, source, port)
        filled = {port: self._brings(link) and self._as_file(node, link) != "" for port, link in sources.items()}
        if node.type == "model3d":      # the ports show the sides of the saved model
            filled = move_views(filled, model_of(node), model_of(ready), self.catalog)
        ports = [port for port, is_filled in filled.items() if is_filled]
        if (node.type == "lipsync" and "model" not in later and model_of(ready) in _INLINE_AVATAR_AUDIO
                and "audio" in ports and not media.get("audio")):
            recording = self._written_to("audio", links)
            if is_data_url(recording):
                media["audio"] = recording
        if node.type in ("tvideo", "ivideo", "vedit") and "model" not in later and model_of(ready) == magixx.MODEL:
            # A text step can provide a known URL just as an upload can.
            magixx.check_references(ports, lambda port: media.get(port) or self._written_to(port, links))
        self._check_written_links(node, ports, links)
        return PlannedStep(ready, ports, filled.keys() - ports, later, media, svg, self._lists(ready, links),
                           self._speech_source(node)[0],
                           {link.from_port for link in wires.outbound(node.id)}, None, saved_game)


def check_steps(planner, steps):
    """Refuse what is certain to fail: no model, no media, too few options, too large a clip. A PlannedStep for each
    of the ``steps``."""
    graph, wires, planned = planner.graph, planner.wires, []
    for node in graph.nodes.values():
        with blamed(node):
            planner.refuse_answers(node)
    planner.settle()
    for node in steps:
        picture = (known_picture(node.id, planner.settled, wires, partial(_held_media, graph, wires), planner.catalog)
                   if node.type in ("mask", "qr") else None)
        with blamed(node):
            step = planner.step(node)
            check_motion_targets(step.node, graph, wires.inbound(node.id), planner.certain,
                                 effect_known="effect" not in step.later)
            check_design_sources(step.node, graph, wires.inbound(node.id), planner.certain)
            check_step(step.node, step.ports, step.later, planner.catalog, step.media, step.blank, step.lists, picture,
                       "text" in step.taken, step.spoken, planner.link_to(node), planner.meshes_to(node),
                       sources=partial(sources_of, graph, wires.inbound(node.id)),
                       sure_motion_port=partial(planner.sure_motion_port, node.id), taken=step.taken,
                       prompt_caps=planner.prompt_caps)
            planner.check_words(node)
            check_still_render(wires.inbound(node.id), planner.still_of, lambda link: True)
            _check_locked_inputs(step.node, {*step.ports, *step.blank, *step.later})
        held = (None if step.later & {"model", "modelOpts", "extraJson"}
                else held_too_large(step.node, step.media, planner.catalog))
        planned.append(step._replace(held=held))
    # A "run only if" that waits for a picture nobody makes would never let its step run.
    for node in graph.nodes.values():
        with blamed(node):
            check_pictures_planned([link for link in wires.arriving(node.id)
                                    if node.id in planner.certain or is_run_if(link)],
                                   planner.settled, lambda nid: display_name(graph.node(nid)), planner.catalog)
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


def check_programs(steps, catalog, deadline, cancel):
    """Refuse the run when a step that will run lacks a program. ``deadline`` and ``cancel`` as for check_films."""
    checked, stopped = set(), until(deadline, cancel)[0]
    games = [step for step in steps if step.saved_game]

    async def check_games(browser):
        from .makers import game_network_checker
        check = await game_network_checker(browser)
        for game in games:
            with blamed(game.node):
                await check(*game.saved_game)

    for step in steps:
        node = step.node
        shrinks = ("ffmpeg",) if step.held else ()
        for tool in (*shrinks, *needed_tools(node, step.ports, step.later, step.svg, step.blank, step.media.get("audio"),
                                             catalog, step.taken)):
            if tool in checked:
                continue
            checked.add(tool)
            try:
                if tool == SANDBOX and games:
                    check_tool(tool, display_name(node), stopped, probe=check_games)
                else:
                    check_tool(tool, display_name(node), stopped)
            except NanoodleError as error:
                if error.node_id is not None:
                    raise  # The browser may have checked several games.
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
    is_over, cancel_check = until(deadline, cancel)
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


def _check_joins(graph, order, wires, branches, brings=None):
    """Refuse inputs that are sure to get two values. Returns the ids of the steps that may not run. ``brings``: does a
    wire that is no yes or no open "run only if"? None when only the run can tell. It is there as soon as the inputs of
    the run have been read."""
    may_skip = conditional_nodes(graph, order, wires, brings or (lambda link: None))
    issues = static_competing_input_issues(graph, order, wires, branches, brings, may_skip)
    if issues:
        raise NanoodleError(issues[0], code="competing-input-wires")
    return may_skip


def _has_own_check(graph, wires, spec):
    """Is a missing prompt left to the check of the step? A list of shots can take its place, and whether it does, the entry
    of the model says. In a 3D step a picture that is given for the run can stand in for it."""
    return spec.field == "prompt" and (graph.node(spec.node_id).type == "model3d"
                                       or wires.fed(spec.node_id, "multi_prompt"))


def plan_run(graph, *, specs, unlisted, setting_specs, inputs, settings, catalog, base_url, is_last=False, prompt_caps=None):
    """Apply the caller's values to ``graph`` (a copy owned by this run) and check the whole run. Raises when it
    cannot work. ``is_last``: the model lists that were missing have been asked for."""
    check_structure(graph)
    # The order of these checks is that of the other executors, so that a graph with
    # several problems is refused for the same one.
    found = resolve_inputs(graph, specs, unlisted, inputs)
    if settings:
        _apply_settings(graph, SettingResolver(setting_specs, graph), settings)
    order, wires = topo_order(graph), graph.wires()
    branches = plan_branches(graph, order, wires)
    may_skip = _check_joins(graph, order, wires, branches)
    supplied = apply_inputs(graph, found)
    for node in graph.nodes.values():
        with blamed(node):
            tidy_fields(node, {link.to_port for link in field_wires(graph, node, wires.inbound(node.id))})
    for node in graph.nodes.values():
        if node.type == "mupload" and not wires.fed(node.id, "model"):
            with blamed(node):
                source = mesh_source(node.fields)
            # An empty value given for this run also takes the link away. A file has another name than the saved one.
            if any(spec.node_id == node.id for spec, _value in found):
                node.fields.pop("modelFile", None)
            else:
                node.fields["model"] = source
            node.fields["url"] = ""
    missing = apply_defaults(graph, specs, supplied)
    if any(map(is_run_if, wires.links)):    # now it is known which of them start at an input that was left empty
        may_skip = _check_joins(graph, order, wires, branches, partial(opens_run_if, graph=graph, wires=wires))
    _refuse_missing(graph, [spec for spec in missing if spec.node_id not in may_skip
                            and not _has_own_check(graph, wires, spec)])
    for node in graph.nodes.values():
        if not wires.fed(node.id, "timeoutMs"):
            with blamed(node):
                node.fields["timeoutMs"] = timeout_ms(node.fields.get("timeoutMs"), "node %s timeoutMs" % node.id)
    # The steps that will run unless an earlier one fails, and whose failure ends the run.
    steps = [node for node in graph.nodes.values()
             if node.id not in may_skip and node.fields.get("onError") != "skip"]
    planner = _Planner(graph, order, wires, {node.id for node in steps}, catalog, is_last, base_url, prompt_caps)
    planned = check_steps(planner, steps)
    check_avatar_sounds(graph, steps, wires, {spec.node_id for spec, _value in found})
    return Plan(graph, order, wires, planned, planner.missing())
