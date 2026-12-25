"""Video, avatar and 3D steps: what each sends, and the one job behind it.

A job is submitted once and then only asked about: whatever goes wrong after
its id is known, it is never submitted again. The catalog says which settings
and extra inputs a model takes (video_reference.py). What it does not take is
left out, with a notice when it was wired in.
"""

import json
import re
import urllib.parse

from .catalog import MODEL3D_IMAGE_DEFAULT, catalog_item, model3d_input_mods
from .errors import NanoodleError
from .fields import number_of, round_half_up
from .graph import EDIT_IMG_RE
from .inline_images import INLINE_IMAGE_BUDGET, inline_length, send_pictures
from .lora import lora_params
from .media import as_url
from .model3d_request import SINGLE_PICTURE_KEYS, model3d_views
from .model_settings import video_settings
from .models import MESH_MODE_MODELS
from .requirements import lipsync_needs_portrait, portrait_room, sound_too_long
from .steps import DONE, FAILED, as_dict, failure_reason, first_text, media_ports, model_of, prompt_of, text_field
from .unset import js_string, js_truthy
from .video_reference import (port_name, source_key, video_entry, video_filled, video_job_opts, video_wires,
                              wire_keys)

VIDEO_SUBMIT = "/api/generate-video"
VIDEO_STATUS = "/api/video/status"


# ---- the finished job ---------------------------------------------------------

def _model3d_status_url(s, model=None):
    """GLB URL from a completed 3D status. A bare video url is not a model."""
    data = s.get("data") if isinstance(s.get("data"), dict) else {}
    out = data.get("output") if isinstance(data.get("output"), dict) else None
    if out is None:
        out = s.get("output") if isinstance(s.get("output"), dict) else {}
    kind = str(out.get("kind") or "").lower()
    fmt = str(out.get("format") or "").lower()
    if kind != "3d" and fmt != "glb":
        return ""
    if model == "speridlabs/idol":   # model_url holds a preview, the splat is beside it
        return as_dict(out.get("model_mesh")).get("url") or ""
    listing = out.get("videoUrls") if isinstance(out.get("videoUrls"), list) else []
    first = listing[0] if listing else None
    if isinstance(first, str):
        from_list = first
    elif isinstance(first, dict):
        from_list = first.get("url") or ""
    else:
        from_list = ""
    model = out.get("model") if isinstance(out.get("model"), dict) else {}
    video = out.get("video") if isinstance(out.get("video"), dict) else {}
    return out.get("model_url") or model.get("url") or video.get("url") or from_list or ""


# ---- S1: labeled companion assets (twin of nanoodle-js parseStatusAssets) ----
# Completed jobs return more than the primary output: MoGe-3 ships depth /
# normals / mask / point cloud beside its GLB; LTX AlphaGen ships an alpha
# matte + ProRes cutout beside its video — as output.model3d_assets[] /
# output.processing_assets[] ({label, url, filename?, contentType?}).

_ASSET_MODEL_EXT = re.compile(r"\.(glb|gltf|fbx|obj|stl|ply|usdz|3mf)$")
_ASSET_IMAGE_EXT = re.compile(r"\.(png|jpe?g|webp|gif|avif)$")
_ASSET_VIDEO_EXT = re.compile(r"\.(mp4|mov|webm|mkv)$")
_ASSET_AUDIO_EXT = re.compile(r"\.(mp3|wav|ogg|flac|m4a)$")


def _asset_kind(a):
    ct = str(a.get("contentType") or "").lower()
    if ct.startswith("image/"):
        return "image"
    if ct.startswith("video/"):
        return "video"
    if ct.startswith("audio/"):
        return "audio"
    if "gltf" in ct or "model/" in ct:
        return "model3d"
    path = re.split(r"[?#]", str(a.get("url") or ""))[0].lower()
    if _ASSET_MODEL_EXT.search(path):
        return "model3d"
    if _ASSET_IMAGE_EXT.search(path):
        return "image"
    if _ASSET_VIDEO_EXT.search(path):
        return "video"
    if _ASSET_AUDIO_EXT.search(path):
        return "audio"
    return "file"


def _parse_status_assets(s):
    data = s.get("data") if isinstance(s.get("data"), dict) else {}
    out = data.get("output") if isinstance(data.get("output"), dict) else None
    if out is None:
        out = s.get("output") if isinstance(s.get("output"), dict) else {}
    raw = []
    for key in ("model3d_assets", "processing_assets"):
        if isinstance(out.get(key), list):
            raw.extend(out[key])
    assets = []
    for a in raw:
        if not isinstance(a, dict) or not isinstance(a.get("url"), str) or not a["url"]:
            continue
        assets.append({"label": str(a.get("label") or a.get("filename") or ""),
                       "url": a["url"], "kind": _asset_kind(a)})
    return assets


