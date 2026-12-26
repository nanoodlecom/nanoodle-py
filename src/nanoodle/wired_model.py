"""A wire can name another model than the one whose settings are saved in the step.

What was saved for that one and means nothing to the new one is left out for the run. The
rest is fitted as always (model_settings.py). A model that the catalog does not list keeps
everything.
"""

import re

from .catalog import MODEL_KINDS, catalog_item
from .model_settings import chat_settings, choices_of, from_list, shape_field
from .models import TEMPERATURE_LOCKED_RE, UNDECLARED_IMAGE_OPTIONS
from .source_shape import is_automatic
from .steps import as_dict, model_of
from .unset import is_unset, js_number, js_string, js_trim, js_truthy
from .video_reference import show_when_ok, video_entry


def fit_wired_model(node, saved, catalog, wired):
    """(fields, not_sent) of ``node`` for the model that a wire named; not_sent is as in model_settings.
    ``saved`` is the step before any wire replaced a field, ``wired`` the ports that a wire brought
    something to."""
    kind = MODEL_KINDS.get(node.type)

    # What was saved can be anything, because the wire replaces it.
    model, old = model_of(node), js_trim(js_string(saved.fields.get("model")))
    row = catalog_item(catalog, kind, model)
    if not row or model == old:
        return node.fields, []
    if node.type == "llm":
        return _for_chat(node, row)
    if kind == "image":
        return _for_pictures(node, row, catalog_item(catalog, kind, old), wired), []
    if kind == "video" and "modelOpts" not in wired:
        return _for_clips(node, video_entry(catalog, model)), []
    return node.fields, []


def _for_chat(node, row):
    """An effort that the model does not list is left to the model."""
    _send, not_sent = chat_settings(node, row)
    fields = dict(node.fields)
    if not_sent:
        fields.pop("reasoningEffort")
    if js_truthy(row.get("capabilities")) and not js_truthy(as_dict(row["capabilities"]).get("reasoning")):
        fields.pop("showThinking", None)
    if TEMPERATURE_LOCKED_RE.search(model_of(node)):
        fields.pop("temperature", None)
    return fields, [{**entry, "used": None} for entry in not_sent]


def _for_pictures(node, row, saved_row, wired):
    """The settings in modelOpts were chosen for the saved model, and so was the shape."""
    fields, opts = dict(node.fields), as_dict(node.fields.get("modelOpts"))
    # An older graph keeps its shape among the settings.
    if is_unset(fields.get("aspect")) and not is_unset(opts.get("aspect_ratio")):
        fields["aspect"] = opts["aspect_ratio"]
    if "modelOpts" not in wired:
        fields["modelOpts"] = fit_options(opts, row_options(row), fields.get("size"))
    # A shape that is left to the saved model is a wish: the next model may name it differently.
    chosen = shape_field(node, saved_row) if saved_row else None
    if node.type != "image" and fields.get("matchSource") is not False and is_automatic(node.fields.get(chosen)):
        fields["matchSource"] = True
    return fields


def _for_clips(node, entry):
    """The options that the new model describes too, each with one of its values. One that needs another choice goes
    with that choice."""
    opts = {}
    for key, value in as_dict(node.fields.get("modelOpts")).items():
        param = entry.params.get(key)
        if not isinstance(param, (dict, list)) or value is None or value == "":
            continue
        param = as_dict(param)
        listed = param.get("type") in ("select", "string", "text")
        values = [choice for choice, _label in choices_of(param)] if listed else []
        if not values or js_string(value) in values:
            opts[key] = value
        elif len(values) > 1:       # one value alone is no choice, so it is left to the model
            default = next((d for d in (entry.defaults.get(key), param.get("default")) if d is not None), values[0])
            opts[key] = from_list(value, values, js_string(default))
    for key in list(opts):
        if not show_when_ok(as_dict(entry.params[key]).get("showWhen"), opts, entry):
            del opts[key]
    return {**node.fields, "modelOpts": opts}


