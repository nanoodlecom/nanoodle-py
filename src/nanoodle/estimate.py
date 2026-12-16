"""Up-front run-cost estimate for a graph.

A USD forecast from a caller-supplied NanoGPT catalog, before anything runs.
Nothing here fetches. This is the library twin of the editor/play "~$X to run"
chip and of nanoodle-js estimate.mjs: the same rules price the same graph.

Each priced node also says how its number was found (``items[].basis``):

``"catalog"``
    the catalog's own price for exactly what the run will request (the size,
    resolution, duration, tier and inputs it sends);
``"guess"``
    the estimator had to assume something: the catalog lists no price for the
    requested tier or length, does not say how long a clip the run makes,
    bills the length of an input it cannot measure, gives the billing only as
    text it cannot read, uses a shape the estimator does not know, or carries
    a price component (a per-request fee, a surcharge) this estimate does not
    include. ``guesses`` says why.

A guess is still priced so an editor chip stays useful. Where the catalog
bounds the unknown (a tier it does not list, a clip length it does not state)
that is the dearest figure it allows, a length its duration list does not
offer is priced at the next listed length up, and a fraction of a second on a
whole-second duration at the next whole second; where it does not (a price
field this estimator does not model, an input's length, a catalog whose only
figure is a minimum charge) it is the figure without that part, and the run
can cost more. A guess is never ``exact``. A server that charges strangers
should refuse guesses: pass ``strict=True`` and they count as ``unpriced``
instead. Deny by default: a node is "catalog" only when every price field
that applies to its request was read by the pricing path.

Video audio follows nanoodle #712: an untouched audio switch (the key absent
from ``modelOpts``) is priced at the catalog default, which is what NanoGPT
bills when the generate-video body omits the key. An explicit off stays on the
silent tier. A model with no audio-switch descriptor stays silent.
"""

import json
import math
import re
import threading

from .graph import EDIT_IMG_RE, IMG_PORT_RE, REF_PORT_RE, Graph
from .unset import _JS_SPACE, is_unset, js_number, js_parse_float, js_string, js_trim

# Billable node type → catalog kind. A type absent here is free and local.
PRICE_KIND = {
    "llm": "chat", "vision": "chat", "decide": "chat",
    "image": "image", "edit": "image", "inpaint": "image",
    "tvideo": "video", "ivideo": "video", "vedit": "video", "lipsync": "video",
    "music": "audio", "remix": "audio", "tts": "audio", "transcribe": "audio",
    "cleanvoice": "audio",
    "model3d": "model3d",
}

_VIDEO_FILTER = {"ivideo": "i2v", "vedit": "v2v", "tvideo": "t2v", "lipsync": "avatar"}
_FILTER_TYPE = {v: k for k, v in _VIDEO_FILTER.items()}

# Fallback assumptions when a run's real quantity isn't knowable up front.
EST = {"llmInTokens": 1000, "llmOutTokens": 500, "ttsChars": 600,
       "audioSeconds": 30, "sttMinutes": 1, "videoFps": 30}

# Public catalog rates for these ids are a fraction of the pre-charge 402 quote
# (or only a minimum). The quote table replaces them until the catalog publishes
# a real duration-scaled rate. Twin of index.html VIDEO_QUOTE_PER_SECOND.
VIDEO_QUOTE_PER_SECOND = {
    "minimax-h3-singularity/image-to-video": {
        "default_resolution": "480p", "default_duration": 5,
        "per_second_by_resolution": {"480p": 0.05, "540p": 0.075, "768p": 0.1, "1080p": 0.2}},
    "minimax-h3-singularity/image-to-video-lora": {
        "default_resolution": "480p", "default_duration": 5,
        "per_second_by_resolution": {"480p": 0.0625, "540p": 0.09375, "768p": 0.125, "1080p": 0.25}},
    "minimax-h3/reference-to-video": {
        "default_resolution": "480p", "default_duration": 5,
        "per_second_by_resolution": {"480p": 0.05, "540p": 0.075, "768p": 0.125, "1080p": 0.25}},
    "minimax/h3-max/multi-angle/image-to-video": {
        "default_resolution": "480p", "default_duration": 5,
        "per_second_by_resolution": {"480p": 0.05, "768p": 0.08, "1080p": 0.16}},
    "minimax/h3-max/extend-video": {
        "default_resolution": "768p", "default_duration": 5,
        "per_second_by_resolution": {"480p": 0.05, "768p": 0.08, "1080p": 0.16, "2k": 0.32}},
    "grok-imagine-video-1.5-lite": {
        "default_resolution": "720p", "default_duration": 6,
        "per_second_by_resolution": {"480p": 0.02, "720p": 0.03, "1080p": 0.14}},
    "minimax/h3-max-turbo/extend-video": {
        "default_resolution": "768p", "default_duration": 5,
        "per_second_by_resolution": {"480p": 0.025, "768p": 0.04, "1080p": 0.08, "2k": 0.16}},
    # Catalog raw tables are 1/1.7 of the 402 quote (Seedance 1.5 Pro 720p 5s
    # silent $0.13 / with audio $0.26). Same raw shape, so the audio switch
    # still picks the column.
    "bytedance-seedance-v1.5-pro": {"raw": {
        "type": "resolution-per-second-audio-toggle", "defaultDuration": 5, "defaultResolution": "720p",
        "withoutAudioPricesPerSecond": {"480p": 0.012, "720p": 0.026, "1080p": 0.052},
        "withAudioPricesPerSecond": {"480p": 0.024, "720p": 0.052, "1080p": 0.104}}},
    "bytedance-seedance-v1.5-pro-fast": {"raw": {
        "type": "resolution-per-second-audio-toggle", "defaultDuration": 5, "defaultResolution": "720p",
        "withoutAudioPricesPerSecond": {"720p": 0.02, "1080p": 0.03},
        "withAudioPricesPerSecond": {"720p": 0.04, "1080p": 0.06}}},
}

# Kling names its audio switch "sound" (keep_original_sound keeps the source's).
# ASCII only when ignoring case, as in JavaScript: without re.ASCII the long s
# ("ſ") matches "s" and the dotless i ("ı") matches "i", so "ſound" read as the
# switch and "dıſable_audio" as a negated key, and the price followed a key the
# JavaScript estimate does not read that way.
_AUDIO_KEY = re.compile(r"audio|^sound\Z", re.I | re.ASCII)
_AUDIO_NEG = re.compile(r"^(no|disable|without|mute)", re.I | re.ASCII)
_ON = (True, "true", 1, "1", "on", "yes")
_OFF = (False, "false", 0, "0", "off", "no")

MODEL3D_IMAGE_DEFAULT = "tripo3d/v2.5"
MODEL3D_TEXT_DEFAULT = "wavespeed-ai/hunyuan-3d-v3.1-rapid"


class Estimate(object):
    """Forecast for one run. ``unpriced > 0`` means ``usd`` is a lower bound.

    ``guessed`` counts billable nodes whose price is a guess (in strict mode
    they are also unpriced). ``items`` has one dict per billable node, in graph
    order: ``{"node_id", "type", "kind", "model", "usd", "exact", "basis",
    "guesses"?}``; ``usd`` and ``basis`` are None when the node could not be
    priced, and ``guesses`` is present only on a guess.
    """

    __slots__ = ("usd", "exact", "priced", "unpriced", "guessed", "items")

    def __init__(self, usd, exact, priced, unpriced, guessed=0, items=None):
        self.usd = usd
        self.exact = exact
        self.priced = priced
        self.unpriced = unpriced
        self.guessed = guessed
        self.items = items if items is not None else []

    def __repr__(self):
        return "Estimate(usd=%r, exact=%r, priced=%r, unpriced=%r, guessed=%r)" % (
            self.usd, self.exact, self.priced, self.unpriced, self.guessed)


# ---- small helpers -------------------------------------------------------------

def _num(x):
    """A catalog figure as a number, or None. A boolean is not a price here."""
    if isinstance(x, bool) or x is None:
        return None
    n = js_number(x)
    return n if math.isfinite(n) else None


def _sent_num(x):
    """A count the request sends, as a number, or None. Unlike a catalog
    figure, True counts 1 and False 0, as the JavaScript estimate reads them:
    a request that sends num_samples: false asks for no samples, which is
    outside the catalog's range and so a guess, not the catalog default."""
    if x is None:
        return None
    n = js_number(x)
    return n if math.isfinite(n) else None


def _finite(x):
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return False
    try:
        return math.isfinite(x)
    except OverflowError:
        return False


def _gt(x, y):
    return x is not None and x == x and x > y


def _jmax(*xs):
    """Math.max: NaN when any argument is NaN, -inf with none."""
    out = -math.inf
    for x in xs:
        if x != x:
            return math.nan
        if x > out:
            out = x
    return out


def _jmin(*xs):
    out = math.inf
    for x in xs:
        if x != x:
            return math.nan
        if x < out:
            out = x
    return out


def _ceil(x):
    return float(math.ceil(x)) if math.isfinite(x) else x


def _round(x):
    """Math.round: halves round up, as the editor rounds them."""
    return float(math.floor(x + 0.5)) if math.isfinite(x) else x


def _first(*xs):
    """The first value that is not None (JavaScript's ``??``)."""
    for x in xs:
        if x is not None:
            return x
    return None


def _dict(x):
    return x if isinstance(x, dict) else {}


def _truthy(x):
    """JavaScript truthiness: an empty dict or list is still a value there."""
    if x is None or x is False:
        return False
    if isinstance(x, (int, float)) and not isinstance(x, bool):
        return x == x and x != 0
    if isinstance(x, str):
        return x != ""
    return True


def _key(map_, k):
    """``map_[k]`` as JavaScript reads it: the key written as text, exact case."""
    if k is None:
        return None
    return map_.get(k if isinstance(k, str) else js_string(k))


def _text_len(v):
    """``(v || "").length``: the length of text or a list; None for a value that has none."""
    if not _truthy(v):
        return 0
    return len(v) if isinstance(v, (str, list)) else None


def _opts(fields):
    return _dict((fields or {}).get("modelOpts"))


def _fields(node):
    if node is None:
        return {}
    if isinstance(node, dict):
        return node.get("fields") or {}
    return getattr(node, "fields", None) or {}


def _ntype(node):
    if isinstance(node, dict):
        return node.get("type")
    return getattr(node, "type", None)


def _nid(node):
    if isinstance(node, dict):
        return node.get("id")
    return getattr(node, "id", None)


def _nodes(graph):
    if graph is None:
        return []
    nodes = graph.get("nodes") if isinstance(graph, dict) else getattr(graph, "nodes", None)
    if isinstance(nodes, dict):
        return list(nodes.values())
    return list(nodes or [])


def _links(graph):
    if graph is None:
        return []
    if isinstance(graph, Graph):
        links = graph.valid_links()
    else:
        links = graph.get("links") if isinstance(graph, dict) else getattr(graph, "links", None)
    out = []
    for link in links or []:
        if isinstance(link, dict):
            out.append(link)
            continue
        out.append({"from": {"node": link.from_node, "port": link.from_port},
                    "to": {"node": link.to_node, "port": link.to_port}})
    return out


def _to(link):
    to = link.get("to") or {}
    return to.get("node"), to.get("port")


def _node_by_id(graph, nid):
    if isinstance(graph, dict):
        for n in graph.get("nodes") or []:
            if isinstance(n, dict) and n.get("id") == nid:
                return n
        return None
    nodes = getattr(graph, "nodes", None)
    if isinstance(nodes, dict):
        return nodes.get(nid)
    return None


def _wired_to(graph, nid, rx):
    """Ports of ``nid`` that a link feeds and ``rx`` matches."""
    return [port for (to_node, port) in (_to(l) for l in _links(graph))
            if to_node == nid and port is not None and rx.match(str(port))]


def _source_of(graph, nid, port):
    for link in _links(graph):
        if _to(link) == (nid, port):
            return _node_by_id(graph, (link.get("from") or {}).get("node"))
    return None


# ---- guesses and read tracking ---------------------------------------------------

# Why the node being priced is a guess. _priced_node starts a list for each
# node; the helpers below add a reason whenever they have to fall back. Each
# thread prices one node at a time.
_state = threading.local()


def _guess(why):
    g = getattr(_state, "guesses", None)
    if g is not None and why not in g:
        g.append(why)


def _quietly(fn):
    """Run fn without recording guesses (a probe price, not the node's price)."""
    saved = getattr(_state, "guesses", None)
    _state.guesses = None
    try:
        return fn()
    finally:
        _state.guesses = saved


class _Tracked(dict):
    """A pricing dict that records which fields are read, so unread ones can be found.

    Only item reads count (``p[k]`` and ``p.get(k)``); listing the keys or
    testing ``k in p`` does not.
    """

    __slots__ = ("_read", "_raw")

    def __getitem__(self, key):
        self._read.add(key)
        return dict.__getitem__(self, key)

    def get(self, key, default=None):
        self._read.add(key)
        return dict.get(self, key, default)


def _track(pricing, read):
    if not isinstance(pricing, dict):
        return pricing
    t = _Tracked(pricing)
    t._read = read
    t._raw = pricing
    return t


def untracked(pricing):
    """Capability probes look at fields without pricing them, so they get the plain dict."""
    return pricing._raw if isinstance(pricing, _Tracked) else pricing


# ---- tiers and durations -----------------------------------------------------------

_ARRAY_INDEX_RE = re.compile(r"0|[1-9][0-9]{0,9}")


def _js_keys(d):
    """The keys of ``d`` in the order JavaScript lists an object's keys: whole
    numbers written plainly ("0", "10"; not "07", "-1" or "1.5") first, from
    the smallest, then the others as written. A catalog parsed in JavaScript
    comes out in that order, so where the estimate takes a first key or keeps
    the first of equal entries, both libraries pick the same one."""
    whole, rest = [], []
    for k in d:
        s = k if isinstance(k, str) else js_string(k)
        if _ARRAY_INDEX_RE.fullmatch(s) and int(s) < 2 ** 32 - 1:
            whole.append((int(s), k))
        else:
            rest.append(k)
    whole.sort(key=lambda x: x[0])
    return [k for _n, k in whole] + rest


def _tier_entry(map_, tier):
    """The entry of a tier map for ``tier``: the exact key, else the same key in another case."""
    if tier is None or tier == "":
        return None
    key = tier if isinstance(tier, str) else js_string(tier)
    if key in map_:
        return map_[key]
    lower = key.lower()
    for k in map_:
        if str(k).lower() == lower:
            return map_[k]
    return None


def _no_price_for(want):
    if want is not None and want != "":
        return 'the catalog lists no price for "%s"' % js_string(want)
    return "the catalog price depends on a tier the run does not choose"


