"""Workflow public interface: derive inputs / outputs / settings and resolve
user-supplied keys. Mirrors play.html deriveInputs / deriveOutputs / deriveSettings."""

import re
from dataclasses import dataclass, field as dc_field
from typing import Any, List, Optional

from .errors import NanoodleError
from .graph import (MAX_FRAMES, NODE_TYPES, display_name, locked_node, optional_node,
                    topo_order, wired_frames_floor)


@dataclass
class InputSpec:
    key: str
    node_id: str
    field: str
    kind: str                  # textarea | image | audio | video | model3d | choice
    label: str
    optional: bool = False
    default: Optional[str] = None
    options: Optional[List[str]] = None
    node_name: Optional[str] = None   # the node's custom name, if any


@dataclass
class OutputSpec:
    key: str
    node_id: str
    type: str
    ports: List[str] = dc_field(default_factory=list)


@dataclass
class SettingSpec:
    key: str
    node_id: str
    field: str
    kind: str                  # model | number | select | boolean | text | textarea
    label: str
    default: Optional[Any] = None
    options: Optional[List[str]] = None
    node_name: Optional[str] = None
    min: Optional[float] = None
    max: Optional[float] = None


# INPUT_SPECS (play.html 3140-3155) — field, label, kind, optional, default.
INPUT_SPECS = {
    "text":    [("text",   "Text",              "textarea", False, None)],
    "upload":  [("image",  "Image",             "image",    False, None)],
    "aupload": [("audio",  "Audio",             "audio",    False, None)],
    "vupload": [("video",  "Video",             "video",    False, None)],
    "mupload": [("model",  "3D file",           "model3d",  False, None)],
    "llm":     [("prompt", "Prompt",            "textarea", False, None),
                ("system", "System prompt",     "textarea", True,
                 "You are a helpful, concise assistant.")],
    "image":   [("prompt", "Image prompt",      "textarea", False, None)],
    "tvideo":  [("prompt", "Video prompt",      "textarea", False, None)],
    "music":   [("prompt", "Style / prompt",    "textarea", False, None)],
    "remix":   [("prompt", "Style / direction", "textarea", False, None)],
    "tts":     [("prompt", "Text to speak",     "textarea", False, None)],
    "endpoint": [("prompt", "Prompt",           "textarea", False, None)],
}

