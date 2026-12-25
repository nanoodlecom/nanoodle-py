"""🔌 Custom endpoint — POST a NanoGPT-shaped body to a URL the graph owns.

Twin of the editor/play endpoint block. The request goes straight to that URL.
It never uses the NanoGPT API key, never adds x-api-key, and never settles x402.
Custom auth is only ``fields.auth``.

http is allowed for localhost, 127.0.0.1, ::1, RFC1918, link-local, and
``.local``. Everything else must be https. Credentials in the URL are refused;
they belong in the Authorization field.
"""

import ipaddress
import json
import re
from urllib.parse import quote, unquote, urljoin

from .errors import NanoodleError
from .fields import indented_json, is_blank
from .media import MediaRef, b64_image_mime, is_data_url, is_page_type, make_data_url, media_type, sniff_mime
from .steps import as_dict, first_text
from .transport import origin_of, same_origin
from .unset import js_string

ENDPOINT_DEF_URL = "http://127.0.0.1:8787/v1/chat/completions"
ENDPOINT_MODES = ("chat", "image", "video", "audio", "json")
_URL_SAFE = "%/?[]@!$&'()*+,;=:-._~|"
_ENDPOINT_MEDIA_PORTS = ("image", "video", "audio")


def endpoint_mode(node):
    """The mode of the authored route ("image", or "image:/v1/x"); a wire can still change it."""
    return endpoint_resolve_target(node, None)["mode"]


def endpoint_out_port(node, *, emitted=None):
    mode = endpoint_mode(node)
    port = mode if mode in _ENDPOINT_MEDIA_PORTS else "text"
    if emitted is not None and port not in emitted:
        # The response parser emits the primary port for the resolved route.
        # A wired mode or URL prefix can select a different port at run time.
        port = next((p for p in ("text", *_ENDPOINT_MEDIA_PORTS) if p in emitted), port)
    return port, port


_LAN = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16")))
_NOT_ALLOWED = "that URL isn’t allowed — "


def _ipv4(host):
    """An IPv4 address in any spelling a browser takes (127.1, 0x7f.0.0.1, 010.0.0.1 is octal),
    or None when the host is a name. Raises ValueError for a number that is no address."""
    parts = host.removesuffix(".").split(".")
    if not re.fullmatch(r"[0-9]+|0x[0-9a-f]*", parts[-1]):
        return None
    numbers = []
    for part in parts:
        digits = re.fullmatch(r"0x([0-9a-f]*)|(0[0-7]*)|([1-9][0-9]*)", part)
        if digits is None:
            raise ValueError(host)
        base = 16 if digits[1] is not None else 8 if digits[2] else 10
        numbers.append(int(digits[1] or digits[2] or digits[3] or "0", base))
    if len(numbers) > 4 or any(n > 255 for n in numbers[:-1]) or numbers[-1] >= 256 ** (5 - len(numbers)):
        raise ValueError(host)
    return ipaddress.IPv4Address(sum(n << (8 * (3 - i)) for i, n in enumerate(numbers[:-1])) + numbers[-1])


def _host(text):
    """The host as a browser would call it, so that what is checked is what is asked."""
    if text.startswith("["):
        return "[%s]" % ipaddress.IPv6Address(text.removeprefix("[").removesuffix("]")).compressed
    host = unquote(text, errors="strict").lower()
    if not host or re.search(r"[\x00-\x20\x7f#%/:<>?@\[\\\]^|]", host):
        raise ValueError(text)
    return str(_ipv4(host) or host)


def _is_local(host):
    """Is this host, spelled as _host does, this computer or on its own network?"""
    if host in ("localhost", "127.0.0.1", "[::1]") or host.endswith(".local"):
        return True
    return re.fullmatch(r"[0-9.]+", host) is not None and any(ipaddress.IPv4Address(host) in lan for lan in _LAN)


