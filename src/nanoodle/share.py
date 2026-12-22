"""Decode-only codec for nanoodle share links — the editor stays the single
encoder of record; these functions only ever read.

Wire formats (mirrors index.html's loadFromHash / buildShareUrl and the
nanoodle-js src/share.mjs twin, locked by the golden fixtures in
tests/fixtures/share/ — those are minted by a REAL editor and shared
byte-identically between the JS and Python libraries):

    #g=<b64url(gzip(graph JSON))>          workflow link (editor 🔗 Share)
    #j=<b64url(graph JSON)>                uncompressed fallback (no CompressionStream)
    #a=<b64url(gzip(app payload))>         app link (play.html); payload = { v, graph, files?, name?, lang?, ... }
    #a=u<b64url(app payload)>              uncompressed app fallback ('u' tag inside the value)
    #ga=…                                  editor↔play handoff — internal transport, deliberately NOT supported

Stdlib only (zlib for gzip, base64 for base64url, urllib for the by-hand
redirect reads on short links). Direct fragment links decode with zero network
I/O; only fragment-less http(s) URLs (short links) ever touch the network.
"""

import base64
import binascii
import re
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable
from typing import Any, Optional
from urllib.parse import urljoin

from .errors import NanoodleError
from .graph import parse_graph_json
from .unset import js_trim

# ASCII only when ignoring case, as in JavaScript: without re.ASCII the long s
# ("ſ") matches "s", so "httpſ://…" passed for a link and a short link was fetched.
_URL_RE = re.compile(r"^https?://", re.I | re.ASCII)
_FRAG_RE = re.compile(r"^#?(ga|[gja])=")
_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def is_share_ref(s: object) -> bool:
    """True when a string is addressable as a share link: an http(s) URL, or a
    bare #g=/#j=/#a= (or tail g=/j=/a=) fragment."""
    return isinstance(s, str) and bool(_URL_RE.match(s) or _FRAG_RE.match(s))


def _bad_link(message):
    return NanoodleError("share link: " + message, code="invalid-graph")


def _b64url_to_bytes(s, what, salvage=False):
    if not _B64URL_RE.match(s):
        raise _bad_link("%s payload is not base64url data — is the URL complete?" % what)
    if salvage and len(s) % 4 == 1:
        s = s[:-1]   # a cut-off link: one character alone holds no whole byte
    # restore the '=' padding urlsafe_b64decode requires (share links drop it);
    # a truncated link can still be an impossible base64 length → friendly error
    try:
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    except (binascii.Error, ValueError):
        raise _bad_link("%s payload is not base64url data — the link may be truncated" % what)


def _parse_json(text, what):
    try:
        return parse_graph_json(text)
    except NanoodleError:
        raise _bad_link("%s payload decoded but is not valid JSON — the link may be truncated" % what)


def _gunzip_text(buf, what):
    try:
        # wbits 16 + MAX_WBITS decodes a gzip container (matches the editor's
        # CompressionStream('gzip') and nanoodle-js's gunzipSync). A gzip file may
        # hold several members; bytes that are not one mean a damaged link.
        out = []
        while buf or not out:
            member = zlib.decompressobj(16 + zlib.MAX_WBITS)
            out.append(member.decompress(buf))
            if not member.eof:
                raise zlib.error("incomplete gzip data")
            buf = member.unused_data
        return b"".join(out).decode("utf-8")
    except (zlib.error, UnicodeDecodeError):
        raise _bad_link("%s payload is not valid gzip data — the link may be truncated" % what)


# ---- best-effort salvage for damaged links ----------------------------------
# Links get mangled in transit all the time — chat apps, line wraps, and manual
# copy/paste flip or drop a character, which breaks the gzip CRC (and often a
# few JSON characters) while leaving most of the payload intact. Executors only
# need `nodes` and `links`, so when strict decoding fails we lax-decompress
# (trailer ignored, partial output kept) and pull those two arrays out of the
# damaged text. Cosmetic editor state (view, nid/lid) is sacrificed; damage
# inside the graph itself still fails with the original error. Results carry
# ``"recovered": True`` so callers can warn. (Mirrors nanoodle-js share.mjs.)


def _gzip_body_start(b):
    """Offset of the deflate body inside a gzip member, or -1 when not gzip."""
    if len(b) < 11 or b[0] != 0x1F or b[1] != 0x8B or b[2] != 8:
        return -1
    flg = b[3]
    i = 10
    if flg & 4:  # FEXTRA
        if i + 2 > len(b):
            return -1
        i += 2 + (b[i] | (b[i + 1] << 8))
    if flg & 8:  # FNAME
        while i < len(b) and b[i] != 0:
            i += 1
        i += 1
    if flg & 16:  # FCOMMENT
        while i < len(b) and b[i] != 0:
            i += 1
        i += 1
    if flg & 2:  # FHCRC
        i += 2
    return i if i < len(b) else -1