# SETTING_SPECS (play.html 3234-3310) — per-node knobs that are not IO shape.
_ASPECTS = ["16:9", "9:16", "1:1", "4:3", "3:4"]
_SIZES = ["1024x1024", "1024x1536", "1536x1024", "auto"]   # play.html SIZES verbatim
SETTING_SPECS = {
    "llm": [("model", "Model", "model", None, None),
            ("temperature", "Temperature", "number", "0.8", None),
            ("maxTokens", "Max tokens", "number", None, None),
            ("format", "Output format", "select", "Text", ["Text", "JSON"]),
            ("reasoningEffort", "Reasoning effort", "select", "default",
             ["default", "low", "medium", "high"]),
            ("showThinking", "Show thinking", "boolean", None, None)],
    "vision": [("model", "Model", "model", None, None),
               ("q", "Question", "textarea", "Describe this image.", None)],
    "decide": [("model", "Model", "model", None, None),
               ("mode", "Decide", "select", "pick", ["pick", "choose", "score", "yesno"]),
               ("question", "Question", "textarea", None, None),
               ("options", "Labels (one per line)", "textarea", None, None),
               ("levels", "Scale (worst → best, one per line)", "textarea",
                "poor\nokay\ngood\ngreat", None),
               ("gate", "Gate: stop downstream on no", "boolean", None, None)],
    "image": [("model", "Model", "model", None, None),
              ("size", "Image size", "select", "1024x1024", _SIZES),
              ("variations", "Variations", "number", "1", None),
              ("seed", "Seed", "number", None, None)],
    "edit": [("model", "Model", "model", None, None),
             ("prompt", "Edit instruction", "textarea", None, None),
             ("size", "Image size", "select", "1024x1024", _SIZES),
             ("seed", "Seed", "number", None, None)],
    "tvideo": [("model", "Model", "model", None, None),
               ("resolution", "Resolution", "select", "", None),
               ("aspect", "Aspect ratio", "select", "16:9", _ASPECTS),
               ("duration", "Duration", "select", "5", ["5", "10"])],
    "ivideo": [("model", "Model", "model", None, None),
               ("prompt", "Motion prompt", "textarea", None, None),
               ("resolution", "Resolution", "select", "", None),
               ("aspect", "Aspect ratio", "select", "16:9", _ASPECTS),
               ("duration", "Duration", "select", "5", ["5", "10"])],
    "vedit": [("model", "Model", "model", None, None),
              ("prompt", "Edit instruction", "textarea", None, None),
              ("resolution", "Resolution", "select", "", None)],
    "lipsync": [("model", "Model", "model", None, None),
                ("prompt", "Guidance prompt", "textarea", None, None),
                ("resolution", "Resolution", "select", "", None)],
    "music": [("model", "Model", "model", None, None),
              ("lyrics", "Lyrics", "textarea", None, None),
              ("instrumental", "Instrumental", "boolean", None, None),
              ("duration", "Duration (s)", "number", None, None),
              ("negative_prompt", "Negative prompt", "textarea", None, None),
              ("seed", "Seed", "number", None, None)],
    "remix": [("model", "Model", "model", None, None),
              ("lyrics", "Lyrics", "textarea", None, None),
              ("duration", "Duration (s)", "number", None, None)],
    "tts": [("model", "Model", "model", None, None),
            ("voice", "Voice", "text", None, None),
            ("speed", "Speed", "number", "1", None),
            ("instructions", "Voice instructions", "textarea", None, None)],
    "transcribe": [("model", "Model", "model", None, None),
                   ("language", "Language", "text", "auto", None)],
    "cleanvoice": [("model", "Model", "model", None, None),
                   ("url", "Public link (when nothing is wired)", "text", None, None)],
    "model3d": [("model", "Model", "model", None, None)],
    "endpoint": [("url", "URL", "text", "http://127.0.0.1:8787/v1/chat/completions", None),
                 ("mode", "Mode", "select", "chat", ["chat", "image", "video", "audio", "json"]),
                 ("model", "Model", "text", "local", None),
                 ("auth", "Authorization (optional)", "text", "", None)],
    "join": [("sep", "Separator (use \\n for a line break)", "text", " ", None)],
    "inpaint": [("model", "Model", "model", None, None),
                ("size", "Image size", "select", "1024x1024", _SIZES),
                ("seed", "Seed", "number", None, None)],
    # local media knobs (play.html SETTING_SPECS) — shape-affecting for vframes
    "render3d": [("mode", "Output", "select", "image", ["image", "video"]),
                 ("azimuth", "Azimuth (degrees)", "number", "35", None),
                 ("elevation", "Elevation (degrees)", "number", "18", None),
                 ("distance", "Distance (multiple of size)", "number", "1.9", None),
                 ("width", "Width", "number", "800", None), ("height", "Height", "number", "600", None),
                 ("background", "Background", "select", "dark", ["dark", "light", "transparent"]),
                 ("clipAxis", "Slice axis", "select", "none", ["none", "x", "y", "z"]),
                 ("clipPos", "Slice position", "number", "0", None),
                 ("clipSweep", "Sweep the slice", "boolean", False, None),
                 ("explode", "Separate parts", "number", "0", None),
                 ("isolate", "Isolate part", "text", "", None),
                 ("animClip", "Animation clip", "text", "", None),
                 ("animTime", "Animation time (s)", "number", "0", None),
                 ("turntable", "Turntable (degrees)", "number", "360", None),
                 ("duration", "Duration (s)", "number", "2", None),
                 ("fps", "Frames per second", "number", "24", None)],
    "slice-3d": [("preset", "Preset", "select", "default", ["default", "character"]),
                 ("clip", "Animation clip", "text", "", None), ("frames", "Pose frames", "number", "1", None),
                 ("slices", "Slices", "number", "48", None), ("resolution", "Tile resolution", "number", "48", None),
                 ("palette", "Palette colors", "number", "16", None), ("outline", "Outline", "boolean", True, None),
                 ("upAxis", "Up axis", "select", "auto", ["auto", "x", "y", "z"])],
    "sprite-stack-render": [("yaw", "Yaw (degrees)", "number", "35", None), ("pitch", "Pitch (degrees)", "number", "30", None),
                            ("spacing", "Layer spacing", "number", "1", None), ("scale", "Pixel scale", "number", "3", None),
                            ("turntable", "Record turntable", "boolean", False, None), ("duration", "Duration (s)", "number", "3", None),
                            ("fps", "Frames per second", "number", "24", None), ("yawStart", "Start yaw", "number", "0", None),
                            ("yawEnd", "End yaw", "number", "360", None)],
    "resize": [("mode", "Mode", "select", "fit", ["fit", "fill", "exact"]),
               ("width", "Width", "number", None, None),
               ("height", "Height", "number", None, None)],
    "vframes": [("dir", "Start from", "select", "end", ["end", "start"]),
                ("frames", "Frames", "number", "1", None),
                ("gap", "Gap (s)", "number", "0.5", None),
                # Unset uses gap in seconds. An explicit 1 selects consecutive frames.
                ("stride", "Stride (every Nth frame)", "number", None, None),
                ("startSec", "Range start (s)", "number", None, None),
                ("endSec", "Range end (s)", "number", None, None)],
    "combine": [("dedup", "Trim duplicate seam frame", "boolean", True, None)],
    "soundtrack": [("loop", "Loop audio to fill video", "boolean", False, None)],
    "trim": [("start", "Start (s)", "number", "0", None),
             ("length", "Length (s)", "number", "30", None)],
    "extractaudio": [("start", "Start (s)", "number", "0", None),
                     ("length", "Length (s)", "number", None, None)],
}


