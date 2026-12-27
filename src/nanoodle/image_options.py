"""The settings that a picture model takes in ``modelOpts``: those that its catalog row declares, and those that the
catalog leaves out, which are in page_assets/image-settings.json.

All of them have the form that the catalog gives those of video models: name -> {"type", "label", "options" ([{"value"}]),
"min", "max", "default", "showWhen"}. ``showWhen`` names the other choices that one needs, "size" being the step's own.
"""

import json
import math
import re
from functools import cache
from pathlib import Path

from .fields import number_of
from .own_mask import OWN_MASK
from .steps import as_dict
from .unset import js_string, js_truthy

# Model options may tune a generation, but not replace what the step owns or
# carry routing and authentication settings.
_PROTECTED_OPT_RE = re.compile(
    r"(?:model|prompt|size|n|responseformat|image|images|imageurl|imagedataurl|mask|maskurl|maskdataurl|key|apikey"
    r"|xapikey|token|accesstoken|authorization|auth|headers|url|endpoint|baseurl|method|body|credentials|proxy|runid"
    r"|requestid|isapirequest|paymentsource|paymentid|tojson|proto|prototype|constructor)", re.I | re.ASCII)


def image_model_opts(opts):
    if not isinstance(opts, dict):
        return {}
    return {k: v for k, v in opts.items() if not _PROTECTED_OPT_RE.fullmatch(re.sub(r"[_-]", "", js_string(k)))}


# ---- the settings that the catalog declares --------------------------------------

# Not a setting of modelOpts: what the step has a field for, and limits.
_NO_OPTION = re.compile(
    r"^(?:resolutions|aspect_ratio|image_size|seed|loras|markup|negative_prompt|num_inference_steps|guidance_scale"
    r"|enable_prompt_expansion)\Z|^(?:max|min|fixed|target|exact|quote|input|optional|prompt)_"
    r"|_(?:algorithms|dimensions|constraints)\Z")


def _label(key):
    return (key[:1].upper() + key[1:]).replace("_", " ")


def _texts(values):
    return [v for v in values if isinstance(v, str) and v] if isinstance(values, list) else []


def _choices(values):
    return [{"value": value} for value in values]


def _range(name, entry, show_when=None):
    """A setting with limits, or None when the entry does not have both."""
    def limit(short, long):
        value = entry.get(long) if entry.get(short) is None else entry[short]
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    low, high = limit("min", "minimum"), limit("max", "maximum")
    if low is None or high is None or high <= low:
        return None
    return {"type": "integer" if entry.get("type") == "integer" else "number", "label": _label(name), "min": low,
            "max": high, "default": entry.get("default"), "showWhen": show_when}


def _declared_options(parameters):
    """The settings in the supported_parameters of a row. ``hidden``: the editor does not offer it, because each of its
    values comes with inputs and prices of its own."""
    parameters, out = as_dict(parameters), {}
    listed = [(name, d, as_dict(d)) for name, d in parameters.items() if isinstance(d, (dict, list))]
    for name, d, entry in listed:
        if _NO_OPTION.search(name):
            continue
        values = next(filter(None, map(_texts, (d, entry.get("values"), entry.get("options")))), None)
        default = entry.get("default")
        if values:      # Without a default there is one more choice: a blank leaves it to the model.
            out[name] = {"type": "select", "label": _label(name), "default": default, "hidden": js_truthy(entry.get("settings")),
                         "options": _choices(["", *values] if len(values) > 1 and default is None else values)}
        elif entry.get("type") in ("boolean", "string"):
            out[name] = {"type": "boolean" if entry["type"] == "boolean" else "text", "label": _label(name),
                         "default": default}
        elif found := _range(name, entry):
            out[name] = found
    sizes = _texts(parameters.get("resolutions"))

    def choice_with(value):
        return "size" if value in sizes else next(
            (name for name in out if {"value": value} in out[name].get("options", ())), None)
    for name, _d, entry in listed:
        only = next(filter(js_truthy, (entry.get("applies_to"), entry.get("formats"))), [])
        only = only if isinstance(only, list) else [only]
        needs = only and choice_with(only[0])
        if needs and name in out:
            out[name]["showWhen"] = {needs: only}
        # One value of a choice can have settings of its own: "gif" holds those of that output_format.
        owner = choice_with(name) if name not in out else None
        for key, own in entry.items() if owner else ():
            if found := _range(key, as_dict(own), {owner: [name]}):
                out[key] = found
    return out


# ---- those that it leaves out ----------------------------------------------------

@cache
def _table():
    """(model -> its row, the names that are no setting's own)."""
    table = json.loads(Path(__file__).with_name("page_assets").joinpath("image-settings.json").read_text("utf-8"))
    return {model: row for row, models in table["settings"].items() for model in models.split(" ")}, table["names"]


@cache
def _more_options(model):
    """How a row of the table is written: docs/SPEC-engine.md. ``more``: the setting comes from the table. ``numeric``: its
    choices are numbers. ``scope``: "+" only for a step that gets a picture, "-" only for one that gets none. ``cost``:
    value -> what it does to the listed price, see option_cost."""
    row = _table()[0].get(model)
    return dict(map(_read_option, row.split(";"))) if row else {}


