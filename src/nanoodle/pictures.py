"""Resizing pictures and putting several into one. Pillow does the work, so no other program is needed
but for an SVG, which Chromium draws.

A PNG is drawn by the rule in SPEC-engine.md, "How pictures are drawn". Camera orientation counts
everywhere, as it does in a browser.
"""

import io
import math
import re
from array import array
from operator import add, itemgetter

from .errors import NanoodleError
from .fields import number_of, round_half_up
from .inline_images import MAX_SIDE, SVG, open_shown
from .media import make_data_url, media_bytes, parse_data_url, sniff_mime

_JPEG_QUALITY = 95
_COLOURS = {"dark": (24, 26, 32, 255), "light": (242, 243, 245, 255)}


def _check_picture(width, height):
    if max(width, height) > MAX_SIDE:
        raise NanoodleError("the picture is too large (%d×%d, at most %d pixels a side)" % (width, height, MAX_SIDE),
                            code="media-failed")


def _svg_pixels(data, size, limits):
    """An SVG as a PNG of ``size``, or of the size a browser gives it."""
    from .page_drawing import draw_svg

    def plan(width, height):
        width, height = size or (width, height)
        _check_picture(width, height)
        return {"cw": width, "ch": height, "dx": 0, "dy": 0, "dw": width, "dh": height}
    return parse_data_url(draw_svg(data, "image/png", plan, **limits))[1]


