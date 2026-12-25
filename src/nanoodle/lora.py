"""LoRAs and AIR ids: the request parameters an image or video step's own fields add."""

import re

from .catalog import supported
from .errors import NanoodleError
from .fields import number_of
from .models import (AIR_MODEL_RE, AIR_NO_NEGATIVE_RE, CUSTOM_AIR_MODEL, IMAGE_LORA_RE, IMAGE_NO_LORA_RE,
                     LORA_FAMILIES, LORA_SLOTS)
from .steps import as_dict, model_of, text_field
from .unset import js_string, js_trim


def _refused(message):
    return NanoodleError(message, code="invalid-setting")


def _lora_url(url):
    """The link NanoGPT can download, or the reason it cannot, before a paid request finds out."""
    if re.search(r"\b(civitai\.com|civitai\.red|civit\.ai)\b", url, re.I):
        raise _refused("CivitAI links can't be fetched directly — download the "
                       ".safetensors and re-host it (e.g. on HuggingFace), then paste that URL.")
    if re.search(r"(^|//|\.)huggingface\.co/", url, re.I):
        url = url.replace("/blob/", "/resolve/", 1)
        if not re.search(r"/resolve/.+\.safetensors(\?|$)", url, re.I):
            raise _refused("Link the .safetensors file on HuggingFace: open it and use "
                           "Copy download link (…/resolve/main/your-lora.safetensors).")
        return url
    if re.match(r"^[\w.-]+/[\w.-]+$", url):
        raise _refused("That looks like a HuggingFace repo id — open the .safetensors file "
                       "and copy its download link (…/resolve/main/your-lora.safetensors).")
    if not re.match(r"^https?://", url, re.I):
        raise _refused("LoRA must be a direct https URL to a .safetensors file "
                       "(HuggingFace or any host).")
    return url


def lora_family(model_id):
    model = str(model_id or "").lower()
    return next((family for words, family in LORA_FAMILIES if all(word in model for word in words)), None)


def takes_lora(node, row=None):
    """Do the step's LoRAs go out? The catalog row of a video model lists them. The rows of image
    models never do, so there the id decides."""
    model = model_of(node)
    if lora_family(model) is None:
        return False
    if node.type in ("image", "edit", "inpaint"):
        return bool(IMAGE_LORA_RE.search(model) and not IMAGE_NO_LORA_RE.search(model))
    if node.type not in ("tvideo", "ivideo", "vedit"):
        return False
    params = supported(row)
    if params is None:
        return True
    params = params if params.get("parameters") is None else as_dict(params["parameters"])
    return any(key.lower().startswith("lora_url") for key in params)


def _text(value):
    return "" if value is None else js_trim(js_string(value))


def _rows(fields):
    """The authored (url, strength) pairs; older graphs keep a single one in two fields."""
    rows = fields.get("loras")
    if not isinstance(rows, list):
        rows = [{"url": fields.get("loraUrl"), "strength": fields.get("loraStrength")}]
    pairs = [(_text(row.get("url")), number_of(row.get("strength"))) for row in rows if isinstance(row, dict)]
    return [(url, 1 if strength is None else strength) for url, strength in pairs if url]


def lora_params(node, row=None):
    """The step's LoRAs under the names its model takes them by; {} when it takes none."""
    rows = _rows(node.fields) if takes_lora(node, row) else []
    if not rows:
        return {}
    family = lora_family(model_of(node))
    slots = LORA_SLOTS.get(family, 1)
    loras = [(_lora_url(url), strength) for url, strength in rows[:slots]]
    if slots > 1:
        body = {}
        for i, (url, strength) in enumerate(loras, 1):
            body["lora_url_%d" % i], body["lora_scale_%d" % i] = url, strength
        return body
    url, strength = loras[0]
    if family == "pimage":
        return {"lora_weights": url, "lora_scale": strength}
    return {"lora_url": url, "lora_strength": strength}


_AIR_RE = re.compile(r"(?:(?:civitai|persona):[0-9]+@[0-9]+|runware:[^\s@]+@[^\s@]+)", re.I | re.ASCII)


def _custom_air(value):
    """The AIR id a user gave: an AIR in any case, MODEL@VERSION, or a CivitAI page link."""
    raw = _text(value)
    if not raw:
        raise _refused("select an AIR model — pick a Runware preset or paste civitai:/runware:/persona:…")
    page = re.search(r"civitai\.com/models/([0-9]+)", raw, re.I)
    version = re.search(r"[?&]modelVersionId=([0-9]+)", raw, re.I)
    if re.fullmatch(r"[0-9]+@[0-9]+", raw):
        return "civitai:" + raw
    if page and version:
        return "civitai:%s@%s" % (page[1], version[1])
    if not _AIR_RE.fullmatch(raw):
        raise _refused("AIR must look like civitai:MODEL@VERSION, runware:id@rev, or persona:MODEL@VERSION")
    source, _, rest = raw.partition(":")
    return source.lower() + ":" + rest


def air_params(node):
    """The AIR id of a custom-civitai step, and the negative prompt of any model run by AIR."""
    model = model_of(node)
    custom = model == CUSTOM_AIR_MODEL
    air = _custom_air(node.fields.get("customCivitaiAir")) if custom else model
    body = {"customCivitaiAir": air} if custom else {}
    negative = js_trim(text_field(node, "negativePrompt"))
    if negative and AIR_MODEL_RE.match(air) and not AIR_NO_NEGATIVE_RE.match(air):
        body["negative_prompt"] = negative
    return body