# ---- the settings that a model declares -----------------------------------------

# Not a setting of modelOpts: what the step has a field for, and limits.
_NO_OPTION = re.compile(
    r"^(?:resolutions|aspect_ratio|image_size|seed|loras|markup|negative_prompt|num_inference_steps|guidance_scale"
    r"|enable_prompt_expansion)\Z|^(?:max|min|fixed|target|exact|quote|input|optional|prompt)_"
    r"|_(?:algorithms|dimensions|constraints)\Z")


def _texts(values):
    return [v for v in values if isinstance(v, str) and v] if isinstance(values, list) else []


def _range(entry):
    """The limits of a setting, or None when the entry does not have both."""
    def limit(short, long):
        value = entry.get(long) if entry.get(short) is None else entry[short]
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    low, high = limit("min", "minimum"), limit("max", "maximum")
    if low is None or high is None or high <= low:
        return None
    return {"min": low, "max": high, "int": entry.get("type") == "integer", "default": entry.get("default")}


def row_options(row):
    """The settings that an image model declares in its supported_parameters, and those that the catalog leaves out:
    name -> {"values"} (texts), {"min", "max"}, {"onoff": True} or {} (anything goes), with the default. "only" is the
    other choice that one needs: its name ("size" is the step's own) and the values that will do. "hidden": the editor
    does not offer it, because each of its values comes with inputs and prices of its own."""
    model = js_string(row.get("id"))
    undeclared = next((options for ids, options in UNDECLARED_IMAGE_OPTIONS if ids.search(model)), {})
    parameters = {**undeclared, **as_dict(row.get("supported_parameters"))}
    listed = [(name, d, as_dict(d)) for name, d in parameters.items() if isinstance(d, (dict, list))]
    out = {}
    for name, d, entry in listed:
        if _NO_OPTION.search(name):
            continue
        values = next(filter(None, map(_texts, (d, entry.get("values"), entry.get("options")))), None)
        default = entry.get("default")
        if values:      # Without a default there is one more choice: a blank leaves it to the model.
            out[name] = {"values": ["", *values] if len(values) > 1 and default is None else values, "default": default,
                         "hidden": js_truthy(entry.get("settings"))}
        elif entry.get("type") in ("boolean", "string"):
            out[name] = {"onoff": entry["type"] == "boolean", "default": default}
        elif _range(entry):
            out[name] = _range(entry)
    sizes = _texts(parameters.get("resolutions"))

    def choice_with(value):
        return "size" if value in sizes else next((name for name in out if value in out[name].get("values", ())), None)
    for name, _d, entry in listed:
        only = next(filter(js_truthy, (entry.get("applies_to"), entry.get("formats"))), [])
        only = only if isinstance(only, list) else [only]
        needs = only and choice_with(only[0])
        if needs and name in out:
            out[name]["only"] = needs, only
        # One value of a choice can have settings of its own: "gif" holds those of that output_format.
        owner = choice_with(name) if name not in out else None
        for key, own in entry.items() if owner else ():
            if _range(as_dict(own)):
                out[key] = {**_range(own), "only": (owner, [name])}
    return out


def fit_options(opts, declared, size):
    """The settings saved for one model, cut to what another declares: its names, its values, and what
    the other choices allow."""
    def fits(entry, value):
        if entry.get("values"):
            return js_string(value) in entry["values"]
        return entry.get("min") is None or entry["min"] <= js_number(value) <= entry["max"]
    out = {name: value for name, value in opts.items() if name in declared and fits(declared[name], value)}
    for name in list(out):
        needs, values = declared[name].get("only", (None, ()))
        if not needs:
            continue
        now = size if needs == "size" else declared[needs].get("default") if out.get(needs) is None else out[needs]
        if js_string(now) not in map(js_string, values):
            del out[name]
    return out
