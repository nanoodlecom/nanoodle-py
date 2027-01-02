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
    include; or the request carries something the estimate cannot see (a
    modelOpts or extraJson key it does not price, a setting a wire replaces at
    run time, a model listed twice). ``guesses`` says why.

A guess is still priced so an editor chip stays useful. Where the catalog
bounds the unknown (a tier it does not list, a clip length it does not state)
that is the dearest figure it allows, a modelOpts length its duration list does
not offer is priced at the next listed length up, and a fraction of a second on
a whole-second duration at the next whole second; where it does not (a price
field this estimator does not model, an input's length, a catalog whose only
figure is a minimum charge) it is the figure without that part, and the run
can cost more. A guess is never ``exact``. A server that charges strangers
should refuse guesses: pass ``strict=True`` and they count as ``unpriced``
instead; strict also takes as a guess any step that sends free-form settings
(modelOpts or extraJson that is not empty). Deny by default: a node is
"catalog" only when every price field that applies to its request was read by
the pricing path.

Video audio follows nanoodle #712: an untouched audio switch (the key absent
from ``modelOpts``) is priced at the catalog default, which is what NanoGPT
bills when the generate-video body omits the key. An explicit off stays on the
silent tier. A model with no audio-switch descriptor stays silent.
"""

import json
import math
import re
from collections import namedtuple
from collections.abc import Hashable, Mapping
from copy import copy
from typing import Any, Optional, Union

from . import magixx, pixverse
from .area_price import band_price, block_price, block_tariffs, held_size, megapixel_price, priced_size
from .atelier import design_target
from .catalog import MODEL3D_IMAGE_DEFAULT, MODEL_KINDS, catalog_item, current_video_rows, model3d_input_mods, supported
from .cleanvoice import CLEANVOICE_DEFAULT_MODEL
from .errors import NanoodleError
from .fields import is_blank, is_filled, json_text, round_half_up
from .graph import EDIT_IMG_RE, IMG_PORT_RE, REF_VIDEO_PORT_RE, Graph, Link, Node, feeds_input, is_input_port, optional_node
from .image_options import image_model_opts, option_cost, row_options
from .inputs import wired_field
from .linked_sound import SONG_SPLITTER, VIDEO_SOUND_MODEL, song_seconds, video_sound_seconds
from .lora import takes_lora
from .media import is_data_url
from .model3d_request import BESIDE_MESH_KEY, SINGLE_PICTURE_KEYS, model3d_views, settings_in_use
from .model_needs import incompatible_video_input
from .model_settings import FABRIC, audio_settings, fabric_version, image_settings, video_settings
from .models import LORA_PRICED_RE, QUALITY_PRICED_RE, SONG_COUNT_RE, audio_dropped_keys, current_model
from .motion_plan import director_target
from .music_files import least_for_video, music_file_key
from .parts_forecast import Length, known_text, length_of, parts_note, recording_parts, speech_plan
from .picture_lists import takes_list
from .picture_sets import MAX_PICTURES, Settled, pictures_asked, pictures_planned
from .planned_settings import UNKNOWN, planned_settings, sure_text, with_known_settings
from .price_tables import (_dict, _first, _guess, _jmax, _js_keys, _key, _num, _probed, _quietly, _tier_entry,
                           _truthy, pick_by_res, pick_obj_by_res, video_lora_on)
from .prompt_caps import speaks_in_parts, utf8_speech_cap, utf16_len
from .setting_ports import option_key
from .sound_length import held_seconds
from .speech_parts import speech_counter
from .steps import port_number, text_field
from .unset import _JS_SPACE, is_unset, js_number, js_parse_float, js_string, js_trim
from .video_jobs import SOUND_SWITCH, Described, is_sound_job, job_options, talk_key, video_job_row, with_named_switch
from .video_price import (FRAME_LIMIT_BILLING, LTX_SOURCES, OPENJUTSU_IMAGES, frame_limited_billing, guess_clip_length,
                          ltx_second_rate, output_seconds_only, video_input_job, video_job_usd,
                          video_listed_usd, video_ref_fee_usd, video_source_job, video_source_usd)
from .video_reference import (REF_KEYS, VOICE_SELECTORS, has_voice_pair, right_voice_fits, shots_for_prompt, video_entry,
                              video_hears, video_job_opts, video_lost_mode, video_ref_counts, video_sent_keys, with_shot_secs)

# Fallback assumptions when a run's real quantity isn't knowable up front.
EST = {"llmInTokens": 1000, "llmOutTokens": 500, "motionIn": 950, "ttsChars": 600,
       "audioSeconds": 30, "sttMinutes": 1, "songSeconds": 180, "clipSeconds": 5, "videoFps": 30,
       # Measured on finished games, drawings and 3D models: what one build takes, and one repair or look at it.
       "gameIn": 2000, "gameOut": 35000, "gameRepairIn": 25000, "gameRepairOut": 10000,
       "craftIn": 1500, "craftOut": 7000, "craftLookIn": 12000, "craftLookOut": 2500}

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

# Kling names its audio switch "sound" (keep_original_sound keeps the source's);
# generate_sound, with_sound and enable_sound ask for audio the same way.
# A provider whose entry does not list one of those three may ignore it, so
# _node_unit_usd also prices the request as if they were not audio switches
# (without_sound_names) and keeps the dearer figure.
_SOUND_NAME_RE = re.compile(r"^(?:generate|with|enable)_?sound\Z", re.I | re.ASCII)
_AUDIO_NEG = re.compile(r"^(no|disable|without|mute)", re.I | re.ASCII)
_ON = (True, "true", 1, "1", "on", "yes")
_OFF = (False, "false", 0, "0", "off", "no")


class Estimate(object):
    """Forecast for one run. ``unpriced > 0`` means ``usd`` is a lower bound.

    ``guessed`` counts billable nodes whose price is a guess (in strict mode
    they are also unpriced). ``items`` has one dict per billable node, in graph
    order: ``{"node_id", "type", "kind", "model", "usd", "exact", "basis",
    "guesses"?, "requests"?, "requests_at_most"?, "note"?}``; ``usd`` and
    ``basis`` are None when the node could not be priced, and ``guesses`` is
    present only on a guess. The last three are for a step that sends its text
    or its recording in parts (docs/ESTIMATE.md, "Steps in parts").
    """

    __slots__ = ("usd", "exact", "priced", "unpriced", "guessed", "items")

    def __init__(self, usd: float, exact: bool, priced: int, unpriced: int, guessed: int = 0,
                 items: Optional[list[dict]] = None) -> None:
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


def _is_number(x):
    """A number as JavaScript's typeof reads one: an int or float, not a bool."""
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _strict_eq(a, b):
    """JavaScript's ===: the same type and value (any two numbers are one type,
    NaN equals nothing), and a dict or list only itself."""
    if _is_number(a) and _is_number(b):
        return a == b
    if type(a) is not type(b):
        return False
    return a is b if isinstance(a, (dict, list)) else a == b


def _distinct(xs):
    """The values once each, in order, as a JavaScript Set keeps them: NaN once,
    0 and -0 as one."""
    seen = {}
    for x in xs:
        seen.setdefault(("NaN",) if x != x else x, x)
    return list(seen.values())


def _gt(x, y):
    return x is not None and x == x and x > y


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


def _text_len(v):
    """``(v || "").length``: the length of text or a list; None for a value that has none."""
    if not _truthy(v):
        return 0
    return utf16_len(v) if isinstance(v, str) else len(v) if isinstance(v, list) else None


def _opts(fields):
    return _dict((fields or {}).get("modelOpts"))


def _fields(node):
    if node is None:
        return {}
    if isinstance(node, dict):
        return _dict(node.get("fields"))
    return _dict(getattr(node, "fields", None))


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
    links = graph.get("links") if isinstance(graph, dict) else getattr(graph, "links", None)
    out = []
    for link in links or []:
        if isinstance(link, dict):
            out.append(link)
        elif hasattr(link, "from_node"):   # else no wire
            out.append({"from": {"node": link.from_node, "port": link.from_port},
                        "to": {"node": link.to_node, "port": link.to_port}})
    return out


def _to(link):
    to = link.get("to") or {}
    return to.get("node"), to.get("port")


def _as_link(link):
    """The wire as the run's own rules read it."""
    (source, out), (target, into) = [(end.get("node"), "" if end.get("port") is None else js_string(end["port"]))
                                     for end in (link.get("from") or {}, link.get("to") or {})]
    return Link(None, source, out, target, into)


def _check_director_target(node):
    """A blank or unknown target cannot receive a quote for the default plan."""
    kind = _ntype(node)
    if kind == "motiondirector":
        director_target(_fields(node), node_id=_nid(node))
    elif kind == "artdirector":
        design_target(_fields(node), node_id=_nid(node))


def _as_planned(graph, catalogs):
    """The graph with the texts put in that its inputs are sure to wire into settings. They are the saved ones, and
    the run can be given others, so such a step stays a guess."""
    nodes, links, steps = _nodes(graph), _links(graph), {}
    for node in nodes:
        _check_director_target(node)
        if isinstance(_nid(node), Hashable):
            steps.setdefault(_nid(node), _as_step(node))
    known = with_known_settings(Graph(steps, [wire for wire in map(_as_link, links) if isinstance(
        wire.from_node, Hashable) and isinstance(wire.to_node, Hashable)], []), catalogs)
    return {"nodes": [known[_nid(node)] if isinstance(_nid(node), Hashable) else node for node in nodes],
            "links": links}


def _list_lengths(graph, catalogs):
    """{step: how many pictures come out of its ``images``}, 0 where only the run can tell."""
    links, out = [_as_link(link) for link in _links(graph)], {}
    listed = {link.from_node for link in links if link.from_port == "images" and isinstance(link.from_node, Hashable)}
    for node in _nodes(graph):
        nid = _nid(node)
        if isinstance(nid, Hashable) and nid in listed:
            later = {link.to_port for link in links if link.to_node == nid}
            out[nid] = pictures_planned(Settled(_as_step(node), later), catalogs) if MODEL_KINDS.get(
                _ntype(node)) == "image" else 0
    return out


class _Wiring(object):
    """The graph as the price functions ask about it: which wires reach a node, and from
    what. Built once per estimate, so its time grows with nodes plus wires, not their product.
    ``by_kind`` are the catalog's rows (_entries_by_kind). ``uncounted`` stands for the length of a
    list that only the run can tell: the most that a step can make."""

    def __init__(self, graph, by_kind, catalogs=None):
        self.by_kind, self.list_lengths, self.uncounted = by_kind, _list_lengths(graph, catalogs), MAX_PICTURES
        self._by_id = {}
        for node in _nodes(graph):
            nid = _nid(node)
            if isinstance(nid, Hashable):
                self._by_id.setdefault(nid, node)
        self._into = {}
        for link in _links(graph):
            nid = _to(link)[0]
            if isinstance(nid, Hashable):
                self._into.setdefault(nid, []).append(link)

    def into(self, node):
        """The wires that end at ``node``, in graph order."""
        return self._into.get(_nid(node), ())

    def ports(self, node, rx):
        """Ports of ``node`` that a wire feeds and ``rx`` matches."""
        return [port for (_id, port) in map(_to, self.into(node)) if port is not None and rx.match(str(port))]

    def wires(self, node):
        """The same as the run's own rules read them."""
        return [_as_link(link) for link in self.into(node)]

    def pictures_at(self, node, model, rx):
        """{port: how many files its wires bring} for the ports of ``node`` that ``rx`` matches. Of several wires into
        one port one is open at a time. The output ``images`` brings a whole list to some inputs (picture_lists.py),
        of the length that its step asks for."""
        at, step, catalog = {}, _as_step(node), {MODEL_KINDS.get(_ntype(node)): [model]}
        for wire in self.wires(node):
            if rx.match(wire.to_port):
                is_list = wire.from_port == "images" and takes_list(step, wire.to_port, catalog)
                count = (self._list_length(wire) or self.uncounted) if is_list else 1
                at[wire.to_port] = max(at.get(wire.to_port, 0), count)
        return at

    def gets_uncounted(self, node):
        """Does a list reach this step whose length only the run can tell?"""
        return any(wire.from_port == "images" and self._list_length(wire) == 0 for wire in self.wires(node))

    def _list_length(self, wire):
        return self.list_lengths.get(wire.from_node) if isinstance(wire.from_node, Hashable) else None

    def node(self, node_id):
        return self._by_id.get(node_id) if isinstance(node_id, Hashable) else None

    def step(self, node_id):
        """The step with this id as the run's own rules read it, or None."""
        found = self.node(node_id)
        return found and _as_step(found)

    def before(self, node, *ports):
        """The step behind the first of these ports that has a wire, or None."""
        found = next(filter(None, (self.source(node, port) for port in ports)), None)
        return found and _as_step(found)

    def feeds(self, node, port):
        return any(_to(link)[1] == port for link in self.into(node))

    def source(self, node, port):
        """The node wired into ``port`` first, or None. A step can send another length than
        the one saved in it, and what it hands on is of that length."""
        for link in self.into(node):
            if _to(link)[1] == port:
                found = self.node((link.get("from") or {}).get("node"))
                return found and _with_sent_length(found, self)
        return None

    def keeps_length(self, source):
        """Whether what a step hands on is sure to be as long as its ``duration`` says: an upload, a
        render3d, or a step that sends the length to a model whose row takes one."""
        ntype, f = _ntype(source), _fields(source)
        kind, _model_id, entries = _listed(source, self.by_kind)
        if any(port in ("duration", "model", "modelOpts", "extraJson") or option_key(port)
               for _id, port in map(_to, self.into(source)) if isinstance(port, str)):
            return False
        if kind is None:
            return ntype in ("aupload", "vupload", "render3d")
        # An avatar can last as long as its voice instead, and a sound for a video as long as that.
        if not entries or kind not in ("audio", "video") or ntype == "lipsync":
            return False
        if ntype == "vedit" and _model_id == magixx.MODEL:
            # Edits take the source length. An extension sends only the added seconds.
            return False
        row, step = entries[0], _as_step(source)
        sent, open_shots = _sent_settings(step, kind, row, self)
        if kind == "audio":
            return (supported(row) is not None and _empty_free_form(f.get("extraJson"), True)
                    and "duration" in sent and not _scored_clip(step, row, self))
        params = _dict(_dict(row.get("supported_parameters")).get("parameters"))
        length, made = _first(sent.get("duration"), sent.get("seconds")), _dict(row.get("pricing")).get("supported_durations")
        opts = magixx.without_model_override(_model_id, _opts(f))
        return (length is not None and not open_shots
                and (_truthy(params.get("duration")) or _truthy(params.get("seconds"))
                     or _num(length) in map(_num, made if isinstance(made, list) else ()))
                and not any(_is_length_key(k) or _snake_key(k) == "model" for k in opts))


# ---- guesses and read tracking ---------------------------------------------------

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
              "minimum_request_duration", "minimum_duration_seconds", "minimum_seconds"):
        v = _num(p.get(k))
        floors.append(0 if v is None else v)
    return _jmax(_ceil(seconds) if p.get("rounding") == "ceil_whole_seconds" else seconds, *floors)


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


