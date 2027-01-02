"""Workflow public interface: derive inputs / outputs / settings and resolve
user-supplied keys. Mirrors play.html deriveInputs / deriveOutputs / deriveSettings."""

import re
from dataclasses import dataclass, field as dc_field
from typing import Any, List, NamedTuple, Optional, Tuple, Union

from .branches import is_answer, is_run_if
from .catalog import model3d_input_mods, takes_no_prompt
from .errors import NanoodleError
from .fields import choice_options, chosen_option, is_scalar, is_word
from .graph import (ART_GENERATORS, ART_STEPS, DIRECTOR_TARGETS, EDIT_IMG_RE, IMAGE_TRANSITIONS, MAX_FRAMES, Graph,
                    Node, WireIndex, display_name, frame_count, locked_node, optional_node, outputs_of, own_name,
                    topo_order, wired_frames_floor)
from .motion_plan import PATH_CHOICES, PLAN_CONTROLS, SCENES
from .steps import as_dict, keyframe_ports, model_of, port_number, sound_ports
from .unset import folded, js_string, js_trim
from .video_reference import keyframe_field, shots_for_prompt, video_entry

# What a custom endpoint can work with in place of a prompt, when a wire brings it.
ENDPOINT_INPUTS = ("text", "image", "audio", "video")


@dataclass
class InputSpec:
    """One input of a workflow. ``key`` and "node_id.field" both name it in run(inputs)."""

    key: str
    node_id: str
    field: str
    kind: str                  # textarea | image | audio | video | model3d | document | choice
    label: str
    optional: bool = False
    default: Union[str, dict, None] = None    # a dict is a Texture maker recipe, drawn when the step runs
    options: Optional[List[str]] = None
    node_name: Optional[str] = None   # the node's custom name, if any


@dataclass
class OutputSpec:
    """One output of a workflow: result[key]. ``type`` is the step's type, ``ports`` its ports, main one first."""

    key: str
    node_id: str
    type: str
    ports: List[str] = dc_field(default_factory=list)


@dataclass
class SettingSpec:
    """One setting of a workflow. ``key`` is "node_id.field", the name for run(settings=...)."""

    key: str
    node_id: str
    field: str
    kind: str                  # model | number | select | boolean | text | textarea | color
    label: str
    default: Optional[Any] = None
    options: Optional[List[str]] = None
    node_name: Optional[str] = None
    min: Optional[float] = None
    max: Optional[float] = None
    # True when ``options`` are suggestions: sizes, lengths and efforts depend on
    # the chosen model, and an endpoint mode may carry a route.
    open: bool = False
    locked: bool = False              # the author locked the node: run() refuses an override
    # (field, value): the setting does something only while that field of the step has that value.
    when: Optional[Tuple[str, Any]] = None


# INPUT_SPECS (play.html 3140-3155) — field, label, kind, optional, default.
INPUT_SPECS = {
    "text":    [("text",   "Text",              "textarea", False, None)],
    "upload":  [("image",  "Image",             "image",    False, None)],
    "aupload": [("audio",  "Audio",             "audio",    False, None)],
    "vupload": [("video",  "Video",             "video",    False, None)],
    "mupload": [("model",  "3D file",           "model3d",  False, None)],
    "dupload": [("document", "Document",        "document", False, None)],
    "llm":     [("prompt", "Prompt",            "textarea", False, None),
                ("system", "System prompt",     "textarea", True,
                 "You are a helpful, concise assistant.")],
    "game":    [("prompt", "Game idea",         "textarea", False, None),
                ("game",   "Game to change",    "textarea", True, None)],
    "draw2d":  [("prompt", "Drawing",           "textarea", False, None)],
    "localskeleton": [("prompt", "Fitting notes", "textarea", True, None)],
    "skeleton": [("prompt", "Fitting notes",   "textarea", True, None)],
    "build3d": [("prompt", "3D model",          "textarea", False, None)],
    "trainnet": [("prompt", "What should it learn?", "textarea", False, None)],
    "facerig": [("prompt", "Face notes", "textarea", True, None)],
    "animated": [("prompt", "How should it move?", "textarea", False, None)],
    "artdirector": [("prompt", "Design brief", "textarea", False, None)],
    "motiondirector": [("prompt", "How should it move?", "textarea", False, None)],
    "image":   [("prompt", "Image prompt",      "textarea", False, None)],
    "tvideo":  [("prompt", "Video prompt",      "textarea", False, None)],
    "music":   [("prompt", "Style / prompt",    "textarea", False, None)],
    "remix":   [("prompt", "Style / direction", "textarea", False, None)],
    "tts":     [("prompt", "Text to speak",     "textarea", False, None)],
    "videosound": [("prompt", "What you want to hear", "textarea", False, None)],
    "endpoint": [("prompt", "Prompt",           "textarea", False, None)],
    "lettering": [("text",  "Words",            "textarea", False, None)],
    "vlettering": [("text", "Words",            "textarea", False, None)],
    "qr":      [("text",   "Link or text",      "textarea", False, None)],
}

# SETTING_SPECS (play.html 3234-3310) — per-node knobs that are not IO shape:
# field, label, kind, default, options, and where needed {"min", "max", "open", "when"}. ``always``: with a wire into this
# port it counts whatever ``when`` says. ``only_set``: listed only when the workflow holds a value. ``unless_set``: not
# listed when each of those fields holds one or is wired. ``needs``: listed only when this input is wired.
_OPEN = {"open": True}
_LAYER = {"when": ("layout", "layer")}
_KEEP_SOUND = {"when": ("keepSound", True)}
_BACKING = {"when": ("backing", "color")}
_ASPECTS = ["16:9", "9:16", "1:1", "4:3", "3:4"]
_SIZES = ["1024x1024", "1024x1536", "1536x1024", "auto"]   # play.html SIZES verbatim
_FONTS = ["rounded", "varsity", "slab", "serif", "script", "western", "blackletter", "retro"]
# The materials of the website's QR code module. "plain" is a color with no texture.
_QR_TEXTURES = ["plain", "hedge", "grass", "moss", "snow", "ice", "sand", "slate", "blackMarble", "whiteMarble", "paving",
                "concrete", "brick", "terracotta", "plaster", "walnut", "oak", "paleWood", "cork", "velvet", "linen",
                "cotton", "denim", "wool", "leather", "rust"]
_FILM = [("fps", "Frames per second", "select", "", None), ("num_samples", "Samples", "number", None, None)]
_EDIT_DIMENSIONS = [("size", "Size", "select", "", None),
                    ("resolution", "Resolution", "select", "", None),
                    ("aspect", "Aspect ratio", "select", None, _ASPECTS, _OPEN),
                    ("duration", "Duration", "select", None, ["5", "10"], _OPEN), *_FILM]
