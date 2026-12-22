"""What a step cannot run without: a model, its media, enough options, ffmpeg.

One statement of each rule, asked twice: before a run starts, about what the
graph shows, so that no earlier step is paid for a run that is certain to fail,
and again by the engine about the values that actually arrived.
"""

import re

from .audio_nodes import audio_params
from .catalog import catalog_item, chat_model_can, video_input_mods
from .chat_nodes import decide_limits
from .cleanvoice import clean_voice_source
from .decide import check_decide_images, decide_mode, decide_question_for
from .errors import NanoodleError
from .fields import choice_options, is_blank
from .graph import (CLIP_PORT_RE, EDIT_IMG_RE, IMG_PORT_RE, NODE_TYPES, VID_PORT_RE, display_name,
                    optional_node)
from .image_nodes import image_extras, image_model_opts
from .lora import lora_params

# Steps that send fields.model as it stands. A 3D step and Clean voice have a default.
MODEL_STEPS = frozenset(t for t, spec in NODE_TYPES.items()
                        if spec.get("network") and t not in ("model3d", "cleanvoice"))

# type -> ((port, the runner's message when it is empty), ...)
_MEDIA = {
    "vision": (("image", "no image input"),),
    "ivideo": (("image", "no image input"),),
    "resize": (("image", "no image input"),),
    "inpaint": (("image", "no image — upload one, then brush the area to repaint"),
                ("mask", "no mask — brush the area to repaint (white)")),
    "lipsync": (("image", "no image input"), ("audio", "no audio input")),
    "vedit": (("video", "no video input"),),
    "vframes": (("video", "no video input"),),
    "extractaudio": (("video", "no video input"),),
    "soundtrack": (("video", "no video input"), ("audio", "no audio input")),
    "trim": (("audio", "no audio input"),),
    "transcribe": (("audio", "no audio input"),),
    "remix": (("audio", "no audio — wire a source track into the audio port"),),
    "render3d": (("model", "Render 3D needs a model input"),),
    "slice-3d": (("model", "Wire model into slice-3d."),),
    "sprite-stack-render": (("sheet", "Wire sheet into sprite-stack-render."),),
}

_UPLOADS = {
    "upload": ("image", "no image provided — supply it as a run input"),
    "aupload": ("audio", "no audio provided — supply it as a run input"),
    "vupload": ("video", "no video provided — supply it as a run input"),
    "mupload": ("model", "no 3D file — supply a .glb, self-contained .gltf or Gaussian .ply"),
}

# Edit models that demand a FIXED, ORDERED set of input images. Nothing in the live catalog
# declares a minimum — a full 215-model scan (2026-07-31) found no min_items/min_input_images
# field, only free text — so the roles live here. The order IS the slot order: role 1 = the
# ``image`` port, role 2 = ``image2``, … (flux vto auto-detects the wearer either way, but a
# garment-first send is charged and drifts the identity toward the garment photo's model).
IMG_INPUT_ROLES = {
    "flux-pro/v1/vto": ("person", "garment"),
}


def _img_slot(i):
    """Slot index (1-based) -> EDIT_IMG_RE port name."""
    return "image" if i == 1 else "image%d" % i


def _missing_roles(model, ports):
    """Refuse a role-model edit BEFORE the paid call unless every slot is wired.

    Judged by port name, never by count: a lone ``image2`` would otherwise be
    promoted into the person slot and buy a silently wrong result. One image is a
    plain 400 upstream (uncharged); a swapped pair is charged.
    """
    roles = IMG_INPUT_ROLES.get(model, ())
    missing = [r for i, r in enumerate(roles) if _img_slot(i + 1) not in ports]
    if not missing:
        return None
    slots = ", ".join("%s (%s)" % (r, _img_slot(i + 1)) for i, r in enumerate(roles))
    return ("%s needs %d images: %s — %d wired (missing: %s)"
            % (model, len(roles), slots, len(roles) - len(missing), ", ".join(missing)))


