"""Video, avatar and 3D steps: what each sends, and the one job behind it.

A job is submitted once and then only asked about: whatever goes wrong after
its id is known, it is never submitted again. The catalog says which settings
and extra pictures a model takes. What it does not take is left out, with a
notice when it was wired in.
"""

import json
import os
import re
import urllib.parse

from .catalog import catalog_item, video_input_mods
from .errors import NanoodleError
from .fields import number_of, round_half_up
from .graph import EDIT_IMG_RE, REF_PORT_RE
from .inline_images import INLINE_IMAGE_BUDGET, inline_length, send_pictures
from .lora import lora_params
from .media import MODEL_FILE_MIMES, as_url
from .requirements import lipsync_needs_portrait, portrait_room, sound_too_long
from .steps import DONE, FAILED, as_dict, failure_reason, first_text, media_ports, model_of, prompt_of, text_field
from .unset import is_unset, js_string

VIDEO_SUBMIT = "/api/generate-video"
VIDEO_STATUS = "/api/video/status"


# ---- settings the catalog decides about ---------------------------------------

def _js_truthy(v):
    """Whether JavaScript reads a catalog value as true: None, False, 0, NaN
    and blank are false; anything else, an empty dict or list too, is true."""
    if v is None or v is False or v == "":
        return False
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v == v and v != 0
    return True


def _lists_param(params, key):
    """Whether the catalog lists a parameter, tested as JavaScript does: an
    entry that is None, False, 0 or blank lists nothing (an empty dict does).
    The estimate reads the catalog the same way, so it prices what goes out."""
    return _js_truthy(params.get(key))


def _video_dims(node, catalog=None):
    """Resolution, shape and length under the names the model lists.

    Shape and length also go to a model nobody described, because a video step
    always shows them. Anything else that is not listed is a leftover from
    another model and stays here. The estimate prices what this sends.
    """
    if node.type == "model3d":
        return {}
    model = catalog_item(catalog, "video", model_of(node)) or {}
    params = as_dict(as_dict(model.get("supported_parameters")).get("parameters"))
    soft = node.type in ("tvideo", "ivideo")
    f, out = node.fields, {}
    # A blank, False or zero dim is no setting (is_unset): it takes the
    # catalog's default, and never goes out.
    if _lists_param(params, "resolution") and not is_unset(f.get("resolution")):
        out["resolution"] = f["resolution"]
    for field, keys in (("aspect", ("aspect_ratio", "orientation", "resolution_ratio")),
                        ("duration", ("duration", "seconds"))):
        key = next((key for key in keys if _lists_param(params, key)), keys[0])
        value = f.get(field)
        if is_unset(value):
            value = as_dict(params.get(key)).get("default")
        if (soft or _lists_param(params, key)) and not is_unset(value):
            out[key] = value
    return out


def frame_rate(node, catalog=None):
    """{the model's name for it: the step's frame rate}. Empty when the model lists none or
    the step has none: the provider then picks one."""
    model = catalog_item(catalog, "video", model_of(node)) or {}
    params = as_dict(as_dict(model.get("supported_parameters")).get("parameters"))
    key = next((key for key in ("fps", "frames_per_second") if _lists_param(params, key)), None)
    rate = node.fields.get("fps")
    return {} if key is None or node.type == "model3d" or is_unset(rate) else {key: rate}


def _known_parameters(engine, node):
    """(whether the catalog lists the model, the parameters it takes)."""
    item = catalog_item(engine.catalog, "video", model_of(node))
    listed = as_dict(as_dict(item).get("supported_parameters"))
    return item is not None, as_dict(listed.get("parameters")) or listed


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

    def media_ref(a):
        path = re.split(r"[?#]", a["url"], maxsplit=1)[0]
        mime = MODEL_FILE_MIMES.get(os.path.splitext(path)[1].lower()) if a["kind"] == "model3d" else None
        return engine._media_ref(a["url"], mime=mime)

    def claim(role, test):
        for a in assets:
            if id(a) not in taken and test(a):
                taken.add(id(a))
                out[role] = media_ref(a)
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
            out["model%d" % n] = media_ref(a)
            n += 1
    elif media_kind == "video":
        claim("matte", lambda a: a["kind"] == "video" and has(a, "matte"))
        claim("cutout", lambda a: a["kind"] == "video" and a["url"] != primary_url
              and (has(a, "cutout") or has(a, "alpha")))
    return out


# ---- the job --------------------------------------------------------------------

