"""Music, Speech, Remix, Clean voice, Split song and Sound for video (POST /api/v1/audio/speech) and Transcribe
(POST /api/v1/audio/transcriptions). Both answer at once or with a job to poll."""

import math
import re
import urllib.parse

from .billing import cost_from_headers, cost_from_json, cost_of
from .catalog import catalog_item, supported
from .cleanvoice import CLEANVOICE_DEFAULT_MODEL, clean_voice_error, clean_voice_extra, clean_voice_source
from .errors import NanoodleError
from .fields import is_blank, is_scalar, number_of, safe_json
from .http_pool import origin_of
from .linked_sound import SONG_SPLITTER, VIDEO_SOUND_MODEL, split_song, video_sound
from .long_recording import limits_matter, sound_type, transcribe_in_parts
from .media import (MAKE_SMALLER, MEDIA_INLINE_MAX, as_url, is_data_url, is_page_type, make_data_url, media_type,
                    parse_data_url)
from .model_settings import audio_settings, track_modes
from .models import AUDIO_URL_MODELS, SONG_COUNT_RE, audio_dropped_keys
from .music_files import with_music_files
from .prompt_caps import SHORTEST_SPEECH, utf16_len
from .reply import first_link
from .speech_parts import speak_in_parts, speech_input, texts_to_speak
from .steps import DONE, FAILED, as_dict, failure_reason, job_status, model_of, prompt_of, text_field
from .transcript import (QWEN_ASR, output_of, transcript_fields, transcript_job, transcript_language, transcript_source,
                         transcript_text)
from .transport import encode_multipart
from .unset import js_parse_float, js_string, js_trim, js_truthy, well_formed
from .voice_sample import with_voice_sample

AUDIO_ENDPOINT = "/api/v1/audio/speech"
AUDIO_STATUS = "/api/tts/status"
TRANSCRIBE_ENDPOINT = "/api/v1/audio/transcriptions"
TRANSCRIBE_STATUS = "/api/transcribe/status"
MAX_PAUSE_S = 60    # the longest that an answer can make us wait until the next check
# The largest recording that is downloaded to be cut into parts: an hour and a half of WAV as a CD has it.
_RECORDING_MAX_BYTES = 2 ** 30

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
        parsed = safe_json(extra) if isinstance(extra, str) else extra
    except (ValueError, RecursionError):
        raise NanoodleError("advanced params: invalid JSON in extraJson", code="invalid-setting") from None
    if not isinstance(parsed, dict):
        raise NanoodleError("advanced params: extraJson must be a JSON object", code="invalid-setting")
    return parsed


def needs_speech_options(node, extra):
    """Ask for a missing row only for models known to declare these options."""
    if model_of(node) not in ("qwen-audio-4-tts", "qwen-audio-3.1-tts-plus", "qwen-audio-3.1-tts-flash",
                              "heygen/heygen-voice", "heygen/heygen-voice/turbo"):
        return False
    fields = node.fields
    return (("response_format" not in extra and fields.get("response_format") == "mp3")
            or ("speed" not in extra and number_of(fields.get("speed")) not in (None, 1))
            or ("instructions" not in extra and not is_blank(fields.get("instructions")))
            or any(isinstance(extra.get(key), str) and extra[key] for key in ("instructions", "instruction")))


def check_instructions(node, row, extra, wired_fields=()):
    """Check the final instructions in Unicode code points, including any spaces sent to the model."""
    rule = as_dict(as_dict(supported(row)).get("instructions"))
    limit = number_of(rule.get("max_length"))
    if not isinstance(limit, int) or not 0 < limit < 2 ** 53:
        return
    own = node.fields.get("instructions")
    if "instructions" in wired_fields or is_blank(own):
        own = None
    values = [extra.get("instructions", own)]
    if rule.get("alias") == "instruction":
        values.append(extra.get("instruction"))
    if any(isinstance(value, str) and len(value) > limit for value in values):
        raise NanoodleError("Voice instructions can be at most %d character%s. Shorten them or choose another model."
                            % (limit, "" if limit == 1 else "s"), code="invalid-setting")


