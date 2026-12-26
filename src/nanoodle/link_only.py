"""Inputs that take a public link and no file, because the provider opens the file itself. Which steps are sure to hand
on a file is known before a run, so a run that would stop at such an input stops before anything is paid.
"""

import re

from .audio_nodes import opens_track, typed_track
from .catalog import catalog_item
from .cleanvoice import CLEANVOICE_FILE
from .errors import NanoodleError
from .fields import number_of
from .linked_sound import CLIP_FILE, SONG_FILE
from .media import as_url
from .steps import model_of
from .video_reference import video_port_with_file

# Input step -> the field that holds its file.
_HOLDS = {"upload": "image", "aupload": "audio", "vupload": "video"}
# Steps that always make a new file here. What a model makes can be a link or a file, which shows only when it has run.
_MAKES_FILE = frozenset((
    "trim", "extractaudio", "mixaudio", "soundtrack", "combine", "overlayvideo", "vlettering", "vframes", "resize", "mask", "composite",
    "lettering", "qr", "draw2d", "build3d", "game", "render3d", "slice-3d", "sprite-stack-render", "depthshift",
    "videosound"))


def link_kind(value):
    """"https", "http" or "file" for what a wire brings, None when it says neither."""
    url = as_url(value)
    scheme = re.match("(https?|data|blob):", url, re.I) if isinstance(url, str) else None
    return scheme and (scheme[1].lower() if scheme[1][:1] in "hH" else "file")


def sure_links(graph, order, wires_to, is_pending, is_opened, is_joined):
    """What the wires of a graph are sure to bring, as a function of a step id and one of its ports: "file", "http" or
    "https", and None when only the run can tell or its wires differ. ``order`` has the steps, each after those it takes
    something from. ``wires_to(id)``: the wires into a step that bring something. ``is_pending(id, field)``: does a wire
    decide the field? ``is_opened(link)``: does a paid step get the file behind this link, because it leads to the
    user's own network? ``is_joined(node)``: does this Speech step join the sounds of a long text?"""
    made = {}

    def kind_of(held):      # an object is a texture recipe
        return "file" if isinstance(held, dict) or is_opened(held) else link_kind(held)

    def at(nid, port):
        if port == "url":
            return None if is_pending(nid, port) else kind_of(graph.node(nid).fields.get("url"))
        kinds = {made.get(link.from_node) for link in wires_to(nid) if link.to_port == port}
        return kinds.pop() if len(kinds) == 1 else None
    for nid in order:
        node, held = graph.node(nid), _HOLDS.get(graph.node(nid).type)
        if node.type in _MAKES_FILE or is_joined(node):
            made[nid] = "file"
        elif node.type == "trimvideo":      # a small MP4 that needs no cut goes on as it came, link included
            is_cut = not is_pending(nid, "start") and (number_of(node.fields.get("start")) or 0) >= 0.01
            made[nid] = "file" if is_cut or at(nid, "video") == "file" else None
        elif held and not is_pending(nid, held):
            made[nid] = kind_of(node.fields.get(held))
    return at


def check_links(node, ports, wired_fields, link, catalog):
    """Raise when a file comes where this step takes only a link. A voice sample: voice_sample.py. ``link(port)`` is
    what comes there, as link_kind says it."""
    if node.type == "cleanvoice":
        if link(next((port for port in ("audio", "video") if port in ports), "url")) == "file":
            raise NanoodleError(CLEANVOICE_FILE, code="invalid-input")
    elif node.type == "splitsong":
        if link("audio") == "file":
            raise NanoodleError(SONG_FILE, code="invalid-input")
    elif node.type == "videosound":
        if link("video") == "file":
            raise NanoodleError(CLIP_FILE, code="invalid-input")
    elif node.type == "remix" and not wired_fields & {"model", "extraJson"}:
        row = catalog_item(catalog, "audio", model_of(node))
        if opens_track(node, row) and typed_track(node) is None and link("audio") == "file":
            raise NanoodleError("This model needs a hosted track. Wire one from a Music step, or pick another model.",
                                code="unsupported-model-input")


def check_video_links(node, entry, opts, wired, link):
    """The same for the extra inputs of a video step with these options. ``wired``: the ports that bring something."""
    if node.type == "vedit" and "background" in wired:
        if (opts.get("output_format") or "mp4") != "mp4":
            raise NanoodleError("Choose MP4 to use a background image.", code="invalid-setting")
        if link("background") in ("file", "http"):
            raise NanoodleError("Use the sample background or connect an image with a public HTTPS URL.",
                                code="invalid-input")
    name = video_port_with_file(node.type, entry, opts, wired, lambda port: link(port) == "file")
    if name:
        raise NanoodleError("“%s” only takes a file with a public web link. Connect one made by another step, or pick "
                            "another model." % name, code="invalid-input")