def _with_clear_colour(image, data):
    """A PNG that marks one colour as clear, in mode RGBA. The mark counts in the depth of the file, while Pillow
    compares it with the 8 bits a sample that it made of the pixels."""
    from PIL import Image, ImageChops, ImageMath, ImageOps
    depth, clear = data[24], image.info["transparency"]
    if image.mode == "RGB" and depth == 16:
        low = Image.open(io.BytesIO(data))      # its bytes in the other order leave the lower half of each sample
        low.tile = [tile._replace(args="RGB;16L") for tile in low.tile]
        alpha = Image.new("L", image.size)
        for whole, shift in ((image, 8), (ImageOps.exif_transpose(low), 0)):
            for band, value in zip(whole.split(), clear):
                alpha = ImageChops.lighter(alpha, band.point([255 * (one != value >> shift & 255) for one in range(256)]))
    elif image.mode.startswith("I"):
        alpha = ImageMath.lambda_eval(lambda given: given["convert"]((given["grey"] != clear) * 255, "L"),
                                      grey=image.convert("I"))
    elif depth < 8:
        image = image.convert("L")
        alpha = image.point([255 * (one != min(255, clear * 255 // ((1 << depth) - 1))) for one in range(256)])
    else:
        return image.convert("RGBA")
    image = _eight_bits(image).convert("RGBA")
    image.putalpha(alpha)
    return image


def _eight_bits(image):
    return image.point(lambda value: value / 256).convert("L") if image.mode.startswith("I") else image


def open_upright(data, what="that image", svg_size=None, **limits):
    """A decoded picture as it is meant to be seen, in mode RGB, RGBA or L. Of an animation it is the first
    one. ``svg_size`` is the size to draw an SVG at, in place of its own."""
    if sniff_mime(data) == SVG:
        data = _svg_pixels(data, svg_size, limits)
    try:
        image = open_shown(data)
        if "transparency" in image.info and image.mode != "P" and sniff_mime(data) == "image/png":
            image = _with_clear_colour(image, data)
        image = _eight_bits(image)
        if image.mode not in ("RGB", "RGBA", "L"):
            opaque = image.mode in ("CMYK", "YCbCr", "LAB", "HSV", "1") or (
                image.mode == "P" and not image.has_transparency_data)     # from Pillow 13.1.0 on, info does not say it
            image = image.convert("RGB" if opaque else "RGBA")
        elif "transparency" in image.info:  # one colour marked as clear
            image = image.convert("RGBA")
        image.load()
    except Exception as error:   # noqa: BLE001 - whatever a broken file makes Pillow raise
        raise NanoodleError("couldn't read %s (%s)" % (what, type(error).__name__), code="media-failed") from None
    return image


def upright_bytes(data, **limits):
    """The same picture for ffmpeg, which cannot read an SVG or every WebP and may not turn a photo.
    What Pillow cannot read stays as it is."""
    from PIL import Image
    if sniff_mime(data) == SVG:
        return _svg_pixels(data, None, limits)
    try:
        image = Image.open(io.BytesIO(data))
        if image.format in ("PNG", "JPEG") and image.getexif().get(0x0112, 1) == 1:
            return data
        out = io.BytesIO()
        open_upright(data).save(out, "PNG", compress_level=1)
        return out.getvalue()
    except Exception:   # noqa: BLE001 - whatever a broken file makes Pillow raise
        return data


def _png_url(image):
    out = io.BytesIO()
    image.save(out, "PNG")
    return make_data_url(out.getvalue(), "image/png")


def _jpeg_url(image):
    """A picture without see-through parts as a JPEG."""
    out = io.BytesIO()
    image.save(out, "JPEG", quality=_JPEG_QUALITY)
    return make_data_url(out.getvalue(), "image/jpeg")


def load_picture(url, fetcher=None, **limits):
    """(a picture as open_upright decodes it, the type of its file)."""
    data = media_bytes(url, fetcher)
    image = open_upright(data, **limits)
    _check_picture(*image.size)
    return image, sniff_mime(data)


def draw(image, size, x, y, w, h):
    """canvas.drawImage(image, x, y, w, h) on an empty canvas of ``size``.

    A side that shrinks to half or less is first made smaller by averaging. Then each new pixel is read at
    its centre and blends its four neighbours. Colours count by their opacity.
    """
    from PIL import Image
    if image.size == size == (w, h):
        return image
    mode, blocks = image.mode, (max(1, int(image.width / w)), max(1, int(image.height / h)))
    step_x, step_y = image.width / w / blocks[0], image.height / h / blocks[1]
    if mode == "RGBA":
        image = image.convert("RGBa")
    if blocks != (1, 1):
        image = image.reduce(blocks)
    return image.transform(size, Image.Transform.AFFINE, (step_x, 0, -x * step_x, 0, step_y, -y * step_y),
                           Image.Resampling.BILINEAR).convert(mode)


def on_black(image):
    from PIL import Image
    if image.mode == "RGBA":
        image = Image.alpha_composite(Image.new("RGBA", image.size, "black"), image)
    return image.convert("RGB")


_ROWS = 256     # looked at in one go


def _is_cutout(image):
    """Is this mask a cutout? It has see-through parts, and colors or one flat tone: its shape is the mask. Brush strokes
    are white already, and a drawn mask has dark and light parts in shades of grey. Very faint pixels do not tell their
    color."""
    from PIL import ImageMath
    if image.mode != "RGBA" or image.getextrema()[3][0] >= 250:
        return False

    def shown(given, band):
        """A canvas keeps a color multiplied by its opacity, in whole numbers, so a faint one comes back changed."""
        alpha = given["a"]
        return ((given[band] * alpha * 2 + 255) / 510 * 510 + alpha) / (alpha * 2)

    def extreme(given, which):
        return given[which](given[which](shown(given, "r"), shown(given, "g")), shown(given, "b"))

    def tones(rows, pick):
        return ImageMath.lambda_eval(lambda given: given["convert"](pick(given), "L"),
                                     **dict(zip("rgba", rows.split())))
    white, seen, hued, dark, light = True, 0, 0, 255, 0
    for top in range(0, image.height, _ROWS):
        rows = image.crop((0, top, image.width, min(image.height, top + _ROWS)))
        low, high = tones(rows, lambda given: extreme(given, "min")), tones(rows, lambda given: extreme(given, "max"))
        alpha = rows.getchannel("A")
        any_opacity, enough = (alpha.point([255 * (value >= least) for value in range(256)]) for least in (1, 32))
        white = white and not sum(low.histogram(any_opacity)[:250])
        lows, highs = low.histogram(enough), high.histogram(enough)
        seen += sum(lows)
        hued += sum(ImageMath.lambda_eval(lambda given: given["convert"]((given["h"] - given["l"] > 24) * 255, "L"),
                                          l=low, h=high).histogram(enough)[1:])
        dark = min(dark, next((tone for tone, count in enumerate(highs) if count), 255))
        light = max(light, next((tone for tone in range(255, -1, -1) if lows[tone]), 0))
    return not white and (hued > seen / 100 or light - dark < 96)


def mask_on_black(image):
    """The mask that goes out: on black, and a cutout in white."""
    return image.getchannel("A").convert("RGB") if _is_cutout(image) else on_black(image)


# ---- resize ---------------------------------------------------------------------

def _focus(value):
    position = number_of(value)
    return 0.5 if position is None else max(0, min(100, position)) / 100


def resize_plan(sw, sh, mode, tw, th, focus_x=None, focus_y=None):
    """Canvas (cw, ch) and where the picture is drawn on it. ``tw``/``th`` of 0 are not set."""
    if not (tw > 0) and not (th > 0):
        return None
    if mode == "fit":       # never makes it larger
        scale = min([1] + [wanted / side for wanted, side in ((tw, sw), (th, sh)) if wanted > 0])
        w, h = max(1, round_half_up(sw * scale)), max(1, round_half_up(sh * scale))
        return {"cw": w, "ch": h, "dx": 0, "dy": 0, "dw": w, "dh": h}
    bw = tw if tw > 0 else max(1, round_half_up(th * sw / sh))
    bh = th if th > 0 else max(1, round_half_up(tw * sh / sw))
    if mode == "exact":
        return {"cw": bw, "ch": bh, "dx": 0, "dy": 0, "dw": bw, "dh": bh}
    scale = max(bw / sw, bh / sh)
    dw, dh = sw * scale, sh * scale
    return {"cw": bw, "ch": bh, "dx": (bw - dw) * _focus(focus_x), "dy": (bh - dh) * _focus(focus_y), "dw": dw, "dh": dh}


def _check_size(width, height):
    if max(width, height) > MAX_SIDE:
        raise NanoodleError("the resized image would be %s×%s — at most %d pixels a side"
                            % (width or "?", height or "?", MAX_SIDE), code="invalid-setting")


def resize_target(width, height):
    """The (width, height) a step asks for, 0 where it says nothing."""
    size = [max(0, int(number_of(value) or 0)) for value in (width, height)]
    if not any(size):
        raise NanoodleError("set a width or height to resize to", code="invalid-setting")
    _check_size(*size)
    return size


def resize_crop_image(url, mode, tw, th, fetcher=None, cancel_check=lambda: None, deadline=None, *,
                      focus_x=None, focus_y=None):
    """A PNG stays a PNG. Anything else becomes a JPEG, or a PNG when some of it is see-through. Whether the
    result fits into a request is up to the step that sends it."""
    from PIL import Image
    target = resize_target(tw, th)
    cancel_check()
    data = media_bytes(url, fetcher)

    def plan_for(width, height):
        plan = resize_plan(width, height, mode or "fit", *target, focus_x, focus_y)
        _check_size(plan["cw"], plan["ch"])
        return plan

    kind = sniff_mime(data)
    if kind == SVG:     # at the new size right away, so that its edges stay sharp
        from .page_drawing import draw_svg
        return draw_svg(data, None, plan_for, cancel_check=cancel_check, deadline=deadline)
    image = open_upright(data)
    plan = plan_for(*image.size)
    size = plan["cw"], plan["ch"]
    cancel_check()
    if kind == "image/png":
        return _png_url(draw(image, size, plan["dx"], plan["dy"], plan["dw"], plan["dh"]).convert("RGBA"))
    # A photo keeps more detail when every one of its pixels counts.
    shown_w, shown_h = image.width * plan["cw"] / plan["dw"], image.height * plan["ch"] / plan["dh"]
    left, top = -plan["dx"] * image.width / plan["dw"], -plan["dy"] * image.height / plan["dh"]
    box = (max(0, left), max(0, top), min(image.width, left + shown_w), min(image.height, top + shown_h))
    made = image.convert("RGB" if image.mode == "L" else image.mode).resize(size, Image.Resampling.BICUBIC, box=box)
    return _png_url(made) if made.mode == "RGBA" and made.getextrema()[3][0] < 255 else _jpeg_url(made.convert("RGB"))


# ---- composite --------------------------------------------------------------------

def composite_plan(sizes, layout="over", gap=0):
    """(width, height, [(x, y, w, h) of every picture]).

    ``over`` stacks them at the widest width, ``row`` puts them side by side at
    the tallest height, ``grid`` centres each in a cell of a near-square grid.
    """
    gap = max(0, round_half_up(gap))
    placed = []
    if layout == "row":
        height, x = max(h for _w, h in sizes), 0
        for w, h in sizes:
            width = max(1, round_half_up(w * height / h))
            placed.append((x, 0, width, height))
            x += width + gap
        return x - gap, height, placed
    if layout == "grid":
        columns = math.ceil(math.sqrt(len(sizes)))
        rows = math.ceil(len(sizes) / columns)
        cell_w, cell_h = max(w for w, _h in sizes), max(h for _w, h in sizes)
        for i, (w, h) in enumerate(sizes):
            scale = min(cell_w / w, cell_h / h)
            width, height = max(1, round_half_up(w * scale)), max(1, round_half_up(h * scale))
            placed.append((i % columns * (cell_w + gap) + round_half_up((cell_w - width) / 2),
                           i // columns * (cell_h + gap) + round_half_up((cell_h - height) / 2), width, height))
        return columns * (cell_w + gap) - gap, rows * (cell_h + gap) - gap, placed
    width, y = max(w for w, _h in sizes), 0
    for w, h in sizes:
        height = max(1, round_half_up(h * width / w))
        placed.append((0, y, width, height))
        y += height + gap
    return width, y - gap, placed


def layer_place(canvas, size, scale=50, x=50, y=50):
    """(left, top, width, height) of a picture that is laid on one of the size ``canvas``. The order of the sums is
    that of the website: 45 pixels at 70 % are 31.499…, not 31.5."""
    fit = min(canvas[0] / size[0], canvas[1] / size[1]) * (min(1000, max(1, scale)) / 100)
    width, height = (max(1, round_half_up(side * fit)) for side in size)
    left, top = (round_half_up(min(1e9, max(-1e9, (room - side) * (part / 100))))
                 for room, side, part in ((canvas[0], width, x), (canvas[1], height, y)))
    return left, top, width, height


def _background(value):
    if isinstance(value, str) and value in _COLOURS:
        return _COLOURS[value]
    colour = re.fullmatch("#?([0-9a-f]{6})", str(value or "").strip(), re.I)
    return (*bytes.fromhex(colour[1]), 255) if colour else (0, 0, 0, 0)


def _layered(urls, background, place, fetcher, slots, fields, **limits):
    """All pictures on the first one, which gives the size. One after the other is drawn and let go."""
    from PIL import Image

    def value(key, fallback):
        number = number_of(fields.get(key))
        return fallback if number is None else number

    axes = ("scale", "x", "y")
    defaults = [value(key, fallback) for key, fallback in zip(axes, (*place, 50, 50, 50))]
    # The first picture stays at the back. Equal ranks retain port and list order.
    entries = list(zip(slots, urls))
    entries[1:] = sorted(entries[1:], key=lambda item: value("z" + str(item[0]), item[0] - 1))
    canvas = None
    for slot, url in entries:
        limits["cancel_check"]()
        image = load_picture(url, fetcher, **limits)[0]
        if canvas is None:
            canvas = Image.new("RGBA", image.size, _background(background))
            canvas.alpha_composite(image.convert("RGBA"))
            continue
        position = [value(key + str(slot), fallback) for key, fallback in zip(axes, defaults)]
        x, y, w, h = layer_place(canvas.size, image.size, *position)
        left, top, right, bottom = max(0, x), max(0, y), min(canvas.width, x + w), min(canvas.height, y + h)
        if left < right and top < bottom:
            shown = draw(image, (right - left, bottom - top), x - left, y - top, w, h)
            canvas.alpha_composite(shown.convert("RGBA"), (left, top))
    return canvas


def composite_images(urls, layout="over", gap=0, background="transparent", place=(),
                     fetcher=None, cancel_check=lambda: None, deadline=None, *, slots=None, fields=None):
    """Several pictures in one PNG, in order. ``place``: scale, x and y in percent for ``layer``."""
    from PIL import Image
    if len(urls) < 2:
        raise NanoodleError("Connect at least two pictures.", code="missing-input")
    if layout == "layer":
        if slots is None:
            slots = range(1, len(urls) + 1)
        return _png_url(_layered(urls, background, place, fetcher, slots, fields or {},
                                 cancel_check=cancel_check, deadline=deadline))
    images, pixels, limit = [], 0, MAX_SIDE * MAX_SIDE
    width = height = 0
    for url in urls:
        cancel_check()
        image = open_upright(media_bytes(url, fetcher), cancel_check=cancel_check, deadline=deadline)
        # Nothing is made smaller, so stop reading once the result cannot fit.
        pixels += image.width * image.height
        if pixels > limit:
            break
        images.append(image)
    else:
        width, height, placed = composite_plan([image.size for image in images], layout, gap)
    if not 0 < max(width, height) <= MAX_SIDE:
        raise NanoodleError("composite: result would exceed the max image dimension", code="media-failed")
    canvas = Image.new("RGBA", (width, height), _background(background))
    for image, (x, y, w, h) in zip(images, placed):
        cancel_check()
        canvas.alpha_composite(draw(image, (w, h), 0, 0, w, h).convert("RGBA"), (x, y))
    return _png_url(canvas)


class DepthShift:
    """A picture whose near parts can be moved one way and its far parts the other.

    A pixel's way depends only on its depth. So each depth in the map gets one offset
    into the pixels, and Pillow mixes the neighbours of a position between pixels.
    """

    def __init__(self, image_url, depth_url, reach, fetcher=None, **limits):
        """``depth_url`` is white where the picture is near. ``reach`` is the largest (x, y) shift."""
        from PIL import Image
        image = open_upright(media_bytes(image_url, fetcher), **limits).convert("RGB").convert("RGBA")
        depth = open_upright(media_bytes(depth_url, fetcher), "the depth map", **limits).convert("RGB")
        if max(image.size) > MAX_SIDE:
            raise NanoodleError("the picture is too large (at most %d pixels a side)" % MAX_SIDE, code="media-failed")
        self.size = width, height = image.size
        # The nearest depth pixel, counted from the corner as every other version of this step does.
        near = depth.transform(image.size, Image.Transform.AFFINE, (
            depth.width / width, 0, -0.5 * depth.width / width + 1e-6,
            0, depth.height / height, -0.5 * depth.height / height + 1e-6), Image.Resampling.NEAREST)
        # Its brightness in thousandths: a large shift shows the fractions that a coloured map has.
        shares = [map(share.__mul__, band.tobytes()) for share, band in zip((299, 587, 114), near.split())]
        self.depth = array("I", map(sum, zip(*shares)))
        self.depths = set(self.depth)
        # Repeat the edge pixels as far as a shift can reach, so no position needs a check.
        x, y = (math.ceil(abs(r)) + 1 if r else 0 for r in reach)
        padded = Image.new("RGBA", (width + 2 * x, height + 2 * y))
        inner = (x, y, x + width, y + height)
        padded.paste(image, inner[:2])
        for edge, box in (((0, 0, 1, height), (0, y, x, inner[3])),
                          ((width - 1, 0, width, height), (inner[2], y, padded.width, inner[3]))):
            if x:
                padded.paste(image.crop(edge).resize((x, height)), box)
        if y:
            for row, box in ((y, (0, 0, padded.width, y)),
                             (inner[3] - 1, (0, inner[3], padded.width, padded.height))):
                padded.paste(padded.crop((0, row, padded.width, row + 1)).resize((padded.width, y)), box)
        self.stride, self.origin = padded.width, y * padded.width + x
        self.pixels = array("I", padded.tobytes())

    def shifted(self, shift_x, shift_y, check_cancel=lambda: None):
        """White moves by the whole shift, black by as much the other way, and middle grey stays."""
        from PIL import Image
        width, height = self.size
        offsets, parts_x, parts_y = {}, {}, {}
        for depth in self.depths:
            way = 2 * depth / 255000 - 1
            x, y = -way * shift_x, -way * shift_y
            offsets[depth] = math.floor(y) * self.stride + math.floor(x)
            parts_x[depth] = round_half_up((x - math.floor(x)) * 255)
            parts_y[depth] = round_half_up((y - math.floor(y)) * 255)
        # The pixel at a position, then its neighbours to the right and below where a shift needs them.
        steps = [(0, 1) if shift_x else (0,), (0, self.stride) if shift_y else (0,)]
        corners = [(self.pixels[below + right:] if below + right else self.pixels, array("I"))
                   for below in steps[1] for right in steps[0]]
        for row in range(height):
            if row % 64 == 0:
                check_cancel()
            start = self.origin + row * self.stride
            pick = itemgetter(*map(add, range(start, start + width),
                                   map(offsets.__getitem__, self.depth[row * width:(row + 1) * width])))
            for pixels, out in corners:
                found = pick(pixels)
                out.extend(found if width > 1 else (found,))
        found = [Image.frombytes("RGBA", self.size, out.tobytes()).convert("RGB") for _pixels, out in corners]
        for steps, parts in ((steps[0], parts_x), (steps[1], parts_y)):
            if len(steps) > 1:
                mix = Image.frombytes("L", self.size, bytes(map(parts.__getitem__, self.depth)))
                found = [Image.composite(after, here, mix) for here, after in zip(found[::2], found[1::2])]
        return found[0]