def _read_option(text):
    scope, key, takes, when, cost = re.fullmatch(r"([+-]?)(\w+)=([^?$]*)((?:\?[^?$]+)*)(\$.*)?", text, re.A).groups()
    pairs = [pair.split("=") for pair in when.split("?") if pair]
    option = {"label": _table()[1].get(key) or _label(re.sub("([a-z])([A-Z])", r"\1 \2", key)), "more": True, "scope": scope,
              "showWhen": {on: values.split("|") for on, values in pairs} or None, "default": None}
    limits = re.fullmatch(r"(-?[0-9.]+)\.\.(-?[0-9.]+)(?:/([0-9.]+))?(?:@(-?[0-9.]+))?", takes)
    if takes in ("on", "off"):
        option.update(type="boolean", default=takes == "on")
    elif limits:
        low, high, step, usual = map(number_of, limits.groups())
        option.update(type="number" if (step or 1) % 1 else "integer", min=low, max=high, default=usual)
    elif takes == "text":
        option["type"] = "text"
    else:
        values = takes.removeprefix("#").split("|")
        usual = next((value for value in values if value.startswith("*")), values[0]).removeprefix("*")
        option.update(type="select", numeric=takes.startswith("#"), default=usual or None,
                      options=_choices(value.removeprefix("*") for value in values))
    if cost:
        parts = [re.fullmatch(r"([^*+~]+)(?:([*+])([0-9.]+))?(~?)", part).groups() for part in cost[1:].split(",") if part]
        option["cost"] = {value: {"times": float(x) if by == "*" else 1, "plus": float(x) if by == "+" else 0,
                                  "more": bool(more)} for value, by, x, more in parts}
    return key, option


# ---- both ------------------------------------------------------------------------

def row_options(row):
    """All settings of the model of a catalog row. What the row declares wins, but a plain number there is a limit and
    no setting. ``noMask``: not for Inpaint."""
    model, declared = js_string(row.get("id")), as_dict(row.get("supported_parameters"))
    out = _declared_options(declared)
    for name, option in _more_options(model).items():
        if name not in out and declared.get(name) is not True and not isinstance(declared.get(name), (dict, list)):
            out[name] = option
    for name in OWN_MASK[model]["without"] if model in OWN_MASK else ():
        if name in out:
            out[name] = {**out[name], "noMask": True}
    return out


def suits_step(option, ntype):
    """Can a step of this type use the setting?"""
    scope = option.get("scope")
    return (not scope or (scope == "+") == (ntype != "image")) and not (option.get("noMask") and ntype == "inpaint")


def _value_for(option, value):
    """The value as this setting takes it, or None when it does not."""
    if option.get("options"):
        value = js_string(value)
        if {"value": value} not in option["options"]:
            return None
        return number_of(value) if option.get("numeric") else value
    if option.get("min") is None:
        return value
    x = number_of(value)
    fits = x is not None and option["min"] <= x <= option["max"] and (option["type"] != "integer" or isinstance(x, int))
    return x if fits else None


def fit_options(opts, declared, size):
    """The settings saved for one model, cut to what another has: its names, its values in its own type, and what the
    other choices allow."""
    out = {}
    for name, saved in as_dict(opts).items():
        # Without a kind of its own a setting takes everything, also nothing.
        value = _value_for(declared[name], saved) if name in declared else None
        if value is not None or (name in declared and saved is None and not declared[name].get("options")
                                 and declared[name].get("min") is None):
            out[name] = value
    for name in list(out):
        for on, values in (declared[name].get("showWhen") or {}).items():
            now = size if on == "size" else as_dict(declared.get(on)).get("default") if out.get(on) is None else out[on]
            if js_string(now) not in map(js_string, values):
                out.pop(name, None)
    return out


def option_cost(model, opts):
    """What the settings of a model that the catalog leaves out do to its listed price: {"times", "plus", "more", "known"}.
    The price is multiplied first. ``more``: it can be more than that. ``known``: the settings that this answers for."""
    total = {"times": 1, "plus": 0, "more": False, "known": []}
    for name, option in _more_options(model).items():
        chosen, cost = as_dict(opts).get(name), option.get("cost")
        if chosen is None or chosen == "":
            continue
        value = js_string(chosen) == "true" if option["type"] == "boolean" else _value_for(option, chosen)
        if value is not None or cost is not None:
            total["known"].append(name)
        if cost is None:
            continue
        if value is None:
            total["more"] = True
            continue

        def place(value, option=option):
            """Where a value stands among the others."""
            if option.get("options"):
                values = [each["value"] for each in option["options"]]
                return values.index(js_string(value)) if js_string(value) in values else -1
            return math.nan if value is None else float(value)
        own = cost.get(js_string(value)) or {
            "times": 1, "plus": 0, "more": not cost and place(value) > place(option["default"])}
        total["times"] *= own["times"]
        total["plus"] += own["plus"]
        total["more"] = total["more"] or own["more"]
    return total
