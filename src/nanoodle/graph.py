"""Graph loading, materialization (aliases / migrations) and topological order.

Mirrors the loader semantics of the nanoodle editor (applyGraphData) and the
exported-app runtime (play.html RUNTIME_JS runGraph step 1).
"""

import math
import re

from .branches import is_run_if, plan_branches, takes_run_if
from .errors import LoadWarning, NanoodleError
from .fields import is_deep, is_true, json_text, number_of, strict_json
from .media import is_data_url
from .models import RETIRED_DECIDE_MODELS, current_model
from .public_link import saved_link
from .setting_ports import is_setting_port
from .shared_inputs import static_competing_input_issues
from .split_text import split_names
from .texture_recipe import texture_recipe
from .unset import js_string, js_trim

# Dynamic input-port families (SPEC-engine execution step 4).
IMG_PORT_RE = re.compile(r"^img[0-9]*\Z")        # llm vision slots, decide candidates
EDIT_IMG_RE = re.compile(r"^image[0-9]*\Z")      # edit multi-reference: image, image2, ...
VID_PORT_RE = re.compile(r"^vid[0-9]*\Z")        # combine clips
# A game's own networks from Train Network: trained, trained2, …
TRAINED_PORT_RE = re.compile(r"^trained[0-9]*\Z")
CLIP_PORT_RE = re.compile(r"^clip[0-9]*\Z")      # combine clips (spec alias)
SOUND_PORT_RE = re.compile(r"^audio[0-9]*\Z")    # mixaudio sounds
REF_PORT_RE = re.compile(r"^ref[0-9]*\Z")        # reference pictures of the video steps
REF_VIDEO_PORT_RE = re.compile(r"^refvideo[0-9]*\Z")
REF_AUDIO_PORT_RE = re.compile(r"^refaudio[0-9]*\Z")
KEYFRAME_PORT_RE = re.compile(r"^keyframe[0-9]*\Z")   # pictures of a Video edit step, each for one moment of the clip
MIDDLE_PORT_RE = re.compile(r"^middle[0-9]*\Z")   # pictures of an Image→Video step between the first and the last one
VIEW_PORT_RE = re.compile(r"^image(?:[2-9]|[1-9][0-9]+)\Z")   # model3d: further views after image
MESH_PORT_RE = re.compile(r"^mesh[0-9]*\Z")      # a game's 3D models: `model` is the chat model
MAX_FRAMES = 48
_FRAME_PORT_INDEX = {"frame%d" % i: i for i in range(1, MAX_FRAMES + 1)}


PICTURE_STEPS = ("image", "edit", "inpaint")
_PICTURE_PORT_RE = re.compile(r"picture([1-9][0-9]?)")


def picture_number(ntype, port):
    """Which picture of its set this output of a step is: 1 to 99, or 0 for another output."""
    found = _PICTURE_PORT_RE.fullmatch(port) if ntype in PICTURE_STEPS else None
    return int(found[1]) if found else 0


def wired_frames_floor(wires, node_id):
    """Highest supported frameN port wired OUT of a vframes node, at least 1.

    fields.frames is shape-affecting: run() emits frame1..frameN and downstream
    links read fixed frameK ports. A count below the highest wired port starves
    consumers mid-run (after upstream paid steps). Mirrors play.html
    wiredFramesFloor. ``wires`` is a WireIndex, or the Graph for a single question.
    """
    return max((_FRAME_PORT_INDEX.get(link.from_port, 1) for link in wires.outbound(node_id)), default=1)


def frame_count(fields, wires, node_id):
    """How many frames a vframes node emits: the setting (1 when unset), never fewer than are wired."""
    asked = number_of(fields.get("frames"))
    return max(1, min(MAX_FRAMES, int(asked or 1)), wired_frames_floor(wires, node_id))


def ensure_wired_frames(fields, wires, node_id):
    """Keep every wired frame reachable. Leave any other out-of-range request for validation."""
    floor = wired_frames_floor(wires, node_id)
    if floor > max(1, number_of(fields.get("frames")) or 1):
        fields["frames"] = floor


_REFERENCES = [REF_PORT_RE, REF_VIDEO_PORT_RE, REF_AUDIO_PORT_RE]
_PEOPLE = ["presenter_image", "presenter_audio", "guest_image", "guest_audio"]
_STEMS = ("vocals", "drums", "bass", "guitar", "piano", "other")

# Local steps that write recipes for Game. Only Game asks a chat model to use one.
GAME_NETWORKS = {"collisionnet": "collision", "effectsnet": "effects", "steeringnet": "steering", "voicenet": "voice"}
NETWORK_PORTS = {port: kind for kind, port in GAME_NETWORKS.items()}

