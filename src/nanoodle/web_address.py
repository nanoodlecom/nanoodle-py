"""An http(s) address as a browser reads it (the WHATWG URL standard), and whether only the reader's own computer
or network knows its host.

Whoever checks a host has to ask for the ``href`` found here. Another reader can find another host in the same
text: 0x7f.1 and a full-width 127.0.0.1 are both this computer.
"""

import ipaddress
import re
import unicodedata
from typing import NamedTuple, Optional
from urllib.parse import unquote_to_bytes

from .unset import well_formed

_DEFAULT_PORTS = {"http": 80, "https": 443}
# What each part of an address escapes, besides control characters, spaces and everything past ASCII.
_QUERY = "\"#<>'"
_PATH = "\"#<>?^`{}"
_LOGIN = _PATH + "/:;=@[\\]|"
_FRAGMENT = "\"<>`"
_NOT_IN_A_HOST = re.compile(r"[\x00-\x20\x7f#/:<>?@\[\\\]^|%]")
# Characters that are left out of a host name: soft hyphens, variation selectors and the like.
_IGNORED = re.compile("[\u00ad\u034f\u180b-\u180d\u180f\u200b\u2060\u2064\ufe00-\ufe0f\ufeff\U000e0100-\U000e01ef]")

# IPv4 networks whose addresses mean something else on every computer or network.
_OWN_V4 = re.compile(r"(?:0|10|127|169\.254|192\.168|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))\.")
_OWN_V6 = re.compile(r"\[(?:::|f[cd]|fe[89ab])")
_OWN_NAMES = re.compile(r"\.(?:localhost|local|internal|lan|home|corp|home\.arpa)\Z")


class WebAddress(NamedTuple):
    href: str
    scheme: str
    host: str       # without the port; an IPv6 address has its brackets


def is_own_host(host):
    """Does only the reader's own computer or network know this host? ``host`` as WebAddress spells it."""
    host = host.removesuffix(".")
    if host.startswith("["):
        return _OWN_V6.match(host) is not None
    if re.fullmatch(r"[\d.]+", host):
        return _OWN_V4.match(host) is not None
    return "." not in host or _OWN_NAMES.search(host) is not None


def web_address(text, base: Optional[WebAddress] = None):
    """``text`` as a WebAddress, or None when it is no http(s) address. ``base``: where a relative one starts."""
    text = re.sub("[\t\n\r]", "", well_formed(text).strip("".join(map(chr, range(0x21)))))
    found = re.match(r"([a-z][a-z0-9+.-]*):", text, re.I)
    scheme = found and found[1].lower()
    rest = text[found.end():] if found else text
    if base and scheme in (None, base.scheme):
        if not re.match(r"[/\\]{2}", rest):
            origin, path, query = re.match(r"(\w+://[^/]*)([^?#]*)(\?[^#]*)?", base.href).groups("")
            if rest[:1] not in ("/", "\\"):
                path = path if rest[:1] in ("", "?", "#") else path[:path.rfind("/") + 1]
                rest = path + (query if rest[:1] in ("", "#") else "") + rest
            rest = origin.partition(":")[2] + rest
        scheme = base.scheme
    if scheme not in _DEFAULT_PORTS:
        return None
    login_and_host, path, query, fragment = re.fullmatch(
        r"([^/\\?#]*)([^?#]*)(\?[^#]*)?(#.*)?", rest.lstrip("/\\"), re.S).groups("")
    login, _at, host_and_port = login_and_host.rpartition("@")
    found = re.fullmatch(r"(\[[^\]]*\]|[^:]*)(?::0*([0-9]{0,5}))?", host_and_port)
    host, port = found and _host(found[1]), int(found and found[2] or _DEFAULT_PORTS[scheme])
    if not host or port > 65535:
        return None
    port = "" if port == _DEFAULT_PORTS[scheme] else ":%d" % port
    name, _colon, password = login.partition(":")
    login = _escaped(name, _LOGIN) + (":" + _escaped(password, _LOGIN) if password else "")
    return WebAddress("%s://%s%s%s%s%s%s" % (
        scheme, login and login + "@", host, port, _tidy_path(path), query and "?" + _escaped(query[1:], _QUERY),
        fragment and "#" + _escaped(fragment[1:], _FRAGMENT)), scheme, host)


def _escaped(text, characters):
    return re.sub("[^\x21-\x7e]|[%s]" % re.escape(characters),
                  lambda found: "".join("%%%02X" % byte for byte in found[0].encode()), text)


def _tidy_path(path):
    """The path without its . and .. parts, always with a slash in front."""
    parts, kept = re.split(r"[/\\]", path)[1:] or [""], []
    for i, part in enumerate(parts):
        plain = re.sub("%2e", ".", part, flags=re.I)
        if plain == "..":
            del kept[-1:]
        if plain not in (".", ".."):
            kept.append(_escaped(part, _PATH))
        elif i == len(parts) - 1:
            kept.append("")
    return "/" + "/".join(kept)


def _host(text):
    """A host in its one spelling, None when it is none."""
    if text.startswith("["):
        try:
            return "[%s]" % _shortest_v6(ipaddress.IPv6Address(text[1:-1])) if "%" not in text else None
        except ValueError:
            return None
    name = unquote_to_bytes(text).decode("utf-8", "replace")
    host = _ascii_name(name)
    if not host or "\ufffd" in name or _NOT_IN_A_HOST.search(host):
        return None
    parts = host.removesuffix(".").split(".")
    if re.fullmatch(r"[0-9]+|0x[0-9a-f]*", parts[-1]):
        return _v4(parts)
    return host


def _ascii_name(name):
    if not name.isascii():
        name = _IGNORED.sub("", unicodedata.normalize("NFKC", name)).replace("\u3002", ".")
        name = unicodedata.normalize("NFKC", "".join(letter.lower() for letter in name))
    labels = []
    for label in name.lower().split("."):
        if not label.isascii():
            label = "xn--" + label.encode("punycode").decode("ascii")
        labels.append(label)
    return ".".join(labels)


def _v4(parts):
    """An IPv4 address of one to four numbers, decimal, octal (017) or hexadecimal (0xf)."""
    numbers = []
    for part in parts:
        found = re.fullmatch(r"0x([0-9a-f]*)|0([0-7]+)|(0|[1-9][0-9]*)", part)
        if not found:
            return None
        numbers.append(int(found[1] or "0", 16) if found[1] is not None else int(found[2], 8) if found[2] else int(found[3]))
    *first, last = numbers
    if len(numbers) > 4 or any(number > 255 for number in first) or last >= 256 ** (5 - len(numbers)):
        return None
    value = last + sum(number << 8 * (3 - i) for i, number in enumerate(first))
    return str(ipaddress.IPv4Address(value))


def _shortest_v6(address):
    """Its longest run of two or more zeros, the first of several, becomes "::". No part is written as IPv4."""
    parts = ["%x" % (int(address) >> shift & 0xffff) for shift in range(112, -1, -16)]
    runs = [(len(run[0].split(":")), -run.start(), run) for run in re.finditer(r"\b0(?::0)+\b", ":".join(parts))]
    if not runs:
        return ":".join(parts)
    run = max(runs)[2]
    return "%s::%s" % (run.string[:run.start()].rstrip(":"), run.string[run.end():].lstrip(":"))
