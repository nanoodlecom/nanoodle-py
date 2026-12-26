"""Image, Edit and Inpaint: POST /v1/images/generations."""

import re
import time

from .catalog import catalog_item, image_limit, supported, takes_no_prompt
from .errors import NanoodleError
from .fields import number_of
from .graph import EDIT_IMG_RE
from .inline_images import inline_length, mask_to_source, model_pictures, picture_size, send_pictures, text_length
from .lora import air_params, lora_params
from .media import as_url, b64_image_mime
from .model_settings import image_settings
from .steps import as_dict, media_ports, model_of, prompt_of, text_field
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


# How long the link to a picture may take to show its shape.
_LOOK_S = 10


def _source_size(engine, url):
    """The size of the picture that an edit starts from, None when that cannot be told in time."""
    late = NanoodleError("the picture takes too long to load", code="timeout")
    with engine.step_limit(time.monotonic() + _LOOK_S, late):
        try:
            size = picture_size(url, **engine._local_opts())
        except NanoodleError:
            size = None
    engine.check_cancel()
    return size


def _settings(engine, node, source=None):
    """What the step's own fields add to a request. ``source``: the first picture of an edit, which can
    decide the shape."""
    fields = node.fields
    body = {**image_model_opts(fields.get("modelOpts")), **lora_params(node)}
    seed = number_of(fields.get("seed"))
    if seed is not None:
        body["seed"] = seed
    body.update(air_params(node))
    row = catalog_item(engine.catalog, "image", model_of(node))
    send, not_sent, left_open = image_settings(node, row, body)
    if left_open:
        send, not_sent, _open = image_settings(node, row, body, _source_size(engine, source))
    body.update(engine.own_settings(node, (send, not_sent)))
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
    row = catalog_item(engine.catalog, "image", model_of(node))
    count, most = asked_variations(node.fields.get("variations")), image_limit(row, "max_output_images")
    if most is not None:
        # Some models make, and bill, the same number whatever they are asked for.
        fixed = number_of(as_dict(supported(row)).get("fixed_image_count")) or 0
        count = fixed if fixed > 1 else min(count, most)
    images = _generate(engine, node, on_cost, prompt, _settings(engine, node), n=count)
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
    prompt = "" if takes_no_prompt(engine.catalog, model_of(node)) else js_trim(text_field(node, "prompt"))
    own = _settings(engine, node, images[0])
    return _all_images(engine, send_pictures(
        engine, node, [(url, "source image") for url in images], {"text": text_length(prompt)},
        lambda urls: _generate(engine, node, on_cost, prompt, own, imageDataUrl=urls if len(urls) > 1 else urls[0])))


def run_inpaint(engine, node, inp, on_cost):
    prompt = "" if takes_no_prompt(engine.catalog, model_of(node)) else prompt_of(
        node, "no prompt — say what to paint into the brushed area")
    # The saved picture stands in for a wire that brought nothing, not for a blank one.
    original, brushed = (as_url(node.fields.get(port) if inp.get(port) is None else inp[port])
                         for port in ("image", "mask"))
    (source, what), = model_pictures(engine, node, [(original, "source image")])
    own = _settings(engine, node, original)

    def mask_for(picture):
        return mask_to_source(brushed, picture, **engine._local_opts())

    def paint(picture, mask):
        return _generate(engine, node, on_cost, prompt, own, imageDataUrl=picture, maskDataUrl=mask)
    mask = mask_for(source)
    if source == original:
        return _all_images(engine, paint(source, mask))
    # A copy that was drawn for the model can take more room than the file it was drawn from: a small AVIF
    # is a large PNG.
    drawn = picture_size(source)

    def send(urls):
        same = urls[0] == source or picture_size(urls[0]) == drawn
        return paint(urls[0], mask if same else mask_for(urls[0]))
    beside = {"image": inline_length(mask), "text": text_length(prompt)}
    return _all_images(engine, send_pictures(engine, node, [(source, what)], beside, send))
