"""Picture models that take the mask of an Inpaint step under a name of their own. The picture that comes back has the
size of the source, so no size and no shape goes out with one. The website tried all three with a paid mask.
"""

# Model -> "black": black marks what to change, not white. "without": settings that do not go with a mask. "also": what
# goes out beside it.
OWN_MASK = {
    "ideogram/v4.5/edit": {"black": True, "without": (), "also": {}},
    "ideogram/v4.6": {"black": True, "without": ("background",), "also": {}},
    "bria/fibo-2": {"black": False, "without": ("fibo2_mode",),
                    "also": {"fibo2_mode": "edit", "fibo2_masked_edit": True}},
}


def lost_to_mask(own, opts):
    """The entries of not_sent (model_settings.py) for the options of a step that give way to its mask. ``own`` is the
    row of OWN_MASK."""
    return [{"field": key, "value": opts[key], "used": own["also"].get(key)} for key in ("aspect_ratio", *own["without"])
            if opts.get(key) not in (None, "", own["also"].get(key))]


def name_mask(body):
    """The body of a picture request with its mask under the name that the model reads."""
    own = OWN_MASK[body["model"]]
    kept = {key: value for key, value in body.items() if key not in ("maskDataUrl", "aspect_ratio", *own["without"])}
    return {**kept, **own["also"], "size": "auto", "mask_url": body["maskDataUrl"]}
