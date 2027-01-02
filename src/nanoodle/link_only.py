"""Inputs that take a public link and no file, because the provider opens the file itself. Which steps are sure to hand
on a file is known before a run, so a run that would stop at such an input stops before anything is paid.
"""

import re

from . import magixx
from .audio_nodes import opens_track, typed_track
from .catalog import catalog_item
from .cleanvoice import CLEANVOICE_FILE
from .decide import decide_mode
from .errors import NanoodleError
from .fields import number_of
from .graph import ART_GENERATORS, IMG_PORT_RE, MOTION_FILMS, PICTURE_STEPS
from .linked_sound import CLIP_FILE, SONG_FILE
from .media import as_url
from .steps import model_of, port_number
from .unset import js_trim
from .video_reference import video_port_with_file

# Input step -> the field that holds its file.
_HOLDS = {"upload": "image", "aupload": "audio", "vupload": "video", "mupload": "model"}
# Steps that always make a new file here. What a model makes can be a link or a file, which shows only when it has run.
_MAKES_FILE = frozenset((
    "trim", "extractaudio", "mixaudio", "soundtrack", "combine", "transitionvideo", "overlayvideo", "vlettering", "vframes", "resize", "mask", "composite",
    "lettering", "qr", "skeleton", "localskeleton", "moveset", "draw2d", "build3d", "trainnet", "animated", "facerig", "lipsync3d", "game", "render3d", "slice-3d", "sprite-stack-render", "depthshift",
    *MOTION_FILMS, *ART_GENERATORS,
    "videosound"))
# Some models of the steps that draw a picture answer with a link. The others answer with the picture itself.
_LINKS_RE = re.compile("recraft-ai/", re.I)
# What a wire can bring. An input that takes one of these takes every later one too. None: only the run can tell.
_KINDS = ("file", "http", "drawn", "https", None)


def _best_of(kinds):
    """The best that one of several wires brings."""
    return max(kinds, key=_KINDS.index, default=None)


def link_kind(value):
    """"https", "http" or "file" for what a wire brings, None when it says neither."""
    url = as_url(value)
    scheme = re.match("(https?|data|blob):", url, re.I) if isinstance(url, str) else None
    return scheme and (scheme[1].lower() if scheme[1][:1] in "hH" else "file")


def text_kind(text):
    """The same for a text that is known before the run, and "words" for one that is neither. The run trims it too."""
    return (link_kind(js_trim(text)) or "words") if text else None


def sure_links(order, settled, wires_to, is_opened, is_joined, is_sure):
    """What the wires of a graph are sure to bring, as a function of a step id and one of its ports: "file", "drawn" (the
    picture of a model), "http" or "https", and None when only the run can tell. Of several wires the best counts.
    ``order`` has the ids of the steps, each after those it takes something from, and ``settled`` the steps with their
    fields as far as they are known (picture_sets.Settled). ``wires_to(id)``: the wires into a step that bring something.
    ``is_opened(link)``: does a paid step get the file behind this link, because it leads to the user's own network?
    ``is_joined(node)``: does this Speech step join the sounds of a long text? ``is_sure(link)``: is this wire not left
    without a value by a run that goes on?"""
    made = {}

    def kind_of(held):      # an object is a texture recipe
        return "file" if isinstance(held, dict) or is_opened(held) else link_kind(held)

    def best(links):
        return _best_of([None if link.from_port in ("text", "yes", "no") else made.get(link.from_node) for link in links])

    def at(nid, port):
        if port == "url":
            return None if port in settled[nid].later else kind_of(settled[nid].node.fields.get("url"))
        return best([link for link in wires_to(nid) if link.to_port == port])

    def handed_on(nid):
        """The pictures that a Decide can hand on: any one to pick from, else the first that comes."""
        pictures = sorted((link for link in wires_to(nid) if IMG_PORT_RE.match(link.to_port)),
                          key=lambda link: port_number(link.to_port))
        if "mode" in settled[nid].later or decide_mode(settled[nid].node.fields) == "pick":
            return pictures
        first = next((i for i, link in enumerate(pictures, 1) if is_sure(link)), None)
        return pictures[:first]
    for nid in order:
        node, later = settled[nid]
        held = _HOLDS.get(node.type)
        if node.type in _MAKES_FILE or is_joined(node):
            made[nid] = "file"
        elif node.type in PICTURE_STEPS:
            made[nid] = None if "model" in later or _LINKS_RE.match(model_of(node)) else "drawn"
        elif node.type == "decide":
            made[nid] = best(handed_on(nid))
        elif node.type == "trimvideo":      # a small MP4 that needs no cut goes on as it came, link included
            is_cut = "start" not in later and (number_of(node.fields.get("start")) or 0) >= 0.01
            made[nid] = "file" if is_cut or at(nid, "video") == "file" else None
        elif held and held not in later:
            made[nid] = kind_of(node.fields.get(held))
    return at


def check_links(node, ports, wired_fields, link, catalog):
    """Raise when a file comes where this step takes only a link. A voice sample: voice_sample.py. Music: music_files.py.
    ``link(port)`` is what comes there, as sure_links says it."""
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
    if entry.id == magixx.MODEL:
        return magixx.check_links(wired, link)
    if node.type == "vedit" and "background" in wired:
        if (opts.get("output_format") or "mp4") != "mp4":
            raise NanoodleError("Choose MP4 to use a background image.", code="invalid-setting")
        if link("background") in ("file", "http", "drawn"):
            raise NanoodleError("Use the sample background or connect an image with a public HTTPS URL.",
                                code="invalid-input")
    name = video_port_with_file(node.type, entry, opts, wired, lambda port: link(port) == "file")
    if name:
        raise NanoodleError("“%s” only takes a file with a public web link. Connect one made by another step, or pick "
                            "another model." % name, code="invalid-input")