def audio_params(node, row, extra=None):
    """(what a Music, Speech or Remix request sends: the step's own settings, and the advanced parameters over them;
    the entries of not_sent)."""
    extra = extra_json(node) if extra is None else extra
    send, not_sent = audio_settings(node, row)
    body, dropped = {**send, **extra}, ()
    if node.type != "tts":
        # The step keeps one track, so more must never be ordered: without a count
        # the model makes one.
        body = {k: v for k, v in body.items() if not SONG_COUNT_RE.fullmatch(js_string(k))}
    if node.type == "remix":
        # A model with modes must be told what to do with the track, or it could write a new song.
        modes = track_modes(row)
        if modes and is_blank(body.get("music_mode")):
            body["music_mode"] = modes[0]
        if body.get("music_mode") == "cover":       # it takes the whole track
            dropped = ("repainting_start", "repainting_end")
    return {k: v for k, v in body.items() if k not in dropped}, [
        entry for entry in not_sent if entry.get("key", entry["field"]) not in (*extra, *dropped)]


def opens_track(node, row):
    """Does the model of a Remix step open the track itself, so that only a link will do?"""
    return js_truthy(as_dict(supported(row)).get("audio_url")) or model_of(node).lower() in AUDIO_URL_MODELS


def typed_track(node):
    """The link to a track in the advanced parameters, or None. It wins over the wire."""
    typed = extra_json(node).get("audio_url")
    return typed if is_scalar(typed) and not is_blank(typed) else None


def remix_track(node, source, row):
    """The source track of a Remix step under the name that its model reads: ``audio_url`` for a link, else mostly
    ``audio``."""
    if opens_track(node, row):
        typed = typed_track(node)
        return {"audio_url": source if typed is None else typed}
    if origin_of(source) is None and len(source) > MEDIA_INLINE_MAX:
        raise NanoodleError("source audio is too large to inline (~4 MB send limit) — " + MAKE_SMALLER["audio"],
                            code="body-too-large")
    return {"audio": source}


def _request_body(model, text, extra):
    body = {"model": model, "input": text, **extra}
    dropped = audio_dropped_keys(model)
    if not dropped:
        return body
    takes_text_as = "style" if "prompt" in dropped else "prompt"
    if is_blank(body.get(takes_text_as)):
        body[takes_text_as] = text
    return {k: v for k, v in body.items() if k not in dropped}


def _audio_url(answer, *names):
    return first_link(*(held.get(name) for held in (answer, as_dict(answer.get("data"))) for name in names))


def _poll(engine, node, model, submitted):
    """Wait for the job: (its link, the sounds of a job that makes several). The billing details go along so that the
    provider can refund a failure."""
    job = submitted.get("runId") or submitted.get("id")
    engine.note_run_id(node, job, submitted)
    query = {"runId": job, "model": model}
    if submitted.get("cost") is not None:
        query["cost"] = submitted["cost"]
    if submitted.get("paymentSource"):
        query["paymentSource"] = submitted["paymentSource"]
    if submitted.get("isApiRequest") is not None:
        query["isApiRequest"] = submitted["isApiRequest"]
    path = AUDIO_STATUS + "?" + urllib.parse.urlencode({k: well_formed(js_string(v)) for k, v in query.items()})
    for answer, status, seconds in engine.poll_job(path, engine.poll_audio, engine.timeout_audio, job, "audio"):
        engine.note_poll(node, job, status.lower(), seconds, queue=answer.get("queuePosition"))
        if status in DONE:
            url, files = _audio_url(answer, "audioUrl", "url"), answer.get("audioOutputs")
            files = files if node.type == "splitsong" and isinstance(files, list) else []
            if not url and not files:
                raise NanoodleError("completed but no audio url", code="empty-result")
            return url, files
        if status in FAILED:
            raise NanoodleError("audio failed: " + failure_reason(answer, status.lower()), code="job-failed")


def _generate(engine, node, on_cost, text, extra, job=None):
    """The link of the sound that a request makes, or its ``job`` when it was sent before."""
    return _generate_all(engine, node, on_cost, text, extra, job)[0]