def _field_default(node, field, spec_default):
    v = node.fields.get(field)
    if v is not None and str(v) != "":
        return v if isinstance(v, str) else v
    return spec_default


def derive_inputs(graph, catalog=None):
    """Inputs = INPUT_SPECS fields not fed by a wire (+ inpaint/choice/3D specials).

    An author-marked optional node (fields.optional, graph.optional_node) makes every
    input it surfaces optional, exactly as nanoodle-js io.mjs does.
    ``catalog`` shapes the 3D node's image/prompt inputs from the model's modalities.
    """
    out = []
    wires = _WireIndex(graph)
    for node in graph.nodes.values():
        if locked_node(node):
            continue
        fed = lambda port: wires.fed(node.id, port)  # noqa: E731
        name = (str(node.name).strip() or None) if node.name else None
        author_optional = optional_node(node)
        if node.type == "inpaint":
            if not fed("prompt"):
                out.append(InputSpec("", node.id, "prompt", "textarea", "What to paint in",
                                     optional=author_optional,
                                     default=_field_default(node, "prompt", None), node_name=name))
            img_fed, mask_fed = fed("image"), fed("mask")
            if not img_fed:
                out.append(InputSpec("", node.id, "image", "image",
                                     "Image" if mask_fed else "Image — brush the area to repaint",
                                     optional=author_optional,
                                     default=_field_default(node, "image", None), node_name=name))
            if not mask_fed:
                # derived whenever the mask port is unwired — including the
                # neither-wired case (play.html's combined upload+brush control
                # writes BOTH fields.image and fields.mask); a baked fields.mask
                # satisfies the required-input check.
                out.append(InputSpec("", node.id, "mask", "image", "Mask (white = repaint)",
                                     optional=author_optional,
                                     default=_field_default(node, "mask", None), node_name=name))
            continue
        if node.type == "choice":
            opts = [s.strip() for s in str(node.fields.get("options") or "").split("\n") if s.strip()]
            sel = node.fields.get("selected")
            out.append(InputSpec("", node.id, "selected", "choice", "Choice",
                                 optional=author_optional,
                                 default=sel if sel in opts else (opts[0] if opts else None),
                                 options=opts, node_name=name))
            continue
        if node.type == "model3d":
            _append_model3d_inputs(out, node, catalog, author_optional, name, fed)
            continue
        for (field, label, kind, optional, spec_def) in INPUT_SPECS.get(node.type, []):
            if fed(field):
                continue  # a wire feeds this field — hide the control
            # A wired text port is the prompt. The textarea stays optional.
            if node.type == "endpoint" and field == "prompt" and fed("text"):
                optional = True
            out.append(InputSpec("", node.id, field, kind, label,
                                 optional=optional or author_optional,
                                 default=_field_default(node, field, spec_def), node_name=name))
    _assign_input_keys(out)
    return out


