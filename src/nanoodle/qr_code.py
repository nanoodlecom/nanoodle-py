"""QR code: what it holds, the code itself, and the black and white look, alone and on a picture. The other looks, and a
code with a texture, a color or a picture of its own, are drawn in a browser (page_drawing.py), by the website's module,
which writes the same code.
"""

import math
import re
from array import array
from typing import NamedTuple

from .errors import NanoodleError
from .fields import round_half_up
from .texture_recipe import texture_mix
from .unset import _JS_SPACE, js_trim, js_truthy, well_formed

_TOO_LONG = "That’s too long for a QR code. Use a shorter link."
_TOO_SMALL = "The picture is too small for this QR code. Use a larger picture or a shorter link."
_BORDER = 4     # light squares that a scanner needs around the code
_SIZE = 1024    # pixels a side of a code that is on no picture

# A bare link: names with dots, an ending, a port, the rest.
_BARE_LINK = re.compile(r"((?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+([a-z]{2,}))(?::[0-9]+)?([/?#][^%s]*)?" % _JS_SPACE,
                        re.I | re.A)
_ENDINGS = frozenset((
    "com org net edu gov info biz io ai app dev co me tv gg xyz shop store site online cafe page link bio art studio agency "
    "cloud tech club uk us ca au nz ie de fr es pt it nl be ch at dk se no fi pl cz gr eu jp kr cn in br mx ar cl za").split())

