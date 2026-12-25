"""Music, Speech, Remix and Clean voice (POST /api/v1/audio/speech, answered at once
or by a job to poll) and Transcribe (POST /api/v1/audio/transcriptions)."""

import urllib.parse

from .billing import cost_from_headers
from .catalog import catalog_item
from .cleanvoice import CLEANVOICE_DEFAULT_MODEL, clean_voice_error, clean_voice_extra, clean_voice_source
from .errors import NanoodleError
from .fields import is_blank, strict_json
from .http_pool import origin_of
from .media import (MAKE_SMALLER, MEDIA_INLINE_MAX, TRANSCRIBE_MAX_BYTES, MediaRef, as_url, is_data_url, is_page_type,
                    make_data_url, media_type, parse_data_url)
from .model_settings import audio_settings
from .models import AUDIO_URL_MODELS, SONG_COUNT_RE, audio_dropped_keys
from .steps import DONE, FAILED, as_dict, failure_reason, first_text, model_of, prompt_of, text_field
from .transport import encode_multipart
from .unset import js_string, js_trim

AUDIO_ENDPOINT = "/api/v1/audio/speech"
AUDIO_STATUS = "/api/tts/status"
TRANSCRIBE_ENDPOINT = "/api/v1/audio/transcriptions"

_FORMAT_MIME = {"mp3": "audio/mpeg", "opus": "audio/ogg", "aac": "audio/aac",
                "flac": "audio/flac", "wav": "audio/wav", "pcm": "audio/wav"}


def is_json_type(mime):
    return mime is not None and (mime in ("application/json", "text/json") or mime.endswith("+json"))


def extra_json(node):
    """The advanced parameters, the author's own request keys. Raises on what cannot be sent, so
    asking before the run finds it before anything is paid."""
    extra = node.fields.get("extraJson")
    if not extra or is_blank(extra):
        return {}
    try:
        parsed = strict_json(extra) if isinstance(extra, str) else extra
    except (ValueError, RecursionError):
        parsed = None
    if not isinstance(parsed, dict):
        raise NanoodleError("advanced params: extraJson must be a JSON object", code="invalid-setting")
    return parsed


def audio_params(engine, node):
    """What a Music, Speech or Remix request sends: the step's own settings, and the advanced
    parameters over them."""
    extra = extra_json(node)
    send, not_sent = audio_settings(node, catalog_item(engine.catalog, "audio", model_of(node)))
    not_sent = [entry for entry in not_sent if entry.get("key", entry["field"]) not in extra]
    body = {**engine.own_settings(node, (send, not_sent)), **extra}
    if node.type != "tts":
        # The step keeps one track, so more must never be ordered: without a count
        # the model makes one.
        body = {k: v for k, v in body.items() if not SONG_COUNT_RE.fullmatch(js_string(k))}
    return body


def _request_body(model, text, extra):
    body = {"model": model, "input": text, **extra}
    dropped = audio_dropped_keys(model)
    if not dropped:
        return body
    takes_text_as = "style" if "prompt" in dropped else "prompt"
    if is_blank(body.get(takes_text_as)):
        body[takes_text_as] = text
    return {k: v for k, v in body.items() if k not in dropped}


def _audio_url(answer):
    data = as_dict(answer.get("data"))
    return first_text(answer.get("audioUrl"), answer.get("url"), data.get("audioUrl"), data.get("url"))


def _poll(engine, node, model, submitted):
    """Wait for the job. The billing details go along so that the provider can refund a failure."""
    job = submitted.get("runId") or submitted.get("id")
    engine.note_run_id(node, job)
    query = {"runId": js_string(job), "model": model}
    if submitted.get("cost") is not None:
        query["cost"] = js_string(submitted["cost"])
    if submitted.get("paymentSource"):
        query["paymentSource"] = js_string(submitted["paymentSource"])
    if submitted.get("isApiRequest") is not None:
        query["isApiRequest"] = js_string(submitted["isApiRequest"])
    path = AUDIO_STATUS + "?" + urllib.parse.urlencode(query)
    for answer, status, seconds in engine.poll_job(path, engine.poll_audio, engine.timeout_audio, job, "audio"):
        engine.note_poll(node, job, status.lower(), seconds, queue=answer.get("queuePosition"))
        if status in DONE:
            url = _audio_url(answer)
            if not url:
                raise NanoodleError("completed but no audio url", code="empty-result")
            return url
        if status in FAILED:
            raise NanoodleError("audio failed: " + failure_reason(answer, status.lower()), code="job-failed")


