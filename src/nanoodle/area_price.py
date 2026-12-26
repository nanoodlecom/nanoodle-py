"""Prices that follow the pixels of the source picture, for the estimate. An upscaler or restorer bills started
blocks of megapixels, with a rate for each algorithm. A 3D model can bill started megapixels."""

import math

from .errors import NanoodleError
from .fields import round_half_up
from .media import as_url, is_data_url, media_bytes
from .models import PICTURE_BLOCKS
from .picture_size import header_size, size_limit, upscale_factor
from .price_tables import _dict, _first, _guess, _key, _num


def _above(x):
    number = _num(x)
    return number if number is not None and number > 0 else None


def _started(pixels, block):
    """Started blocks. A division that is off in the last digit does not start another."""
    return max(1, math.ceil(pixels / block - 1e-9))


def held_size(fields):
    """(width, height) of the picture that a step holds, None when that is no file."""
    url = as_url(fields.get("image"))
    try:
        return header_size(media_bytes(url)) if is_data_url(url) else None
    except NanoodleError:
        return None


# Ideogram 4.6 gives an edit the size of its picture, and a picture of more pixels than this costs what the largest listed
# size does.
_SOURCE_SIZED, _SOURCE_PIXELS, _LARGEST = "ideogram/v4.6", 2048 * 2048, "4096x4096"


def priced_size(model, ntype, size, size_of):
    """The size in the price list that counts for a picture sent with ``size``. ``size_of()``: the (width, height) of its
    source, None when it is not known."""
    if model.get("id") != _SOURCE_SIZED or ntype == "image" or size != "auto":
        return size
    source = size_of()
    if not source:
        _guess("the price follows the size of the picture, which is not known: this is the least")
    return _LARGEST if source and source[0] * source[1] > _SOURCE_PIXELS else size


def _sent_pixels(model, fields, size):
    """The pixels of the source as it goes out: within the model's limit. None when they are not known."""
    if not size:
        return None
    limit = size_limit(model, fields)
    width, height = limit(size) if limit else size
    return width * height


def block_tariffs(model):
    """The rows of a price list in blocks of megapixels, or None for another kind of list."""
    pricing, block = _dict(model.get("pricing")), PICTURE_BLOCKS.get(model.get("id"))
    own, price = pricing.get("tariffs"), block and _dict(pricing.get("per_image")).get("source")
    if price:
        return [{"source": {"usd_per_started_block": price, "megapixels_per_block": block}}]
    return [row for row in own if isinstance(row, dict)] if isinstance(own, list) and own else None


def block_price(model, rows, fields, size):
    """The price of one picture by such a list, or None. Where the graph leaves something open it is the
    dearest price that the list allows, as a guess, but only the least for a picture of unknown ``size``."""
    pricing, algorithm = model["pricing"], _dict(fields.get("modelOpts")).get("topaz_model")
    chosen = fields.get("size")
    unit = _above(pricing.get("megapixel_pixels")) or 1e6
    target = _above(_key(_dict(pricing.get("target_megapixels")), chosen))
    pixels = _sent_pixels(model, fields, size)
    named = [row for row in rows if row.get("algorithm") == algorithm]

    def usd(mode, area):
        """What one mode of a row asks: ``area`` in pixels, None when it is not known."""
        rate, block = _above(_dict(mode).get("usd_per_started_block")), _above(_dict(mode).get("megapixels_per_block"))
        if rate is None:
            return None
        return round_half_up(rate * (_started(area, block * unit) if area is not None and block else 1) * 1e6) / 1e6

    def price_of(row):
        if target is None:
            own, area = _key(row, chosen), pixels
            if area is not None and own is row.get("scale"):
                area *= upscale_factor(model, fields) ** 2
            return usd(_first(own, row.get("source")), area)
        full, scaled = usd(row.get("target"), target * unit), usd(row.get("scale"), target * unit)
        # A target of exactly 1, 2, 3 or 4 times the picture bills as that scale.
        if not pricing.get("target_integer_scale_tariff") or scaled is None or scaled == full:
            return _first(full, scaled)
        if pixels:
            times = math.sqrt(target * unit / pixels)
            return scaled if full is None or (times.is_integer() and times <= 4) else full
        if full is not None:
            _guess("a target that is a whole multiple of the picture bills another rate, and the size of the picture "
                   "is not known")
        return max(full or 0, scaled)

    prices = [price for price in map(price_of, named or rows) if price is not None]
    least = _above(pricing.get("starting_at"))
    if not prices:
        if least is not None:
            _guess("the catalog does not price this size, only the least that the model costs")
        return least
    if target is None and pixels is None:
        _guess("the price follows the size of the picture, which is not known: this is the least")
    if len(set(prices)) > 1:
        _guess('the catalog lists no price for the algorithm "%s"' % algorithm if algorithm
               else "the step names no algorithm, and they have different prices")
    return max(prices)


def band_price(model, fields, size):
    """The price of one picture by the size of the result, for a list of bands (Bria Upscale Exact). The least when nobody
    knows the size."""
    pricing, pixels = model["pricing"], _sent_pixels(model, fields, size)
    bands, least = pricing.get("bands"), pricing.get("starting_at")
    if pixels is not None:
        made = pixels * upscale_factor(model, fields) ** 2 / 1e6
        band = next((band for band in map(_dict, bands) if made <= (_num(band.get("max_output_megapixels")) or 0)), None)
        if band:
            return _above(band.get("usd_per_image"))
    _guess("the price follows the size of the picture, which is not known: this is the least")
    return _above(least)


def megapixel_price(model, fields, size):
    """The price of a 3D model by the started megapixels of its picture, or None when it has another kind of
    price."""
    pricing = _dict(model.get("pricing"))
    rate = _above(pricing.get("per_started_input_megapixel"))
    if rate is None:
        return None
    least = _above(pricing.get("minimum_megapixels")) or 1
    unit = _above(pricing.get("pixels_per_megapixel")) or 1e6
    # per_run_by_variant says per_run once more. It is read here, so the estimate knows that nothing is left out.
    run, runs = pricing.get("per_run"), _dict(pricing.get("per_run_by_variant"))
    pixels = _sent_pixels(model, fields, size)
    if pixels is not None:
        return rate * max(least, _started(pixels, unit))
    _guess("the price follows the size of the picture, which is not known: this is the least")
    return _above(run) or _above(runs.get("default")) or rate * least
