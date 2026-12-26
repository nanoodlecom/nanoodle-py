"""Video, avatar and 3D steps: what each sends, and the one job behind it.

A job is submitted once and then only asked about: whatever goes wrong after
its id is known, it is never submitted again. The catalog says which settings
and extra inputs a model takes (video_reference.py). What it does not take is
left out, with a notice when it was wired in.
"""

import re
import urllib.parse

from .catalog import MODEL3D_IMAGE_DEFAULT, catalog_item, model3d_input_mods, model3d_returns
from .errors import NanoodleError
from .fields import is_blank, number_of, round_half_up
from .graph import EDIT_IMG_RE
from .inline_images import INLINE_IMAGE_BUDGET, inline_length, send_pictures, text_length
from .job_files import asset_outputs, reply_of, status_assets
from .lora import lora_params
from .media import as_url
from .model3d_request import check_json_settings, feeds_glb_step, glb_setting, mesh_for, place_pictures, plan_pictures
from .model3d_result import model3d_result, with_kinds
from .model_settings import video_settings
from .models import MESH_MODE_MODELS
from .requirements import lipsync_needs_portrait, portrait_room, sound_too_long
from .steps import DONE, FAILED, as_dict, failure_reason, first_text, model_of, port_number, prompt_of, text_field
from .unset import js_string, js_trim, js_truthy
from .video_reference import (port_name, source_key, video_entry, video_filled, video_job_opts, video_wires,
                              wire_keys)

VIDEO_SUBMIT = "/api/generate-video"
VIDEO_STATUS = "/api/video/status"


# ---- the job --------------------------------------------------------------------

def _submit(engine, node, on_cost, prompt, saved, sent):
    """Send one paid job and return its id. ``sent``, the step's own settings and what its wires bring,
    wins over ``saved``, the model options."""
    is_3d = node.type == "model3d"
    body = {"model": model_of(node)}
    # 3D omits an empty prompt so an image-only model isn't sent a blank string.
    if prompt or not is_3d:
        body["prompt"] = prompt
    if node.type in ("tvideo", "ivideo", "vedit"):
        body.update(lora_params(node, catalog_item(engine.catalog, "video", model_of(node))))
    body.update(saved)
    # A link and a file are two names for one thing.
    for names in (("videoUrl", "videoDataUrl"), ("audioUrl", "audioDataUrl")):
        if not sent.keys().isdisjoint(names):
            for name in names:
                body.pop(name, None)
    body.update(sent)
    answer = as_dict(engine._billed_json(engine._post_json(VIDEO_SUBMIT, body), on_cost))
    run_id = answer.get("runId") or answer.get("id")
    if not run_id:
        raise NanoodleError("no runId returned", code="empty-result")
    engine.note_run_id(node, run_id)
    return run_id


def _finished(engine, node, run_id):
    """Ask about the job until it is finished, and return that answer."""
    if node.type == "model3d":
        what, interval, limit = "3D", engine.poll_model3d, engine.timeout_model3d
    else:
        what, interval, limit = "video", engine.poll_video, engine.timeout_video
    path = VIDEO_STATUS + "?requestId=" + urllib.parse.quote(str(run_id), safe="")
    for answer, status, seconds in engine.poll_job(path, interval, limit, run_id, what):
        engine.note_poll(node, run_id, status, seconds)
        if status in FAILED:
            raise NanoodleError("%s failed: %s" % (what, failure_reason(answer, status)), code="job-failed")
        if status in DONE:
            return answer


def _wait(engine, node, run_id):
    """The outputs of a finished video job: {output port: media}."""
    answer = _finished(engine, node, run_id)
    url = _video_status_url(reply_of(answer))
    if not url:
        raise NanoodleError("completed but no video url", code="empty-result")
    if node.type == "lipsync":      # an avatar has no ports for the files that can come with a video
        return {"video": engine._media_ref(url)}
    return {"video": engine._media_ref(url), **asset_outputs(engine, status_assets(answer), url, "video")}


def _video_status_url(output):
    video = output.get("video")
    listed = video[0] if isinstance(video, list) and video else None
    return first_text(as_dict(video).get("url"), output.get("url"), as_dict(listed).get("url"))


# ---- the steps ------------------------------------------------------------------

