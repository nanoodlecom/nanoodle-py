"""Reading the opt-in model catalog (``Workflow(catalog=...)``).

The library never fetches it. Every gate is permissive: without a catalog, for a
model it does not list, or where its row says nothing, a request goes out as the
graph has it. Only what the catalog states about the model changes a request.
"""

from .fields import number_of
from .unset import js_trim, js_truthy


def catalog_item(catalog, kind, model_id):
    """The first row for a model, or None. Rows are the provider's raw objects."""
    items = catalog.get(kind) if isinstance(catalog, dict) else None
    if not isinstance(items, list):
        return None
    wanted = js_trim(model_id) if isinstance(model_id, str) else model_id
    return next((it for it in items if isinstance(it, dict) and it.get("id") == wanted), None)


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


def video_input_mods(catalog, model_id):
    """The kinds of input a video model's row states, or None when it states none."""
    arch = (catalog_item(catalog, "video", model_id) or {}).get("architecture")
    arch = arch if isinstance(arch, dict) else {}
    if isinstance(arch.get("input_modalities"), list):
        return arch["input_modalities"]
    return str(arch["modality"]).split("->")[0].split("+") if arch.get("modality") else None


def pricing_advertises_refs(pricing):
    """True when a video model's prices name reference images, although its parameters may not."""
    if not pricing:
        return False
    if pricing.get("included_reference_images") is not None or pricing.get("extra_reference_image") is not None:
        return True
    mm = pricing.get("per_second_by_mode") or pricing.get("per_second_by_mode_and_resolution")
    return bool(isinstance(mm, dict) and mm.get("reference_to_video") is not None)
