"""PixVerse V7's explicit fal route accepts a narrower request than its automatic route."""

from .errors import NanoodleError
from .graph import REF_AUDIO_PORT_RE, REF_PORT_RE, REF_VIDEO_PORT_RE
from .unset import js_trim, well_formed

MODEL = "pixverse-v7"
_START = ("imageUrl", "image", "image_url", "imageDataUrl")
_REFERENCES = (
    "reference_images", "images", "referenceImages", "image_urls",
    "reference_videos", "videos", "referenceVideos", "video_urls", "videoUrl", "videoDataUrl",
    "reference_audios", "audios", "referenceAudios", "audio_urls", "audioUrl", "audioDataUrl",
    "last_image",
)


def _choice(opts, key):
    value = opts.get(key)
    return js_trim(value).lower() if isinstance(value, str) else value


def uses_fal(model, opts):
    return model == MODEL and _choice(opts, "provider") == "fal"


def fal_options(ntype, opts):
    """The step owns the model, trimmed prompt and any wired first frame."""
    omit = {"model", "prompt"}
    if ntype == "ivideo":
        omit.update(_START)
    sent = {key: value for key, value in opts.items() if key not in omit}
    sent["provider"] = "fal"
    for key in ("mode", "task"):
        value = _choice(opts, key)
        if value in (None, ""):
            sent.pop(key, None)
        else:
            sent[key] = value
    return sent


def check_fal(ntype, opts, wired, prompt):
    """Validate the chosen job before mode fallback. None means a prompt wire has not arrived yet."""
    sent = fal_options(ntype, opts)

    def present(key):
        return sent.get(key) not in (None, "", [])

    starts = [sent[key] for key in _START if present(key)]
    image = ntype == "ivideo" or bool(starts)
    allowed = "image-to-video" if image else "text-to-video"
    if (ntype not in ("tvideo", "ivideo") or sent.get("mode") not in (None, "auto", allowed)
            or sent.get("task") not in (None, "generate")
            or len(starts) > 1 or any(not isinstance(value, str) for value in starts)
            or "endframe" in wired or any(present(key) for key in _REFERENCES)
            or any(rx.fullmatch(port) for port in wired for rx in (REF_PORT_RE, REF_VIDEO_PORT_RE, REF_AUDIO_PORT_RE))):
        raise NanoodleError("PixVerse V7 on fal takes text or one starting image. Choose auto for references.",
                            code="unsupported-model-input")
    if prompt is None:
        return
    prompt = js_trim(prompt)
    if not prompt:
        raise NanoodleError("This mode needs a prompt. Describe the result you want.", code="missing-input")
    if len(prompt) > 2048 or len(well_formed(prompt).encode("utf-8")) > 2048:
        raise NanoodleError("PixVerse V7 on fal takes prompts up to 2048 UTF-8 bytes. "
                            "Shorten the prompt or choose auto.", code="unsupported-model-input")