def _gunzip_lax(buf):
    """Best-effort gunzip: raw-inflate the body, ignore the CRC32/ISIZE
    trailer, keep partial output on truncation. None when nothing
    decompressible remains."""
    start = _gzip_body_start(buf)
    if start < 0:
        return None
    # The 8-byte trailer is junk to a raw-deflate decoder; drop it up front
    # (mirrors the JS twin — on a truncated payload this trims real data, but
    # the chunked loop below already keeps everything before the damage).
    body = buf[start:max(start + 1, len(buf) - 8)]
    d = zlib.decompressobj(-zlib.MAX_WBITS)
    out = []
    try:
        for i in range(0, len(body), 1024):  # chunked so a late error keeps earlier output
            out.append(d.decompress(body[i:i + 1024]))
        out.append(d.flush())
    except zlib.error:
        pass
    data = b"".join(out)
    return data or None


# The next character that can change the scan's state, outside a string and inside one.
_SCAN_OUT_RE = re.compile(r'[\[\]{}"]')
_SCAN_IN_RE = re.compile(r'["\\]')
_SCAN_OUT_STOPS = frozenset('[]{}"')
_SPACES_RE = re.compile(r"\s*")


def _match_bracket(text, i, budget):
    """Index of the bracket closing text[i] (a "[" or "{"), string-aware; -1
    when unbalanced, -2 when the scan budget ran out first. Every character
    scanned is taken from ``budget[0]``, except one escaped by a backslash.

    A run of characters that cannot change the scan (spaces, string content)
    is jumped with a regex rather than stepped through in Python, which would
    make a link that inflates to megabytes of spaces cost seconds. The budget
    is charged with the characters jumped, so it runs out exactly where a
    step-by-step scan's would. It is settled where the scan stops, since only
    there can the outcome change; the pass that runs out finishes first, so
    the work is at most one pass more than the budget, still linear."""
    n = len(text)
    if i >= n or text[i] not in "[{":
        return -1
    left = budget[0]
    escaped = 0
    depth = 0
    in_str = False
    j = i
    while j < n:
        c = text[j]
        if in_str:
            if c == "\\":
                if j + 1 < n:
                    escaped += 1
                j += 2
            elif c == '"':
                in_str = False
                j += 1
            else:
                # One ordinary character is cheaper to step over than to search past.
                j += 1
                if j < n and text[j] != '"' and text[j] != "\\":
                    m = _SCAN_IN_RE.search(text, j)
                    j = n if m is None else m.start()
            continue
        if c == '"':
            in_str = True
        elif c == "[" or c == "{":
            depth += 1
        elif c == "]" or c == "}":
            depth -= 1
            if not depth:
                return _settle_scan(budget, left, j - i + 1 - escaped, j)
        else:
            j += 1
            if j < n and text[j] not in _SCAN_OUT_STOPS:
                m = _SCAN_OUT_RE.search(text, j)
                j = n if m is None else m.start()
            continue
        j += 1
    return _settle_scan(budget, left, n - i - escaped, -1)


def _settle_scan(budget, left, scanned, result):
    """Charge ``scanned`` characters to the budget; -2 when it had fewer left."""
    if scanned > left:
        budget[0] = min(left, 0) - 1
        return -2
    budget[0] = left - scanned
    return result


# Each occurrence of the key is tried in turn, and a damaged one can scan to
# the end of the text. A link that repeats the key thousands of times would
# then cost the square of its length (a 600-character link stalled a server
# for seconds), so all attempts together may scan only this many times the
# text. An honest damaged link needs one or two scans.
SALVAGE_SCANS = 4


def _extract_json_value(text, key):
    """Parse the value of ``"key": …`` out of possibly-damaged JSON text; None
    when no occurrence parses."""
    needle = '"%s"' % key
    budget = [SALVAGE_SCANS * len(text) + 1024]
    frm = 0
    while True:
        at = text.find(needle, frm)
        if at == -1:
            return None
        frm = at + 1
        # \s is the str.isspace() set; matched in one call, not a character at a time.
        j = _SPACES_RE.match(text, at + len(needle)).end()
        if j >= len(text) or text[j] != ":":
            continue
        j = _SPACES_RE.match(text, j + 1).end()
        end = _match_bracket(text, j, budget)
        if end == -2:
            return None
        if end == -1:
            continue
        try:
            return parse_graph_json(text[j:end + 1])
        except NanoodleError:
            continue  # damaged (or nested too deep to parse) here — try the next occurrence


