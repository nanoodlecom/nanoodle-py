"""Reading the opt-in model catalog (``Workflow(catalog=...)``).

A run can fetch a missing list to place a setting or plan a job (model_lists.py).
When a saved setting needs the model's entry and none is available, the step
reports any setting it cannot send. A wire into a setting requires an entry.
"""

import re

from .errors import NanoodleError
from .fields import number_of
from .models import LEGACY_MAGIXX, MAGIXX, NO_PROMPT_MODELS
from .unset import js_string, js_trim, js_truthy

# Step type -> the catalog list with its models. These are also the steps that NanoGPT bills: a type that is
# not here is a free local step.
MODEL_KINDS = {
    "llm": "chat", "vision": "chat", "game": "chat", "draw2d": "chat", "skeleton": "chat", "build3d": "chat", "trainnet": "chat", "animated": "chat", "facerig": "chat",
    "motiondirector": "chat", "artdirector": "chat",
    "decide": "decision", "decide-branch": "decision",
    "image": "image", "edit": "image", "inpaint": "image",
    "tvideo": "video", "ivideo": "video", "vedit": "video", "lipsync": "video",
    "music": "audio", "remix": "audio", "tts": "audio", "transcribe": "audio", "cleanvoice": "audio",
    "splitsong": "audio", "videosound": "audio",
    "model3d": "model3d",
}


def current_video_rows(items):
    """Keep every current row in order. Use older MAGIXX metadata only if no current row exists."""
    current = any(isinstance(row, dict) and row.get("id") == MAGIXX for row in items)
    for row in items:
        if isinstance(row, dict) and row.get("id") == LEGACY_MAGIXX:
            if not current:
                yield {**row, "id": MAGIXX}
        else:
            yield row


def catalog_item(catalog, kind, model_id):
    """The first row for a model, or None. Read aliases without changing the caller's catalog."""
    items = catalog.get(kind) if isinstance(catalog, dict) else None
    if not isinstance(items, list):
        return None
    wanted = js_trim(model_id) if isinstance(model_id, str) else model_id
    if kind == "video" and wanted in (LEGACY_MAGIXX, MAGIXX):
        wanted, items = MAGIXX, current_video_rows(items)
    return next((it for it in items if isinstance(it, dict) and it.get("id") == wanted), None)


def no_entry(what, rows, model):
    """The error for a step that only the entry of its model can explain, when no list has it. ``what``: how the website
    calls the list."""
    return NanoodleError("The %s model list has no “%s”, so nothing says how to ask it for this. Pick another model."
                         % (what, model) if rows else "The %s model list is unavailable. Check your connection and try "
                         "again once it loads." % what, code="unsupported-model-input")


def supported(item):
    """The row's supported_parameters, or None when it does not describe them."""
    params = item.get("supported_parameters") if item else None
    if isinstance(params, dict):
        return params
    return {} if js_truthy(params) else None


def chat_model_can(catalog, model_id, capability):
    """False only for a model whose row lists its capabilities without this one."""
    item = catalog_item(catalog, "chat", model_id)
    capabilities = item.get("capabilities") if item else None
    return not isinstance(capabilities, dict) or bool(capabilities.get(capability))


def image_limit(item, key):
    """max_output_images or max_input_images of an image model's row: 1 when a
    listed model does not say, None (no limit known) when it is not listed."""
    if item is None:
        return None
    limit = number_of((supported(item) or {}).get(key))
    return int(limit) if limit and limit >= 1 else 1


def takes_no_prompt(catalog, model_id):
    """Does this image model work from the picture alone, such as one that removes the background? The catalog says so,
    and without it our own list."""
    rule = (supported(catalog_item(catalog, "image", model_id)) or {}).get("prompt_length")
    says = rule.get("status") if isinstance(rule, dict) else None
    return says == "not_applicable" if js_truthy(says) else js_trim(js_string(model_id or "")) in NO_PROMPT_MODELS


def input_mods(row):
    """The input kinds of a video row, such as text and image. The two lists of a row differ on a few models, and the
    editor goes by this one."""
    arch = row.get("architecture")
    arch = arch if isinstance(arch, dict) else {}
    if js_truthy(arch.get("modality")):
        return js_string(arch["modality"]).split("->")[0].split("+")
    listed = arch.get("input_modalities")
    return listed if isinstance(listed, list) else []


def pricing_advertises_refs(pricing):
    """True when a video model's prices name reference images, although its parameters may not."""
    if not pricing:
        return False
    if pricing.get("included_reference_images") is not None or pricing.get("extra_reference_image") is not None:
        return True
    mm = pricing.get("per_second_by_mode") or pricing.get("per_second_by_mode_and_resolution")
    return bool(isinstance(mm, dict) and mm.get("reference_to_video") is not None)


# ---- 3D models ------------------------------------------------------------------

# Image→3D (Tripo) takes a photo only. Hunyuan Rapid takes text and an optional image.
MODEL3D_IMAGE_DEFAULT = "tripo3d/v2.5"
MODEL3D_TEXT_DEFAULT = "wavespeed-ai/hunyuan-3d-v3.1-rapid"
# (image, text, mesh) of models whose workflows also work without a catalog, which takes precedence.
_MODEL3D_INPUTS = {
    "hyper3d/rigging": (True, False, True),
    "hyper3d/lowpoly": (True, True, True),
    "tripo3d/segment": (False, False, True),
    MODEL3D_IMAGE_DEFAULT: (True, False, False),
    MODEL3D_TEXT_DEFAULT: (True, True, False),
}


def model3d_input_mods(catalog, model_id):
    """Which of "image", "text" and "mesh" this 3D model takes. An unknown one takes both of the first two,
    and "mesh" is None when nobody knows: a wired mesh goes out, but none is asked for."""
    row = catalog_item(catalog, "model3d", model_id) or {}
    stated = row.get("modalities")
    if not isinstance(stated, list):
        arch = row.get("architecture")
        stated = arch.get("input_modalities") if isinstance(arch, dict) else None
    # A row that names no kind this package knows says nothing.
    if isinstance(stated, list) and any(kind in stated for kind in ("image", "text", "3d")):
        return {"image": "image" in stated, "text": "text" in stated, "mesh": "3d" in stated}
    image, text, mesh = _MODEL3D_INPUTS.get(js_trim(js_string(model_id or "")), (True, True, None))
    return {"image": image, "text": text, "mesh": mesh}


def model3d_returns(catalog, model_id):
    """(the kinds of file that a 3D model returns or None when the catalog does not say, the port of its only
    picture or None). The description names what the pictures show."""
    row = catalog_item(catalog, "model3d", model_id) or {}
    arch = row.get("architecture")
    returns = arch.get("output_modalities") if isinstance(arch, dict) else None
    if not isinstance(returns, list):
        return None, None
    ports = [port for port, words in (("depth", "depth"), ("normals", "normals"), ("mask", "mask|validity"))
             if re.search(r"\b(?:%s)\b" % words, str(row.get("description") or ""), re.I | re.A)]
    return returns, ports[0] if "image" in returns and len(ports) == 1 else None