def _options(engine, node, inp):
    """(the catalog entry, the saved model options with the job that the wires ask for, the request keys
    of the step's own settings). Ask once per step: each setting that is not used is reported."""
    entry = video_entry(engine.catalog, model_of(node))
    saved = video_job_opts(node.type, entry, as_dict(node.fields.get("modelOpts")), video_filled(inp))
    row = catalog_item(engine.catalog, "video", model_of(node))
    return entry, saved, engine.own_settings(node, video_settings(node, row, saved))


def _extra_wires(engine, node, inp, entry, saved):
    """The wires that only some models take, as this one takes them. Says what is left out."""
    return video_wires(node.type, entry, saved, inp, lambda message: engine.input_dropped(node, message))


def _source(kind, value):
    """A clip or a track under the key for a link or for inline bytes."""
    url = as_url(value)
    return {source_key(kind, url): url}


def _send(engine, node, on_cost, prompt, saved, sent, wires, pictures=()):
    """Post a video request with its extra wires, and wait for the video. All its pictures are made to fit
    beside its clips and sounds. ``pictures`` are those the step itself sends: (request key, url, what it is)."""
    stills = [wire for wire in wires if wire.kind == "image"]
    others = [wire for wire in wires if wire.kind != "image"]

    def submit(urls):
        own = {key: url for (key, _url, _what), url in zip(pictures, urls)}
        if "keyframes" in own:
            own["keyframes"] = [{"time": _keyframe_time(node), "image_url": own["keyframes"]}]
        fitted = [still._replace(value=url) for still, url in zip(stills, urls[len(pictures):])]
        return _submit(engine, node, on_cost, prompt, saved, {**sent, **wire_keys([*others, *fitted]), **own})
    beside = {"video": sum(map(inline_length, sent.values())), "audio": 0, "text": text_length(prompt)}
    for wire in others:
        beside[wire.kind] += inline_length(wire.value)
    all_pictures = [*((url, what) for _key, url, what in pictures), *((s.value, port_name(s.port)) for s in stills)]
    return _wait(engine, node, send_pictures(engine, node, all_pictures, beside, submit))


def run_tvideo(engine, node, inp, on_cost):
    prompt = prompt_of(node, "no prompt")
    entry, saved, own = _options(engine, node, inp)
    return _send(engine, node, on_cost, prompt, saved, own, _extra_wires(engine, node, inp, entry, saved))


def run_ivideo(engine, node, inp, on_cost):
    prompt = js_trim(text_field(node, "prompt"))
    entry, saved, own = _options(engine, node, inp)
    return _send(engine, node, on_cost, prompt, saved, own, _extra_wires(engine, node, inp, entry, saved),
                 [("imageDataUrl", as_url(inp["image"]), "source image")])


def _keyframe_time(node):
    """The node's keyframe timestamp in seconds (fields.keyframeTime; default 0)."""
    return max(0, number_of(node.fields.get("keyframeTime")) or 0)


def _background(options, value):
    if (options.get("output_format") or "mp4") != "mp4":
        raise NanoodleError("Choose MP4 to use a background image.", code="invalid-setting")
    url = as_url(value)
    if not re.fullmatch(r"https://\S+", url, re.IGNORECASE):
        raise NanoodleError("Use the sample background or connect an image with a public HTTPS URL.",
                            code="invalid-input")
    return url


def run_vedit(engine, node, inp, on_cost):
    prompt = js_trim(text_field(node, "prompt"))
    entry, saved, own = _options(engine, node, inp)
    sent, pictures, params = {**own, **_source("video", inp["video"])}, [], entry.params
    # A listed model never gets what its row lacks, not even a copy that
    # modelOpts kept from another model. An unknown one gets what the graph says.
    lacks = set()
    if params is not None and not js_truthy(params.get("background_image")):
        lacks.add("background_image")
        if inp.get("background"):
            engine.input_dropped(node, "background image ignored — this model doesn't take one")
    elif inp.get("background"):
        sent["background_image"] = _background({**saved, **own}, inp["background"])
    # The still a motion-transfer model animates, beside the clip that drives it. A model that also takes
    # text would make a new video from the still and ignore the clip.
    if inp.get("image"):
        if params is None or ("image" in entry.mods and "video" in entry.mods and "text" not in entry.mods):
            pictures.append(("imageDataUrl", as_url(inp["image"]), "character image"))
        else:
            engine.input_dropped(node, "character image ignored — this model would make a new video from it "
                                       "instead of editing the clip")
    if params is not None and as_dict(params.get("keyframes")).get("type") != "array":
        lacks.add("keyframes")
        if inp.get("keyframe"):
            engine.input_dropped(node, "keyframe image ignored — this model doesn't take keyframes")
    elif inp.get("keyframe"):
        pictures.append(("keyframes", as_url(inp["keyframe"]), "keyframe image"))
    kept = {key: value for key, value in saved.items() if key not in lacks}
    return _send(engine, node, on_cost, prompt, kept, sent, _extra_wires(engine, node, inp, entry, saved), pictures)