def pick_by_res(map_, req_res=None, def_res=None):
    """The price for the tier the run requests (``req_res``; ``def_res`` only when
    it requests none). A tier the map does not list is not priced from another
    tier: the dearest entry is used and the node becomes a guess. A map with one
    price for every tier needs no tier."""
    if not isinstance(map_, dict):
        return None
    want = req_res if (req_res is not None and req_res != "") else def_res
    hit = _num(_tier_entry(map_, want))
    if hit is not None:
        return hit
    vals = [v for v in (_num(x) for x in map_.values()) if v is not None]
    if not vals:
        return None
    top = max(vals)
    if any(v != top for v in vals):
        _guess(_no_price_for(want))
    return top


def pick_obj_by_res(map_, req_res=None, def_res=None):
    if not isinstance(map_, dict):
        return None
    want = req_res if (req_res is not None and req_res != "") else def_res
    hit = _tier_entry(map_, want)
    if isinstance(hit, dict):
        return hit
    objs = [map_[k] for k in _js_keys(map_) if isinstance(map_[k], dict)]
    if not objs:
        return None
    if len(objs) > 1:
        _guess(_no_price_for(want))

    # The table with the dearest entry stands in for the one the catalog does not
    # name; of equally dear tables, the first in JavaScript's key order.
    def dearest(o):
        return _jmax(*[v for v in (_num(x) for x in o.values()) if v is not None])

    best = objs[0]
    for o in objs[1:]:
        if dearest(o) > dearest(best):
            best = o
    return best


def pick_dur(pricing, raw, fields):
    p = pricing or {}
    raw = raw or {}
    f = js_parse_float((fields or {}).get("duration"))
    if math.isfinite(f) and f > 0:
        return f
    d = _num(_first(p.get("default_duration"), p.get("default_duration_seconds")))
    if d is None:
        d = _num(raw.get("defaultDuration"))
    if d is not None and d > 0:
        return d
    per = p.get("per_duration")
    if isinstance(per, dict) and per:
        k = str(_js_keys(per)[0])
        if k and math.isfinite(js_number(k)):
            return js_number(k)
    supported = p.get("supported_durations")
    if isinstance(supported, list) and supported:
        return 0.0 if supported[0] is None else js_number(supported[0])
    if p.get("fixed_duration_seconds") is not None:
        return _num(p.get("fixed_duration_seconds")) or 5
    return 5


# Catalog billing is model-specific: a per-second rate alone does not imply
# started-second billing. Recognize quantity contracts, never vendor families or
# reference-input notes. Unknown contracts retain a fractional, inexact forecast.
WHOLE_SECOND_BILLING = frozenset([
    "duration rounded up to whole seconds, then clamped to the minimum and maximum billable duration",
    "verified source-video duration, rounded up to whole seconds",
    "verified source-video duration, rounded up to whole seconds and clamped to the minimum and maximum billable duration",
    "verified source-video duration, rounded up to whole seconds; longer videos are trimmed to 10 minutes",
    "per generated second (source length rounded up to whole seconds), multiplied by num_samples",
])
FRAME_LIMIT_BILLING = ("rate × ceil(min(measured source seconds, (frame limit − 2) / fps)); "
                       "60 fps doubles the rate; turbo has no surcharge")


def _billing_rule(p):
    return js_trim(js_string(p.get("billing") or "")).lower()


def _clamp_seconds(seconds, lo, hi):
    lo_n, hi_n = _num(lo), _num(hi)
    return _jmin(seconds if hi_n is None else hi_n, _jmax(seconds if lo_n is None else lo_n, seconds))


def per_second_quantity(pricing, seconds):
    p = pricing or {}
    if p.get("unit") == "per_verified_source_second_plus_image" or _billing_rule(p) in WHOLE_SECOND_BILLING:
        return _clamp_seconds(_ceil(seconds), p.get("minimum_billable_duration"),
                              p.get("maximum_billable_duration"))
    # Whatever the billing wording, a request shorter than the catalog's minimum
    # billable (or shortest accepted) duration is priced at that minimum. Only
    # the known contracts above round up or cap; elsewhere a longer request is
    # priced as requested.
    floors = []
    for k in ("minimum_billable_duration", "minimum_billable_seconds", "minimum_duration",
              "minimum_request_duration", "minimum_duration_seconds"):
        v = _num(p.get(k))
        floors.append(0 if v is None else v)
    return _jmax(seconds, _jmax(*floors))


def _frame_limited_billing(pricing, fields, seconds):
    p = pricing or {}
    f = fields or {}
    opts = _opts(f)
    if _billing_rule(p) != FRAME_LIMIT_BILLING:
        return None
    # This FPS is the requested output setting, not an inferred source-frame rate.
    fps = _num(opts.get("fps") if opts.get("fps") is not None else p.get("default_fps"))
    res = _first(opts.get("target_resolution"), opts.get("resolution"), f.get("resolution"))
    frames = pick_by_res(p.get("frame_limits_by_resolution"), res, p.get("default_resolution"))
    if not _gt(fps, 0) or not _gt(frames, 2):
        return None
    supported = p.get("supported_fps")
    if isinstance(supported, list) and not any(_num(x) == fps for x in supported):
        return None
    multiplier = _num(p.get("high_fps_multiplier")) if fps == 60 else 1
    if not _gt(multiplier, 0):
        return None
    return {"seconds": _ceil(_jmin(seconds, (frames - 2) / fps)), "multiplier": multiplier,
            "resolution": res}


def video_pricing_has_duration_rate(p):
    if not p:
        return False
    return (p.get("per_second_by_resolution") is not None or p.get("per_second") is not None
            or p.get("output_per_second") is not None or p.get("per_second_by_mode") is not None
            or p.get("per_second_by_mode_and_resolution") is not None
            or p.get("base_price_per_second") is not None or p.get("full_per_second") is not None
            or p.get("draft_per_second") is not None
            or p.get("speed_per_second_by_resolution") is not None
            or p.get("quality_per_second_by_resolution") is not None
            or p.get("full_per_second_by_resolution") is not None
            or p.get("draft_per_second_by_resolution") is not None
            or p.get("full_per_second_by_mode_and_resolution") is not None
            or p.get("draft_per_second_by_mode") is not None or p.get("per_duration") is not None
            or (p.get("base_price") is not None and p.get("per_extra_second") is not None)
            or p.get("base_prices_by_resolution") is not None)


def apply_video_quote_pricing(model_id, pricing):
    q = VIDEO_QUOTE_PER_SECOND.get(model_id)
    p = pricing or {}
    if not q or video_pricing_has_duration_rate(p):
        return p
    out = dict(p)
    out.update(q)
    return out


def video_price_fields(params, fields):
    """A model with no duration param bills its own length. Drop a stale knob."""
    pp = params or {}
    if not fields:
        return fields
    dur = fields.get("duration")
    if dur is None or dur == "" or pp.get("duration") or pp.get("seconds"):
        return fields
    out = dict(fields)
    out["duration"] = ""
    return out


def video_lora_on(fields):
    """A LoRA row counts only once it carries a URL: the runner sends nothing
    for a blank row, so a blank row must not flip the estimate onto the LoRA tier."""
    f = fields or {}
    rows = f.get("loras") if isinstance(f.get("loras"), list) else (
        [{"url": f.get("loraUrl")}] if js_trim(js_string(f.get("loraUrl") or "")) else [])
    return any(js_trim(js_string(_dict(r).get("url") or "")) for r in rows)


def _is_on(val):
    """True, "true", 1, "1", "on" or "yes": a switch value that turns audio on."""
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val == 1
    return isinstance(val, str) and val in _ON


def _is_off(val):
    """False, "false", 0, "0", "off" or "no": the only values that turn a listed switch off."""
    if isinstance(val, bool):
        return not val
    if isinstance(val, (int, float)):
        return val == 0
    return isinstance(val, str) and val in _OFF


def video_audio_on(fields, audio_ctx=None):
    """Untouched switch → catalog default. Explicit off stays silent.

    Only the switch the catalog lists turns audio off: the provider ignores any
    other audio-named key (a reference voice URL, a stray note), and a switch
    set to None or blank text is not a choice either. Both are priced as an
    untouched switch, at the catalog default. The listed switch is off only for
    False, "false", 0, "0", "off" or "no". No switch descriptor (pricing
    fixtures, older catalogs) stays off: the silent tier.
    """
    f = fields or {}
    opts = _opts(f)
    ctx = audio_ctx or {}
    pp = _dict(ctx.get("params"))
    defaults = _dict(ctx.get("defaults"))

    def is_switch(d):
        return isinstance(d, dict) and d.get("type") in ("switch", "boolean")

    explicit = False
    for key, val in opts.items():
        if val is None or (isinstance(val, str) and js_trim(val) == ""):
            continue
        key = str(key)
        if _AUDIO_KEY.search(key) and not _AUDIO_NEG.match(key):
            if _is_on(val):
                return True
            if is_switch(pp.get(key)):
                # Only a plain off value turns the listed switch off. Anything else
                # (a list, a dict, 2, "maybe") goes out as written and the provider
                # may read it as on: priced with audio, as a guess.
                if not _is_off(val):
                    _guess("the catalog does not say how the provider reads the audio switch %s "
                           "set to something other than on or off" % key)
                    return True
                explicit = True
    if explicit:
        return False
    for key, desc in pp.items():
        if not is_switch(desc):
            continue
        key = str(key)
        if not _AUDIO_KEY.search(key) or _AUDIO_NEG.match(key):
            continue
        defv = defaults.get(key) if defaults.get(key) is not None else desc.get("default")
        return _is_on(defv)
    return False


def pricing_advertises_refs(pricing):
    if not pricing:
        return False
    if pricing.get("included_reference_images") is not None or pricing.get("extra_reference_image") is not None:
        return True
    mm = pricing.get("per_second_by_mode") or pricing.get("per_second_by_mode_and_resolution")
    return bool(isinstance(mm, dict) and mm.get("reference_to_video") is not None)


# Source-video billing is distinct from a requested output duration. Never use
# maximum_seconds (an input limit) or the node's legacy five-second default as money.
def _input_video_price_fields(pricing, fields, source, measured_seconds):
    if not pricing or pricing.get("unit") != "input_video_second":
        return fields
    # A source length its own runner does not send (is_unset) is no hint: the
    # source makes its default length.
    src_dur = _fields(source).get("duration") if source is not None else None
    measured = _num(measured_seconds)
    hint = None if is_unset(src_dur) else _num(src_dur)
    seconds = measured if _gt(measured, 0) else (hint if _gt(hint, 0) else None)
    out = dict(fields or {})
    out["inputVideoSeconds"] = seconds
    return out


def _input_video_second_rate(pricing, fields, ctx):
    p = pricing or {}
    f = fields or {}
    c = ctx or {}
    pp = _dict(c.get("params"))
    res = (f.get("resolution") or _opts(f).get("resolution")
           or (_dict(pp.get("resolution")).get("default") if pp.get("resolution") else None)
           or _dict(c.get("defaults")).get("resolution") or p.get("default_resolution"))
    rates = p.get("per_second_by_output_resolution")
    rate = _num(_key(rates, res)) if isinstance(rates, dict) else None
    return rate if rate is not None and rate >= 0 else None


# ---- video ---------------------------------------------------------------------

def video_unit_usd(pricing, fields, ref_wired=0, video_wired=False, node_filter=None, audio_ctx=None,
                   node_type=None, image_inputs=0, end_frame=False):
    """USD for one video request.

    A video run bills a higher tier when reference images are wired or the
    model's audio switch is on. ``ref_wired`` comes from the graph wiring (a
    count of wired refN ports, or a boolean); the audio switch and reference
    mode ride in ``fields["modelOpts"]``. ``audio_ctx`` is ``{"params",
    "defaults", "sp"}`` from the catalog's supported_parameters: an untouched
    switch uses that default instead of assuming audio off. ``node_type`` names
    the request's task; older callers pass ``node_filter`` ("i2v", "v2v", …) or
    ``video_wired`` instead.
    """
    if node_type is None:
        node_type = _FILTER_TYPE.get(node_filter) or ("vedit" if video_wired else None)
    p = pricing or {}
    f = fields or {}
    opts = _opts(f)
    audio_on = video_audio_on(f, audio_ctx)
    if isinstance(ref_wired, bool):
        ref_count = 1 if ref_wired else 0
    elif isinstance(ref_wired, (int, float)):
        ref_count = max(0, int(ref_wired)) if math.isfinite(ref_wired) else 0
    else:
        ref_count = 1 if ref_wired else 0
    ref_on = ref_count > 0 or bool(re.search("reference", js_string(opts.get("mode") or ""), re.I))
    usd = video_base_usd(p, f, audio_on, ref_on, audio_ctx, node_type, end_frame)
    if _finite(usd) and audio_on and p.get("audio_multiplier") is not None:
        m = _num(p.get("audio_multiplier"))
        usd *= 1 if m is None else m
    # MiniMax H3 LoRA: each wired reference image/audio adds
    # pricing.lora.reference_image_or_audio. That matches the x402 quote with no
    # added headroom; a caller that holds a deposit adds its own margin on top.
    if _finite(usd) and ref_count > 0 and video_lora_on(f):
        tier = p.get("lora") if isinstance(p.get("lora"), dict) else None
        per = _num(tier.get("reference_image_or_audio")) if tier else None
        if per is not None:
            usd += per * ref_count
    # "multiplied by high_fps_multiplier unless fps is a number at or below high_fps_threshold"
    if _finite(usd) and p.get("high_fps_threshold") is not None and p.get("high_fps_multiplier") is not None:
        fps = _num(_first(opts.get("fps"), opts.get("frames_per_second")))
        limit = _num(p.get("high_fps_threshold"))
        if not (fps is not None and limit is not None and fps <= limit):
            m = _num(p.get("high_fps_multiplier"))
            usd *= 1 if m is None else m
    if _finite(usd):
        usd += _video_fees_usd(p, ref_count, image_inputs, ref_on)
    return _video_minimum_usd(p, f, usd)


def _video_fees_usd(p, ref_count, image_inputs, ref_on):
    """Charges on top of the seconds: a fee per request (CopyCat), per input image
    sent (Grok Imagine), per wired reference image (HeyGen), and per reference
    beyond the ones the price includes (MiniMax H3)."""
    fees = _num(p.get("fixed_per_request")) or 0
    ref_mode = p.get("reference_mode") if ref_on else None
    if ref_mode is not None and isinstance(p.get("reference_mode"), dict) and ref_count > 0:
        fees += (_num(ref_mode.get("per_reference_image")) or 0) * ref_count
    if p.get("image_input_fee") is not None:
        fees += (_num(p.get("image_input_fee")) or 0) * (image_inputs + ref_count)
    if ref_count > 0:
        if p.get("reference_image_price") is not None:
            fees += (_num(p.get("reference_image_price")) or 0) * ref_count
        if p.get("extra_reference_image") is not None:
            included = _num(p.get("included_reference_images"))
            fees += (_num(p.get("extra_reference_image")) or 0) * max(0, ref_count - (included or 0))
    return fees