def _asset_outputs(engine, assets, primary_url, media_kind):
    """Role ports for companion assets (twin of JS assetOutputs). The `assets`
    port always carries the full normalized list as JSON (JS-stringify shape:
    no spaces), so nothing is dropped; canonical roles surface as media refs."""
    if not assets:
        return {}
    out = {"assets": json.dumps(assets, separators=(",", ":"), ensure_ascii=False)}
    taken = set()

    def claim(role, test):
        for a in assets:
            if id(a) not in taken and test(a):
                taken.add(id(a))
                out[role] = engine._media_ref(a["url"])
                return

    def has(a, word):
        return word in a["label"].lower()

    if media_kind == "model3d":
        claim("depth", lambda a: a["kind"] == "image" and has(a, "depth"))
        claim("normals", lambda a: a["kind"] == "image" and has(a, "normal"))
        claim("mask", lambda a: a["kind"] == "image" and has(a, "mask"))
        claim("points", lambda a: a["kind"] == "model3d" and (
            has(a, "point") or re.split(r"[?#]", a["url"], maxsplit=1)[0].lower().endswith(".ply")))
        n = 2
        for a in assets:
            if a["kind"] != "model3d" or id(a) in taken or a["url"] == primary_url:
                continue
            taken.add(id(a))
            out["model%d" % n] = engine._media_ref(a["url"])
            n += 1
    elif media_kind == "video":
        claim("matte", lambda a: a["kind"] == "video" and has(a, "matte"))
        claim("cutout", lambda a: a["kind"] == "video" and a["url"] != primary_url
              and (has(a, "cutout") or has(a, "alpha")))
    return out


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


def _wait(engine, node, run_id):
    """Ask about the job until it is finished: {output port: media}."""
    if node.type == "model3d":
        kind, what, interval, limit = "model3d", "3D", engine.poll_model3d, engine.timeout_model3d
    else:
        kind, what, interval, limit = "video", "video", engine.poll_video, engine.timeout_video
    path = VIDEO_STATUS + "?requestId=" + urllib.parse.quote(str(run_id), safe="")
    for answer, status, seconds in engine.poll_job(path, interval, limit, run_id, what):
        engine.note_poll(node, run_id, status, seconds)
        if status in FAILED:
            raise NanoodleError("%s failed: %s" % (what, failure_reason(answer, status)), code="job-failed")
        if status not in DONE:
            continue
        if kind == "model3d":
            url, port = _model3d_status_url(answer, model_of(node)), "model"
        else:
            output = as_dict(as_dict(answer.get("data")).get("output") or answer.get("output"))
            url, port = _video_status_url(output), "video"
        if not url:
            raise NanoodleError("completed but no %s url" % port, code="empty-result")
        return {port: engine._media_ref(url),
                **_asset_outputs(engine, _parse_status_assets(answer), url, kind)}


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
    beside = {"video": sum(map(inline_length, sent.values())), "audio": 0, "text": 0}
    for wire in others:
        beside[wire.kind] += inline_length(wire.value)
    all_pictures = [*((url, what) for _key, url, what in pictures), *((s.value, port_name(s.port)) for s in stills)]
    return _wait(engine, node, send_pictures(engine, node, all_pictures, beside, submit))


def run_tvideo(engine, node, inp, on_cost):
    prompt = prompt_of(node, "no prompt")
    entry, saved, own = _options(engine, node, inp)
    return _send(engine, node, on_cost, prompt, saved, own, _extra_wires(engine, node, inp, entry, saved))


def run_ivideo(engine, node, inp, on_cost):
    prompt = text_field(node, "prompt").strip()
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
    prompt = text_field(node, "prompt").strip()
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
    prompt, sound = text_field(node, "prompt").strip(), as_url(inp["audio"])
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
        return send_pictures(engine, node, pictures, {"audio": inline_length(track)}, send, refused)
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


def _view_images(engine, node, views):
    """(the request key for several ordered views, the views it takes), or None when only the
    first one can be used."""
    spec = model3d_views(catalog_item(engine.catalog, "model3d", model_of(node)))
    if not spec or len(views) < spec.min:
        engine.input_dropped(node, (
            "this model needs at least %d views for multi-view — using the first image only" % spec.min
            if spec else "extra view image(s) ignored — this model takes a single image"))
        return None
    if len(views) > spec.max:
        engine.input_dropped(node, "dropped %d view image(s) over this model's limit of %d"
                             % (len(views) - spec.max, spec.max))
    return spec.key, views[:spec.max]


def run_model3d(engine, node, inp, on_cost):
    node.fields["model"] = model_of(node) or MODEL3D_IMAGE_DEFAULT
    takes = model3d_input_mods(engine.catalog, node.fields["model"])
    prompt = text_field(node, "prompt").strip()
    if prompt and not takes["text"]:
        engine.note(node, "This model takes an image only — the prompt stays, but this run ignores it.")
        prompt = ""
    wired, view_key = {}, None
    if inp.get("model"):
        if takes["mesh"] is False:      # None: nobody knows, so the mesh goes out
            engine.input_dropped(node, "This model generates from scratch — the model wire stays, "
                                       "but this run ignores it.")
        else:
            wired["model_url"] = as_url(inp["model"]).strip()
            if node.fields["model"] in MESH_MODE_MODELS:
                wired["input_mode"] = "mesh"
    # The saved picture stands in for a wire that brought nothing, not for a blank one.
    image = takes["image"] and as_url(inp["image"] if "image" in inp else node.fields.get("image"))
    views = media_ports(inp, EDIT_IMG_RE) if image and "model_url" not in wired else []
    pictures = [(image.strip(), "source image")] if image else []
    if len(views) > 1 and (several := _view_images(engine, node, views)):
        view_key, views = several
        pictures = [(view, "view image") for view in views]

    saved = as_dict(node.fields.get("modelOpts"))
    if view_key:    # the views are the whole input: no stale image saved under another model
        saved = {key: value for key, value in saved.items() if key not in SINGLE_PICTURE_KEYS}

    def submit(urls):
        sent = {view_key: urls} if view_key else {**dict(zip(("imageDataUrl",), urls)), **wired}
        return _submit(engine, node, on_cost, prompt, saved, sent)
    beside = {"model": sum(map(inline_length, wired.values()))}
    return _wait(engine, node, send_pictures(engine, node, pictures, beside, submit))
