"""What single models need that no catalog says. Data only.

Every rule here exists in the JavaScript and Rust executors too. Keep the order
and the names, so the tables can be compared line by line.
"""

import re

from .unset import js_trim

# Chat models without sampling or thinking controls: temperature and
# reasoning_effort are left out rather than sent and refused.
FIXED_SAMPLING_MODELS = frozenset(("google/gemini-4-carbon",))
# Chat models whose temperature NanoGPT ignores: OpenAI's reasoning models but not their
# chat versions, its search models, and the one above.
TEMPERATURE_LOCKED_RE = re.compile(
    r"(^|/)(azure-)?o[134](-|$)|(^|/)gpt-5(?![.\d-]*chat)|(^|/)gpt-latest$|-search-preview$|^google/gemini-4-carbon$",
    re.ASCII)

# Decision models that NanoGPT took away -> the one that took over.
RETIRED_DECIDE_MODELS = {"perplexity/pplx-decider-v1.1-27b": "perplexity/pplx-decider-v1.2"}

# ---- images ----
# Image models that take their shape as aspect_ratio beside a size in
# megapixels: id -> the shape sent when the step has none. Only for a run
# without a catalog row, and only these: a leftover aspect must not go to any
# other model.
ASPECT_RATIO_MODELS = {"bria/fibo-generate-1.5/text-to-image": "1:1"}
_LEVELS = ["low", "medium", "high"]
_GROUND = {"values": ["auto", "opaque", "transparent"], "default": "auto"}
# Settings that the provider documents and its catalog leaves out, as of 2026-12-25: (ids, name -> as
# supported_parameters has it). What a catalog row declares itself comes first (wired_model.py).
UNDECLARED_IMAGE_OPTIONS = (
    (re.compile(r"^gpt-image-1\Z"), {"quality": {"values": _LEVELS, "default": "high"}, "background": _GROUND}),
    (re.compile(r"^gpt-image-2\Z"), {"quality": {"values": _LEVELS, "default": "medium"}}),
    (re.compile(r"^openai/gpt-image-2\.5/"), {
        "quality": {"values": [*_LEVELS, "xhigh", "max"], "default": "high"}, "background": _GROUND}),
    (re.compile(r"^ideogram/vector\Z"), {
        "vector_operation": {"values": ["generate", "convert"], "default": "generate"},
        "mode": {"values": ["default", "simple"], "default": "default", "applies_to": ["convert"]}}),
)
# Models that turn a picture into an SVG for another price than the one listed: it holds while the catalog lists
# ``listed``, for any size.
CONVERSION_PRICES = {"ideogram/vector": {"listed": 0.272, "usd": 0.17}}
# The listed price of these is for the quality they start with. A higher one costs more, and no list says how much.
QUALITY_PRICED_RE = re.compile("gpt-image")
# With a LoRA these cost more than listed, and no list says how much.
LORA_PRICED_RE = re.compile("flux-3/klein")
# Sizes that a picture model takes beside the resolutions in its catalog row.
EXTRA_IMAGE_SIZES = {"gpt-image-2.6-flare": ("960x960",), "gpt-image-2.6-sunburst": ("960x960",)}
# Edit models that demand a FIXED, ORDERED set of input images. Nothing in the live catalog
# declares a minimum — a full 215-model scan (2026-07-31) found no min_items/min_input_images
# field, only free text — so the roles live here. The order IS the slot order: role 1 = the
# ``image`` port, role 2 = ``image2``, … (flux vto auto-detects the wearer either way, but a
# garment-first send is charged and drifts the identity toward the garment photo's model).
IMG_INPUT_ROLES = {
    "flux-pro/v1/vto": ("person", "garment"),
    "google/virtual-try-on": ("person", "garment"),
    "bria/virtual-try-on": ("person", "garment"),
    "bria/product-holding": ("person", "product"),
}
# Picture models that work from the picture alone, as their catalog rows say (prompt_length
# not_applicable). They get no instruction, also without a catalog.
NO_PROMPT_MODELS = frozenset((
    "bria/upscale-exact", "bria/rmbg-3", "google/virtual-try-on", "recraft-ai/recraft-creative-upscale",
    "recraft-ai/recraft-crisp-upscale", "topaz/restore/image", "topaz-transparent-upscale", "topaz-denoise-max",
    "topaz-super-focus", "birefnet/v2", "marigold-v2", "Cropper", "ideogram-v3-remove-text", "vosr2/image",
    "seedvr2-image", "clarity-ai-crystal-upscaler", "clarity-ai-pro-upscaler", "clarity-ai-flux-upscaler",
    "clarity-ai-creative-upscaler", "flux-pro/v1/erase", "bria/fibo-edit-1.5/eraser", "Upscaler", "ghiblify",
    "background-remover"))