def _video_minimum_usd(p, f, usd):
    """The catalog's minimum charge holds on every pricing shape."""
    if not _finite(usd):
        return usd
    by_res = p.get("minimum_price_by_resolution")
    res_floor = pick_by_res(by_res, f.get("resolution"), p.get("default_resolution")) if isinstance(by_res, dict) else None
    minimum = _num(p.get("minimum"))
    minimum_price = _num(p.get("minimum_price"))
    return _jmax(usd, minimum or 0, minimum_price or 0, res_floor or 0)


def _task_entry(map_, task):
    """A table's entry for a task, keyed "text_to_video" or "text-to-video"."""
    v = map_.get(task)
    return v if v is not None else map_.get(task.replace("_", "-"))


def _video_task(node_type, ref_on):
    """The task a video request asks for, in the words catalogs key their rates by."""
    if node_type == "vedit":
        return "video_edit"
    if node_type == "lipsync":
        return "lipsync"
    if node_type == "ivideo":
        return "image_to_video"
    return "reference_to_video" if ref_on else "text_to_video"


# Billing text by request mode (Wan 2.7, HappyHorse). "generated output seconds"
# is what the per-second rate prices; "5 reference seconds plus generated output
# seconds" bills five seconds more at that rate. A request with reference images
# is billed as reference-to-video (the with-video entry only when it sends a
# video). Other wording, a mode the table does not mention, or modes that
# disagree are a guess; the dearest reading is priced.
_MODE_BILLING_RE = re.compile(r"(?:([0-9]+(?:\.[0-9]+)?) reference seconds plus )?generated output seconds")


def _mode_billing_seconds(p, node_type, ref_on):
    table = p.get("mode_billing")
    if not table or not isinstance(table, dict):
        return 0
    task = _video_task(node_type, ref_on)
    sends_video = node_type in ("vedit", "lipsync")
    keys = []
    for k in table:
        name = str(k).lower().replace("-", "_")
        if not name.startswith("reference_to_video"):
            ok = name == task
        else:
            ok = ref_on and (sends_video or not re.search(r"video\Z", name[len("reference_to_video"):]))
        if ok:
            keys.append(k)
    if not keys:
        _guess("the catalog's mode_billing does not say how a %s request is billed" % task.replace("_", " "))
        return 0
    extras = []
    for k in keys:
        m = _MODE_BILLING_RE.fullmatch(js_trim(js_string(table[k])).lower())
        if m:
            extras.append(float(m.group(1)) if m.group(1) else 0)
        else:
            _guess('the catalog bills a %s request as "%s"' % (str(k).replace("_", " "), js_string(table[k])))
    if len(set(extras)) > 1:
        _guess("the catalog bills the request's possible modes differently")
    return max(extras) if extras else 0


# Whether a catalog price field can apply to this video request. A field for an
# input the run does not send (a source or reference video, reference images,
# a LoRA), a task it does not ask for, or an audio tier it does not select
# cannot change its price; every other field can.
def _video_field_applies(key, req):
    k = key.lower()
    sends_video = req.get("node_type") in ("vedit", "lipsync")
    # A transition request (PixVerse C1) is billed its transition rates, not the other per-second tables.
    if req.get("transition") and "per_second" in k and "transition" not in k:
        return False
    # A field applies only if every condition its name states holds.
    rules = (
        (r"source_video|input_video|video_input|reference_video|video_reference", sends_video),
        (r"without_audio", not req.get("audio_on")),
        (r"(?:^|_)with_audio|audio_(?:surcharge|addons|fee|multiplier)", req.get("audio_on")),
        (r"first_last_frame", bool(req.get("end_frame"))),
        (r"reference|(?:^|_)refs?(?:_|\Z)", req.get("ref_on")),
        (r"^text_mode\Z|text_to_video", req.get("task") == "text_to_video"),
        (r"^image_mode\Z|image_to_video", req.get("task") == "image_to_video"),
        (r"lora", req.get("lora_on")),
        (r"edit|extend|motion_control|upscale|lipsync|dubbing", sends_video),
        # PixVerse C1 bills start + end frame requests as transitions.
        (r"transition", sends_video or bool(req.get("end_frame"))),
        # A request mode with its own table (Grok Imagine 1.5 text_mode) is not billed the top-level rates.
        (r"^per_second", not req.get("own_mode_table")),
    )
    return all(ok or not re.search(rx, k) for rx, ok in rules)


_TIER_ALIASES = {"std": "standard"}
_TASK_WORD_RE = re.compile(r"(?:^|_)(?:text_to_video|image_to_video|reference_to_video|reference|video_edit"
                           r"|with_audio|without_audio)(?=_|\Z)")
_NAMED_RATE_RE = re.compile(r"(.+?)_per_second(?:_by_resolution)?")
_LIMIT_WORD_RE = re.compile(r"(?:^|_)(?:min|minimum|max|maximum)(?:_|\Z)")


def _tiered_rate(p, f, req, pick_rate):
    """Rate tables split by quality tier and by task: <tier>_per_second_by_resolution,
    <tier>_<task>_per_second, rates_per_second.<tier>. The run uses the table for
    its task and the tier its request selects: modelOpts first, else the catalog's
    defaults (a select's value, or a switch named after the tier). When the
    request does not single out one table, the dearest is a guess."""
    named = []
    for k in list(p.keys()):
        m = _NAMED_RATE_RE.fullmatch(str(k))
        if m and not _LIMIT_WORD_RE.search(m.group(1)):
            named.append((m.group(1), (lambda k=k: p[k])))
    nested = p.get("rates_per_second")
    if isinstance(nested, dict):
        for k in list(nested.keys()):
            named.append((str(k), (lambda k=k: nested[k])))
    tables = [t for t in named if _video_field_applies(t[0], req)]
    if not tables:
        return None
    for _name, table in named:
        table()   # read: the request decided about each table

    def tier_of(name):
        word = _TASK_WORD_RE.sub("", name).strip("_")
        return _TIER_ALIASES.get(word, word)

    tiers = list(dict.fromkeys(tier_of(n) for n, _t in tables))
    chosen = tiers[0] if len(tiers) == 1 else None
    sp = _dict(req.get("sp"))
    params = _dict(sp.get("parameters"))
    sources = [_opts(f), {}]
    for k, d in params.items():
        if isinstance(d, dict) and d.get("default") is not None:
            sources[1][k] = d["default"]
    sources[1].update(_dict(sp.get("defaults")))
    sources[1]["default_mode"] = p.get("default_mode")
    sources[1]["default_variant"] = p.get("default_variant")
    for src in sources:
        if chosen:
            break
        hits = []
        for k, v in src.items():
            k = str(k)
            if isinstance(v, str):
                t = _TIER_ALIASES.get(v.lower(), v.lower())
                if t in tiers and t not in hits:
                    hits.append(t)
            if isinstance(v, bool) and k.lower() in tiers:
                t = k.lower() if v else (next(x for x in tiers if x != k.lower()) if len(tiers) == 2 else None)
                if t is not None and t not in hits:
                    hits.append(t)
        if len(hits) == 1:
            chosen = hits[0]
    picked = [t for t in tables if tier_of(t[0]) == chosen] if chosen else tables
    if len(picked) != 1:
        _guess("the catalog has several rate tables and the request does not pick one")
    rates = []
    for _name, table in picked:
        tbl = table()
        r = pick_rate(tbl) if isinstance(tbl, dict) else _num(tbl)
        if r is not None:
            rates.append(r)
    return max(rates) if rates else None


def _by_duration(table, dur):
    """A per-clip price for the requested duration; the dearest clip is a guess."""
    if not isinstance(table, dict):
        return _num(table)
    dk = js_string(_round(dur))
    v = _num(table.get(dk))
    if v is None:
        v = _num(table.get(js_string(dur)))
    return v if v is not None else pick_by_res(table, dk)