# Node type registry. outputs = [(port, kind)] with the PRIMARY port first.
# extra_source_ports can be wired but don't change how terminal outputs are derived. The picture steps also have
# picture1 to picture99 (picture_number).
# static = declared input port names; dynamic = port-name regexes.
# network nodes need an API key.
# A video step lists every input a model can add to it. Which of them a model takes is in video_reference.py.
NODE_TYPES = {
    "text":       {"title": "Text",             "outputs": [("text", "text")]},
    "upload":     {"title": "Image input",      "outputs": [("image", "image")]},
    "aupload":    {"title": "Audio input",      "outputs": [("audio", "audio")]},
    "vupload":    {"title": "Video input",      "outputs": [("video", "video")]},
    "mupload":    {"title": "3D input",         "outputs": [("model", "model3d")]},
    "dupload":    {"title": "Document input",   "outputs": [("document", "document"), ("text", "text")]},
    "choice":     {"title": "Choice",           "outputs": [("text", "text")]},
    "join":       {"title": "Join",             "outputs": [("text", "text")], "static": ["a", "b"]},
    # An output for each of its names, see outputs_of.
    "split":      {"title": "Split text",       "outputs": [], "static": ["text"]},
    # The text comes out of one of the two.
    "compare":    {"title": "Compare",          "outputs": [("yes", "text"), ("no", "text")], "static": ["text"]},
    "llm":        {"title": "LLM",              "outputs": [("text", "text")], "static": ["audio", "video", "document"],
                   "dynamic": [IMG_PORT_RE], "network": True},
    "collisionnet": {"title": "Collision Network", "outputs": [("network", "text")]},
    "effectsnet": {"title": "Effects Network", "outputs": [("network", "text")]},
    "steeringnet": {"title": "Steering Network", "outputs": [("network", "text")]},
    # 🎮 Steps in which a chat model writes a program and repairs it (makers.py). The first output of a game is
    # one web page. image, image2, …: pictures to use, or for the other two what it should look like.
    "voicenet": {"title": "Voice Network", "outputs": [("network", "text")]},
    "game":       {"title": "Game",             "outputs": [("game", "game"), ("image", "image"), ("map", "image"), ("cast", "image"), ("report", "text")],
                   "static": ["game", "audio", *NETWORK_PORTS], "dynamic": [EDIT_IMG_RE, MESH_PORT_RE, VID_PORT_RE, TRAINED_PORT_RE], "network": True},
    "draw2d":     {"title": "Draw 2D",          "outputs": [("image", "image"), ("sheet", "image"), ("layout", "text"), ("report", "text")],
                   "static": ["drawing"], "dynamic": [EDIT_IMG_RE], "network": True},
    "skeleton":   {"title": "Skeleton",         "outputs": [("model", "model3d"), ("image", "image"), ("sheet", "image"), ("report", "text")],
                   "static": ["mesh"], "network": True},
    "localskeleton": {"title": "Local Skeleton", "outputs": [("model", "model3d"), ("image", "image"), ("sheet", "image"), ("report", "text")],
                      "static": ["mesh"]},
    "moveset":    {"title": "Moveset",          "outputs": [("model", "model3d"), ("image", "image"), ("sheet", "image"), ("report", "text")],
                   "static": ["mesh"]},
    "build3d":    {"title": "Build 3D",         "outputs": [("model", "model3d"), ("image", "image"), ("sheet", "image"), ("report", "text")],
                   "static": ["mesh"], "dynamic": [EDIT_IMG_RE], "network": True},
    # A network that learns from a model's examples, on this computer. It draws for a Game.
    "trainnet":   {"title": "Train Network",    "outputs": [("network", "text"), ("preview", "game"), ("image", "image"), ("sheet", "image"), ("guide", "text"),
                                                           ("report", "text")], "static": ["network"], "dynamic": [EDIT_IMG_RE], "network": True},
    "facerig":    {"title": "Face Rig",         "outputs": [("model", "model3d"), ("image", "image"), ("sheet", "image"), ("controls", "text"), ("report", "text")],
                   "static": ["mesh"], "network": True},
    "lipsync3d":  {"title": "Lip Sync 3D",      "outputs": [("model", "model3d"), ("image", "image"), ("sheet", "image"), ("controls", "text"), ("report", "text"),
                                                           ("audio", "audio"), ("cues", "text")], "static": ["mesh", "audio"]},
    "animated":   {"title": "Animated",         "outputs": [("model", "model3d"), ("image", "image"), ("sheet", "image"), ("report", "text")],
                   "static": ["mesh"], "dynamic": [EDIT_IMG_RE], "network": True},
    # Art Director edits one design plan. Only the local generators see the palette image.
    "artdirector": {"title": "Art Director", "outputs": [("plan", "text")], "network": True},
    "spellforge": {"title": "Spell Forge", "static": ["image"],
                   "outputs": [("image", "image"), ("sheet", "image"), ("layout", "text"),
                               ("plan", "text"), ("report", "text")]},
    "livingworlds": {"title": "Living Worlds", "static": ["image"],
                     "outputs": [("model", "model3d"), ("image", "image"), ("sheet", "image"),
                                 ("map", "text"), ("plan", "text"), ("report", "text")]},
    "motiondirector": {"title": "Motion director", "outputs": [("text", "text")], "network": True},
    "particles":  {"title": "Particle backdrop", "outputs": [("video", "video")], "static": ["background"]},
    "animate2d":  {"title": "Animate 2D",       "outputs": [("video", "video")], "static": ["image", "background"]},
    "transitionimage": {"title": "Transition image", "outputs": [("video", "video")], "static": ["image", "image2"]},
    "image":      {"title": "Image",            "outputs": [("image", "image")],
                   "extra_source_ports": ("images",), "network": True},
    "edit":       {"title": "Edit",             "outputs": [("image", "image")],
                   "extra_source_ports": ("images", "layers"),
                   "dynamic": [EDIT_IMG_RE], "network": True},
    "inpaint":    {"title": "Inpaint",          "outputs": [("image", "image")],
                   "extra_source_ports": ("images", "layers"),
                   "static": ["image", "mask"], "network": True},
    "slice-3d": {"title": "Slice 3D", "static": ["model", "paletteImage"],
                "outputs": [("sheet", "image"), ("layout", "text"), ("image", "image")]},
    "render3d": {"title": "Render 3D", "static": ["model"],
                 "outputs": [("image", "image"), ("video", "video")]},
    "sprite-stack-render": {"title": "Sprite stack render", "static": ["sheet"],
                            "outputs": [("image", "image"), ("video", "video")]},
    "resize":     {"title": "Resize / crop",    "outputs": [("image", "image")],
                   "static": ["image"]},
    "composite":  {"title": "Composite images", "outputs": [("image", "image")],
                   "dynamic": [EDIT_IMG_RE]},
    "mask":       {"title": "Mask",             "outputs": [("image", "image")],
                   "static": ["image"]},
    "qr":         {"title": "QR code",          "outputs": [("image", "image")],
                   "static": ["image", "material", "background"]},
    "lettering":  {"title": "Lettering",        "outputs": [("image", "image")],
                   "static": ["material", "background"]},
    "vlettering": {"title": "Video lettering",  "outputs": [("video", "video")],
                   "static": ["video", "background", "audio", "material"]},
    "depthshift": {"title": "Depth Shift",      "outputs": [("video", "video")],
                   "static": ["image", "depth"]},
    "vision":     {"title": "Vision",           "outputs": [("text", "text")],
                   "static": ["image"], "network": True},
    # ⚖️ Decide: text in + img1… candidates (IMG_PORT_RE); text out (the answer) + image out
    # (pick: the winner; otherwise the first wired image, passed through)
    "decide":     {"title": "Decide",           "outputs": [("text", "text"), ("image", "image")],
                   "extra_source_ports": ("decision", "yes", "no"),
                   "static": ["text"], "dynamic": [IMG_PORT_RE], "network": True},
    "tvideo":     {"title": "Text→Video",       "outputs": [("video", "video"), ("matte", "video"), ("cutout", "video"), ("assets", "text")],
                   "static": [*_PEOPLE, "background_music", "multi_prompt", "keyframes"], "dynamic": _REFERENCES, "network": True},
    "ivideo":     {"title": "Image→Video",      "outputs": [("video", "video"), ("matte", "video"), ("cutout", "video"), ("assets", "text")],
                   "static": ["image", "endframe", "multi_prompt", "element_list", "keyframes"],
                   "dynamic": [*_REFERENCES, MIDDLE_PORT_RE], "network": True},
    # 🧊 3D: the prompt is a field override. ``reference`` is a texture, style or mask picture.
    "model3d":    {"title": "3D model",         "outputs": [("model", "model3d"), ("depth", "image"), ("normals", "image"), ("mask", "image"), ("points", "model3d"), ("text", "text"), ("assets", "text")],
                   "static": ["image", "model", "reference"], "dynamic": [VIEW_PORT_RE], "network": True},
    "vedit":      {"title": "Video edit",       "outputs": [("video", "video"), ("matte", "video"), ("cutout", "video"), ("assets", "text")],
                   "static": ["video", "image", "background", "endframe", "audio", "look", *_PEOPLE, "background_music"],
                   "dynamic": [*_REFERENCES, KEYFRAME_PORT_RE], "network": True},
    "vframes":    {"title": "Video → frames",   "outputs": [("frame1", "image")],
                   "static": ["video"]},
    "combine":    {"title": "Combine videos",   "outputs": [("video", "video")],
                   "dynamic": [VID_PORT_RE, CLIP_PORT_RE]},
    "soundtrack": {"title": "Soundtrack",       "outputs": [("video", "video")],
                   "static": ["video", "audio"]},
    "lipsync":    {"title": "Avatar / lipsync", "outputs": [("video", "video")],
                   "static": ["image", "audio", "audio2"], "network": True},
    "music":      {"title": "Music",            "outputs": [("audio", "audio")],
                   "static": ["image", "video"], "network": True},
    "remix":      {"title": "Remix audio",      "outputs": [("audio", "audio")],
                   "static": ["audio"], "network": True},
    "tts":        {"title": "Speech",           "outputs": [("audio", "audio")],
                   "static": ["audio"], "network": True},
    "trim":       {"title": "Trim audio",       "outputs": [("audio", "audio")],
                   "static": ["audio"]},
    "mixaudio":   {"title": "Mix audio",        "outputs": [("audio", "audio")],
                   "dynamic": [SOUND_PORT_RE]},
    "trimvideo":  {"title": "Trim video",       "outputs": [("video", "video")],
                   "static": ["video"]},
    "transitionvideo": {"title": "Transition video", "outputs": [("video", "video")],
                        "static": ["video", "video2"]},
    "overlayvideo": {"title": "Overlay video",  "outputs": [("video", "video")],
                     "static": ["video", "top"]},
    "extractaudio": {"title": "Extract audio",  "outputs": [("audio", "audio")],
                     "static": ["video"]},
    "transcribe": {"title": "Transcribe",       "outputs": [("text", "text")],
                   "static": ["audio"], "network": True},
    # 🎧 Clean voice: audio OR video in, cleaned audio out. NanoGPT downloads a public URL.
    "cleanvoice": {"title": "Clean voice",      "outputs": [("audio", "audio")],
                   "static": ["audio", "video"], "network": True},
    "splitsong":  {"title": "Split song",       "outputs": [(stem, "audio") for stem in _STEMS],
                   "static": ["audio"], "network": True},
    "videosound": {"title": "Sound for video",  "outputs": [("video", "video"), ("audio", "audio")],
                   "static": ["video"], "network": True},
    # 🔌 Custom endpoint: url/mode stay in the input dict (a Choice path joins the host).
    # Not a NanoGPT call — network is false so an endpoint-only graph needs no API key.
    "endpoint":   {"title": "Custom endpoint",  "outputs": [("text", "text")],
                   "extra_source_ports": ("image", "images", "video", "audio"),
                   "static": ["text", "image", "audio", "video", "url", "mode"]},
    "comment":    {"title": "Comment",          "outputs": [], "note": True},
}