_EXTENSION_MINIMUM = {"minimax/h3-max/extend-video": 0.25, "minimax/h3-max-turbo/extend-video": 0.025}


def apply_video_quote_pricing(model_id, pricing):
    q = VIDEO_QUOTE_PER_SECOND.get(model_id)
    p = _dict(pricing)
    if not q or video_pricing_has_duration_rate(p):
        return p
    if model_id in _EXTENSION_MINIMUM and (
            p.get("minimum") != _EXTENSION_MINIMUM[model_id] or _first(p.get("currency"), "USD") != "USD"
            or p.keys() - {"currency", "minimum", "note"}):
        return p
    out = dict(p)
    out.update(q)
    return out


def video_price_fields(params, fields):
    """Price the switch spelling the model receives. A model without a duration parameter bills its own length."""
    pp = params or {}
    if not fields:
        return fields
    saved = _opts(fields)
    named = with_named_switch(Described(pp, {}), saved)
    if named is not saved:
        fields = dict(fields, modelOpts=named)
    dur = fields.get("duration")
    if dur is None or dur == "" or pp.get("duration") or pp.get("seconds"):
        return fields
    out = dict(fields)
    out["duration"] = ""
    return out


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


def _is_switch(d):
    return isinstance(d, dict) and d.get("type") in ("switch", "boolean")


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

    def audio_key(k):
        return (SOUND_SWITCH.search(k) and not _AUDIO_NEG.match(k)
                and not (ctx.get("without_sound_names") and _SOUND_NAME_RE.match(k)))

    explicit = False
    for key, val in opts.items():
        if val is None or (isinstance(val, str) and js_trim(val) == ""):
            continue
        key = str(key)
        if audio_key(key):
            if _is_on(val):
                return True
            if _is_switch(pp.get(key)):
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
        if not _is_switch(desc):
            continue
        key = str(key)
        if not audio_key(key):
            continue
        defv = defaults.get(key) if defaults.get(key) is not None else desc.get("default")
        return _is_on(defv)
    return False


# Source-video billing is distinct from a requested output duration. Never use
# maximum_seconds (an input limit) or the node's legacy five-second default as money.
def _input_video_price_fields(pricing, fields, source, measured_seconds):
    if _dict(pricing).get("unit") != "input_video_second":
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
    if f.get("sourceJob") in LTX_SOURCES:
        return ltx_second_rate(p, f, _dict(c.get("sp")))
    pp = _dict(c.get("params"))
    # Some prices go by the size of the clip. It shows only when the run measures it, so 1080p is counted, whatever size is
    # set.
    sides = p.get("per_second_by_output_short_side")
    by_size = _dict(sides if _truthy(sides) else p.get("per_second_by_input_short_side")).get("up_to_1080")
    if by_size is None:
        by_size = _dict(p.get("per_second_by_input_pixel_count")).get("up_to_2073600")
    if by_size is not None:
        _guess("the price follows the size of the clip, which is not known, so 1080p is priced")
        return _num(by_size)
    res = (f.get("resolution") or _opts(f).get("resolution")
           or (_dict(pp.get("resolution")).get("default") if pp.get("resolution") else None)
           or _dict(c.get("defaults")).get("resolution") or p.get("default_resolution"))
    rates = p.get("per_second_by_output_resolution")
    rate = _num(_key(rates, res)) if isinstance(rates, dict) else None
    return rate if rate is not None and rate >= 0 else None


# ---- video ---------------------------------------------------------------------

def video_unit_usd(pricing, fields, audio_ctx=None, node_type=None, image_inputs=0, end_frame=False):
    """USD for one video request.

    A video run bills a higher tier when references are wired or the model's
    audio switch is on. The audio switch and the job ride in
    ``fields["modelOpts"]``. ``fields`` also counts the wired references
    (video_ref_counts) and says whether a source ``clip`` is wired.
    ``audio_ctx`` is ``{"params", "defaults", "sp"}`` from the catalog's
    supported_parameters: an untouched switch uses that default instead of
    assuming audio off.
    """
    p = pricing or {}
    f = fields or {}
    opts = _opts(f)
    audio_on = video_audio_on(f, audio_ctx)
    ref_count = f.get("refs") or 0
    ref_on = (ref_count > 0 or (f.get("ref_videos") or 0) > 0
              or bool(re.search("reference", js_string(opts.get("mode") or ""), re.I)))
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
    # "multiplied by high_fps_multiplier unless fps is a number at or below high_fps_threshold".
    # frame_limited_billing counts it by itself.
    if _finite(usd) and p.get("high_fps_multiplier") is not None and _billing_rule(p) != FRAME_LIMIT_BILLING:
        fps = _num(_first(f.get("fps"), opts.get("fps"), opts.get("frames_per_second"), p.get("default_fps")))
        limit = _num(p.get("high_fps_threshold"))
        if not (fps is not None and fps <= (30 if limit is None else limit)):
            m = _num(p.get("high_fps_multiplier"))
            usd *= 1 if m is None else m
    if _finite(usd):
        usd += _video_fees_usd(p, f, image_inputs)
    return _video_minimum_usd(p, f, usd)


def _video_fees_usd(p, f, image_inputs):
    """Charges on top of the seconds: a fee per request (CopyCat), per input image
    sent (Grok Imagine), and for reference pictures (HeyGen, MiniMax H3)."""
    # Grok Imagine 1.5 names the fee of a reference by itself.
    named = _dict(p.get("reference_mode")).get("per_reference_image") is not None
    inputs = image_inputs + (0 if named else f.get("ref_images") or 0)
    return ((_num(p.get("fixed_per_request")) or 0) + (_num(p.get("image_input_fee")) or 0) * inputs
            + video_ref_fee_usd(p, f))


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


_MODE_TABLES = {"text_to_video": "text_mode", "image_to_video": "image_mode",
                "reference_to_video": "reference_mode", "video_edit": "reference_mode"}


def _mode_rates(p, task):
    """Rates listed per request mode (Grok Imagine 1.5, MiniMax H3 Max), or None.
    The clip of a video edit is a reference."""
    table = p.get(_MODE_TABLES.get(task))
    return table if isinstance(table, dict) and table.get("per_second") is not None else None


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


def _video_job(opts):
    """The job that the model options name, as text."""
    return js_string(_first(opts.get("mode"), opts.get("task"), ""))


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
        (r"source_video|input_video|video_input|reference_video|video_reference",
         sends_video or (req.get("ref_videos") or 0) > 0),
        (r"without_audio", not req.get("audio_on")),
        (r"(?:^|_)with_audio|audio_(?:surcharge|addons|fee|multiplier)", req.get("audio_on")),
        (r"first_last_frame", bool(req.get("end_frame"))),
        # Lists that price the clip of an edit call it a reference video.
        (r"reference|(?:^|_)refs?(?:_|\Z)", req.get("ref_on") or (
            req.get("node_type") == "vedit" and re.search(r"reference_video|video_reference|^reference_mode\Z", k))),
        (r"reference_image", (req.get("ref_images") or 0) > 0),
        (r"^text_mode\Z|text_to_video", req.get("task") == "text_to_video"),
        (r"^image_mode\Z|image_to_video", req.get("task") == "image_to_video"),
        (r"lora", req.get("lora_on")),
        (r"edit|extend|motion_control|upscale|lipsync|dubbing", sends_video),
        (r"video_extend", "extend" in req["job"]),
        (r"motion_control", "motion" in req["job"]),
        (r"talking_avatar", "avatar" in req["job"]),
        (r"^lipsync\Z", False),      # the prices of another job: video_job_row gives a lip-sync its own
        # PixVerse C1 bills start + end frame requests as transitions.
        (r"transition", sends_video or bool(req.get("end_frame"))),
        # A request mode with its own table (Grok Imagine 1.5 text_mode) is not billed the top-level rates.
        (r"^per_second", not req.get("own_mode_table")),
    )
    return all(ok or not re.search(rx, k) for rx, ok in rules)


_TIER_ALIASES = {"std": "standard"}
_TASK_WORD_RE = re.compile(r"(?:^|_)(?:text_to_video|image_to_video|reference_to_video|reference_video"
                           r"|video_reference|reference|video_edit|with_audio|without_audio)(?=_|\Z)")
_NAMED_RATE_RE = re.compile(r"(.+?)_per_second(?:_by_resolution)?")
_LIMIT_WORD_RE = re.compile(r"(?:^|_)(?:min|minimum|max|maximum)(?:_|\Z)")


def _rate_tables(p):
    """The rate tables split by quality tier and by task, and the tier each one bills."""
    named = []
    for k in list(p.keys()):
        m = _NAMED_RATE_RE.fullmatch(str(k))
        if m and not _LIMIT_WORD_RE.search(m.group(1)):
            named.append((m.group(1), (lambda k=k: p[k])))
    nested = p.get("rates_per_second")
    if isinstance(nested, dict):
        for k in list(nested.keys()):
            named.append((str(k), (lambda k=k: nested[k])))
    return named


def _tier_of(name):
    word = _TASK_WORD_RE.sub("", name).strip("_")
    return _TIER_ALIASES.get(word, word)


def _tier_word(v):
    return _TIER_ALIASES.get(v.lower(), v.lower()) if isinstance(v, str) else None


def _tiered_rate(p, f, req, pick_rate):
    """Rate tables split by quality tier and by task: <tier>_per_second_by_resolution,
    <tier>_<task>_per_second, rates_per_second.<tier>. The run uses the table for
    its task and the tier its request selects: modelOpts first, else the catalog's
    defaults (a select's value, or a switch named after the tier). When the
    request does not single out one table, the dearest is a guess. A value the
    request sends on the catalog's own tier setting (one whose default names a
    tier) that names no tier has no price here: a guess."""
    named = _rate_tables(p)
    tables = [t for t in named if _video_field_applies(t[0], req)]
    if req.get("node_type") == "vedit":
        tables = [t for t in tables if "video_edit" in t[0]] or tables
    if not tables:
        return None
    for _name, table in named:
        table()   # read: the request decided about each table
    tiers = list(dict.fromkeys(_tier_of(n) for n, _t in tables))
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
    for k, v in _opts(f).items():
        k = str(k)
        base = sources[1].get(k)
        if base is None:
            base = p.get("default_mode") if k == "mode" else (p.get("default_variant") if k == "variant" else None)
        dflt = _tier_word(base)
        if dflt and dflt in tiers and _tier_word(v) not in tiers and (not is_unset(v) or _sent_as_written(v)):
            _guess('the catalog lists no price for "%s"' % v if isinstance(v, str)
                   else "the catalog lists no price for the %s the run sends" % k)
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
    picked = [t for t in tables if _tier_of(t[0]) == chosen] if chosen else tables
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
        mx, least = _num(p.get("maximum_seconds")), _num(p.get("minimum_billable_seconds"))
        if not _gt(seconds, 0) or (mx is not None and seconds > mx) or rate is None:
            return None
        return (max(least, math.ceil(seconds)) if _gt(least, 0) else seconds) * rate
    dur = pick_dur(p, raw, f)
    if f.get("sourceJob"):
        return video_source_usd(p, f, dur, _dict(audio_ctx).get("sp"))
    if p.get("unit") == "USD/source_video_second":
        return None   # a generation step has no source to measure
    frame_bill = frame_limited_billing(p, f, dur)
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
    clip, ref_videos = bool(f.get("clip")), f.get("ref_videos") or 0
    if (ref_on or clip) and _dict(p.get("reference_mode")).get("per_1000_extra_reference_tokens") is not None:
        _guess("the catalog bills large references by tokens, which the estimate does not count")
    v = video_job_usd(p, f, bill_dur, clip)
    if v is not None:
        # read: the job's own rate supersedes the plain one
        p.get("per_second_by_resolution")
        p.get("output_per_second")
        return v
    # Wan 2.7: a reference request also bills reference seconds.
    bill_dur += _mode_billing_seconds(p, node_type, ref_on)
    tier_res = frame_bill["resolution"] if frame_bill else res

    def rp(m):
        return pick_by_res(m, tier_res, def_res)

    req = {"node_type": node_type, "ref_on": ref_on, "ref_images": f.get("ref_images"), "ref_videos": ref_videos,
           "job": _video_job(_opts(f)), "audio_on": audio_on, "lora_on": video_lora_on(f),
           "task": _video_task(node_type, ref_on), "sp": (audio_ctx or {}).get("sp")}

    # FLUX.3 nested quality × mode × resolution (a catalog shape the editor
    # chip prices this way).
    if _is_flux3(p):
        v = _flux3_rate(p, f, rp)
        if v is not None:
            return v * bill_dur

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
        sizes = p.get("megapixels_by_resolution")
        mp = rp(sizes)
        # With a clip or a reference beside the prompt, "auto" is the size of that source.
        if mp is not None and _first(res, def_res) == "auto" and (
                node_type == "vedit" or ref_on or re.search("hdr|extend", js_string(opts.get("mode")), re.I)):
            _guess("the size follows the source, which is not measured")
            mp = _jmax(*(_num(v) or 0 for v in sizes.values()))
        fps = _num(_first(f.get("fps"), opts.get("frames_per_second"), opts.get("fps"),
                          p.get("default_frames_per_second"))) or 24
        # LTX generates the terminal frame as well as duration × FPS frames.
        frames = _round(dur * fps) + 1
        premium = (opts.get("mode") == "hdr" or video_lora_on(f)
                   or any(js_trim(js_string(opts.get("lora_url_%d" % i) or "")) for i in (1, 2, 3)))
        rate = _num(p.get("hdr_or_lora_per_megapixel") if premium else p.get("per_megapixel"))
        if mp is not None and rate is not None:
            return rate * _ceil(frames * mp)
        return None
    # The top-level rates describe the modes without a table of their own.
    mode_table = _mode_rates(p, req["task"])
    if mode_table:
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
        if clip:
            _guess("the catalog bills the frames of a clip, and how many it has is not known")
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

    # Newer entries name each rate after what it covers. A source clip or a reference clip has its own.
    def listed():
        if clip and not re.search("rate x output seconds", js_string(p.get("billing")), re.I):
            guess_clip_length()
        refs = (f.get("refs") or 1) if ref_on or _has_authored_video_refs(_opts(f)) else 0
        return video_listed_usd(p, f, bill_dur, audio=audio_on, image=node_type == "ivideo", video=clip, refs=refs,
                                ref_videos=ref_videos)

    names_clip = (any(re.search("(?:reference|source|input)_video", str(k)) for k in p)
                  or re.search(r"\(source-video seconds", js_string(p.get("billing")), re.I))
    if names_clip and (clip or ref_videos > 0):
        v = listed()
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
    v = listed()
    if v is not None:
        return v
    v = generic_scan_usd(p, bill_dur, tier_res)
    # Gemini Omni 1.2: the provider holds this amount and gives back what the run did not use.
    held = _num(p.get("reservation_usd"))
    return max(v or 0, held) if _gt(held, 0) else v


def _is_flux3(p):
    return bool(p.get("full_per_second_by_mode_and_resolution") or p.get("draft_per_second_by_mode"))