def _address(url):
    """(scheme, login, host, port, the path and what follows it) of an http(s) address, taken apart as a
    browser does. Raises ValueError for anything else."""
    text = re.sub(r"[\t\r\n]", "", str(url or "")).strip()
    m = re.fullmatch(r"(https?):[/\\]*([^/\\?#]*)([^?#]*)(.*)", text, re.I | re.S)
    if m is None:
        raise ValueError(url)
    login, _, server = m[2].rpartition("@")
    found = re.fullmatch(r"(\[[^\]]*\]|[^:]*)(?::([0-9]*))?", server)
    if found is None or (found[2] and int(found[2]) > 65535):
        raise ValueError(url)
    return m[1].lower(), login, found[1], found[2], (m[3].replace("\\", "/") or "/") + m[4]


def is_local_link(url):
    """Does the link lead to this computer or its own network? Nobody outside can open it."""
    try:
        return not is_data_url(url) and _is_local(_host(_address(url)[2]))
    except ValueError:
        return False


def endpoint_url(url):
    """The address to ask, spelled out as a browser would. Refuses one the graph must not use.

    Checking one reading of a URL and connecting by another would let an odd
    spelling reach a host the rules forbid.
    """
    if not str(url or "").strip():
        raise NanoodleError("URL required — set the custom endpoint URL", code="invalid-setting")
    allowed = "use http://localhost, 127.0.0.1, a LAN host, or https"
    try:
        scheme, login, host, port, rest = _address(url)
        if login.strip(":"):
            allowed = "don’t put credentials in the URL; use the Authorization field"
            raise ValueError(url)
        host = _host(host)
        if scheme == "http" and not _is_local(host):
            allowed = ("http is only for localhost, 127.0.0.1, or a LAN host; "
                       "use https for a public host")
            raise ValueError(url)
    except ValueError:
        raise NanoodleError(_NOT_ALLOWED + allowed, code="invalid-setting") from None
    return "%s://%s%s%s" % (scheme, host, ":" + port if port else "", quote(rest, safe=_URL_SAFE + "#"))


def endpoint_url_ok(url):
    """True, or an error string. Mirrors play.html endpointUrlOk."""
    try:
        return bool(endpoint_url(url))
    except NanoodleError as error:
        return str(error)


def endpoint_headers(auth):
    headers = {"Content-Type": "application/json"}
    a = str(auth or "").strip()
    if a:
        headers["Authorization"] = a if re.search(r"\s", a) else "Bearer " + a
    return headers


def _prompt(node, inp):
    inp = inp or {}
    fields = getattr(node, "fields", None) or {}
    if inp.get("prompt") is not None:
        v = inp.get("prompt")
    elif inp.get("text") is not None:
        v = inp.get("text")
    else:
        v = fields.get("prompt")
    return str("" if v is None else v).strip()


def _is_path(s):
    raw = str("" if s is None else s).strip()
    if not raw or not raw.startswith("/") or len(raw) < 2:
        return False
    if re.search(r"[\s\u00b7|\u2022]", raw):
        return False
    if re.match(r"^[a-z][a-z0-9+.-]*://", raw, re.I):
        return False
    return True


def _join_path(base, path):
    """A wired path on the authored host, as a browser reads it: dots are resolved, "#" is no
    fragment. One slash starts it: after two, a browser would read another host."""
    path = "/" + str(path or "").strip().lstrip("/")
    return urljoin(str(base or "").strip(), quote(path, safe=_URL_SAFE))


def _parse_route(s):
    raw = str("" if s is None else s).strip()
    out = {}
    if not raw:
        return out
    low = raw.lower()
    if low in ENDPOINT_MODES:
        out["mode"] = low
        return out
    mode, rest = "", raw
    for prefix in ENDPOINT_MODES:
        if not low.startswith(prefix):
            continue
        after = raw[len(prefix):]
        ch = after[:1]
        if ch in ("\u00b7", "|", ":", "\u2022", "-") or (ch and ch.isspace()):
            mode = prefix
            rest = re.sub(r"^[\s\u00b7|\u2022:\-]+", "", after)
            break
    rest = re.sub(r"\s+\([^)]*\)\s*$", "", str(rest or "")).strip()
    m = re.search(r"https?://[^\s)]+", rest, re.I)
    url = m.group(0).rstrip(".,;") if m else ""
    if mode:
        out["mode"] = mode
    if url:
        out["url"] = url
    elif _is_path(rest):
        out["path"] = rest
    elif not mode and _is_path(raw):
        out["path"] = raw
    return out