# Edit models that read an instruction at most as a hint. A blank one is fine and is not sent.
# So is one for a vector drawing that is only converted.
PROMPT_OPTIONAL_RE = re.compile(
    r"^(?:bria/(?:remove-background-guided|fibo-edit-1\.5/expand)"
    r"|bytedance/seedream(?:-v5\.5/layer-decomposition|/v5/flash/layerize)"
    r"|kandinsky/image-sr-2\.0|depth-pro-2/image)$|upscal", re.I | re.ASCII)
# The longest long and short side of a picture, for models that say so in their description only.
PICTURE_SIDES = {"bytedance/dreamactor-v2": (1920, 1080)}
# Models whose listed price is for each started block of this many megapixels, which they say in
# their description only.
PICTURE_BLOCKS = {"topaz/restore/image": 4}
# Models whose pictures are always SVG.
SVG_MODELS = frozenset(("ideogram/vector", "recraft-ai/recraft-vectorize/image-to-vector"))

# ---- 3D models ----
# 3D models that take a mesh and also build from scratch. A wired mesh goes with
# input_mode "mesh", and only that mode needs one.
MESH_MODE_MODELS = frozenset(("hyper3d/lowpoly",))
# Models that make one kind of file, which is no GLB.
ONE_MESH_FORMAT = {"meshy/print/multi-color": "3MF", "tripo3d/splat": "SPLAT", "speridlabs/idol": "PLY"}
# Models that make an FBX when their switch ``quad`` is on.
QUAD_FBX_RE = re.compile(r"^tripo3d/(?:v2\.5|h3\.0|p2|convert)$")

# ---- LoRA ----
# Model ids by the parameters they take their LoRAs in. The first row whose
# words are all in the id decides; None takes no LoRA.
LORA_FAMILIES = (
    (("spicy",), None),
    (("p-h3-image",), "ph3"),
    (("p-image",), "pimage"),
    (("klein",), "flux2klein"),
    (("flux-2",), "flux2dev"),
    (("z-image",), "zimage"),
    (("ltx",), "ltx"),
    (("minimax-h3",), "h3"),
    (("anima", "lora"), "anima"),
    (("qwen-image-2.1", "lora"), "qwen21"),
    (("lora", "krea"), "krea"),
    (("lora",), "flux"),
)
# Families that take several, as lora_url_1, lora_scale_1, ... The others take one.
LORA_SLOTS = {"flux2dev": 4, "flux2klein": 3, "zimage": 3, "ltx": 3, "krea": 3,
              "h3": 3, "anima": 3, "qwen21": 3, "ph3": 3}
# A video model of a known family takes LoRAs. An image model must also be one
# of these: some of a family's edit and base models refuse the parameters.
IMAGE_LORA_RE = re.compile(
    r"flux-2-klein"
    r"|flux-3/klein/(?:base/)?(?:text-to-image|edit-image)"
    r"|minimax-h3/(?:text-to-image|image-edit)"
    r"|p-h3-image"
    r"|(?:^|[-/])lora(?:$|[-/])", re.I | re.ASCII)
IMAGE_NO_LORA_RE = re.compile(r"inpaint", re.I | re.ASCII)