def _flux3_rate(p, f, rp):
    """FLUX.3: quality (full, draft, enhance) × mode (standard, extend) × resolution."""
    opts = _opts(f)
    q = str(opts.get("quality") if opts.get("quality") is not None else "full").lower()
    # A clip that goes on or is edited, or a mode or task that names extending, bills the extend rates.
    if f.get("clip"):
        guess_clip_length()
    extend = (f.get("clip")
              or any(re.search("extend", str(opts.get(key) or ""), re.I) for key in ("mode", "task")))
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
        _guess("the catalog lists no %s rate" % mode_key)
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
    # The full context selects both rates. Only billed input tokens have a ceiling.
    cap = pricing.get("max_billable_prompt_tokens")
    if isinstance(cap, str) and not re.fullmatch(r"[0-9]+", js_trim(cap)):
        cap = None
    limit = _num(cap)
    billed = min(tin, limit) if limit is not None and limit >= 0 and limit.is_integer() else tin
    return ((pin or 0) * billed + (pout or 0) * tout) / 1e6 + (request or 0)


def audio_unit_usd(pricing, chars=None, seconds=None, by_length=False, *, utf8=False):
    """USD for one audio request. ``by_length``: a per_minute price bills the
    whole minutes of the length. Without a known length it stays one minute or
    the minimum."""
    p = pricing or {}
    c = EST["ttsChars"] if chars is None else chars
    secs = seconds if (seconds is not None and math.isfinite(seconds)) else EST["audioSeconds"]
    rate = "per_thousand_utf8_bytes" if utf8 else "per_thousand_chars"
    if p.get(rate) is not None:
        cost = (_num(p.get(rate)) or 0) * (c / 1000.0)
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
        return (_num(p.get("per_minute")) or 0) * max(EST["sttMinutes"], (least or 0) / 60.0,
                                                      math.ceil(secs / 60.0) if by_length else 0)
    return None


def _audio_duration_default(params, low, high):
    """A declared duration default, when an omitted length is not automatic."""
    duration = _dict(params.get("duration"))
    value = _num(duration.get("default"))
    if _dict(params.get("duration_seconds")).get("automatic_when_omitted") is True or not _gt(value, 0):
        return None
    lo, hi = _first(_num(duration.get("min")), low, 0), _first(_num(duration.get("max")), high, math.inf)
    return value if lo <= value <= hi else None


def _multiplier_param(pricing):
    """The request key a per-sample price multiplies by. A catalog may instead
    describe the count inline: num_samples: {min, max, default}."""
    p = pricing or {}
    mp = p.get("multiplier_parameter")
    if isinstance(mp, str) and mp:
        return mp
    return "num_samples" if isinstance(p.get("num_samples"), dict) else None


def _sample_count(pricing, model, sent, whole=False):
    """Models that bill per sample (Mirelo SFX: num_samples, default 2) multiply
    the price by the count the request sends, else the catalog default, within
    the catalog's range. ``sent`` is what the runner sends: the step's own
    settings and its free-form ones."""
    p = pricing or {}
    param = _multiplier_param(p)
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
    number = _num if whole else _sent_num
    n = number(sent[param]) if (isinstance(sent, dict) and param in sent) else None
    if n is None:
        n = dflt
    if n is None:
        _guess("the catalog bills per %s but names no default" % param)
        n = 1 if hi is None else hi
    if whole and not float(n).is_integer():
        _guess(f"{param} {js_string(n)} is not a whole number of samples")
        n = hi if hi is not None else math.ceil(n)
    # A count outside the catalog's range may be refused or clamped by the provider: price the most it can bill.
    if n < lo or (hi is not None and n > hi):
        _guess("%s %s is outside the catalog's range" % (param, js_string(n)))
        n = hi if hi is not None else max(n, lo)
    return n


# ---- free-form settings -------------------------------------------------------------

# Free-form settings go out as written, after the step's own: a video or 3D
# step's modelOpts, an image step's modelOpts (less the keys
# image_nodes.image_model_opts keeps for the request itself), a Music, Speech or
# Remix step's extraJson (less the song counts the runner drops). The pricing
# reads some of their keys (a length, a resolution, an audio switch, a tier, a
# sample count). A key whose name matches one of the patterns below makes the
# item a guess where it can change the price: a model other than the step's (or
# a version of it), a count of outputs, media (a link, an inline file, a list of
# them), a LoRA, another name for a length or a size, or text in place of a
# char-priced prompt. In loose mode a key under any other name is not read, and
# the catalog's price stands. Names cannot list every key a provider bills by,
# so strict mode leaves every step that sends free-form settings unpriced
# (_sends_free_form).

def _snake_key(k):
    k = k if isinstance(k, str) else js_string(k)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", k).replace("-", "_").lower()


_OUTPUTS = (r"(?:images?|outputs?|videos?|samples?|generations?|results?|variations?|clips?|songs?|tracks?"
            r"|audios?|candidates?)")
# A cap on the outputs (max_images) counts too: a provider that makes a set bills each one it makes.
_COUNT_KEY_RE = re.compile(
    r"^(?:n|num|count|number|samples|batch|batch_size|batch_count|copies|quantity|variations|generations|outputs)\Z"
    r"|^(?:n|num|number|count|max)_(?:of_)?{0}(?:_per_(?:prompt|request|run))?\Z"
    r"|^{0}_(?:count|num|per_(?:prompt|request|run))\Z".format(_OUTPUTS))
_MODEL_ALIAS_RE = re.compile(r"^model_(?:version|id|name)\Z")
# A lower or upper bound on the length (min_duration, max_duration) can set the
# length too, and so can an end time or a cap on the tokens an audio model makes.
_LENGTH_KEY_RE = re.compile(r"(?:^|_)(?:duration|seconds|secs?|length|frames|frame_count)(?:_|\Z)"
                            r"|^(?:time|len|end_time|stop_time|max_(?:new_|output_)?tokens)\Z")
_NOT_LENGTH_KEY_RE = re.compile(r"per_second|fps|frames_per|step")


def _is_length_key(k):
    n = _snake_key(k)
    return bool(_LENGTH_KEY_RE.search(n)) and not _NOT_LENGTH_KEY_RE.search(n)


# The lengths a sent length may be read as. A number, or text a number can
# hold, is that length. Other text, a list or True goes out as written, and a
# provider may read it as any length: its leading number ("1000s" as 1000 s)
# and a far length (_FAR_SECONDS, or ``far``) stand for those readings.
_FAR_SECONDS = 86400


def _length_readings(v, far=_FAR_SECONDS):
    if _is_number(v):
        return [js_number(v)]
    if isinstance(v, str) and js_trim(v) != "" and math.isfinite(js_number(v)):
        return [js_number(v)]
    if is_unset(v) and not _sent_as_written(v):
        return []
    lead = js_parse_float(v) if isinstance(v, str) else math.nan
    return ([lead] if math.isfinite(lead) else []) + [far]


_MEDIA_KEY_RE = re.compile(r"(?:^|_)(?:images?|videos?|audios?|refs?|references?|frames?|elements?|keyframes|urls?)"
                           r"(?:_|\Z)|(?:image|video|audio|data)_?url")
_TEXT_KEY_RE = re.compile(r"^(?:input|prompt|text|style|lyrics|script|transcript)\Z")
_IMAGE_SIZE_KEY_RE = re.compile(
    r"^(?:resolution|image_size|output_size|width|height|image_width|image_height|output_width|output_height"
    r"|output_resolution|megapixels?|quality|image_quality|output_quality|aspect_ratio|aspect|scale|scale_factor"
    r"|upscale|upscale_factor)\Z")
# An aspect ratio or a scale sets the size an image is made at, which matters only where sizes bill differently.
_IMAGE_SHAPE_KEY_RE = re.compile(r"^(?:aspect_ratio|aspect|scale|scale_factor|upscale|upscale_factor)\Z")
_VIDEO_SIZE_KEY_RE = re.compile(r"^(?:size|video_size|image_size|output_size|width|height|megapixels?"
                                r"|output_resolution|target_resolution)\Z")
# A quality or an upscale may make the provider bill another resolution
# (some entries even name their resolution setting "quality").
_VIDEO_RES_KEY_RE = re.compile(r"^(?:quality|video_quality|video_resolution|upscale|upscale_factor|scale"
                               r"|scale_factor)\Z")
# White space as JavaScript's \s reads it (see _WS).
_SPACE = re.escape(_JS_SPACE)
_LINK_RE = re.compile(r"^[%s]*(?:https?:|data:|blob:)" % _SPACE, re.I | re.ASCII)
_LISTED_TEXT_RE = re.compile(r"^[{0}]*[\[{{][{0}]*[^{0}\]}}]".format(_SPACE))


def _is_link(v):
    return isinstance(v, str) and bool(_LINK_RE.search(v))


def _carries_media(v):
    """A value that carries media: a link or inline file, a list written as text,
    or a list or dict that is not empty."""
    if isinstance(v, str):
        return bool(_LINK_RE.search(v) or _LISTED_TEXT_RE.search(v))
    return isinstance(v, (list, dict)) and len(v) > 0


def _free_form_guesses(opts, where, c):
    """Guesses for the free-form keys a request sends (see above). ``c`` says
    what matters for this step: ``model`` (the step's own), ``handled`` (keys
    the pricing reads), ``count_param``, ``length_matters``, ``size_re`` and
    ``consumed``, ``media`` and ``lora`` (whether a key still goes out), and
    ``text_matters``. Only a dict is merged into a request (video_nodes._submit,
    audio_nodes.audio_params), so nothing else is read."""
    if not isinstance(opts, dict):
        return
    handled = c.get("handled") or ()
    for k, v in opts.items():
        k = k if isinstance(k, str) else js_string(k)
        if k in handled:
            continue
        n = _snake_key(k)
        if k == "model":
            if "model" in c and not _strict_eq(v, c["model"]):
                _guess("the run sends the model %s names, not the step's" % where)
            continue
        if _MODEL_ALIAS_RE.search(n):
            if (not is_unset(v) or _sent_as_written(v)) and not _strict_eq(v, c.get("model")):
                _guess("the run sends a model version from %s, which the estimate does not price" % where)
            continue
        if "lora" in n:
            lora = c.get("lora")
            if lora and (_is_link(v) or (isinstance(v, (list, dict)) and _carries_media(v))) and lora(k):
                _guess("the run sends a LoRA from %s, which the estimate does not price" % where)
            continue
        if _COUNT_KEY_RE.search(n) and k != c.get("count_param"):
            if v is not None and not (isinstance(v, str) and v in ("", "1")) and not (_is_number(v) and v == 1):
                _guess("the run sends a count of outputs from %s, which the estimate does not price" % where)
            continue
        if c.get("length_matters") and _is_length_key(k):
            if not is_unset(v) or _sent_as_written(v):
                _guess("the run sends a length from %s under another name, which the estimate does not price" % where)
            continue
        size_re = c.get("size_re")
        if size_re is not None and size_re.search(n):
            consumed = c.get("consumed")
            if (not is_unset(v) or _sent_as_written(v)) and not (consumed and consumed(k, v)):
                _guess("the run sends a size or quality from %s, which the estimate does not price" % where)
            continue
        media = c.get("media")
        if media and (_is_link(v) or (_MEDIA_KEY_RE.search(n) and _carries_media(v))) and media(k):
            _guess("the run sends media from %s, which the estimate does not count" % where)
            continue
        if c.get("text_matters") and _TEXT_KEY_RE.search(n) and isinstance(v, str) and js_trim(v):
            _guess("the run sends text from %s in place of the prompt, which the estimate does not count" % where)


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


def image_usd(pricing, size, count, refs=0, opts=None, times=1, plus=0):
    """USD for one image request. ``count`` = images it returns; ``refs`` =
    reference images it sends (an edit's sources). A with-references price and a
    fee per reference beyond the included ones apply per output image. ``times``
    and ``plus``: what the settings do (option_cost)."""
    p = pricing or {}
    opts = _dict(opts)
    per = p.get("per_image") if isinstance(p.get("per_image"), dict) else {}
    # Riverflow: the prices of another version stand under its name.
    version = js_string(opts.get("version"))
    if opts.get("version") is not None and version in untracked(p):
        own = _dict(p[version]).get("per_image")
        per = own if isinstance(own, dict) else per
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
    if times != 1 or plus:
        v = round_half_up((v * times + plus) * 1e6) / 1e6
    if refs > 0:
        extra_by_res = p.get("extra_reference_image_per_output_by_resolution")
        if isinstance(extra_by_res, dict):
            extra = _image_price(extra_by_res, size)
        else:
            extra = _num(p.get("extra_reference_image_per_output"))
        if extra is not None:
            included = _num(p.get("included_reference_images"))
            v += extra * max(0, refs - (included or 0))
    if js_string(opts.get("enable_web_search")) == "true":      # paid on top
        v += _num(p.get("web_search_per_call")) or 0
    return v * (count or 1)


def _image_ref_count(node, model, wiring):
    """Source images an Edit sends: image, image2, … (the first may come from an
    input rather than a wire), at most as many as the model takes, as
    image_nodes.run_edit cuts them. Inpaint sends its one source; Image sends none.
    """
    from .catalog import image_limit
    ntype = _ntype(node)
    if ntype == "inpaint":
        return 1
    if ntype != "edit":
        return 0
    at = wiring.pictures_at(node, model, EDIT_IMG_RE)
    return min(sum(at.values()) + ("image" not in at), image_limit(model, "max_input_images"))


# ---- 3D ---------------------------------------------------------------------------------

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


# Meshy T3 bills one of nine variants based on texture and motion. Topology,
# polycount, PBR maps and export formats don't add to the price. Any other key
# stays on the conservative fallback in _model3d_options_price.
_MESHY_T3_FIELDS = frozenset((
    "topology", "target_polycount", "auto_polycount", "should_texture", "texture_model",
    "texture_resolution", "enable_pbr", "texture_prompt", "pose_mode", "target_formats",
    "enable_rigging", "rigging_height_meters", "skeleton_template", "include_fingers",
    "enable_animation", "animation_action_id", "enable_prompt_expansion"))


def _meshy_t3_price(model, opts):
    opts = {} if opts is None else opts
    by = _dict(model.get("pricing")).get("per_run_by_variant")
    if not isinstance(opts, dict) or not _MESHY_T3_FIELDS.issuperset(opts) or not isinstance(by, dict):
        return None
    sp = _dict(model.get("supported_parameters"))
    defs, params = _dict(sp.get("defaults")), _dict(sp.get("parameters"))

    def pick(key):
        return opts[key] if key in opts else _first(defs.get(key), _dict(params.get(key)).get("default"))

    textured, size = pick("should_texture"), pick("texture_resolution")
    rig, animation = pick("enable_rigging"), pick("enable_animation")
    if not all(isinstance(v, bool) for v in (textured, rig, animation)) or (animation and not rig):
        return None
    if not textured:
        surface = "geometry"
    elif size in ("2k", "4k"):
        surface = "textured-2k-4k"
    elif size == "8k":
        surface = "textured-8k"
    else:
        return None
    return _num(by.get("%s:%s" % (surface, "animated" if animation else "rigged" if rig else "static")))


