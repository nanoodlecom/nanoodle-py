"""All the pictures of a step at once: a wire from its output ``images`` brings them as a list. Which inputs take the
whole list. Every other input takes the first picture.
"""

import re

from .catalog import catalog_item
from .graph import EDIT_IMG_RE, IMG_PORT_RE
from .model3d_request import in_any_order
from .models import IMG_INPUT_ROLES
from .steps import model_of

# The steps that work with every picture that comes, and their ports for them.
_TAKES_ALL = {**dict.fromkeys(("edit", "composite", "game", "draw2d", "build3d", "trainnet", "animated"), EDIT_IMG_RE),
              **dict.fromkeys(("llm", "decide"), IMG_PORT_RE)}
# The extra inputs of a video step that go out as one list. A keyframe is a single picture with its time.
_VIDEO_LIST_RE = re.compile("(?:ref|refvideo|refaudio|middle)[0-9]*")


def takes_list(node, port, catalog):
    """Does this input take a whole list? Not where each place has a meaning of its own: a picture too many would push the
    next one into the wrong place. ``node`` has its fields as they run."""
    if node.type == "endpoint" or _VIDEO_LIST_RE.fullmatch(port):
        return True
    if node.type == "model3d":
        return EDIT_IMG_RE.match(port) is not None and in_any_order(catalog_item(catalog, "model3d", model_of(node)))
    pattern = _TAKES_ALL.get(node.type)
    return pattern is not None and pattern.match(port) is not None and not (
        node.type == "edit" and model_of(node) in IMG_INPUT_ROLES)
