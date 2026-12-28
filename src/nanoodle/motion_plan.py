"""The motion plan shared by Animate 2D and Motion director (docs/SPEC-motion-diff.md)."""

import json
import re

from .errors import NanoodleError
from .fields import indented_json
from .graph import DIRECTOR_TARGETS
from .prompt_caps import utf16_len
from .unset import js_number, js_trim

SCENES = ("fireflies", "current", "stars", "aurora", "petals", "galaxy", "rain")
INVALID_TARGET = "Choose Animate 2D, Particle morph or Ink transition."
PATH_CHOICES = ("drift", "orbit", "figure8", "bounce", "still")
PLAN_CONTROLS = ("path", "size", "travel")
_PATHS = (*PATH_CHOICES, "custom")
# Keep the keys in the order of the lines in motion.json. A model edits that file by line.
_DEFAULTS = {"path": "drift", "x": 50, "y": 50, "size": 42, "travel": 18, "tilt": 0, "cycles": 1, "trail": 0,
             "effect": "none", "points": []}
_LIMITS = (("x", 0, 100), ("y", 0, 100), ("size", 1, 100), ("travel", 0, 45), ("tilt", -360, 360),
           ("cycles", 1, 6), ("trail", 0, 8))


def director_target(fields, *, node_id=None):
    """Only an absent setting selects the legacy default. A saved null or blank must stop the edit."""
    value = fields.get("target", "animate2d")
    target = js_trim(value).lower() if isinstance(value, str) else None
    if target not in DIRECTOR_TARGETS:
        raise NanoodleError(INVALID_TARGET, code="invalid-setting", node_id=node_id)
    return target


def parse_json(text):
    """Read every number as a double, even a whole one too long for Python's int reader."""
    def invalid(name):
        raise ValueError(name)
    return json.loads(text, parse_int=float, parse_constant=invalid)


def read_json(text, what, *, code="invalid-setting"):
    """A trimmed motion plan or sprite layout. A model may have put one fence around the JSON."""
    if utf16_len(text) > 16384:
        raise NanoodleError(what + " is too long. Keep it under 16 KB.", code=code)
    fenced = re.fullmatch(r"```(?:json)?(.*)```", text, re.I | re.S | re.ASCII)
    try:
        return parse_json(fenced[1] if fenced else text)
    except (ValueError, RecursionError):
        raise NanoodleError(what + " needs valid JSON.", code=code) from None


def _number(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def _valid_points(points):
    if not 2 <= len(points) <= 16:
        return False
    for i, point in enumerate(points):
        if not isinstance(point, list) or len(point) != 3 or not all(_number(n, 0, 100) for n in point):
            return False
        time = point[0]
        if time == 100 or (time <= points[i - 1][0] if i else time != 0):
            return False
    return True


def read_plan(value=None, fields=None, *, code="invalid-setting", path_pending=False):
    """Fill gaps in a plan from the Animate 2D controls, then from the editor defaults."""
    def refuse(message):
        raise NanoodleError(message, code=code)

    if value is None:
        value = {}
    elif isinstance(value, str):
        raw = js_trim(value)
        if not raw:
            value = {}
        elif raw.lower() in _PATHS:
            value = {"path": raw.lower()}
        else:
            value = read_json(raw, "The motion plan", code=code)
    elif not isinstance(value, dict):
        refuse("Use a motion plan or a path name.")
    if not isinstance(value, dict) or value.keys() - _DEFAULTS.keys():
        refuse("Use a motion plan with path, x, y, size, travel, tilt, cycles, trail, effect or points.")
    plan = {**_DEFAULTS, "points": [], **value}
    # Only the card's controls accept numeric text. Its cycles and effect belong to the particle layer.
    for key in PLAN_CONTROLS:
        if key in value or not fields or (control := fields.get(key)) in (None, ""):
            continue
        if isinstance(control, str):
            raw = js_trim(control)
            if key == "path":
                control = raw.lower() or _DEFAULTS[key]
            elif raw:
                control = js_number(raw)
        plan[key] = control
    # During preflight a wire may still choose "custom". Check the points now and the delivered path later.
    if path_pending and "path" not in value and isinstance(plan["points"], list) and plan["points"]:
        plan["path"] = "custom"
    if plan["path"] not in _PATHS:
        refuse("Choose drift, orbit, figure8, bounce, still or custom.")
    if plan["effect"] not in ("none", *SCENES):
        refuse("Set the motion plan effect to none, fireflies, current, stars, aurora, petals, galaxy or rain.")
    for name, low, high in _LIMITS:
        number, whole = plan[name], name in ("cycles", "trail")
        if not _number(number, low, high) or (whole and int(number) != number):
            refuse("Set %s to a %snumber from %s to %s." % (name, "whole " if whole else "", low, high))
    points = plan["points"]
    if not isinstance(points, list) or (plan["path"] != "custom" and points):
        refuse("Only a custom path takes a list of points.")
    if plan["path"] == "custom" and not _valid_points(points):
        refuse("Use 2 to 16 [time %, x %, y %] points. Start at 0 and increase time to less than 100. "
               "The last part returns to the start.")
    return plan


def write_plan(plan):
    """Write a checked plan in the same format as the editor."""
    return indented_json(plan)