def video_base_usd(pricing, fields, audio_on, ref_on, audio_ctx=None, node_type=None, end_frame=False):
    p = pricing or {}
    raw = p.get("raw") if isinstance(p.get("raw"), dict) else {}
    f = fields or {}
    res = f.get("resolution")
    def_res = p.get("default_resolution")
    if def_res is None:
        def_res = raw.get("defaultResolution")
    if p.get("unit") == "input_video_second":
        seconds = _num(f.get("inputVideoSeconds"))
        rate = _input_video_second_rate(p, f, audio_ctx)
        mx = _num(p.get("maximum_seconds"))
        ok = _gt(seconds, 0) and (mx is None or seconds <= mx) and rate is not None
        return seconds * rate if ok else None
    dur = pick_dur(p, raw, f)
    frame_bill = _frame_limited_billing(p, f, dur)
    # A minimum only the pricing block gives (MiniMax H3 bills at least 5 s
    # without a LoRA) holds on every per-second path below; the LoRA path keeps
    # the LoRA block's own minimum, so it is not folded into per_second_quantity.
    if frame_bill:
        bill_dur = frame_bill["seconds"] * frame_bill["multiplier"]
    else:
        min_d = _num(p.get("min_duration"))
        bill_dur = per_second_quantity(p, _jmax(dur, 0 if min_d is None else min_d))
    # CopyCat Podcast: B-roll adds billable seconds.
    if p.get("b_roll_extra_seconds") is not None:
        sp = _dict((audio_ctx or {}).get("sp"))
        opts = _opts(f)
        b_roll = _first(opts.get("b_roll"), _dict(sp.get("defaults")).get("b_roll"),
                        _dict(_dict(sp.get("parameters")).get("b_roll")).get("default"))
        if b_roll is True or b_roll == "true":
            bill_dur += _num(p.get("b_roll_extra_seconds")) or 0
    # Wan 2.7: a reference request also bills reference seconds.
    bill_dur += _mode_billing_seconds(p, node_type, ref_on)
    tier_res = frame_bill["resolution"] if frame_bill else res

    def rp(m):
        return pick_by_res(m, tier_res, def_res)

    req = {"node_type": node_type, "ref_on": ref_on, "audio_on": audio_on, "lora_on": video_lora_on(f),
           "task": _video_task(node_type, ref_on), "sp": (audio_ctx or {}).get("sp")}

    # FLUX.3 nested quality × mode × resolution (a catalog shape the editor
    # chip prices this way).
    if p.get("full_per_second_by_mode_and_resolution") or p.get("draft_per_second_by_mode"):
        v = _flux3_rate(p, f, node_type, rp)
        if v is not None:
            return v * dur

    # PixVerse C1 bills a start + end frame request as a transition: the base
    # rate × the resolution's multiplier × seconds, plus a flat fee with audio on.
    if end_frame and node_type == "ivideo" and p.get("transition_base_price_per_second") is not None:
        base = _num(p.get("transition_base_price_per_second"))
        tm = p.get("transition_resolution_multipliers")
        mult = rp(p.get("transition_resolution_multipliers")) if isinstance(tm, dict) else 1
        if base is not None and mult is not None:
            fee = (_num(p.get("transition_audio_fee_per_video")) or 0) if audio_on else 0
            return base * mult * bill_dur + fee
    v = rp(p.get("per_requested_second"))
    if v is not None:
        return _jmax(v * bill_dur, _num(p.get("minimum")) or 0)
    if p.get("per_megapixel") is not None and _truthy(p.get("megapixels_by_resolution")):
        opts = _opts(f)
        mp = rp(p.get("megapixels_by_resolution"))
        fps = _first(opts.get("frames_per_second"), opts.get("fps"))
        if fps is None:
            fps = p.get("default_frames_per_second")
        fps = _num(fps) or 24
        # LTX generates the terminal frame as well as duration × FPS frames.
        frames = _round(dur * fps) + 1
        premium = (opts.get("mode") == "hdr" or video_lora_on(f)
                   or any(js_trim(js_string(opts.get("lora_url_%d" % i) or "")) for i in (1, 2, 3)))
        rate = _num(p.get("hdr_or_lora_per_megapixel") if premium else p.get("per_megapixel"))
        if mp is not None and rate is not None:
            return rate * _ceil(frames * mp)
        return None
    # Rates listed per request mode (Grok Imagine 1.5: text_mode, reference_mode);
    # the top-level rates then describe the remaining mode.
    mode_key = {"text_to_video": "text_mode", "image_to_video": "image_mode",
                "reference_to_video": "reference_mode"}.get(req["task"])
    mode_table = p.get(mode_key) if mode_key else None
    if isinstance(mode_table, dict) and mode_table.get("per_second") is not None:
        ps = mode_table["per_second"]
        v = rp(ps) if isinstance(ps, dict) else _num(ps)
        if v is not None:
            return v * bill_dur
    # Rates by task and resolution: the request's own task table wins over a
    # plain per-resolution table (Wan 3.0 lists both, keyed "text-to-video").
    mode_tables = untracked(p).get("per_second_by_mode_and_resolution")
    own_task = _task_entry(mode_tables, req["task"]) if isinstance(mode_tables, dict) else None
    if isinstance(own_task, dict):
        # read: the task's own table supersedes the plain one
        p.get("per_second_by_mode_and_resolution")
        p.get("per_second_by_resolution")
        v = rp(own_task)
        if v is not None:
            return v * bill_dur
    v = rp(p.get("per_second_by_resolution"))
    if v is not None:
        return v * bill_dur
    v = rp(p.get("standard_prices_per_second"))
    if v is not None:
        return v * bill_dur
    mm = p.get("per_second_by_mode")
    if mm and isinstance(mm, dict):
        v = None
        if ref_on:
            v = _first(_num(mm.get("reference_to_video_image")), _num(mm.get("reference_to_video_video")))
        # An edit that also sends references is still an edit: never below its own rate (Kling O1).
        own = _num(mm.get(req["task"]))
        if v is not None and own is not None and node_type in ("vedit", "lipsync"):
            v = max(v, own)
        if v is None:
            v = _first(own, _num(mm.get("text_to_video")))
            if v is None:
                v = pick_by_res(mm)
        if v is not None:
            return v * bill_dur

    # A rate named for the other task (Veo 3.1: image_to_video_* beside
    # text_to_video_per_second) is not this request's rate.
    def other_task(k):
        if node_type == "tvideo" and k.startswith("image_to_video") and p.get("text_to_video_per_second") is not None:
            return True
        return (node_type == "ivideo" and k.startswith("text_to_video")
                and any(re.match(r"image_to_video_.*per_second", str(x)) for x in p.keys()))

    if audio_on:
        for k in ("text_image_with_audio_per_second", "image_to_video_with_audio_per_second",
                  "text_to_video_with_audio_per_second", "per_second_with_audio"):
            if other_task(k):
                continue
            if p.get(k) is not None:
                x = p.get(k)
                v = rp(x) if isinstance(x, dict) else _num(x)
                if v is not None:
                    return v * bill_dur
    for k in ("text_to_video_per_second", "text_image_without_audio_per_second",
              "image_to_video_without_audio_per_second", "per_second_without_audio"):
        # An image-to-video request is billed its own rate when the catalog lists one (the tiered rates below).
        if k == "text_to_video_per_second" and node_type == "ivideo" and p.get("image_to_video_per_second") is not None:
            continue
        if other_task(k):
            continue
        if p.get(k) is not None:
            x = p.get(k)
            v = rp(x) if isinstance(x, dict) else _num(x)
            if v is not None:
                return v * bill_dur
    if p.get("base_price_per_second") is not None:
        m = 1
        if p.get("resolution_multipliers"):
            m = rp(p.get("resolution_multipliers"))
            m = 1 if m is None else m
        v = _num(p.get("base_price_per_second"))
        if v is not None:
            return v * bill_dur * m
    if p.get("per_second") is not None:
        ps = p.get("per_second")
        v = rp(ps) if isinstance(ps, dict) else _num(ps)
        # Grok Imagine lists a dearer high-resolution rate without naming the
        # resolutions it covers: only the lowest listed resolution is surely standard.
        high = _num(p.get("high_resolution_per_second"))
        if v is not None and high is not None:
            ro = _dict(_dict(_dict(req["sp"]).get("parameters")).get("resolution"))
            listed = ro.get("options") if isinstance(ro.get("options"), list) else []
            listed = [js_string(o["value"] if isinstance(o, dict) and o.get("value") is not None else o)
                      for o in listed]
            if not (len(listed) > 1 and res is not None and js_string(res) == listed[0]):
                if high > v:
                    _guess("the catalog does not say which resolutions bill the high-resolution rate")
                v = max(v, high)
        if v is not None:
            return v * bill_dur
    # Clip prices by duration key ("5s"), else the per-second rate.
    pbd = p.get("prices_by_duration")
    if isinstance(pbd, dict):
        dk = js_string(_round(dur))
        v = _first(_num(pbd.get(dk + "s")), _num(pbd.get(dk)))
        rate = _num(p.get("price_per_second"))   # the same tariff per second; the dearer reading wins
        if v is not None:
            return _jmax(v, rate * bill_dur if rate is not None else 0)
    if p.get("per_duration"):
        # Hailuo 2.3: image-to-video has its own clip prices.
        i2v = p.get("image_to_video_per_duration") if node_type == "ivideo" else None
        table = i2v if isinstance(i2v, dict) else p.get("per_duration")
        if isinstance(table, dict):
            dk = js_string(_round(dur))
            v = _first(_num(table.get(dk)), _num(table.get(js_string(dur))))
            if v is None:
                v = pick_by_res(table)
            if v is not None:
                return v
    if p.get("without_audio") is not None or p.get("with_audio") is not None:
        # Read the other tier only when the selected one is missing.
        first, second = ("with_audio", "without_audio") if audio_on else ("without_audio", "with_audio")
        own = p.get(first)
        if own is None:
            own = p.get(second)
        # Per-clip prices by resolution, then by duration (Wan 2.6 reference Flash).
        if isinstance(own, dict):
            inner = pick_obj_by_res(own, res, def_res)
            v = _by_duration(inner, dur) if inner else None
        else:
            v = _num(own)
        if v is not None:
            return v
    pdr = p.get("per_duration_by_resolution")
    if isinstance(pdr, dict):
        # Per-clip prices by duration, then by resolution.
        dk = js_string(_round(dur))
        if isinstance(pdr.get(dk), dict):
            inner = pdr[dk]
        else:
            _guess("the catalog lists no %s-second price" % dk)
            inner = pick_obj_by_res(pdr)
        v = rp(inner) if inner else None
        if v is not None:
            return v
    if p.get("base_prices_by_resolution"):
        dk = js_string(_round(dur))
        overrides = p.get("duration_overrides")
        if overrides and isinstance(overrides, dict) and overrides.get(dk):
            v = rp(overrides[dk])
            if v is not None:
                return v
        base = rp(p.get("base_prices_by_resolution"))
        mult = 1
        if p.get("duration_multiplier") is not None:
            # The multiplier prices the longer clip only (the editor chip's rule).
            base_d = _num(p.get("base_duration")) or 5
            m = _num(p.get("duration_multiplier"))
            mult = (1 if m is None else m) if dur > base_d else 1
        elif p.get("duration_multipliers"):
            dm = p.get("duration_multipliers")
            mult = _num(dm.get(dk)) if isinstance(dm, dict) else None
            if mult is None:
                mult = pick_by_res(dm)
            if mult is None:
                mult = 1
        if base is not None:
            return base * mult
    v = rp(p.get("per_resolution"))
    if v is not None:
        return v
    if p.get("base_price") is not None and p.get("per_extra_second") is not None:
        bd = _num(p.get("base_duration")) or 0
        return (_num(p.get("base_price")) or 0) + _jmax(0, bill_dur - bd) * (_num(p.get("per_extra_second")) or 0)
    if p.get("per_video") is not None:
        v = _num(p.get("per_video"))
        if v is not None:
            return v
    if p.get("per_target_megapixel_second") is not None:
        mp = _num(p.get("default_target_megapixels")) or 1
        v = (_num(p.get("per_target_megapixel_second")) or 0) * mp * bill_dur
        return _jmax(v, _num(p.get("minimum_price")) or 0)
    if p.get("per_frame_unit") is not None:
        fpu = _num(p.get("frames_per_unit")) or 1
        return (dur * EST["videoFps"] / fpu) * (_num(p.get("per_frame_unit")) or 0)
    if p.get("base_price") is not None:
        v = _num(p.get("base_price"))
        # Hunyuan Video: pro mode multiplies the price.
        pro = None
        if p.get("pro_multiplier") is not None:
            for o in (_opts(f), _dict(_dict(req["sp"]).get("defaults"))):
                x = _first(o.get("pro_mode"), o.get("pro"))
                if x is not None:
                    pro = x
                    break
        if v is not None and (pro is True or pro == "true"):
            m = _num(p.get("pro_multiplier"))
            v *= 1 if m is None else m
        if v is not None:
            return v
    if raw:
        v = _raw_usd(raw, f, res, def_res, dur, bill_dur, audio_on, ref_on)
        if v is not None:
            return v
    # MiniMax H3 with a LoRA URL. Without one, fall through: non-LoRA H3 is
    # priced by its output_per_second rule below and every other shape keeps
    # its existing handler. A LoRA URL switches to lora.text_or_image_per_second
    # by resolution, or lora.reference_per_second once refs are wired. The
    # per-ref surcharge is added in video_unit_usd.
    if p.get("output_per_second") is not None and isinstance(p.get("lora"), dict) and video_lora_on(f):
        lora = p.get("lora")
        tbl = lora.get("reference_per_second") if (ref_on and lora.get("reference_per_second")) else lora.get("text_or_image_per_second")
        v = rp(tbl) if isinstance(tbl, dict) else _num(tbl)
        if v is not None:
            return v * per_second_quantity(lora if lora.get("billing") else p,
                                           _clamp_seconds(dur, lora.get("min_duration"), lora.get("max_duration")))
    # Rates by task and resolution (Gemini Omni, HeyGen): the table for this
    # request's task, at the requested resolution.
    modes = p.get("per_second_by_mode_and_resolution")
    if isinstance(modes, dict):
        own = _task_entry(modes, req["task"])
        if isinstance(own, dict):
            v = rp(own)
            if v is not None:
                return v * bill_dur
        _guess("the catalog lists no %s rate" % req["task"].replace("_", " "))
        found = [x for x in (rp(m) for m in modes.values() if isinstance(m, dict)) if x is not None]
        if found:
            return max(found) * bill_dur
    pvm = p.get("per_video_by_mode")
    if isinstance(pvm, dict):
        v = _num(pvm.get(req["task"]))
        if v is None and node_type == "vedit":
            v = _num(pvm.get("video_to_video"))   # the editor's name for the edit mode
        if v is not None:
            return v
        v = pick_by_res(pvm)
        if v is not None:
            return v
    # Audio and silent rates by resolution (Wan 2.6 Flash): the audio switch picks one.
    audio_table = p.get("with_audio_per_second_by_resolution") if audio_on else p.get("without_audio_per_second_by_resolution")
    if isinstance(audio_table, dict):
        v = rp(audio_table)
        if v is not None:
            return v * bill_dur
    v = _num(p.get("price_per_second"))
    if v is not None:
        return v * bill_dur
    # MiniMax H3 without a LoRA: one output rate; wired references are priced in video_unit_usd.
    v = _num(p.get("output_per_second"))
    if v is not None:
        return v * bill_dur
    v = _tiered_rate(p, f, req, rp)
    if v is not None:
        return v * bill_dur
    return generic_scan_usd(p, bill_dur, tier_res)


def _flux3_rate(p, f, node_type, rp):
    """FLUX.3: quality (full, draft, enhance) × mode (standard, extend) × resolution."""
    opts = _opts(f)
    q = str(opts.get("quality") if opts.get("quality") is not None else "full").lower()
    # A video edit, or a mode that names extending, bills the extend rates.
    extend = node_type in ("vedit", "lipsync") or bool(re.search("extend", str(opts.get("mode") or ""), re.I))
    mode_key = "extend" if extend else "standard"
    # read: the quality the request picks decides between these tables
    p.get("draft_per_second_by_mode")
    p.get("enhance_per_second")
    p.get("full_per_second_by_mode_and_resolution")

    def pick_mode(table):
        if not isinstance(table, dict):
            return None
        if table.get(mode_key) is not None:
            return table[mode_key]
        if table.get("standard") is not None:
            return table["standard"]
        keys = _js_keys(table)
        return table[keys[0]] if keys else None

    if q == "draft" and p.get("draft_per_second_by_mode"):
        v = _num(pick_mode(p.get("draft_per_second_by_mode")))
        if v is not None:
            return v
    if q == "enhance" and p.get("enhance_per_second") is not None:
        v = _num(p.get("enhance_per_second"))
        if v is not None:
            return v
    if p.get("full_per_second_by_mode_and_resolution"):
        by_res = pick_mode(p.get("full_per_second_by_mode_and_resolution"))
        v = rp(by_res) if isinstance(by_res, dict) else _num(by_res)
        if v is not None:
            return v
    if p.get("enhance_per_second") is not None:
        return _num(p.get("enhance_per_second"))
    return None


def _raw_usd(raw, f, res, def_res, dur, bill_dur, audio_on, ref_on):
    """Prices in a catalog's raw block (the provider's own table, as NanoGPT lists it)."""
    dk = js_string(_round(dur))

    def clip(inner):
        v = _num(inner.get(dk))
        return v if v is not None else pick_by_res(inner)

    if ref_on:
        if raw.get("referenceToVideoPrices"):
            inner = pick_obj_by_res(raw["referenceToVideoPrices"], res, def_res)
            if inner:
                v = clip(inner)
                if v is not None:
                    return v
        for key in ("textToVideoWithReferenceVideoPricesPerSecond",
                    "standardTextToVideoWithReferenceVideoPricesPerSecond",
                    "turboTextToVideoWithReferenceVideoPricesPerSecond",
                    "standardReferenceVideoPricesPerSecond",
                    "fastReferenceVideoPricesPerSecond"):
            if raw.get(key):
                v = pick_by_res(raw[key], res, def_res)
                if v is not None:
                    return v * bill_dur
    if audio_on:
        if raw.get("withAudioPricesPerSecond"):
            v = pick_by_res(raw["withAudioPricesPerSecond"], res, def_res)
            if v is not None:
                return v * bill_dur
        if raw.get("withAudioPrices"):
            inner = pick_obj_by_res(raw["withAudioPrices"], res, def_res)
            if inner:
                v = clip(inner)
                if v is not None:
                    return v
    for key in ("pricesPerSecond", "textToVideoPricesPerSecond", "withoutAudioPricesPerSecond",
                "standardPricesPerSecond", "standardTextToVideoPricesPerSecond",
                "outputPricesPerSecond", "fastPricesPerSecond"):
        if raw.get(key):
            v = pick_by_res(raw[key], res, def_res)
            if v is not None:
                return v * bill_dur
    for key in ("withoutAudioPrices", "withAudioPrices", "referenceToVideoPrices"):
        if raw.get(key):
            inner = pick_obj_by_res(raw[key], res, def_res)
            if inner:
                v = clip(inner)
                if v is not None:
                    return v
    if raw.get("pricePerMegapixel") is not None and isinstance(raw.get("megapixelsByResolution"), dict) \
            and raw.get("megapixelsByResolution"):
        by = raw["megapixelsByResolution"]
        mp = _first(_num(_key(by, res)), _num(_key(by, def_res)))
        if mp is None:
            mp = pick_by_res(by)
        fps_n = _num(f.get("fps")) or _num(raw.get("defaultFramesPerSecond")) or 24
        # A chosen length makes duration × fps frames plus the terminal one.
        try:
            chosen = float(f.get("duration"))
        except (TypeError, ValueError):
            chosen = None
        if chosen is not None and math.isfinite(chosen) and chosen > 0:
            nf = round(chosen * fps_n) + 1
        else:
            nf = _num(raw.get("defaultNumFrames")) or (dur * fps_n)
        if mp is not None:
            return (_num(raw.get("pricePerMegapixel")) or 0) * mp * nf
    return None


# Last resort so a never-seen pricing shape estimates SOMETHING rather than
# blanking. It is always a guess: the dearest per-second rate scaled by the
# billed seconds, else the dearest flat price, never the cheapest number. It
# cannot bound what an unknown shape bills on top, so it is not an upper bound.
# Where the catalog's only figure is a minimum charge ("Output duration and
# resolution determine pricing"), that minimum is a floor and the guess says
# so. Strict callers get the node unpriced instead. Where a table is keyed by
# resolution, only the requested resolution's entry counts. Numbers that are
# not prices (durations, limits, counts) are skipped.
_NOT_A_PRICE_RE = re.compile(
    r"^(?:default|supported|max|min(?!imum(?:_price)?\Z))|(?:^|_)(?:duration|seconds|frames|fps|steps?|count"
    r"|tokens|bytes|width|height|megapixels|pixels|multipliers?|limits?|threshold|ratio|version|images|videos"
    r"|outputs)(?:_|\Z)", re.I)
_RES_KEY_RE = re.compile(r"(?:[0-9]{3,4}p|[0-9]+(?:\.[0-9]+)?k|[0-9]+x[0-9]+)", re.I)
_PER_SECOND_WORD_RE = re.compile(r"second|persec", re.I)
_MINIMUM_KEY_RE = re.compile(r"minimum(?:_price)?", re.I)