# Makers that need a model and those that only render locally share the same runner.
ART_GENERATORS = ("spellforge", "livingworlds")
ART_STEPS = (*ART_GENERATORS, "artdirector")
CHAT_MAKERS = ("skeleton", "game", "draw2d", "build3d", "trainnet", "animated", "facerig", "artdirector")
MAKER_TYPES = (*CHAT_MAKERS, "localskeleton", "moveset", "lipsync3d", *ART_GENERATORS)
IMAGE_TRANSITIONS = ("particlemorph", "inktransition")
DIRECTOR_TARGETS = ("animate2d", *IMAGE_TRANSITIONS)
MOTION_FILMS = ("particles", "animate2d", "transitionimage")
MOTION_STEPS = (*MOTION_FILMS, "motiondirector")

# Field overrides consumed by the SDK runners. Keep their wireability independent
# of stored values and modes: for example a Choice can set a downstream model.
_LORA_FIELDS = ("loras", "loraUrl", "loraStrength")
_IMAGE_FIELDS = ("model", "prompt", "size", "seed", "modelOpts", "customCivitaiAir", "aspect",
                 "negativePrompt", *_LORA_FIELDS)
_VIDEO_FIELDS = ("model", "prompt", "size", "resolution", "aspect", "duration", "fps", "num_samples", "modelOpts")
_AUDIO_FIELDS = ("model", "prompt", "response_format", "extraJson")
_MAKER_FIELDS = ("model", "prompt", "rounds", "reasoningEffort")
_PARTICLE_FIELDS = ("effect", "density", "cycles", "seed", "aspect", "duration")
_TRANSITION_FIELDS = ("playback", "hold", "duration", "aspect", "seed", "plan")
_WIRE_FIELDS = {
    "text": ("text",),
    "upload": ("image", "optional"),
    "aupload": ("audio", "optional"),
    "vupload": ("video", "optional"),
    "mupload": ("model", "optional"),
    "dupload": ("document", "optional"),
    "choice": ("options", "selected"),
    "join": ("sep",),
    "split": ("missing",),
    "compare": ("value",),      # a wired "op" that names none of the ways would count as "at least"
    "llm": ("model", "prompt", "system", "temperature", "maxTokens", "format",
            "reasoningEffort", "showThinking"),
    **dict.fromkeys(GAME_NETWORKS, ("style", "strength", "seed")),
    **dict.fromkeys(MAKER_TYPES, _MAKER_FIELDS),
    "facerig": ("model", "prompt", "reasoningEffort"),
    "voicenet": ("speaker", "delivery", "pace", "pronunciations", "cast"),
    "lipsync3d": ("mode", "take", "strength", "expression", "blink", "dialogue", "cues"),
    "animated": (*_MAKER_FIELDS, "clip", "duration", "loop"),
    "trainnet": (*_MAKER_FIELDS, "training"),
    "artdirector": ("model", "prompt", "plan"),
    "spellforge": ("spell", "blendWith", "blend", "intensity", "seed", "duration", "frames", "color", "plan"),
    "livingworlds": ("biome", "seed", "relief", "forest", "village", "river", "color", "plan"),
    "skeleton": ("model", "prompt"),
    "localskeleton": ("prompt",),
    "moveset": ("moves", "take", "speed"),
    "particles": _PARTICLE_FIELDS,
    "animate2d": (*_PARTICLE_FIELDS, "path", "size", "travel", "backdrop", "color", "plan", "layout", "clip"),
    "transitionimage": ("effect", "mode", "morphFit", "word", "scatter", "backdrop", "direction", "detail", "fit", "color",
                        *_TRANSITION_FIELDS),
    "motiondirector": ("model", "prompt", "plan"),
    "image": (*_IMAGE_FIELDS, "variations", "sel", "steps", "guidance", "promptExpansion"),
    "edit": (*_IMAGE_FIELDS, "variations"),
    "inpaint": (*_IMAGE_FIELDS, "variations"),
    "slice-3d": ("preset", "clip", "frames", "slices", "resolution", "palette", "outline", "upAxis"),
    "render3d": ("mode", "azimuth", "elevation", "distance", "width", "height", "background",
                 "clipAxis", "clipPos", "clipSweep", "explode", "isolate", "animClip", "animTime",
                 "turntable", "duration", "fps"),
    "sprite-stack-render": ("yaw", "pitch", "spacing", "scale", "turntable", "fps", "duration",
                            "yawStart", "yawEnd"),
    "resize": ("mode", "width", "height", "focusX", "focusY"),
    "composite": ("layout", "scale", "x", "y", "gap", "background"),
    "mask": ("from", "level", "grow", "invert"),
    "qr": ("text", "look", "codeTexture", "codeColor", "backTexture", "backColor", "place"),
    "lettering": ("text", "font", "finish", "color", "backing", "backgroundColor", "shape", "x", "y"),
    "vlettering": ("text", "finish", "font", "color", "backgroundColor", "size", "place", "start", "ending", "aspect",
                   "duration", "x", "y"),
    "depthshift": ("shiftX", "shiftY", "frames", "fps"),
    "vision": ("model", "q"),
    "decide": ("model", "mode", "question", "options", "levels", "gate"),  # branching is authored
    "tvideo": (*_VIDEO_FIELDS, *_LORA_FIELDS),
    "ivideo": (*_VIDEO_FIELDS, *_LORA_FIELDS),
    "vedit": (*_VIDEO_FIELDS, *_LORA_FIELDS),
    "lipsync": _VIDEO_FIELDS,
    "model3d": ("model", "prompt", "modelOpts"),
    "vframes": ("frames", "gap", "dir", "stride", "startSec", "endSec"),
    "combine": ("dedup",),
    "soundtrack": ("loop", "keepSound", "videoVolume", "audioVolume"),
    "mixaudio": ("mode",),
    "trimvideo": ("start", "length", "size"),
    "transitionvideo": ("effect", "duration"),
    "overlayvideo": ("place", "x", "y", "scale", "fitInside", "start", "ending", "sound"),
    "music": (*_AUDIO_FIELDS, "lyrics", "instrumental", "duration", "num_samples", "negative_prompt", "seed"),
    "remix": (*_AUDIO_FIELDS, "lyrics", "duration", "music_mode", "strength", "repainting_start", "repainting_end"),
    "tts": (*_AUDIO_FIELDS, "voice", "language", "speed", "instructions"),
    "trim": ("start", "length"),
    "extractaudio": ("start", "length"),
    "transcribe": ("model", "language", "output", "url"),
    "cleanvoice": ("model", "url"),
    "splitsong": ("model",),
    "videosound": ("model", "prompt"),
    "endpoint": ("model", "auth", "prompt", "system", "size"),
}