def _words(source):
    """Matches the words of a refusal whole, "enlarge" is not "large", and in an ERROR_CODE too."""
    return re.compile(r"(?<![a-z0-9])(?:%s)(?![a-z0-9])" % source, re.I)


_SOUND_LIMIT = _words(r"up to\s+(\d+(?:\.\d+)?)\s*seconds?")
_SOUND_LENGTH = _words(r"audio.{0,15}duration")
_TWO_VOICES = _words(r"left.{0,6}audio|right.{0,6}audio|left and right")


# Most seconds of mono sound at 24 kHz that ride in one request beside a picture.
_MOST_TRIMMED = 60


def _longest_track(error):
    """The most seconds of sound that a refusal says this model takes, or None when it is final.

    Avatar models limit the length of the sound, and the catalog does not say so reliably.
    Only what was refused without a price, a job or a redirect may go out again. A refusal that
    just calls something too large does not say what would fit.
    """
    refused = error.code == "http" and getattr(error, "unbilled", False)
    if error.code == "x402":
        refused = error.status in (400, 413, 415, 422)
    if not refused:
        return None
    said = str(error)
    limit = _SOUND_LIMIT.search(said)
    if limit and _SOUND_LENGTH.search(said):
        return float(limit[1])
    if _TWO_VOICES.search(said) and error.code != "x402":
        raise NanoodleError("This avatar model needs two separate audio tracks. Wire the second one into the audio2 "
                            "port (right voice), or pick a single-speaker avatar model.",
                            code="unsupported-model-input") from None
    return None


def _trimmed_track(engine, url, seconds):
    from .local_media import trim_audio_to_wav
    try:
        return trim_audio_to_wav(url, 0, seconds, 24000, **engine._local_opts())
    except NanoodleError as error:
        if error.code != "download":
            raise
        lost = NanoodleError(
            "This avatar model accepts about %ds of audio, but the source track can't be downloaded to trim. "
            "Shorten it with a Trim audio node first, or generate a shorter track." % round(seconds),
            code="download", status=error.status)
        lost.url = url
        raise lost from None


def run_lipsync(engine, node, inp, on_cost):
    """Sound and portrait share one request. The portrait gives way. The sound is never cut to
    make it fit, because the video would end in the middle of a sentence and be paid for."""
    prompt, sound = js_trim(text_field(node, "prompt")), as_url(inp["audio"])
    pictures = []
    if inp.get("image"):
        if lipsync_needs_portrait(model_of(node), engine.catalog):
            pictures.append((as_url(inp["image"]), "portrait image"))
        else:
            engine.input_dropped(node, "portrait image ignored — the catalog doesn't say this model animates one")
    entry, saved, own = _options(engine, node, inp)
    wires = _extra_wires(engine, node, inp, entry, saved)
    if wires:       # two people: each voice goes out under its own name, and neither is cut
        return _send(engine, node, on_cost, prompt, saved, own, wires,
                     [("imageDataUrl", url, what) for url, what in pictures])
    portrait = {}       # as it went out last

    def post(track):
        return _submit(engine, node, on_cost, prompt, saved, {**own, **portrait, **_source("audio", track)})

    def submit(track, refused):
        def send(urls):
            portrait.update(zip(("imageDataUrl",), urls))
            return post(track)
        beside = {"audio": inline_length(track), "text": text_length(prompt)}
        return send_pictures(engine, node, pictures, beside, send, refused)
    try:
        run_id = submit(sound, lambda cause: sound_too_long(portrait_room(pictures[0][0]) if pictures else 0, cause))
    except NanoodleError as error:
        # The one request that is sent again: nothing was started, and this time it is a different one.
        longest = _longest_track(error)
        if longest is None:
            raise
        seconds = min(_MOST_TRIMMED, max(1, longest - 0.1))
        if error.code == "x402":
            advice = NanoodleError("%s — the track is too long for this model: shorten it to %ds with a Trim audio "
                                   "node before the next run. It was not trimmed here, because sending it again "
                                   "would take a second deposit" % (error, int(seconds)),
                                   code="x402", status=error.status)
            advice.payment_id = error.payment_id
            raise advice from None
        track = _trimmed_track(engine, sound, seconds)
        engine.sent_changed(node, "audio-trimmed", (
            "only the first %s s of the audio were used: the provider takes at most %s s for this model%s" % (
                js_string(round_half_up(seconds * 10) / 10), js_string(longest),
                ", and about %d s fit into a request" % _MOST_TRIMMED if seconds < longest - 0.1 else "")))
        # The same portrait again, unless this sound leaves less room for it than the first did.
        if sum(map(inline_length, (*portrait.values(), track))) <= INLINE_IMAGE_BUDGET:
            run_id = post(track)
        else:
            run_id = submit(track, lambda _cause, refusal=error: refusal)
    return _wait(engine, node, run_id)