def _generate_all(engine, node, on_cost, text, extra, job=None):
    """(the link of a sound, the sounds of a job that makes several)."""
    model = model_of(node)
    if job:
        return _poll(engine, node, model, job)
    body = _request_body(model, text, extra)
    resp = engine._post_json(AUDIO_ENDPOINT, body)
    mime = media_type(resp.header("content-type"))
    if is_json_type(mime):
        answer = as_dict(engine._billed_json(resp, on_cost))
        url = _audio_url(answer, "url", "audioUrl")
        if not url and (answer.get("runId") or answer.get("id")):
            return _poll(engine, node, model, answer)
        if not url:
            raise NanoodleError("no audio url in response", code="empty-result")
        return url, []
    on_cost(*cost_from_headers(resp))
    if not resp.body or is_page_type(mime):
        raise NanoodleError("no audio in response", code="empty-result")
    if mime is None:    # unnamed bytes have the format that was asked for
        asked = body.get("upload_audio_format") or body.get("output_format") or body.get("response_format")
        mime = _FORMAT_MIME.get(js_string(asked), "audio/mpeg")
    return make_data_url(resp.body, mime), []


def run_music(engine, node, inp, on_cost):
    row = catalog_item(engine.catalog, "audio", model_of(node))
    body = engine.own_settings(node, with_music_files(inp, *audio_params(node, row), row))
    return {"audio": engine._media_ref(_generate(engine, node, on_cost, prompt_of(node, "no text"), body))}


def run_tts(engine, node, inp, on_cost):
    text = prompt_of(node, "no text")
    advanced = extra_json(node)
    override = speech_input(node, advanced)
    row = catalog_item(engine.catalog, "audio", model_of(node))
    if not row and (utf16_len(override or text) > SHORTEST_SPEECH or needs_speech_options(node, advanced)):
        # A wire may have supplied the model or its settings only after preflight.
        row = engine.find_row(node)
        check_instructions(node, row, advanced)
    body = engine.own_settings(node, audio_params(node, row, advanced))
    body = with_voice_sample(engine, node, as_url(inp.get("audio")), body)
    if override is not None:
        # Otherwise the full input replaces each part in _request_body.
        del body["input"]

    def speak(part, job=None):
        return _generate(engine, node, on_cost, part, body, job)
    texts = texts_to_speak(node, text, {"audio": [row] if row else []}, engine.prompt_caps, override=override)
    sound = (speak(texts[0]) if texts is not None and len(texts) == 1
             else speak_in_parts(engine, node, texts, [model_of(node), body], speak, row))
    return {"audio": engine._media_ref(sound)}


def run_remix(engine, node, inp, on_cost):
    text = prompt_of(node, "no prompt — describe the cover / extension first")
    row = catalog_item(engine.catalog, "audio", model_of(node))
    body = engine.own_settings(node, audio_params(node, row))
    body.pop("audio", None)
    body.update(remix_track(node, as_url(inp["audio"]), row))
    return {"audio": engine._media_ref(_generate(engine, node, on_cost, text, body))}


def run_cleanvoice(engine, node, inp, on_cost):
    url = clean_voice_source(inp, node.fields)["url"]
    node.fields["model"] = model_of(node) or CLEANVOICE_DEFAULT_MODEL
    try:
        return {"audio": engine._media_ref(_generate(engine, node, on_cost, "", clean_voice_extra(url)))}
    except NanoodleError as error:
        reworded = clean_voice_error(error)
        if reworded is error:
            raise
        raise reworded from error


def run_splitsong(engine, node, inp, on_cost):
    node.fields["model"] = model_of(node) or SONG_SPLITTER
    parts = split_song(engine, as_url(inp["audio"]), lambda extra: _generate_all(engine, node, on_cost, "", extra))
    return {name: engine._media_ref(link) for name, link in parts.items()}


def run_videosound(engine, node, inp, on_cost):
    node.fields["model"] = model_of(node) or VIDEO_SOUND_MODEL
    wish = js_trim(text_field(node, "prompt"))
    made = video_sound(engine, node, as_url(inp["video"]), lambda extra: _generate(engine, node, on_cost, wish, extra))
    return {name: engine._media_ref(link) for name, link in made.items()}


def _sound_file(engine, source):
    """(media type, bytes) of the sound to upload."""
    mime, data = parse_data_url(source) if is_data_url(source) else engine.read_media(source, most=_RECORDING_MAX_BYTES)
    return sound_type(data, mime), data