# Kept for import compatibility; empty — local media ops are implemented (need ffmpeg).
UNSUPPORTED_TYPES = tuple(t for t, s in NODE_TYPES.items() if s.get("unsupported"))


class Node(object):
    __slots__ = ("id", "type", "fields", "name")

    def __init__(self, id, type, fields, name=None):
        self.id = id
        self.type = type
        self.fields = fields
        self.name = name

    def spec(self):
        return NODE_TYPES.get(self.type, {})


class Link(object):
    __slots__ = ("id", "from_node", "from_port", "to_node", "to_port")

    def __init__(self, id, from_node, from_port, to_node, to_port):
        self.id = id
        self.from_node = from_node
        self.from_port = from_port
        self.to_node = to_node
        self.to_port = to_port


class Graph(object):
    def __init__(self, nodes, links, warnings):
        self.nodes = nodes          # ordered dict id -> Node
        self.links = links          # list of Link
        self.warnings = warnings    # list of str
        # A run sets this on its own copy once every wire has passed wire_problem.
        self.wires_checked = False

    def node(self, node_id):
        try:
            return self.nodes.get(node_id)
        except TypeError:
            return None

    def valid_links(self):
        """Links that count for inspection and estimation. Run validates every link."""
        if self.wires_checked:
            return iter(self.links)
        return (link for link in self.links if not wire_issue(self, link))

    def wires(self):
        """The valid wires, indexed. Take one index for questions about many nodes:
        the methods below read every link of the graph for a single answer."""
        return WireIndex(self.valid_links())

    def inbound(self, node_id):
        return self.wires().inbound(node_id)

    def outbound(self, node_id):
        return self.wires().outbound(node_id)

    def port_is_fed(self, node_id, port):     # kept for callers; the library asks one WireIndex
        return self.wires().fed(node_id, port)


