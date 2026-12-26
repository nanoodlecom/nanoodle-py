"""Texture maker recipes. The editor keeps one beside the picture of an Image input, and a share link has only the recipe."""

import re

from .fields import tidy_number

_CODE = re.compile(r"(?:[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]){1,2}")


def _number(value, high):
    """``value`` as JSON writes it, None unless it is a number from 0 to ``high``."""
    return tidy_number(value) if type(value) in (int, float) and 0 <= value <= high else None


def _whole(value, high):
    n = _number(value, high)
    return n if isinstance(n, int) else None


def _material(value, coded):
    if coded and isinstance(value, str) and _CODE.fullmatch(value):
        return value
    return _whole(value, 1023)


def texture_mix(raw):
    """Can a QR code be grown out of this recipe? It needs no seed and no size, which belong to a picture of the
    texture alone."""
    if not isinstance(raw, dict):
        return False

    def share(key):
        value = raw.get(key)
        return _number(raw.get("mix") if value is None else value, 1)
    b, wear = raw.get("b", -1), raw.get("wear")
    blends = b == -1 or None not in (_material(b, True), share("pattern"), share("surface"))
    return blends and None not in (_material(raw.get("a"), True), _number(1 if wear is None else wear, 3))


def texture_recipe(raw):
    """A recipe with only the keys it needs, or None when it is no good.

    The same check as in page_assets/texture/recipe.mjs, which can't be asked before a browser runs.
    """
    if not isinstance(raw, dict):
        return None
    version = _whole(raw.get("v"), 2)
    if not version:
        return None
    a, b = (_material(raw.get(key), version == 2) for key in "ab")
    if raw.get("b") == -1 or b == a:    # a material is never blended with itself
        b = -1
    amounts = {"mix": 1} if version == 1 else {"pattern": 1, "surface": 1, "wear": 3}
    recipe = {"v": version, "a": a, "b": b, **{key: _number(raw.get(key), high) for key, high in amounts.items()},
              "seed": _whole(raw.get("seed"), 0xffffffff), "size": _whole(raw.get("size"), 1024)}
    return recipe if None not in recipe.values() and recipe["size"] in (256, 512, 1024) else None
