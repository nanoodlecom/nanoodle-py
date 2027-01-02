"""What a step cannot run without: a model, its media, enough options, ffmpeg.

One statement of each rule, asked twice: before a run starts, about what the
graph shows, so that no earlier step is paid for a run that is certain to fail,
and again by the engine about the values that actually arrived.
"""

import re
from functools import partial

from . import magixx, pixverse
from .atelier import check_design_settings
from .audio_nodes import check_instructions, extra_json, remix_track
from .catalog import (MODEL3D_IMAGE_DEFAULT, catalog_item, chat_model_can, image_limit, model3d_input_mods, no_entry,
                      takes_no_prompt)
from .chat_nodes import decide_limits
from .cleanvoice import clean_voice_source
from .compare import check_compare_value, compare_text
from .decide import check_decide_images, decide_mode, decide_question_for
from .documents import check_document, check_known_request
from .endpoint import endpoint_resolve_target, endpoint_url
from .errors import NanoodleError
from .fields import choice_options, is_blank, is_scalar, number_of, strict_json
from .game_networks import network_recipe
from .graph import (ART_STEPS, CLIP_PORT_RE, EDIT_IMG_RE, GAME_NETWORKS, IMG_PORT_RE, CHAT_MAKERS, MOTION_FILMS,
                    NODE_TYPES, SOUND_PORT_RE, VID_PORT_RE, optional_node)
from .image_options import image_model_opts
from .inline_images import INLINE_IMAGE_BUDGET, inline_length, smallest_length
from .iodef import MOTION_NAMES, MOTION_PACKS
from .iodef import SETTING_SPECS
from .link_only import check_links, check_video_links, text_kind
from .linked_sound import NO_CLIP, NO_SONG
from .long_recording import check_held_recording
from .lora import air_params, lora_params
from .mask import check_mask_source
from .media import MEDIA_INLINE_MAX, as_url, check_inline_clip, is_data_url, is_svg_url, media_bytes
from .model3d_request import (check_json_settings, check_meshes, check_paint_model, place_pictures, plan_pictures,
                              settings_in_use)
from .model_needs import check_needs, check_port_cap
from .model_settings import FABRIC, fabric_version, video_settings
from .models import AUDIO_LYRICS_MODEL_RE, IMG_INPUT_ROLES, MESH_MODE_MODELS, PROMPT_OPTIONAL_RE
from .motion_director import check_director
from .music_files import check_music_files
from .open_options import check_each_job, check_each_option
from .picture_sets import count_pictures
from .public_link import input_media
from .qr_code import check_qr_picture, check_sides, own_sides, qr_contents
from .saved_drawing import check_drawing
from .sound_files import least_sound
from .sound_limit import check_held_length
from .speech_parts import check_speech_texts, planned_speech, speech_input
from .split_text import check_names, split_text
from .steps import as_dict, model_of, port_number, text_field
from .transcript import QWEN_ASR, output_of, transcript_fields, transcript_language, transcript_source
from .unset import _JS_SPACE, js_string, js_trim
from .video_jobs import needs_video_list
from .video_reference import (VIDEO_STEPS, VOICE_SELECTORS, check_magixx_job, check_quote, check_video_ports,
                              check_video_wires, has_voice_pair, shots_for_prompt, video_entry)
from .voice_sample import check_voice_sample, needs_converting
from .wav import about as wav_about

# Steps that send fields.model as it stands. The others have a default.
MODEL_STEPS = frozenset(t for t, spec in NODE_TYPES.items()
                        if spec.get("network") and t not in ("model3d", "cleanvoice", "splitsong", "videosound"))

# type -> ((port, the runner's message when it is empty), ...)
_MEDIA = {
    "localskeleton": (("mesh", "Connect a standing character GLB to Skeleton."),),
    "skeleton": (("mesh", "Connect a standing character GLB to Skeleton."),),
    "moveset": (("mesh", "Connect the model from Skeleton to Moveset."),),
    "vision": (("image", "no image input"),),
    "ivideo": (("image", "no image input"),),
    "resize": (("image", "no image input"),),
    "mask": (("image", "no image input"),),
    "inpaint": (("image", "no image — supply the image to repaint"),
                ("mask", "no mask — supply a B/W mask (white = repaint)")),
    "lipsync": (("image", "no image input"), ("audio", "no audio input")),
    "vedit": (("video", "no video input"),),
    "vframes": (("video", "no video input"),),
    "trimvideo": (("video", "no video input"),),
    "transitionvideo": (("video", "Connect the first clip."), ("video2", "Connect the second clip.")),
    "overlayvideo": (("video", "Connect the video below."), ("top", "Connect the video on top.")),
    "extractaudio": (("video", "no video input"),),
    "soundtrack": (("video", "no video input"), ("audio", "no audio input")),
    "trim": (("audio", "no audio input"),),
    "depthshift": (("image", "depthshift: wire an image"), ("depth", "depthshift: wire a depth map")),
    "remix": (("audio", "no audio — wire a source track into the audio port"),),
    "splitsong": (("audio", NO_SONG),),
    "videosound": (("video", NO_CLIP),),
    "render3d": (("model", "Render 3D needs a model input"),),
    "facerig": (("mesh", "Connect a GLB model to Face Rig."),),
    "lipsync3d": (("mesh", "Connect a face rig to Lip Sync 3D."),),
    "animated": (("mesh", "Connect a GLB model to Animated."),),
    "slice-3d": (("model", "Wire model into slice-3d."),),
    "sprite-stack-render": (("sheet", "Wire sheet into sprite-stack-render."),),
}

# type -> the message when its prompt is empty. For Edit see _check_edit.
_NO_PROMPT = {
    "llm": "no prompt",
    "game": "no game idea — describe the game to build, or the change to make",
    "draw2d": "nothing to draw — describe the drawing, or the change to make",
    "build3d": "nothing to build — describe the 3D model, or the change to make",
    "trainnet": "nothing to learn — describe what the network should make, or the change to it",
    "animated": "Describe how the 3D model should move.",
    "image": "no prompt",
    "tvideo": "no prompt — describe the video to generate",
    "inpaint": "no prompt — say what to paint into the masked area",
    "music": "no prompt — describe the track",
    "tts": "no text — give the Speech node something to say",
    "remix": "no prompt — describe the cover / extension first",
    "videosound": "Type what you want to hear.",
}