_EFFORTS = ["default", "low", "medium", "high"]
MOTION_PACKS = ["All", "Starter", "Travel", "Combat", "Reactions", "Gestures"]
MOTION_NAMES = MOTION_PACKS + ["Idle", "Walk", "Run", "Jump", "Punch", "Kick",
                "Slash", "Block", "Dodge", "Flinch", "Jab", "Duck", "Sneak", "Limp", "Backpedal", "Sidestep", "Look", "Wave",
                "Recoil", "Stagger", "Throw", "Taunt", "Laugh", "Bow"]
_CRAFT = [("model", "Model", "model", None, None),
          ("rounds", "Improvements at most", "number", "2", None),
          ("reasoningEffort", "Reasoning effort", "select", "low", _EFFORTS, _OPEN)]
_ART_SEED = ("seed", "Seed", "number", "1", None, {"min": 0, "max": 9999})
_ART_FINISH = [("color", "Accent color", "text", "", None), ("plan", "Design plan", "textarea", None, None)]
_PERCENT = {"min": 0, "max": 100}
_SPELLS = ["portal", "fireball", "lightning", "bloom", "frost", "nova", "void", "tide"]
_MOTION_LENGTH = ("duration", "Length (s)", "number", "5", None, {"min": 1, "max": 30})
_MOTION_SHAPE = ("aspect", "Shape", "select", "16:9", _ASPECTS[:3])
_SCENE_SETTINGS = [("density", "Density", "select", "medium", ["light", "medium", "dense"]),
                   ("cycles", "Particle loops", "number", "1", None, {"min": 1, "max": 4}),
                   ("seed", "Pattern seed", "number", "1", None, {"min": 0, "max": 9999})]


_MORPH = {"when": ("effect", "particlemorph")}
_INK = {"when": ("effect", "inktransition")}
_INK_DEFAULTS = {"hold": "6", "seed": "42", "color": "#0a1320"}


def _transition_settings(hold, seed):
    return [("playback", "Playback", "select", "loop", ["loop", "once"]),
            ("hold", "Hold each end (%)", "number", hold, None, {"min": 0, "max": 40}),
            ("duration", "Length (s)", "number", "8", None, {"min": 1, "max": 30}),
            _MOTION_SHAPE,
            ("seed", "Pattern seed", "number", seed, None, {"min": 0, "max": 9999}),
            ("plan", "Motion plan", "textarea", None, None)]


def _network_settings(styles):
    return [("style", "Style", "select", styles[0], styles),
            ("strength", "Strength (%)", "number", "70", None, _PERCENT),
            _ART_SEED]