def run_model3d(engine, node, inp, on_cost):
    """Text, pictures or a 3D file to a 3D file, pictures of it or a report."""
    node.fields["model"] = model = model_of(node) or MODEL3D_IMAGE_DEFAULT
    catalog, prompt = engine.catalog, js_trim(text_field(node, "prompt"))
    takes, (returns, picture) = model3d_input_mods(catalog, model), model3d_returns(catalog, model)
    mesh = mesh_for(model, js_trim(as_url(inp.get("model") or "")))
    if mesh and takes["mesh"] is False:     # None: nobody knows, so the mesh goes out
        engine.input_dropped(node, "This model generates from scratch — the model wire stays, but this run ignores it.")
        mesh = ""
    if prompt and not takes["text"]:
        engine.note(node, "This model takes an image only — the prompt stays, but this run ignores it.")
        prompt = ""
    if inp.get("image") and not takes["image"]:
        engine.input_dropped(node, "This model takes a 3D file only — the image wire stays, but this run ignores it.")
    # The saved picture stands in for a wire that brought nothing, not for a blank one.
    wired = {port_number(port): js_trim(as_url(value))
             for port, value in {"image": node.fields.get("image"), **inp}.items()
             if EDIT_IMG_RE.match(port) and not is_blank(as_url(value))}
    plan = plan_pictures(catalog, model, sorted(wired), bool(inp.get("model")), bool(inp.get("reference")))
    if plan.left:
        engine.input_dropped(node, "%d view image(s) left out — without a model catalog nanoodle cannot tell how "
                                   "this model takes them" % plan.left)
    settings = dict(as_dict(node.fields.get("modelOpts")))
    if mesh:
        settings["model_url"] = mesh
        if model in MESH_MODE_MODELS:
            settings["input_mode"] = "mesh"
    glb = glb_setting(settings, catalog, model) if feeds_glb_step(engine.takers(node.id)) else None
    if glb:
        key, value, was = glb
        chosen, settings[key] = settings.get(key) is not None and not isinstance(was, list), value
        if chosen:
            engine.own_settings(node, ({}, [{"field": key, "value": was, "used": value, "opens": "GLB"}]))
    check_json_settings(place_pictures(settings, plan), catalog, model)

    # The wired pictures go out in this order: the single one or the views, then the reference.
    sent = list(dict.fromkeys([*([plan.image] if plan.image else []), *(port for port, _side in plan.views)]))
    pictures = [(wired[port], "view image" if plan.views else "source image") for port in sent]
    if plan.reference:
        pictures.append((js_trim(as_url(inp["reference"])), "reference image"))

    def submit(urls):
        urls = dict(zip((*sent, "reference"), urls))
        saved = place_pictures(settings, plan, urls.get, urls.get("reference"))
        return _submit(engine, node, on_cost, prompt, saved, {"imageDataUrl": urls[plan.image]} if plan.image else {})
    beside = {"model": inline_length(mesh), "text": text_length(prompt)}
    run_id = send_pictures(engine, node, pictures, beside, submit)
    found = model3d_result(_finished(engine, node, run_id), model, returns)
    if not found:
        raise NanoodleError("completed but no model url, other file or report", code="empty-result")
    report = returns is not None and "json" in returns
    found = with_kinds(found, lambda link, **options: engine.file_kind(
        link, **{"json": returns is None or report, **options}))
    out = {**({"model": engine._media_ref(found.url)} if found.url else {}),
           **asset_outputs(engine, found.assets, found.url, "model3d", picture, report),
           **({"text": found.text} if found.text else {})}
    if out.keys() <= {"assets"}:
        engine.sent_changed(node, "output-missing",
                            "the job returned no 3D model. The assets output lists what it did return")
    return out
