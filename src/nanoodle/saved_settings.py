"""Settings that need a model entry before a run, even without a wire into a setting.

Omitting a setting can change the bill. For example a model asked for 480p under an unknown
key can make its default 1080p instead. Use the request builders themselves to find which
settings would be left out without a catalog.
"""

from .audio_nodes import audio_params, extra_json, needs_speech_options, opens_track
from .catalog import MODEL_KINDS
from .errors import NanoodleError
from .graph import Node
from .image_options import image_model_opts
from .model_settings import image_settings, nothing_says, video_settings
from .models import current_model
from .planned_settings import UNKNOWN, brought_to
from .setting_ports import is_setting_port
from .steps import as_dict, model_of
from .transcript import OUTPUTS, output_of
from .unset import is_unset, js_string
from .video_jobs import NAMED_JOB_MODELS, SOUND_SWITCHES

# A possible value when an earlier step still has to write the text.
_ANY_TEXT = {"steps": "1", "guidance": "1", "negativePrompt": "any", "promptExpansion": "true", "output": "times"}


def _unplaced(kind, node):
    fields = node.fields
    if kind == "image":
        # A shape saved in modelOpts gives way to the step's own setting when the model lists shapes.
        taken = image_model_opts(fields.get("modelOpts"))
        taken.pop("aspect_ratio", None)
        _, dropped, _ = image_settings(node, None, taken)
    elif kind == "video":
        # Some models read a shape or length under a different key. The sound switch has two names.
        if (model_of(node) in NAMED_JOB_MODELS or any(not is_unset(fields.get(f)) for f in ("aspect", "duration"))
                or any(as_dict(fields.get("modelOpts")).get(k) is not None for k in SOUND_SWITCHES)):
            return True
        _, dropped = video_settings(node, None, {})
    else:
        if node.type == "transcribe":
            return output_of(node) in OUTPUTS[1:]
        if node.type == "remix" and not opens_track(node, None):
            return True   # the model takes either audio or audio_url
        extra = extra_json(node)
        if node.type == "tts" and needs_speech_options(node, extra):
            return True
        sent, dropped = audio_params(node, None, extra)
        if "response_format" in sent and "response_format" not in extra:
            return True
    return any(map(nothing_says, dropped))


def needs_entry(node, model, wires, text_of):
    """Does a saved or wired setting need the model's entry? The model can itself be wired and still unknown."""
    kind, fields = MODEL_KINDS.get(node.type), node.fields
    if (kind in ("image", "video", "model3d")
            and model != current_model(node.type, js_string(fields.get("model") or ""))):
        # These have to be fitted to a different model by wired_model.py.
        if ((kind == "image" and not is_unset(fields.get("size")))
                or any(not is_unset(value) for value in as_dict(fields.get("modelOpts")).values())):
            return True
    if kind not in ("image", "video", "audio"):
        return False
    own = {**fields, "model": "" if model is UNKNOWN else model}
    for port in dict.fromkeys(link.to_port for link in wires):
        if port not in _ANY_TEXT or is_setting_port(node.type, port):
            continue
        text = brought_to(port, wires, text_of)
        if text is not None:
            own[port] = _ANY_TEXT[port] if text is UNKNOWN else text
    try:
        return _unplaced(kind, Node(node.id, node.type, own, node.name))
    except NanoodleError:
        return False  # the step's check reports, for example, a malformed extraJson