class WireIndex(object):
    """Wires by the node they enter and leave, in link order."""

    __slots__ = ("links", "_arriving", "_into", "_from", "_fed")

    def __init__(self, links):
        self.links = list(links)
        self._arriving = {}
        self._into = {}
        self._from = {}
        self._fed = set()
        for link in self.links:
            self._arriving.setdefault(link.to_node, []).append(link)
            if not is_run_if(link):
                self._into.setdefault(link.to_node, []).append(link)
            self._from.setdefault(link.from_node, []).append(link)
            self._fed.add((link.to_node, link.to_port))

    def arriving(self, node_id):
        """All wires into a node, also those that only say whether it runs."""
        return self._arriving.get(node_id, [])

    def inbound(self, node_id):
        """The wires that bring a node something."""
        return self._into.get(node_id, [])

    def outbound(self, node_id):
        return self._from.get(node_id, [])

    def fed(self, node_id, port):
        return (node_id, port) in self._fed


def optional_node(node):
    """Author-marked optional node: the editor's "optional" checkbox on an input node.

    ``fields.optional`` makes every input the node surfaces skippable — the run proceeds
    and the node yields an empty value instead of failing. It is serialized inside fields,
    so it survives save / share / materialize with zero format changes. Mirrors
    nanoodle-js graph.mjs optionalNode.
    """
    if node is None:
        return False
    fields = node.get("fields") if isinstance(node, dict) else getattr(node, "fields", None)
    return is_true((fields or {}).get("optional"))


def locked_node(node):
    """Whether the author locked the node's fields against user overrides."""
    return is_true(node.fields.get("locked"))


def own_name(node):
    """The author's own name for a step, trimmed, or None."""
    return js_trim(str(node.name or "")) or None


def display_name(node):
    """node.name (trimmed) -> type title -> type -> '?' (play.html displayName)."""
    if node is None:
        return "?"
    if own_name(node):
        return own_name(node)
    spec = NODE_TYPES.get(node.type)
    if spec and spec.get("title"):
        return spec["title"]
    return node.type or "?"


def outputs_of(node):
    """The outputs of a step as [(port, kind)], its main one first. Those of a Split text step are called like what
    it takes."""
    if node.type == "split":
        return [(name, "text") for name in split_names(node.fields)]
    return node.spec().get("outputs", [])


def output_ports(ntype, ports):
    """(name, kind) of the output ``ports`` of a node type."""
    kinds = dict((NODE_TYPES.get(ntype) or {}).get("outputs", ()))
    if ntype in ("vframes", "split"):
        return [(port, "image" if ntype == "vframes" else "text") for port in ports]
    # A Custom endpoint names its one port after the kind.
    return [(port, kinds.get(port, port)) for port in ports]


def is_input_port(node, port):
    spec = node.spec()
    return isinstance(port, str) and (port in spec.get("static", ())
                                      or any(rx.fullmatch(port) for rx in spec.get("dynamic", ())))


def _is_source_port(source, port):
    """Whether the type declares the port, independent of what a run emits."""
    spec = source.spec()
    return (any(name == port for name, _ in outputs_of(source))
            or port in spec.get("extra_source_ports", ()) or picture_number(source.type, port) > 0
            or (source.type == "model3d" and re.fullmatch(r"model(?:[2-9]|[1-9][0-9]+)", port) is not None)
            or (source.type == "vframes" and port in _FRAME_PORT_INDEX))


def is_field_target(node, port):
    """Whether a wire to ``port`` replaces that field of the node."""
    return (port in _WIRE_FIELDS.get(node.type, ()) or is_setting_port(node.type, port)
            or (port == "timeoutMs" and not node.spec().get("note")))