def generic_scan_usd(pricing, dur, res=None):
    _guess("the catalog uses a pricing shape this estimator does not recognise")
    found = {"per_sec": None, "flat": None, "only_minimums": True}

    def note(v, per_second, path):
        key = "per_sec" if per_second else "flat"
        found[key] = max(found[key] or 0, v)
        if not any(_MINIMUM_KEY_RE.fullmatch(k) for k in path):
            found["only_minimums"] = False

    def walk(o, path):
        if o is None or isinstance(o, bool):
            return
        if isinstance(o, (int, float)):
            # Skip anything under a key that names a limit, a duration or a count.
            if 0 < o < 500 and not any(_NOT_A_PRICE_RE.search(k) for k in path):
                note(o, any(_PER_SECOND_WORD_RE.search(k) for k in path), path)
            return
        if isinstance(o, list):
            entries = [(str(i), i) for i in range(len(o))]
        elif isinstance(o, dict):
            entries = [(str(k), k) for k in list(o.keys())]
        else:
            return
        # A resolution-keyed table: only the requested tier, when it is listed.
        has_res = res is not None and any(_RES_KEY_RE.fullmatch(k) for k, _i in entries)
        own = None
        if has_res:
            want = js_string(res).lower()
            own = next((k for k, _i in entries if k.lower() == want), None)
        for k, index in entries:
            if own is None or k == own or not _RES_KEY_RE.fullmatch(k):
                walk(o[index], path + [k])

    walk(pricing, [])
    if found["only_minimums"] and (found["per_sec"] is not None or found["flat"] is not None):
        _guess("the catalog gives only a minimum charge, so the run can cost more")
    if found["per_sec"] is not None:
        return found["per_sec"] * dur
    if found["flat"] is not None:
        return found["flat"]
    return None


# ---- chat and audio ------------------------------------------------------------------

# Long prompts move the whole request to a dearer rate: above
# highContextThresholdTokens input tokens, else above firstContextThresholdTokens.
# Rates past a threshold are quoted per 1k tokens.
_CONTEXT_TIERS = (
    ("highContextThresholdTokens", "inputPer1kTokensAbove200k", "outputPer1kTokensAbove200k"),
    ("firstContextThresholdTokens", "inputPer1kTokensAboveFirstThreshold", "outputPer1kTokensAboveFirstThreshold"),
)


def chat_unit_usd(pricing, in_tokens, out_tokens):
    if not pricing:
        return None
    # Normalized editor rows spell the per-million rates promptUsd1M / completionUsd1M.
    pin = _first(_num(pricing.get("prompt")), _num(pricing.get("promptUsd1M")))
    pout = _first(_num(pricing.get("completion")), _num(pricing.get("completionUsd1M")))
    request = _num(pricing.get("request"))     # $ per call (search models)
    if pin is None and pout is None and request is None:
        return None
    tin = EST["llmInTokens"] if in_tokens is None else in_tokens
    tout = EST["llmOutTokens"] if out_tokens is None else out_tokens
    tiers = [(_num(pricing.get(t)), _num(pricing.get(i)), _num(pricing.get(o))) for t, i, o in _CONTEXT_TIERS]
    tier = next((x for x in tiers if x[0] is not None and tin > x[0] and (x[1] is not None or x[2] is not None)), None)
    if tier:
        if tier[1] is not None:
            pin = tier[1] * 1000
        if tier[2] is not None:
            pout = tier[2] * 1000
    return ((pin or 0) * tin + (pout or 0) * tout) / 1e6 + (request or 0)


def audio_unit_usd(pricing, chars=None, seconds=None):
    p = pricing or {}
    c = EST["ttsChars"] if chars is None else chars
    secs = seconds if (seconds is not None and math.isfinite(seconds)) else EST["audioSeconds"]
    if p.get("per_thousand_chars") is not None:
        cost = (_num(p.get("per_thousand_chars")) or 0) * (c / 1000.0)
        if p.get("per_generation") is not None:
            cost += _num(p.get("per_generation")) or 0
        return max(cost, _num(p.get("minimum")) or 0)
    if p.get("per_prompt_char_block") is not None:
        bs = _num(p.get("prompt_char_block_size")) or 1
        return max(math.ceil(c / bs) * (_num(p.get("per_prompt_char_block")) or 0), _num(p.get("minimum")) or 0)
    if p.get("per_generation") is not None:
        return _num(p.get("per_generation"))
    per_sec = _num(p.get("per_second"))
    if per_sec is not None:
        return _jmax(per_sec * per_second_quantity(p, secs), _num(p.get("minimum")) or 0)
    # per started billing interval (ElevenLabs Music / VEED Clean Audio: $/started minute)
    if p.get("per_billing_interval") is not None:
        iv = _num(p.get("billing_interval_seconds")) or 60
        return max(math.ceil(secs / iv) * (_num(p.get("per_billing_interval")) or 0), _num(p.get("minimum")) or 0)
    if p.get("per_minute") is not None:
        least = _num(p.get("minimum_billable_seconds"))
        return (_num(p.get("per_minute")) or 0) * max(EST["sttMinutes"], (least or 0) / 60.0)
    return None


def audio_billed_seconds(sp, fields, node_type=None, pricing=None):
    """Seconds a per-second audio model is billed for: the node's duration clamped
    to the model's advertised min/max_duration. None → audio_unit_usd's default.

    Only a length the runner sends counts (engine._sends_audio_length): Music
    sends one when the catalog gives min/max_duration, Remix only when it also
    bills per second, and neither sends a blank, zero (is_unset) or
    non-numeric ("30s") one.
    """
    p = sp or {}
    if not isinstance(p, dict) or p.get("min_duration") is None or p.get("max_duration") is None:
        return None
    if node_type != "music":
        if node_type != "remix":
            return None
        # Read through the tracked pricing: the per-second rate decided the length.
        per_second = pricing.get("per_second") if isinstance(pricing, dict) else None
        if not js_number(per_second) > 0:
            return None
    v = (fields or {}).get("duration")
    d = math.nan if is_unset(v) else js_number(v)
    if not math.isfinite(d):
        return None
    # A negative length still goes out; the provider may refuse it or bill its default.
    if d < 0:
        _guess("the run sends a negative length, which the catalog does not price")
    lo = _num(p.get("min_duration"))
    hi = _num(p.get("max_duration"))
    return _jmin(d if hi is None else hi, _jmax(d if lo is None else lo, d))


# The song-count keys the runner drops from a Music or Remix request, read as
# the runner reads them (see engine._SONG_COUNT_RE).
_SONG_COUNT_RE = re.compile(
    r"^(number_of_songs|n|num_songs|song_count|generation_count|generation_count_parameter)\Z", re.I | re.ASCII)
_SONG_COUNT_LOOSE_RE = re.compile(r"generation_count|num_?songs|song_?count", re.I | re.ASCII)


def _is_song_count_key(k):
    return bool(_SONG_COUNT_RE.match(k) or _SONG_COUNT_LOOSE_RE.search(k))


def _sample_count(pricing, model, sent):
    """Models that bill per sample (Mirelo SFX: num_samples, default 2) multiply
    the price by the count the request sends, else the catalog default, within
    the catalog's range. ``sent`` is what the runner sends: a video step's
    modelOpts, a Music/Speech/Remix step's extraJson."""
    p = pricing or {}
    mp = p.get("multiplier_parameter")
    if isinstance(mp, str) and mp:
        param = mp
    else:
        # A catalog may instead describe the count inline: num_samples: {min, max, default}.
        param = "num_samples" if isinstance(p.get("num_samples"), dict) else None
    if not param:
        return 1
    sp = _dict(model.get("supported_parameters"))
    own = p.get(param)
    spec = own if isinstance(own, dict) else (sp.get(param) or _dict(sp.get("parameters")).get(param) or {})
    spec = _dict(spec)
    # Some catalogs give the range beside the parameter's name instead (Mureka: max_generations).
    if sp.get("sample_count_parameter") == param:
        named = {"min": sp.get("min_samples"), "max": sp.get("max_samples")}
    elif sp.get("generation_count_parameter") == param:
        named = {"max": sp.get("max_generations")}
    else:
        named = {}
    dflt = _first(_num(p.get("multiplier_default")), _num(spec.get("default")))
    lo = _first(_num(p.get("multiplier_min")), _num(spec.get("min")), _num(named.get("min")), 1)
    hi = _first(_num(p.get("multiplier_max")), _num(spec.get("max")), _num(named.get("max")))
    n = _sent_num(sent[param]) if (isinstance(sent, dict) and param in sent) else None
    if n is None:
        n = dflt
    if n is None:
        _guess("the catalog bills per %s but names no default" % param)
        n = 1 if hi is None else hi
    # A count outside the catalog's range may be refused or clamped by the provider: price the most it can bill.
    if n < lo or (hi is not None and n > hi):
        _guess("%s %s is outside the catalog's range" % (param, js_string(n)))
        n = hi if hi is not None else max(n, lo)
    return n


# ---- image -------------------------------------------------------------------------

def _image_price(per, size):
    """The price of one image at the size the run sends. A per_image table keyed
    by some other naming ("1k", "auto", "16:9") does not say which entry that
    size bills, so the dearest entry is a guess. One price for every size needs no size."""
    hit = _num(_tier_entry(per, size))
    if hit is None:
        hit = _num(_tier_entry(per, js_string(size).replace("x", "*", 1)))
    return hit if hit is not None else pick_by_res(per, size)


_VARIANT_INFO_RE = re.compile(r"(?:legacy_model_id|unit|currency|note|billing|description)")
# White space as JavaScript's \s reads it, for text a graph sets. Python's \s
# also matches \x1c-\x1f and \x85 and misses \ufeff, so the same setting would
# be priced in one library and a guess in the other.
_WS = "[%s]" % re.escape(_JS_SPACE)
_SIZE_RE = re.compile(r"([0-9]+){0}*[x*]{0}*([0-9]+)".format(_WS), re.I)


def _image_variant_selected(v, opts):
    """A nested pricing table for a variant of the model, which a request selects
    through modelOpts: by the selector the table carries (FLUX 3.1 "fast" holds
    flux31_speed: "fast"), or, for a table of options, by naming one of them.
    None when the field is not such a table."""
    if not isinstance(v, dict):
        return None
    o = _dict(opts)

    def same(a, b):
        return a is not None and js_string(a).lower() == js_string(b).lower()

    selectors = [(k, x) for k, x in v.items() if isinstance(x, str) and not _VARIANT_INFO_RE.fullmatch(str(k))]
    if selectors:
        return any(same(o.get(k), x) for k, x in selectors)
    names = list(v.keys())
    options = (len(names) > 0 and all(isinstance(x, dict) for x in v.values())
               and not any(_PRICE_WORD_RE.search(str(k)) for k in names))
    if not options:
        return None
    named = [x for x in o.values() if isinstance(x, str)]
    return any(same(x, name) for name in names for x in named)


def _megapixel_rate(p, per):
    """A per-megapixel rate that the per_image table is built from (MOSS: every
    WxH entry is the rate × its megapixels). It then prices the sizes the table
    does not list, and a listed size is priced from the table. A rate the table
    does not follow is something else, and stays unread (a guess)."""
    raw = untracked(p)
    rate = _num(raw.get("per_megapixel"))
    if rate is None or not rate > 0:
        return None
    pixels = _num(raw.get("megapixel_pixels")) or 1e6
    sized = []
    for k, x in per.items():
        m = _SIZE_RE.fullmatch(str(k))
        xv = _num(x)
        if m and xv is not None:
            sized.append((js_number(m.group(1)) * js_number(m.group(2)), xv))
    if not sized or not all(abs(xv - rate * px / pixels) <= max(1e-6, xv * 0.005) for px, xv in sized):
        return None
    return {"rate": _num(p.get("per_megapixel")), "pixels": _num(p.get("megapixel_pixels")) or 1e6}


def image_usd(pricing, size, count, refs=0, opts=None):
    """USD for one image request. ``count`` = images it returns; ``refs`` =
    reference images it sends (an edit's sources). A with-references price and a
    fee per reference beyond the included ones apply per output image."""
    p = pricing or {}
    opts = _dict(opts)
    per = p.get("per_image") if isinstance(p.get("per_image"), dict) else {}
    # Ideogram: a rendering_speed in modelOpts picks its own table; unset, per_image applies.
    speeds = p.get("by_rendering_speed")
    if isinstance(speeds, dict) and opts.get("rendering_speed") is not None:
        table = _tier_entry(speeds, js_string(opts["rendering_speed"]))
        if isinstance(table, dict):
            per = table
        else:
            _guess('the catalog lists no "%s" rendering speed' % js_string(opts["rendering_speed"]))
    # A variant modelOpts selects (FLUX 3.1 "fast", Recraft "pro") bills its own per_image table.
    allp = untracked(p)
    variants = [k for k in allp.keys() if k != "by_rendering_speed" and _image_variant_selected(allp[k], opts)]
    if len(variants) > 1:
        _guess("modelOpts selects more than one priced variant")
    elif len(variants) == 1:
        if isinstance(_dict(allp[variants[0]]).get("per_image"), dict):
            per = p[variants[0]]["per_image"]
        else:
            _guess('the catalog does not price the "%s" variant per image' % variants[0])
    # MOSS lists common sizes and bills any other size at its per-megapixel rate.
    mp = _megapixel_rate(p, per)
    wh = _SIZE_RE.fullmatch(js_string(size))
    if (mp is not None and wh and _num(_tier_entry(per, size)) is None
            and _num(_tier_entry(per, js_string(size).replace("x", "*", 1))) is None):
        v = mp["rate"] * (js_number(wh.group(1)) * js_number(wh.group(2))) / mp["pixels"]
    else:
        v = _image_price(per, size)
    if v is None:
        return None
    if refs > 0:
        by_res = p.get("per_image_with_references_by_resolution")
        flat = _num(p.get("per_image_with_references"))
        with_refs = _first(_image_price(by_res, size), flat) if isinstance(by_res, dict) else flat
        if with_refs is not None:
            v = with_refs
        extra_by_res = p.get("extra_reference_image_per_output_by_resolution")
        if isinstance(extra_by_res, dict):
            extra = _image_price(extra_by_res, size)
        else:
            extra = _num(p.get("extra_reference_image_per_output"))
        if extra is not None:
            included = _num(p.get("included_reference_images"))
            v += extra * max(0, refs - (included or 0))
    return v * (count or 1)


def _image_ref_count(node, model, graph):
    """Source images an Edit sends: image, image2, … (the first may come from an
    input rather than a wire). Inpaint sends its one source; Image sends none.

    This runner sends every wired source (engine._run_edit) and does not cap
    them at the model's max_input_images, so every one is priced: capping here
    would quote less than the provider bills for the images that go out.
    """
    ntype = _ntype(node)
    if ntype == "inpaint":
        return 1
    if ntype != "edit":
        return 0
    return len({"image"} | set(_wired_to(graph, _nid(node), EDIT_IMG_RE)))


def _asked_variations(v):
    """Images an Image step asks for, read as the runner reads its variations field."""
    try:
        return max(1, int(float(v or 1)))
    except (TypeError, ValueError, OverflowError):
        return 1


# ---- catalogs and 3D --------------------------------------------------------------------

