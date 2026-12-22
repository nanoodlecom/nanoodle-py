"""Pictures as a request carries them: small enough to send, and masks that fit their source.

Pillow does this work, so a paid request never fails for want of ffmpeg.
"""

import io

from .errors import NanoodleError
from .media import MEDIA_INLINE_MAX, is_data_url, make_data_url, parse_data_url
from .transport import origin_of

# Room for the rest of the request (model id, prompt, options) beside the picture.
INLINE_IMAGE_BUDGET = MEDIA_INLINE_MAX - 128 * 1024
# The longest side tried, in this order, until the picture fits.
FIT_SIDES = (2048, 1448, 1024, 724, 512)
MAX_SIDE = 8192     # the largest picture any step works on
_JPEG_QUALITY = 90


def _open(data):
    """A lazily read picture: its size is known, its pixels are not decoded yet."""
    from PIL import Image
    return Image.open(io.BytesIO(data))


def _encoded(image, was_png):
    out = io.BytesIO()
    if was_png or image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
        image.save(out, "PNG")
        return make_data_url(out.getvalue(), "image/png")
    image.convert("RGB").save(out, "JPEG", quality=_JPEG_QUALITY)
    return make_data_url(out.getvalue(), "image/jpeg")


def fit_image_inline(url, check_cancel=lambda: None):
    """``url`` itself when it can be sent as it is, else the same picture made smaller.

    NanoGPT has no upload address: an inline picture over the limit is certain to
    be refused, while image models return pictures that size every day.
    """
    if not is_data_url(url) or len(url) <= INLINE_IMAGE_BUDGET:
        return url
    from PIL import Image, ImageOps
    try:
        image = _open(parse_data_url(url)[1])
        was_png = image.format == "PNG"
        image = ImageOps.exif_transpose(image)
        if image.mode in ("P", "1"):    # palettes cannot be blended
            image = image.convert("RGBA" if "transparency" in image.info else "RGB")
        for side in FIT_SIDES:
            check_cancel()
            smaller = image.copy()
            smaller.thumbnail((side, side), Image.Resampling.LANCZOS)   # never makes it larger
            fitted = _encoded(smaller, was_png)
            if len(fitted) <= INLINE_IMAGE_BUDGET:
                return fitted
    except (NanoodleError, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        raise NanoodleError("image is too large to send inline (~4 MB max) and couldn't be made smaller (%s) — "
                            "use a smaller image" % error, code="body-too-large") from None
    raise NanoodleError("image is too large to send inline even after resizing (~4 MB max) — use a smaller image",
                        code="body-too-large")


def _picture(url, read, what):
    """(picture, its size as it is shown) — a rotated photo's sides are swapped."""
    if not is_data_url(url) and origin_of(url) is None:
        raise NanoodleError("%s must be a data: or http(s) URL" % what, code="invalid-input")
    data = parse_data_url(url)[1] if is_data_url(url) else read(url)
    try:
        image = _open(data)
        width, height = image.size
        if image.getexif().get(0x0112, 1) >= 5:
            width, height = height, width
    except Exception:   # noqa: BLE001 - whatever a broken file makes Pillow raise
        raise NanoodleError("couldn't read %s" % what, code="media-failed") from None
    if max(width, height) > MAX_SIDE:
        raise NanoodleError("%s is too large (%dx%d, at most %d pixels a side)" % (what, width, height, MAX_SIDE),
                            code="invalid-input")
    return image, (width, height)


def mask_to_source(mask_url, source_url, read):
    """The mask over black at the source's size: white is repainted, and whatever
    the mask leaves transparent is kept. ``read(url)`` downloads without the key."""
    from PIL import Image, ImageOps
    from .pictures import draw
    source, size = _picture(source_url, read, "the source image")
    mask, _size = _picture(mask_url, read, "the mask")
    try:
        both_png = source.format == mask.format == "PNG"
        mask = ImageOps.exif_transpose(mask).convert("RGBA")
        if both_png and mask.size != size:      # as a browser canvas does it
            mask = draw(mask, size, 0, 0, *size)
        flat = Image.alpha_composite(Image.new("RGBA", mask.size, "black"), mask).convert("RGB")
        if flat.size != size:
            flat = flat.resize(size, Image.Resampling.BILINEAR)
    except (OSError, ValueError, SyntaxError):
        raise NanoodleError("couldn't read the mask", code="media-failed") from None
    out = io.BytesIO()
    flat.save(out, "PNG")
    return make_data_url(out.getvalue(), "image/png")