def sources_of(graph, links, port):
    """Source node, output port and type for checking a paired sprite sheet and layout."""
    return [(link.from_node, link.from_port, graph.node(link.from_node).type)
            for link in links if link.to_port == port]


def _wrong_motion_wire(source, target, link):
    """Keep a file out of a paid prompt, even in hand-written graphs."""
    if target.type not in (*GAME_NETWORKS, *MOTION_STEPS, *ART_STEPS, "skeleton", "localskeleton", "moveset", "transitionvideo", "animated", "facerig", "lipsync3d") or is_run_if(link):
        return None
    port = link.from_port
    kind = dict(outputs_of(source)).get(port)
    if kind is None:
        if source.type == "endpoint":
            kind = "image" if port == "images" else port
        elif port in ("decision", "yes", "no"):
            kind = "text"
        elif re.fullmatch(r"images|layers|picture[1-9][0-9]?|frame[1-9][0-9]*", port):
            kind = "image"
    if target.type in GAME_NETWORKS:
        return None if kind == "text" else "Connect text to this network setting."
    if target.type in ART_STEPS:
        if link.to_port == "image":
            return None if kind == "image" else "Connect a picture to Palette image."
        return None if kind == "text" else "Connect text to this design setting."
    if target.type in ("animated", "facerig", "lipsync3d"):
        if link.to_port == "audio":
            return None if kind == "audio" else "Connect a voice to Lip Sync 3D."
        if link.to_port == "mesh":
            model = kind == "model3d" or (source.type == "model3d" and re.fullmatch(r"model[0-9]+", port))
            if model:
                return None
            return {"animated": "Connect a GLB model to Animated.", "facerig": "Connect a GLB model to Face Rig.",
                    "lipsync3d": "Connect a face rig to Lip Sync 3D."}[target.type]
        if EDIT_IMG_RE.fullmatch(link.to_port):
            return None if kind == "image" else "Connect a picture to this animation input."
    if target.type in ("skeleton", "localskeleton", "moveset"):
        if link.to_port == "mesh":
            model = kind == "model3d" or (source.type == "model3d" and re.fullmatch(r"model[0-9]+", port))
            return None if model else "Connect a GLB model to this character input."
        return None if kind == "text" else "Connect text to this character setting."
    if target.type == "transitionvideo":
        video = link.to_port in ("video", "video2")
        if kind != ("video" if video else "text"):
            return "Connect a video to this clip input." if video else "Connect text to this transition setting."
        return None
    if link.to_port in ("image", "image2", "background"):
        if kind != "image":
            return "Connect a picture to this animation input."
    elif kind != "text":
        return "Connect a text output to this motion setting."
    return None


def wire_problem(graph, link):
    """The first structural problem of a wire kept for inspection as (code, message), or None."""
    source, target = graph.node(link.from_node), graph.node(link.to_node)
    src, dst = ("(missing)" if nid is None else nid for nid in (link.from_node, link.to_node))
    port = link.to_port
    wire = f"wire {src}.{link.from_port} → {dst}.{port}"
    if source is None:
        return "missing-wire-node", (f'Wire to node "{dst}" references missing source node "{src}". '
                                     'Reconnect or remove the wire.')
    if target is None:
        return "missing-wire-node", (f'Wire from node "{src}" references missing target node "{dst}". '
                                     'Reconnect or remove the wire.')
    if source.type in NODE_TYPES and not _is_source_port(source, link.from_port):
        return "invalid-source-port", (f'Node "{src}" has no output port "{link.from_port or "(missing)"}". '
                                       f'Reconnect its wire to node "{dst}".')
    if target.type in NODE_TYPES and (port == "onError" or (target.type == "decide" and port == "branch")
                                      or (target.type in ("motiondirector", "artdirector") and port == "target")):
        return "unsupported-target-port", (
            f'{wire} uses unsupported target port "{port}" — it has to be fixed in the graph and cannot come from a wire')
    if target.type in NODE_TYPES and not is_input_port(target, port) and not is_field_target(target, port) and not (
            is_run_if(link) and takes_run_if(target.type)):
        return "invalid-target-port", (f'Node "{dst}" has no input port "{port or "(missing)"}". '
                                       f'Reconnect its wire from node "{src}".')
    if source.type in NODE_TYPES and target.type in NODE_TYPES:
        if target.type == "game" and port in NETWORK_PORTS:
            expected = NETWORK_PORTS[port]
            if source.type != expected or link.from_port != "network":
                title = NODE_TYPES[expected]["title"]
                return "invalid-target-port", f"{wire}: {port} takes only the network output of {title}"
        if (target.type == "game" and link.from_port == "network" and source.type in GAME_NETWORKS
                and (port in ("audio", "game") or re.fullmatch(r"(?:image|mesh|vid)[0-9]*", port))):
            return "invalid-target-port", f"{wire}: connect this network to Network on Game."
        trained = source.type == "trainnet" and link.from_port == "network"
        learns, plays = target.type == "trainnet" and port == "network", target.type == "game" and TRAINED_PORT_RE.fullmatch(port)
        title = NODE_TYPES["trainnet"]["title"]
        if (learns or plays) and not trained and source.type != "text":     # a Text step can hold a saved one
            return "invalid-target-port", f"{wire}: {port} takes only the network output of {title}"
        if target.type == "game" and source.type == "trainnet" and not (trained and plays) and (
                trained or link.from_port == "preview"):
            return "invalid-target-port", f"{wire}: connect the network output of {title} to trained on Game."
        wrong = _wrong_motion_wire(source, target, link)
        if wrong:
            return "invalid-target-port", f"{wire}: {wrong}"
        # Anywhere else the file would go out as megabytes of base64 in a paid prompt.
        if source.type == "dupload" and link.from_port == "document":
            if port != "document":
                return "invalid-target-port", (f'Node "{src}" gives a document, and "{port}" of node "{dst}" takes none. '
                                               'Use its text output, or a "document" port.')
        elif target.type == "llm" and port == "document":
            return "invalid-target-port", ("%s: the “document” port takes only the “document” output of a Document input"
                                           % wire)
    return None