def _model3d_variant_price(model, fields):
    """The variant that the options pick, for the models whose variant names are known.
    Labels on other models must not be guessed from unrelated option values."""
    if model.get("id") == "meshy/t3-preview":
        price = _meshy_t3_price(model, _dict(fields).get("modelOpts"))
        if price is None:
            _guess("the catalog has no matching Meshy T3 texture and motion price")
        return price
    # TRELLIS.2 publishes an explicit resolution tier and a 4K-texture surcharge tier.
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


def _model3d_input_price(model, node, wiring):
    """Variant tables keyed "<input>:<quality>" (Tripo P1: text:standard, image:standard)
    are priced for the input the run sends: two or more wired views are multiview,
    a wired or stored image is image, else text. The quality part is the catalog
    default, or a modelOpts value naming one. A model with no variants for that
    input falls back to per_run.

    The runner sends views only as _model3d_inputs says; else the one image, and
    that only to a model that takes images. Where that differs from what is wired, the dearer
    of the two inputs is a guess. A wired input with no variant of its own was
    priced as the run price (per_run, or the dearest variant), so that price
    still stands where it is the dearer."""
    p = model.get("pricing") or {}
    by = p.get("per_run_by_variant")
    if not isinstance(by, dict):
        return None
    keys = [str(k) for k in by.keys()]
    if not any(re.match(r"(?:text|image|multiview):", k) for k in keys):
        return None
    f = _fields(node)
    sends = _model3d_inputs(model, node, wiring)
    if sends["mesh_goes"] and not sends["mods"]["mesh"]:
        _guess("the catalog does not say that this model takes the mesh that the run sends")
    views = sends["views"]
    if views > 1:
        wired = "multiview"
    elif views:
        wired = "image"
    else:
        wired = "text"
    if not sends["mods"]["image"] or wired == "text":
        inp = "text"
    else:
        inp = "multiview" if sends["views_go"] else "image"
    if inp == wired:
        return _model3d_input_table(model, f, inp)
    sent = _model3d_input_table(model, f, inp)
    as_wired = _quietly(lambda: _model3d_input_table(model, f, wired))
    if as_wired is None and sent is not None:
        def run_price():
            v = _model3d_options_price(model, f)
            return v if v is not None else _model3d_run_price(p, False)
        run = _quietly(run_price)
        if run is None or run == sent:
            return sent
        _guess("the run does not send every wired input to this model")
        return max(sent, run)
    if as_wired is None or (sent is not None and as_wired <= sent):
        return sent
    _guess("the run does not send every wired input to this model")
    return as_wired


def _model3d_inputs(model, node, wiring):
    """What the 3D runner does with the wired inputs (model3d_request.py): a
    wired mesh goes out unless the model is known to take none, after modelOpts, so
    it replaces a saved model_url. Views go out as one list only to a model
    that takes images and lists such an input, and beside a wired mesh only under
    a key made for that. The list replaces every saved image key. Else one image goes
    out, before modelOpts, so a saved image key stays. A text wire into the
    model port picks the model (graph.feeds_input); it is no mesh."""
    at, spec = wiring.pictures_at(node, model, EDIT_IMG_RE), model3d_views(model)
    if "image" not in at and js_trim(js_string(_fields(node).get("image") or "")):
        at["image"] = 1     # a wire replaces the stored one
    views = sum(at.values())
    if views > len(at):     # of a list goes out what fits
        views = min(views, spec.max)
    mods = model3d_input_mods({"model3d": [model]}, model.get("id"))
    step = _as_step(node)
    mesh_goes = mods["mesh"] is not False and any(
        wire.to_port == "model" and feeds_input(step, wire, wiring.node(wire.from_node))
        for wire in map(_as_link, wiring.into(node)))
    views_go = (mods["image"] and spec is not None and views > 1 and spec.min <= views <= spec.max
                and (not mesh_goes or spec.key == BESIDE_MESH_KEY))
    return {"views": views, "mods": mods, "mesh_goes": mesh_goes, "views_go": views_go,
            "view_key": spec and spec.key}


def _model3d_input_table(model, f, inp):
    p = model.get("pricing") or {}
    by = p.get("per_run_by_variant")
    keys = [str(k) for k in by.keys()]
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


def _lipsync_audio_seconds(node, wiring, port="audio", *, measured=None):
    """Whole voice seconds and their certainty. A held file or cut takes precedence over saved duration."""
    src = wiring.source(node, port)
    if src is None:
        return Length(None, False)
    seconds, known = measured or length_of(_as_step(src), wiring)
    ts = wiring.source(src, "prompt")
    txt = ""
    if ts is not None:
        out = ts.get("out") if isinstance(ts, dict) else None
        if isinstance(out, dict) and isinstance(out.get("text"), str) and out.get("text"):
            txt = out["text"]
        elif _ntype(ts) == "text":
            txt = _fields(ts).get("text") or ""
    return Length(avatar_audio_est_seconds(src, txt, seconds), known)


def _avatar_track(node, wiring):
    """Measured audio, including an inline file sent by a known Text or Choice."""
    voice = known_text(node, wiring, "audio")
    if is_data_url(voice):
        seconds = held_seconds(voice)
        return Length(seconds, seconds is not None)
    return length_of(wiring.before(node, "audio"), wiring)


def _vibemv_usd(pricing, params, resolution, track):
    """VibeMV publishes the rates in resolution labels and its time window on audio_url.
    The reduced catalog keeps only the choices and minimum, so check that shape before
    applying the reviewed rates. Check the actual track length before rounding the bill."""
    rates = {"720p": 0.06, "1080p": 0.09}
    if (not track.known or track.seconds is None or not 10 <= track.seconds <= 360
            or pricing.get("currency") != "USD" or pricing.get("minimum") != 0.60
            or pricing.keys() - {"currency", "minimum", "note", "per_second_by_resolution",
                                 "default_duration", "default_resolution"}
            or pricing.get("per_second_by_resolution", rates) != rates
            or pricing.get("default_duration", 10) != 10 or pricing.get("default_resolution", "720p") != "720p"
            or _dict(params.get("audio_url")).get("required") is not True):
        return None
    rate = rates.get(js_string(resolution))
    options = _dict(params.get("resolution")).get("options")
    if rate is None or not isinstance(options, list):
        return None
    selected = next((o for o in options if _dict(o).get("value") == resolution), None)
    if not selected or selected.get("label") not in (None, f"{resolution} (${rate:.2f}/second)"):
        return None
    return math.ceil(track.seconds) * rate


def _fabric_usd(node, wiring, pricing, version, resolution):
    """Fabric bills started audio seconds at the selected version's rates."""
    rates = _dict(version.get("per_second_by_resolution"))
    rate = _num(rates.get(resolution)) if isinstance(resolution, str) else None
    least, most = _num(version.get("minimum_billable_duration")), _num(version.get("maximum_duration"))
    if (not _gt(rate, 0) or not _gt(least, 0) or not _gt(most, 0) or most < least
            or pricing.get("unit") != "USD/input_audio_second"):
        return None
    # The model-wide rates duplicate the default version's table.
    base = _dict(pricing.get("versions")).get(js_string(pricing.get("default_version")))
    default_rates, listed = _dict(base).get("per_second_by_resolution"), pricing.get("per_second_by_resolution")
    if listed is not None and default_rates and listed != default_rates:
        return None
    actual = _avatar_track(node, wiring)
    seconds = actual.seconds
    if not actual.known:
        seconds = _lipsync_audio_seconds(node, wiring, measured=actual).seconds
        _guess("the price follows the length of the voice, which is not known")
    if seconds is None or not 0 < seconds <= most:
        return None
    return max(least, math.ceil(seconds)) * rate


def _source_seconds(node, wiring, *ports):
    """(length, known) of the sound or the clip that the step before hands on. The length is
    None when that step has none. The first port with a wire counts, as in the run."""
    return length_of(wiring.before(node, *ports), wiring)


def _lists_a_length(m):
    """Whether the catalog says that this video model takes a length."""
    dims = _dict(_dict(m.get("supported_parameters")).get("parameters"))
    return (_truthy(dims.get("duration")) or _truthy(dims.get("seconds"))
            or isinstance(_dict(untracked(m.get("pricing"))).get("supported_durations"), list))


# ---- video request shape ------------------------------------------------------------------

_VideoRun = namedtuple("_VideoRun", "entry ports job_opts counts hears")


def _video_run(node, model, wiring):
    """What the wires of a video step make of its request (video_reference.py)."""
    ntype = _ntype(node)
    entry = video_entry({"video": [dict(model, pricing=untracked(model.get("pricing")))]}, model.get("id"))
    at = wiring.pictures_at(node, model, re.compile("."))
    ports, each = list(at), [port for port, count in at.items() for _ in range(count)]
    job_opts = video_job_opts(ntype, entry, _opts(_fields(node)), ports)
    return _VideoRun(entry, ports, job_opts, video_ref_counts(ntype, entry, job_opts, each),
                     video_hears(ntype, entry, job_opts, ports))


def _video_job_of(node, model, wiring):
    """(step, row, open_shots): a video step and its model as the job of the step has them (video_jobs.py). The options
    of another job are gone, and shots that go out in place of the prompt set the length. ``open_shots``: the run
    still has to bring them."""
    ntype, run = _ntype(node), _video_run(node, model, wiring)
    job = video_job_row(ntype, model, run.job_opts)
    if job is not model:
        node = _as_step(node, modelOpts=job_options(model, job, run.job_opts))
    if not shots_for_prompt(ntype, run.entry, run.job_opts, run.ports):
        return node, job, False
    source = wiring.before(node, "multi_prompt")
    shots = sure_text(source, "text", source.fields, bool(wiring.into(source))) if source else UNKNOWN
    shots = None if shots is UNKNOWN else shots
    return with_shot_secs(_as_step(node), run.entry, run.job_opts, shots), job, not shots


def _scored_clip(node, row, wiring):
    """The step whose video a Music step makes a sound for, when its model takes one."""
    return wiring.before(node, "video") if _ntype(node) == "music" and music_file_key(row, "video") else None


_NO_REFS_TEXT_RE = re.compile(r"{0}*(?:\[{0}*\])?{0}*".format(_WS))


def _single_reference_clip(node, wiring, opts):
    """Only the primary video has a measured duration. Extra wires or saved reference lists make the sum unknown."""
    if wiring.ports(node, REF_VIDEO_PORT_RE) or sum(_to(link)[1] == "video" for link in wiring.into(node)) != 1:
        return False
    for key in REF_KEYS["refvideo"]:
        value = opts.get(key)
        if value is None or value == []:
            continue
        if not isinstance(value, str) or not _NO_REFS_TEXT_RE.fullmatch(value):
            return False
    return True


def _saved_video_clips(opts, replaced, edit):
    """A wired list replaces a saved list under that key. Other URLs have no measurable length."""
    names = [*REF_KEYS["refvideo"], "videos", "video_urls"]
    if not edit:
        names.extend(("videoUrl", "videoDataUrl", "video_url"))
    return any(key not in replaced and _saved_video_media(opts.get(key)) for key in names)


def _saved_video_media(value):
    return value is not None and value != [] and not (isinstance(value, str) and _NO_REFS_TEXT_RE.fullmatch(value))


def _voice_wired(node, wiring, port):
    """An empty optional upload is omitted. A writer may still supply a voice."""
    source = next((wiring.step(wire.from_node) for wire in wiring.wires(node) if wire.to_port == port), None)
    if source is None:
        return False
    if source.type == "aupload":
        text = known_text(source, wiring, "audio")
        if text is None:
            if not optional_node(source) and "audio" not in source.fields:
                return True  # An estimate can describe a recording with only its length.
            text = source.fields.get("audio")
    else:
        text = known_text(node, wiring, port)
    return text is UNKNOWN or (isinstance(text, str) and not is_blank(text))


def _voices_fit(node, entry, wiring):
    """Defer the price when a writer can still choose the number of voices."""
    if not _voice_wired(node, wiring, "audio"):
        return False
    pending = known_text(node, wiring, "modelOpts") is UNKNOWN
    selector = VOICE_SELECTORS[entry.id]
    if selector:
        choice = known_text(node, wiring, "modelOpts." + selector)
        if choice is UNKNOWN or (pending and choice is None):
            return False
    return right_voice_fits(entry, _opts(node.fields), _voice_wired(node, wiring, "audio2"), pending_options=pending)


def _video_options_for_quote(node, model, wiring):
    """A known options object replaces the saved one before individual option wires apply."""
    supplied = known_text(node, wiring, "modelOpts")
    if supplied not in (None, UNKNOWN):
        try:
            ready = _as_step(node, modelOpts=wired_field(node, "modelOpts", supplied))
            links = [wire for wire in wiring.wires(node) if option_key(wire.to_port)]
            ready.fields, _ = planned_settings(ready, model["id"], links,
                                               lambda wire: known_text(node, wiring, wire.to_port), {"video": [model]})
            node = ready
        except NanoodleError:
            pass  # As in with_known_settings, leave an unreadable wire to the run.
    opts = _opts(node.fields)
    if pixverse.uses_fal(model["id"], opts):
        prompt = known_text(node, wiring, "prompt")
        if prompt is None:
            prompt = text_field(node, "prompt")
        # A quote may omit the prompt. An unknown writer replaces the stored text, whatever its length.
        media = [wire.to_port for wire in wiring.wires(node) if is_input_port(node, wire.to_port)]
        pixverse.check_fal(node.type, opts, media, None if prompt is UNKNOWN or is_blank(prompt) else prompt)
    return node


def _direct_video_mode(ntype, opts, ports):
    """PixVerse's direct route takes text or one starting frame, with no image or audio references."""
    def selected(value):
        return value.strip(_JS_SPACE).lower() if isinstance(value, str) else value

    if ntype not in ("tvideo", "ivideo") or selected(opts.get("task")) not in (None, "", "generate"):
        return None

    def has(key):
        return _saved_video_media(opts.get(key))

    names = (*REF_KEYS["ref"], *REF_KEYS["refaudio"], "images", "image_urls", "audios", "audio_urls", "audioUrl",
             "audioDataUrl", "last_image")
    if any(has(key) for key in names) or any(re.fullmatch(r"ref(?:audio|video)?[0-9]*|endframe", port) for port in ports):
        return None
    saved = [] if ntype == "ivideo" else [k for k in ("imageUrl", "imageDataUrl", "image", "image_url") if has(k)]
    if len(saved) > 1 or any(not isinstance(opts[k], str) for k in saved):
        return None
    mode = "image-to-video" if ntype == "ivideo" or saved else "text-to-video"
    return mode if selected(opts.get("mode")) in (None, "", "auto", mode) else None


