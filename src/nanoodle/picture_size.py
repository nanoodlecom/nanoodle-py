"""How large a picture is, and how large it may be for a model. The size is read from the first bytes
of a file, so nothing is decoded."""

import math
import struct

from .catalog import MODEL_KINDS, catalog_item
from .fields import number_of, round_half_up
from .graph import Node
from .image_options import row_options
from .media import sniff_mime
from .model_settings import image_settings
from .models import PICTURE_SIDES
from .sprite_orientation import image_orientation
from .steps import as_dict, model_of


def _jpeg_size(data):
    # Segments before the picture data: FF, marker, big-endian size that counts itself.
    at = 2
    while data[at] == 0xFF:
        marker = data[at + 1]
        if marker == 0xFF:      # padding
            at += 1
            continue
        # C0 to CF start a frame, except C4, C8 and CC.
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack_from(">HH", data, at + 5)
            return width, height
        if marker in (0xDA, 0xD9):
            break
        at += 2 + struct.unpack_from(">H", data, at + 2)[0]
    return None


def _webp_size(data):
    if data[12:16] == b"VP8 ":
        width, height = struct.unpack_from("<HH", data, 26)
        return width & 0x3FFF, height & 0x3FFF
    if data[12:16] == b"VP8L":
        sides = struct.unpack_from("<I", data, 21)[0]
        return (sides & 0x3FFF) + 1, (sides >> 14 & 0x3FFF) + 1
    if data[12:16] != b"VP8X":
        return None
    return tuple((struct.unpack_from("<I", data, at)[0] >> 8) + 1 for at in (23, 26))


_HEADERS = {
    "image/png": lambda data: struct.unpack_from(">II", data, 16),
    "image/gif": lambda data: struct.unpack_from("<HH", data, 6),
    "image/jpeg": _jpeg_size,
    "image/webp": _webp_size,
}


def header_size(data):
    """Upright (width, height) of a PNG, JPEG, WebP or GIF. None for anything else, or a damaged start."""
    read = _HEADERS.get(sniff_mime(data))
    try:
        width, height = read and read(data) or (0, 0)
    except (struct.error, IndexError):      # it ends too early
        return None
    if not (width > 0 and height > 0):
        return None
    return (height, width) if image_orientation(data) >= 5 else (width, height)


# ---- the largest picture that a model takes -------------------------------------

def upscale_factor(row, fields):
    """How many times longer the sides of an upscaler's result are. 1 when its size is no factor."""
    if fields.get("size") != "scale":
        return 1
    params = as_dict(row.get("supported_parameters"))
    chosen = params.get("upscale_factor")
    return (number_of(as_dict(fields.get("modelOpts")).get("upscale_factor")) or params.get("fixed_upscale_factor")
            or as_dict(row_options(row).get("upscale_factor") if chosen is None else chosen).get("default") or 1)


def picture_limit(catalog, node):
    """What the catalog says about the largest picture for a step, as size_limit."""
    model, kind, fields = model_of(node), MODEL_KINDS.get(node.type), node.fields
    row = catalog_item(catalog, kind, model) or {"id": model}
    if kind == "image":     # an upscaler that lists only "scale" gets that, whatever is saved
        fields = {**fields, "size": image_settings(Node(node.id, node.type, fields), row)[0].get("size")}
    return size_limit(row, fields)


def size_limit(row, fields):
    """A function from a (width, height) to the size that fits, never a larger one, which keeps the shape.
    None when the catalog row says nothing."""
    params, price = as_dict(row.get("supported_parameters")), as_dict(row.get("pricing"))
    own = as_dict(as_dict(params.get("input_image_constraints")).get("provider"))

    def most(*values):
        return next(filter(None, map(number_of, values)), math.inf)
    long, short = PICTURE_SIDES.get(row.get("id"), (math.inf, math.inf))
    max_width = most(own.get("max_width"), price.get("max_input_width"))
    max_height = most(own.get("max_height"), price.get("max_input_height"))
    # What an upscaler makes has a limit too, so its factor counts twice: once for each side.
    made = most(params.get("max_output_pixels"), (number_of(price.get("max_output_megapixels")) or 0) * 1e6)
    pixels = min(most(own.get("max_total_pixels")), made / upscale_factor(row, fields) ** 2)
    if min(long, short, max_width, max_height, pixels) == math.inf:
        return None

    def fit(size):
        width, height = size
        side = max(size)
        # Rounding the other side must not bring the pixels back over the limit.
        by_pixels = math.sqrt(pixels * 0.998 / (width * height)) if width * height > pixels else 1
        largest = math.floor(side * min(1, long / side, short / min(size), max_width / width, max_height / height,
                                        by_pixels) + 1e-9)
        if largest >= side:
            return size
        return tuple(max(1, round_half_up(length * largest / side)) for length in size)
    return fit