def _transcription(engine, node, on_cost, params, source, as_link):
    """The provider's answer, or those of the parts as transcribe_in_parts gives them. NanoGPT opens an https link itself,
    so a long recording goes out as one. A link that the provider refuses is uploaded once, when the file can be read
    from here. A file that the model does not take as it is goes in parts."""
    def answer_to(resp):
        priced = []

        def count(usd, balance):
            priced.append(usd is not None)
            return on_cost(usd, balance)
        answer = as_dict(engine._billed_json(resp, count, priced_later=transcript_job))
        job = transcript_job(answer, params.get("diarize"))
        return _poll_transcription(engine, node, on_cost, {**job, "priced": any(priced)}) if job else answer

    def ask(data, mime, job=None):
        """The provider wants the sound as the field "file"."""
        if job:
            return _poll_transcription(engine, node, on_cost, job)
        return answer_to(engine._post(TRANSCRIBE_ENDPOINT, *encode_multipart(
            params, "file", "audio." + (mime.partition("/")[2].partition("/")[0] or "mp3"), data, mime or "audio/mpeg")))

    def upload(mime, data):
        model = params["model"]
        row = (engine.find_row(node) if limits_matter(model, len(data))
               else catalog_item(engine.catalog, "audio", model))
        parts = transcribe_in_parts(engine, node, data, mime, source, row, params, ask)
        if parts is not None:
            return parts
        return ask(data, "audio/wav" if model == QWEN_ASR else mime)
    if not as_link:
        return upload(*_sound_file(engine, source))
    try:
        resp = engine._post_json(TRANSCRIBE_ENDPOINT, {**params, "file_url": source})
    except NanoodleError as refusal:
        # Only a request that started nothing may be followed by another.
        if refusal.status != 400 or refusal.payment_id or not getattr(refusal, "unbilled", False):
            raise
        try:
            file = _sound_file(engine, source)
        except NanoodleError:
            engine.check_cancel()
            raise refusal from None     # it says more than a file that cannot be read
        return upload(*file)
    return answer_to(resp)


def asked_pause(resp, every):
    """The seconds until the next status check: as many as the answer asks for, but at least ``every``."""
    asked = js_parse_float(resp.header("retry-after") or resp.header("x-poll-after"))
    return max(every, min(MAX_PAUSE_S, asked)) if asked > 0 else every


def _poll_transcription(engine, node, on_cost, job):
    """Wait for a transcription job. ``on_cost`` hears the price at the end, unless the job is ``priced``: the first
    answer had it."""
    run_id, last = job["runId"], None
    engine.note_run_id(node, run_id, job)
    is_priced = job.get("priced", job.get("cost") is not None)

    def answered(resp):
        nonlocal last
        last = resp
        return asked_pause(resp, engine.poll_transcribe)

    def status_of(answer):
        """The status can stand in two places, and one that is finished counts."""
        own = job_status({"status": answer.get("status")})
        return own if own in DONE else job_status(answer)
    # Asking again is free, and the transcript is paid for: only the time limit ends it.
    for answer, status, seconds in engine.poll_job(
            TRANSCRIBE_STATUS, engine.poll_transcribe, engine.timeout_transcribe, run_id, "transcription",
            body={key: value for key, value in job.items() if key != "priced"}, answered=answered, status_of=status_of,
            max_failures=math.inf):
        if not is_priced and (status in DONE or status in FAILED):
            usd, balance = cost_of(answer, last)
            on_cost(cost_from_json(answer.get("data"))[0] if usd is None else usd, balance)
        engine.note_poll(node, run_id, status.lower(), seconds)
        if status in DONE:
            return answer
        if status in FAILED:
            raise NanoodleError("transcription failed: " + failure_reason(answer, status), code="job-failed")


def run_transcribe(engine, node, inp, on_cost):
    model, output = model_of(node), output_of(node)
    row = catalog_item(engine.catalog, "audio", model)
    source = transcript_source(as_url(inp.get("audio")), node.fields.get("url"))
    params = {"model": model, "language": transcript_language(node), **transcript_fields(output, row, model)}
    as_link = (model != QWEN_ASR and as_dict(supported(row)).get("supports_remote_url") is not False
               and re.match("https:", source, re.I))
    text, missing = transcript_text(_transcription(engine, node, on_cost, params, source, as_link), output)
    if missing:
        engine.sent_changed(node, "output-missing", "the model sent no %s, so this is the plain text" % missing)
    return {"text": text}