# ---- AIR ids (custom-civitai, and catalog models named by their AIR) ----
CUSTOM_AIR_MODEL = "custom-civitai"
AIR_MODEL_RE = re.compile(r"(?:persona|civitai|runware):", re.I | re.ASCII)
# FLUX-family models are guidance-distilled, so a negative prompt has no effect
# and is left out: 100/101 FLUX.1, 103/104 depth and canny, 106 kontext,
# 107 krea, 111 SRPO, 160 Flex.1, 400 FLUX.2 and klein.
AIR_NO_NEGATIVE_RE = re.compile(r"runware:(?:100|101|103|104|106|107|111|160|400)@", re.I | re.ASCII)

# ---- video and music ----
# Models that bill every sample they make -> the key of the number of samples,
# its limits and its default, for a run without a catalog row.
SAMPLE_COUNT_MODELS = (
    (re.compile(r"mirelo-ai/sfx2", re.I | re.ASCII), {"key": "num_samples", "min": 1, "max": 4, "default": 2}),
)

# ---- audio ----
# Native music endpoints take the text as prompt (lyrics stay separate) ...
AUDIO_PROMPT_MODEL_RE = re.compile(
    r"(?:^|/)(?:prompt-to-song|generate-bgm)$|(?:^|/)mureka-ai/[^/]+/generate-song$|^minimax/music-3$",
    re.I | re.ASCII)
# ... and Yue2 takes it as style, beside lyrics.
AUDIO_STYLE_MODEL_RE = re.compile(r"yue2-3b/(?:text|music)-to-music$", re.I | re.ASCII)


def current_model(ntype, model):
    """The id that a step sends, trimmed. A Decide step's retired model is its successor."""
    model = js_trim(model)
    return RETIRED_DECIDE_MODELS.get(model, model) if ntype in ("decide", "decide-branch") else model


def audio_dropped_keys(model):
    """The text keys a model rejects: it takes the text as prompt, or as style."""
    if AUDIO_PROMPT_MODEL_RE.search(model):
        return ("input",)
    return ("input", "prompt") if AUDIO_STYLE_MODEL_RE.search(model) else ()


# Song models that refuse a request without lyrics.
AUDIO_LYRICS_MODEL_RE = re.compile(r"/(?:generate|extend)-song$|yue2-3b/(?:text|music)-to-music$", re.I | re.ASCII)
# Sound effect models, told by their id or their name in the catalog. Nothing is
# sung there: lyrics and instrumental are left out.
SOUND_EFFECT_RE = re.compile(r"(?:^|[/\s._-])sfx|sound[\s_-]?effects?", re.I | re.ASCII)
# Models with their own key for the file type -> that key, the types they take and
# the one they make without it. For a run without a catalog row.
AUDIO_FORMAT_MODELS = (
    (re.compile(r"mirelo-ai/sfx2", re.I | re.ASCII),
     {"key": "upload_audio_format", "values": ("wav", "mp3", "aac", "flac"), "default": "wav"}),
)
# Speech models that take a language. For a run without a catalog row.
AUDIO_LANGUAGE_RE = re.compile(r"qwen[^/]*tts|seed-(?:speech-)?tts|^async/tts-pro|^heygen/heygen-voice",
                               re.I | re.ASCII)
# Of those -> the language that the editor used to fill in by itself. The others have a default, which is
# "Auto" or blank.
FILLED_IN_LANGUAGES = ((re.compile(r"heygen/heygen-voice", re.I | re.ASCII), "ar"),)
# Speech models that copy the voice of a recording although the catalog does not say so -> the key it goes out
# under. "link": only as a public link. "only": they have no voices of their own. The catalog also calls Zonos 2
# and Chatterbox voice cloners, but the provider refuses them.
VOICE_SAMPLES = {
    "voxtral-mini-tts-3-0": {"key": "ref_audio", "link": False, "only": False},
    "f5-tts": {"key": "ref_audio_url", "link": True, "only": True},
}
# Keys that order more than one track. The steps keep one, so none is ever sent.
SONG_COUNT_RE = re.compile(
    r"n|number_of_songs|.*(?:generation_count|num_?songs|song_?count).*", re.I | re.ASCII | re.S)
# Covers a hosted source given as audio_url; other remix models take it as audio.
AUDIO_URL_MODELS = frozenset(("minimax/music-cover",))
