"""A wire can name another model than the one whose settings are saved in the step.

What was saved for that one and means nothing to the new one is left out for the run. The
rest is fitted as always (model_settings.py). A model that the catalog does not list keeps
everything.
"""

from .catalog import MODEL_KINDS, catalog_item
from .image_options import fit_options, row_options
from .model_settings import chat_effort, choices_of, from_list, shape_field
from .models import TEMPERATURE_LOCKED_RE, current_model
from .source_shape import is_automatic
from .steps import as_dict, model_of
from .unset import is_unset, js_string, js_truthy
from .video_jobs import described, is_other_talk, show_when_ok, with_named_switch
from .video_reference import video_entry, video_lost_mode, video_mode_ok


def fit_wired_model(node, saved, catalog, wired):
    """(fields, not_sent) of ``node`` for the model that a wire named; not_sent is as in model_settings.
    ``saved`` is the step before any wire replaced a field, ``wired`` the ports that a wire brought
    something to."""
    kind = MODEL_KINDS.get(node.type)

    # What was saved can be anything, because the wire replaces it.
    model, old = model_of(node), current_model(node.type, js_string(saved.fields.get("model")))
    row = catalog_item(catalog, kind, model)
    if not row or model == old:
        return node.fields, []
    if node.type == "llm":
        return _for_chat(node, row)
    if kind == "image":
        return _for_pictures(node, row, catalog_item(catalog, kind, old), wired), []
    if kind in ("video", "model3d") and "modelOpts" not in wired:
        entry = video_entry(catalog, model) if kind == "video" else described(row)
        return {**node.fields, "modelOpts": _for_entry(node, entry, kind == "video")}, []
    return node.fields, []


def _for_chat(node, row):
    """An effort that the model does not list is left to the model."""
    _send, not_sent = chat_effort(node, row)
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
    # An older graph keeps its shape among the settings. To a few models that is a setting of its own.
    is_own = saved_row and "aspect_ratio" in row_options(saved_row)
    if not is_own and is_unset(fields.get("aspect")) and not is_unset(opts.get("aspect_ratio")):
        fields["aspect"] = opts["aspect_ratio"]
    if "modelOpts" not in wired:
        fields["modelOpts"] = fit_options(opts, row_options(row), fields.get("size"))
    # A shape that is left to the saved model is a wish: the next model may name it differently.
    chosen = shape_field(node, saved_row) if saved_row else None
    if node.type != "image" and fields.get("matchSource") is not False and is_automatic(node.fields.get(chosen)):
        fields["matchSource"] = True
    return fields


def _for_entry(node, entry, clips):
    """The options that the new model describes too, each with one of its values. One that needs another choice goes
    with that choice. A job that this video step cannot do is no value, but one that another step does stays, and stops
    the run."""
    opts, saved = {}, as_dict(node.fields.get("modelOpts"))
    if clips:
        saved = with_named_switch(entry, saved)
    for key, value in saved.items():
        param = entry.params.get(key)
        if not isinstance(param, (dict, list)) or value is None or value == "" or (
                clips and is_other_talk(entry, key, value)):
            continue
        param = as_dict(param)
        # Several of a list, such as the file types of a 3D model.
        several = [choice for choice, _label in choices_of(param)] if param.get("type") == "multiselect" else (
            as_dict(param.get("items")).get("enum") if param.get("type") == "array" else None)
        if isinstance(several, list):
            kept = [one for one in value if one in several] if isinstance(value, list) else []
            if kept:
                opts[key] = kept
            continue
        listed = ([choice for choice, _label in choices_of(param)]
                  if param.get("type") in ("select", "string", "text") else [])
        values = [choice for choice in listed if not clips or video_mode_ok(node.type, entry, key, choice)]
        if not listed or js_string(value) in values or (clips and video_lost_mode(node.type, entry, {key: value})):
            opts[key] = value
        elif len(values) > 1:       # one value alone is no choice, so it is left to the model
            default = next((d for d in (entry.defaults.get(key), param.get("default")) if d is not None), values[0])
            opts[key] = from_list(value, values, js_string(default))
    for key in list(opts):
        if not show_when_ok(as_dict(entry.params[key]).get("showWhen"), opts, entry):
            del opts[key]
    return opts