SETTING_SPECS = {
    "llm": [("model", "Model", "model", None, None),
            ("temperature", "Temperature", "number", "0.8", None),
            ("maxTokens", "Max tokens", "number", None, None),
            ("format", "Output format", "select", "Text", ["Text", "JSON"]),
            ("reasoningEffort", "Reasoning effort", "select", "default", _EFFORTS, _OPEN),
            ("showThinking", "Show thinking", "boolean", None, None)],
    "collisionnet": _network_settings(["rubber", "stone", "gel"]),
    "effectsnet": _network_settings(["sparks", "dust", "bloom"]),
    "steeringnet": _network_settings(["seek", "orbit", "evade"]),
    "game": [("model", "Model", "model", None, None),
             ("rounds", "Repairs at most", "number", "3", None),
             ("reasoningEffort", "Reasoning effort", "select", "default", _EFFORTS, _OPEN)],
    "draw2d": _CRAFT,
    "skeleton": [_CRAFT[0]],
    "moveset": [("moves", "Clips", "select", "All", MOTION_NAMES, _OPEN),
                ("take", "Take", "select", "1", list("123456780")),
                ("speed", "Playback speed", "number", "1", None, {"min": 0.25, "max": 3})],
    "build3d": _CRAFT,
    "trainnet": [*_CRAFT, ("training", "Training", "select", "normal", ["quick", "normal", "long"])],
    "facerig": [_CRAFT[0], _CRAFT[2]],
    "voicenet": [("speaker", "Voice", "select", "bright", ["bright", "warm", "clear", "deep"]),
                     ("delivery", "Delivery", "select", "natural", ["natural", "upbeat", "gentle"]),
                     ("pace", "Pace (%)", "number", "100", None, {"min": 75, "max": 125}),
                     ("pronunciations", "Pronunciations", "textarea", None, None),
                     ("cast", "Cast", "textarea", None, None)],
    "lipsync3d": [("mode", "Speech source", "select", "recording", ["recording", "game"]),
                  ("take", "Gesture take", "number", "1", None, {"min": 1, "max": 8}),
                  ("strength", "Speech strength", "number", "1", None, {"min": 0.25, "max": 1.5}),
                  ("expression", "Expression", "select", "neutral", ["neutral", "happy", "worried", "surprised", "focused"]),
                  ("blink", "Blink", "boolean", True, None),
                  ("dialogue", "English dialogue", "textarea", None, None),
                  ("cues", "Mouth cues (JSON)", "textarea", None, None)],
    "animated": [_CRAFT[0],
                 ("clip", "Clip name", "text", "Motion", None),
                 ("duration", "Length (s)", "number", "2", None, {"min": 0.25, "max": 30}),
                 ("loop", "Loop", "boolean", True, None),
                 ("rounds", "Repairs at most", "number", "2", None, {"min": 0, "max": 6}),
                 _CRAFT[2]],
    "artdirector": [_CRAFT[0],
                    ("target", "Design for", "select", "spellforge", list(ART_GENERATORS)),
                    ("plan", "Starting plan", "textarea", None, None)],
    "spellforge": [
        ("spell", "Spell", "select", "portal", _SPELLS),
        ("blendWith", "Second spell", "select", "void", _SPELLS),
        ("blend", "Second spell (%)", "number", "0", None, _PERCENT),
        ("intensity", "Intensity (%)", "number", "65", None, _PERCENT),
        _ART_SEED,
        ("duration", "Length (s)", "number", "2", None, {"min": 0.5, "max": 8}),
        ("frames", "Frames", "number", "16", None, {"min": 4, "max": 32}),
        *_ART_FINISH],
    "livingworlds": [
        ("biome", "Biome", "select", "meadow", ["meadow", "alpine", "sakura", "ember", "lagoon", "frost"]),
        _ART_SEED,
        ("relief", "Relief (%)", "number", "55", None, _PERCENT),
        ("forest", "Forest (%)", "number", "55", None, _PERCENT),
        ("village", "Village (%)", "number", "55", None, _PERCENT),
        ("river", "River (%)", "number", "55", None, _PERCENT),
        *_ART_FINISH],
    "motiondirector": [("model", "Model", "model", None, None),
                       ("target", "Animation", "select", "animate2d", list(DIRECTOR_TARGETS)),
                       ("plan", "Starting plan", "textarea", None, None)],
    "transitionimage": [
        ("effect", "Effect", "select", "particlemorph", list(IMAGE_TRANSITIONS)),
        ("mode", "Action", "select", "morph", ["morph", "scatter", "gather"], _MORPH),
        ("morphFit", "Picture fit (Morph with an end image)", "select", "original", ["auto", "original"], {**_MORPH, "needs": "image2"}),
        ("word", "End word (Morph without an end image)", "text", "BLOOM", None, _MORPH),
        ("scatter", "Scatter (%)", "number", "83", None, {**_MORPH, "min": 0, "max": 150}),
        ("backdrop", "Background", "select", "night", ["night", "solid"], _MORPH),
        ("direction", "Ink direction", "select", "right", ["right", "left", "up", "down", "center"], _INK),
        ("detail", "Edge detail (%)", "number", "74", None, {**_INK, "min": 0, "max": 150}),
        ("fit", "Picture fit", "select", "cover", ["cover", "contain"], _INK),
        ("color", "Background color", "color", "#101522", None),
        *_transition_settings("10", "1")],
    "particles": [("effect", "Particles", "select", "fireflies", list(SCENES), _OPEN),
                  *_SCENE_SETTINGS, _MOTION_SHAPE, _MOTION_LENGTH],
    "animate2d": [("path", "Path", "select", "drift", list(PATH_CHOICES)),
                  ("size", "Size (%)", "number", "42", None, {"min": 1, "max": 100}),
                  ("travel", "Travel (%)", "number", "18", None, {"min": 0, "max": 45}),
                  _MOTION_LENGTH, _MOTION_SHAPE,
                  ("backdrop", "Background (when none is wired)", "select", "auto", ["auto", "sea", "solid"]),
                  ("color", "Background color (when nothing else is behind the picture)", "color", "#101522", None),
                  ("effect", "Particles", "select", "plan", ["plan", "none", *SCENES], _OPEN),
                  *_SCENE_SETTINGS],
    "vision": [("model", "Model", "model", None, None),
               ("q", "Question", "textarea", "Describe this image.", None)],
    "decide": [("model", "Model", "model", None, None),
               ("mode", "Decide", "select", "pick", ["pick", "choose", "score", "yesno"]),
               ("question", "Question", "textarea", None, None),
               ("options", "Labels (one per line)", "textarea", None, None),
               ("levels", "Scale (worst → best, one per line)", "textarea",
                "poor\nokay\ngood\ngreat", None),
               ("gate", "Gate: stop downstream on no", "boolean", None, None)],
    "image": [("model", "Model", "model", None, None),
              ("size", "Image size", "select", "1024x1024", _SIZES, _OPEN),
              ("aspect", "Aspect ratio", "select", "", None),
              ("variations", "Variations", "number", "1", None),
              ("seed", "Seed", "number", None, None),
              ("negativePrompt", "Negative prompt", "textarea", None, None),
              ("steps", "Steps", "number", None, None),
              ("guidance", "Guidance", "number", None, None),
              ("promptExpansion", "Prompt expansion", "boolean", None, None)],
    "edit": [("model", "Model", "model", None, None),
             ("prompt", "Edit instruction", "textarea", None, None),
             ("size", "Image size", "select", "1024x1024", _SIZES, _OPEN),
             ("aspect", "Aspect ratio", "select", "", None),
             ("variations", "Variations", "number", "1", None),
             ("seed", "Seed", "number", None, None)],
    "tvideo": [("model", "Model", "model", None, None),
               ("size", "Size", "select", "", None),
               ("resolution", "Resolution", "select", "", None),
               ("aspect", "Aspect ratio", "select", "16:9", _ASPECTS, _OPEN),
               ("duration", "Duration", "select", "5", ["5", "10"], _OPEN), *_FILM],
    "ivideo": [("model", "Model", "model", None, None),
               ("prompt", "Motion prompt", "textarea", None, None),
               ("size", "Size", "select", "", None),
               ("resolution", "Resolution", "select", "", None),
               ("aspect", "Aspect ratio", "select", "16:9", _ASPECTS, _OPEN),
               ("duration", "Duration", "select", "5", ["5", "10"], _OPEN), *_FILM],
    "vedit": [("model", "Model", "model", None, None),
              ("prompt", "Edit instruction", "textarea", None, None),
              *_EDIT_DIMENSIONS],
    "lipsync": [("model", "Model", "model", None, None),
                ("prompt", "Guidance prompt", "textarea", None, None),
                *_EDIT_DIMENSIONS],
    "music": [("model", "Model", "model", None, None),
              ("lyrics", "Lyrics", "textarea", None, None),
              ("instrumental", "Instrumental", "boolean", None, None),
              ("duration", "Duration (s)", "number", None, None),
              ("num_samples", "Samples", "number", None, None),
              ("negative_prompt", "Negative prompt", "textarea", None, None),
              ("seed", "Seed", "number", None, None)],
    "remix": [("model", "Model", "model", None, None),
              ("lyrics", "Lyrics", "textarea", None, None),
              ("duration", "Duration (s)", "number", None, None),
              ("music_mode", "What to do with the track", "select", "", None),
              ("strength", "Strength", "number", None, None),
              ("repainting_start", "Repaint or extend from (s)", "number", None, None),
              ("repainting_end", "Repaint or extend to (s)", "number", None, None)],
    "tts": [("model", "Model", "model", None, None),
            ("voice", "Voice", "text", None, None),
            ("language", "Language", "text", None, None),
            ("speed", "Speed", "number", "1", None),
            ("instructions", "Voice instructions", "textarea", None, None),
            ("response_format", "Format", "select", None, None, _OPEN)],
    "transcribe": [("model", "Model", "model", None, None),
                   ("language", "Language", "text", "auto", None),
                   ("output", "Output", "select", "text", ["text", "times", "srt", "speakers"]),
                   ("url", "Public link (when nothing is wired)", "text", None, None)],
    "cleanvoice": [("model", "Model", "model", None, None),
                   ("url", "Public link (when nothing is wired)", "text", None, None)],
    "splitsong": [("model", "Model", "model", None, None)],
    "videosound": [("model", "Model", "model", None, None)],
    "model3d": [("model", "Model", "model", None, None)],
    "endpoint": [("url", "URL", "text", "http://127.0.0.1:8787/v1/chat/completions", None),
                 ("mode", "Mode", "select", "chat", ["chat", "image", "video", "audio", "json"], _OPEN),
                 ("model", "Model", "text", "local", None),
                 ("auth", "Authorization (optional)", "text", "", None)],
    # Its names are no setting: they are the outputs that the wires start from.
    "split": [("missing", "If one is missing", "select", "stop", ["stop", "empty"])],
    "compare": [("op", "Yes, if the text", "select", "at least", ["at least", "at most", "equals", "contains"]),
                ("value", "This number or word", "text", None, None)],
    "join": [("sep", "Separator (use \\n for a line break)", "text", " ", None)],
    "inpaint": [("model", "Model", "model", None, None),
                ("size", "Image size", "select", "1024x1024", _SIZES, _OPEN),
                ("aspect", "Aspect ratio", "select", "", None),
                ("variations", "Variations", "number", "1", None),
                ("seed", "Seed", "number", None, None)],
    # local media knobs (play.html SETTING_SPECS) — shape-affecting for vframes
    "render3d": [("mode", "Output", "select", "image", ["image", "video"]),
                 ("azimuth", "Azimuth (deg)", "number", "35", None),
                 ("elevation", "Elevation (deg)", "number", "18", None),
                 ("distance", "Distance (× size)", "number", "1.9", None),
                 ("width", "Width", "number", "800", None), ("height", "Height", "number", "600", None),
                 ("background", "Background", "select", "dark", ["dark", "light", "transparent"]),
                 ("clipAxis", "Slice axis", "select", "none", ["none", "x", "y", "z"]),
                 ("clipPos", "Slice position (-1..1)", "number", "0", None),
                 ("clipSweep", "Video: sweep the slice", "boolean", None, None),
                 ("explode", "Explode parts (0..1)", "number", "0", None),
                 ("isolate", "Isolate part (index, name, or largest)", "text", None, None),
                 ("animClip", "Animation clip (name or index)", "text", None, None),
                 ("animTime", "Animation time (s)", "number", "0", None),
                 ("turntable", "Video: turntable (deg)", "number", "360", None),
                 ("duration", "Video: duration (s)", "number", "2", None),
                 ("fps", "Video: fps", "number", "24", None)],
    "slice-3d": [("preset", "Preset", "select", "default", ["default", "character"]),
                 ("clip", "Animation clip", "text", "", None),
                 ("frames", "Pose frames", "number", "1", None, {"min": 1, "max": 64}),
                 ("slices", "Slices", "number", "48", None, {"min": 8, "max": 128}),
                 ("resolution", "Tile resolution", "number", "48", None, {"min": 16, "max": 128}),
                 ("palette", "Palette colors", "number", "16", None, {"min": 0, "max": 64}),
                 ("outline", "Outline", "boolean", True, None),
                 ("upAxis", "Up axis", "select", "auto", ["auto", "x", "y", "z"])],
    "sprite-stack-render": [("yaw", "Yaw (degrees)", "number", "35", None),
                            ("pitch", "Pitch (degrees)", "number", "30", None, {"min": 0, "max": 90}),
                            ("spacing", "Layer spacing", "number", "1", None, {"min": 0, "max": 4}),
                            ("scale", "Pixel scale", "number", "3", None, {"min": 1, "max": 8}),
                            ("turntable", "Record turntable", "boolean", False, None),
                            ("duration", "Duration (s)", "number", "3", None, {"min": 0.25, "max": 30}),
                            ("fps", "Frames per second", "number", "24", None, {"min": 1, "max": 60}),
                            ("yawStart", "Start yaw", "number", "0", None),
                            ("yawEnd", "End yaw", "number", "360", None)],
    "resize": [("mode", "Mode", "select", "fit", ["fit", "fill", "exact"]),
               ("width", "Width", "number", None, None),
               ("height", "Height", "number", None, None),
               ("focusX", "Left to right (%)", "number", "50", None, {"min": 0, "max": 100, "when": ("mode", "fill")}),
               ("focusY", "Top to bottom (%)", "number", "50", None, {"min": 0, "max": 100, "when": ("mode", "fill")})],
    "composite": [("layout", "Layout", "select", "over", ["layer", "over", "row", "grid"]),
                  # Out of range is moved into it, so there are no limits to refuse by.
                  ("scale", "Size (%)", "number", "50", None, _LAYER),
                  ("x", "Left to right (%)", "number", "50", None, _LAYER),
                  ("y", "Top to bottom (%)", "number", "50", None, _LAYER),
                  ("gap", "Gap (px)", "number", "0", None),
                  ("background", "Background", "select", "transparent", ["transparent", "dark", "light"])],
    "mask": [("from", "White is", "select", "transparency", ["transparency", "brightness"]),
             ("level", "Cut-off (%)", "number", "50", None),
             ("grow", "Grow the white (px)", "number", "0", None),
             ("invert", "Swap black and white", "boolean", False, None)],
    "qr": [("look", "Look", "select", "snow", ["snow", "lawn", "marble", "walnut", "velvet", "cotton", "plain"]),
           ("codeTexture", "Code texture (instead of the look’s, when no material is wired)", "select", "", _QR_TEXTURES),
           ("codeColor", "Code color (instead of the texture’s, when no material is wired)", "color", "", None),
           ("backTexture", "Background texture (instead of the look’s, when no background is wired)", "select", "",
            _QR_TEXTURES),
           ("backColor", "Background color (instead of the texture’s, when no background is wired)", "color", "", None),
           ("place", "Place on the picture", "select", "bottom right",
            ["bottom right", "bottom left", "top right", "top left", "center"])],
    "lettering": [("font", "Font", "select", "rounded", _FONTS),
                  ("finish", "Finish", "select", "patch", ["patch", "thread", "inlay"]),
                  # The middle of the words. Out of range is moved into it, so there are no limits to refuse by. A
                  # see-through picture is cut to its words.
                  ("x", "Left to right (%)", "number", "50", None, {**_BACKING, "always": "background"}),
                  ("y", "Top to bottom (%)", "number", "50", None, {**_BACKING, "always": "background"}),
                  ("color", "Letter color (when no material is wired)", "color", "#efe6d2", None),
                  ("backing", "Background (when none is wired)", "select", "color", ["color", "transparent"]),
                  ("backgroundColor", "Background color (when no background is wired)", "color", "#27456b", None, _BACKING),
                  ("shape", "Shape (when a background is wired)", "select", "square", ["background", "square"])],
    # People may write a finish as they read it, such as "Candy cane". Others are refused before the run (vlettering.py).
    "vlettering": [("finish", "Finish", "select", "patch",
                    ["patch", "thread", "inlay", "neon", "marquee", "lightpen", "fireflies", "fire", "fireworks",
                     "stardust", "aurora", "cloud", "snow", "koi", "petals", "train", "candycane", "swings", "tiles",
                     "chrome", "gold", "glitch"], _OPEN),
                   ("font", "Font", "select", "", _FONTS),
                   ("place", "Place", "select", "middle", ["top", "middle", "bottom"], {"unless_set": ("y",)}),
                   ("ending", "At the end", "select", "leave", ["leave", "stay", "loop"]),
                   ("size", "Letter size", "select", "medium", ["large", "medium", "small"]),
                   ("start", "Start", "select", "arrive", ["arrive", "there"]),
                   ("x", "Left to right (%)", "number", "50", None),
                   ("y", "Top to bottom (%)", "number", None, None),     # takes over from the place
                   ("aspect", "Shape", "select", "", ["16:9", "9:16", "1:1", "4:5"]),
                   ("duration", "Length (s, when no video is wired)", "number", None, None),
                   ("color", "Letter color (cloth finishes, when no material is wired)", "color", "#efe6d2", None),
                   ("backgroundColor", "Background color (when no video or background is wired)", "color", "#101522",
                    None)],
    "depthshift": [("shiftX", "Horizontal shift (px at nearest depth)", "number", "24", None),
                   ("shiftY", "Vertical shift (px at nearest depth)", "number", "0", None),
                   ("frames", "Frames (one seamless loop)", "number", "24", None),
                   ("fps", "FPS", "number", "24", None)],
    "vframes": [("dir", "Start from", "select", "end", ["end", "start"]),
                ("frames", "Frames", "number", "1", None, {"min": 1, "max": MAX_FRAMES}),
                ("gap", "Gap (s)", "number", "0.5", None),
                # Unset uses gap in seconds. An explicit 1 selects consecutive frames.
                ("stride", "Stride (every Nth frame)", "number", None, None, {"min": 1}),
                ("startSec", "Range start (s)", "number", None, None),
                ("endSec", "Range end (s)", "number", None, None)],
    "combine": [("dedup", "Trim duplicate seam frame", "boolean", True, None)],
    "soundtrack": [("loop", "Loop audio to fill video", "boolean", False, None),
                   ("keepSound", "Keep the video’s own sound", "boolean", False, None),
                   ("videoVolume", "Video volume (%)", "number", "100", None, _KEEP_SOUND),
                   ("audioVolume", "New audio volume (%)", "number", "100", None, _KEEP_SOUND)],
    # the volumes and starts of its sounds are listed by _mix_settings below
    "mixaudio": [("mode", "Play them", "select", "together", ["together", "sequence"])],
    "trimvideo": [("start", "Start (s)", "number", "0", None),
                  ("length", "Length (s)", "number", None, None),
                  ("size", "Size", "select", "send", ["send", "keep", "1920", "1280", "854", "640"])],
    # An exact position takes over from the place. Out of range is moved into it, so there are no limits to refuse by.
    "transitionvideo": [("effect", "Effect", "select", "crossfade",
                         ["crossfade", "wipeleft", "wiperight", "wipeup", "wipedown"]),
                        ("duration", "Overlap (s)", "number", "1", None, {"min": 0.1, "max": 10})],
    "overlayvideo": [("place", "Place", "select", "bottom right",
                      ["top left", "top", "top right", "left", "middle", "right", "bottom left", "bottom", "bottom right"],
                      {"unless_set": ("x", "y")}),
                     ("x", "Left to right (%)", "number", None, None, {"only_set": True}),
                     ("y", "Top to bottom (%)", "number", None, None, {"only_set": True}),
                     ("scale", "Size (%)", "number", "30", None),
                     ("fitInside", "Fit inside", "boolean", False, None),
                     ("start", "Start (s)", "number", "0", None),
                     ("ending", "When it ends", "select", "stay", ["stay", "loop", "leave"]),
                     ("sound", "Sound", "select", "below", ["below", "top", "both"])],
    "trim": [("start", "Start (s)", "number", "0", None),
             ("length", "Length (s)", "number", "30", None)],
    "extractaudio": [("start", "Start (s)", "number", "0", None),
                     ("length", "Length (s)", "number", None, None)],
}