def lipsync_needs_portrait(model_id, catalog):
    """Portrait required unless the opt-in catalog marks the model
    image_to_video:false — preset-only avatars (HeyGen Avatar V) and
    song→video generators (PixVerse VibeMV) run from audio alone.
    Mirror of nanoodle-js avatarNeedsPortrait: no catalog / unknown model
    keeps the long-standing portrait requirement."""
    it = catalog_item(catalog, "video", model_id)
    if it is None:
        return True
    caps = it.get("capabilities") or {}
    return bool(caps.get("image_to_video") or it.get("i2v"))


def _refuses_portrait(model_id, catalog):
    """Whether the catalog says so; a row that lists nothing about it does not."""
    item = catalog_item(catalog, "video", model_id) or {}
    stated = bool(item.get("capabilities")) or item.get("i2v") is False
    return stated and not lipsync_needs_portrait(model_id, catalog)


def _missing_model3d(node, ports, wired_fields, catalog):
    from .estimate import MODEL3D_IMAGE_DEFAULT, model3d_input_mods
    mods = model3d_input_mods(node.fields.get("model") or MODEL3D_IMAGE_DEFAULT, catalog)
    image = "image" in ports or bool(node.fields.get("image"))
    prompt = "prompt" in wired_fields or not is_blank(node.fields.get("prompt"))
    if mods.get("mesh"):
        return None if "model" in ports else "Connect a model first."
    if mods["image"] and any(EDIT_IMG_RE.match(p) for p in ports) and not image:
        return "connect the first view to the image port before adding other views"
    if (mods["image"] and image) or (mods["text"] and prompt):
        return None
    if mods["image"] and mods["text"]:
        return "Add a prompt or connect an image first."
    return "Connect an image first." if mods["image"] else "Add a prompt first."


def _missing_text(node, wired_fields):
    if node.type != "edit" or "prompt" in wired_fields or not is_blank(node.fields.get("prompt")):
        return None
    if "model" in wired_fields or re.search(r"upscal", node.fields.get("model") or "", re.I):
        return None   # an upscaler runs with no instruction
    convert = image_model_opts(node.fields.get("modelOpts")).get("vector_operation") == "convert"
    if "modelOpts" in wired_fields or (node.fields.get("model") == "ideogram/vector" and convert):
        return None
    return "no edit instruction"


def _missing_media(node, ports, wired_fields, catalog):
    ntype, fields = node.type, node.fields
    model_known = "model" not in wired_fields
    if ntype in _UPLOADS:
        field, message = _UPLOADS[ntype]
        return None if field in wired_fields or fields.get(field) or optional_node(node) else message
    if ntype == "model3d":
        return _missing_model3d(node, ports, wired_fields, catalog) if model_known else None
    if ntype == "edit":
        roles = _missing_roles(fields.get("model"), ports) if model_known else None
        return roles or (None if any(EDIT_IMG_RE.match(p) for p in ports) else "no image input")
    if ntype == "combine":
        clips = sum(1 for p in ports if CLIP_PORT_RE.match(p) or VID_PORT_RE.match(p))
        return None if clips >= 2 else "wire at least two clips to combine"
    if ntype == "cleanvoice":
        return (None if {"audio", "video"} & ports or "url" in wired_fields or not is_blank(fields.get("url"))
                else "no audio — wire audio or a video in, or paste a public link to the recording")
    for port, message in _MEDIA.get(ntype, ()):
        if port in ports or (ntype == "inpaint" and fields.get(port)):
            continue
        if ntype == "lipsync" and port == "image" and not (
                model_known and lipsync_needs_portrait(fields.get("model"), catalog)):
            continue
        return message
    return None


# Text arriving by wire does not change whether the stored settings can be sent.
_TEXT_FIELDS = {"prompt", "lyrics"}