def wire_issue(graph, link):
    """The message of wire_problem, or None."""
    problem = wire_problem(graph, link)
    return problem[1] if problem else None


# Media fields hold a data: or http(s) URL (the editor writes data: URLs; hand-authored
# graphs may inline either). Agents sometimes leave prose placeholders ("[image will be
# provided at run time]") or bare file paths — those LOOK filled (inspect shows a default,
# the required-input check passes) but would post garbage to the API. Treat anything that
# isn't a real media URL as EMPTY at load, and say how to actually supply the media.
_MEDIA_FIELD_KEYS = ("image", "mask", "audio", "video")
_MEDIA_URL_RE = re.compile(r"^(data:|https?:)", re.I)


def _scrub_media_placeholders(nid, fields, warnings, ntype=None):
    # ``model`` is a model id on every generative node. Only the 3D upload stores
    # a file URL under that key, so only that node scrubs a prose placeholder.
    for key in (*_MEDIA_FIELD_KEYS, *{"mupload": ("model",), "dupload": ("document",)}.get(ntype, ())):
        saved, is_document = fields.get(key), key == "document"
        v = js_trim(saved) if isinstance(saved, str) else saved
        # The editor serializes its built-in samples relative to its own origin.
        if not is_document and isinstance(v, str) and re.fullmatch(r"examples/[A-Za-z0-9_./-]+", v) and ".." not in v:
            fields[key] = "https://nanoodle.com/" + v
            continue
        # A document is never a link.
        is_file = isinstance(v, str) and (is_data_url(saved) if is_document else _MEDIA_URL_RE.match(v))
        if saved is None or saved == "" or is_file:
            continue
        if isinstance(v, str):
            shown = '"%s"' % (saved if len(saved) <= 60 else saved[:57] + "…")
        else:
            shown = "a non-string value (%s)" % type(v).__name__
        fields[key] = ""
        warnings.append(LoadWarning(
            "node %s: fields.%s held %s — not a data: %sURL, so it was treated as empty. "
            "Leave media fields \"\" in the graph and supply the %s at run time "
            "(CLI: --input \"<key>=@file\", library: run({\"<key>\": media_from_file(path)}), "
            "key from inspect/wf.inputs), or inline a data: URL."
            % (nid, key, shown, "" if is_document else "or http(s) ", key),
            "media-placeholder", nid))


_TOO_DEEP = "invalid workflow JSON — nested too deeply"


def parse_graph_json(data):
    """Parse a saved graph. Strict JSON, except that a leading byte-order mark is skipped."""
    try:
        return strict_json(data[1:] if data[:1] == "\ufeff" else data)
    except RecursionError:
        raise NanoodleError(_TOO_DEEP, code="invalid-json") from None
    except ValueError as error:
        raise NanoodleError("invalid workflow JSON — %s" % error, code="invalid-json") from error


_NOT_A_GRAPH = "workflow JSON must be an object with a 'nodes' list"


def _node_name(raw):
    """A numeric name is its text; any other name that is not text is no name."""
    name = raw.get("name")
    if isinstance(name, (int, float)) and not isinstance(name, bool):
        return js_string(name)
    return name if isinstance(name, str) else None


def _endpoint(raw):
    """A wire end as (node id, port), spelled as node ids are: 1.0 is "1"."""
    raw = raw if isinstance(raw, dict) else {}
    node, port = raw.get("node"), raw.get("port")
    return (None if node is None else js_string(node), "" if port is None else js_string(port))