def endpoint_resolve_target(node, inp):
    """Authored URL stays put. A wired url/mode (often a Choice path) rides ``inp``; a blank one brings nothing."""
    inp = {port: value for port, value in (inp or {}).items() if not is_blank(value)}
    fields = getattr(node, "fields", None) or {}
    has_field = "url" in fields
    field_url = fields.get("url") if has_field else ENDPOINT_DEF_URL
    url_raw = inp.get("url", field_url)
    mode_raw = inp.get("mode", fields.get("mode"))
    parsed_url = _parse_route(url_raw)
    parsed_mode = _parse_route(mode_raw)
    parsed_field = _parse_route(field_url)
    path = parsed_url.get("path") or parsed_mode.get("path")
    if path and not parsed_url.get("url"):
        base = parsed_field.get("url") or str("" if field_url is None else field_url).strip()
        if base and not _is_path(base):
            try:
                parsed_url = {"mode": parsed_url.get("mode"), "url": _join_path(base, path)}
            except ValueError:
                pass
    url = parsed_url.get("url") or str("" if url_raw is None else url_raw).strip()
    if parsed_url.get("url") and parsed_url.get("mode"):
        mode = parsed_url["mode"]
    elif parsed_mode.get("url") and parsed_mode.get("mode"):
        url = parsed_mode["url"]
        mode = parsed_mode["mode"]
    else:
        mode = parsed_mode.get("mode") or parsed_url.get("mode") or fields.get("mode") or "chat"
    mode = str(mode).lower()
    if mode not in ENDPOINT_MODES:
        mode = "chat"
    return {"url": url, "mode": mode}


def _model(node):
    fields = getattr(node, "fields", None) or {}
    m = str(fields.get("model") or "").strip()
    return m or "local"


def _media(v):
    if v is None:
        return None
    url = getattr(v, "url", None)
    return url if isinstance(url, str) else v


def endpoint_request_body(mode, node, inp, audio_input):
    """``audio_input(sound)`` makes the chat part of a wired sound."""
    inp = inp or {}
    fields = getattr(node, "fields", None) or {}
    model = _model(node)
    if mode == "chat":
        prompt = _prompt(node, inp)
        messages = []
        sys = str(fields.get("system") or "").strip()
        if sys:
            messages.append({"role": "system", "content": sys})
        image = _media(inp.get("image"))
        imgs = image if isinstance(image, list) else ([image] if image else [])
        aud = audio_input(inp["audio"]) if inp.get("audio") else None
        if imgs or aud:
            parts = [{"type": "text", "text": prompt or ""}]
            for url in imgs:
                parts.append({"type": "image_url", "image_url": {"url": url}})
            if aud:
                parts.append(aud)
            messages.append({"role": "user", "content": parts})
        else:
            messages.append({"role": "user", "content": prompt})
        return {"model": model, "messages": messages, "temperature": 0.8}
    if mode == "image":
        body = {"model": model, "size": fields.get("size") or "1024x1024",
                "n": 1, "response_format": "b64_json"}
        ip = _prompt(node, inp)
        if ip:
            body["prompt"] = ip
        image = _media(inp.get("image"))
        if image:
            body["imageDataUrl"] = image
        return body
    if mode == "video":
        body = {"model": model, "prompt": _prompt(node, inp)}
        image = _media(inp.get("image"))
        if image:
            body["imageDataUrl"] = image
        video = _media(inp.get("video"))
        if video:
            if re.match(r"^https?:", str(video), re.I):
                body["videoUrl"] = video
            else:
                body["videoDataUrl"] = video
        return body
    if mode == "audio":
        body = {"model": model, "input": _prompt(node, inp)}
        audio = _media(inp.get("audio"))
        if audio:
            if re.match(r"^https?:", str(audio), re.I):
                body["audioUrl"] = audio
            else:
                body["audioDataUrl"] = audio
        return body
    body = {}
    if inp.get("text") not in (None, ""):
        body["text"] = inp.get("text")
    else:
        tp = _prompt(node, inp)
        if tp:
            body["text"] = tp
    for key in ("image", "video", "audio"):
        v = _media(inp.get(key))
        if v:
            body[key] = v
    return body