def _mix_settings(port):
    """The settings of a Mix audio step for the sound on one port. The number of the port is in their names."""
    n = port.removeprefix("audio")
    return [("volume" + n, "Volume %s (%%)" % (n or 1), "number", "100", None),
            ("start" + n, "Start %s (s)" % (n or 1), "number", "0", None, {"when": ("mode", "together")})]


def _layer_settings(node, wires):
    """An overlay keeps its image port number even if earlier inputs are blank."""
    slots = {port_number(link.to_port) or 1 for link in wires.inbound(node.id)
             if EDIT_IMG_RE.fullmatch(link.to_port)}
    overlays = sorted(slots)[1:]
    for slot in overlays:
        prefix = f"Image {slot} · "
        for axis, label, kind, default, options, *limits in SETTING_SPECS["composite"]:
            if not limits or limits[0] != _LAYER:
                continue
            field = axis + str(slot)
            if node.fields.get(field) is None and (len(overlays) == 1 or wires.fed(node.id, axis)):
                continue
            yield field, prefix + label, kind, _field_default(node, axis, default), options, _LAYER
        if len(overlays) > 1:
            yield "z" + str(slot), prefix + "Stack order", "number", str(slot - 1), None, _LAYER


def _keyframe_setting(port):
    """The time of a keyframe of a Video edit step."""
    field, number = keyframe_field(port)
    return field, "Keyframe %s at (s)" % number, "number", "0" if number == "1" else None, None


