"""Whether a node setting counts as left empty.

The runner (engine.py, cleanvoice.py) and the estimate (estimate.py) both ask
this one question, so a setting the run leaves out of its request is priced
exactly as an empty one: one rule, not two kept in step by hand.

A length, size, resolution, aspect or token cap is empty when it is missing,
False, NaN, blank, or zero: 0, -0, "0", " 0 ", "00", "0.0". No request asks
for a zero-second clip or a zero size. The runner used to drop some of these
(the number 0) and send others (the string "0"), and the provider then billed
its own default length while the estimate priced the shortest one. Any other
value ("5", "5s", "auto", "720p") is a setting and goes out as given.

Only text or a number can be a setting. Anything else (a list such as [0] or
["5"], a dict, True, an infinite number that a JSON request cannot carry) is
empty too: the run leaves it out rather than send something whose meaning is
up to the provider.

Text is read as a number the way the JavaScript library reads it (its
Number()), so both libraries treat every string the same way: "0x0" and ".0"
are zero, "1_0" and full-width digits are not numbers at all.
"""

import math
import re
from decimal import Decimal

# The characters JavaScript's trim() removes. Python's str.strip() differs: it
# also strips the ASCII separators \x1c-\x1f and \x85, and keeps \ufeff.
_JS_SPACE = ("\t\n\x0b\x0c\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006"
             "\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff")
# ASCII digits only: Python's \d and float() also accept other scripts' digits.
_DECIMAL_RE = re.compile(r"[+-]?(?:Infinity|(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)")
_PREFIXED_RE = re.compile(r"0(?:[xX]([0-9a-fA-F]+)|[oO]([0-7]+)|[bB]([01]+))")


def js_trim(s):
    """``s`` without the leading and trailing white space JavaScript's trim() removes."""
    return s.strip(_JS_SPACE)


def folded(name):
    """How two spellings of a name, an id or a key are compared."""
    return js_trim(str(name)).lower()


def well_formed(s):
    """``s`` with half surrogate pairs, which have no UTF-8 form, as U+FFFD, and halves that belong together joined."""
    return s if s.isascii() else s.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def _big(n):
    """A Python int as a float; one too large for a float is infinite, as in JavaScript."""
    try:
        return float(n)
    except OverflowError:
        return math.inf if n > 0 else -math.inf


def js_number(v):
    """``v`` read as a number the way JavaScript's Number() reads it; NaN when it is not one.

    Text: blank is 0; decimal, exponent and 0x/0o/0b spellings read; anything
    else (including "1_0", "5s" and non-ASCII digits) is NaN. True and False
    are 1 and 0. A list reads as its text ([5] is 5, [] is 0). None and other
    values are NaN, so a caller that treats None as "missing" checks first.
    """
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, int):
        return _big(v)
    if isinstance(v, float):
        return v
    if isinstance(v, str):
        t = js_trim(v)
        if not t:
            return 0.0
        if _DECIMAL_RE.fullmatch(t):
            if t.lstrip("+-") == "Infinity":
                return -math.inf if t[0] == "-" else math.inf
            return float(t)   # a huge exponent or digit run reads as infinity, as in JavaScript
        m = _PREFIXED_RE.fullmatch(t)
        if m:
            digits, base = next((g, b) for g, b in zip(m.groups(), (16, 8, 2)) if g is not None)
            return _big(int(digits, base))
        return math.nan
    if isinstance(v, list):
        return js_number(_list_text(v))
    return math.nan


def _list_text(v):
    """How JavaScript joins a list into text. It does the same with a list inside, so these are all values in turn. A
    function that called itself for each level would end at a few hundred."""
    texts, left = [], [v]
    while left:
        item = left.pop()
        if isinstance(item, list) and item:
            left.extend(reversed(item))
        else:
            texts.append("" if item is None or item == [] else js_string(item))
    return ",".join(texts)


def _js_number_text(x):
    """A float written the way JavaScript writes a number: 5 not 5.0, 1e-7 not 1e-07."""
    if x != x:
        return "NaN"
    if math.isinf(x):
        return "Infinity" if x > 0 else "-Infinity"
    if x == 0:
        return "0"
    sign = "-" if x < 0 else ""
    # repr gives the shortest digits that read back as x, as JavaScript does.
    _sign, digits, exp = Decimal(repr(abs(x))).as_tuple()
    n = exp + len(digits)          # x is 0.ddd × 10^n
    s = "".join(str(d) for d in digits).rstrip("0")
    k = len(s)
    if k <= n <= 21:
        return sign + s + "0" * (n - k)
    if 0 < n <= 21:
        return sign + s[:n] + "." + s[n:]
    if -6 < n <= 0:
        return sign + "0." + "0" * (-n) + s
    e = n - 1
    mant = s if k == 1 else s[0] + "." + s[1:]
    return sign + mant + "e" + ("+" if e >= 0 else "-") + str(abs(e))


def js_string(v):
    """``v`` as text the way JavaScript's String() writes it.

    None is "null" (a JSON null), True is "true", 5.0 is "5", a list is its
    items joined with commas, and a dict is "[object Object]".
    """
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        # Every JavaScript number is a double, so an integer past 2**53 is
        # written as its nearest double ("9007199254740992" for 2**53 + 1).
        return str(v) if abs(v) <= 2 ** 53 else _js_number_text(_big(v))
    if isinstance(v, float):
        return _js_number_text(v)
    if isinstance(v, str):
        return v
    if isinstance(v, list):
        return _list_text(v)
    return "[object Object]"


_ARRAY_INDEX_RE = re.compile(r"0|[1-9][0-9]{0,9}")


def js_keys(d):
    """JavaScript lists array indices first, from the smallest, then the other keys as written.
    For example, "0" and "10" count as indices while "07", "-1" and "1.5" keep their order.
    """
    whole, rest = [], []
    for k in d:
        s = k if isinstance(k, str) else js_string(k)
        if _ARRAY_INDEX_RE.fullmatch(s) and int(s) < 2 ** 32 - 1:
            whole.append((int(s), k))
        else:
            rest.append(k)
    whole.sort(key=lambda x: x[0])
    return [k for _n, k in whole] + rest


def js_parse_float(v):
    """``v`` read the way JavaScript's parseFloat() reads it: the leading number of its text, else NaN."""
    if isinstance(v, bool) or v is None:
        return math.nan     # "true", "false", "null" have no leading number
    if isinstance(v, int):
        return _big(v)
    if isinstance(v, float):
        return v
    if isinstance(v, list):
        v = _list_text(v)
    if not isinstance(v, str):
        return math.nan
    m = _DECIMAL_RE.match(v.lstrip(_JS_SPACE))
    if not m:
        return math.nan
    t = m.group(0)
    if t.lstrip("+-") == "Infinity":
        return -math.inf if t[0] == "-" else math.inf
    return float(t)


def js_truthy(v):
    """Whether JavaScript reads a JSON value as true: None, False, 0, NaN and blank are false;
    anything else, an empty dict or list too, is true."""
    if isinstance(v, (int, float)):
        return v == v and v != 0
    return v is not None and v != ""


def is_unset(v):
    """True when a setting counts as left empty (see the module note)."""
    if isinstance(v, bool):
        return True
    if isinstance(v, (int, float)):
        n = _big(v) if isinstance(v, int) else v
        return not math.isfinite(n) or n == 0       # NaN, infinite, 0, -0
    if not isinstance(v, str):
        return True                                 # None, a list, a dict, anything else
    t = js_trim(v)
    return t == "" or js_number(t) == 0
