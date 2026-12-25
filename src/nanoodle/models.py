"""What single models need that no catalog says. Data only.

Every rule here exists in the JavaScript and Rust executors too. Keep the order
and the names, so the tables can be compared line by line.
"""

import re

from .unset import js_trim

# Chat models without sampling or thinking controls: temperature and
# reasoning_effort are left out rather than sent and refused.
FIXED_SAMPLING_MODELS = frozenset(("google/gemini-4-carbon",))

# Decision models that NanoGPT took away -> the one that took over.
RETIRED_DECIDE_MODELS = {"perplexity/pplx-decider-v1.1-27b": "perplexity/pplx-decider-v1.2"}

# Image models that take their shape as aspect_ratio beside a size in
# megapixels: id -> the shape sent when the step has none.
ASPECT_RATIO_MODELS = {"bria/fibo-generate-1.5/text-to-image": "1:1"}

# ---- images ----
# Models whose pictures are always SVG.
SVG_MODELS = frozenset(("ideogram/vector", "recraft-ai/recraft-vectorize/image-to-vector"))

# ---- 3D models ----
# 3D models that take a mesh and also build from scratch. A wired mesh goes with
# input_mode "mesh", and only that mode needs one.
MESH_MODE_MODELS = frozenset(("hyper3d/lowpoly",))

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
    r"|flux-3/klein/(?:base/)?text-to-image"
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


# Keys that order more than one track. The steps keep one, so none is ever sent.
SONG_COUNT_RE = re.compile(
    r"n|number_of_songs|.*(?:generation_count|num_?songs|song_?count).*", re.I | re.ASCII | re.S)
# Covers a hosted source given as audio_url; other remix models take it as audio.
AUDIO_URL_MODELS = frozenset(("minimax/music-cover",))