def _timed_video_inputs(node, wiring, fields, ports):
    """Respect the same numeric order and cap as the sender."""
    job = fields["sourceJob"]
    names = sorted((port for port in ports if REF_VIDEO_PORT_RE.fullmatch(port)), key=port_number)[:fields["ref_videos"]]
    if fields["clip"]:
        names.insert(0, "video")
    source = references = 0
    if not output_seconds_only(job):
        for port in names:
            if sum(_to(link)[1] == port for link in wiring.into(node)) != 1:
                return None
            seconds, certain = length_of(wiring.before(node, port), wiring, _num)
            if seconds is None and job == "auto_edit":
                continue
            if not _gt(seconds, 0) or not math.isfinite(seconds):
                return None
            if not certain:
                _guess("the length of an input video is uncertain")
            if job in ("video_inputs", "matching_output", "motion_source") and not float(seconds).is_integer():
                _guess("the catalog does not say how fractional input seconds are rounded")
            if port == "video":
                source = seconds
            else:
                references += seconds
    if not math.isfinite(source + references):
        return None
    return {"inputVideoSeconds": source, "referenceVideoSeconds": references}


def _has_authored_video_refs(options):
    o = _dict(options)
    for key in REF_KEYS["ref"]:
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
    p = _dict(pricing)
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

# The same, said of a clip beside the price: Flux 3.1 in a note, Wan 3.0 reference in its description.
_CLIP_BILLING_RE = re.compile(
    r"(?:input|source|reference)[- ]videos? (?:is|are) billed|second of (?:input|source|reference)[- ]video", re.I)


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


def _listed_lengths(pricing, param):
    """The lengths that a model makes: those of its duration select, else the ones in the pricing block
    (MiniMax Hailuo 2.3 Pro makes 5 s clips and has no duration parameter)."""
    def seconds(listed):
        found = (_num(o.get("value") if isinstance(o, dict) else o) for o in (listed if isinstance(listed, list) else ()))
        return [s for s in found if _gt(s, 0)]
    return seconds(_dict(param).get("options")) or seconds(_dict(pricing).get("supported_durations"))


def _video_request_fields(model, f, node_type, sent, source_job):
    """The resolution, duration and frame rate a video request sends: ``sent``, the
    keys of model_settings.video_settings, else a modelOpts copy, else nothing, and
    the provider bills its default. A shorter length than the parameter's minimum
    is priced at that minimum."""
    sp = _dict(model.get("supported_parameters"))
    pricing = model.get("pricing") if isinstance(model.get("pricing"), dict) else {}
    dims = sp.get("parameters") if isinstance(sp.get("parameters"), dict) else None
    opts = _opts(f)
    # The runner's own test: a blank, False or zero dim is no dim. A duration of
    # 0 is not sent, so the provider bills its default length; it must not be
    # priced as the shortest length the catalog lists.
    blank = is_unset
    out = dict(f, fps=_first(sent.get("fps"), sent.get("frames_per_second")))
    res = sent.get("resolution")
    if res is None and dims and _truthy(dims.get("size")) and not _truthy(dims.get("resolution")):
        # "720p_9:16": a size can name the resolution. It goes out beside no other one.
        tier = re.match("[0-9]+p(?=_)", js_string(_first(sent.get("size"), opts.get("size"))))
        res = tier and tier[0]
    if res is None and dims is None and not blank(f.get("resolution")):
        res = f.get("resolution")
        # Without a parameter list the run's catalog check cannot be mirrored.
        _guess("the catalog does not say whether the run sends the resolution")
    elif res is None and not blank(opts.get("resolution")):
        res = opts.get("resolution")
    elif res is None:
        if _sent_as_written(opts.get("resolution")):
            _guess("the run sends a modelOpts resolution that is not text or a number")
        res = _dict(sp.get("defaults")).get("resolution")
        if blank(res):
            res = _first(pricing.get("default_resolution"), _dict(pricing.get("raw")).get("defaultResolution"))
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
    if (not source_job and not has_d and node_type in ("vedit", "lipsync") and not blank(f.get("duration"))
            and untracked(pricing).get("unit") != "input_video_second"):
        hint = f.get("duration")
    out["duration"] = _first(sent.get("duration"), sent.get("seconds"))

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

    if not blank(f.get("duration")) and out["duration"] is not None and not readable(out["duration"]):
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
    # a guess.
    listed = _listed_lengths(pricing, d_dict)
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


# Under these names a wired picture, clip or sound replaces a saved one (video_nodes._submit).
_VIDEO_OWN_MEDIA = {"image": ("imageDataUrl",), "video": ("videoUrl", "videoDataUrl"), "audio": ("audioUrl", "audioDataUrl")}


def _video_free_form(node, run, wiring, lp, dims0, sent, wire_keys):
    """The check of a video step's modelOpts (_free_form_guesses), to call with
    whether the length matters. Keys that never go out as saved are no media:
    the step's own settings (``sent``), what a wire brings under its own name or
    the model's key (``wire_keys``, from video_sent_keys), and on a video edit the
    background image it replaces with a wired one, and that or the keyframes where its
    entry does not take them (video_nodes.run_vedit)."""
    f, params = _fields(node), run.entry.params
    gone = {*sent, *wire_keys, *(key for port in run.ports for key in _VIDEO_OWN_MEDIA.get(port, ()))}
    if _ntype(node) == "vedit":
        if not _truthy(params.get("background_image")) or wiring.feeds(node, "background"):
            gone.add("background_image")
        if _dict(params.get("keyframes")).get("type") != "array":
            gone.add("keyframes")
    handled = {"seconds" if (dims0 is not None and not _truthy(dims0.get("duration")) and _truthy(dims0.get("seconds")))
               else "duration"}
    if _billing_rule(lp) == FRAME_LIMIT_BILLING:
        handled.add("target_resolution")
    if _ntype(node) == "vedit" and f.get("model") == "openjutsu":
        handled.update(OPENJUTSU_IMAGES)
    # LTX bills the verified video duration and size, with no charge per still.
    if _ntype(node) == "vedit":
        if f.get("model") == "lightricks/ltx-2.5/shot-edit":
            handled.add("keyframes")
        if f.get("model") == "lightricks/ltx-2.5/upscale" and run.job_opts.get("mode") == "layout-to-render":
            handled.update(("keyframes", "reference_image_url"))
    if lp.get("duration_basis") == "max_source_output" and lp.get("reference_photos_free") is True:
        handled.update(("reference_image_urls", "reference_images", "referenceImages"))
    lora_rates = [x for x in lp if re.search("lora", str(x), re.I | re.ASCII)]

    def lora(k):
        # The LTX megapixel rate prices lora_url_1..3; a LoRA row on the node is priced already.
        return not video_lora_on(f) and any(
            not (x == "hdr_or_lora_per_megapixel" and re.fullmatch(r"lora_url_[123]", k)) for x in lora_rates)

    def free_form(length_matters):
        _free_form_guesses(magixx.without_model_override(run.entry.id, _opts(f)), "modelOpts", {
            "model": f.get("model"), "count_param": _multiplier_param(lp), "length_matters": length_matters,
            "size_re": _VIDEO_SIZE_KEY_RE, "handled": handled, "media": lambda k: k not in gone, "lora": lora})
    return free_form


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

def _source_size(node, wiring):
    """(width, height) of the first picture that a step gets, as far as the graph holds it. None for a link or
    a result of another step."""
    ports = wiring.ports(node, EDIT_IMG_RE)
    if ports:
        node = wiring.source(node, min(ports, key=port_number))
        if node is None or _ntype(node) != "upload":
            return None
    return held_size(_fields(node))


def _is_listed_quality(quality, m):
    """Is the listed price the one for this quality? A model that does not declare a quality says nothing about it."""
    listed, asked = row_options(m).get("quality") or {}, js_string(quality)
    values = [option["value"] for option in listed.get("options") or ()]
    if asked not in values:
        return False
    usual = "high" if listed.get("default") is None else listed["default"]
    return not QUALITY_PRICED_RE.search(js_string(m.get("id"))) or (
        usual in values and values.index(asked) <= values.index(usual))


def _image_step_usd(node, m, wiring, size):
    """What one picture step costs with this size."""
    model_id = js_string(m.get("id"))
    pricing, f = m.get("pricing"), dict(_fields(node), size=size)
    count = pictures_asked(_as_step(node), m)
    refs, opts, rows = _image_ref_count(node, m, wiring), _opts(f), block_tariffs(m)
    cost = option_cost(model_id, opts)
    if cost["more"]:
        _guess("a setting in modelOpts costs more than the listed price, and no list says how much")
    if js_string(opts.get("output_format")).lower() == "gif":
        _guess("an animation is billed as one sheet of all its pictures, and no list says what that costs")
    if LORA_PRICED_RE.search(model_id) and video_lora_on(f):
        _guess("the run sends a LoRA, and the catalog does not say what it adds")
    # A size or quality in modelOpts is priced only where it selects a variant
    # table; an aspect ratio or a scale is no guess where every size bills alike.
    everything = _dict(untracked(pricing))
    sizes_differ = []

    def size_matters():
        if not sizes_differ:
            per = everything.get("per_image")
            sizes = [size, "512x512", "1024x1024", "1536x1024", "1024x1536", "2048x2048", "4096x4096", "auto"]
            sizes += list(per.keys()) if isinstance(per, dict) else []
            prices = [_quietly(lambda s=s: image_usd(everything, s, count, refs, opts)) for s in sizes]
            sizes_differ.append(len(_distinct(prices)) > 1)
        return sizes_differ[0]

    def consumed(k, v):
        return ((isinstance(v, str) and any(t != "by_rendering_speed" and _image_variant_selected(everything[t], {k: v})
                                            is True for t in everything))
                or bool(rows and k == "upscale_factor")
                or (k == "quality" and _is_listed_quality(v, m))
                or bool(_IMAGE_SHAPE_KEY_RE.search(_snake_key(k)) and not size_matters()))

    sent = f.get("modelOpts")
    if isinstance(sent, dict):
        # A key that is not text stops the run in the runner's filter; read
        # as text here, it cannot stop the estimate.
        sent = {(k if isinstance(k, str) else js_string(k)): v for k, v in sent.items()}
    _free_form_guesses(image_model_opts(sent), "modelOpts",
                       {"handled": {k for k in cost["known"] if k != "quality" or not QUALITY_PRICED_RE.search(model_id)},
                        "size_re": _IMAGE_SIZE_KEY_RE, "media": lambda k: True, "consumed": consumed,
                        "lora": lambda k: LORA_PRICED_RE.search(model_id)})
    usd = None
    if rows:
        usd = block_price(m, rows, f, _source_size(node, wiring))
    elif isinstance(_dict(pricing).get("bands"), list):
        usd = band_price(m, f, _source_size(node, wiring))
    return image_usd(pricing, size, count, refs, opts, cost["times"], cost["plus"]) if usd is None else usd * count


_CLIP_RE = re.compile(r"^(?:audio|video|document)\Z")


