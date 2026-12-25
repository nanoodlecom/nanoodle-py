"""LLM and Vision (POST /api/v1/chat/completions) and Decide (POST /api/v1/decisions)."""

import re

from .catalog import catalog_item, chat_model_can
from .decide import DECIDE_ENDPOINT, DecideGateClosed, decide_image_limits, decide_run
from .errors import NanoodleError
from .fields import is_true, number_of
from .graph import IMG_PORT_RE
from .inline_images import inline_length, send_pictures, text_length
from .media import MediaRef, as_url, check_inline_clip, clip_type, is_data_url, make_data_url, sound_format
from .model_settings import chat_settings
from .models import FIXED_SAMPLING_MODELS
from .steps import as_dict, media_ports, model_of, prompt_of, text_field
from .unset import js_trim

CHAT_ENDPOINT = "/api/v1/chat/completions"
# It writes the parts of a program's diff again that did not fit. The specs name it.
MAKER_REPAIR_MODEL = "tencent/hy4-flash"


def _inlined(engine, source):
    """A sound or clip as a data: URL. A hosted one is read, without credentials."""
    url = as_url(source)
    if is_data_url(url):
        return url
    mime, data = engine.read_media(url)
    return make_data_url(data, mime)


def _audio_part(url, fmt):
    """Bare base64 and a format, never a link, which the model would read as garbage audio in a paid request."""
    return {"type": "input_audio", "input_audio": {"data": url.partition(",")[2], "format": fmt}}


def _audio_input(engine, source):
    url = _inlined(engine, source)
    check_inline_clip(url, "audio")
    return _audio_part(url, sound_format(url))


def endpoint_audio(engine, source):
    """The same part for a custom endpoint, whose limits only its owner knows."""
    url = _inlined(engine, source)
    return _audio_part(url, sound_format(url) or "wav")


def _video_input(engine, source):
    """The provider opens an https link itself. Any other clip goes inline, under its real type."""
    url = as_url(source)
    if not re.match("https:", url, re.I):
        url = _inlined(engine, source)
        check_inline_clip(url, "video")
        mime = clip_type(url)
        if url[5:5 + len(mime)].lower() != mime:
            url = "data:%s;base64,%s" % (mime, url.partition(",")[2])
    return {"type": "video_url", "video_url": {"url": url}}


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


def _chat(engine, node, on_cost, messages, temperature=0.8, reasoning_effort=None, model=None, heard=None,
          **options):
    """The answer to one request. With ``heard`` it comes in pieces, which that gets (ChatStream)."""
    model = model or model_of(node)
    body = {"model": model, "messages": messages, **options}
    if model not in FIXED_SAMPLING_MODELS:
        body["temperature"] = temperature
        if reasoning_effort:
            body["reasoning_effort"] = reasoning_effort
    if heard and not engine.pays_per_call():
        body.update(stream=True, stream_options={"include_usage": True})
        return engine._streamed_json(CHAT_ENDPOINT, body, heard, on_cost)
    return engine._billed_json(engine._post_json(CHAT_ENDPOINT, body), on_cost)


def run_llm(engine, node, inp, on_cost):
    fields = node.fields
    prompt = prompt_of(node, "no prompt")
    pictures = [(url, "wired image") for url in media_ports(inp, IMG_PORT_RE)]
    clips, taken = [], 0        # what goes out beside the pictures, and the characters it takes
    if inp.get("audio"):
        clips.append(_audio_input(engine, inp["audio"]))
        taken += len(clips[-1]["input_audio"]["data"])
    if inp.get("video"):
        clips.append(_video_input(engine, inp["video"]))
        taken += inline_length(clips[-1]["video_url"]["url"])
    system = js_trim(text_field(node, "system"))
    temperature, max_tokens = number_of(fields.get("temperature")), number_of(fields.get("maxTokens"))
    options = engine.own_settings(node, chat_settings(node, catalog_item(engine.catalog, "chat", model_of(node))))
    if temperature is not None:
        options["temperature"] = temperature
    if max_tokens:      # a cap of zero is no cap, as the estimate prices it
        options["max_tokens"] = int(max_tokens)
    # A model without structured output bills the JSON format and answers nothing.
    if fields.get("format") == "JSON" and chat_model_can(engine.catalog, model_of(node), "structured_output"):
        options["response_format"] = {"type": "json_object"}

    def send(urls):
        parts = [*map(_image_part, urls), *clips]
        messages = [{"role": "system", "content": system}] if system else []
        messages.append({"role": "user", "content": [{"type": "text", "text": prompt}, *parts] if parts else prompt})
        return _chat(engine, node, on_cost, messages, **options)

    # A chat model reads whole documents, so here the text needs room of its own.
    answer = send_pictures(engine, node, pictures, taken + text_length(prompt) + text_length(system), send)
    return {"text": _reply_text(answer, show_thinking=is_true(fields.get("showThinking")))}


def ask_maker(engine, node, on_cost, messages, repair, effort, heard):
    """The text of one answer for a step in which a model writes a program (makers.py). ``repair`` asks the
    small model for repairs and not the step's own."""
    if repair:
        options = {"model": MAKER_REPAIR_MODEL, "temperature": 0, "reasoning_effort": "none"}
    else:
        options = {"reasoning_effort": effort}
        temperature, max_tokens = (number_of(node.fields.get(field)) for field in ("temperature", "maxTokens"))
        if temperature is not None:
            options["temperature"] = temperature
        if max_tokens:
            options["max_tokens"] = int(max_tokens)
        if node.fields.get("format") == "JSON":
            options["response_format"] = {"type": "json_object"}
    return _reply_text(_chat(engine, node, on_cost, messages, heard=heard, **options))


def run_vision(engine, node, inp, on_cost):
    question = js_trim(text_field(node, "q")) or "Describe this image."

    def send(urls):
        content = [{"type": "text", "text": question}, *map(_image_part, urls)]
        return _chat(engine, node, on_cost, [{"role": "user", "content": content}])

    pictures = [(as_url(inp["image"]), "image")]
    return {"text": _reply_text(send_pictures(engine, node, pictures, text_length(question), send))}


def decide_limits(catalog, model_id):
    """What the catalog says about a decision model's images, under decision or else under chat. A row
    without decision_input (the short model list) says nothing, which is not "text only"."""
    rows = [as_dict(catalog_item(catalog, kind, model_id)).get("decision_input") for kind in ("decision", "chat")]
    stated = next((row for row in rows if isinstance(row, dict)), None)
    return decide_image_limits(stated, stated is not None)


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
