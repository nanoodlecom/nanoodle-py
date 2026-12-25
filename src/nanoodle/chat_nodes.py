"""LLM and Vision (POST /api/v1/chat/completions) and Decide (POST /api/v1/decisions)."""

import re

from .catalog import catalog_item, chat_model_can
from .decide import DECIDE_ENDPOINT, DecideGateClosed, decide_image_limits, decide_run
from .errors import NanoodleError
from .fields import is_true, number_of
from .graph import IMG_PORT_RE
from .inline_images import send_pictures, text_length
from .media import MEDIA_INLINE_MAX, MediaRef, as_url, is_data_url, make_data_url
from .models import FIXED_SAMPLING_MODELS
from .steps import as_dict, media_ports, model_of, prompt_of, text_field
from .unset import js_trim

CHAT_ENDPOINT = "/api/v1/chat/completions"
_AUDIO_FORMATS = {"mpeg": "mp3", "x-wav": "wav", "wave": "wav"}


def _audio_part(url):
    """Inline audio as an input_audio part: bare base64 and a format, never a link,
    which the model would read as garbage audio in a paid request."""
    if not is_data_url(url):
        raise NanoodleError("audio input must be a data: or http(s) URL", code="invalid-input")
    if len(url) > MEDIA_INLINE_MAX:
        raise NanoodleError("audio clip is too large to inline (~4 MB send limit) — use a shorter clip",
                            code="body-too-large")
    head, _, data = url.partition(",")
    subtype = re.match(r"data:[^;/]*/([^;]+)", head, re.I)
    fmt = subtype[1].lower() if subtype else "wav"
    return {"type": "input_audio", "input_audio": {"data": data, "format": _AUDIO_FORMATS.get(fmt, fmt)}}


def audio_input(engine, source):
    """The input_audio part for a sound; a hosted one is read, without credentials."""
    url = as_url(source)
    if not is_data_url(url):
        mime, data = engine.read_media(url)
        url = make_data_url(data, mime)
    return _audio_part(url)


def _image_part(url):
    return {"type": "image_url", "image_url": {"url": url}}


def _joined(value):
    """Text given as text or as a list of texts or {"text"} parts; other parts are skipped.
    None when it is neither."""
    if isinstance(value, str):
        return value
    if not isinstance(value, list):
        return None
    parts = (part.get("text") if isinstance(part, dict) else part for part in value)
    return "".join(part for part in parts if isinstance(part, str))


def _reply_text(answer, show_thinking=False):
    """The assistant's text. An empty reply is a result: it was billed and it is what was said."""
    choices = as_dict(answer).get("choices")
    message = as_dict(as_dict(choices[0]).get("message")) if isinstance(choices, list) and choices else {}
    text = _joined(message.get("content"))
    if text is None:
        raise NanoodleError("no text in response", code="empty-result")
    thinking = _joined(message.get("reasoning")) if show_thinking else None
    return "```thinking\n%s\n```\n\n%s" % (thinking, text) if thinking else text


def _chat(engine, node, on_cost, messages, temperature=0.8, reasoning_effort=None, **options):
    model = model_of(node)
    body = {"model": model, "messages": messages, **options}
    if model not in FIXED_SAMPLING_MODELS:
        body["temperature"] = temperature
        if reasoning_effort:
            body["reasoning_effort"] = reasoning_effort
    return engine._billed_json(engine._post_json(CHAT_ENDPOINT, body), on_cost)


def run_llm(engine, node, inp, on_cost):
    fields = node.fields
    prompt = prompt_of(node, "no prompt")
    pictures = [(url, "wired image") for url in media_ports(inp, IMG_PORT_RE)]
    sound = [audio_input(engine, inp["audio"])] if inp.get("audio") else []
    system = js_trim(text_field(node, "system"))
    temperature, max_tokens = number_of(fields.get("temperature")), number_of(fields.get("maxTokens"))
    effort = "" if isinstance(node.fields.get("reasoningEffort"), (dict, list)) else text_field(node, "reasoningEffort")
    options = {"reasoning_effort": effort if effort not in ("", "default") else None}
    if temperature is not None:
        options["temperature"] = temperature
    if max_tokens:      # a cap of zero is no cap, as the estimate prices it
        options["max_tokens"] = int(max_tokens)
    # A model without structured output bills the JSON format and answers nothing.
    if fields.get("format") == "JSON" and chat_model_can(engine.catalog, model_of(node), "structured_output"):
        options["response_format"] = {"type": "json_object"}

    def send(urls):
        parts = [*map(_image_part, urls), *sound]
        messages = [{"role": "system", "content": system}] if system else []
        messages.append({"role": "user", "content": [{"type": "text", "text": prompt}, *parts] if parts else prompt})
        return _chat(engine, node, on_cost, messages, **options)

    # A chat model reads whole documents, so here the text needs room of its own.
    other = text_length(prompt) + text_length(system) + sum(len(part["input_audio"]["data"]) for part in sound)
    answer = send_pictures(engine, node, pictures, other, send)
    return {"text": _reply_text(answer, show_thinking=is_true(fields.get("showThinking")))}


def run_vision(engine, node, inp, on_cost):
    question = js_trim(text_field(node, "q")) or "Describe this image."

    def send(urls):
        content = [{"type": "text", "text": question}, *map(_image_part, urls)]
        return _chat(engine, node, on_cost, [{"role": "user", "content": content}])

    pictures = [(as_url(inp["image"]), "image")]
    return {"text": _reply_text(send_pictures(engine, node, pictures, text_length(question), send))}


def decide_limits(catalog, model_id):
    """What the catalog says about a decision model's images. A row without
    decision_input (the short model list) says nothing, which is not "text only"."""
    row = as_dict(as_dict(catalog_item(catalog, "chat", model_id)).get("decision_input"))
    return decide_image_limits(row, bool(row))


def run_decide(engine, node, inp, on_cost):
    """One typed question to a decision model. Bills the answer's usage.cost (pick:
    both calls). A closed yes/no gate raises DecideGateClosed, which the run
    settles as status "gated", not as an error."""
    from .local_media import fit_image_jpeg

    def send(body):
        return as_dict(engine._billed_json(engine._post_json(DECIDE_ENDPOINT, body), on_cost, usage_cost=True))

    def fit(url, max_dim, budget):
        return fit_image_jpeg(url, max_dim, budget, **engine._local_opts())

    def media(out):
        if out and out.get("image") and not isinstance(out["image"], MediaRef):
            out["image"] = engine._media_ref(out["image"])
        return out

    model = model_of(node)
    try:
        return media(decide_run(node.fields, model, as_url(inp.get("text")), media_ports(inp, IMG_PORT_RE),
                                decide_limits(engine.catalog, model), send, fit, together=engine.together))
    except DecideGateClosed as closed:
        media(closed.out)
        raise