_UPLOADS = {
    "upload": ("image", "no image provided — supply it as a run input"),
    "aupload": ("audio", "no audio provided — supply it as a run input"),
    "vupload": ("video", "no video provided — supply it as a run input"),
    "mupload": ("model", "no 3D file — add one, or a public link to it"),
    "dupload": ("document", "no document — this Document input has no file"),
}

UPLOAD_FIELDS = {ntype: field for ntype, (field, _message) in _UPLOADS.items()}


def mesh_source(fields):
    """The file of a 3D input: the uploaded one, else its public link, else "". Whether the link works shows when a
    step opens it."""
    if not is_blank(as_url(fields.get("model"))):
        return fields["model"]
    link = js_trim(js_string(fields.get("url") or ""))
    if link and not re.match("https://", link, re.I):
        raise NanoodleError("the link to the 3D file must start with https://", code="invalid-input")
    return link


def _img_slot(i):
    """Slot index (1-based) -> EDIT_IMG_RE port name."""
    return "image" if i == 1 else "image%d" % i


def _check_roles(model, ports):
    """Refuse a role-model edit BEFORE the paid call unless every slot is wired.

    Judged by port name, never by count: a lone ``image2`` would otherwise be
    promoted into the person slot and buy a silently wrong result. One image is a
    plain 400 upstream (uncharged); a swapped pair is charged.
    """
    roles = IMG_INPUT_ROLES.get(model, ())
    missing = [r for i, r in enumerate(roles) if _img_slot(i + 1) not in ports]
    if missing:
        slots = ", ".join("%s (%s)" % (r, _img_slot(i + 1)) for i, r in enumerate(roles))
        raise NanoodleError("%s needs %d images: %s — %d wired (missing: %s)" % (
            model, len(roles), slots, len(roles) - len(missing), ", ".join(missing)), code="missing-input")


def _check_edit(node, ports, wired_fields, catalog):
    """Refuse an Edit step whose pictures or instruction do not suit its model."""
    fields, model_known = node.fields, "model" not in wired_fields
    pictures = [port for port in ports if EDIT_IMG_RE.match(port)]
    if model_known:
        row = catalog_item(catalog, "image", model_of(node))
        if row:
            check_port_cap(pictures, image_limit(row, "max_input_images"), row.get("name") or row.get("id"),
                           lambda port: re.sub("(?=[0-9])", " ", port, count=1), "image")
            check_needs("edit", row)
        _check_roles(fields.get("model"), ports)
    if not pictures:
        raise NanoodleError("no image input", code="missing-input")
    if (wired_fields & {"model", "modelOpts", "prompt"} or not is_blank(fields.get("prompt"))
            or takes_no_prompt(catalog, model_of(node)) or PROMPT_OPTIONAL_RE.search(model_of(node))):
        return

    def converts(options):
        if model_of(node) != "ideogram/vector" or image_model_opts(options).get("vector_operation") != "convert":
            raise NanoodleError("no edit instruction", code="missing-input")
    check_each_option(node, wired_fields, catalog, converts)


def lipsync_needs_portrait(model_id, catalog):
    """Portrait required unless the opt-in catalog marks the model
    image_to_video:false — preset-only avatars (HeyGen Avatar V) and
    song→video generators (PixVerse VibeMV) run from audio alone.
    Mirror of nanoodle-js avatarNeedsPortrait: no catalog / unknown model
    keeps the long-standing portrait requirement."""
    it = catalog_item(catalog, "video", model_id)
    if it is None:
        return True
    caps = it.get("capabilities") or {}
    return bool(caps.get("image_to_video") or it.get("i2v"))


# Characters of a request that are kept free for an avatar's picture. Enough for any JPEG at its smallest.
PORTRAIT_SHARE = 512 * 1024
# What a second of sound takes as a Trim step makes it: 16-bit mono WAV at 16 kHz, in base64.
_TRIMMED_SECOND = 16000 * 2 * 4 / 3
_WAV_HEAD = 100     # more than the characters before the first sample


def portrait_room(url):
    """The characters an avatar's picture needs at its smallest. A see-through one stays a PNG,
    and may need more than the usual share."""
    length = inline_length(url)
    return length if length <= PORTRAIT_SHARE else max(PORTRAIT_SHARE, smallest_length(url))