# Per level, best repair first: its two format bits, then for versions 1 to 20 the repair bytes in a block and the
# number of blocks (ISO/IEC 18004, table 9).
_LEVELS = (
    (2, (17, 28, 22, 16, 22, 28, 26, 26, 24, 28, 24, 28, 22, 24, 24, 30, 28, 28, 26, 28),
     (1, 1, 2, 4, 4, 4, 5, 6, 8, 8, 11, 11, 16, 16, 18, 16, 19, 21, 25, 25)),
    (3, (13, 22, 18, 26, 18, 24, 18, 22, 20, 24, 28, 26, 24, 20, 30, 24, 28, 28, 26, 30),
     (1, 1, 2, 2, 4, 4, 6, 6, 8, 8, 8, 10, 12, 16, 12, 17, 16, 18, 21, 20)),
    (0, (10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28, 26, 26, 26),
     (1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16)),
)
_VERSIONS = range(3, 21)
_MASKS = (
    lambda x, y: (x + y) % 2, lambda x, y: y % 2, lambda x, y: x % 3, lambda x, y: (x + y) % 3,
    lambda x, y: (x // 3 + y // 2) % 2, lambda x, y: x * y % 2 + x * y % 3,
    lambda x, y: (x * y % 2 + x * y % 3) % 2, lambda x, y: ((x + y) % 2 + x * y % 3) % 2,
)


# ---- what it holds ------------------------------------------------------------------

def qr_contents(text):
    """The text without outer spaces, and with https:// in front of a bare domain. Raises when no code can hold it."""
    words = js_trim(text or "")
    if not words:
        raise NanoodleError("Type a link or some text for the QR code.", code="missing-input")
    _fitting_version(words)
    found = _BARE_LINK.fullmatch(words)
    if not found:
        return words
    host, ending, rest = found.groups()
    if re.search(r"[a-z]\.[A-Z][a-z]", host) or not (       # "end.Start" is a missing space
            ending.lower() in _ENDINGS or words[:4].lower() == "www." or (rest and not re.search("[A-Z]", host))):
        return words
    _fitting_version("https://" + words)
    return "https://" + words


# ---- sides of its own -----------------------------------------------------------------

# The settings that change a side of the look: the code, or what is behind it.
SIDE_FIELDS = ("codeTexture", "codeColor", "backTexture", "backColor")


def own_sides(fields, ports):
    """Does this code have more of its own than a look? ``ports`` are those that bring a picture."""
    return "material" in ports or "background" in ports or any(js_truthy(fields.get(field)) for field in SIDE_FIELDS)


def check_sides(fields, ports):
    """Refuse a texture that was not made by the Texture maker, or not saved whole. A picture takes its place."""
    for field, port in (("codeTexture", "material"), ("backTexture", "background")):
        own = fields.get(field)
        if isinstance(own, (dict, list)) and port not in ports and not texture_mix(own):
            raise NanoodleError("%s does not hold a whole Texture maker recipe. Make the texture again, or choose one by "
                                "its name." % field, code="invalid-setting")


# ---- the code -----------------------------------------------------------------------

class QrCode(NamedTuple):
    size: int           # squares a side, without the border
    squares: bytes      # row by row, 1 for dark

    def bordered(self):
        """(squares a side, the squares) with the empty border."""
        side = self.size + 2 * _BORDER
        rows = [bytes(_BORDER) + self.squares[at:at + self.size] + bytes(_BORDER)
                for at in range(0, len(self.squares), self.size)]
        return side, bytes(_BORDER * side) + b"".join(rows) + bytes(_BORDER * side)


def _alignment_at(version):
    count = version // 7 + 2
    step = math.ceil((version * 4 + 4) / (count * 2 - 2)) * 2
    return [6, *(version * 4 + 10 - step * i for i in range(count - 2, -1, -1))]


def _all_bytes(version):
    """How many bytes a code of this size has, repair bytes included."""
    count = version // 7 + 2
    return ((16 * version + 128) * version + 64 - (25 * count - 10) * count + 55 - (36 if version > 6 else 0)) // 8


def _room(version, level):
    return _all_bytes(version) - level[1][version - 1] * level[2][version - 1]


def _fitting_version(text):
    """(the smallest version that holds the text with the least repair, the bytes of the text)."""
    data = well_formed(text).encode()
    for version in _VERSIONS:
        if len(data) + (2 if version < 10 else 3) <= _room(version, _LEVELS[-1]):
            return version, data
    raise NanoodleError(_TOO_LONG, code="invalid-input")


def _times(x, y):
    """The product in the field of 256 numbers that the repair bytes are worked out in."""
    out = 0
    while y:
        out ^= x if y & 1 else 0
        x, y = x << 1 ^ (0x11d if x & 0x80 else 0), y >> 1
    return out


def _repair(data, count):
    """The ``count`` repair bytes of a block."""
    divisor, root = [0] * (count - 1) + [1], 1
    for _ in range(count):
        divisor = [_times(one, root) ^ following for one, following in zip(divisor, [*divisor[1:], 0])]
        root = _times(root, 2)
    rest = [0] * count
    for byte in data:
        factor = byte ^ rest.pop(0)
        rest = [one ^ _times(part, factor) for one, part in zip([*rest, 0], divisor)]
    return rest


def _stream(data, version, level):
    """Every byte of the code in the order it is drawn in: the text and its repair bytes, block after block."""
    room = _room(version, level)
    head = 4 << 8 | len(data) if version < 10 else 4 << 16 | len(data)      # 4: bytes follow
    length = (2 if version < 10 else 3) + len(data)
    held = (head << 8 * len(data) + 4 | int.from_bytes(data, "big") << 4).to_bytes(length, "big")
    held += (b"\xec\x11" * room)[:room - length]
    repair, blocks = level[1][version - 1], level[2][version - 1]
    total = _all_bytes(version)
    short, size, at, parts = blocks - total % blocks, total // blocks - repair, 0, []
    for block in range(blocks):
        end = at + size + (block >= short)
        parts.append((held[at:end], _repair(held[at:end], repair)))
        at = end
    return bytes([part[i] for i in range(size + 1) for part, _ in parts if i < len(part)]
                 + [part[i] for i in range(repair) for _, part in parts])


def _penalty(rows):
    """How hard a code is to scan, as the standard counts it. ``rows`` are text of 0 and 1."""
    size, out = len(rows), 0
    for lines in (rows, ["".join(column) for column in zip(*rows)]):
        for line in lines:
            out += sum(len(run[0]) - 2 for run in re.finditer("0{5,}|1{5,}", line))
            line = "0000%s0000" % line
            out += 40 * sum(line.startswith(finder, at) for finder in ("10111010000", "00001011101")
                            for at in range(len(line)))
    for above, below in zip(rows, rows[1:]):
        out += 3 * sum(above[x:x + 2] == below[x:x + 2] in ("00", "11") for x in range(size - 1))
    dark = sum(row.count("1") for row in rows)
    return out + abs(dark * 20 - size * size * 10) // (size * size) * 10


def qr_code(text):
    """The code for ``text``: the smallest version from 3 on, with as much repair as fits."""
    version, data = _fitting_version(text)
    level = next(one for one in _LEVELS if len(data) + (2 if version < 10 else 3) <= _room(version, one))
    size = version * 4 + 17
    squares = [[None] * size for _ in range(size)]      # None: still free

    def put(x, y, dark):
        if 0 <= x < size and 0 <= y < size:
            squares[y][x] = int(dark)

    def rings(cx, cy, reach, light):
        for y in range(-reach, reach + 1):
            for x in range(-reach, reach + 1):
                put(cx + x, cy + y, max(abs(x), abs(y)) not in light)

    def put_format(mask):
        rest = kind = level[0] << 3 | mask
        for _ in range(10):
            rest = rest << 1 ^ (rest >> 9) * 0x537
        for i in range(15):
            bit = ((kind << 10 | rest) ^ 0x5412) >> i & 1
            put(8 if i < 8 else 7 if i == 8 else 14 - i, i if i < 6 else i + 1 if i < 8 else 8, bit)
            put(*((size - 1 - i, 8) if i < 8 else (8, size - 15 + i)), bit)
        put(8, size - 8, 1)

    for i in range(size):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
        rings(cx, cy, 4, (2, 4))
    centers = _alignment_at(version)
    for cx in centers:
        for cy in centers:
            if (cx, cy) not in ((6, 6), (6, centers[-1]), (centers[-1], 6)):
                rings(cx, cy, 2, (1,))
    put_format(0)
    if version > 6:
        rest = version
        for _ in range(12):
            rest = rest << 1 ^ (rest >> 11) * 0x1f25
        for i in range(18):
            put(size - 11 + i % 3, i // 3, (version << 12 | rest) >> i & 1)
            put(i // 3, size - 11 + i % 3, (version << 12 | rest) >> i & 1)

    # Two columns at a time from the right, up and down in turn, around what is there. What is left over stays light.
    columns = [right for right in range(size - 1, 6, -2)] + [5, 3, 1]
    free = [(x, y) for i, right in enumerate(columns) for down in range(size)
            for y in [down if i % 2 else size - 1 - down] for x in (right, right - 1) if squares[y][x] is None]
    bits = "".join(map("{:08b}".format, _stream(data, version, level))).ljust(len(free), "0")

    best = None
    for mask, flips in enumerate(_MASKS):
        put_format(mask)
        for (x, y), bit in zip(free, bits):
            squares[y][x] = int(bit) ^ (flips(x, y) == 0)
        rows = ["".join(map(str, row)) for row in squares]
        penalty = _penalty(rows)
        if best is None or penalty < best[0]:
            best = penalty, rows
    return QrCode(size, bytes(map(int, "".join(best[1]))))


# ---- on a picture -------------------------------------------------------------------

def or_plain(error):
    """The error of a look that lacks its browser, with the way out that needs none."""
    return NanoodleError("%s Or set look to plain: that QR code needs no other program, unless it lies on an SVG."
                         % error, code=error.code)


def _tile_size(short, n):
    """The pixels of a square and of the whole tile, n squares a side, on a picture whose shorter side is ``short``."""
    cell = max(6, round_half_up(short * 0.3 / n))
    if cell * n > short * 0.6:
        raise NanoodleError(_TOO_SMALL, code="media-failed")
    return cell, cell * n


def check_qr_picture(text, short):
    """Refuse a picture that is sure to be too small for the code of this text. It holds for every look."""
    if short:
        _tile_size(short, _fitting_version(qr_contents(text))[0] * 4 + 17 + 2 * _BORDER)


def tile_place(width, height, n, place):
    """(pixels of a square, of the tile, its left, its top) for a tile of n squares a side."""
    short = min(width, height)
    cell, side = _tile_size(short, n)
    gap = round_half_up(short * 0.045)
    if place == "center":
        return cell, side, (width - side) // 2, (height - side) // 2
    return (cell, side, gap if place in ("top left", "bottom left") else width - side - gap,
            gap if place in ("top left", "top right") else height - side - gap)


def _soft(t):
    """About the share of a soft edge that lies before ``t``, which is counted in widths of its blur."""
    return 1 / (1 + math.exp(-1.7 * t))


def _numbers(size, values):
    """A picture whose pixels are numbers with a fraction."""
    from PIL import Image
    return Image.frombytes("F", size, array("f", values).tobytes())


def _drawn(squares, n, cell):
    """Black squares of ``cell`` pixels a side on white."""
    from PIL import Image
    return Image.frombytes("L", (n, n), bytes(0 if dark else 255 for dark in squares)).resize(
        (n * cell, n * cell), Image.Resampling.NEAREST)


def _set_on(picture, squares, n, place, cancel_check):
    """The code on a picture: a white tile with round corners and a soft shadow. What is clear becomes black."""
    from PIL import Image, ImageChops, ImageMath
    cell, side, left, top = tile_place(*picture.size, n, place)
    blur, radius = cell * 1.25, cell * 1.5
    alpha = picture.getchannel("A") if picture.mode == "RGBA" else Image.new("L", picture.size, 255)
    colours = picture.convert("RGB")
    out = ImageChops.multiply(colours, Image.merge("RGB", [alpha] * 3))
    # Further away than 6 squares the shadow changes nothing.
    x0, x1 = max(0, left - 6 * cell), min(picture.width, left + side + 6 * cell)
    y0, y1 = max(0, top - 6 * cell), min(picture.height, top + side + 6 * cell)

    def shade(start, first, last):
        return [_soft((at + 0.5 - start) / blur) - _soft((at + 0.5 - start - side) / blur) for at in range(first, last)]

    # How much of each pixel the tile covers: a corner with its middle at (radius, radius), four times.
    round_part = math.ceil(radius)
    corner = _numbers((round_part, round_part), [
        min(1, max(0, radius + 0.5 - math.hypot(max(0, radius - x - 0.5), max(0, radius - y - 0.5))))
        for y in range(round_part) for x in range(round_part)])
    tile = Image.new("F", (x1 - x0, y1 - y0))
    far = side - round_part
    tile.paste(1.0, (left - x0, top - y0, left - x0 + side, top - y0 + side))
    for x, y, turned in ((0, 0, corner), (far, 0, corner.transpose(Image.Transpose.FLIP_LEFT_RIGHT)),
                         (0, far, corner.transpose(Image.Transpose.FLIP_TOP_BOTTOM)),
                         (far, far, corner.transpose(Image.Transpose.ROTATE_180))):
        tile.paste(turned, (left - x0 + x, top - y0 + y))

    across, down, rows = shade(left, x0, x1), shade(top + cell * 0.6, y0, y1), 128
    for y in range(y0, y1, rows):
        cancel_check()
        box = (x0, y, x1, min(y1, y + rows))
        size = box[2] - x0, box[3] - y
        given = {"across": _numbers((size[0], 1), across).resize(size, Image.Resampling.NEAREST),
                 "down": _numbers((1, size[1]), down[y - y0:box[3] - y0]).resize(size, Image.Resampling.NEAREST),
                 "tile": tile.crop((0, y - y0, size[0], box[3] - y0)), "alpha": alpha.crop(box).convert("F")}
        out.paste(Image.merge("RGB", [ImageMath.lambda_eval(
            lambda v: v["convert"](v["colour"] * v["alpha"] / 255.0 * (1 - v["across"] * v["down"] * 0.45) * (1 - v["tile"])
                                   + v["tile"] * 255.0 + 0.5, "L"), colour=band.convert("F"), **given)
            for band in colours.crop(box).split()]), box)
    out.paste(_drawn(squares, n, cell).crop((_BORDER * cell, _BORDER * cell, side - _BORDER * cell, side - _BORDER * cell)),
              (left + _BORDER * cell, top + _BORDER * cell))
    return out


def plain_qr(text, picture=None, place="", *, fetcher=None, **limits):
    """The black and white look: a PNG of 1024 × 1024 pixels, or the picture it is set on, as large. A photo becomes
    a JPEG, because as a PNG it is several times larger, too large for a request."""
    from PIL import Image
    from .pictures import SVG, _jpeg_url, _png_url, load_picture
    limits["cancel_check"]()
    n, squares = qr_code(qr_contents(text)).bordered()
    if picture:
        image, kind = load_picture(picture, fetcher, **limits)
        out = _set_on(image, squares, n, place, limits["cancel_check"])
        return (_png_url if kind in ("image/png", SVG) else _jpeg_url)(out)
    cell = _SIZE // n
    out = Image.new("RGB", (_SIZE, _SIZE), "white")
    out.paste(_drawn(squares, n, cell), ((_SIZE - n * cell) // 2,) * 2)
    return _png_url(out)
