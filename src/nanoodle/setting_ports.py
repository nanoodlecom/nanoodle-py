"""The settings that a text wire can fill, by step type.

A Choice, a Text, a Decide or a chat model sets a length, a shape, a voice or an option of the model that way. How
the text is read: wired_settings.py.
"""

import re

_PICTURE = ("size", "aspect", "variations", "seed")
_VIDEO = ("resolution", "aspect", "size", "duration", "fps", "num_samples")
_PIECE = ("start", "length")
_SPOT = ("x", "y")
_SETTING_PORTS = {
    "image": _PICTURE, "edit": _PICTURE, "inpaint": _PICTURE,
    "tvideo": _VIDEO, "ivideo": _VIDEO, "vedit": _VIDEO, "lipsync": _VIDEO,
    "music": ("duration", "num_samples", "seed", "response_format", "instrumental"),
    "remix": ("duration", "response_format", "music_mode", "strength", "repainting_start", "repainting_end"),
    "tts": ("voice", "language", "speed", "response_format"), "transcribe": ("language",),
    "trim": _PIECE, "extractaudio": _PIECE, "trimvideo": _PIECE, "overlayvideo": ("scale", *_SPOT, "start"),
    "lettering": _SPOT, "vlettering": _SPOT,
    "llm": ("temperature", "showThinking"), "resize": ("width", "height"),
}

# The steps that also take a wire into one option of their model, on the port modelOpts.<its key>.
OPTION_STEPS = ("image", "edit", "inpaint", "tvideo", "ivideo", "vedit", "lipsync")
_OPTION_PORT_RE = re.compile(r"modelOpts\.(\w[\w-]*)", re.A)


def option_key(port):
    """The key of the model option that a port fills, or None."""
    found = _OPTION_PORT_RE.fullmatch(port)
    return found and found[1]


def is_setting_port(ntype, port):
    return port in _SETTING_PORTS.get(ntype, ()) or (ntype in OPTION_STEPS and option_key(port) is not None)