def _shape_hint(mode):
    return {
        "chat": "OpenAI chat JSON { choices:[{ message:{ content } }] }",
        "image": "{ data:[{ b64_json }] } or { data:[{ url }] }",
        "video": '{ "url" } or NanoGPT { output: { video: { url } } }',
        "audio": '{ "url" } or a binary audio body',
    }.get(mode, '{ "text" } or { "data": ... }')


def _api_message(body):
    try:
        j = json.loads(re.sub(r"^\d{3}:\s*", "", str(body or "")))
    except ValueError:
        return None
    j = as_dict(j)
    err = j.get("error")
    msg = first_text(err, as_dict(err).get("message"), j.get("message"), j.get("detail"), j.get("title"))
    msg = re.sub(r"\s+", " ", str(msg or "")).strip()
    return msg or None


def endpoint_http_error(status, body):
    extracted = _api_message(body)
    hint = ""
    if status == 404:
        hint = "check the custom endpoint URL"
    elif status in (401, 403):
        hint = "check the Authorization field"
    elif status == 405:
        hint = "this endpoint must accept POST"
    elif status == 413:
        hint = "payload too large; send a smaller body"
    elif status == 415:
        hint = "send JSON (Content-Type: application/json)"
    if extracted:
        return extracted + (" — " + hint if hint else "")
    raw = str(body or "")
    if re.search(r"<html|<body|<!doctype", raw, re.I):
        return "%s — the URL returned a web page, not JSON; check the custom endpoint URL" % status
    if hint:
        return "%s — %s" % (status, hint)
    if not re.sub(r"\s+", "", raw).strip():
        return "%s — the endpoint returned an error with no body; check the URL and mode" % status
    if re.match(r"^\s*[{\[]", raw):
        return "%s — the endpoint rejected the request (check URL, mode, and the posted JSON)" % status
    return "%s: %s" % (status, re.sub(r"\s+", " ", raw).strip()[:160])


def _not_json(mode, ct, raw):
    sample = re.sub(r"\s+", " ", str(raw or "")).strip()[:80]
    if re.search(r"<html|<body|<!doctype", raw or "", re.I) or re.search(r"text/html", ct or "", re.I):
        return ("the endpoint returned a web page, not JSON — check the URL (it must POST "
                + _shape_hint(mode) + ")")
    return "response is not JSON — return " + _shape_hint(mode) + ((" (got: " + sample + ")") if sample else "")


def _unusable(message):
    return NanoodleError(message, code="empty-result")


def _parse_chat(j, _media):
    choices = as_dict(j).get("choices")
    first = choices[0] if isinstance(choices, list) and choices else None
    txt = as_dict(as_dict(first).get("message")).get("content")
    if isinstance(txt, list):
        return {"text": "".join(first_text(as_dict(p).get("text")) or "" for p in txt)}
    if txt is None:
        raise _unusable("no text in response — return " + _shape_hint("chat"))
    return {"text": js_string(txt)}


def _parse_image(j, media):
    items = as_dict(j).get("data")
    urls = []
    for d in map(as_dict, items if isinstance(items, list) else ()):
        b64 = first_text(d.get("b64_json"))
        url = "data:%s;base64,%s" % (b64_image_mime(b64), b64) if b64 else first_text(d.get("url"))
        if url:
            urls.append(url)
    if not urls:
        raise _unusable("no image in response — return " + _shape_hint("image"))
    refs = [media(u) for u in urls]
    return {"image": refs[0], "images": refs}