def _is_set(node, field):
    v = node.fields.get(field)
    return v is not None and js_string(v) != ""


def _field_default(node, field, spec_default):
    if node.type in ("motiondirector", "artdirector") and field == "target":
        return node.fields.get(field, spec_default)
    return node.fields[field] if _is_set(node, field) else spec_default


# A renamed label that callers may still use as an input key.
_OLD_LABELS = {"image — brush the area to repaint": "image — the picture to repaint"}


def derive_inputs(graph, catalog=None, unlisted=None):
    """Inputs = INPUT_SPECS fields not fed by a wire (+ inpaint/choice/3D specials).

    An author-marked optional node (fields.optional, graph.optional_node) makes every
    input it surfaces optional, exactly as nanoodle-js io.mjs does.
    ``catalog`` shapes the 3D node's image/prompt inputs from the model's modalities.
    A list passed as ``unlisted`` receives inputs that a run accepts by address
    or label though they are not part of the interface.
    """
    out = []
    unlisted = unlisted if unlisted is not None else []
    wires = WireIndex(graph.links)
    for node in graph.nodes.values():
        if locked_node(node):
            continue
        fed = lambda port: wires.fed(node.id, port)  # noqa: E731
        name = own_name(node)
        author_optional = optional_node(node)
        if node.type == "inpaint":
            if not fed("prompt"):
                alone = not fed("model") and takes_no_prompt(catalog, node.fields.get("model"))
                out.append(InputSpec("", node.id, "prompt", "textarea", "What to paint in",
                                     optional=author_optional or alone,
                                     default=_field_default(node, "prompt", None), node_name=name))
            img_fed, mask_fed = fed("image"), fed("mask")
            if not img_fed:
                out.append(InputSpec("", node.id, "image", "image",
                                     "Image" if mask_fed else "Image — the picture to repaint",
                                     optional=author_optional,
                                     default=_field_default(node, "image", None), node_name=name))
            if not mask_fed:
                # derived whenever the mask port is unwired — including the
                # neither-wired case (play.html's combined upload+brush control
                # writes BOTH fields.image and fields.mask); a baked fields.mask
                # satisfies the required-input check.
                out.append(InputSpec("", node.id, "mask", "image", "Mask (white = repaint)",
                                     optional=author_optional,
                                     default=_field_default(node, "mask", None), node_name=name))
            continue
        if node.type == "choice":
            if fed("selected"):
                continue
            # Options that arrive on a wire are not known yet, so neither is the choice.
            wired = fed("options")
            opts = [] if wired else choice_options(node.fields.get("options"))
            saved = _field_default(node, "selected", None)
            out.append(InputSpec("", node.id, "selected", "choice", "Choice",
                                 optional=author_optional or wired,
                                 default=saved if wired else chosen_option(opts, saved),
                                 options=opts, node_name=name))
            continue
        if node.type == "model3d":
            pictured = any(EDIT_IMG_RE.match(link.to_port) for link in wires.inbound(node.id))
            _append_model3d_inputs(out, unlisted, node, catalog, author_optional, name, fed, pictured)
            continue
        # A list of shots takes the place of the prompt at some models.
        has_shots = node.type == "tvideo" and not fed("model") and fed("multi_prompt") and shots_for_prompt(
            node.type, video_entry(catalog, model_of(node)), as_dict(node.fields.get("modelOpts")), ("multi_prompt",))
        for (field, label, kind, optional, spec_def) in INPUT_SPECS.get(node.type, []):
            if fed(field):
                continue  # a wire feeds this field — hide the control
            # A wired text is the prompt, and with a wired picture, sound or clip none is needed.
            if node.type == "endpoint" and field == "prompt" and any(map(fed, ENDPOINT_INPUTS)):
                optional = True
            if node.type == "mupload":      # its public link stands in for the file
                spec_def = js_trim(js_string(node.fields.get("url") or "")) or None
            out.append(InputSpec("", node.id, field, kind, label,
                                 optional=optional or has_shots or author_optional,
                                 default=_field_default(node, field, spec_def), node_name=name))
    for spec in out:
        if spec.default is not None and is_scalar(spec.default):
            spec.default = js_string(spec.default)      # an input is text: a saved 7 is listed as "7"
    _assign_input_keys(out, graph.links)
    for spec in unlisted:
        spec.key = "%s.%s" % (spec.node_id, spec.field)
    return out