def materialize(data, warnings=None):
    """Build a Graph from parsed noodle-graph.json (or a minimal {nodes, links}).

    Loader semantics replicated from the app:
      - type alias: audio -> tts (legacy)
      - links into a music/tts node's "text" port are migrated to "prompt"
      - invalid and competing wires are kept with warnings where diagnosable on load
    Node ids are text. Malformed node records fail on load. Unknown node types are
    kept with a warning so they can be inspected, and run() fails fast on them.
    ``warnings`` collects LoadWarning entries.
    """
    if isinstance(data, str):
        data = parse_graph_json(data)
    if not isinstance(data, dict):
        raise NanoodleError(_NOT_A_GRAPH, code="invalid-graph")
    raw_nodes = data.get("nodes")
    if not isinstance(raw_nodes, (list, tuple)):
        raise NanoodleError(_NOT_A_GRAPH, code="invalid-graph")
    if is_deep(data):
        raise NanoodleError(_TOO_DEEP, code="invalid-json")
    raw_links = data.get("links")
    if raw_links is not None and not isinstance(raw_links, (list, tuple)):
        raise NanoodleError("workflow JSON must have its 'links' as a list", code="invalid-graph")
    warnings = warnings if warnings is not None else []

    nodes = {}
    legacy_morphs = set()
    preview_voices = set()
    for position, raw in enumerate(raw_nodes, 1):
        def invalid(issue):
            return NanoodleError(f"node at position {position} {issue}", code="invalid-node-record")

        if not isinstance(raw, dict):
            raise invalid("must be an object")
        nid = raw.get("id")
        valid_id = ((isinstance(nid, str) and bool(js_trim(nid)))
                    or (isinstance(nid, int) and not isinstance(nid, bool))
                    or (isinstance(nid, float) and math.isfinite(nid)))
        if not valid_id:
            raise invalid("has a missing or invalid id (expected a non-empty string or finite number)")
        nid = js_string(nid)
        ntype = raw.get("type")
        if not isinstance(ntype, str) or not js_trim(ntype):
            raise invalid("has a missing or invalid type (expected a non-empty string)")
        if ntype in IMAGE_TRANSITIONS:
            ntype = "transitionimage"
        if ntype == "voicenetwork":
            preview_voices.add(nid)
            ntype = "voicenet"
        if ntype == "audio":  # legacy alias
            ntype = "tts"
        if ntype == "decide-branch":
            ntype = "decide"
        if nid in nodes:
            # twin of JS graph.mjs: a duplicate id is a load error, never a
            # silent overwrite of the first node (D4, fixed 2026-11-18)
            raise NanoodleError('duplicate node id "%s" — every node must have a unique id' % nid,
                                code="invalid-graph")
        if ntype not in NODE_TYPES:
            warnings.append(LoadWarning("unknown node type %r (node %s) — it cannot be executed" % (ntype, nid),
                                        "unknown-node-type", nid))
        fields = raw.get("fields")
        if fields is not None and not isinstance(fields, dict):
            raise invalid("has invalid fields (expected an object)")
        fields = dict(fields or {})
        name = _node_name(raw)
        if raw["type"] in IMAGE_TRANSITIONS:
            fields["effect"] = raw["type"]
            if raw["type"] == "particlemorph":
                legacy_morphs.add(nid)
            if raw["type"] == "particlemorph" and fields.get("fit") is not None:
                fit = fields.pop("fit")
                if fields.get("morphFit") is None:
                    fields["morphFit"] = fit
            if not js_trim(name or ""):  # preserve the original output key
                name = "Ink transition" if raw["type"] == "inktransition" else "Particle morph"
        if ntype in ("motiondirector", "transitionimage", *ART_STEPS) and isinstance(fields.get("plan"), dict):
            fields["plan"] = json_text(fields["plan"])
        if raw.get("type") == "decide-branch":
            fields["branch"] = True
        if ntype == "decide" and js_trim(js_string(fields.get("model"))) in RETIRED_DECIDE_MODELS:
            fields["model"] = current_model(ntype, js_string(fields["model"]))
        if ntype in NODE_TYPES:
            _scrub_media_placeholders(nid, fields, warnings, ntype)
        linked = saved_link(ntype, fields)
        recipe = texture_recipe(fields.get("texture")) if ntype == "upload" and not fields.get("image") else None
        if linked:
            fields[linked[0]] = linked[1]
        elif recipe:    # the saved picture of the step, which is drawn when it runs
            fields["image"] = recipe
        nodes[nid] = Node(nid, ntype, fields, name)

    graph = Graph(nodes, [], warnings)
    for raw in raw_links or ():
        raw = raw if isinstance(raw, dict) else {}
        (fn, fp), (tn, tp) = _endpoint(raw.get("from")), _endpoint(raw.get("to"))
        # migration: legacy music/tts inbound "text" port is now "prompt"
        target = graph.node(tn)
        if fn in preview_voices and fp == "voice" and target and target.type == "game" and tp == "voice":
            fp = "network"
        if tp == "fit" and tn in legacy_morphs:
            tp = "morphFit"
        if tp == "text" and target is not None and target.type in ("music", "tts"):
            tp = "prompt"
        link = Link(raw.get("id"), fn, fp, tn, tp)
        graph.links.append(link)
        problem = wire_problem(graph, link)
        if problem:
            code, message = problem
            warnings.append(LoadWarning(message, code))

    try:
        order, wires = topo_order(graph), graph.wires()
        warnings.extend(LoadWarning(message, "competing-input-wires") for message in static_competing_input_issues(
            graph, order, wires, plan_branches(graph, order, wires)))
    except NanoodleError as error:   # it can still be inspected; run() refuses it
        if error.code == "cycle":
            warnings.append(LoadWarning(str(error), error.code))
    return graph


def topo_order(graph, links=None, *, include_notes=False):
    """Kahn topological order over runnable nodes, with valid links unless specified.
    Inspection orders even sticky notes to preserve the order of sinks with broken wires.

    Every wire counts, also a second one between the same two nodes: that
    decides which of two equal output names gets the suffix, as in JavaScript.
    """
    ids = [nid for nid, n in graph.nodes.items() if include_notes or not n.spec().get("note")]
    indeg = {nid: 0 for nid in ids}
    down = {nid: [] for nid in ids}
    for l in graph.valid_links() if links is None else links:
        if l.from_node in indeg and l.to_node in indeg:
            indeg[l.to_node] += 1
            down[l.from_node].append(l.to_node)
    queue = [nid for nid in ids if indeg[nid] == 0]
    order = []
    # Read the queue by index: pop(0) and a list membership test made large
    # graphs quadratic.
    head = 0
    while head < len(queue):
        nid = queue[head]
        head += 1
        order.append(nid)
        for d in down[nid]:
            indeg[d] -= 1
            if indeg[d] == 0:
                queue.append(d)
    if len(order) != len(ids):
        sorted_ids = set(order)
        names = ", ".join("%s (%s)" % (display_name(graph.node(nid)), nid)
                          for nid in ids if nid not in sorted_ids)
        raise NanoodleError("workflow has a cycle involving: %s" % names, code="cycle")
    return order


def feeds_input(node, link, source=None):
    """Does this wire from the step ``source`` feed an input of the step?"""
    # A text wire selects a 3D generator. A model wire supplies a mesh. Every output of these three is text, whatever
    # it is called.
    is_choice = node.type == "model3d" and link.to_port == "model" and (
        link.from_port == "text" or (source is not None and source.type in ("split", "decide", "compare")))
    return is_input_port(node, link.to_port) and not is_choice


def is_field_wire(node, link, source=None):
    """Does it replace a field of the step?"""
    return is_field_target(node, link.to_port) and not feeds_input(node, link, source)


def field_wires(graph, node, links):
    """Those of the inbound ``links`` of a node that replace its fields."""
    return [link for link in links if is_field_wire(node, link, graph.node(link.from_node))]
