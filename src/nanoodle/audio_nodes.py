"""Music, Speech, Remix and Clean voice (POST /api/v1/audio/speech, answered at once
or by a job to poll) and Transcribe (POST /api/v1/audio/transcriptions)."""

import json
import urllib.parse

from .billing import cost_from_headers
from .catalog import catalog_item, supported
from .cleanvoice import CLEANVOICE_DEFAULT_MODEL, clean_voice_error, clean_voice_extra, clean_voice_source
from .errors import NanoodleError
from .fields import is_blank, is_true, json_text, number_of
from .http_pool import origin_of
from .media import (MEDIA_INLINE_MAX, TRANSCRIBE_MAX_BYTES, MediaRef, as_url, is_data_url, is_page_type,
                    make_data_url, media_type, parse_data_url)
from .models import AUDIO_URL_MODELS, SONG_COUNT_RE, audio_dropped_keys
from .steps import DONE, FAILED, as_dict, failure_reason, first_text, model_of, prompt_of, text_field
from .transport import encode_multipart
from .unset import is_unset, js_number, js_string, js_trim

AUDIO_ENDPOINT = "/api/v1/audio/speech"
AUDIO_STATUS = "/api/tts/status"
TRANSCRIBE_ENDPOINT = "/api/v1/audio/transcriptions"

_FORMAT_MIME = {"mp3": "audio/mpeg", "opus": "audio/ogg", "aac": "audio/aac",
                "flac": "audio/flac", "wav": "audio/wav", "pcm": "audio/wav"}
_DEFAULT_FORMAT = "mp3"

# The fields that are plain text, by step type.
_TEXT_FIELDS = {"music": ("lyrics", "negative_prompt"), "tts": ("instructions",), "remix": ("lyrics",)}


def is_json_type(mime):
    return mime is not None and (mime in ("application/json", "text/json") or mime.endswith("+json"))


def _sends_length(node, item, params):
    """Whether a Music or Remix length may go out, as the estimate prices it.

    A model listed with parameters gets one only when its row gives a duration
    range, and a Remix model only when it also bills per second. Any other such
    model makes its own default length.
    """
    if params is None:
        return True
    if params.get("min_duration") is None or params.get("max_duration") is None:
        return False
    return node.type != "remix" or js_number(as_dict(item.get("pricing")).get("per_second")) > 0


def _format_param(node, params):
    """The file type under the name the model takes it by; {} for its default."""
    fmt = js_trim(text_field(node, "response_format"))
    listed = as_dict(as_dict(params).get("output_format"))
    values = listed.get("values") if isinstance(listed.get("values"), list) else None
    if not fmt or (node.type == "remix" and params is not None and not values):
        return {}
    if values is not None:
        default = listed.get("default") or _DEFAULT_FORMAT
        return {"output_format": fmt} if fmt in values and fmt != default else {}
    return {} if fmt == _DEFAULT_FORMAT else {"response_format": fmt}


def extra_json(node):
    extra = node.fields.get("extraJson")
    if is_blank(extra):
        return {}
    try:
        parsed = json.loads(extra) if isinstance(extra, str) else extra
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict):
        raise NanoodleError("advanced params: extraJson must be a JSON object", code="invalid-setting")
    return parsed


def speech_language(node, catalog):
    """(the language a Speech step sends, why a filled-in one stays out). Either can be None.

    It goes out only to a model whose row lists languages. Until December 2026 the editor filled
    in the first one of the list where the row names no default, or says that the model detects
    the language by itself: "ar" for HeyGen. Nobody chose that one, and an English text must not
    be read as Arabic. So there the first one goes out only when it was picked: the editor saves a
    picked language as ``languagePicked`` too, and a wire or a setting counts.
    """
    listed = as_dict(as_dict(supported(catalog_item(catalog, "audio", model_of(node)))).get("language"))
    values, stored = listed.get("values"), node.fields.get("language")
    language = js_trim(stored) if isinstance(stored, str) else ""
    if (not isinstance(values, list) or not values or language.lower() in ("", "auto")
            or language == listed.get("default")):
        return None, None
    by_hand = 'To ask for it, put {"language": %s} into extraJson.' % json_text(language)
    if language not in values:
        return None, 'the language "%s" was not sent, because this model does not list it. %s' % (language, by_hand)
    mark = node.fields.get("languagePicked")
    picked = mark is not None and js_trim(js_string(mark)) == language
    if language == values[0] and not picked and (
            listed.get("default") is None or listed.get("autodetect_when_omitted") is True):
        return None, ('the language "%s" was not sent, because the editor used to fill it in by itself. '
                      "The model detects the language. %s" % (language, by_hand))
    return language, None


def audio_params(node, catalog=None):
    """What the step's own fields add to a request. Raises on advanced parameters
    that cannot be sent, so asking before the run finds it before anything is paid."""
    fields, kind = node.fields, node.type
    item = catalog_item(catalog, "audio", model_of(node))
    params = supported(item)
    body = {}
    for field in _TEXT_FIELDS[kind]:
        if not is_blank(fields.get(field)):
            body[field] = text_field(node, field)
    if kind == "music":
        if is_true(fields.get("instrumental")):
            body["instrumental"] = True
        seed = number_of(fields.get("seed"))
        if seed is not None:
            body["seed"] = seed
    if kind == "tts":
        voices = as_dict(params).get("voices")
        if not is_blank(fields.get("voice")) and (params is None or (isinstance(voices, list) and voices)):
            body["voice"] = text_field(node, "voice")
        speed = number_of(fields.get("speed"))
        if speed not in (None, 1):
            body["speed"] = speed
        language, _why_not = speech_language(node, catalog)
        if language:
            body["language"] = language
    elif not is_unset(fields.get("duration")):
        length = number_of(fields.get("duration"))
        if length is not None and _sends_length(node, item, params):
            body["duration"] = length
    body.update(_format_param(node, params))
    body.update(extra_json(node))
    if kind != "tts":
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
        asked = body.get("output_format") or body.get("response_format")
        mime = _FORMAT_MIME.get(js_string(asked), "audio/mpeg")
    return MediaRef(make_data_url(resp.body, mime), mime=mime, fetcher=engine.fetch_media)


def run_music(engine, node, inp, on_cost):
    return {"audio": _generate(engine, node, on_cost, prompt_of(node, "no text"),
                               audio_params(node, engine.catalog))}


def run_tts(engine, node, inp, on_cost):
    prompt_of(node, "no text")
    _language, why_not = speech_language(node, engine.catalog)
    if why_not and "language" not in extra_json(node):
        engine.sent_changed(node, "setting-dropped", why_not)
    return run_music(engine, node, inp, on_cost)    # audio_params knows which fields each has


def run_remix(engine, node, inp, on_cost):
    text = prompt_of(node, "no prompt — describe the cover / extension first")
    extra = audio_params(node, engine.catalog)
    source = as_url(inp["audio"])
    hosted = origin_of(source) is not None
    if model_of(node).lower() in AUDIO_URL_MODELS and (hosted or not is_blank(extra.get("audio_url"))):
        # A source saved in the advanced parameters wins over the connected track.
        if is_blank(extra.get("audio_url")):
            extra["audio_url"] = source
        extra.pop("audio", None)
    else:
        if not hosted and len(source) > MEDIA_INLINE_MAX:
            raise NanoodleError("source audio is too large to inline (~4 MB send limit) — use a shorter clip",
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
        raise NanoodleError("this clip is too big to transcribe directly (~3.5 MB max) — use a shorter clip",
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