def _append_model3d_inputs(out, node, catalog, author_optional, name, fed):
    """Image and/or prompt, from the model's modalities. Either one is enough
    when the model accepts both; the runner says so if neither is present."""
    from .estimate import model3d_input_mods
    mods = model3d_input_mods(node.fields.get("model"), catalog)
    img_fed = fed("image")
    if mods["image"] and not img_fed:
        # Mesh models (rigging): the model wire is the required input and
        # the image is only a reference — never promote it to required.
        out.append(InputSpec("", node.id, "image", "image", "Image",
                             optional=author_optional or bool(mods["text"]) or bool(mods.get("mesh")),
                             default=_field_default(node, "image", None), node_name=name))
    if mods["text"] and not fed("prompt"):
        # Dual-modality models accept a prompt or an image. Both inputs stay
        # optional here; the runner refuses a run that has neither.
        out.append(InputSpec("", node.id, "prompt", "textarea", "Prompt",
                             optional=author_optional or bool(mods["image"]),
                             default=_field_default(node, "prompt", None), node_name=name))


def _assign_input_keys(inputs):
    """key = friendly name; duplicates get ' 2', ' 3' suffixes (case-insensitive),
    matching JS deriveInputs and SPEC-io's duplicate-key suffixing.

    Friendly name: the node's custom name when the node contributes exactly one
    REQUIRED input (PR #138 flat-label rule) — or exactly one input at all, so an
    author-optional renamed node (e.g. an optional "Style reference" upload) keeps
    its name as the key. Else the generic label.
    """
    per_node = {}
    for spec in inputs:
        per_node.setdefault(spec.node_id, []).append(spec)
    reserved = {}
    for spec in inputs:
        owner = (spec.node_id, spec.field)
        _reserve_key(reserved, f"{spec.node_id}.{spec.field}", owner)
        if len(per_node[spec.node_id]) == 1:
            _reserve_key(reserved, spec.node_id, owner)
    allocate = _key_allocator(reserved)
    for spec in inputs:
        node_inputs = per_node[spec.node_id]
        required = [s for s in node_inputs if not s.optional]
        names = ((len(required) == 1 and required[0] is spec)
                 or (not required and len(node_inputs) == 1))
        if spec.node_name and names:
            cand = spec.node_name
        else:
            cand = spec.label
        spec.key = allocate(cand, (spec.node_id, spec.field))


def _reserve_key(reserved, key, owner):
    key = _norm(key)
    # If multiple canonical addresses fold to the same key, no friendly
    # alias should claim it. The exact canonical spellings remain useful.
    reserved[key] = owner if reserved.get(key, owner) == owner else None


def _key_allocator(reserved):
    """Allocate the final key, not just a count of the unsuffixed name: an
    authored "Out 2" can otherwise collide with the suffix generated for a
    second "Out".

    Each key is the first of "Base", "Base 2", "Base 3", … that is not used yet
    and not reserved for another owner. ``reserved`` maps a normalized key to
    the owner allowed to take it, or to None when nobody may. Trying the
    suffixes one by one for every entry made a graph that repeats one name
    thousands of times quadratic to load, so the allocator remembers, per
    name, the first suffix that is neither used nor reserved at all. Keys
    reserved for this owner are checked separately: there are at most a
    couple per owner.
    """
    used = set()
    next_suffix = {}
    owned = {}
    for key, owner in reserved.items():
        if owner is not None:
            owned.setdefault(owner, []).append(key)

    def allocate(base, owner):
        def candidate(n):
            return base if n == 1 else f"{base} {n}"
        # Names that normalize alike for every suffix share one memo.
        family = (_norm(base), _norm(candidate(2)))
        suffix = next_suffix.get(family, 1)
        while True:
            norm = _norm(candidate(suffix))
            if norm not in used and norm not in reserved:
                break
            suffix += 1
        next_suffix[family] = suffix
        prefix = family[1][:-1]        # the normalized name followed by its space
        for key in owned.get(owner, ()):
            if key in used:
                continue
            n = None
            if key == family[0]:
                n = 1
            elif key.startswith(prefix):
                tail = key[len(prefix):]
                # A suffix longer than the current one is never smaller.
                if (len(tail) <= len(str(suffix)) and re.fullmatch(r"[1-9][0-9]*", tail)
                        and int(tail) >= 2):
                    n = int(tail)
            if n is not None and n < suffix and _norm(candidate(n)) == key:
                suffix = n
        key = candidate(suffix)
        used.add(_norm(key))
        return key

    return allocate