def _generate(engine, node, on_cost, text, extra):
    model = model_of(node)
    body = _request_body(model, text, extra)
    resp = engine._post_json(AUDIO_ENDPOINT, body)
    mime = media_type(resp.header("content-type"))
    if is_json_type(mime):
        answer = as_dict(engine._billed_json(resp, on_cost))
        url = _audio_url(answer)
        if not url and (answer.get("runId") or answer.get("id")):
            url = _poll(engine, node, model, answer)
        if not url:
            raise NanoodleError("no audio url in response", code="empty-result")
        return engine._media_ref(url)
    on_cost(*cost_from_headers(resp))
    if not resp.body or is_page_type(mime):
        raise NanoodleError("no audio in response", code="empty-result")
    if mime is None:    # unnamed bytes have the format that was asked for
        asked = body.get("upload_audio_format") or body.get("output_format") or body.get("response_format")
        mime = _FORMAT_MIME.get(js_string(asked), "audio/mpeg")
    return MediaRef(make_data_url(resp.body, mime), mime=mime, fetcher=engine.fetch_media)


def run_music(engine, node, inp, on_cost):
    return {"audio": _generate(engine, node, on_cost, prompt_of(node, "no text"),
                               audio_params(engine, node))}


run_tts = run_music     # the same request; audio_settings knows which fields each has


def run_remix(engine, node, inp, on_cost):
    text = prompt_of(node, "no prompt — describe the cover / extension first")
    extra = audio_params(engine, node)
    source = as_url(inp["audio"])
    hosted = origin_of(source) is not None
    if model_of(node).lower() in AUDIO_URL_MODELS and (hosted or not is_blank(extra.get("audio_url"))):
        # A source saved in the advanced parameters wins over the connected track.
        if is_blank(extra.get("audio_url")):
            extra["audio_url"] = source
        extra.pop("audio", None)
    else:
        if not hosted and len(source) > MEDIA_INLINE_MAX:
            raise NanoodleError("source audio is too large to inline (~4 MB send limit) — " + MAKE_SMALLER["audio"],
                                code="body-too-large")
        extra["audio"] = source
    return {"audio": _generate(engine, node, on_cost, text, extra)}


def run_cleanvoice(engine, node, inp, on_cost):
    url = clean_voice_source(inp, node.fields)["url"]
    node.fields["model"] = model_of(node) or CLEANVOICE_DEFAULT_MODEL
    try:
        return {"audio": _generate(engine, node, on_cost, "", clean_voice_extra(url))}
    except NanoodleError as error:
        reworded = clean_voice_error(error)
        if reworded is error:
            raise
        raise reworded from error


def _clip(engine, source):
    """(mime, bytes) of the clip to transcribe."""
    if not is_data_url(source):
        return engine.read_media(source)
    return parse_data_url(source)


def run_transcribe(engine, node, inp, on_cost):
    mime, data = _clip(engine, as_url(inp["audio"]))
    if len(data) > TRANSCRIBE_MAX_BYTES:
        raise NanoodleError("this clip is too big to transcribe directly (~3.5 MB max) — " + MAKE_SMALLER["audio"],
                            code="body-too-large")
    mime = mime or "audio/mpeg"
    form = {"model": model_of(node), "language": js_trim(text_field(node, "language")) or "auto"}
    content_type, body = encode_multipart(form, "file", "audio." + (mime.partition("/")[2] or "mp3"), data, mime)
    answer = as_dict(engine._billed_json(engine._post(TRANSCRIBE_ENDPOINT, content_type, body), on_cost))
    nested = as_dict(answer.get("data"))
    found = next((v for v in (answer.get("transcription"), answer.get("text"), nested.get("transcription"),
                              nested.get("text")) if v is not None), None)
    if found is None:
        raise NanoodleError("no transcription in response", code="empty-result")
    return {"text": js_string(found)}