def _submit(engine, node, on_cost, prompt, sources, wired=None, drop_opts=()):
    """Send one paid job and return its id.

    ``sources`` are the media a stored modelOpts may override; ``wired`` ones win over it.
    """
    is_3d = node.type == "model3d"
    body = {"model": model_of(node)}
    # 3D omits an empty prompt so an image-only model isn't sent a blank string.
    if prompt or not is_3d:
        body["prompt"] = prompt
    dims = _video_dims(node, engine.catalog)
    body.update(sources)
    if node.type in ("tvideo", "ivideo", "vedit"):
        body.update(lora_params(node))
    # The frame rate alone gives way to a modelOpts copy: for long that was the only way to set
    # one, while the step's own holds the model's default until somebody changes it.
    body.update(frame_rate(node, engine.catalog))
    options = as_dict(node.fields.get("modelOpts"))
    body.update({k: v for k, v in options.items() if k not in drop_opts})
    body.update(dims)       # the step's own settings win over stale modelOpts keys
    body.update(wired or {})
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
            url, port, mime = _model3d_status_url(answer, model_of(node)), "model", "model/gltf-binary"
        else:
            output = as_dict(as_dict(answer.get("data")).get("output") or answer.get("output"))
            url, port, mime = _video_status_url(output), "video", None
        if not url:
            raise NanoodleError("completed but no %s url" % port, code="empty-result")
        return {port: engine._media_ref(url, mime=mime),
                **_asset_outputs(engine, _parse_status_assets(answer), url, kind)}


def _video_status_url(output):
    video = output.get("video")
    listed = video[0] if isinstance(video, list) and video else None
    return first_text(as_dict(video).get("url"), output.get("url"), as_dict(listed).get("url"))


# ---- wired media ----------------------------------------------------------------

def _source(kind, value):
    """A clip or a track under the key for a link or for inline bytes."""
    url = as_url(value)
    return {kind + ("Url" if re.match("https?:", url, re.I) else "DataUrl"): url}


def _video_references(engine, node, inp):
    """Send the ordered reference ports using the catalog's key and limit."""
    refs = media_ports(inp, REF_PORT_RE)
    if not refs:
        return {}
    model = model_of(node)
    item = catalog_item(engine.catalog, "video", model)
    params = (item or {}).get("supported_parameters") or {}
    params = params.get("parameters") or params
    pricing = (item or {}).get("pricing") or {}
    keys = ("reference_images", "reference_image_urls", "referenceImages")
    key = next((k for k in keys if k in params), None)
    modes = (params.get("mode") or {}).get("options") or []
    if not key:
        from .estimate import pricing_advertises_refs
        advertised = pricing_advertises_refs(pricing) or any(
            isinstance(m, dict) and re.match(r"reference\b", str(m.get("value")), re.I)
            for m in modes)
        if item is not None and not advertised:
            engine.input_dropped(node, "reference image(s) ignored — this model doesn't support them")
            return {}
        key = "reference_images"
    spec = params.get(key) or {}
    spec = spec if isinstance(spec, dict) else {}
    limit = spec.get("max") or spec.get("maxItems") or spec.get("max_items")
    if not limit:
        # Match the JS runner when providers document a family limit separately.
        if re.search("seedance|minimax-h3", model, re.I):
            limit = 9
        elif re.search(r"gemini-omni-flash/v1\.2", model, re.I):
            limit = 6
        elif re.search("luma|ray", model, re.I):
            limit = 4
        else:
            limit = pricing.get("included_reference_images") or 4
    try:
        cap = int(limit)
    except (TypeError, ValueError, OverflowError):
        cap = 4
    cap = cap if cap > 0 else 4
    if len(refs) > cap:
        engine.input_dropped(node, "dropped %d reference image(s) over this model's limit of %d"
                             % (len(refs) - cap, cap))
    return {key: refs[:cap]}


def run_tvideo(engine, node, inp, on_cost):
    prompt = prompt_of(node, "no prompt")
    references = _video_references(engine, node, inp)
    return _wait(engine, node, _submit(engine, node, on_cost, prompt, {}, references))


def run_ivideo(engine, node, inp, on_cost):
    prompt = text_field(node, "prompt").strip()
    pictures = {"imageDataUrl": (as_url(inp["image"]), "source image")}
    if inp.get("endframe"):
        pictures["last_image"] = (as_url(inp["endframe"]), "end frame")

    def submit(urls):
        return _submit(engine, node, on_cost, prompt, dict(zip(pictures, urls)))
    return _wait(engine, node, send_pictures(engine, node, pictures.values(), 0, submit))


def _keyframe_time(node):
    """The node's keyframe timestamp in seconds (fields.keyframeTime; default 0)."""
    return max(0, number_of(node.fields.get("keyframeTime")) or 0)


def _character_image(engine, node, inp):
    """The still a motion-transfer model animates, beside the clip that drives it.

    A model that also takes text would make a new video from the still and
    ignore the clip. Without a catalog the wire is sent: it was put there on purpose.
    """
    if not inp.get("image"):
        return {}
    known, _params = _known_parameters(engine, node)
    mods = video_input_mods(engine.catalog, model_of(node)) or []
    if known and not ("image" in mods and "video" in mods and "text" not in mods):
        engine.input_dropped(node, "character image ignored — this model would make a new video from it "
                                   "instead of editing the clip")
        return {}
    return {"imageDataUrl": (as_url(inp["image"]), "character image")}