def _salvage_graph(text):
    if not text:
        return None
    nodes = _extract_json_value(text, "nodes")
    if not (isinstance(nodes, list) and nodes
            and all(isinstance(n, dict) and isinstance(n.get("type"), str) for n in nodes)):
        return None
    links = _extract_json_value(text, "links")
    return {"v": 1, "nodes": nodes, "links": links if isinstance(links, list) else []}


def _lax_text(data):
    return data.decode("utf-8", errors="replace") if data else None


def decode_share_fragment(fragment: str, salvage: bool = True) -> dict[str, Any]:
    """Decode a share fragment ("#g=…", "g=…", "#a=…", …) to its graph.

    Returns a dict ``{"graph": dict, "kind": "g"|"j"|"a", "app": dict|None}``.
    ``app`` is present only for #a= links: ``{name?, lang?, has_files: bool}``
    (files/samples/lang are play.html presentation — executors run graphs, not
    apps). A damaged link whose graph was salvaged best-effort additionally
    carries ``"recovered": True`` (nodes + links only — cosmetic editor state
    is dropped); warn the user and suggest re-copying the link.

    ``salvage=False`` decodes strictly: a payload that is not valid gzip and
    JSON is refused instead of salvaged. A server that reads links from
    strangers should pass it; damaged links are a feature for people pasting
    their own links, not for anonymous input.
    """
    # Only True, or leaving the option out, salvages: a "false" or 0 read from
    # a server's configuration must not quietly turn salvage back on.
    salvage = salvage is True
    f = str(fragment)
    if f.startswith("#"):
        f = f[1:]
    if f.startswith("ga="):
        raise _bad_link(
            "#ga= is the editor↔app-builder handoff — an internal, unstable "
            "format. Open the link in a browser and use 🔗 Share to mint a #g= workflow "
            "link instead.")
    if f.startswith("g="):
        buf = _b64url_to_bytes(f[2:], "#g=", salvage)
        text = None
        try:
            text = _gunzip_text(buf, "#g=")
            return {"graph": _parse_json(text, "#g="), "kind": "g", "app": None}
        except NanoodleError as e:
            strict_err = e
        if not salvage:
            raise strict_err
        if text is None:
            text = _lax_text(_gunzip_lax(buf))
        graph = _salvage_graph(text)
        if not graph:
            raise strict_err
        return {"graph": graph, "kind": "g", "app": None, "recovered": True}
    if f.startswith("j="):
        text = _b64url_to_bytes(f[2:], "#j=", salvage).decode("utf-8", errors="replace")
        try:
            return {"graph": _parse_json(text, "#j="), "kind": "j", "app": None}
        except NanoodleError as e:
            if not salvage:
                raise e
            graph = _salvage_graph(text)
            if not graph:
                raise e
            return {"graph": graph, "kind": "j", "app": None, "recovered": True}
    if f.startswith("a="):
        tag = f[2:]
        strict_err = None
        json_text = None
        if tag[:1] == "u":
            json_text = _b64url_to_bytes(tag[1:], "#a=u", salvage).decode("utf-8", errors="replace")
        else:
            buf = _b64url_to_bytes(tag, "#a=", salvage)
            try:
                json_text = _gunzip_text(buf, "#a=")
            except NanoodleError as e:
                strict_err = e
                if salvage:
                    json_text = _lax_text(_gunzip_lax(buf))
        if strict_err is None:
            try:
                payload = _parse_json(json_text, "#a=")
            except NanoodleError as e:
                strict_err = e
                payload = None
            if payload is not None:
                if not isinstance(payload, dict) or not payload.get("graph"):
                    raise _bad_link("#a= app payload has no graph in it")
                app = {"has_files": bool(payload.get("files"))}
                name = payload.get("name")
                if isinstance(name, str) and name:
                    app["name"] = name
                lang = payload.get("lang")
                if isinstance(lang, str) and lang:
                    app["lang"] = lang
                return {"graph": payload["graph"], "kind": "a", "app": app}
        # A payload that parsed to null has no graph; there is no parse error to report.
        no_graph = strict_err or _bad_link("#a= app payload has no graph in it")
        if not salvage:
            raise no_graph
        # salvage: the app payload nests its graph — prefer the intact "graph"
        # object, else its nodes/links
        nested = _extract_json_value(json_text, "graph") if json_text else None
        if isinstance(nested, dict) and isinstance(nested.get("nodes"), list):
            graph = nested
        else:
            graph = _salvage_graph(json_text)
        if not graph:
            raise no_graph
        return {"graph": graph, "kind": "a", "app": {"has_files": False}, "recovered": True}
    raise _bad_link('no #g=/#j=/#a= fragment found in "%s"' % fragment)