class _WireIndex(object):
    """Lookups for the wires of a graph, so per-node questions do not rescan
    every link. Only wires that count for inspection are indexed, as in
    Graph.port_is_fed and Graph.outbound."""

    __slots__ = ("_into", "_from")

    def __init__(self, graph):
        self._into = {}
        self._from = {}
        for link in graph.valid_links():
            self._into.setdefault(link.to_node, []).append(link.to_port)
            self._from.setdefault(link.from_node, []).append(link)

    def fed(self, node_id, port):
        return any(p == port for p in self._into.get(node_id, ()))

    def outbound(self, node_id):
        """The wires leaving ``node_id``; also lets wired_frames_floor read this index."""
        return self._from.get(node_id, [])


def derive_outputs(graph):
    """Sinks (non-empty outputs, no outgoing link) keyed by display name;
    duplicates suffixed ' 2', ' 3' in topo order; primary port first."""
    order = topo_order(graph)
    wires = _WireIndex(graph)
    sinks = []
    for nid in order:
        node = graph.node(nid)
        spec = node.spec()
        if not spec.get("outputs"):
            continue
        if wires.outbound(nid):
            continue
        sinks.append(node)
    reserved = {}
    for node in sinks:
        _reserve_key(reserved, node.id, node.id)
    allocate = _key_allocator(reserved)
    out = []
    for node in sinks:
        key = allocate(display_name(node), node.id)
        ports = [p for (p, _kind) in NODE_TYPES.get(node.type, {}).get("outputs", [])]
        if node.type == "endpoint":
            from .endpoint import endpoint_out_port
            ports = [endpoint_out_port(node)[0]]
        if node.type == "render3d" and node.fields.get("mode") == "video":
            ports = ["video", "image"]
        # vframes grows frame1..frameN from max(fields.frames, wired floor)
        if node.type == "vframes":
            try:
                authored = max(1, min(MAX_FRAMES, int(node.fields.get("frames") or 1)))
            except (TypeError, ValueError):
                authored = 1
            count = max(authored, wired_frames_floor(wires, node.id))
            ports = ["frame%d" % i for i in range(1, count + 1)]
        out.append(OutputSpec(key, node.id, node.type, ports))
    return out


def derive_settings(graph):
    out = []
    wires = _WireIndex(graph)
    for node in graph.nodes.values():
        name = (str(node.name).strip() or None) if node.name else None
        for (field, label, kind, default, options) in SETTING_SPECS.get(node.type, []):
            if wires.fed(node.id, field):
                continue  # a knob fed by a link is decided upstream
            # vframes frames is shape-affecting — never offer a floor below the
            # highest wired frameK port (mirrors play.html wiredFramesFloor)
            smin = smax = None
            if node.type == "vframes" and field == "frames":
                smin = max(1, wired_frames_floor(wires, node.id))
                smax = MAX_FRAMES
            if node.type == "vframes" and field == "stride":
                smin = 1
            if node.type == "slice-3d":
                if field == "frames":
                    smin, smax = 1, 64
                if node.fields.get("preset") == "character":
                    from .sprite_geometry import preset_fields
                    value = preset_fields(node.fields).get(field, default)
                    default = str(value) if kind == "number" else value
            out.append(SettingSpec("%s.%s" % (node.id, field), node.id, field, kind, label,
                                   default=_field_default(node, field, default),
                                   options=options, node_name=name,
                                   min=smin, max=smax))
        if node.type == "image" and node.fields.get("model") == "custom-civitai":
            out.append(SettingSpec("%s.customCivitaiAir" % node.id, node.id, "customCivitaiAir",
                                   "text", "CivitAI model", default=node.fields.get("customCivitaiAir"),
                                   node_name=name))
    return out


def _norm(s):
    return str(s).strip().lower()


