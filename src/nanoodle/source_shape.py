"""An edit that keeps the shape of its picture (the field matchSource).

A model with an automatic choice gets that one. Any other gets the listed shape nearest
to the picture, which is known when the step runs. Which list of the model holds its
shapes is decided in model_settings.
"""

import math
import re

from .fields import round_half_up
from .unset import js_number, js_string, js_trim

# Shapes this close to the nearest one count as equally near, as a difference of ln(width / height).
_NEAR = 0.03
# Names of sizes: width and height.
_NAMED = {
    "1k": (1024, 1024), "2k": (2048, 2048), "4k": (4096, 4096), "8k": (8192, 8192),
    "square": (1024, 1024), "square_hd": (1536, 1536), "portrait": (1024, 1536), "landscape": (1536, 1024),
    "portrait_4_3": (1024, 1365), "landscape_4_3": (1365, 1024),
    "portrait_16_9": (1080, 1920), "landscape_16_9": (1920, 1080),
}


def is_automatic(value):
    """Is this a value that leaves the shape to the model?"""
    return value in ("auto", "match_input_image", "adaptive")


def sides_of(text):
    """(width, height, is it a bare ratio) of "1024x1536" or "2:3", else None."""
    m = re.fullmatch(r"([0-9]+)\s*([xX×*:])\s*([0-9]+)", text)
    width, height = (js_number(m[1]), js_number(m[3])) if m else (0, 0)
    return (width, height, m[2] == ":") if width > 0 and height > 0 else None


def _shape_of(value):
    """(ratio, pixels) of "1024x1536", "2:3" or "portrait"; pixels is None for a bare ratio. None for other words."""
    text = js_trim("" if value is None else js_string(value)).lower()
    sides = (*_NAMED[text], False) if text in _NAMED else sides_of(text)
    if not sides:
        return None
    width, height, bare = sides
    return width / height, None if bare else width * height


def _shapes_of(listed):
    """[(value, ratio, pixels)] of the listed values that are shapes: 1k and 2k are sizes. [] when they
    all have the same one."""
    shapes = [(value, *shape) for value in listed if not re.fullmatch(r"[0-9.]+[kK]", value)
              for shape in (_shape_of(value),) if shape and shape[0]]
    return shapes if len({round_half_up(ratio * 100) for _value, ratio, _pixels in shapes}) > 1 else []


def _nearest_shape(shapes, size, chosen):
    """The shape nearest to a picture of ``size``. Among those that are about as near, the closest in
    pixels to the chosen one."""
    width, height = size
    wanted = (_shape_of(chosen) or (None, None))[1]
    rated = [(abs(math.log(pixels / wanted)) if wanted and pixels else 0, abs(math.log(ratio * height / width)), value)
             for value, ratio, pixels in shapes]
    least = min(off for _grown, off, _value in rated)
    return min((row for row in rated if row[1] <= least + _NEAR), key=lambda row: row[:2])[2]


def source_shape(listed, chosen, size=None):
    """What an edit with matchSource sends out of the ``listed`` values, as (value, open). When the
    picture decides and its ``size`` is not given, value is None and ``open`` holds the values it can
    be. (None, None) when the chosen one stays."""
    automatic = next(filter(is_automatic, listed), None)
    if automatic:
        return automatic, None
    shapes = _shapes_of(listed)
    if not shapes:
        return None, None
    return (_nearest_shape(shapes, size, chosen), None) if size else (None, [value for value, *_shape in shapes])