def _node_unit_usd(node, m, wiring, speech_part=None):
    """One node's USD per run from its chosen model and settings. ``m`` is the
    catalog row for fields.model (None → unpriceable)."""
    ntype = _ntype(node)
    kind = MODEL_KINDS.get(ntype)
    if not kind:
        return None
    f = _fields(node)
    model_id = f.get("model")
    pricing = m.get("pricing")
    pg = pricing if isinstance(pricing, dict) else {}
    if kind == "image":
        send, _not_sent, left_open = image_settings(node, m)
        if left_open:       # an edit can follow the shape of its picture, which only the run may know
            send, _not_sent, left_open = image_settings(node, m, source=_source_size(node, wiring))
        sizes = left_open[1] if left_open and left_open[0] == "size" else [
            priced_size(m, ntype, send["size"], lambda: _source_size(node, wiring))]
        prices = [price for price in (_image_step_usd(node, m, wiring, size) for size in sizes) if price is not None]
        if len(set(prices)) > 1:
            _guess("the shape of the picture decides the size, and the sizes have different prices")
        return max(prices) if prices else None
    if kind == "video":
        sp = _dict(m.get("supported_parameters"))
        pp = _dict(sp.get("parameters") if _truthy(sp.get("parameters")) else sp)
        # The job these wires ask for, and the references the run will send with them.
        run = _video_run(node, m, wiring)
        wire_keys = video_sent_keys(ntype, run.entry, run.job_opts, run.ports)
        opts = _opts(f)
        # modelOpts goes out after the step's own settings (video_nodes._submit). The
        # length under the model's wire name (_video_request_fields), a resolution,
        # an audio switch, a tier and the sample count are priced; see
        # _free_form_guesses for the rest.
        lp = untracked(pg)
        dims0 = sp.get("parameters") if isinstance(sp.get("parameters"), dict) else None
        sent = video_settings(node, m, run.job_opts)[0]
        if model_id == magixx.MODEL:
            def length_at(port):
                return length_of(wiring.before(node, port), wiring, _num)
            step = _as_step(node, modelOpts=run.job_opts)
            _video_free_form(step, run, wiring, lp, dims0, sent, wire_keys | magixx.MEDIA_KEYS)(
                run.job_opts.get("mode") != "video-edit")
            return magixx.price(pg, ntype, run, sent, length_at)
        free_form = _video_free_form(node, run, wiring, lp, dims0, sent, wire_keys)
        if ntype == "lipsync" and model_id == "pixverse/music-video/vibemv":
            free_form(False)
            resolution = _first(sent.get("resolution"), opts.get("resolution"),
                                _dict(pp.get("resolution")).get("default"))
            return _vibemv_usd(pg, pp, resolution, _avatar_track(node, wiring))
        if (version := fabric_version(node, m, opts)) is not None:
            free_form(False)
            resolution = _first(sent.get("resolution"), opts.get("resolution"), version.get("default_resolution"))
            return _fabric_usd(node, wiring, pg, version, resolution)
        mode = _first(run.job_opts.get("mode"), _dict(sp.get("defaults")).get("mode"), _dict(pp.get("mode")).get("default"), "auto")
        if (pg.get("duration_meter") == "requested_whole_seconds"
                and (_truthy(pg.get("text_to_video_per_duration")) or _truthy(pg.get("image_to_video_per_duration")))
                and not run.counts["refs"] and mode != "reference-to-video" and ntype in ("tvideo", "ivideo")
                and not _has_authored_video_refs(f.get("modelOpts"))):
            # A runtime wire can replace the stored duration after a forecast is made.
            if wiring.feeds(node, "duration"):
                return None
            image = ntype == "ivideo"
            if mode != "auto" and mode != ("image-to-video" if image else "text-to-video"):
                return None
            has_end_frame = image and wiring.feeds(node, "endframe")
            # Both image tables are considered: an end frame bills the first/last-frame one instead.
            if image:
                image_rates = pg.get("image_to_video_per_duration")
                end_rates = pg.get("first_last_frame_per_duration") if has_end_frame else None
                rates = end_rates if _truthy(end_rates) else image_rates
            else:
                rates = pg.get("text_to_video_per_duration")
            # The node-owned duration wins over modelOpts, just as on the wire.
            chosen = _first(sent.get("duration"), opts.get("duration"),
                            _dict(sp.get("defaults")).get("duration"), pg.get("default_duration"))
            seconds = math.nan if chosen is None else js_number(chosen)
            free_form(True)
            if not (math.isfinite(seconds) and float(seconds).is_integer()):
                return None
            return _num(rates.get(js_string(seconds))) if isinstance(rates, dict) else None
        params_c, defaults_c = _param_ctx(m)
        audio_ctx = {"params": params_c, "defaults": defaults_c, "sp": sp}
        source = wiring.source(node, "video")
        saved_clips = _saved_video_clips(run.job_opts, wire_keys, ntype == "vedit")
        input_job = video_input_job(lp, run.job_opts, ntype == "vedit", run.counts["ref_videos"] or saved_clips, sp)
        source_job = input_job or (ntype == "vedit" and video_source_job(lp, run.job_opts, model_id))
        quote = dict(_input_video_price_fields(pg, _video_request_fields(m, f, ntype, sent, source_job), source, None),
                     modelOpts=run.job_opts, clip=ntype == "vedit", inputJob=input_job, sourceJob=source_job, **run.counts)
        if input_job:
            if saved_clips and not output_seconds_only(input_job):
                return None
            if input_job == "direct_generation":
                quote["providerMode"] = _direct_video_mode(ntype, opts, run.ports)
            lengths = _timed_video_inputs(node, wiring, quote, run.ports)
            if lengths is None:
                return None
            quote.update(lengths)
        elif source_job:
            if source_job == "with_video_reference" and not _single_reference_clip(node, wiring, run.job_opts):
                return None
            needs_size = source_job == "veed/subtitles" or source_job in LTX_SOURCES
            video_info = {"size": _fields(source)} if needs_size else None
            seconds, certain = length_of(wiring.before(node, "video"), wiring, _num, video_info=video_info)
            if not _gt(seconds, 0) or not math.isfinite(seconds):
                return None
            if not certain:
                _guess("the length of the source video is uncertain")
            quote["inputVideoSeconds"] = seconds
            if source_job == "openjutsu":
                quote["sourceImage"] = "image" in run.ports
            if video_info is not None:
                quote["inputVideoSize"] = video_info["size"]
        # An avatar lasts as long as its voice, a lip-sync model on a clip bills that too, and an edit that is
        # sent no length lasts as long as its clip.
        by_source = lp.get("unit") == "input_video_second"
        # New lips for a clip last as long as the shorter of the clip and its sound.
        dubs = ntype == "vedit" and is_sound_job(run.job_opts, run.entry)
        selected_output = (model_id == "davinci-magihuman"
                           and lp.get("billing") == "Selected output duration multiplied by the resolution rate.")
        voiced = (ntype == "lipsync" and not selected_output) or dubs or "input_audio" in js_string(lp.get("unit") or "")
        follows = own_length = input_seconds = None
        known = False
        if voiced:
            follows = "voice"
            # LTX 2.5's duration and resolution controls apply to text and image jobs.
            # The audio job follows the voice at 1080p even when other settings go out.
            ltx_audio = ntype == "lipsync" and model_id in ("lightricks/ltx-2.5/fast", "lightricks/ltx-2.5/pro")
            heygen = (ntype == "lipsync" and model_id in ("heygen/avatar-6", "heygen/avatar-6/turbo")
                      and pg.get("unit") == "generated_video_second"
                      and _gt(_num(pg.get("maximum_input_audio_seconds")), 0))
            pruna = (ntype == "lipsync" and model_id == "pruna-ai/p-video-2-pro/text-to-video"
                     and run.job_opts.get("generation_mode") == "talking-avatar")
            measured = _avatar_track(node, wiring) if ltx_audio or heygen or pruna else None
            secs, known = _lipsync_audio_seconds(node, wiring, measured=measured)
            if measured is not None:
                # Input limits apply before rounding. These rows do not say how
                # fractions are billed, so price the started second as a guess.
                raw = measured.seconds if known else secs
                if not _gt(raw, 0) or not math.isfinite(raw):
                    return None
                if heygen:
                    if raw > _num(pg["maximum_input_audio_seconds"]):
                        return None
                    _guess("the model bills generated video seconds, which can differ from the voice length")
                if pruna and not 1 <= raw <= 180:
                    return None
                if known and not heygen and not float(raw).is_integer():
                    _guess("the catalog does not say how fractional input seconds are rounded")
                secs = math.ceil(raw)
            if ltx_audio:
                rate = _num(_dict(pg.get("per_second_by_resolution")).get("1080p"))
                if pg.get("currency") != "USD" or not _gt(rate, 0):
                    return None
                quote["resolution"] = "1080p"
            if dubs:
                follows, (clip_seconds, clip_known) = "clip or its sound", _source_seconds(node, wiring, "video")
                if _gt(clip_seconds, 0) and _gt(secs, clip_seconds):
                    secs = math.ceil(clip_seconds)
                known = known and clip_known
            if secs is None and (dubs or talk_key(run.entry)):
                secs = EST["clipSeconds"]
            if "right_audio" in wire_keys:
                # Two people: the longer voice when they speak together, both when they take turns. The catalog says so
                # in words only.
                _guess("the catalog bills two voices by the order they speak in, which it does not give as a price")
                other = _lipsync_audio_seconds(node, wiring, "audio2").seconds
                if secs is not None and other is not None:
                    in_turn = js_string(run.job_opts.get("order") or "").startswith(("left_", "right_"))
                    secs = secs + other if in_turn else max(secs, other)
            if secs is not None:
                if not quote["lengthHint"] and not ltx_audio:
                    own_length = quote["duration"]
                quote = dict(quote, duration=avatar_clamp_secs(model_id, secs, pg), lengthHint=False)
        elif ntype == "vedit" and not source_job and (by_source or is_unset(quote["duration"])):
            follows = "clip"
            input_seconds, known = _source_seconds(node, wiring, "video")
            if run.hears and not by_source:
                # A clip and a sound for its lips: nothing says which of the two the new video follows.
                follows, (voice, voice_known) = "clip or its sound", _lipsync_audio_seconds(node, wiring)
                known = known and _ceil(input_seconds) == voice and voice_known
                input_seconds = _jmax(input_seconds or 0, voice or 0) or None
            if input_seconds is not None and not by_source:
                quote = dict(quote, duration=input_seconds)
        if quote.get("lengthHint") and not source_job:
            _guess("the run does not send this length to the model, which bills its own or the input's length")
        # (A modelOpts duration is merged by _video_request_fields, under the same length rules.)
        assumed = None if by_source or source_job else _assumed_clip_seconds(untracked(pg), quote, sp)
        if assumed is not None:
            quote = dict(quote, duration=assumed["seconds"])
        # Still images the request carries: Image→Video's start frame (wired or an input) and end frame.
        stills = {"image"} if ntype == "ivideo" else set()
        for port in (_to(l)[1] for l in wiring.into(node)):
            if port in ("image", "endframe"):
                stills.add(port)
        end_frame = "endframe" in stills

        def at(p, fields, ctx=audio_ctx):
            return video_unit_usd(p, fields, ctx, ntype, len(stills), end_frame)

        u = at(pg, quote)
        if _finite(u):
            plain = untracked(pg)
            # An assumed length is a guess only when the price depends on it (a flat clip price does not).
            if assumed is not None and _quietly(lambda: at(plain, dict(quote, duration=assumed["shortest"]))) != u:
                _guess("the catalog does not say how long a clip the provider makes by default, so %s s%s is priced"
                       % (js_string(assumed["seconds"]), ", the longest it lists," if assumed["listed"] else ""))
            # Text/Image→Video sends a length even to a model whose catalog lists no
            # duration parameter and no lengths. The provider may ignore it and bill
            # its own length, so where that changes the price it is a guess.
            if (ntype in ("tvideo", "ivideo") and assumed is None and not is_unset(quote.get("duration"))
                    and not _lists_a_length(m)):
                # The provider's own length is unknown, so any length that prices
                # differently (its assumed default, or a much longer one) makes this a guess.
                own = _assumed_clip_seconds(plain, dict(quote, duration=None), sp)
                n = js_number(quote.get("duration"))
                longer = _jmax(300, (n if n == n else 0) * 10)
                if ((own is not None and _quietly(lambda: at(plain, dict(quote, duration=own["seconds"]))) != u)
                        or _quietly(lambda: at(plain, dict(quote, duration=longer))) != u):
                    _guess("the catalog lists no duration parameter for this model, so the provider may bill its own length")
            said = [_dict(plain).get("notes"), _dict(plain).get("note"), m.get("description")]
            if not source_job and ((not dubs and _bills_input_length(plain)) or (ntype == "vedit" and any(
                    text is not None and _CLIP_BILLING_RE.search(js_string(text)) for text in said))):
                guess_clip_length()
            # The quote table leaves such a charge out: a start image adds $0.01 to Grok Lite.
            if (model_id in VIDEO_QUOTE_PER_SECOND and model_id not in _EXTENSION_MINIMUM
                    and (stills or any(run.counts.values()) or ntype in ("vedit", "lipsync"))
                    and any(re.search("media may add charges", js_string(text or ""), re.I) for text in said)):
                _guess("the catalog says that the media the run sends may add to the price")

            def price_at(seconds):
                # Comparing the requested length with a voice cannot add a clip to a measured input job.
                source_seconds = quote["inputVideoSeconds"] if input_job else seconds
                return _quietly(lambda: at(plain, dict(quote, duration=seconds, inputVideoSeconds=source_seconds)))

            n = js_number(quote["duration"])
            made = _listed_lengths(lp, pp.get("duration") if _truthy(pp.get("duration")) else pp.get("seconds"))
            unlisted_length = not voiced and made and input_seconds not in made
            if (follows and (not known or unlisted_length) and assumed is None
                    and price_at(_jmax(300, (n if n == n else 0) * 10)) != u):
                _guess("the catalog does not list a %s-second clip" % js_string(input_seconds) if known
                       else "the price follows the length of the %s, which is not known" % follows)
            # A model that is sent a length beside the voice may bill either.
            own_price = None if is_unset(own_length) else price_at(own_length)
            if _gt(own_price, u):
                _guess("the run sends a length beside a shorter voice, and the catalog does not say which one is billed")
                u = own_price
            # A model that is not listed as taking a clip has no price for one.
            inputs = _dict(m.get("architecture")).get("input_modalities")
            if ntype == "vedit" and isinstance(inputs, list) and "video" not in inputs:
                _guess("the catalog does not list a clip as an input of this model")
            # Other descriptions of input billing are uncertain.
            edit_billing = _dict(plain).get("video_edit_billing")
            edit_billing = js_trim(js_string("" if edit_billing is None else edit_billing))
            if (ntype == "vedit" and not source_job and edit_billing
                    and not re.fullmatch(r"generated output seconds", edit_billing, re.I)):
                _guess('the catalog bills a video edit as "%s"' % edit_billing)
        # The length matters where a long clip, or a length another modelOpts key
        # names (read every way it may be, _length_readings), bills differently or
        # is a length the catalog gives no price for (past a table of clip lengths).
        dur = js_number(quote.get("duration"))
        longest = _jmax(300, (dur if dur == dur else 0) * 10)
        named = [d for k, v in opts.items() if _is_length_key(k)
                 for d in _length_readings(v, _jmax(_FAR_SECONDS, longest)) if d > 0]

        def at_length(d):
            return _probed(lambda: at(untracked(pg), dict(quote, duration=d)))

        as_sent = at_length(quote.get("duration")) if _finite(u) else None

        def length_moves(d):
            r = at_length(d)
            return r["v"] != u or any(w not in as_sent["why"] for w in r["why"])

        free_form(as_sent is not None and any(length_moves(d) for d in [longest] + named))
        # A quality or an upscale goes out as written. Unless it names a tier the
        # pricing reads, the provider may bill it as another resolution: where that
        # changes the price, the dearer reading is priced, as a guess.
        if _finite(u):
            tier_names = {t for t in (_tier_of(n) for n, _t in _rate_tables(lp)) if t}
            if _is_flux3(lp):
                tier_names |= {"full", "draft", "enhance"}
            for k, v in opts.items():
                k = k if isinstance(k, str) else js_string(k)
                if (not _VIDEO_RES_KEY_RE.search(_snake_key(k)) or (is_unset(v) and not _sent_as_written(v))
                        or _tier_word(v) in tier_names):
                    continue
                other = _quietly(lambda: at(untracked(pg), dict(quote, resolution=v)))
                if other == u:
                    continue
                _guess("the run sends %s from modelOpts, which the provider may bill as another resolution" % k)
                if _finite(other) and other > u:
                    u = other
        # generate_sound, with_sound and enable_sound set on are priced with audio
        # (video_audio_on). A provider whose entry does not list the key may ignore
        # it: where that bills differently, or the catalog cannot price that
        # reading for sure, the dearer figure is a guess. Where the entry lists it,
        # its reading stands unless reading the key as no switch at all bills more;
        # the dearer figure is then a guess too.
        sound_ctx = dict(audio_ctx, without_sound_names=True)
        unlisted = any(_SOUND_NAME_RE.match(str(k)) and not _is_switch(_dict(audio_ctx["params"]).get(k)) for k in opts)
        if _finite(u) and (unlisted or _quietly(lambda: video_audio_on(f, sound_ctx) != video_audio_on(f, audio_ctx))):
            r = _probed(lambda: at(untracked(pg), quote, sound_ctx))
            other = r["v"]
            # Compared as JavaScript compares them: no price reads as 0.
            if ((other != u or (unlisted and r["why"]))
                    and (unlisted or not ((0 if other is None else other) < u))):
                _guess("the run sends a sound switch the provider may not read as the model's audio switch")
                if _finite(other) and other > u:
                    u = other
        if _finite(u):
            u *= _sample_count(pg, m, {**opts, **sent}, whole=source_job in ("clip_sound", "clip_sound_limit"))
        # OpenJutsu's primary character/object image is the image port, not a refN.
        # Count only inputs that this runner forwards, not arbitrary stale ref wires.
        if u is not None and source_job != "openjutsu" and pg.get("unit") == "per_verified_source_second_plus_image":
            image_count = sum(1 for l in wiring.into(node) if _to(l)[1] == "image")
            u += image_count * (_num(pg.get("per_image")) or 0)
        return u if _finite(u) else None
    if kind == "model3d":
        by_area = megapixel_price(m, f, _source_size(node, wiring))
        if by_area is not None:
            return by_area
        # Each price is tried only when the one before it has none, so a later
        # one's guess is not recorded for a node the earlier one priced.
        variant = _model3d_variant_price(m, f)
        if variant is None:
            variant = _model3d_input_price(m, node, wiring)
        if variant is None:
            variant = _model3d_options_price(m, f)
        per_run = _model3d_run_price(pricing, variant is None)   # the price of the default variant
        # modelOpts goes out after the step's own settings (video_nodes._submit). Media
        # there matters where the variants bill inputs differently, unless the
        # views or the mesh the runner sends replace it.
        raw = _dict(untracked(pricing))
        by = raw.get("per_run_by_variant")
        listed = list(by.values()) if isinstance(by, dict) else (by if isinstance(by, list) else [])
        vals = [v for v in (_num(x) for x in listed) if v is not None]
        sends = _model3d_inputs(m, node, wiring)
        # With one price for every input and the run, media cannot change the price.
        one_price = len(_distinct([v for v in vals + [_num(raw.get("per_run"))] if v is not None])) <= 1
        replaced = {"model_url"} if sends["mesh_goes"] else set()
        if sends["views_go"]:
            replaced.update((*SINGLE_PICTURE_KEYS, sends["view_key"]))
        differ = bool(vals) and min(vals) != max(vals)
        _free_form_guesses(f.get("modelOpts"), "modelOpts", {
            "model": model_id,
            "media": (lambda k: k not in replaced) if differ else ((lambda k: False) if one_price else None)})
        return variant if variant is not None else per_run
    if kind == "decision":
        from .decide import decide_mode
        # input tokens only (twin of the editor's Decide estimate); pick asks twice (in order + reversed)
        imgs = len(wiring.ports(node, IMG_PORT_RE))
        lens = [_text_len(f.get(k)) for k in ("question", "options", "levels")]
        if None in lens:
            return None
        in_tok = 120 + _round(sum(lens) / 4.0) + 250 + imgs * 400
        u = chat_unit_usd(pricing, in_tok, 0)
        if u is None:
            return None
        return u * (2 if ntype == "decide" and decide_mode(f) == "pick" else 1)
    if ntype == "game":
        _guess("a game takes as many tokens and repairs as its model needs")
        build = is_blank(f.get("game")) and not wiring.feeds(node, "game")
        repair = is_blank(f.get("rounds")) or js_number(f["rounds"]) != 0
        return chat_unit_usd(pricing, build * EST["gameIn"] + repair * EST["gameRepairIn"],
                             build * EST["gameOut"] + repair * EST["gameRepairOut"])
    if ntype == "skeleton":
        _guess("one Patchling fit varies with the model, the views and the fitting notes")
        notes = known_text(node, wiring, "prompt")
        if notes is None or notes is UNKNOWN:
            notes = f.get("prompt") or ""
        return chat_unit_usd(pricing, 1000 + _round(utf16_len(str(notes)) / 4), 150)
    if ntype == "facerig":
        _guess("Face Rig estimates one placement edit with a view of the face.")
        return chat_unit_usd(pricing, EST["craftLookIn"], EST["craftLookOut"])
    if ntype in ("draw2d", "build3d", "trainnet", "animated"):
        _guess("Animated estimates one motion edit. A longer plan or a correction can cost more." if ntype == "animated"
               else "the program that makes the examples takes as many tokens as its model needs. The training itself is free"
               if ntype == "trainnet" else "a drawing or a 3D model takes as many tokens as its model needs")
        build = ntype != "animated" and not wiring.feeds(node, {"draw2d": "drawing", "trainnet": "network"}.get(ntype, "mesh"))
        look = not build or is_blank(f.get("rounds")) or js_number(f["rounds"]) != 0
        # At its own effort a model wrote about six times as much as at a low one.
        more = 1 if is_unset(f.get("reasoningEffort")) or f["reasoningEffort"] == "low" else 6
        return chat_unit_usd(pricing, build * EST["craftIn"] + look * EST["craftLookIn"],
                             more * (build * EST["craftOut"] + look * EST["craftLookOut"]))
    if ntype in ("motiondirector", "artdirector"):
        # The brief and the canonical plan take about 950 tokens. Count unknown texts as editor placeholders.
        def length(field):
            text = known_text(node, wiring, field)
            if text is UNKNOWN:
                text = f"<wired {field}>"
            elif text is None:
                text = "" if f.get(field) is None else f[field]
            return utf16_len(text if isinstance(text, str) else json_text(text))
        return chat_unit_usd(pricing, EST["motionIn"] + _round((length("prompt") + length("plan")) / 4),
                             EST["llmOutTokens"])
    if kind == "chat":
        if ntype == "llm" and wiring.ports(node, _CLIP_RE):
            _guess("a sound, a clip or a document is billed by its length, which is not known")
        lens = [_text_len(f.get("system")), _text_len(f.get("prompt"))]
        if None in lens:
            return None
        in_tok = _jmax(200, _round(sum(lens) / 4.0) + 200)
        # An explicit maxTokens cap prices the output at the cap (D1 ruling);
        # absent, the default estimate applies. A blank or zero cap is not sent
        # (chat_nodes.run_llm), so it is no cap here either.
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
        if ntype in ("transcribe", "cleanvoice"):
            # The provider bills the recording, whose length only the step before may state.
            count = 1
            if ntype == "transcribe":
                seconds, known, count, _most = recording_parts(_as_step(node), m, wiring)
            else:
                seconds, known = _source_seconds(node, wiring, "audio", "video")
            if not count:
                return None
            # Only explicit transcription rules turn a per-minute rate into a
            # per-second quote. The final charge still comes from the response.
            whole = ntype == "transcribe" and (
                pg.get("reservation") == "ceil(verified_input_audio_seconds)"
                or (pg.get("rounding") == "ceil" and pg.get("billing_increment_seconds") == 1
                    and not isinstance(pg.get("billing_increment_seconds"), bool)))
            rate = None
            if whole or (ntype == "transcribe" and pg.get("rounding") == "proportional"):
                rate = _num(pg.get("per_second"))
                if rate is None:
                    minute = _num(pg.get("per_minute"))
                    rate = None if minute is None else minute / 60

            def price(duration):
                if rate is None:
                    return audio_unit_usd(pricing, None, duration, duration is not None)
                length = EST["audioSeconds"] if duration is None else duration
                maximum = _num(pg.get("maximum_billable_seconds"))
                billed = min(math.inf if maximum is None else maximum,
                             max(_num(pg.get("minimum_billable_seconds")) or 0, _ceil(length) if whole else length))
                return max(rate * billed, _num(pg.get("minimum")) or 0)

            u = price(None if seconds is None else seconds / count)
            if whole and count > 1:
                _guess("each part is billed separately and the cuts can move")
            if not known and _quietly(lambda: price(_FAR_SECONDS)) != u:
                _guess("the price follows the length of the recording, which is not known")
            return count * u * _sample_count(pricing, m, None) if _finite(u) else None
        if ntype in ("splitsong", "videosound"):
            is_song = ntype == "splitsong"
            seconds, known = _source_seconds(node, wiring, "audio" if is_song else "video")
            if seconds is None:
                seconds = EST["songSeconds"] if is_song else EST["clipSeconds"]
            if not known:
                _guess("the price follows the length of what is wired, which is not known")
            return audio_unit_usd(pricing, None, (song_seconds if is_song else video_sound_seconds)(seconds), True)
        utf8 = unknown_text = False
        if ntype == "tts":
            plan = speech_part or speech_plan(_as_step(node), m, wiring)
            if plan.error:
                return None
            sent = plan.extra
            if len(plan.texts) > 1:
                # Each request already has its final text. Reading the wires again would restore the entire input.
                each = [_node_unit_usd(node, m, wiring, plan._replace(texts=[text])) for text in plan.texts]
                return None if None in each else sum(each)
            row = m if speaks_in_parts(node) else None
            utf8 = bool(utf8_speech_cap(row))
            unknown_text = plan.unknown
            length = speech_counter(row)
            chars = length(plan.texts[0]) if plan.texts and plan.texts[0] else EST["ttsChars"]
        else:
            chars = _text_len(f.get("prompt")) or EST["ttsChars"]
        raw = _dict(untracked(pricing))
        # extraJson goes out last, over the step's own settings, and the runner
        # then drops every song-count key from a Music or Remix request. Read as
        # the runner reads it (audio_nodes.audio_params). The plain pricing: asking
        # whether the model bills per second does not price that rate, so a
        # per_second rate the pricing does not use stays a guess (_priced_node).
        own = audio_settings(node, dict(m, pricing=raw))[0]
        if ntype != "tts":
            from .audio_nodes import extra_json
            try:
                sent = extra_json(node)
            except NanoodleError:
                sent = {}   # the run refuses it
            own, sent = ({k: v for k, v in keys.items() if not SONG_COUNT_RE.fullmatch(js_string(k))}
                         for keys in (own, sent))
        sp = m.get("supported_parameters")
        spd = _dict(sp)
        most = _num(spd.get("max_duration"))
        longer = max(EST["audioSeconds"] * 10, 0 if most is None else most)
        u = None
        # The length the request carries: extraJson's, else the step's own.
        own_length = own.get("duration")
        from_extra = "duration" in sent
        out = sent["duration"] if from_extra else own_length
        # With no length sent the provider makes its own default length. Where
        # the catalog states it, that is priced; else EST audioSeconds (None
        # here), as a guess wherever the price depends on the length (the twin
        # of _assumed_clip_seconds for video).
        # A sound for a video ends with it, and has a default and a least length of its own. Nobody measures a video that
        # only extraJson names.
        clip, film = _scored_clip(node, m, wiring), None
        if clip:
            film = length_of(clip, wiring)
        elif ntype == "music" and music_file_key(m, "video") and is_filled(sent.get(music_file_key(m, "video"))):
            film = Length(None, False)
        # A sent length is billed within the catalog's min/max_duration.
        ranged = isinstance(sp, dict) and sp.get("min_duration") is not None and sp.get("max_duration") is not None
        lo = _num(sp.get("min_duration")) if ranged else None
        hi = _num(sp.get("max_duration")) if ranged else None
        for_film = film and _first(spd.get("default_video_duration"), spd.get("default_text_duration"))
        stated = _first(_num(_first(for_film, raw.get("default_duration"))), _num(spd.get("default_duration")),
                        _audio_duration_default(spd, lo, hi))
        dflt = stated if _gt(stated, 0) else None

        def billed(d):
            s = math.nan
            if _is_number(d):
                d = js_number(d)
                if math.isfinite(d):
                    s = _jmin(d if hi is None else hi, _jmax(d if lo is None else lo, d))
            asked = s if s > 0 else dflt
            if film is None or asked is None:
                return asked
            return max(least_for_video(m), min(asked, film.seconds) if film.known else asked)

        # The length matters where any two lengths in play bill differently: a
        # short and a long clip, the catalog's default, the estimate's own
        # (None, EST audioSeconds), the step's length, and every length the
        # request sends, under any name, read every way it may be
        # (_length_readings). A minimum charge or a long billing interval can
        # make the price flat over a short window and still change at the
        # default or past the long clip.
        far = _jmax(_FAR_SECONDS, longer * 10)
        in_play = [1, longer, None, dflt, own_length] + ([] if out is None else _length_readings(out, far))
        in_play += [d for k, v in sent.items() if _is_length_key(k) for d in _length_readings(v, far)]
        length_matters = len(_distinct(_quietly(lambda s=s: audio_unit_usd(raw, chars, s, True, utf8=utf8))
                                       for s in in_play + [billed(s) for s in in_play])) > 1
        # Where the catalog cannot say which length is billed, every length the
        # provider may bill is priced, and the dearest is the guess.
        lengths = [billed(out)]
        if _is_number(out) and out < 0:
            # A negative length still goes out; the provider may refuse it or bill its default.
            _guess("the run sends a negative length, which the catalog does not price")
            lengths.append(dflt)
        if out is not None and not _is_number(out):
            # extraJson text or a list goes out as written; it may be read as a
            # length (text by its leading number) or ignored. The far reading
            # is not priced.
            if length_matters:
                _guess("the run sends a length from extraJson that is not a number, which the catalog does not price")
            lengths += [billed(s) for s in _length_readings(out, math.nan) if s == s] + [dflt]
        if out is not None and not ranged and length_matters:
            _guess("the catalog lists no length for this model, so the provider may bill its own")
            lengths.append(dflt)
        if from_extra and not _strict_eq(out, own_length) and length_matters:
            _guess("extraJson sets the length the run sends, in place of the step's own")
            lengths.append(billed(own_length))
        for s in _distinct(lengths):
            v = audio_unit_usd(pricing, chars, s, True, utf8=utf8)
            if _finite(v) and (u is None or v > u):
                u = v
        if dflt is None and None in lengths and u is not None and length_matters:
            _guess(("the run sends no length and the catalog does not say how long the provider makes it by "
                    "default, so %d s is priced" if out is None else
                    "the catalog does not say how long the provider makes it by default, so %d s is priced")
                   % EST["audioSeconds"])
        if film and not film.known and _quietly(lambda: audio_unit_usd(raw, chars, least_for_video(m), True)) != u:
            _guess("the sound ends with the video, and its length is not known")
        # A model that takes the text as prompt or style never gets the keys the
        # runner deletes before sending, so those cannot change the price.
        dropped = audio_dropped_keys(model_id)
        text_matters = (_quietly(lambda: audio_unit_usd(raw, chars, utf8=utf8))
                        != _quietly(lambda: audio_unit_usd(raw, (chars or 0) * 10 + 1000, utf8=utf8)))
        if unknown_text and text_matters:
            _guess("the length of the spoken text is not known, so %d units are priced" % EST["ttsChars"])
        _free_form_guesses(sent, "extraJson", {
            "model": model_id, "count_param": _multiplier_param(raw), "handled": {"duration", *dropped},
            "length_matters": length_matters, "text_matters": text_matters})
        # One track (the song count is dropped at run), but per-sample models bill each sample.
        # With the count dropped, the provider bills its own default, which some catalogs do not name.
        return u * _sample_count(pricing, m, {**own, **sent}) if _finite(u) else None
    return None