def _append_model3d_inputs(out, unlisted, node, catalog, author_optional, name, fed, wired_picture):
    """Image and/or prompt, from the model's modalities. Either one is enough
    when the model accepts both; the runner says so if neither is present.
    ``wired_picture``: a wire brings a picture, whatever its port."""
    mods = model3d_input_mods(catalog, node.fields.get("model"))
    wired = fed("model")        # a 3D file, or the name of a model that needs something else
    pictured = wired_picture or js_trim(js_string(node.fields.get("image") or "")) != ""
    if mods["image"] and not fed("image"):
        # Without a catalog most models look as if they take both. The photo is then
        # accepted but not listed, so the step's name addresses the prompt.
        listed = bool(mods.get("mesh") or not mods["text"] or catalog or node.fields.get("image"))
        # Mesh models (rigging): the model wire is the required input and
        # the image is only a reference — never promote it to required.
        (out if listed else unlisted).append(
            InputSpec("", node.id, "image", "image", "Image",
                      optional=bool(author_optional or mods["text"] or mods.get("mesh") or wired or wired_picture),
                      default=_field_default(node, "image", None), node_name=name))
    if mods["text"] and not fed("prompt"):
        # Dual-modality models accept a prompt or an image.
        out.append(InputSpec("", node.id, "prompt", "textarea", "Prompt",
                             optional=bool(author_optional or (mods["image"] and pictured) or wired),
                             default=_field_default(node, "prompt", None), node_name=name))


def _assign_input_keys(inputs, links):
    """key = friendly name; duplicates get ' 2', ' 3' suffixes (case-insensitive),
    matching JS deriveInputs and SPEC-io's duplicate-key suffixing.

    Friendly name: the node's custom name when the node contributes exactly one
    REQUIRED input (PR #138 flat-label rule) — or exactly one input at all, so an
    author-optional renamed node (e.g. an optional "Style reference" upload) keeps
    its name as the key. Else the generic label.
    """
    per_node = {}
    for spec in inputs:
        per_node.setdefault(spec.node_id, []).append(spec)
    reserved = {}
    for spec in inputs:
        owner = (spec.node_id, spec.field)
        _reserve_key(reserved, f"{spec.node_id}.{spec.field}", owner)
        if len(per_node[spec.node_id]) == 1:
            _reserve_key(reserved, spec.node_id, owner)
    for link in links:   # a wired field keeps its address, so no friendly name may take it
        _reserve_key(reserved, f"{link.to_node}.{link.to_port}", None)
    allocate = _key_allocator(reserved)
    for spec in inputs:
        node_inputs = per_node[spec.node_id]
        required = [s for s in node_inputs if not s.optional]
        names = ((len(required) == 1 and required[0] is spec)
                 or (not required and len(node_inputs) == 1))
        if spec.node_name and names:
            cand = spec.node_name
        else:
            cand = spec.label
        spec.key = allocate(cand, (spec.node_id, spec.field))


def _reserve_key(reserved, key, owner):
    key = folded(key)
    # If multiple canonical addresses fold to the same key, no friendly
    # alias should claim it. The exact canonical spellings remain useful.
    reserved[key] = owner if reserved.get(key, owner) == owner else None


def _key_allocator(reserved):
    """Allocate the final key, not just a count of the unsuffixed name: an
    authored "Out 2" can otherwise collide with the suffix generated for a
    second "Out".

    Each key is the first of "Base", "Base 2", "Base 3", … that is not used yet
    and not reserved for another owner. ``reserved`` maps a normalized key to
    the owner allowed to take it, or to None when nobody may. Trying the
    suffixes one by one for every entry made a graph that repeats one name
    thousands of times quadratic to load, so the allocator remembers, per
    name, the first suffix that is neither used nor reserved at all. Keys
    reserved for this owner are checked separately: there are at most a
    couple per owner.
    """
    used = set()
    next_suffix = {}
    owned = {}
    for key, owner in reserved.items():
        if owner is not None:
            owned.setdefault(owner, []).append(key)

    def allocate(base, owner):
        def candidate(n):
            return base if n == 1 else f"{base} {n}"
        # Names that normalize alike for every suffix share one memo.
        family = (folded(base), folded(candidate(2)))
        suffix = next_suffix.get(family, 1)
        while True:
            norm = folded(candidate(suffix))
            if norm not in used and norm not in reserved:
                break
            suffix += 1
        next_suffix[family] = suffix
        prefix = family[1][:-1]        # the normalized name followed by its space
        for key in owned.get(owner, ()):
            if key in used:
                continue
            n = None
            if key == family[0]:
                n = 1
            elif key.startswith(prefix):
                tail = key[len(prefix):]
                # A suffix longer than the current one is never smaller.
                if (len(tail) <= len(str(suffix)) and re.fullmatch(r"[1-9][0-9]*", tail)
                        and int(tail) >= 2):
                    n = int(tail)
            if n is not None and n < suffix and folded(candidate(n)) == key:
                suffix = n
        key = candidate(suffix)
        used.add(folded(key))
        return key

    return allocate