def _fragment_of(url):
    i = url.find("#")
    return None if i == -1 else url[i:]


def share_fragment_of(ref: Optional[str]) -> Optional[str]:
    """The share fragment ``decode_share_url`` reads from ``ref`` without any
    network request, or None when it would resolve ``ref`` as a short link.

    This is the one fragment rule; a caller that must never fetch should test
    with it (or pass ``follow_short_links=False``) rather than with its own
    pattern. A bare #g=/#j=/#a= fragment counts, and so does an http(s) URL
    whose FIRST "#" starts one: "…/x##g=…" and "…/x#y#g=…" are short links,
    not share links.
    """
    if ref is None:
        return None
    # Trimmed as JavaScript trims, so both libraries read the same fragment
    # from the same text: str.strip() also drops \x1c-\x1f and \x85 but keeps
    # a leading byte order mark.
    s = js_trim(str(ref))
    if not _URL_RE.match(s):
        return s if _FRAG_RE.match(s) else None
    frag = _fragment_of(s)
    return frag if frag and _FRAG_RE.match(frag) else None


def _default_opener(url):
    """Read one redirect hop without following it (fragments ride the Location
    header, so we must read it by hand) and without attaching any credentials.

    Returns ``(status, location_or_none)``.
    """
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None  # surface the 3xx to us instead of auto-following

    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, method="GET")
    try:
        with opener.open(req, timeout=30) as resp:
            return resp.status, resp.headers.get("location")
    except urllib.error.HTTPError as e:
        return e.code, (e.headers.get("location") if e.headers else None)
    except urllib.error.URLError as e:
        raise NanoodleError("share link: could not resolve %s: %s" % (url, e.reason), code="network") from e
    except OSError as e:
        raise NanoodleError("share link: could not resolve %s: %s" % (url, e), code="network") from e


def decode_share_url(ref: str, opener: Optional[Callable] = None, max_hops: int = 5,
                     follow_short_links: bool = True, salvage: bool = True) -> dict[str, Any]:
    """Decode any nanoodle share reference — a full URL, a bare fragment, or a
    shortener link (da.gd/TinyURL/…) whose redirect target carries the fragment.

    Direct fragment links decode with ZERO network calls. Only fragment-less
    http(s) URLs trigger reads, and those are redirect-header reads with no
    credentials attached (the codec never sees an API key by construction).

    A server decoding links from strangers should pass
    ``follow_short_links=False``. Resolving a short link makes the caller's
    process request whatever URL the link names, and then follow its
    redirects, so the link is refused (``code`` "short-link") before any
    request. ``salvage=False`` is passed on to ``decode_share_fragment``.

    ``opener`` is an injectable hook ``opener(url) -> (status, location)`` used
    for the redirect reads (tests stub it; production uses urllib). Returns a
    dict ``{"graph", "kind", "app", "url"}``.
    """
    # Trimmed as share_fragment_of trims, so a link it calls a short link is
    # the one fetched here.
    s = js_trim(str(ref))
    if not _URL_RE.match(s):
        result = decode_share_fragment(s, salvage=salvage)
        result["url"] = s
        return result

    url = s
    frag = share_fragment_of(url)
    if frag:
        result = decode_share_fragment(frag, salvage=salvage)
        result["url"] = url
        return result

    # Only True, or leaving the option out, follows short links (as for salvage).
    if follow_short_links is not True:
        raise NanoodleError(
            'share link: this link has no #g=, #j= or #a= fragment right after its first "#", '
            "and short links are not followed here; pass the full share link instead", code="short-link")

    # No fragment on the URL itself → treat it as a short link and follow
    # redirects by hand: fragments ride in the Location header, which automatic
    # redirect handling would consume before we could read it.
    fetch = opener or _default_opener
    for _ in range(max_hops):
        status, loc = fetch(url)
        loc = loc if (loc and 300 <= status < 400) else None
        if not loc:
            raise _bad_link(
                "%s answered %s with no #g=/#j=/#a= fragment and no redirect — "
                "open it in a browser and share the long nanoodle.com URL instead"
                % (url, status))
        url = urljoin(url, loc)
        hop_frag = share_fragment_of(url)
        if hop_frag:
            result = decode_share_fragment(hop_frag, salvage=salvage)
            result["url"] = url
            return result
    raise _bad_link("gave up after %d redirects without finding a share fragment" % max_hops)