def _cat_maps(catalogs, lists_only=False):
    """Catalog entries by kind and id. A kind may also be a dict keyed by id, or a
    single entry (the 3D input check reads these), except with ``lists_only``: the
    runner reads its catalog limits (whether a Music length or a video resolution
    goes out) from lists alone, as JavaScript does, so a price read from any other
    shape is for a request the run may not send."""
    by_kind = {}
    for kind in ("chat", "image", "video", "audio", "model3d"):
        bucket = (catalogs or {}).get(kind)
        if lists_only and not isinstance(bucket, list):
            bucket = None
        mapping = {}
        if isinstance(bucket, dict) and "id" not in bucket and "pricing" not in bucket:
            for k, m in bucket.items():
                if isinstance(m, dict):
                    mapping[str(m.get("id") if m.get("id") is not None else k)] = m
        elif isinstance(bucket, list):
            for m in bucket:
                if isinstance(m, dict) and m.get("id") is not None:
                    mapping[str(m["id"])] = m
        elif isinstance(bucket, dict) and bucket.get("id") is not None:
            mapping[str(bucket["id"])] = bucket
        by_kind[kind] = mapping
    return by_kind


def cat_item(catalogs, kind, model_id, lists_only=False):
    if not model_id:
        return None
    return _cat_maps(catalogs, lists_only).get(kind, {}).get(str(model_id))


def model3d_input_mods(model_id, catalogs=None):
    """Which of image / text this 3D model accepts.

    Unknown ids accept both, matching the editor when the catalog hasn't loaded.
    ``tripo3d/v2.5`` is image-only; the text default accepts both.
    """
    it = cat_item(catalogs, "model3d", model_id)
    mods = None
    if it:
        mods = it.get("modalities")
        if not isinstance(mods, list):
            arch = it.get("architecture") or {}
            mods = arch.get("input_modalities") if isinstance(arch, dict) else None
    if isinstance(mods, list):
        return {"image": "image" in mods, "text": "text" in mods, "mesh": "3d" in mods}
    # Keep mesh workflows usable in offline CLI inspection and runs. A
    # supplied catalog above always takes precedence over these fallbacks.
    if model_id == "hyper3d/rigging":
        return {"image": True, "text": False, "mesh": True}
    if model_id == "hyper3d/lowpoly":
        return {"image": True, "text": True, "mesh": True}
    if model_id == "tripo3d/segment":
        return {"image": False, "text": False, "mesh": True}
    if model_id == MODEL3D_IMAGE_DEFAULT:
        return {"image": True, "text": False, "mesh": False}
    if model_id == MODEL3D_TEXT_DEFAULT:
        return {"image": True, "text": True, "mesh": False}
    return {"image": True, "text": True, "mesh": False}


def model3d_has_span(pricing, fields, defaults):
    """True when per_run_by_variant spans and a knob has left the catalog default."""
    by = (pricing or {}).get("per_run_by_variant")
    if not isinstance(by, dict):
        return False
    vals = [v for v in (_num(x) for x in by.values()) if v is not None]
    if len(vals) < 2 or min(vals) == max(vals):
        return False
    opts = (fields or {}).get("modelOpts")
    defs = defaults or {}
    if not isinstance(opts, dict):
        return False
    for k, v in opts.items():
        if v is None or v == "":
            continue
        if defs.get(k) is None or str(v) != str(defs.get(k)):
            return True
    return False


def _model3d_variant_price(model, fields):
    """TRELLIS.2 publishes an explicit resolution tier and a 4K-texture surcharge
    tier. Keep this mapping scoped to its documented contract; arbitrary variant
    labels on other models must not be guessed from unrelated option values."""
    if model.get("id") != "wavespeed-ai/trellis-2/image-to-3d":
        return None
    p = model.get("pricing") or {}
    by = p.get("per_run_by_variant")
    if not isinstance(by, dict):
        return None
    sp = _dict(model.get("supported_parameters"))
    defs = _dict(sp.get("defaults"))
    params = _dict(sp.get("parameters"))
    opts = _opts(fields)

    def pick(key):
        return _first(opts.get(key), defs.get(key), _dict(params.get(key)).get("default"))

    resolution = _first(pick("resolution"), p.get("default_variant"))
    texture = pick("texture_size")
    # Unknown sizes are not certified as a known variant, even if they would
    # happen to select an existing base-resolution entry.
    if js_string(texture) not in ("1024", "2048", "4096"):
        return None
    key = js_string(resolution) + ("+4k-texture" if js_string(texture) == "4096" else "")
    return _num(by[key]) if key in by else None


def _model3d_input_price(model, node, graph):
    """Variant tables keyed "<input>:<quality>" (Tripo P1: text:standard, image:standard)
    are priced for the input the run sends: two or more wired views are multiview,
    a wired or stored image is image, else text. The quality part is the catalog
    default, or a modelOpts value naming one. A model with no variants for that
    input falls back to per_run."""
    p = model.get("pricing") or {}
    by = p.get("per_run_by_variant")
    if not isinstance(by, dict):
        return None
    keys = [str(k) for k in by.keys()]
    if not any(re.match(r"(?:text|image|multiview):", k) for k in keys):
        return None
    f = _fields(node)
    views = set(_wired_to(graph, _nid(node), EDIT_IMG_RE))
    if len(views) > 1:
        inp = "multiview"
    elif views or js_trim(js_string(f.get("image") or "")):
        inp = "image"
    else:
        inp = "text"
    rests = [k[len(inp) + 1:] for k in keys if k.startswith(inp + ":")]
    if not rests:
        return None
    dflt = js_string(p.get("default_variant") or "")
    rest = dflt[dflt.index(":") + 1:] if ":" in dflt else ""
    opts = _opts(f)
    named = []
    for v in opts.values():
        if isinstance(v, str):
            r = next((r for r in rests if r.lower() == v.lower()), None)
            if r and r not in named:
                named.append(r)
    if len(named) == 1:
        rest = named[0]
    multi_part = any(":" in r for r in rests)
    key = "%s:%s" % (inp, rest)
    if len(named) <= 1 and not (multi_part and opts) and key in by:
        return _num(by[key])
    _guess("the catalog prices %s input by variants the request does not pin down" % inp)
    vals = [v for v in (_num(by.get("%s:%s" % (inp, r))) for r in rests) if v is not None]
    return max(vals) if vals else None


def _model3d_options_price(model, f):
    """Other variant tables: with no modelOpts the run sends the catalog defaults
    and per_run is their price. modelOpts may select a dearer variant this
    estimator cannot map, so the dearest variant is a guess."""
    p = model.get("pricing") or {}
    by = p.get("per_run_by_variant")
    if not isinstance(by, dict):
        return None
    vals = [v for v in (_num(x) for x in by.values()) if v is not None]
    if not vals or min(vals) == max(vals):
        return None
    opts = _opts(f)
    if not opts and _num(p.get("per_run")) is not None:
        return None
    _guess("the catalog prices variants by options this estimator cannot map")
    return max(vals + [_num(p.get("per_run")) or 0])


def _model3d_run_price(pricing, used):
    """per_run, which some catalogs restate as per_generation, or as per_request ×
    requests_per_generation (Hyper3D). Restatements that disagree are a guess at
    the dearest when this is the price used."""
    p = pricing or {}
    per_request = _num(p.get("per_request"))
    found = [_num(p.get("per_run")), _num(p.get("per_generation"))]
    if per_request is not None:
        rpg = _num(p.get("requests_per_generation"))
        found.append(per_request * (1 if rpg is None else rpg))
    found = [x for x in found if x is not None]
    if not found:
        return None
    if used and any(abs(x - found[0]) > 1e-12 for x in found):
        _guess("the catalog gives this model more than one run price")
    return max(found)


# ---- avatar (lip-sync) length ----------------------------------------------------------

def avatar_audio_est_seconds(src, src_text=None, measured_secs=None):
    """Seconds an Avatar step's wired audio source runs, for models that bill the
    audio's length rather than the 5 s video default: its measured length when
    known, else its duration knob, else (a Speech step) the words it will speak at
    ~2.8 words/s, or EST ttsChars at ~15 chars/s when the text isn't known. Whole
    seconds, rounded up. None = nothing usable wired → keep the model default."""
    if not src:
        return None
    m = js_number(measured_secs) if measured_secs is not None else math.nan
    if math.isfinite(m) and m > 0:
        return max(1, math.ceil(m - 1e-6))
    # A knob the source's runner does not send (is_unset: a list, True, 0) is no length.
    knob = _fields(src).get("duration")
    d = math.nan if is_unset(knob) else js_parse_float(knob)
    if math.isfinite(d) and d > 0:
        return max(1, math.ceil(d - 1e-6))
    if _ntype(src) != "tts":
        return None
    txt = js_trim(js_string(src_text or _fields(src).get("prompt") or ""))
    # Words split at JavaScript's white space, as the JavaScript estimate splits them.
    secs = len(re.split(_WS + "+", txt)) / 2.8 if txt else EST["ttsChars"] / 15.0
    return max(1, math.ceil(secs - 1e-6))


def avatar_clamp_secs(model, secs, pricing):
    """LongCat Avatar bills whole voice seconds clamped to the catalog's
    minimum/maximum_billable_duration (3–30 s for longcat-avatar-1.5 when the
    catalog omits them). Other avatar models: unchanged."""
    if secs is None or not math.isfinite(secs):
        return secs
    p = pricing or {}
    lo = js_number(p.get("minimum_billable_duration"))
    hi = js_number(p.get("maximum_billable_duration"))
    if not lo > 0 or not hi >= lo:
        if not re.match(r"longcat-avatar-1\.5(?!/)", js_string(model or ""), re.I):
            return secs
        lo, hi = 3, 30
    return min(hi, max(lo, secs))


def _lipsync_audio_seconds(node, graph):
    """Seconds the wired audio of an Avatar step will run, from the static graph."""
    src = _source_of(graph, _nid(node), "audio")
    if src is None:
        return None
    ts = _source_of(graph, _nid(src), "prompt")
    txt = ""
    if ts is not None:
        out = ts.get("out") if isinstance(ts, dict) else None
        if isinstance(out, dict) and isinstance(out.get("text"), str) and out.get("text"):
            txt = out["text"]
        elif _ntype(ts) == "text":
            txt = _fields(ts).get("text") or ""
    return avatar_audio_est_seconds(src, txt, None)


# ---- video request shape ------------------------------------------------------------------

_VIDEO_REFERENCE_KEYS = ("reference_images", "reference_image_urls", "referenceImages")


def _video_model_takes_refs(m):
    """Whether the runner sends wired reference images to this model: when the
    catalog lists a reference-image parameter, when the model's mode select offers
    a reference mode, or when its pricing prices references. The estimate uses
    the runner's rule, or a reference the run sends goes unpriced."""
    sp = _dict(m.get("supported_parameters"))
    pp = _dict(sp.get("parameters") if _truthy(sp.get("parameters")) else sp)
    mode_options = _dict(pp.get("mode")).get("options")
    reference_mode = isinstance(mode_options, list) and any(
        isinstance(o, dict) and re.match(r"reference\b", js_string(o["value"]) if o.get("value") is not None else "", re.I)
        for o in mode_options)
    return (any(k in pp for k in _VIDEO_REFERENCE_KEYS) or reference_mode
            or pricing_advertises_refs(untracked(m.get("pricing"))))


_NO_REFS_TEXT_RE = re.compile(r"{0}*(?:\[{0}*\])?{0}*".format(_WS))


def _has_authored_video_refs(options):
    o = _dict(options)
    for key in _VIDEO_REFERENCE_KEYS:
        value = o.get(key)
        if isinstance(value, list):
            if value:
                return True
            continue
        # Catalog fields can carry a list as text, including an empty JSON array.
        if isinstance(value, str) and not _NO_REFS_TEXT_RE.fullmatch(value):
            return True
    return False


def _assumed_clip_seconds(pricing, fields, sp):
    """The clip length a video request is billed for when neither the request nor
    the catalog states it: the run sends no duration, so the provider bills its
    own default, which the catalog does not give. The longest length the catalog
    lists or bills bounds it (with nothing listed, 5 s is assumed). None when it
    is stated: a sent duration, a catalog default or fixed length, or one listed
    length. ``shortest`` is the other end of the range, to see whether it matters."""
    p = pricing or {}
    raw = p.get("raw") if isinstance(p.get("raw"), dict) else {}
    if not is_unset(fields.get("duration")):
        return None
    if (_gt(_num(_first(p.get("default_duration"), p.get("default_duration_seconds"))), 0)
            or _gt(_num(raw.get("defaultDuration")), 0) or _gt(_num(p.get("fixed_duration_seconds")), 0)):
        return None
    dims = _dict(_dict(sp).get("parameters"))
    d_param = dims.get("duration") or dims.get("seconds")
    d_param = d_param if isinstance(d_param, dict) else {}
    options = [o.get("value") if isinstance(o, dict) else o for o in d_param.get("options")] \
        if isinstance(d_param.get("options"), list) else []

    def pos(xs):
        return [s for s in (_num(x) for x in xs) if s is not None and s > 0]

    per = p.get("per_duration")
    supported = p.get("supported_durations")
    listed = pos((list(per.keys()) if isinstance(per, dict) else [])
                 + (supported if isinstance(supported, list) else []) + options)
    bounds = pos([d_param.get("max"), p.get("maximum_billable_duration"), p.get("max_duration")])
    if len(set(listed)) == 1 and not any(b > listed[0] for b in bounds):
        return None
    highs = listed + bounds
    lows = pos([d_param.get("min"), p.get("minimum_billable_duration"), p.get("min_duration")])
    seconds = max(highs) if highs else max([5] + lows)
    shortest = min(highs + lows + [seconds])
    return {"seconds": seconds, "shortest": shortest if shortest < seconds else seconds / 2,
            "listed": len(highs) > 0}


# Billing that follows the length of an input the run sends (a driving video, a
# source clip, a voice track) rather than a length the request asks for.
# input_video_second has its own contract: priced from the measured or hinted
# source length, else unpriced.
_INPUT_LENGTH_UNIT_RE = re.compile(r"input|source|driving", re.I)
_INPUT_LENGTH_BILLING_RE = re.compile(
    r"^(?:measured|verified|input (?:audio|video))\b|\(source length|source[- ]video seconds|measured source seconds",
    re.I)


def _bills_input_length(p):
    if not p or p.get("unit") == "input_video_second":
        return False
    return bool(_INPUT_LENGTH_UNIT_RE.search(js_string(p.get("unit") or ""))
                or _INPUT_LENGTH_BILLING_RE.search(_billing_rule(p)))


def _sent_as_written(v):
    """A modelOpts value goes out as written. One that is not text, a number,
    None or False (a list, a dict, True) is no setting (is_unset), yet it is
    still sent, and the catalog cannot say what the provider bills for it."""
    if v is None or v is False:
        return False
    return isinstance(v, bool) or not isinstance(v, (str, int, float))


