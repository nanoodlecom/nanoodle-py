"""Mask: a picture of what is solid or bright in another one, in black and white only. Pillow and whole numbers with a
bit for each pixel do the work, so no other program is needed but for an SVG.
"""

import math

from .errors import NanoodleError
from .fields import round_half_up

_NO_SEE_THROUGH = "This picture has no see-through parts. Connect a cutout, or go by brightness instead."
_ALL_BLACK = "Nothing is white in this mask. Change the cut-off, or swap black and white."
_ROWS = 256     # looked at in one go
_SWAPPED = [255 - value for value in range(256)]


def _failed(message):
    return NanoodleError(message, code="media-failed")


def check_mask_source(solid, by):
    """Refuse a picture that is sure to have no see-through parts, unless the mask goes by brightness."""
    if solid and by != "brightness":
        raise _failed(_NO_SEE_THROUGH)


def _white(image, by, level, invert):
    """The mask before it grows, in mode L with 0 and 255. The tiny extra makes up for rounding: for JavaScript the
    grey 51 is 50.99999999999999 bright, and 20 % are 51."""
    from PIL import Image, ImageMath
    least, extra = min(100, max(1, level)) * 2.55, 1e-6
    if by != "brightness":
        return image.getchannel("A").point([255 if (value + extra >= least) != invert else 0 for value in range(256)])
    # In whole numbers: red, green, blue and alpha of a white solid pixel make 1000 × 255 × 255.
    least = math.ceil((least - extra) * 255000)
    out = Image.new("L", image.size)
    for top in range(0, image.height, _ROWS):
        rows = image.crop((0, top, image.width, min(image.height, top + _ROWS)))
        red, green, blue, alpha = rows.split()
        out.paste(ImageMath.lambda_eval(
            lambda given: given["convert"](
                ((given["r"] * 299 + given["g"] * 587 + given["b"] * 114) * given["a"] >= least) * 255, "L"),
            r=red, g=green, b=blue, a=alpha), (0, top))
    return out.point(_SWAPPED) if invert else out


def _spread(image, reach, cancel_check):
    """White for every pixel that has a white one within ``reach``: dx² + dy² ≤ reach².

    The whole picture is one number, a bit for each pixel and room beside each row. A shift moves it, so the
    circle is a row of shifts, the widest rows of the circle last.
    """
    from PIL import Image
    width, height = image.size
    reach_x, reach_y = min(reach, width - 1), min(reach, height - 1)
    stride = (width + reach_x + 7) // 8 * 8
    padded = Image.new("1", (stride, height))
    padded.paste(image.convert("1", dither=Image.Dither.NONE), (0, 0))
    bits = int.from_bytes(padded.tobytes(), "big")
    out, wide, half = 0, bits, 0
    for down in range(reach_y, -1, -1):
        cancel_check()
        to = min(reach_x, math.isqrt(reach * reach - down * down))
        while half < to:        # a run of 2 × half + 1 pixels leaves no hole when it moves that far
            step = min(to - half, 2 * half + 1)
            wide |= wide << step | wide >> step
            half += step
        out |= wide << down * stride | wide >> down * stride
    out &= (1 << stride * height) - 1
    return Image.frombytes("1", (stride, height), out.to_bytes(stride * height // 8, "big")).crop(
        (0, 0, width, height)).convert("L")


def mask_of(image, by=None, level=50, grow=0, invert=False, cancel_check=lambda: None):
    """The mask of a decoded picture, in mode L with 0 and 255. Both limits are moved into their range."""
    solid = image.mode != "RGBA" or image.getextrema()[3][0] == 255
    if by != "brightness" and solid:
        raise _failed(_NO_SEE_THROUGH)
    white = _white(image.convert("RGBA"), by, level, invert)
    reach = round_half_up(min(1000, max(-1000, grow)))
    if reach < 0:
        white = white.point(_SWAPPED)
    if reach:
        white = _spread(white, abs(reach), cancel_check)
    if reach < 0:
        white = white.point(_SWAPPED)
    if not white.getbbox():
        raise _failed(_ALL_BLACK)
    return white


def turned_mask(url, *, fetcher=None, **limits):
    """A mask with black and white turned round, for a model that changes the black part."""
    from .pictures import _png_url, load_picture
    limits["cancel_check"]()
    image = load_picture(url, fetcher, **limits)[0].convert("RGBA")
    *colors, alpha = image.split()
    from PIL import Image
    return _png_url(Image.merge("RGBA", [*(color.point(_SWAPPED) for color in colors), alpha]))


def mask_image(url, by=None, level=50, grow=0, invert=False, *, fetcher=None, **limits):
    """The mask of a picture as a PNG of the same size."""
    from .pictures import _png_url, load_picture
    limits["cancel_check"]()
    image = load_picture(url, fetcher, **limits)[0]
    return _png_url(mask_of(image, by, level, grow, invert, limits["cancel_check"]).convert("RGB"))
