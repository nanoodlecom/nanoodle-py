"""Image, Edit and Inpaint: POST /v1/images/generations."""

import re

from .catalog import catalog_item, image_limit
from .errors import NanoodleError
from .fields import number_of
from .graph import EDIT_IMG_RE
from .inline_images import send_pictures
from .lora import air_params, lora_params
from .media import MEDIA_INLINE_MAX, as_url, b64_image_mime
from .model_settings import image_settings
from .steps import media_ports, model_of, prompt_of, text_field
from .unset import js_string, js_trim

IMG_ENDPOINT = "/v1/images/generations"          # note: NOT /api/v1

# Model options may tune a generation, but not replace what the step owns or
# carry routing and authentication settings.
_PROTECTED_OPT_RE = re.compile(
    r"(?:model|prompt|size|n|responseformat|image|images|imageurl|imagedataurl|mask|maskurl|maskdataurl|key|apikey"
    r"|xapikey|token|accesstoken|authorization|auth|headers|url|endpoint|baseurl|method|body|credentials|proxy|runid"
    r"|requestid|isapirequest|paymentsource|paymentid|tojson|proto|prototype|constructor)", re.I | re.ASCII)


def image_model_opts(opts):
    if not isinstance(opts, dict):
        return {}
    return {k: v for k, v in opts.items() if not _PROTECTED_OPT_RE.fullmatch(re.sub(r"[_-]", "", js_string(k)))}


def asked_variations(value):
    """How many pictures an Image step asks for: at least one, whatever is stored."""
    return max(1, int(number_of(value) or 1))


def _settings(engine, node):
    """What the step's own fields add to a request."""
    fields = node.fields
    body = {**image_model_opts(fields.get("modelOpts")), **lora_params(node)}
    seed = number_of(fields.get("seed"))
    if seed is not None:
        body["seed"] = seed
    body.update(air_params(node))
    row = catalog_item(engine.catalog, "image", model_of(node))
    body.update(engine.own_settings(node, image_settings(node, row, body)))
    return body


# How base64 begins. Text that begins otherwise holds no picture.
_BASE64_START = re.compile(r"\s*[\w+/-]\s*[\w+/-]", re.ASCII)


def _images(answer):
    """[(url, layer)] of the usable items, in the order they came."""
    items = answer.get("data") if isinstance(answer, dict) else None
    found = []
    for item in items if isinstance(items, list) else ():
        if not isinstance(item, dict):
            continue
        b64, url = item.get("b64_json"), item.get("url")
        if isinstance(b64, str) and _BASE64_START.match(b64):
            url = "data:%s;base64,%s" % (b64_image_mime(b64), b64)
        if isinstance(url, str) and url:
            found.append((url, item.get("layer")))
    if not found:
        raise NanoodleError("no image in response", code="empty-result")
    return found


def _generate(engine, node, on_cost, prompt, own, n=1, **sources):
    """``own`` are the _settings of the step. Ask for them once: each one that is not used is reported."""
    body = {"model": model_of(node), "n": n, "response_format": "b64_json"}
    if prompt:
        body["prompt"] = prompt  # omit when blank — upscalers run with no instruction
    body.update(sources)
    body.update(own)
    return _images(engine._billed_json(engine._post_json(IMG_ENDPOINT, body), on_cost))


def _all_images(engine, images):
    """Edit and Inpaint: every picture the model returned. ``image`` is the
    first, ``images`` all of them, and ``layers`` the layer descriptions aligned
    with them, when a layer-decomposition model gives any."""
    refs = [engine._media_ref(url) for url, _layer in images]
    layers = [layer for _url, layer in images]
    out = {"image": refs[0], "images": refs}
    if any(layer is not None for layer in layers):
        out["layers"] = layers
    return out


def run_image(engine, node, inp, on_cost):
    prompt = prompt_of(node, "no prompt")
    count = asked_variations(node.fields.get("variations"))
    most = image_limit(catalog_item(engine.catalog, "image", model_of(node)), "max_output_images")
    images = _generate(engine, node, on_cost, prompt, _settings(engine, node),
                       n=count if most is None else min(count, most))
    refs = [engine._media_ref(url) for url, _layer in images]
    chosen = int(number_of(node.fields.get("sel")) or 0)
    return {"image": refs[min(max(0, chosen), len(refs) - 1)], "images": refs}


def run_edit(engine, node, inp, on_cost):
    images = media_ports(inp, EDIT_IMG_RE)
    most = image_limit(catalog_item(engine.catalog, "image", model_of(node)), "max_input_images")
    if most is not None and len(images) > most:
        # A graph can hold more references than the model it was switched to takes.
        engine.input_dropped(node, "dropped %d image(s) over this model's limit of %d" % (len(images) - most, most))
        images = images[:most]
    prompt, own = js_trim(text_field(node, "prompt")), _settings(engine, node)
    return _all_images(engine, send_pictures(
        engine, node, [(url, "source image") for url in images], 0,
        lambda urls: _generate(engine, node, on_cost, prompt, own, imageDataUrl=urls if len(urls) > 1 else urls[0])))


def run_inpaint(engine, node, inp, on_cost):
    from .inline_images import mask_to_source
    prompt = prompt_of(node, "no prompt — say what to paint into the brushed area")
    # The saved picture stands in for a wire that brought nothing, not for a blank one.
    source, mask = (as_url(node.fields.get(port) if inp.get(port) is None else inp[port]) for port in ("image", "mask"))
    if len(source) > MEDIA_INLINE_MAX:
        raise NanoodleError("the image to repaint is too large to send (~4 MB max) — use a smaller one",
                            code="body-too-large")
    mask = mask_to_source(mask, source, **engine._local_opts())
    return _all_images(engine, _generate(engine, node, on_cost, prompt, _settings(engine, node),
                                         imageDataUrl=source, maskDataUrl=mask))
