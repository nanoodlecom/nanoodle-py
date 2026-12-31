"""Local Game recipes. Only the shared maker page needs the trained networks."""

from .errors import NanoodleError
from .fields import is_blank, number_of
from .graph import GAME_NETWORKS, NODE_TYPES
from .iodef import SETTING_SPECS
from .unset import js_trim


def network_recipe(node, pending=()):
    """Validate every known control, skipping only fields a wire has yet to decide."""
    title = NODE_TYPES[node.type]["title"]
    recipe = {"version": 1, "kind": GAME_NETWORKS[node.type]}
    for key, _, kind, default, options, *extra in SETTING_SPECS[node.type]:
        if key in pending:
            continue
        value = node.fields.get(key)
        if is_blank(value):
            value = default
        if isinstance(value, str):
            value = js_trim(value)
        if kind == "select":
            if value not in options:
                choices = ", ".join(options[:-1]) + " or " + options[-1]
                raise NanoodleError(f"{title}: choose {choices}", code="invalid-input")
        else:
            # An integer written as text must use ASCII decimal digits.
            high = extra[0]["max"]
            if isinstance(value, str) and not (value.isascii() and value.isdecimal()):
                value = None
            value = number_of(value)
            if type(value) is not int or not 0 <= value <= high:
                raise NanoodleError(f"{title}: {key} must be a whole number from 0 to {high}", code="invalid-input")
        recipe[key] = value
    return recipe