def resolve_input_key(inputs, key, graph):
    """Resolution order (case-insensitive, trimmed):
    1. the input's assigned key (the very name wf.inputs advertises)
    2. "nodeId.field", and bare nodeId when the node has a single input
    3. exact node custom name (node has exactly one derived input -> it; else ambiguous)
    4. the input's label / field name when unique across inputs
    """
    k = _norm(key)
    if not k:
        raise NanoodleError("empty input name")
    # 1. assigned key (unique modulo case; suffixed keys like "Text 2" live here)
    by_key = [s for s in inputs if _norm(s.key) == k]
    if len(by_key) == 1:
        return by_key[0]
    # 2. A friendly label cannot shadow a canonical address. Match the whole
    # qualified address so node IDs containing a dot work as well.
    spelling = str(key).strip()
    for address in (lambda s: f"{s.node_id}.{s.field}", lambda s: s.node_id):
        hits = [s for s in inputs if _norm(address(s)) == k]
        if len(hits) == 1:
            return hits[0]
        if hits:
            exact = [s for s in hits if address(s) == spelling]
            if len(exact) == 1:
                return exact[0]
            raise NanoodleError(
                "input name %r is ambiguous — use one of: %s"
                % (key, ", ".join("%s.%s" % (s.node_id, s.field) for s in hits)))
    # 3. custom node name
    named = [s for s in inputs if s.node_name and _norm(s.node_name) == k]
    if named:
        if len(named) == 1:
            return named[0]
        # Several inputs can share a node name (e.g. a prompt and an optional
        # system message). Its sole required input is still a useful fallback.
        required = [s for s in named if not s.optional]
        if len(required) == 1:
            return required[0]
        raise NanoodleError(
            "input name %r is ambiguous — use one of: %s"
            % (key, ", ".join("%s.%s" % (s.node_id, s.field) for s in named)))
    # 4. label / field name when unique
    for attr in ("label", "field"):
        hit = [s for s in inputs if _norm(getattr(s, attr)) == k]
        if len(hit) == 1:
            return hit[0]
        if len(hit) > 1:
            raise NanoodleError(
                "input name %r is ambiguous — use one of: %s"
                % (key, ", ".join("%s.%s" % (s.node_id, s.field) for s in hit)))
    raise NanoodleError(
        "unknown input %r — available inputs: %s"
        % (key, ", ".join(sorted(s.key for s in inputs)) or "(none)"))


def resolve_setting_key(settings, key, graph):
    """Resolve canonical node settings before friendly names and bare fields."""
    spelling = str(key).strip()
    k = spelling.lower()
    head, dot, field = spelling.rpartition(".")
    if dot and head:
        nid, fld = head.lower(), field.lower()
        wired = dict.fromkeys(l.to_node for l in graph.links if _norm(l.to_port) == fld)
        canonical = {s.node_id: s for s in settings if _norm(s.key) == k}
        for node_id in wired:
            if _norm(f"{node_id}.{fld}") == k:
                canonical[node_id] = None
        # Exact ID spelling disambiguates case variants. A wired canonical
        # address still owns its key, even though it isn't advertised.
        exact = [(node_id, spec) for node_id, spec in canonical.items() if str(node_id) == head]
        addressed = exact or list(canonical.items())
        if len(addressed) == 1:
            _, spec = addressed[0]
            if spec is None:
                raise NanoodleError(
                    "setting %r is wired — a link decides it upstream, it cannot be overridden" % key)
            return spec
        if addressed:
            candidates = [spec.key if spec is not None else f"{node_id}.{fld} (wired)"
                          for node_id, spec in addressed]
            raise NanoodleError(
                "setting name %r is ambiguous — use one of: %s" % (key, ", ".join(candidates)))

        # Friendly dotted names remain valid when no canonical address owns
        # this field ("Writer.model" / "Speech.voice").
        node_ids = {n.id for n in graph.nodes.values() if _norm(display_name(n)) == nid}
        hit = [s for s in settings if s.node_id in node_ids and _norm(s.field) == fld]
        if len(hit) == 1:
            return hit[0]
        if len(hit) > 1:
            raise NanoodleError(
                "setting name %r is ambiguous — use one of: %s"
                % (key, ", ".join(s.key for s in hit)))
        if node_ids.intersection(wired):
            raise NanoodleError(
                "setting %r is wired — a link decides it upstream, it cannot be overridden" % key)
    named = [s for s in settings
             if s.node_name and _norm(s.node_name) == k]
    if len(named) == 1:
        return named[0]
    if len(named) > 1:
        raise NanoodleError(
            "setting name %r is ambiguous — use one of: %s"
            % (key, ", ".join(s.key for s in named)))
    hit = [s for s in settings if _norm(s.field) == k or _norm(s.label) == k]
    if len(hit) == 1:
        return hit[0]
    if len(hit) > 1:
        raise NanoodleError(
            "setting name %r is ambiguous — use one of: %s"
            % (key, ", ".join(s.key for s in hit)))
    raise NanoodleError(
        "unknown setting %r — available settings: %s"
        % (key, ", ".join(sorted(s.key for s in settings)) or "(none)"))