def derive_outputs(graph):
    """Sinks (non-empty outputs, no outgoing link) keyed by display name;
    duplicates suffixed ' 2', ' 3' in topo order; primary port first. A wire into
    "run only if" uses nothing, unless it takes the answer of a step."""
    try:
        order = topo_order(graph, graph.links, include_notes=True)
    except NanoodleError:   # a cycle: still list the outputs, run() reports it
        order = list(graph.nodes)
    wires = WireIndex(graph.links)
    sinks = []
    for nid in order:
        node = graph.node(nid)
        if not outputs_of(node):
            continue
        if any(not is_run_if(link) or is_answer(link, node) for link in wires.outbound(nid)):
            continue
        sinks.append(node)
    reserved = {}
    for node in sinks:
        _reserve_key(reserved, node.id, node.id)
    allocate = _key_allocator(reserved)
    out = []
    for node in sinks:
        key = allocate(display_name(node), node.id)
        ports = [port for port, _kind in outputs_of(node)]
        if node.type == "endpoint":
            from .endpoint import endpoint_out_port
            ports = [endpoint_out_port(node)[0]]
        if node.type == "render3d" and is_word(node.fields.get("mode"), "video"):
            ports = ["video", "image"]
        # vframes grows frame1..frameN from max(fields.frames, wired floor)
        if node.type == "vframes":
            count = frame_count(node.fields, wires, node.id)
            ports = ["frame%d" % i for i in range(1, count + 1)]
        out.append(OutputSpec(key, node.id, node.type, ports))
    return out


def _fixed_picture(graph, links, port):
    """An optional upload may be left blank. Keep controls for that case."""
    for link in links:
        if link.to_port == port:
            source = graph.node(link.from_node)
            if source and not (source.type == "upload" and optional_node(source)):
                return True
    return False


def _art_controls(graph, links, rows):
    """Generated plans supply every control. Manual plans can be partial."""
    writers = [link for link in links if link.to_port == "plan"]
    if writers and all(link.from_port == "plan" and (source := graph.node(link.from_node))
                       and source.type in ART_STEPS for link in writers):
        return []
    if _fixed_picture(graph, links, "image"):
        return [row for row in rows if row[0] != "color"]
    return rows


def _planned_controls(graph, links):
    """Settings all the plan sources already supply, including a Choice made solely of path names."""
    covered = ()
    for link in links:
        if link.to_port != "plan":
            continue
        source = graph.node(link.from_node)
        if not source:
            continue
        if source.type == "motiondirector":
            covered = covered or PLAN_CONTROLS
        elif source.type == "choice":
            names = choice_options(source.fields.get("options"))
            if not names or not all(name.lower() in PATH_CHOICES for name in names):
                return ()
            covered = ("path",)
        else:
            return ()
    return covered


def derive_settings(graph):
    out = []
    wires = WireIndex(graph.links)
    for node in graph.nodes.values():
        name = own_name(node)
        locked = locked_node(node)
        rows = list(SETTING_SPECS.get(node.type, ()))
        if node.type == "animate2d":
            planned = _planned_controls(graph, wires.inbound(node.id))
            rows = [row for row in rows if row[0] not in planned]
        if node.type in ART_GENERATORS:
            rows = _art_controls(graph, wires.inbound(node.id), rows)
        if node.type == "vedit":
            # A saved graph can have several port names for the same keyframe time.
            ports = keyframe_ports({link.to_port for link in wires.inbound(node.id)})
            rows += dict.fromkeys(map(_keyframe_setting, ports))
        if node.type == "mixaudio":
            for port in sound_ports({link.to_port for link in wires.inbound(node.id)}):
                rows += _mix_settings(port)
        if node.type == "composite":
            rows += _layer_settings(node, wires)
        for (field, label, kind, default, options, *extra) in rows:
            if wires.fed(node.id, field):
                continue  # a knob fed by a link is decided upstream
            if node.type == "transitionimage" and field == "word" and _fixed_picture(graph, wires.inbound(node.id), "image2"):
                continue
            limits = extra[0] if extra else {}
            if "needs" in limits and not wires.fed(node.id, limits["needs"]):
                continue
            others = limits.get("unless_set")
            if (limits.get("only_set") and not _is_set(node, field)) or (
                    others and all(_is_set(node, other) or wires.fed(node.id, other) for other in others)):
                continue
            smin, when = limits.get("min"), limits.get("when")
            if when and "always" in limits and wires.fed(node.id, limits["always"]):
                when = None
            if node.type == "vframes" and field == "frames":
                # Shape-affecting: never offer a count below the highest wired frame.
                smin = wired_frames_floor(wires, node.id)
            if node.type == "transitionimage" and node.fields.get("effect") == "inktransition":
                default = _INK_DEFAULTS.get(field, default)
            if node.type == "slice-3d" and is_word(node.fields.get("preset"), "character"):
                from .sprite_geometry import preset_fields
                value = preset_fields(node.fields).get(field, default)
                default = str(value) if kind == "number" else value
            out.append(SettingSpec("%s.%s" % (node.id, field), node.id, field, kind, label,
                                   default=_field_default(node, field, default),
                                   options=options, node_name=name, min=smin, max=limits.get("max"),
                                   open=limits.get("open", False), locked=locked, when=when))
        if node.type == "image" and node.fields.get("model") == "custom-civitai":
            out.append(SettingSpec("%s.customCivitaiAir" % node.id, node.id, "customCivitaiAir",
                                   "text", "CivitAI model", default=node.fields.get("customCivitaiAir") or "",
                                   node_name=name, locked=locked))
    return out


def _ambiguous(what, key, addresses):
    return NanoodleError("%s name %r is ambiguous — use one of: %s" % (what, key, ", ".join(addresses)),
                         code="ambiguous-name")


def _index(items, *keys):
    """Normalized key -> the items it names, each once, in item order."""
    out = {}
    for item in items:
        for name in {folded(k(item)) for k in keys}:
            out.setdefault(name, []).append(item)
    return out


class _Wired(NamedTuple):
    """Stands where a spec would, for a field that a wire supplies."""
    node_id: str
    field: str