def _parse_video(j, media):
    j = as_dict(j)
    data = as_dict(j.get("data"))
    out = as_dict(data.get("output") or j.get("output"))
    video = out.get("video")
    if isinstance(video, list) and video:
        video = video[0]
    url = first_text(j.get("url"), j.get("videoUrl"), as_dict(video).get("url"), out.get("url"), data.get("url"))
    if not url:
        raise _unusable('no video url in response — return { "url" } or NanoGPT { output: { video: { url } } }')
    return {"video": media(url)}


def _parse_audio_json(j, media):
    j = as_dict(j)
    data = as_dict(j.get("data"))
    url = first_text(j.get("url"), j.get("audioUrl"), data.get("url"), data.get("audioUrl"))
    if not url:
        raise _unusable('no audio url in response — return { "url" } or a binary audio body')
    return {"audio": media(url)}


def _looks_like_echo(j):
    if not isinstance(j, dict):
        return False
    h = j.get("headers")
    if not isinstance(h, dict):
        return False
    if "data" not in j and "json" not in j:
        return False
    return j.get("url") is not None or j.get("origin") is not None or j.get("method") is not None


def _json_mode_text(v):
    if isinstance(v, str):
        try:
            parsed = json.loads(v)
        except ValueError:
            return v
        return _json_mode_text(parsed) if isinstance(parsed, (dict, list)) else v
    if _looks_like_echo(v):
        return _json_mode_text(v["json"] if v.get("json") is not None else v.get("data"))
    if isinstance(v, dict) and v.get("text") is not None:
        v = v["text"]
    if isinstance(v, (dict, list)):
        return indented_json(v)
    return "" if v is None else js_string(v)


def _parse_json_mode(j, _media):
    if isinstance(j, dict) and (j.get("text") is not None or "data" in j or _looks_like_echo(j)):
        return {"text": _json_mode_text(j if j.get("text") is not None or _looks_like_echo(j) else j["data"])}
    raise _unusable('json mode expected { "text" } or { "data": ... } — not a chat/completions wrapper')


_PARSERS = {"chat": _parse_chat, "image": _parse_image, "video": _parse_video, "audio": _parse_audio_json,
            "json": _parse_json_mode}


def endpoint_parse_response(mode, resp, engine, address):
    """The step's output. ``address`` is the endpoint's own, which its relative links belong to."""
    def media(link):
        try:
            url = link if is_data_url(link) else urljoin(address, link.strip())
        except ValueError:
            url = None
        if url is None or (not is_data_url(url) and origin_of(url) is None):
            raise NanoodleError("the endpoint answered with a link that is not http(s)", code="download")
        return engine._media_ref(url)

    ct = resp.header("content-type") or ""
    mime = media_type(ct)
    if mode == "audio" and "json" not in ct.lower() and not is_page_type(mime):
        if not resp.body:
            raise _unusable("no audio in response — the endpoint returned no body")
        if mime is None:
            seen = sniff_mime(resp.body)
            mime = seen if seen.startswith("audio/") else "audio/mpeg"
        return {"audio": MediaRef(make_data_url(resp.body, mime), mime=mime, fetcher=engine.fetch_media)}
    raw = resp.text().removeprefix("\ufeff")
    if not raw.strip():
        raise _unusable("empty response — the endpoint returned no body; check the URL and mode")
    try:
        answer = json.loads(raw)
    except ValueError:
        raise _unusable(_not_json(mode, ct, raw)) from None
    return _PARSERS[mode](answer, media)


def endpoint_may_follow(status, url, target):
    """The graph's data and the Authorization field go to the address the user
    typed. A server may move the request within its own host and nowhere else."""
    return status in (307, 308) and same_origin(url, target)