def _background(node, inp):
    if (as_dict(node.fields.get("modelOpts")).get("output_format") or "mp4") != "mp4":
        raise NanoodleError("Choose MP4 to use a background image.", code="invalid-setting")
    url = as_url(inp["background"])
    if not re.fullmatch(r"https://\S+", url, re.IGNORECASE):
        raise NanoodleError("Use the sample background or connect an image with a public HTTPS URL.",
                            code="invalid-input")
    return {"background_image": url}


def run_vedit(engine, node, inp, on_cost):
    prompt = text_field(node, "prompt").strip()
    clip, wired = _source("video", inp["video"]), _video_references(engine, node, inp)
    beside = [*clip.values(), *(url for references in wired.values() for url in references)]
    pictures = _character_image(engine, node, inp)
    known, params = _known_parameters(engine, node)
    # A listed model never gets what its row lacks, not even a copy that
    # modelOpts kept from another model. An unknown one gets what the graph says.
    drop_opts = []
    if known and as_dict(params.get("keyframes")).get("type") != "array":
        drop_opts.append("keyframes")
        if inp.get("keyframe"):
            engine.input_dropped(node, "keyframe image ignored — this model doesn't take keyframes")
    elif inp.get("keyframe"):
        pictures["keyframes"] = (as_url(inp["keyframe"]), "keyframe image")
    if known and "background_image" not in params:
        drop_opts.append("background_image")
        if inp.get("background"):
            engine.input_dropped(node, "background image ignored — this model doesn't take one")
    elif inp.get("background"):
        wired.update(_background(node, inp))

    def submit(urls):
        sent = dict(zip(pictures, urls))
        if "keyframes" in sent:
            sent["keyframes"] = [{"time": _keyframe_time(node), "image_url": sent["keyframes"]}]
        return _submit(engine, node, on_cost, prompt, clip, {**wired, **sent}, drop_opts)
    other = sum(map(inline_length, beside))
    return _wait(engine, node, send_pictures(engine, node, pictures.values(), other, submit))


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
        raise NanoodleError("This avatar model needs two separate audio tracks (multi-speaker). "
                            "Pick a single-speaker avatar model.", code="unsupported-model-input") from None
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
    portrait = {}       # as it went out last

    def post(track):
        return _submit(engine, node, on_cost, prompt, {**portrait, **_source("audio", track)})

    def submit(track, refused):
        def send(urls):
            portrait.update(zip(("imageDataUrl",), urls))
            return post(track)
        return send_pictures(engine, node, pictures, inline_length(track), send, refused)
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
    from .estimate import model3d_view_spec
    spec = model3d_view_spec(engine.catalog, model_of(node))
    if not spec or len(views) < spec["min"]:
        engine.input_dropped(node, (
            "this model needs at least %d views for multi-view — using the first image only" % spec["min"]
            if spec else "extra view image(s) ignored — this model takes a single image"))
        return None
    if len(views) > spec["cap"]:
        engine.input_dropped(node, "dropped %d view image(s) over this model's limit of %d"
                             % (len(views) - spec["cap"], spec["cap"]))
    return spec["key"], views[:spec["cap"]]


def run_model3d(engine, node, inp, on_cost):
    from .estimate import MODEL3D_IMAGE_DEFAULT, MODEL3D_IMAGE_KEYS, model3d_input_mods
    node.fields["model"] = model_of(node) or MODEL3D_IMAGE_DEFAULT
    takes = model3d_input_mods(node.fields["model"], engine.catalog)
    prompt = text_field(node, "prompt").strip()
    if prompt and not takes["text"]:
        engine.note(node, "This model takes an image only — the prompt stays, but this run ignores it.")
        prompt = ""
    wired, view_key = {}, None
    if inp.get("model"):
        if takes["mesh"]:
            wired["model_url"] = as_url(inp["model"]).strip()
        else:
            engine.input_dropped(node, "This model generates from scratch — the model wire stays, "
                                       "but this run ignores it.")
    image = takes["image"] and as_url(inp.get("image") or node.fields.get("image"))
    views = media_ports(inp, EDIT_IMG_RE) if image and "model_url" not in wired else []
    pictures = [(image.strip(), "source image")] if image else []
    if len(views) > 1 and (several := _view_images(engine, node, views)):
        view_key, views = several
        pictures = [(view, "view image") for view in views]

    def submit(urls):
        if view_key:    # the views are the whole input: no stale image saved under another model
            return _submit(engine, node, on_cost, prompt, {}, {view_key: urls}, MODEL3D_IMAGE_KEYS)
        return _submit(engine, node, on_cost, prompt, dict(zip(("imageDataUrl",), urls)), wired)
    other = sum(map(inline_length, wired.values()))
    return _wait(engine, node, send_pictures(engine, node, pictures, other, submit))