def _wired_error(what, key, wired, graph):
    return NanoodleError(
        "%s %r is wired — a link supplies %s.%s, so it cannot be given" % (what, key, *wired),
        code="wired", node_id=wired.node_id, node_name=display_name(graph.node(wired.node_id)))


def _by_address(specs, links):
    """Normalized "nodeId.field" -> {node id: spec or _Wired}."""
    out = {}
    for s in specs:
        out.setdefault(folded(f"{s.node_id}.{s.field}"), {})[s.node_id] = s
    for l in links:
        if l.to_node is not None:
            out.setdefault(folded(f"{l.to_node}.{l.to_port}"), {})[l.to_node] = _Wired(l.to_node, l.to_port)
    return out


def _addressed(what, key, spelling, found):
    """The one spec an address names. The exact node id wins over ids that differ in case."""
    head = spelling.rpartition(".")[0]
    if head in found:
        found = {head: found[head]}
    if len(found) > 1:
        raise _ambiguous(what, key, ["%s.%s%s" % (nid, s.field, " (wired)" if isinstance(s, _Wired) else "")
                                     for nid, s in found.items()])
    return next(iter(found.values()))


class InputResolver(object):
    """Finds the input a caller's key names. Resolution order (case-insensitive, trimmed):

    1. the input's assigned key (the very name wf.inputs advertises)
    2. "nodeId.field", and bare nodeId when the node has a single input
    3. exact node custom name (node has exactly one derived input -> it; else ambiguous)
    4. the input's label / field name when unique across inputs

    ``unlisted`` inputs answer to their address, label or field when no listed one does.
    Built once for all keys of a run, so many inputs stay cheap.
    """

    def __init__(self, inputs, graph, unlisted=()):
        self._inputs = inputs
        self._graph = graph
        self._keys = _index(inputs, lambda s: s.key)
        self._addresses = _by_address([*inputs, *unlisted], graph.links)
        self._nodes = _index(inputs, lambda s: s.node_id)
        self._names = _index([s for s in inputs if s.node_name], lambda s: s.node_name)
        self._labels = [_index(specs, lambda s: s.label, lambda s: s.field) for specs in (inputs, unlisted)]

    def resolve(self, key):
        spelling = js_trim(str(key))
        k = folded(key)
        if not k:
            raise NanoodleError("empty input name", code="unknown-input")
        # 1. assigned key (unique modulo case; suffixed keys like "Text 2" live here)
        by_key = self._keys.get(k, ())
        if len(by_key) == 1:
            return by_key[0]
        # 2. A friendly label cannot shadow a canonical address. Match the whole
        # qualified address so node IDs containing a dot work as well.
        if k in self._addresses:
            spec = _addressed("input", key, spelling, self._addresses[k])
            if isinstance(spec, _Wired):
                raise _wired_error("input", key, spec, self._graph)
            return spec
        hits = self._nodes.get(k, ())
        hits = [s for s in hits if s.node_id == spelling] or hits
        if len(hits) == 1:
            return hits[0]
        if hits:
            raise self._ambiguous(key, hits)
        # 3. custom node name
        named = self._names.get(k, ())
        if named:
            # Several inputs can share a node name (e.g. a prompt and an optional
            # system message). Its sole required input is still a useful fallback.
            required = [s for s in named if not s.optional]
            if len(named) == 1 or len(required) == 1:
                return named[0] if len(named) == 1 else required[0]
            raise self._ambiguous(key, named)
        # 4. label / field name when unique
        for labels in self._labels:
            hit = labels.get(_OLD_LABELS.get(k, k), ())
            if len(hit) == 1:
                return hit[0]
            if hit:
                raise self._ambiguous(key, hit)
        locked = self._locked(key)
        if locked is not None:
            node = self._graph.node(locked.node_id)
            raise NanoodleError(
                "input %r targets locked node %s (%s) — a locked node always runs with its stored fields"
                % (key, node.id, display_name(node)), code="locked", node_id=node.id, node_name=display_name(node))
        raise NanoodleError(
            "unknown input %r — available inputs: %s"
            % (key, ", ".join(sorted(s.key for s in self._inputs)) or "(none)"), code="unknown-input")

    def _locked(self, key):
        """The input ``key`` would name if its node were not locked, or None."""
        nodes = {n.id: Node(n.id, n.type, {**n.fields, "locked": False}, n.name)
                 for n in self._graph.nodes.values() if locked_node(n)}
        if not nodes:
            return None
        unlocked, unlisted = Graph(nodes, [l for l in self._graph.links if l.to_node in nodes], []), []
        try:
            return InputResolver(derive_inputs(unlocked, unlisted=unlisted), unlocked, unlisted).resolve(key)
        except NanoodleError:
            return None

    @staticmethod
    def _ambiguous(key, specs):
        return _ambiguous("input", key, ["%s.%s" % (s.node_id, s.field) for s in specs])


def resolve_input_key(inputs, key, graph):
    """The input ``key`` names (see InputResolver, which also serves many keys at once)."""
    return InputResolver(inputs, graph).resolve(key)


class SettingResolver(object):
    """Finds the setting a caller's key names: canonical "nodeId.field" before friendly
    names ("Writer.model") and a bare field or label."""

    def __init__(self, settings, graph):
        self._settings = settings
        self._graph = graph
        self._addresses = _by_address(settings, graph.links)
        nodes = {nid: folded(display_name(n)) for nid, n in graph.nodes.items()}
        self._friendly = {}
        for s in settings:
            self._friendly.setdefault((nodes[s.node_id], folded(s.field)), []).append(s)
        self._friendly_wired = {(nodes[l.to_node], folded(l.to_port)): _Wired(l.to_node, l.to_port)
                                for l in graph.links if l.to_node in nodes}
        self._labels = _index(settings, lambda s: s.field, lambda s: s.label)

    def resolve(self, key):
        spelling = js_trim(str(key))
        k = spelling.lower()
        if k in self._addresses:
            # A wired address still owns its key, even though it isn't advertised.
            found = [_addressed("setting", key, spelling, self._addresses[k])]
        else:
            head, _dot, field = k.rpartition(".")
            found = self._friendly.get((head, field))
            if not found and (head, field) in self._friendly_wired:
                found = [self._friendly_wired[head, field]]
            found = found or self._labels.get(k) or ()
        if len(found) > 1:
            raise _ambiguous("setting", key, [s.key for s in found])
        if not found:
            raise NanoodleError(
                "unknown setting %r — available settings: %s"
                % (key, ", ".join(sorted(s.key for s in self._settings)) or "(none)"), code="unknown-setting")
        spec = found[0]
        if isinstance(spec, _Wired):
            raise _wired_error("setting", key, spec, self._graph)
        return spec


def resolve_setting_key(settings, key, graph):
    """The setting ``key`` names (see SettingResolver, which also serves many keys at once)."""
    return SettingResolver(settings, graph).resolve(key)