# ---- read tracking: is every price field accounted for? ------------------------------------

# Catalog fields that never add to a price: defaults and option lists the
# request picks from, cached-input discounts, promotions, refundable holds,
# price caps, and the limits a multiplier is clamped to.
_INERT_FIELD_RE = re.compile(r"^(?:default|supported|cache|cached_)|^(?:promotion|rounding|reservation(?:_usd)?"
                             r"|maximum|max|included_reference_images|multiplier_(?:min|max)|pixels_per_megapixel|upscale_factor)\Z")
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


def _field_applies(node, model, wiring):
    """Whether a price field can apply to this node's request (see _video_field_applies)."""
    ntype = _ntype(node)
    kind = MODEL_KINDS.get(ntype)
    f = _fields(node)
    opts = _opts(f)

    def wired(rx):
        return bool(wiring.ports(node, rx))

    # The graph's own keys: matched ASCII only when ignoring case, as in
    # JavaScript, so "web_ſearch" does not mention "search" (see SOUND_SWITCH).
    def opts_mention(rx):
        return any(rx.search(str(k)) and v is not False and v != "" and v is not None for k, v in opts.items())

    p = model.get("pricing") if isinstance(model.get("pricing"), dict) else {}
    if kind == "video":
        run = _video_run(node, model, wiring)
        ref_on = (run.counts["refs"] > 0 or run.counts["ref_videos"] > 0
                  or bool(re.search("reference", js_string(run.job_opts.get("mode") or ""), re.I)))
        params_c, defaults_c = _param_ctx(model)
        audio_ctx = {"params": params_c, "defaults": defaults_c}
        task = _video_task(ntype, ref_on)
        end_frame = ntype == "ivideo" and wired(re.compile(r"^endframe\Z"))
        req = {"node_type": ntype, "ref_on": ref_on, **run.counts, "job": _video_job(run.job_opts),
               "audio_on": video_audio_on(f, audio_ctx),
               "lora_on": video_lora_on(f), "task": task, "end_frame": end_frame,
               "transition": end_frame and p.get("transition_base_price_per_second") is not None,
               "own_mode_table": _mode_rates(p, task) is not None}
        # A sound switch the entry does not list may be ignored (_node_unit_usd): fields for either audio reading apply.
        unlisted = any(_SOUND_NAME_RE.match(str(k)) and not _is_switch(_dict(params_c).get(k)) for k in opts)
        plain_on = (_quietly(lambda: video_audio_on(f, dict(audio_ctx, without_sound_names=True)))
                    if unlisted else req["audio_on"])
        return lambda k: (_video_field_applies(k, req)
                          or (plain_on != req["audio_on"] and _video_field_applies(k, dict(req, audio_on=plain_on))))
    if kind == "image":
        usage_billed = bool(re.search("usage", js_string(p.get("billing") or ""), re.I))
        versions = [option["value"] for option in _dict(row_options(model).get("version")).get("options") or ()]

        # A variant table applies only to a request whose modelOpts selects it. A
        # LoRA price applies when modelOpts or the node's LoRA rows send one.
        def image_applies(k):
            if k in versions:
                return k == js_string(opts.get("version"))
            selected = _image_variant_selected(p.get(k), opts)
            if selected is not None:
                return selected
            if re.search("reference", k, re.I):
                return ntype != "image"
            if re.search("lora", k, re.I):
                return bool(opts_mention(re.compile("lora", re.I | re.ASCII))) or video_lora_on(f)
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
    if kind in ("chat", "decision"):
        return lambda k: (wired(re.compile(r"^video\Z")) if re.search("video", k, re.I)
                          else (wired(re.compile(r"^audio\Z")) if re.search("audio", k, re.I) else True))
    return lambda k: True


