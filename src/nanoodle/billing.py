"""What an answer says it cost.

The order is the same in the JavaScript, Python and Rust executors: a positive
``cost`` in the body, ``x_nanogpt_pricing``, ``metadata.cost``, a ``cost`` of 0,
then the headers x-cost, x-nano-cost and x-nanogpt-pricing. No figure at all is
not "free": it leaves the run's total marked as not exact.
"""

import json
import math
import re

from .unset import js_number, js_trim

# A reported cost: plain decimal text or a number. The pattern has one way to
# match each digit (the point is not optional between two digit runs), so a
# long string that fails is rejected in linear time.
_COST_RE = re.compile(r"\+?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def reported_usd(v):
    """A reported cost as money, or None when it is not one.

    A run can only spend, so a negative, NaN or infinite figure is unknown
    rather than a refund: added to the run total it would lower what a paid
    server charges while the total still looked exact. Blank text and values
    that are not numbers (True, [0.1]) are not figures either, and neither is
    text that is not a plain decimal number ("0x10", "12abc", "1_000"), of
    which float() would read a figure the provider never wrote.
    """
    if _is_number(v):
        n = js_number(v)
    elif isinstance(v, str) and _COST_RE.fullmatch(js_trim(v)):
        n = float(js_trim(v))
    else:
        return None
    return n if math.isfinite(n) and n >= 0 else None


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _balance(v):
    """A reported balance, or None: "inf" and 1e400 are not amounts, and JSON cannot carry them."""
    try:
        n = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if math.isfinite(n) else None


def _first(values):
    return next((usd for usd in map(reported_usd, values) if usd is not None), None)


def _pricing_usd(pricing):
    """The figure in a pricing object, wherever it came from."""
    if not isinstance(pricing, dict):
        return None
    return _first(pricing.get(key) for key in ("costUsd", "cost", "amount"))


def cost_from_json(body):
    """(usd, remaining balance) from a JSON answer; None for what it does not say.
    Present-but-zero is known to be free and is kept."""
    if not isinstance(body, dict):
        return None, None
    pricing = body.get("x_nanogpt_pricing")
    metadata = body.get("metadata")
    cost = reported_usd(body.get("cost")) if _is_number(body.get("cost")) else None
    others = (_pricing_usd(pricing), reported_usd(metadata.get("cost")) if isinstance(metadata, dict) else None)
    usd = cost if cost else next((v for v in others if v is not None), cost)
    balances = (body.get("remainingBalance"), pricing.get("remainingBalance") if isinstance(pricing, dict) else None)
    return usd, next((_balance(b) for b in balances if _is_number(b)), None)


def cost_from_headers(resp):
    """(usd, remaining balance) from the headers, which is all a binary answer has.

    A server that moves a paid request with a redirect may name the price only there.
    """
    usd, balance = _header_figures(resp)
    if usd is None:
        usd = next((u for u, _ in map(_header_figures, getattr(resp, "redirects", ())) if u is not None), None)
    return usd, balance


def _header_figures(resp):
    usd = _first((resp.header("x-cost"), resp.header("x-nano-cost")))
    if usd is None:
        try:
            usd = _pricing_usd(json.loads(resp.header("x-nanogpt-pricing") or "null"))
        except ValueError:
            pass
    return usd, _balance(resp.header("x-remaining-balance"))


def cost_of(body, resp):
    """The body's price wins over the headers', the balance header over the body's."""
    usd, balance = cost_from_json(body)
    header_usd, header_balance = cost_from_headers(resp)
    return header_usd if usd is None else usd, balance if header_balance is None else header_balance
