"""Reading the price tables of a catalog, and the notes on where that took a guess."""

import math
import re
import threading

from .unset import js_number, js_string, js_trim


def _num(x):
    """A catalog figure as a number, or None. Neither yes/no nor a list is one."""
    if isinstance(x, bool) or not isinstance(x, (int, float, str)):
        return None
    n = js_number(x)
    return n if math.isfinite(n) else None


def _jmax(*xs):
    """Math.max: NaN when any argument is NaN, -inf with none."""
    out = -math.inf
    for x in xs:
        if x != x:
            return math.nan
        if x > out:
            out = x
    return out


def _first(*xs):
    """The first value that is not None (JavaScript's ``??``)."""
    for x in xs:
        if x is not None:
            return x
    return None


def _first_of(table, *keys):
    """The first value under these keys that is not None. The keys after it are not read, so that a price
    under one of them is reported as missing from the estimate."""
    for key in keys:
        value = table.get(key)
        if value is not None:
            return value
    return None


def _dict(x):
    return x if isinstance(x, dict) else {}


def _truthy(x):
    """JavaScript truthiness: an empty dict or list is still a value there."""
    if x is None or x is False:
        return False
    if isinstance(x, (int, float)) and not isinstance(x, bool):
        return x == x and x != 0
    if isinstance(x, str):
        return x != ""
    return True


def _key(map_, k):
    """``map_[k]`` as JavaScript reads it: the key written as text, exact case."""
    if k is None:
        return None
    return map_.get(k if isinstance(k, str) else js_string(k))


# Why the node being priced is a guess. _priced_node starts a list for each
# node; the helpers below add a reason whenever they have to fall back. Each
# thread prices one node at a time.
_state = threading.local()


def _guess(why):
    g = getattr(_state, "guesses", None)
    if g is not None and why not in g:
        g.append(why)


def _quietly(fn):
    """Run fn without recording guesses (a probe price, not the node's price)."""
    saved = getattr(_state, "guesses", None)
    _state.guesses = None
    try:
        return fn()
    finally:
        _state.guesses = saved


def _probed(fn):
    """The same, with the reasons the probe would have given for a guess: ``{"v", "why"}``."""
    saved = getattr(_state, "guesses", None)
    _state.guesses = why = []
    try:
        return {"v": fn(), "why": why}
    finally:
        _state.guesses = saved


_ARRAY_INDEX_RE = re.compile(r"0|[1-9][0-9]{0,9}")


def _js_keys(d):
    """The keys of ``d`` in the order JavaScript lists an object's keys: whole
    numbers written plainly ("0", "10"; not "07", "-1" or "1.5") first, from
    the smallest, then the others as written. A catalog parsed in JavaScript
    comes out in that order, so where the estimate takes a first key or keeps
    the first of equal entries, both libraries pick the same one."""
    whole, rest = [], []
    for k in d:
        s = k if isinstance(k, str) else js_string(k)
        if _ARRAY_INDEX_RE.fullmatch(s) and int(s) < 2 ** 32 - 1:
            whole.append((int(s), k))
        else:
            rest.append(k)
    whole.sort(key=lambda x: x[0])
    return [k for _n, k in whole] + rest


def _tier_entry(map_, tier):
    """The entry of a tier map for ``tier``: the exact key, else the same key in another case."""
    if tier is None or tier == "":
        return None
    key = tier if isinstance(tier, str) else js_string(tier)
    if key in map_:
        return map_[key]
    lower = key.lower()
    for k in map_:
        if str(k).lower() == lower:
            return map_[k]
    return None


def _no_price_for(want):
    if want is not None and want != "":
        return 'the catalog lists no price for "%s"' % js_string(want)
    return "the catalog price depends on a tier the run does not choose"


def pick_by_res(map_, req_res=None, def_res=None):
    """The price for the tier the run requests (``req_res``; ``def_res`` only when
    it requests none). A tier the map does not list is not priced from another
    tier: the dearest entry is used and the node becomes a guess. A map with one
    price for every tier needs no tier."""
    if not isinstance(map_, dict):
        return None
    want = req_res if (req_res is not None and req_res != "") else def_res
    hit = _num(_tier_entry(map_, want))
    if hit is not None:
        return hit
    vals = [v for v in (_num(x) for x in map_.values()) if v is not None]
    if not vals:
        return None
    top = max(vals)
    if any(v != top for v in vals):
        _guess(_no_price_for(want))
    return top


def pick_obj_by_res(map_, req_res=None, def_res=None):
    if not isinstance(map_, dict):
        return None
    want = req_res if (req_res is not None and req_res != "") else def_res
    hit = _tier_entry(map_, want)
    if isinstance(hit, dict):
        return hit
    objs = [map_[k] for k in _js_keys(map_) if isinstance(map_[k], dict)]
    if not objs:
        return None
    if len(objs) > 1:
        _guess(_no_price_for(want))

    # The table with the dearest entry stands in for the one the catalog does not
    # name; of equally dear tables, the first in JavaScript's key order.
    def dearest(o):
        return _jmax(*[v for v in (_num(x) for x in o.values()) if v is not None])

    best = objs[0]
    for o in objs[1:]:
        if dearest(o) > dearest(best):
            best = o
    return best


def video_lora_on(fields):
    """A LoRA row counts only once it carries a URL: the runner sends nothing
    for a blank row, so a blank row must not flip the estimate onto the LoRA tier.
    _priced_node has taken the rows away where the model takes none."""
    f = fields or {}
    rows = f.get("loras") if isinstance(f.get("loras"), list) else (
        [{"url": f.get("loraUrl")}] if js_trim(js_string(f.get("loraUrl") or "")) else [])
    return any(js_trim(js_string(_dict(r).get("url") or "")) for r in rows)