def _promo_reference(p, k):
    """A promotion's standard rate is what the catalog's rate returns to; the
    catalog's own rate is what a run is billed now."""
    return k == "standard_per_second" and p.get("promotion") is not None


def _priced_node(node, model, wiring):
    """Price one node and say why it is a guess, if it is one. Returns (usd, guesses)."""
    read, open_shots = set(), False
    if MODEL_KINDS.get(node.type) == "video":
        if incompatible_video_input(node.type, model):
            return None, []
        model_id = node.fields.get("model")
        portrait = video_entry({"video": [model]}, model_id) if node.type == "lipsync" else None
        talks = portrait and portrait.params and talk_key(portrait)
        voices = portrait and has_voice_pair(portrait)
        if model_id == pixverse.MODEL or (portrait and model_id == FABRIC) or talks or voices:
            try:
                node = _video_options_for_quote(node, model, wiring)
                if voices and not _voices_fit(node, portrait, wiring):
                    return None, []
            except NanoodleError:
                return None, []
        # Check the effective choice before video_job_row narrows the row to talking-avatar.
        if portrait and portrait.params and video_lost_mode(node.type, portrait, _opts(node.fields)):
            return None, []
        node, model, open_shots = _video_job_of(node, model, wiring)
    if not takes_lora(node, model):
        node = Node(node.id, node.type, dict(node.fields, loras=[]))

    def price():
        tracked = dict(model)
        tracked["pricing"] = _track(model.get("pricing"), read)
        usd = _node_unit_usd(node, tracked, wiring)
        if wiring.gets_uncounted(node):
            one = copy(wiring)
            one.uncounted = 1
            single = _quietly(lambda: _node_unit_usd(node, model, one))
            if single != usd:
                _guess("only the run can tell how many pictures a step before this one hands on")
                usd = _jmax(usd or 0, single or 0)
        if open_shots:
            _guess("shots with durations of their own set the length of the clip, and nothing says yet what they are")
        p = model.get("pricing")
        if _finite(usd) and isinstance(p, dict):
            applies = _field_applies(node, model, wiring)
            # Listed in JavaScript's key order, so the reasons come in the same order.
            for k in _js_keys(p):
                if k not in read and not _promo_reference(p, k) and _is_price_field(str(k), p[k]) and applies(str(k)):
                    _guess("the catalog's %s is not part of this estimate" % k)
            # A usage-billed model's per-image estimate leaves out what references add.
            ntype = _ntype(node)
            if (MODEL_KINDS.get(ntype) == "image" and ntype != "image"
                    and re.search("usage", js_string(p.get("billing") or ""), re.I)):
                _guess("the model bills actual usage, and the reference images add to it")
        return usd
    priced = _probed(price)
    return priced["v"], priced["why"]


# The runner reads the first catalog entry with a model's id (catalog.catalog_item),
# and so does the estimate. Where the catalog lists the id again with another
# entry, which one the provider bills by is not known: each is priced, and the
# dearest is a guess.
def _json_ready(v):
    """``v`` as JavaScript would write it to JSON: keys in its order, whole
    floats as whole numbers, NaN and infinity as null."""
    if isinstance(v, dict):
        out = {}
        for k in _js_keys(v):
            name = k if isinstance(k, str) else js_string(k)
            if name in out:
                raise ValueError("two keys that JavaScript writes alike")
            out[name] = _json_ready(v[k])
        return out
    if isinstance(v, (list, tuple)):
        return [_json_ready(x) for x in v]
    if _is_number(v):
        n = js_number(v)
        if not math.isfinite(n):
            return None
        return int(n) if float(n).is_integer() else n
    return v


def _entry_key(e):
    try:
        return json.dumps(_json_ready(e), allow_nan=False)
    except (TypeError, ValueError, OverflowError, RecursionError):
        return id(e)


def _entries_by_kind(catalogs):
    """Catalog entries by kind and id, every entry with that id in list order.
    The runner reads its catalog limits (whether a Music length or a video
    resolution goes out) from lists alone, so a kind given as anything else is
    not read."""
    by_kind = {}
    for kind in ("chat", "decision", "image", "video", "audio", "model3d"):
        bucket = (catalogs or {}).get(kind)
        mapping = {}
        rows = bucket if isinstance(bucket, list) else []
        for m in current_video_rows(rows) if kind == "video" else rows:
            if isinstance(m, dict) and m.get("id") is not None:
                mapping.setdefault(str(m["id"]), []).append(m)
        by_kind[kind] = mapping
    return by_kind


_DEFAULT_MODELS = {"model3d": MODEL3D_IMAGE_DEFAULT, "cleanvoice": CLEANVOICE_DEFAULT_MODEL,
                   "splitsong": SONG_SPLITTER, "videosound": VIDEO_SOUND_MODEL}


def _listed(node, by_kind):
    """(kind, model id, rows) of the model that a node runs: the saved one, else the runner's default.
    A Decide model can also be listed under chat, where the run finds it too (chat_nodes.decide_limits)."""
    ntype, saved = _ntype(node), _fields(node).get("model")
    kind = MODEL_KINDS.get(ntype)
    model_id = js_trim("" if saved is None else js_string(saved)) or _DEFAULT_MODELS.get(ntype)
    if not kind or not model_id:
        return kind, model_id, None
    model_id = current_model(ntype, model_id)
    entries = by_kind[kind].get(model_id)
    if kind == "decision" and not entries and model_id in by_kind["chat"]:
        kind, entries = "chat", by_kind["chat"][model_id]
    return kind, model_id, entries


def _as_step(node, **fields):
    """The node as the settings read it, with these fields in place of the saved ones."""
    return Node(_nid(node), _ntype(node), dict(_fields(node), **fields))


def _sent_settings(step, kind, row, wiring):
    """(the settings that a video or a sound step sends, whether shots still have to set its length)."""
    if kind == "video":
        step, row, open_shots = _video_job_of(step, row, wiring)
        return video_settings(step, row)[0], open_shots
    return audio_settings(step, row)[0], False


def _with_sent_length(node, wiring):
    """The node, holding the length that it sends in place of the saved one."""
    f = _fields(node)
    kind, _model_id, entries = _listed(node, wiring.by_kind)
    if kind not in ("video", "audio") or not entries or is_unset(f.get("duration")):
        return node
    sent, _open_shots = _sent_settings(_as_step(node), kind, entries[0], wiring)
    length = _first(sent.get("duration"), sent.get("seconds"))
    return node if length is None else _as_step(node, duration=length)


_LISTED_TWICE = "the catalog lists this model more than once, with different entries"


def _price_entries(node, kind, model_id, entries, wiring):
    """(usd, guesses) for the first entry, or for the dearest of the distinct
    entries listed for the id, as a guess."""
    node = _as_step(node, model=model_id)

    def quote(entry):
        row = _pricing_row(kind, model_id, entry)
        usd, guesses = _priced_node(node, row, wiring)
        if (kind == "video" and model_id in _EXTENSION_MINIMUM
                and row["pricing"] is not entry.get("pricing") and row["pricing"]):
            guesses.append("the catalog lists only a minimum charge, so this estimate uses an earlier extension quote")
        return usd, guesses

    first = quote(entries[0])
    seen = {_entry_key(entries[0])}
    others = []
    for e in entries[1:]:
        k = _entry_key(e)
        if k not in seen:
            seen.add(k)
            others.append(e)
    if not others:
        return first
    priced = [r for r in [first] + [quote(e) for e in others] if _finite(r[0]) and r[0] >= 0]
    top = first
    if priced:
        top = priced[0]
        for r in priced[1:]:
            if r[0] > top[0]:
                top = r
    guesses = list(top[1])
    if _LISTED_TWICE not in guesses:
        guesses.append(_LISTED_TWICE)
    return top[0], guesses


# The steps whose run looks its model up in the catalog.
_CHECKED_BY_CATALOG = frozenset(("image", "edit", "model3d", "tvideo", "ivideo", "vedit", "lipsync", "music", "tts",
                                 "remix"))


def _runner_finds_another(node, kind, model_id, entries, catalogs):
    """Whether the run's own catalog checks (a length, a resolution, a
    reference or keyframe limit, the 3D inputs) read another entry, or none:
    catalog.catalog_item matches with ==."""
    first = entries[0]
    found = catalog_item(catalogs, kind, model_id) if _ntype(node) in _CHECKED_BY_CATALOG else first
    return found is not first and (found is None or _entry_key(found) != _entry_key(first))


# A wire into a setting replaces it at run time (graph.is_field_wire), so the value
# that the estimate reads, the saved one or the one of _as_planned, may not be what
# goes out. These are the settings the pricing reads. The prompt and the other text a
# chat model reads are left out: their length is a forecast either way.
_PRICED_SETTINGS = frozenset(("model", "duration", "resolution", "aspect", "fps", "num_samples", "size", "variations",
                              "maxTokens", "modelOpts", "extraJson", "loras", "loraUrl", "loraStrength", "mode",
                              "branch", "inputVideoSeconds"))


def _wired_setting(node, wiring):
    step = _as_step(node)
    return any((wire.to_port in _PRICED_SETTINGS or option_key(wire.to_port))
               and not feeds_input(step, wire, wiring.node(wire.from_node)) for wire in map(_as_link, wiring.into(node)))


# Free-form settings (modelOpts, extraJson) go out as written, and no list of
# key names can say which of them a provider bills by. So strict mode prices no
# step that sends them, on any node type, whatever the keys. Whether a field is
# empty is judged from its value alone: None, False, "", a dict with no key or a
# list with no item; extraJson text is also empty when it is blank or is JSON
# for {}. modelOpts text other than "" is not empty. The JavaScript library
# draws the same line.
FREE_FORM_GUESS = "the step sends free-form settings (modelOpts or extraJson), which strict mode does not price"
# JSON for an object with no key: JSON's own white space around and inside the braces.
_EMPTY_JSON_OBJECT_RE = re.compile(r"[ \t\n\r]*\{[ \t\n\r]*\}[ \t\n\r]*")


def _empty_free_form(v, json_text):
    if v is None or v is False or (isinstance(v, str) and v == ""):
        return True
    if isinstance(v, (dict, list, tuple)):
        return len(v) == 0
    if not json_text or not isinstance(v, str):
        return False
    return js_trim(v) == "" or _EMPTY_JSON_OBJECT_RE.fullmatch(v) is not None


def _sends_free_form(node):
    f = _fields(node)
    return not _empty_free_form(f.get("modelOpts"), False) or not _empty_free_form(f.get("extraJson"), True)


def _pricing_row(kind, model_id, model):
    """The catalog row priced for a node: video rows get the quote table where the
    catalog's own rate is only a fraction of the 402 quote."""
    if kind == "video":
        return dict(model, pricing=apply_video_quote_pricing(model_id, model.get("pricing")))
    return model


def node_unit_usd(node, catalogs=None, graph=None):
    """USD for one execution, or None when the node is free or unpriceable."""
    _check_director_target(node)
    by_kind = _entries_by_kind(catalogs)
    kind, model_id, entries = _listed(node, by_kind)
    if not entries:
        return None
    usd, _guesses = _price_entries(node, kind, model_id, entries, _Wiring(graph, by_kind, catalogs))
    return usd if _finite(usd) and usd >= 0 else None


def estimate_graph_cost(graph: Union[Graph, Mapping[str, Any]], catalogs: Optional[Mapping[str, list]] = None,
                        strict: bool = False) -> Estimate:
    """Sum a graph's per-run forecast.

    An invalid Motion director or Art Director target raises ``NanoodleError`` even without a catalog.

    ``catalogs`` is ``{"chat": [...], "image": [...], "video": [...], "audio": [...],
    "model3d": [...], "decision": [...]}`` — the same arrays ``/api/v1/*-models`` return,
    or the opt-in ``Workflow(catalog=...)`` blob. Never fetched here. A kind given as
    anything but a list is not read, as the runner does not read it: its nodes
    are unpriced. A Decide model may also be in the chat list.

    ``strict=True``: a guessed node is not priced; it counts as unpriced and adds
    nothing to ``usd`` (for servers that hold a stranger's money against the
    forecast). Strict also takes as a guess a node whose modelOpts or extraJson
    is not empty (see _sends_free_form). ``exact`` is true only when every
    priced node has a fixed catalog price (an image not billed on usage, or a
    3D model with one price).
    """
    catalogs = catalogs or {}
    strict = bool(strict)
    maps = _entries_by_kind(catalogs)
    graph = _as_planned(graph, catalogs)
    wiring = _Wiring(graph, maps, catalogs)
    usd = 0.0
    priced = unpriced = guessed = 0
    exact = True
    items = []
    for node in _nodes(graph):
        ntype, saved = _ntype(node), node
        kind, model_id, entries = _listed(node, maps)
        if not kind:
            continue   # free/local node
        model = entries[0] if entries else None
        if model is not None and kind == "model3d":
            node = _as_step(node, modelOpts=settings_in_use(_opts(_fields(node)), catalogs, model_id)[0])
        if model is not None:
            u, guesses = _price_entries(node, kind, model_id, entries, wiring)
            if _runner_finds_another(node, kind, model_id, entries, catalogs):
                guesses.append("the run's catalog checks find another entry for this model, or none")
            if _wired_setting(node, wiring):
                guesses.append("a wire sets this step's settings at run time, which the estimate does not know")
        else:
            u, guesses = None, []
        # Strict mode only: free-form settings may hold any key a provider bills by.
        if strict and _sends_free_form(saved):
            guesses = guesses + [FREE_FORM_GUESS]
        item = {"node_id": _nid(node), "type": ntype, "kind": kind, "model": model_id,
                "usd": None, "exact": False, "basis": None}
        if model is not None:
            item.update(parts_note(_as_step(node), model, wiring))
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
