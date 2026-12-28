"""What is known before a run about the text wires into settings (wired_settings.py): the texts of Text, Choice and
Document inputs that no other step fills. So a wire that is sure to fail stops the run before anything is paid, and
the estimate knows the length that a Choice sets.
"""

from .catalog import MODEL3D_IMAGE_DEFAULT, MODEL_KINDS, catalog_item
from .documents import document_text
from .errors import NanoodleError
from .fields import choice_options, chosen_option, wired_text
from .graph import Node, field_wires
from .inputs import stored_field
from .model3d_request import is_mesh_link
from .models import current_model
from .music_files import brings_music_file
from .quiet_wires import is_quiet_text
from .setting_kit import setting_kit
from .setting_ports import is_setting_port, option_key
from .steps import model_of
from .voice_sample import is_unknown_sampler
from .wired_model import fit_wired_model
from .wired_settings import check_option_wire, check_switch_wire, fill_wired_settings, unread

# What only the run can tell.
UNKNOWN = object()


def sure_text(source, port, fields, is_filled):
    """What the step ``source`` with these ``fields`` brings on the wires of a port: None for an optional input that
    was left empty, which leaves a field alone (quiet_wires.py), and UNKNOWN when only the run can tell. The document
    of a Document input is its data: URL. ``is_filled``: another step fills it."""
    held = UNKNOWN
    if is_filled:
        return held
    if source.type == "text":
        held = fields.get("text")
    elif source.type == "choice":
        held = chosen_option(choice_options(fields.get("options")), fields.get("selected"))
    elif source.type == "dupload":
        held = fields.get("document")
        if port == "text":
            held = document_text(held)
            if held is None:
                return UNKNOWN
    if held is UNKNOWN:
        return held
    return None if is_quiet_text(source, port, held) else "" if held is None else wired_text(held)


def known_texts(graph, wires):
    """sure_text for the wires of this graph: a function of a link."""
    def text_of(link):
        source = graph.node(link.from_node)
        if source is None:      # only an estimate goes on without it
            return UNKNOWN
        return sure_text(source, link.from_port, source.fields, bool(wires.inbound(source.id)))
    return text_of


def brought_to(port, links, text_of):
    """What all these wires bring to a port, as sure_text says it. Which of two texts comes, only the run can tell."""
    # Two wires can bring the same one.
    texts = list({text: None for link in links if link.to_port == port and (text := text_of(link)) is not None})
    return None if not texts else texts[0] if len(texts) == 1 else UNKNOWN


def _setting_wires(ntype, links):
    return [link for link in links if is_setting_port(ntype, link.to_port)]


def refuse_unread(ntype, links, is_sure):
    """Refuse a wire that is sure to bring a text into a setting, when no list says what the model takes."""
    if any(map(is_sure, _setting_wires(ntype, links))):
        raise unread()


def planned_model(node, links, text_of):
    """The model that a step will run, or UNKNOWN when an earlier step still has to name it. ``links``: those into its
    fields."""
    named = brought_to("model", links, text_of)
    return model_of(node) if named is None else named if named is UNKNOWN else current_model(node.type, named)


def stored_settings(node, links):
    """The fields of a step with the saved values below these wires, read as they are without a wire."""
    return {**node.fields, **{link.to_port: stored_field(node, link.to_port)
                              for link in links if not option_key(link.to_port)}}


def lacks_list(ntype, model, links, catalog, counts):
    """Does this step wait for the list with its model? Without it nothing says how to read a text for a setting, or
    whether the model takes a voice sample, a picture or a video. The settings of a chat model are always the same.
    ``counts``: it matters how many pictures the step makes, how long the parts of its text or recording can be, or how to
    ask for a job or send the settings it holds."""
    kind = MODEL_KINDS.get(ntype)
    has_sample = ntype == "tts" and any(link.to_port == "audio" for link in links)
    if not kind or ntype == "llm" or not (
            counts or _setting_wires(ntype, links) or (has_sample and is_unknown_sampler(model, catalog))
            or brings_music_file(ntype, links)):
        return False
    if model is UNKNOWN:
        return not (catalog or {}).get(kind)
    model = model or (MODEL3D_IMAGE_DEFAULT if ntype == "model3d" else "")
    return model != "" and not catalog_item(catalog, kind, model)


def planned_settings(node, model, links, text_of, catalog):
    """(the fields of a step for this model with the texts that are known, the ports whose wire is settled that way).
    Raises for a wire that is sure to stop the step."""
    setting, texts = _setting_wires(node.type, links), {}
    known = {"model"} & {link.to_port for link in links}
    if not setting and not known:
        return node.fields, known
    ready = Node(node.id, node.type, {**stored_settings(node, setting), "model": model}, node.name)
    ready.fields, _not_sent = fit_wired_model(ready, node, catalog, {"model"})
    kit = setting_kit(ready, catalog)
    for port in dict.fromkeys(link.to_port for link in setting):
        key, text = option_key(port), brought_to(port, setting, text_of)
        if kit:
            check_option_wire(port, kit)
        # An option that only other models have is left out, whatever the text.
        if text is not UNKNOWN or (key and kit and key not in kit.entry.params):
            known.add(port)
        if text is not UNKNOWN and text is not None:
            texts[port] = text
    return fill_wired_settings(node.type, ready.fields, texts, kit), known


def refuse_answers(node, model, links, catalog):
    """Refuse one of these wires, which bring the yes or no of a step, when it goes into a switch of this model."""
    into = _setting_wires(node.type, links)
    ready = Node(node.id, node.type, {**node.fields, "model": model}, node.name)
    kit = setting_kit(ready, catalog) if into else None
    for link in into if kit else ():
        check_switch_wire(node.type, link.to_port, kit, ready.fields)


def with_known_settings(graph, catalog):
    """The steps of a graph for the estimate, by id, with the model and the settings that such inputs give them."""
    wires = graph.wires()
    text_of = known_texts(graph, wires)

    def filled(node):
        links = [link for link in field_wires(graph, node, wires.inbound(node.id))
                 if not is_mesh_link(node, link, lambda: text_of(link))]
        try:
            model = planned_model(node, links, text_of) if links else UNKNOWN
            if model is UNKNOWN:
                return node
            return Node(node.id, node.type, planned_settings(node, model, links, text_of, catalog)[0], node.name)
        except NanoodleError:       # the run says what is wrong. The price is then the one of the saved settings
            return node
    return {nid: filled(node) for nid, node in graph.nodes.items()}