def _plain_seconds(v):
    """A video length the catalog prices: a positive number, or plain decimal text
    ("5", "7.5") that a number can hold. Other text ("5s", "-5", "0:0", "1e-9",
    "null", 400 digits) may be refused, read as another length, or billed at the
    provider's default length."""
    if isinstance(v, bool):
        return False
    if isinstance(v, (int, float)):
        n = js_number(v)
        return math.isfinite(n) and n > 0
    return (isinstance(v, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", js_trim(v)) is not None
            and math.isfinite(js_number(v)))


_NOT_PLAIN = "the catalog does not say how the provider reads a length that is not a plain number of seconds"


def _video_request_fields(model, f, node_type):
    """The resolution and duration a video request sends (engine._video_dims):
    fields.resolution only when the catalog lists a resolution parameter, else a
    modelOpts copy, else nothing, and the provider bills its default. A blank
    duration goes out as the duration parameter's default; a shorter one than
    the parameter's minimum is priced at that minimum."""
    sp = _dict(model.get("supported_parameters"))
    pricing = model.get("pricing") if isinstance(model.get("pricing"), dict) else {}
    dims = sp.get("parameters") if isinstance(sp.get("parameters"), dict) else None
    opts = _opts(f)
    # The runner's own test: a blank, False or zero dim is no dim. A duration of
    # 0 is not sent, so the provider bills its default length; it must not be
    # priced as the shortest length the catalog lists.
    blank = is_unset
    out = dict(f)
    if not blank(f.get("resolution")) and (dims is None or _truthy(dims.get("resolution"))):
        res = f.get("resolution")
        # Without a parameter list the run's catalog check cannot be mirrored.
        if dims is None:
            _guess("the catalog does not say whether the run sends the resolution")
    elif not blank(opts.get("resolution")):
        res = opts.get("resolution")
    else:
        if _sent_as_written(opts.get("resolution")):
            _guess("the run sends a modelOpts resolution that is not text or a number")
        from_params = _dict(dims.get("resolution")).get("default") if dims else None
        from_pricing = pricing.get("default_resolution")
        if from_pricing is None and pricing.get("raw"):
            from_pricing = _dict(pricing.get("raw")).get("defaultResolution")
        sp_default = _dict(sp.get("defaults")).get("resolution")
        res = from_params if not blank(from_params) else (sp_default if not blank(sp_default) else from_pricing)
        if not blank(from_params) and not blank(from_pricing) and js_string(from_params) != js_string(from_pricing):
            _guess("the catalog gives two default resolutions (%s and %s)"
                   % (js_string(from_params), js_string(from_pricing)))
    out["resolution"] = None if blank(res) else res
    d_param = None
    if dims is not None:
        d_param = dims.get("duration") if _truthy(dims.get("duration")) else dims.get("seconds")
    has_d = _truthy(d_param)
    d_dict = d_param if isinstance(d_param, dict) else {}
    # A video edit or avatar step sends the node's length only to a model that
    # lists a duration parameter. To any other model a modelOpts copy is what
    # goes out, else the provider bills its own length or the input's. The
    # node's figure then stands only as the author's hint of the input's length:
    # still priced, so an editor's estimate follows it, but as a guess.
    hint = None
    if (not has_d and node_type in ("vedit", "lipsync") and not blank(f.get("duration"))
            and untracked(pricing).get("unit") != "input_video_second"):
        hint = f.get("duration")
        out["duration"] = None
    if blank(f.get("duration")) and has_d and not blank(d_dict.get("default")):
        out["duration"] = d_dict.get("default")

    # A node length that goes out but is neither a plain number of seconds nor a
    # length the duration parameter itself lists or defaults to ("5s" on Luma)
    # is priced as read below, as a guess. A listed choice that names no length
    # ("auto") is a guess too.
    def spelt(v):
        if not d_dict:
            return False
        choices = [d_dict.get("default")] + (d_dict.get("options") if isinstance(d_dict.get("options"), list) else [])
        text = js_string(v)
        for o in choices:
            if o is None:
                continue
            if isinstance(o, dict):
                label = js_string(o["value"]) if "value" in o else "undefined"
            else:
                label = js_string(o)
            if label == text:
                n = js_parse_float(v)
                return math.isfinite(n) and n > 0
        return False

    def readable(v):
        return _plain_seconds(v) or spelt(v)

    soft = node_type not in ("vedit", "lipsync")
    if not blank(f.get("duration")) and (has_d or soft) and not readable(f.get("duration")):
        _guess(_NOT_PLAIN)
    # No node duration and no parameter default: a modelOpts copy goes out
    # instead, under the wire name the model lists. It is held to the same rules
    # as a node duration below.
    wire = "seconds" if (dims is not None and not _truthy(dims.get("duration")) and _truthy(dims.get("seconds"))) else "duration"
    opts_dur = opts.get(wire)
    if blank(out.get("duration")) and not blank(opts_dur):
        out["duration"] = opts_dur
        if not readable(opts_dur):
            _guess(_NOT_PLAIN)
    elif blank(out.get("duration")) and _sent_as_written(opts_dur):
        _guess("the run sends a modelOpts length that is not text or a number")
    out["lengthHint"] = blank(out.get("duration")) and hint is not None
    if out["lengthHint"]:
        out["duration"] = hint
    # Still no length: none goes out, and the length rules below do not apply.
    if blank(out.get("duration")):
        out["duration"] = None
    lo = _num(d_dict.get("min")) if has_d else None
    d = js_parse_float(out.get("duration"))
    if lo is not None and math.isfinite(d) and d < lo:
        out["duration"] = lo
    # A length the duration list does not offer is not known to bill as asked
    # (Kling O1 runs 5 or 10 s and bills the larger of that and the request): the
    # next listed length up is priced, or the requested one above the longest, as
    # a guess. The list is the duration select's, else the one the pricing block
    # gives (MiniMax Hailuo 2.3 Pro makes 5 s clips and has no duration parameter).
    from_select = []
    if isinstance(d_dict.get("options"), list):
        from_select = [s for s in (_num(o.get("value") if isinstance(o, dict) else o) for o in d_dict["options"])
                       if s is not None and s > 0]
    if from_select:
        listed = from_select
    else:
        supported = pricing.get("supported_durations")
        listed = [s for s in (_num(x) for x in supported) if s is not None and s > 0] if isinstance(supported, list) else []
    want = js_parse_float(out.get("duration"))
    if listed and math.isfinite(want) and want not in listed:
        up = [s for s in listed if s > want]
        if up:
            out["duration"] = min(up)
        _guess("the catalog does not list a %s-second clip" % js_string(want))
    # A duration parameter that takes whole seconds (type integer, or a whole
    # step) does not take a fraction: the provider refuses it or bills the
    # started second, so the next step up is priced, as a guess.
    step = None
    if not listed and has_d:
        stated = _num(d_dict.get("step"))
        step = stated if _gt(stated, 0) else (1 if d_dict.get("type") == "integer" else None)
    if step is not None and float(step).is_integer() and step >= 1 and math.isfinite(want) and want > 0:
        base = lo if (lo is not None and float(lo).is_integer()) else 0
        up = base + math.ceil((want - base) / step) * step
        if up != want:
            out["duration"] = up
            if step == 1:
                _guess("the catalog takes whole seconds, not a %s-second clip" % js_string(want))
            else:
                _guess("the catalog takes %s-second steps, not a %s-second clip" % (js_string(step), js_string(want)))
    return out


def _param_ctx(model):
    sp = (model or {}).get("supported_parameters") or {}
    if not isinstance(sp, dict):
        sp = {}
    nested = sp.get("parameters")
    params = nested if isinstance(nested, dict) else sp
    defaults = sp.get("defaults") if isinstance(sp.get("defaults"), dict) else {}
    # Normalized editor rows keep descriptors on ``params`` and defaults beside them.
    if (model or {}).get("params") and isinstance(model.get("params"), dict) and not nested:
        params = model["params"]
    if (model or {}).get("defaults") and isinstance(model.get("defaults"), dict) and not defaults:
        defaults = model["defaults"]
    return params, defaults


# ---- one node ------------------------------------------------------------------------------

def _node_unit_usd(node, m, graph):
    """One node's USD per run from its chosen model and settings. ``m`` is the
    catalog row for fields.model (None → unpriceable)."""
    ntype = _ntype(node)
    kind = PRICE_KIND.get(ntype)
    if not kind:
        return None
    f = _fields(node)
    model_id = f.get("model")
    if not model_id or not m:
        return None
    pricing = m.get("pricing")
    pg = pricing if isinstance(pricing, dict) else {}
    nid = _nid(node)
    links = _links(graph)
    if kind == "image":
        sp = _dict(m.get("supported_parameters"))
        max_out = _num(sp.get("max_output_images") or m.get("maxOut")) or 1
        fixed = _num(sp.get("fixed_image_count") or m.get("fixedCount")) or 0
        # Only the Image step asks for variations (n). Edit and Inpaint request one image: the runner sends n=1.
        asked = _asked_variations(f.get("variations")) if ntype == "image" else 1
        # fixed > 1 = the model dictates the count. Otherwise this runner sends n as
        # asked: it does not cut it to the most the catalog says the model returns.
        count = fixed if fixed > 1 else asked
        # The size the run sends: the node's, else (blank or zero, is_unset) the runner's 1024x1024.
        size = "1024x1024" if is_unset(f.get("size")) else f.get("size")
        usd = image_usd(pricing, size, count, _image_ref_count(node, m, graph), _opts(f))
        if not fixed > 1 and asked > max_out and usd:
            # The provider may bill every image asked for, or only the most it
            # returns (1 when the catalog lists none): all are priced, as a guess.
            _guess("the run asks for %d images, and the catalog does not say the model returns more than %s"
                   % (asked, js_string(max_out)))
        return usd
    if kind == "video":
        sp = _dict(m.get("supported_parameters"))
        pp = _dict(sp.get("parameters") if _truthy(sp.get("parameters")) else sp)
        # Refs the run WILL send must forecast at the ref tier. Count, not a boolean:
        # H3 LoRA adds reference_image_or_audio once per wired refN port. Only
        # Text→Video and Video edit send wired references.
        ref_count = 0
        if ntype in ("tvideo", "vedit") and _video_model_takes_refs(m):
            ref_count = len(_wired_to(graph, nid, REF_PORT_RE))
        opts = _opts(f)
        mode = _first(opts.get("mode"), _dict(sp.get("defaults")).get("mode"), _dict(pp.get("mode")).get("default"), "auto")
        if (pg.get("duration_meter") == "requested_whole_seconds"
                and (_truthy(pg.get("text_to_video_per_duration")) or _truthy(pg.get("image_to_video_per_duration")))
                and not ref_count and mode != "reference-to-video" and ntype in ("tvideo", "ivideo")
                and not _has_authored_video_refs(f.get("modelOpts"))):
            # A runtime wire can replace the stored duration after a forecast is made.
            if any(_to(l) == (nid, "duration") for l in links):
                return None
            image = ntype == "ivideo"
            if mode != "auto" and mode != ("image-to-video" if image else "text-to-video"):
                return None
            has_end_frame = image and any(_to(l) == (nid, "endframe") for l in links)
            # Both image tables are considered: an end frame bills the first/last-frame one instead.
            if image:
                image_rates = pg.get("image_to_video_per_duration")
                end_rates = pg.get("first_last_frame_per_duration") if has_end_frame else None
                rates = end_rates if _truthy(end_rates) else image_rates
            else:
                rates = pg.get("text_to_video_per_duration")
            # The node-owned duration wins over modelOpts, just as on the wire. A
            # blank, False or zero one (is_unset) is not sent.
            if is_unset(f.get("duration")):
                chosen = _first(_dict(pp.get("duration")).get("default"), opts.get("duration"),
                                _dict(sp.get("defaults")).get("duration"), pg.get("default_duration"))
            else:
                chosen = f.get("duration")
            seconds = math.nan if chosen is None else js_number(chosen)
            if not (math.isfinite(seconds) and float(seconds).is_integer()):
                return None
            return _num(rates.get(js_string(seconds))) if isinstance(rates, dict) else None
        params_c, defaults_c = _param_ctx(m)
        audio_ctx = {"params": params_c, "defaults": defaults_c, "sp": sp}
        source = _source_of(graph, nid, "video")
        quote = _input_video_price_fields(pricing, _video_request_fields(m, f, ntype), source, None)
        if ntype == "lipsync":
            secs = _lipsync_audio_seconds(node, graph)
            if secs is not None:
                quote = dict(quote, duration=avatar_clamp_secs(model_id, secs, pricing), lengthHint=False)
        if quote.get("lengthHint"):
            _guess("the run does not send this length to the model, which bills its own or the input's length")
        # (A modelOpts duration is merged by _video_request_fields, under the same length rules.)
        assumed = _assumed_clip_seconds(untracked(pricing), quote, sp)
        if assumed is not None:
            quote = dict(quote, duration=assumed["seconds"])
        # Still images the request carries: Image→Video's start frame (wired or an input) and end frame.
        stills = {"image"} if ntype == "ivideo" else set()
        for to_node, port in (_to(l) for l in links):
            if to_node == nid and port in ("image", "endframe"):
                stills.add(port)
        end_frame = "endframe" in stills

        def at(p, fields):
            return video_unit_usd(p, fields, ref_count, False, None, audio_ctx,
                                  node_type=ntype, image_inputs=len(stills), end_frame=end_frame)

        u = at(pricing, quote)
        if _finite(u):
            plain = untracked(pricing)
            # An assumed length is a guess only when the price depends on it (a flat clip price does not).
            if assumed is not None and _quietly(lambda: at(plain, dict(quote, duration=assumed["shortest"]))) != u:
                _guess("the catalog does not say how long a clip the provider makes by default, so %s s%s is priced"
                       % (js_string(assumed["seconds"]), ", the longest it lists," if assumed["listed"] else ""))
            # Text/Image→Video sends a length even to a model whose catalog lists no
            # duration parameter and no lengths. The provider may ignore it and bill
            # its own length, so where that changes the price it is a guess.
            dims = _dict(sp.get("parameters"))
            if (ntype in ("tvideo", "ivideo") and assumed is None and not is_unset(quote.get("duration"))
                    and not (_truthy(dims.get("duration")) or _truthy(dims.get("seconds")))
                    and not isinstance(_dict(plain).get("supported_durations"), list)):
                # The provider's own length is unknown, so any length that prices
                # differently (its assumed default, or a much longer one) makes this a guess.
                own = _assumed_clip_seconds(plain, dict(quote, duration=None), sp)
                n = js_number(quote.get("duration"))
                longer = _jmax(300, (n if n == n else 0) * 10)
                if ((own is not None and _quietly(lambda: at(plain, dict(quote, duration=own["seconds"]))) != u)
                        or _quietly(lambda: at(plain, dict(quote, duration=longer))) != u):
                    _guess("the catalog lists no duration parameter for this model, so the provider may bill its own length")
            if _bills_input_length(plain):
                _guess("the catalog bills the length of an input the estimate cannot measure")
            # How an edit is billed, given as text (Kling O1: "verified source-video
            # seconds, ... at least the requested duration"). Text is not a price this
            # estimate reads, so only plain output-second billing stays "catalog".
            edit_billing = _dict(plain).get("video_edit_billing")
            edit_billing = js_trim(js_string("" if edit_billing is None else edit_billing))
            if ntype == "vedit" and edit_billing and not re.fullmatch(r"generated output seconds", edit_billing, re.I):
                _guess('the catalog bills a video edit as "%s"' % edit_billing)
        if _finite(u):
            u *= _sample_count(pricing, m, f.get("modelOpts"))
        # OpenJutsu's primary character/object image is the image port, not a refN.
        # Count only inputs that this runner forwards, not arbitrary stale ref wires.
        if u is not None and pg.get("unit") == "per_verified_source_second_plus_image":
            image_count = sum(1 for l in links if _to(l) == (nid, "image"))
            u += image_count * (_num(pg.get("per_image")) or 0)
        return u if _finite(u) else None
    if kind == "model3d":
        # Each price is tried only when the one before it has none, so a later
        # one's guess is not recorded for a node the earlier one priced.
        variant = _model3d_variant_price(m, f)
        if variant is None:
            variant = _model3d_input_price(m, node, graph)
        if variant is None:
            variant = _model3d_options_price(m, f)
        per_run = _model3d_run_price(pricing, variant is None)   # the price of the default variant
        return variant if variant is not None else per_run
    if ntype == "decide":
        from .decide import decide_mode
        # input tokens only (twin of the editor's Decide estimate); pick asks twice (in order + reversed)
        imgs = len(_wired_to(graph, nid, IMG_PORT_RE))
        lens = [_text_len(f.get(k)) for k in ("question", "options", "levels")]
        if None in lens:
            return None
        in_tok = 120 + _round(sum(lens) / 4.0) + 250 + imgs * 400
        u = chat_unit_usd(pricing, in_tok, 0)
        if u is None:
            return None
        return u * (2 if decide_mode(f) == "pick" else 1)
    if kind == "chat":
        lens = [_text_len(f.get("system")), _text_len(f.get("prompt"))]
        if None in lens:
            return None
        in_tok = _jmax(200, _round(sum(lens) / 4.0) + 200)
        # An explicit maxTokens cap prices the output at the cap (D1 ruling);
        # absent, the default estimate applies. A blank or zero cap is not sent
        # (engine._run_llm), so it is no cap here either.
        cap = f.get("maxTokens")
        n = js_number(cap)
        out_tok = int(n) if (not is_unset(cap) and math.isfinite(n)) else EST["llmOutTokens"]
        # A cap below one token ("0.5", "-5") still goes out, but no provider bills it
        # as a cap: it refuses the request or ignores the cap. Such a node is unpriced,
        # as a negative figure always is, never priced below its input.
        if out_tok < 1:
            return None
        return chat_unit_usd(pricing, in_tok, out_tok)
    if kind == "audio":
        if ntype == "cleanvoice":
            from .cleanvoice import clean_voice_est_seconds
            # The run cleans wired audio before wired video. Price that same source.
            src = _source_of(graph, nid, "audio")
            if src is None:
                src = _source_of(graph, nid, "video")
            u = audio_unit_usd(pricing, None, clean_voice_est_seconds(_fields(src)))
            return u * _sample_count(pricing, m, None) if _finite(u) else None
        chars = None if ntype == "transcribe" else (_text_len(f.get("prompt")) or EST["ttsChars"])
        sp = _dict(m.get("supported_parameters"))
        secs = audio_billed_seconds(sp, f, ntype, pricing)
        # No length is sent (none set, or one the runner drops): the provider makes
        # its own default length. Where the catalog states it, that is priced; else
        # EST audioSeconds, as a guess wherever the price depends on the length.
        stated = _first(_num(_dict(untracked(pricing)).get("default_duration")), _num(sp.get("default_duration")))
        if secs is None and ntype != "transcribe" and _gt(stated, 0):
            secs = stated
        u = audio_unit_usd(pricing, chars, secs)
        if secs is None and ntype != "transcribe" and _finite(u):
            most = _num(sp.get("max_duration"))
            longer = max(EST["audioSeconds"] * 10, 0 if most is None else most)
            if _quietly(lambda: audio_unit_usd(untracked(pricing), chars, longer)) != u:
                _guess("the run sends no length and the catalog does not say how long the provider "
                       "makes it by default, so %d s is priced" % EST["audioSeconds"])
        # One track (the song count is dropped at run), but per-sample models bill each sample.
        sent = None
        # Read as the runner reads it (engine._collect_audio_params).
        extra = str(f.get("extraJson") or "").strip()
        if ntype in ("music", "tts", "remix") and extra:
            try:
                sent = json.loads(extra)
            except ValueError:
                sent = None   # the run refuses invalid JSON
            # The runner drops every song-count key from a Music or Remix request.
            if isinstance(sent, dict) and ntype != "tts":
                sent = {k: v for k, v in sent.items() if not _is_song_count_key(str(k))}
        # With the count dropped, the provider bills its own default, which some catalogs do not name.
        return u * _sample_count(pricing, m, sent) if _finite(u) else None
    return None


# ---- read tracking: is every price field accounted for? ------------------------------------

# Catalog fields that never add to a price: defaults and option lists the
# request picks from, cached-input discounts, promotions, refundable holds,
# price caps, and the limits a multiplier is clamped to.
_INERT_FIELD_RE = re.compile(r"^(?:default|supported|cache|cached_)|^(?:promotion|rounding|reservation(?:_usd)?"
                             r"|maximum|max|included_reference_images|multiplier_(?:min|max)|pixels_per_megapixel)\Z")
# Words that make a field a price: rates, fees, surcharges, multipliers,
# minimum charges and extra billed units. Other fields naming a duration, a
# limit or a count describe the request, not its price.
_PRICE_WORD_RE = re.compile(r"price|per_|cost|rate|fee|surcharge|multiplier|^minimum\Z"
                            r"|^minimum_(?:price|charge|billable|per|request_duration|duration)|extra|usd|tariff", re.I)


def _price_like(v):
    if isinstance(v, bool):
        return False
    if isinstance(v, (int, float)):
        return v > 0
    if isinstance(v, dict):
        return any(not _NOT_A_PRICE_RE.search(str(k)) and _price_like(x) for k, x in v.items())
    if isinstance(v, list):
        return any(_price_like(x) for x in v)
    return False


def _is_price_field(k, v):
    return (not _INERT_FIELD_RE.search(k) and bool(_PRICE_WORD_RE.search(k) or not _NOT_A_PRICE_RE.search(k))
            and _price_like(v))


def _field_applies(node, model, graph):
    """Whether a price field can apply to this node's request (see _video_field_applies)."""
    ntype = _ntype(node)
    kind = PRICE_KIND.get(ntype)
    f = _fields(node)
    nid = _nid(node)
    opts = _opts(f)

    def wired(rx):
        return bool(_wired_to(graph, nid, rx))

    # The graph's own keys: matched ASCII only when ignoring case, as in
    # JavaScript, so "web_ſearch" does not mention "search" (see _AUDIO_KEY).
    def opts_mention(rx):
        return any(rx.search(str(k)) and v is not False and v != "" and v is not None for k, v in opts.items())

    p = model.get("pricing") if isinstance(model.get("pricing"), dict) else {}
    if kind == "video":
        has_refs = ntype in ("tvideo", "vedit") and _video_model_takes_refs(model)
        ref_on = (has_refs and wired(REF_PORT_RE)) or bool(re.search("reference", js_string(opts.get("mode") or ""), re.I))
        params_c, defaults_c = _param_ctx(model)
        audio_ctx = {"params": params_c, "defaults": defaults_c}
        task = _video_task(ntype, ref_on)
        mode_table = p.get({"text_to_video": "text_mode", "image_to_video": "image_mode",
                            "reference_to_video": "reference_mode"}.get(task, ""))
        end_frame = ntype == "ivideo" and wired(re.compile(r"^endframe\Z"))
        req = {"node_type": ntype, "ref_on": ref_on, "audio_on": video_audio_on(f, audio_ctx),
               "lora_on": video_lora_on(f), "task": task, "end_frame": end_frame,
               "transition": end_frame and p.get("transition_base_price_per_second") is not None,
               "own_mode_table": isinstance(mode_table, dict) and mode_table.get("per_second") is not None}
        return lambda k: _video_field_applies(k, req)
    if kind == "image":
        usage_billed = bool(re.search("usage", js_string(p.get("billing") or ""), re.I))

        # A variant table applies only to a request whose modelOpts selects it.
        def image_applies(k):
            selected = _image_variant_selected(p.get(k), opts)
            if selected is not None:
                return selected
            if re.search("reference", k, re.I):
                return ntype != "image"
            if re.search("lora", k, re.I):
                return opts_mention(re.compile("lora", re.I | re.ASCII))
            if re.search("web_search", k, re.I):
                return opts_mention(re.compile("search", re.I | re.ASCII))
            # Usage-billed models explain their per-image estimate with token rates.
            if re.search(r"token|estimate_", k, re.I):
                return not usage_billed
            return True
        return image_applies
    if kind == "audio":
        # per_minute beside per_second is the same rate in other units; keyterms are never sent.
        return lambda k: (False if re.search("keyterms", k, re.I)
                          else (p.get("per_second") is None if k == "per_minute" else True))
    if kind == "model3d":
        return lambda k: opts_mention(re.compile("pbr", re.I | re.ASCII)) if re.search("pbr", k, re.I) else True
    if kind == "chat":
        # The runner never sends video to an LLM step.
        return lambda k: (False if re.search("video", k, re.I)
                          else (wired(re.compile(r"^audio\Z")) if re.search("audio", k, re.I) else True))
    return lambda k: True


def _promo_reference(p, k):
    """A promotion's standard rate is what the catalog's rate returns to; the
    catalog's own rate is what a run is billed now."""
    return k == "standard_per_second" and p.get("promotion") is not None


def _priced_node(node, model, graph):
    """Price one node and say why it is a guess, if it is one. Returns (usd, guesses)."""
    read = set()
    saved = getattr(_state, "guesses", None)
    _state.guesses = []
    try:
        tracked = dict(model)
        tracked["pricing"] = _track(model.get("pricing"), read)
        usd = _node_unit_usd(node, tracked, graph)
        p = model.get("pricing")
        if _finite(usd) and isinstance(p, dict):
            applies = _field_applies(node, model, graph)
            # Listed in JavaScript's key order, so the reasons come in the same order.
            for k in _js_keys(p):
                if k not in read and not _promo_reference(p, k) and _is_price_field(str(k), p[k]) and applies(str(k)):
                    _guess("the catalog's %s is not part of this estimate" % k)
            # A usage-billed model's per-image estimate leaves out what references add.
            ntype = _ntype(node)
            if (PRICE_KIND.get(ntype) == "image" and ntype != "image"
                    and re.search("usage", js_string(p.get("billing") or ""), re.I)):
                _guess("the model bills actual usage, and the reference images add to it")
        return usd, list(_state.guesses)
    finally:
        _state.guesses = saved


def _pricing_row(kind, model_id, model):
    """The catalog row priced for a node: video rows get the quote table where the
    catalog's own rate is only a fraction of the 402 quote."""
    if kind == "video":
        return dict(model, pricing=apply_video_quote_pricing(model_id, model.get("pricing")))
    return model


def node_unit_usd(node, catalogs=None, graph=None):
    """USD for one execution, or None when the node is free or unpriceable."""
    kind = PRICE_KIND.get(_ntype(node))
    if not kind:
        return None
    model_id = _fields(node).get("model")
    model = cat_item(catalogs, kind, model_id, lists_only=True)
    if not model:
        return None
    usd, _guesses = _priced_node(node, _pricing_row(kind, model_id, model), graph)
    return usd if _finite(usd) and usd >= 0 else None


def estimate_graph_cost(graph, catalogs=None, strict=False):
    """Sum a graph's per-run forecast.

    ``catalogs`` is ``{"chat": [...], "image": [...], "video": [...], "audio": [...],
    "model3d": [...]}`` — the same arrays ``/api/v1/*-models`` return, or the
    opt-in ``Workflow(catalog=...)`` blob. Never fetched here. A kind given as
    anything but a list is not read, as the runner does not read it: its nodes
    are unpriced.

    ``strict=True``: a guessed node is not priced; it counts as unpriced and adds
    nothing to ``usd`` (for servers that hold a stranger's money against the
    forecast). ``exact`` is true only when every priced node has a fixed catalog
    price (an image not billed on usage, or a 3D model with one price).
    """
    catalogs = catalogs or {}
    strict = bool(strict)
    maps = _cat_maps(catalogs, lists_only=True)
    usd = 0.0
    priced = unpriced = guessed = 0
    exact = True
    items = []
    for node in _nodes(graph):
        ntype = _ntype(node)
        kind = PRICE_KIND.get(ntype)
        if not kind:
            continue   # free/local node
        model_id = _fields(node).get("model")
        model = maps.get(kind, {}).get(str(model_id)) if model_id else None
        if model is not None:
            model = _pricing_row(kind, model_id, model)
            u, guesses = _priced_node(node, model, graph)
        else:
            u, guesses = None, []
        item = {"node_id": _nid(node), "type": ntype, "kind": kind, "model": model_id or None,
                "usd": None, "exact": False, "basis": None}
        items.append(item)
        # A negative figure (a negative maxTokens, say) is not a price: never subtract it.
        if not _finite(u) or u < 0:
            unpriced += 1
            continue
        if guesses:
            item["basis"] = "guess"
            item["guesses"] = guesses
            guessed += 1
            if strict:
                unpriced += 1
                continue
        else:
            item["basis"] = "catalog"
        # A guess is never exact. Otherwise an image has a fixed price unless the
        # model bills actual usage, and a 3D model when its variants cost the same
        # or the request names one.
        node_exact = False
        if item["basis"] == "catalog":
            pricing = _dict(model.get("pricing"))
            if kind == "model3d":
                by = pricing.get("per_run_by_variant")
                vals = [v for v in (_num(x) for x in by.values()) if v is not None] if isinstance(by, dict) else []
                node_exact = not (vals and min(vals) != max(vals)
                                  and _model3d_variant_price(model, _fields(node)) is None)
            elif kind == "image":
                node_exact = not re.search("usage", js_string(pricing.get("billing") or ""), re.I)
        item["usd"] = u
        item["exact"] = node_exact
        usd += u
        priced += 1
        if not node_exact:
            exact = False
    return Estimate(usd, exact, priced, unpriced, guessed, items)