def sound_too_long(taken, cause=None):
    """The error for an avatar whose sound cannot go out, not even beside the smallest version of
    its picture, which takes ``taken`` characters. It says how much of the sound would fit, and
    that much then does. ``cause`` is what it is when the picture leaves room for no sound at all.
    """
    seconds = int((INLINE_IMAGE_BUDGET - _WAV_HEAD - taken) // _TRIMMED_SECOND)
    if seconds < 1:
        return cause or NanoodleError("the picture leaves no room for sound (~4 MB limit of one request) — "
                                      "use a smaller picture", code="body-too-large")
    return NanoodleError("the audio is too long to send%s (~4 MB limit of one request). About %d seconds fit: "
                         "put a Trim audio step with a length of %d or less before this one, or use a hosted link"
                         % (" together with the picture" if taken else "", seconds, seconds), code="body-too-large")


def _has_picture(node, port, ports, blank):
    """A wire decides, also one that brings nothing. Without a wire the saved file counts."""
    return port in ports or (port not in blank and not is_blank(node.fields.get(port)))


def _check_model3d(node, ports, wired_fields, lists, catalog, blank):
    """Refuse a 3D step whose pictures, 3D file and prompt do not suit its model."""
    def refuse(message, code="missing-input"):
        raise NanoodleError(message, code=code)
    model = model_of(node) or MODEL3D_IMAGE_DEFAULT
    options, _idle = settings_in_use(as_dict(node.fields.get("modelOpts")), catalog, model, "model" in ports)
    takes, options_known = model3d_input_mods(catalog, model), "modelOpts" not in wired_fields
    wired = {port_number(port): lists.get(port, 1) for port in ports if EDIT_IMG_RE.match(port)}
    if wired and not takes["image"] and not takes["mesh"]:
        refuse("this 3D model takes text only — remove the image wire, or pick a model that takes pictures",
               "unsupported-model-input")
    if "image" not in ports and _has_picture(node, "image", ports, blank):
        wired[1] = 1
    plan = plan_pictures(catalog, model, wired, "model" in ports, "reference" in ports)
    if options_known:
        check_json_settings(place_pictures(options, plan), catalog, model)
        check_paint_model(options, bool(wired) or "reference" in ports, catalog, model)
    if "model" in ports:
        return
    from_scratch = model in MESH_MODE_MODELS and not (options_known and options.get("input_mode") == "mesh")
    if takes["mesh"] and not from_scratch:
        refuse("Connect a 3D file first.")
    prompt = "prompt" in wired_fields or not is_blank(node.fields.get("prompt"))
    if not (takes["image"] and wired) and not (takes["text"] and prompt):
        refuse("Connect an image first." if not takes["text"] else "Add a prompt first." if not takes["image"]
               else "Add a prompt or connect an image first.")


def _missing_text(node, ports, wired_fields, catalog):
    if "prompt" in wired_fields or not is_blank(node.fields.get("prompt")):
        return None
    if node.type == "tvideo" and "multi_prompt" in ports and (wired_fields & {"model", "modelOpts"} or shots_for_prompt(
            node.type, video_entry(catalog, model_of(node)), as_dict(node.fields.get("modelOpts")), ports)):
        return None     # the shots have prompts of their own
    alone = node.type == "inpaint" and "model" not in wired_fields and takes_no_prompt(catalog, node.fields.get("model"))
    return None if alone else _NO_PROMPT.get(node.type)


def _missing_media(node, ports, wired_fields, lists, catalog, blank):
    ntype, fields = node.type, node.fields
    model_known = "model" not in wired_fields
    if ntype in _UPLOADS:
        field, message = _UPLOADS[ntype]
        held = wired_fields & {field, "optional"} or (mesh_source(fields) if ntype == "mupload" else fields.get(field))
        return None if held or optional_node(node) else message
    if ntype == "combine":
        clips = sum(1 for p in ports if CLIP_PORT_RE.match(p) or VID_PORT_RE.match(p))
        return None if clips >= 2 else "wire at least two clips to combine"
    if ntype == "composite":
        likely = count_pictures(sum(1 for p in ports if EDIT_IMG_RE.match(p)), lists)[1]
        return None if likely >= 2 else "Connect at least two pictures."
    if ntype == "mixaudio":
        from .audio_mix import NO_SOUND
        return None if any(SOUND_PORT_RE.match(p) for p in ports) else NO_SOUND
    if ntype == "cleanvoice":
        return (None if {"audio", "video"} & ports or "url" in wired_fields or not is_blank(fields.get("url"))
                else "no audio — wire audio or a video in, or paste a public link to the recording")
    for port, message in _MEDIA.get(ntype, ()):
        if port in ports or (ntype == "inpaint" and _has_picture(node, port, ports, blank)):
            continue
        if ntype == "lipsync" and port == "image" and not (
                model_known and lipsync_needs_portrait(fields.get("model"), catalog)):
            continue
        return message
    return None


def _check_resize(fields):
    from .pictures import resize_target
    resize_target(fields.get("width"), fields.get("height"))


def _check_vframes(fields):
    from .local_media import frame_range
    frame_range(fields.get("stride"), fields.get("startSec"), fields.get("endSec"))


def _check_depthshift(fields):
    from .local_media import depth_shift_plan
    depth_shift_plan(fields.get("shiftX"), fields.get("shiftY"))


def _check_render3d(fields):
    from .render3d import render_plan
    render_plan(fields)


def _check_lettering(fields):
    from .page_drawing import check_words
    check_words(fields.get("text"))


def _check_qr(fields):
    qr_contents(fields.get("text"))


def _check_slices(fields):
    from .sprite_geometry import slice_settings
    slice_settings(fields)


def _check_sprite_view(fields):
    from .sprite_stack import check_render_settings
    check_render_settings(fields)


# Local steps whose settings alone can show that they will fail: the fields that decide it, and the check.
_LOCAL_CHECKS = {
    "resize": ({"width", "height"}, _check_resize),
    "vframes": ({"stride", "startSec", "endSec"}, _check_vframes),
    "depthshift": ({"shiftX", "shiftY"}, _check_depthshift),
    "render3d": ({"mode", "width", "height", "clipAxis", "fps", "duration"}, _check_render3d),
    "lettering": ({"text"}, _check_lettering),
    "qr": ({"text"}, _check_qr),
    "slice-3d": ({"preset", "resolution", "slices", "palette", "frames"}, _check_slices),
    "sprite-stack-render": ({"yaw", "pitch", "scale", "spacing", "turntable", "fps", "duration",
                             "yawStart", "yawEnd"}, _check_sprite_view),
}


_LORA_STEPS = ("image", "edit", "inpaint", "tvideo", "ivideo", "vedit")


def _check_limits(node, wired_fields):
    """Refuse a number outside the limits that the step's settings are listed with."""
    for field, _label, _kind, _default, _options, *more in SETTING_SPECS.get(node.type, ()):
        limits = more[0] if more else {}
        low, high = limits.get("min"), limits.get("max")
        if (low is None and high is None) or field in wired_fields:
            continue
        value = number_of(node.fields.get(field))
        if value is not None and not (low is None or low <= value) or (
                value is not None and high is not None and value > high):
            if node.type == "moveset" and field == "speed":
                raise NanoodleError(f"Choose a Moveset speed from {low} to {high}.", code="invalid-setting")
            raise NanoodleError("%s must be %s — got %s" % (
                field, "at least %s" % low if high is None else "between %s and %s" % (low, high), value),
                code="invalid-setting")


def _check_lyrics(node, wired_fields, extra):
    """Refuse a song without words for a model that needs some."""
    model = model_of(node)
    if (not wired_fields & {"model", "lyrics"} and AUDIO_LYRICS_MODEL_RE.search(model)
            and is_blank(extra.get("lyrics", node.fields.get("lyrics")))):
        raise NanoodleError("This model needs lyrics. Type them in the Lyrics box or connect a text."
                            if model.lower().endswith("/extend-song") else
                            "%s needs Lyrics — fill the Lyrics field of this step" % model, code="missing-input")


# The editor uses ASCII word boundaries but JavaScript whitespace inside a data URL.
_FIT_ADDRESS = re.compile(rf"\b(?:data:[^{_JS_SPACE},]*,|blob:)|^[{_JS_SPACE}]*data:", re.I | re.ASCII)


def _check_humanoid(node, wired):
    if node.type in ("skeleton", "localskeleton"):
        for key in ("model", "prompt"):
            value = node.fields.get(key)
            if key not in wired and value is not None and (
                    not isinstance(value, str) or _FIT_ADDRESS.search(value)):
                raise NanoodleError("Use text for Skeleton’s model and fitting notes.", code="invalid-setting")
    if node.type == "moveset":
        saved = node.fields.get("take")
        take = number_of(saved)
        if ("take" not in wired and not is_blank(saved)
                and (take is None or not 0 <= take <= 8 or int(take) != take)):
            raise NanoodleError("Choose take 1 to 8 or use 0 for all takes.", code="invalid-setting")
        selection = node.fields.get("moves")
        if "moves" not in wired and not is_blank(selection):
            names = {name.lower(): name for name in MOTION_NAMES}
            choices = {}
            for part in selection.split(",") if isinstance(selection, str) else [""]:
                label, at, pin = js_trim(part).lower().partition("@")
                name = names.get(label)
                if name is None:
                    raise NanoodleError("Select a Moveset pack or use comma-separated clip names.", code="invalid-setting")
                if at:
                    if name in MOTION_PACKS or len(pin) != 1 or pin not in "12345678":
                        raise NanoodleError("Choose a take for a single clip, such as Walk@3.", code="invalid-setting")
                    if "take" not in wired and take == 0:
                        raise NanoodleError("Use a default take from 1 to 8 when choosing individual takes.", code="invalid-setting")
                    if choices.setdefault(name, pin) != pin:
                        raise NanoodleError(f"Choose just one take for {name}.", code="invalid-setting")
        _check_limits(node, wired)  # Check speed before a missing mesh, like the other Moveset options.


def _check_settings(node, wired_fields, catalog):
    """Refuse stored settings that no step can work with, by reading them as the step will."""
    if node.type == "vlettering":
        from .vlettering import check_film_words, check_finish
        if "text" not in wired_fields:
            check_film_words(node.fields.get("text"))
        if "finish" not in wired_fields:
            check_finish(node.fields.get("finish"))
    if node.type != "moveset":
        _check_limits(node, wired_fields)
    fields, check = _LOCAL_CHECKS.get(node.type, ((), None))
    if check and not wired_fields & fields:
        check(node.fields)
    # Reading a setting refuses what no request can carry, unless a wire has yet to bring it.
    if node.type in _LORA_STEPS and not wired_fields & {"model", "loras", "loraUrl", "loraStrength"}:
        lora_params(node, catalog_item(catalog, "video", node.fields.get("model")))
    if node.type in ("image", "edit", "inpaint") and not wired_fields & {"model", "customCivitaiAir"}:
        air_params(node)
    if node.type in ("music", "tts", "remix") and "extraJson" not in wired_fields:
        _check_lyrics(node, wired_fields, extra_json(node))


def _check_split(node, ports, wired_fields, media):
    """Split text fails for sure without names, and with a text that is known by now and lacks one of them. Without a
    wire there is none. ``ports`` are the wired ones, also when they bring nothing."""
    check_names(node.fields)
    text = media.get("text") if "text" in ports else ""
    if text is not None and "missing" not in wired_fields:
        split_text(node.fields, text)


def _check_compare(node, ports, wired_fields, media):
    """Compare fails for sure without a text, with a value that fits none, and with a text that is known by now and
    can't be compared. ``ports`` as for _check_split."""
    if "text" not in ports:
        raise NanoodleError("There is no text to compare.", code="missing-input")
    if "value" not in wired_fields:
        check_compare_value(node.fields)
        if media.get("text") is not None:
            compare_text(node.fields, media["text"])


def _check_fabric(node, row, options, wired_fields):
    """A Fabric version has its own resolutions within the model's shared menu."""
    version = fabric_version(node, row, options)
    if version is None:
        return
    if not version:
        raise NanoodleError("Choose a listed Fabric version.", code="invalid-setting")
    if "resolution" in wired_fields:
        return
    sent, _ = video_settings(node, row, options)
    resolution = sent.get("resolution", options.get("resolution"))
    rates = as_dict(version.get("per_second_by_resolution"))
    if rates and resolution is not None and (not isinstance(resolution, str) or resolution not in rates):
        raise NanoodleError("Choose a resolution supported by this Fabric version.", code="invalid-setting")


def _check_video(node, in_order, wired_fields, media, link, catalog):
    """Refuse a video step whose model lacks something, or cannot take what is wired. ``in_order`` are its ports."""
    model = model_of(node)
    entry, row = video_entry(catalog, model), catalog_item(catalog, "video", model)
    has_prompt = "prompt" in wired_fields or not is_blank(node.fields.get("prompt"))
    if "modelOpts.provider" not in wired_fields:
        opts = as_dict(node.fields.get("modelOpts"))
        if pixverse.uses_fal(model, opts):
            prompt = None if "prompt" in wired_fields else text_field(node, "prompt")
            pixverse.check_fal(node.type, opts, in_order, prompt)
    if "modelOpts" in wired_fields:
        # A step will write the entire job, but cannot supply a missing port or change the model.
        if model == magixx.MODEL and not row:
            raise no_entry("video", (catalog or {}).get("video"), model)
        options = as_dict(node.fields.get("modelOpts"))
        if node.type == "lipsync" and has_voice_pair(entry) and VOICE_SELECTORS[entry.id] in options:
            # A known selector wire still wins over the pending object. It may rule out a right voice.
            check_video_ports(node.type, entry, options, in_order)
        else:
            check_each_job(entry, lambda opts: check_video_ports(node.type, entry, opts, in_order))
        if row:
            check_needs(node.type, row)
        check_magixx_job(node.type, entry, None, in_order, has_prompt)
        if model == FABRIC and "version" in as_dict(node.fields.get("modelOpts")):
            _check_fabric(node, row, node.fields["modelOpts"], wired_fields)
        return

    def check(options):
        if not row and needs_video_list(node.type, model, options):
            raise no_entry("video", (catalog or {}).get("video"), model)
        check_video_ports(node.type, entry, options, in_order)
        if row:
            check_needs(node.type, row)
            _check_fabric(node, row, options, wired_fields)
        check_quote(entry, options)
        check_video_wires(node.type, entry, options, in_order, media, node.fields, has_prompt)
        check_video_links(node, entry, options, in_order, link)
    check_each_option(node, wired_fields, catalog, check)


def _check_reads_documents(row):
    """A document needs a model that the catalog says reads one. Others would be paid for an answer about nothing."""
    if row and not as_dict(row.get("capabilities")).get("pdf_upload"):
        raise NanoodleError("%s can’t read documents. Pick another model." % (row.get("name") or row.get("id")),
                            code="unsupported-model-input")


def _check_starts(fields, ports):
    """Refuse a mix in which a sound starts after the longest one can end."""
    from .audio_mix import LONGEST_MIX, MIX_TOO_LONG, start_of
    if fields.get("mode") != "sequence" and any(
            start_of(fields.get(port.replace("audio", "start"))) >= LONGEST_MIX for port in ports if SOUND_PORT_RE.match(port)):
        raise NanoodleError(MIX_TOO_LONG, code="invalid-setting")


def _check_model_input(node, ports, images, catalog):
    """Refuse what a chat or Decide model cannot see or hear: it is billed and not noticed. ``images``: how many pictures
    come, at least one for a list that is not known yet."""
    model = model_of(node)
    if node.type == "decide":
        check_decide_images(images, decide_limits(catalog, model))
        return
    if node.type in CHAT_MAKERS:
        images = sum(1 for port in ports if EDIT_IMG_RE.match(port))
    elif node.type != "llm":
        images = int(node.type == "vision")
    clips = ports if node.type == "llm" else ()
    for wired, capability, what, port in (
            (images, "vision", "see images", "image"), ("audio" in clips, "audio_input", "hear audio", "audio"),
            ("video" in clips, "video_input", "watch video", "video")):
        if wired and not chat_model_can(catalog, model, capability):
            raise NanoodleError("%s cannot %s — pick a model that can, or remove the %s wire" % (model, what, port),
                                code="unsupported-model-input")
    if "document" in clips:
        _check_reads_documents(catalog_item(catalog, "chat", model))


def _check_held_media(node, ports, media, wired_fields, catalog):
    """Refuse a clip or picture the graph itself holds and no request can carry. The steps refuse
    them too, but by then an earlier step may have been paid for."""
    def held(port):
        url = media.get(port)
        return url if is_data_url(url) else ""

    def refuse(message):
        raise NanoodleError(message, code="body-too-large")

    sound = held("audio")
    if node.type == "remix" and sound and not wired_fields & {"model", "extraJson"}:    # it can go out in a smaller copy
        remix_track(node, "data:audio/wav," if least_sound(sound) < len(sound) else sound,
                    catalog_item(catalog, "audio", model_of(node)))
    for port in ("audio", "video") if node.type == "llm" else ():
        if held(port):
            check_inline_clip(held(port), port)
    if node.type == "llm" and held("document"):
        prompt, system = ("" if field in wired_fields else js_trim(js_string(node.fields.get(field) or ""))
                          for field in ("prompt", "system"))
        check_known_request(held("document"), prompt,
                            [system, *(held(port).partition(",")[2] for port in ("audio", "video"))])
    if node.type == "transitionvideo":
        from .video_transition import video_effect, video_overlap
        if "effect" not in wired_fields:
            video_effect(node.fields.get("effect"))
        if "duration" not in wired_fields:
            video_overlap(node.fields.get("duration"))
    if node.type == "overlayvideo" and "start" not in wired_fields:
        from .video_overlay import check_overlay_start
        check_overlay_start(node.fields.get("start"), held("video"))
    if "model" not in wired_fields:
        check_held_length(node, media, catalog, wired_fields)
        if node.type == "transcribe":
            check_held_recording(sound, model_of(node), catalog_item(catalog, "audio", model_of(node)))
    if node.type == "inpaint":      # other steps make a picture smaller; this one has to fit its mask
        stored = as_url(node.fields.get("image")) if "image" not in ports and "image" not in wired_fields else None
        if len(held("image") or (stored if is_data_url(stored) else "")) > MEDIA_INLINE_MAX:
            refuse("the image to repaint is too large to inline (~4 MB send limit) — use a smaller image")


def _check_face(node, wired, ports, taken, sources):
    def text(key):
        value = node.fields.get(key)
        if key in wired or value is None:
            return ""
        if node.type == "lipsync3d" and not is_scalar(value):
            bad(f"Check Lip Sync 3D's {key} setting.")
        return js_trim(js_string(value))

    def bad(message):
        raise NanoodleError(message, code="invalid-setting")

    if node.type == "facerig":
        if any(re.search(r"data:[^:,\s]*,|blob:", text(k), re.I) for k in ("prompt", "model")):
            raise NanoodleError("Face Rig takes text here. Connect the GLB to the mesh input.", code="invalid-input")
        return
    mode = text("mode") or "recording"
    if mode not in ("recording", "game"):
        bad("Choose Recording or Game dialogue in Lip Sync 3D.")
    take, strength = number_of(text("take") or "1"), number_of(text("strength") or "1")
    if take not in range(1, 9):
        bad("Pick a gesture take from 1 to 8.")
    if strength is None or not .25 <= strength <= 1.5:
        bad("Set speech strength from 0.25 to 1.5.")
    moods = ("happy", "worried", "surprised", "focused")
    if text("expression") not in ("", "neutral", *moods):
        bad("Use neutral, happy, worried, surprised or focused.")
    if text("blink").lower() not in ("", "true", "false", "yes", "no", "on", "off", "1", "0"):
        bad("Set Blink to true or false.")
    if "mode" in wired:
        return
    if mode == "game":
        if (any(p in ports or sources(p) for p in ("audio", "dialogue", "cues"))
                or "audio" in taken or "cues" in taken):
            bad("Game dialogue takes only a fitted face. Connect Voice Network to Game for speech or choose Recording here.")
        return
    if "mesh" in ports and "audio" not in ports:
        raise NanoodleError("Connect a voice to Lip Sync 3D or choose Game dialogue.", code="missing-input")
    dialogue = "" if text("cues") else text("dialogue")
    if dialogue and (len(dialogue.encode("utf-16-le", "surrogatepass")) > 4000 or
                     not re.search("[a-zA-Z]", dialogue) or re.search("[0-9]", dialogue)):
        bad("Use up to 2,000 characters of English dialogue. Spell out numbers.")
    cues = text("cues")
    if not cues:
        return
    if len(cues.encode("utf-16-le", "surrogatepass")) > 500000:
        bad("Use up to 250,000 characters of mouth cue JSON.")
    try:
        obj = strict_json(cues)
    except (ValueError, RecursionError):
        bad("Use a JSON object with a mouthCues array.")
    body = obj if isinstance(obj, dict) else {}
    meta = body.get("metadata")
    duration = body.get("duration")
    if duration is None:
        duration = meta.get("duration") if isinstance(meta, dict) else None
    if duration is None:
        duration = 60

    def number(n):
        return type(n) in (int, float) and 0 <= n <= 61

    if not number(duration) or duration == 0 or duration > 60.05:
        bad("Match the cue duration to the voice in seconds.")
    mouths = ("rest", "aa", "ee", "ih", "oh", "ou", "mbp", "fv", "ss", "sh", "l", "dd", "rr", *"ABCDEFGHX")
    for kind, names, size in [("mouthCues", mouths, 6000), ("expressions", (*moods, "blink", "wink"), 256)]:
        rows = body.get(kind)
        if rows is None and kind == "expressions":
            continue
        if not isinstance(rows, list) or len(rows) > size:
            bad("Use an array of up to %d %s." % (size, kind))
        prev = 0
        for i, row in enumerate(rows, 1):
            item = row if isinstance(row, dict) else {}
            start, end = item.get("start"), item.get("end")
            if (not number(start) or not number(end) or start < prev - 1e-7 or start >= duration or end > duration + .025
                    or end - start < .00001 or item.get("value") not in names):
                bad("Check %s item %d. Use ordered, non-overlapping start and end seconds within the voice and a valid value."
                    % (kind, i))
            prev = end


def _check_animation(fields, wired):
    def text(key):
        value = fields.get(key)
        return "" if key in wired or value is None else js_trim(js_string(value))

    if len(text("clip")) > 64 or re.search(r"[\x00-\x1f\x7f\u2028\u2029]", text("clip")):
        raise NanoodleError("Use a single line of up to 64 characters for the clip name.", code="invalid-setting")
    if (("loop" not in wired and isinstance(fields.get("loop"), (list, dict)))
            or text("loop").lower() not in ("", "true", "false", "yes", "no", "on", "off", "1", "0")):
        raise NanoodleError("Set Loop to true or false.", code="invalid-setting")
    rounds = number_of(text("rounds"))
    if rounds is not None and int(rounds) != rounds:
        raise NanoodleError("Animated takes 0 to 6 repairs.", code="invalid-setting")
    if any(re.search(r"data:[^:,\s]*,|blob:", text(key), re.I) for key in ("prompt", "model", "clip")):
        raise NanoodleError("Animated takes text here. Connect the GLB to the mesh input.", code="invalid-input")


def check_step(node, ports, wired_fields=(), catalog=None, media=None, blank=(), lists=None, picture=None,
               text_wired=False, spoken="", link=lambda port: None, meshes=lambda port: (), sources=lambda port: (),
               sure_motion_port=lambda port: True, taken=(), prompt_caps=None):
    """Raise the first reason ``node`` cannot run.

    ``ports``: the input ports that have a value. ``wired_fields``: fields whose
    value a wire brings later, so what is stored there says nothing yet. ``media``: port ->
    the clip, picture or JSON list that is already known to arrive there. ``blank``: the ports whose wire
    brings nothing. ``lists``: the ports that bring a list of pictures -> their number, 0 as long as nobody
    knows it. ``picture``: the KnownPicture on the port ``image`` of a mask or QR code. ``text_wired``: a wire takes
    the text of a Document input. ``spoken``: the text of a Speech step, as far as it is known. ``link(port)``: does a
    port bring a "file", a "drawn" picture, an "http" or an "https" link? None when that is not known (link_only.py).
    ``meshes(port)``: the kinds of 3D file that input steps bring to a port, "" where nobody knows.
    ``sources(port)``: all wired sources in preflight, the ones that supplied a value during the run.
    ``taken``: the output ports that have consumers.
    ``sure_motion_port(port)``: whether the end picture or the writers of a motion setting are certain.
    """
    in_order, ports, wired_fields = list(ports), set(ports), set(wired_fields)
    lists, media = lists or {}, media or {}
    _check_humanoid(node, wired_fields)
    if node.type in GAME_NETWORKS:
        network_recipe(node, wired_fields)
        return
    if node.type == "game" and not is_blank(node.fields.get("voice")):
        raise NanoodleError("Connect Voice Network to Network on Game.", code="invalid-setting")
    if node.type in ("facerig", "lipsync3d"):
        _check_face(node, wired_fields, ports, taken, sources)
    if node.type == "animated":
        _check_animation(node.fields, wired_fields)
    if node.type == "motiondirector":
        check_director(node.fields, lambda field: field not in wired_fields)
    if node.type in ART_STEPS:
        writers = sources("plan") if "plan" in wired_fields and node.type != "artdirector" else ()
        complete = bool(writers) and all(kind in ART_STEPS and port == "plan" for _, port, kind in writers)
        check_design_settings(node, wired_fields | ports, complete)
    if node.type in MODEL_STEPS and "model" not in wired_fields and is_blank(node.fields.get("model")):
        raise NanoodleError("pick a model first", code="no-model")
    message = _missing_media(node, ports, wired_fields, lists, catalog, blank)
    if node.type == "choice" and "options" not in wired_fields and not choice_options(node.fields.get("options")):
        message = "no options — this Choice has no options to pick from"
    if message:
        raise NanoodleError(message, code="missing-input")
    if node.type == "dupload" and "document" not in wired_fields:
        if not is_blank(node.fields.get("document")):
            check_document(as_url(node.fields["document"]), text_wired)
    elif node.type in _UPLOADS and UPLOAD_FIELDS[node.type] not in wired_fields:
        input_media(node.type, node.fields, UPLOAD_FIELDS[node.type])
        if re.fullmatch(r"\s*data:[^,]*(?:,\s*)?", js_string(node.fields.get(UPLOAD_FIELDS[node.type], "")), re.I):
            raise NanoodleError("the saved file is cut off — choose it again", code="invalid-input")
    if node.type == "split":
        _check_split(node, ports.union(blank), wired_fields, media)
    if node.type == "compare":
        _check_compare(node, ports.union(blank), wired_fields, media)
    saved = node.fields.get("game")
    if (node.type == "game" and "game" not in ports and not is_blank(saved)
            and not re.match(r"\s*(?:<|data:|https?:)", js_string(saved), re.I)):
        raise NanoodleError("the saved game is neither a page nor a link to one — choose the .html file again",
                            code="invalid-input")
    if node.type == "draw2d" and is_data_url(media.get("drawing")):
        check_drawing(media["drawing"])
    if node.type != "model3d" or "model" not in wired_fields:
        check_meshes(node, model_of(node) if node.type == "model3d" else None, in_order, meshes, link, catalog)
    if node.type == "model3d" and "model" not in wired_fields:
        _check_model3d(node, ports, wired_fields, lists, catalog, blank)
    if node.type == "transcribe":
        if "audio" not in ports and "url" not in wired_fields:
            transcript_source(None, node.fields.get("url"))
        if "model" not in wired_fields:
            model = model_of(node)
            if model == QWEN_ASR and "language" not in wired_fields:
                transcript_language(node)
            if "output" not in wired_fields:
                transcript_fields(output_of(node), catalog_item(catalog, "audio", model), model)
    if node.type == "image" and "model" not in wired_fields and (row := catalog_item(catalog, "image", model_of(node))):
        check_needs("image", row)
    if node.type == "edit":
        _check_edit(node, in_order, wired_fields, catalog)
    if node.type in VIDEO_STEPS and "model" not in wired_fields:
        _check_video(node, in_order, wired_fields, media, link, catalog)
    check_links(node, ports, wired_fields, link, catalog)
    extra = None if "extraJson" in wired_fields else partial(extra_json, node)
    if node.type == "music" and "model" not in wired_fields:
        check_music_files(node, catalog, ports, lambda port: link(port) or text_kind(media.get(port)), extra)
    if node.type == "tts" and "model" not in wired_fields:
        if extra is not None:
            advanced, row = extra(), catalog_item(catalog, "audio", model_of(node))
            check_instructions(node, row, advanced, wired_fields)
            texts = planned_speech(node, spoken, catalog, prompt_caps, speech_input(node, advanced))
            check_speech_texts(texts, row)
        check_voice_sample(model_of(node), catalog, "audio" in ports, link("audio"), extra)
    message = _missing_text(node, ports, wired_fields, catalog)
    if message:
        raise NanoodleError(message, code="missing-input")
    if node.type in MOTION_FILMS:
        from .motion import check_motion
        check_motion(node.type, node.fields, known=lambda field: field not in wired_fields,
                     has=ports.__contains__, sources=sources, sure=sure_motion_port)
    elif node.type not in ART_STEPS:
        _check_settings(node, wired_fields, catalog)
    if node.type == "mixaudio" and "mode" not in wired_fields:
        _check_starts(node.fields, ports)
    if picture and node.type == "mask" and "from" not in wired_fields:
        check_mask_source(picture.solid, node.fields.get("from"))
    if node.type == "qr":
        check_sides(node.fields, ports)
        if picture and "text" not in wired_fields:
            check_qr_picture(node.fields.get("text"), picture.short)
    _check_held_media(node, ports, media, wired_fields, catalog)
    if node.type == "endpoint" and not {"url", "mode"} & (ports | wired_fields):
        endpoint_url(endpoint_resolve_target(node, None)["url"])
    images, likely = count_pictures(sum(1 for port in ports if IMG_PORT_RE.match(port)), lists)
    if "model" not in wired_fields:
        _check_model_input(node, ports, images, catalog)
    if node.type == "cleanvoice" and not {"audio", "video", "url"} & (ports | wired_fields):
        clean_voice_source({}, node.fields)
    if node.type == "decide":
        mode = decide_mode(node.fields)
        reads = {"choose": "options", "score": "levels"}.get(mode)
        if not wired_fields & {"mode", "branch", reads}:
            decide_question_for(mode, node.fields, likely)
        if not images and "text" not in ports and "question" not in wired_fields and is_blank(
                node.fields.get("question")):
            raise NanoodleError("nothing to judge — wire text or an image into Decide", code="missing-input")


H264, CHROMIUM, SANDBOX = "h264", "chromium", "chromium with its sandbox"
_TOOLS = {"extractaudio": ("ffmpeg",), "soundtrack": ("ffmpeg",), "mixaudio": ("ffmpeg",),
          "vframes": ("ffmpeg", "ffprobe"), "trimvideo": ("ffmpeg", "ffprobe", H264),
          "transitionvideo": ("ffmpeg", "ffprobe", H264),
          "overlayvideo": ("ffmpeg", "ffprobe", H264), "depthshift": ("ffmpeg", H264), "lettering": (CHROMIUM,),
          **dict.fromkeys(MOTION_FILMS, (CHROMIUM, "ffmpeg", H264)),
          "skeleton": (SANDBOX,), "localskeleton": (SANDBOX,), "moveset": (SANDBOX,),
          "draw2d": (SANDBOX,), "build3d": (SANDBOX,), "trainnet": (SANDBOX,), "animated": (SANDBOX,),
          "facerig": (SANDBOX,), "lipsync3d": (SANDBOX,), **dict.fromkeys(ART_STEPS, (SANDBOX,))}
# type -> the ports whose pictures it draws, also those behind a link. For an SVG that takes Chromium.
_ONE_PICTURE = re.compile(r"^image$")
_DRAWS = {"resize": _ONE_PICTURE, "mask": _ONE_PICTURE, "qr": _ONE_PICTURE,
          "inpaint": re.compile(r"^(?:image|mask)$"), "composite": EDIT_IMG_RE,
          "depthshift": re.compile(r"^(?:image|depth)$"), "decide": IMG_PORT_RE}
# The picture ports of the other steps at the provider. They draw an SVG that they have as a file, and send a
# link on.
_SENDS = re.compile(r"^(?:image|img|ref|keyframe|middle)[0-9]*\Z|^(?:endframe|look|reference|(?:presenter|guest)_image)\Z")
# type -> the fields that can hold a picture instead of the port.
_PICTURE_FIELDS = {"inpaint": ("image", "mask"), "model3d": ("image",)}


def needed_tools(node, ports, wired_fields, svg, blank, sound, catalog, taken=()):
    """The programs a step cannot do without. Others may still use one for unusual files. ``ports``, ``wired_fields``
    and ``blank`` as for check_step. ``svg``: the ports that are sure to get an SVG -> "file" when the graph holds it,
    "result" when a model makes it. ``sound``: what is known to arrive at the port ``audio``. ``taken``: the outputs that
    lead to another step."""
    def draws(port, source):
        if node.type in _DRAWS:
            return _DRAWS[node.type].match(port)
        return node.spec().get("network") and source == "file" and _SENDS.match(port)

    tools = _own_tools(node, ports, wired_fields, sound, catalog)
    if node.type == "videosound" and "audio" in taken:      # without it there is still the video
        tools = ("ffmpeg",)
    saved = any(port not in ports and port not in blank and is_svg_url(as_url(node.fields.get(port)))
                for port in _PICTURE_FIELDS.get(node.type, ()))
    return (*tools, CHROMIUM) if saved or any(draws(*item) for item in svg.items()) else tools


def _own_tools(node, ports, wired_fields, sound, catalog):
    fields = node.fields
    if node.type == "transcribe" and "model" not in wired_fields and model_of(node) == QWEN_ASR:
        # Our own WAV reader also handles float samples. Other formats require a decoder before any paid step.
        return ("ffmpeg",) if is_data_url(sound) and not wav_about(media_bytes(sound)) else ()
    if node.type == "tts":
        converts = "model" not in wired_fields and needs_converting(model_of(node), sound, catalog)
        return ("ffmpeg",) if converts else ()
    if node.type == "combine":      # matching clips are joined without ffmpeg when every picture stays
        from .local_media import drops_seam
        return ("ffmpeg", "ffprobe", H264) if "dedup" not in wired_fields and drops_seam(fields.get("dedup")) else ()
    if node.type == "render3d":
        video = "mode" not in wired_fields and fields.get("mode") == "video"
        return ("ffmpeg", H264, CHROMIUM) if video else (CHROMIUM,)
    if node.type == "vlettering":
        return (CHROMIUM, "ffmpeg", H264, *(("ffprobe",) if "video" in ports else ()))
    if node.type == "qr":
        drawn = ("look" not in wired_fields and fields.get("look") != "plain") or own_sides(fields, ports)
        return (CHROMIUM,) if drawn else ()
    if node.type == "game":
        return (SANDBOX, *(("ffmpeg", "ffprobe") if any(VID_PORT_RE.match(port) for port in ports) else ()))
    if node.type == "upload":       # a Texture maker recipe has to be drawn
        return (CHROMIUM,) if "image" not in wired_fields and isinstance(fields.get("image"), dict) else ()
    if node.type == "decide":       # pictures are made smaller for the decision model
        return ("ffmpeg", "ffprobe") if any(IMG_PORT_RE.match(port) for port in ports) else ()
    return _TOOLS.get(node.type, ())


def check_tool(tool, step, stopped, *, probe=None):
    """Raise when a program is not installed, or cannot do what is asked of it. ``step`` is the name of the step that needs
    it. Nothing is said when ``stopped()`` came first."""
    if tool in (CHROMIUM, SANDBOX):
        from .chromium import require_browser   # inspection never imports Playwright
        require_browser()
        if tool == CHROMIUM:
            return
    from .local_media import h264_args, require_tool    # only local steps load the ffmpeg code
    if tool not in (H264, SANDBOX):
        require_tool(tool)
        return
    try:
        if tool == H264:
            h264_args()
        else:
            from .sealed_browser import check_start
            check_start(step, stopped, probe=probe)
    except NanoodleError as error:
        if error.code == "missing-tool" or (probe is not None and not stopped()):
            raise
        # No answer in time: let the step find out.