def _check_settings(node, wired_fields):
    """Refuse stored settings that no request can carry, by putting them together as the request will."""
    if not wired_fields <= _TEXT_FIELDS:
        return      # the settings that count arrive later
    if node.type in ("image", "edit", "inpaint"):
        image_extras(node)
    elif node.type in ("tvideo", "ivideo", "vedit"):
        lora_params(node)
    elif node.type in ("music", "tts", "remix"):
        audio_params(node)


def _check_model_input(node, ports, catalog):
    """Refuse media the catalog knows the model cannot take: it is billed and not seen."""
    images = sum(1 for port in ports if IMG_PORT_RE.match(port))
    model = node.fields.get("model")
    if node.type == "decide":
        check_decide_images(images, decide_limits(catalog, model))
        return
    refused = None
    if node.type == "lipsync" and "image" in ports and _refuses_portrait(model, catalog):
        refused = "takes no portrait — remove the image wire, or pick a model that animates one"
    elif node.type == "vedit" and "image" in ports and "image" not in (video_input_mods(catalog, model) or ["image"]):
        refused = "takes no character image — remove the image wire, or pick a model that does"
    elif node.type == "model3d" and any(EDIT_IMG_RE.match(port) for port in ports):
        from .estimate import MODEL3D_IMAGE_DEFAULT, model3d_input_mods
        takes = model3d_input_mods(model or MODEL3D_IMAGE_DEFAULT, catalog)
        if not takes["image"] and not takes["mesh"]:
            refused = "takes text only — remove the image wire, or pick a model that takes pictures"
    if refused:
        raise NanoodleError("%s %s" % (model, refused), code="unsupported-model-input")
    images = images if node.type == "llm" else int(node.type == "vision")
    audio = node.type == "llm" and "audio" in ports
    for wired, capability, what in ((images, "vision", "see images"), (audio, "audio_input", "hear audio")):
        if wired and not chat_model_can(catalog, model, capability):
            raise NanoodleError("%s can't %s — pick a model that can, or unwire the input" % (model, what),
                                code="unsupported-model-input")


def check_step(node, ports, wired_fields=(), catalog=None):
    """Raise the first reason ``node`` cannot run.

    ``ports``: the input ports that have a value. ``wired_fields``: fields whose
    value a wire brings later, so what is stored there says nothing yet.
    """
    ports, wired_fields = set(ports), set(wired_fields)
    if node.type in MODEL_STEPS and "model" not in wired_fields and is_blank(node.fields.get("model")):
        raise NanoodleError("pick a model first", code="no-model")
    message = _missing_media(node, ports, wired_fields, catalog) or _missing_text(node, wired_fields)
    if node.type == "choice" and "options" not in wired_fields and not choice_options(node.fields.get("options")):
        message = "no options — this Choice has no options to pick from"
    if message:
        raise NanoodleError(message, code="missing-input")
    _check_settings(node, wired_fields)
    if "model" not in wired_fields:
        _check_model_input(node, ports, catalog)
    if node.type == "cleanvoice" and not {"audio", "video", "url"} & (ports | wired_fields):
        clean_voice_source({}, node.fields)
    if node.type == "decide":
        mode = decide_mode(node.fields)
        reads = {"choose": "options", "score": "levels"}.get(mode)
        if ("mode" in wired_fields and node.fields.get("branch") is not True) or reads in wired_fields:
            return
        decide_question_for(mode, node.fields, sum(1 for p in ports if IMG_PORT_RE.match(p)))


def check_tools(node, ports=()):
    """Raise when a program the step always needs is not installed. ``ports`` are the wired ones."""
    shrinks = node.type == "decide" and any(IMG_PORT_RE.match(port) for port in ports)
    if node.spec().get("ffmpeg") or shrinks:
        from .local_media import require_tool   # only local steps load the ffmpeg code
        try:
            require_tool("ffmpeg")
        except NanoodleError as error:
            raise NanoodleError("%s (node %s, %s)" % (error, node.id, display_name(node)),
                                code=error.code, node_id=node.id, node_name=display_name(node)) from None
