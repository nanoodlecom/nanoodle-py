"""Check asset plans and parents before any paid step. The shared maker renders the assets."""

import re

from .errors import NanoodleError
from .fields import is_blank, number_of
from .graph import ART_GENERATORS, ART_STEPS, MOTION_STEPS
from .iodef import SETTING_SPECS
from .motion_plan import parse_json
from .prompt_caps import utf16_len
from .unset import _JS_SPACE, js_trim

_PARENTS = ("parentA", "parentB")
_WRONG_DNA = "Connect the DNA output of a Creature Breeder to each parent, or leave it blank."
_WRONG_PLAN = "Use a JSON design plan for the selected asset."
_MISMATCH = "Connect the design plan to a matching asset or Art Director target."
_COLOR = re.compile("#[a-fA-F0-9]{6}")
_RAW_ASSET = re.compile(rf'data:[^:,{_JS_SPACE}]*,|blob:|"kind"[{_JS_SPACE}]*:[{_JS_SPACE}]*"creature"', re.I | re.ASCII)
_CONTROLS = {kind: {row[0]: row for row in SETTING_SPECS[kind] if row[0] not in (*_PARENTS, "plan")}
             for kind in ART_GENERATORS}


def design_target(fields, *, node_id=None):
    """A missing target defaults to a creature. An explicit blank or null is invalid."""
    value = fields.get("target", "creaturebreeder")
    target = js_trim(value).lower() if isinstance(value, str) else None
    if target not in ART_GENERATORS:
        raise NanoodleError("Choose Creature Breeder, Spell Forge or Living Worlds.",
                            code="invalid-setting", node_id=node_id)
    return target


def _read_object(text, limit, message):
    if isinstance(text, str) and utf16_len(text) <= limit:
        try:
            obj = parse_json(text)
            if isinstance(obj, dict):
                return obj
        except (ValueError, RecursionError):
            pass
    raise NanoodleError(message, code="invalid-setting")


def _check_parent(text):
    if is_blank(text):
        return
    obj = _read_object(text, 2048, _WRONG_DNA)
    families = _CONTROLS["creaturebreeder"]["family"][4]
    traits = obj.get("traits")
    if (len(obj) != 8 or text.count(":") != 8
            or obj.get("kind") != "creature" or type(obj.get("v")) not in (int, float) or obj["v"] != 1
            or not all(obj.get(k) in families for k in ("family", "crown", "ears", "tail"))
            or not isinstance(obj.get("color"), str) or not _COLOR.fullmatch(obj["color"])
            or not isinstance(traits, list) or len(traits) != 24
            or not all(type(v) in (int, float) and abs(v) <= 10000 and v == int(v) for v in traits)):
        raise NanoodleError(_WRONG_DNA, code="invalid-setting")


def _read_plan(value, specs):
    if value is None or (isinstance(value, str) and utf16_len(value) <= 16384 and not js_trim(value)):
        return {}
    plan = _read_object(value, 16384, _WRONG_PLAN)
    # All allowed values are scalars without colons, so even escaped duplicate keys get caught.
    if not plan.keys() <= specs.keys() or value.count(":") != len(plan):
        raise NanoodleError(_WRONG_PLAN, code="invalid-setting")
    return plan


def _check_control(spec, value, edited):
    key, _, kind, _, options, *extra = spec
    if not edited:
        if is_blank(value):
            return
        if isinstance(value, str):
            value = js_trim(value).lower()
    if kind == "number":
        n = value if edited else number_of(value)
        low, high = extra[0]["min"], extra[0]["max"]
        whole = key != "duration"
        if type(n) not in (int, float) or not low <= n <= high or (whole and n != int(n)):
            raise NanoodleError("Set %s to a %snumber from %s to %s."
                                % (key, "whole " if whole else "", low, high), code="invalid-setting")
    elif kind == "select":
        if value not in options:
            raise NanoodleError("Choose %s from %s." % (key, ", ".join(options)), code="invalid-setting")
    elif not isinstance(value, str) or (value and not _COLOR.fullmatch(value)):
        raise NanoodleError("Use an accent color such as #48c4ab or leave it blank.", code="invalid-setting")


def _check_brief(fields, pending):
    for key, message, code in (("prompt", "Describe the design change for Art Director.", "missing-input"),
                               ("model", "Choose a chat model for Art Director.", "no-model")):
        if key not in pending and (not isinstance(fields.get(key), str) or is_blank(fields[key])):
            raise NanoodleError(message, code=code)
    if any(key not in pending and _RAW_ASSET.search(fields[key]) for key in ("prompt", "model")):
        raise NanoodleError("Art Director takes a text brief and a design plan. Connect artwork and DNA to the asset.",
                            code="invalid-input")


def _target(node):
    return design_target(node.fields) if node.type == "artdirector" else node.type


def check_design_settings(node, pending, complete):
    """A hand-written plan overrides individual settings. A generated plan replaces all of them."""
    fields, specs = node.fields, _CONTROLS[_target(node)]
    if node.type == "artdirector":
        _check_brief(fields, pending)
    if node.type == "creaturebreeder":
        for key in _PARENTS:
            if key not in pending:
                _check_parent(fields.get(key))
    edits = {} if "plan" in pending else _read_plan(fields.get("plan"), specs)
    for key, spec in specs.items():
        if key in edits:
            _check_control(spec, edits[key], True)
        elif not complete and node.type != "artdirector" and key not in pending:
            _check_control(spec, fields.get(key), False)


def check_design_sources(node, graph, links, certain=None):
    """Check matching targets after overrides. A conditional wire is checked once it carries a value."""
    if node.type not in (*ART_STEPS, *MOTION_STEPS):
        return
    for link in links:
        if certain is not None and link.from_node not in certain:
            continue
        source = graph.node(link.from_node)
        port, to = link.from_port, link.to_port
        if to == "plan" and ((source.type == "motiondirector" and node.type in ART_STEPS) or
                             (source.type in ART_STEPS and port == "plan" and node.type in MOTION_STEPS)):
            raise NanoodleError(_MISMATCH, code="invalid-setting")
        if source.type not in ART_STEPS or node.type not in ART_STEPS or to in ("runIf", "timeoutMs"):
            continue
        if port == "dna" and node.type == "creaturebreeder" and to in _PARENTS:
            continue
        if port == to == "plan":
            if _target(source) != _target(node):
                raise NanoodleError(_MISMATCH, code="invalid-setting")
        elif port == "plan":
            raise NanoodleError("Connect the design plan to the plan input.", code="invalid-input")
        elif port == "dna" or to in _PARENTS:
            raise NanoodleError(_WRONG_DNA, code="invalid-input")
        elif to == "plan":
            raise NanoodleError("Connect a design plan to this input.", code="invalid-input")
