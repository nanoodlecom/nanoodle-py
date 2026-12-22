"""HTTP transport: a small injectable client, redirect rules and a multipart encoder.

The transport is a callable:
    http(method, url, headers=None, body=None, timeout=None) -> HttpResponse
Non-2xx responses, redirects included, are RETURNED (status + body), never
raised — the engine owns error mapping and ``send`` owns redirects. Only genuine
connection failures raise NanoodleError. ``timeout`` limits each wait on the
network, in seconds.
"""

import os
import re
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from http.client import HTTPException, IncompleteRead
from urllib.parse import quote, urljoin, urlsplit

from . import http_pool
from .errors import NanoodleError
from .http_pool import origin_of
from .unset import js_trim

# Characters left as they are in a URL; the rest (spaces, accents) is escaped,
# as a browser does. "%" is among them, so an escaped URL does not change.
_URL_SAFE = "%:/?#[]@!$&'()*+,;=-._~|"


class RequestNotSent(NanoodleError):
    """The request never reached the server whole (no route, refused, broken off while
    sending), so nothing can have been billed for it."""

    code = "network"


class HttpBodyReadError(NanoodleError):
    """The response headers arrived, but its body could not be read."""

    code = "network"


class HttpResponse(object):
    __slots__ = ("_body", "_body_error", "headers", "status")

    def __init__(self, status, headers, body, *, body_error=None):
        self.status = status
        self.headers = {str(k).lower(): v for k, v in (headers or {}).items()}
        self._body = body if body is not None else b""
        self._body_error = body_error

    @property
    def body(self):
        if self._body_error is not None:
            raise self._body_error
        return self._body

    @property
    def complete(self):
        return self._body_error is None

    def header(self, name):
        return self.headers.get(str(name).lower())

    def text(self):
        try:
            return self.body.decode("utf-8")
        except UnicodeDecodeError:
            return self.body.decode("utf-8", "replace")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _read_response(resp):
    status, headers = resp.status, dict((resp.headers or {}).items())
    try:
        return HttpResponse(status, headers, resp.read())
    except (HTTPException, OSError):
        # A failed read can still carry the provider's charge in the headers.
        # Do not pass incomplete content off as a usable JSON or media body.
        return HttpResponse(status, headers, None, body_error=HttpBodyReadError(
            "could not read HTTP response body"))


def shown_url(url):
    """A URL for an error message: without its query, which can hold a signature."""
    return re.split(r"[?#]", str(url), maxsplit=1)[0]


def shown_host(url):
    parts = urlsplit(url)
    host = parts.netloc.rpartition("@")[2]
    return "%s://%s" % (parts.scheme, host) if host else "an address that is not http(s)"


def _not_sent(url, reason):
    return RequestNotSent("could not reach %s (%s)" % (shown_url(url), reason))


def _no_answer(url, error, timeout):
    """The request left, its answer did not come: the server may have done the work."""
    if isinstance(error, TimeoutError):
        return NanoodleError("no answer from %s within %g s" % (shown_url(url), timeout), code="timeout")
    return NanoodleError("could not reach %s (%s)" % (shown_url(url), error or type(error).__name__), code="network")


def _through_proxy(method, url, headers, body, timeout):
    """One request through the proxy the environment names, on its own connection."""
    opener = urllib.request.build_opener(_NoRedirect(), urllib.request.HTTPSHandler(context=http_pool.tls_context()))
    try:
        with opener.open(urllib.request.Request(url, data=body, method=method, headers=headers),
                         timeout=timeout) as resp:
            return _read_response(resp)
    except urllib.error.HTTPError as e:
        with e:
            return _read_response(e)
    except urllib.error.URLError as e:
        raise _not_sent(url, e.reason) from None
    except (HTTPException, OSError) as e:
        raise _no_answer(url, e, timeout) from None


def default_http(method, url, headers=None, body=None, timeout=None):
    """Send one request and return its answer, a redirect included: whoever sends
    credentials decides where they may go (see ``send``)."""
    if isinstance(body, str):
        body = body.encode("utf-8")
    origin = origin_of(url)
    if origin is None:
        raise RequestNotSent("%s is not an http(s) address" % shown_url(url))
    url = quote(url, safe=_URL_SAFE)
    headers = dict(headers or {})
    if http_pool.uses_proxy(url):
        return _through_proxy(method, url, headers, body, timeout)
    parts = urlsplit(url)
    target = (parts.path or "/") + ("?" + parts.query if parts.query else "")
    conn = http_pool.POOL.take(origin, http_pool.IDLE_GET_S if method == "GET" else http_pool.IDLE_POST_S)
    while True:
        reused = conn is not None
        sent = False
        try:
            conn = conn or http_pool.connect(origin, timeout)
            conn.sock.settimeout(timeout)
            conn.request(method, target, body=body, headers=headers)
            sent = True
            resp = conn.getresponse()
            break
        except (HTTPException, OSError) as e:
            if conn is not None:
                conn.close()
            if reused and method == "GET" and not isinstance(e, TimeoutError):
                conn = None     # the server closed it meanwhile; only a GET may go out again
                continue
            raise (_no_answer(url, e, timeout) if sent else _not_sent(url, e)) from None
        except ValueError:
            if conn is None:
                raise _not_sent(url, "the host name is not valid") from None
            conn.close()
            # The exception quotes the header, and the header can be the key.
            raise RequestNotSent("the request has a header HTTP does not allow — check the API key") from None
    result = _read_response(resp)
    # Only a connection whose answer was read to its end can carry another request.
    if resp.isclosed() and not resp.will_close and result.complete:
        http_pool.POOL.put(origin, conn)
    else:
        conn.close()
    return result


MAX_REQUESTS = 5    # the first one and four redirects


def redirect_target(resp, url):
    """Where a 3xx answer points, as an absolute URL; None when it is no redirect."""
    location = resp.header("location") if 300 <= resp.status < 400 else None
    return urljoin(url, location.strip()) if location else None


def same_origin(a, b):
    a = origin_of(a)
    return a is not None and a == origin_of(b)


def send(http, method, url, headers=None, body=None, timeout=None, *, may_follow):
    """Send a request and follow the redirects ``may_follow(status, from_url, to_url)`` allows.

    Everything this library sends goes through here, because a redirect carries
    the headers and the body along. A refused hop raises code "redirect" and
    nothing is sent to the new address.
    """
    for _ in range(MAX_REQUESTS):
        opts = {} if body is None else {"body": body}
        resp = http(method, url, headers=headers, timeout=timeout, **opts)
        target = redirect_target(resp, url)
        if target is None:
            return resp
        if not may_follow(resp.status, url, target):
            raise NanoodleError("%s redirects to %s, which was not followed" % (shown_url(url), shown_host(target)),
                                code="redirect", status=resp.status)
        if method != "GET" and resp.status not in (307, 308):
            method, body = "GET", None      # as every HTTP client does for 301, 302 and 303
        url = target
    raise NanoodleError("%s redirects too many times" % shown_url(url), code="redirect")


def within_origin(_status, url, target):
    """Requests that carry the key: only hops on the same host."""
    return same_origin(url, target)


def to_any_host(_status, _url, target):
    """Requests without credentials: any http(s) address."""
    return origin_of(target) is not None


# Statuses worth asking again for something that is only read.
RETRY_STATUSES = frozenset((408, 409, 425, 429))


def may_pass(status):
    return status in RETRY_STATUSES or status >= 500


_DOWNLOAD_CHUNK = 256 * 1024
# Resume attempts are cheap progress, not restarts: the cap bounds the
# request count, and the stall guard in download_to_file stops a download
# that stops gaining bytes long before the cap matters.
_DOWNLOAD_ATTEMPTS = 30
_DOWNLOAD_STALL_LIMIT = 3
_CONTENT_RANGE_RE = re.compile(r"bytes (\d+)-(\d+)/(\d+|\*)")


def _content_length(resp):
    raw = resp.getheader("Content-Length")
    if raw is None:
        return None
    if not re.fullmatch(r"[0-9]+", raw.strip()):
        raise HttpBodyReadError("could not read HTTP response body (bad Content-Length)")
    return int(raw)


def _resume_span(resp, received, expected_total, validator):
    """Validate a 206 before appending, even if the edge omitted a length."""
    match = _CONTENT_RANGE_RE.fullmatch(resp.getheader("Content-Range") or "")
    if not received or not match:
        raise HttpBodyReadError("could not read HTTP response body (bad Content-Range)")
    start, end = int(match[1]), int(match[2])
    total = expected_total if match[3] == "*" else int(match[3])
    size = end - start + 1
    if (start != received or size <= 0 or total is None or end >= total
            or (expected_total is not None and total != expected_total)
            or _content_length(resp) not in (None, size)):
        raise HttpBodyReadError("could not read HTTP response body (inconsistent Content-Range)")
    if validator and resp.getheader(validator[0]) not in (None, validator[1]):
        raise HttpBodyReadError("could not resume download (media changed)")
    return size, total


def _stream_body(resp, out, expected):
    """Copy a response body to the file object `out` in chunks.

    Returns (bytes_written, error): error is None when the body arrived
    whole, otherwise an HttpBodyReadError — with every byte that DID arrive
    already written to `out`, so a resuming caller can bank them.
    http.client's read(amt) does NOT raise when a length-delimited stream
    ends early — it returns what arrived, then b"" at EOF — so
    completeness is verified against Content-Length explicitly. A chunked
    stream that ends early raises IncompleteRead from read(); its partial
    payload is banked before returning.
    """
    total = 0
    while True:
        try:
            chunk = resp.read(_DOWNLOAD_CHUNK)
        except (IncompleteRead, OSError) as e:
            if isinstance(e, IncompleteRead):
                part = e.partial or b""
                if part:
                    out.write(part)
                    total += len(part)
            err = HttpBodyReadError("could not read HTTP response body")
            err.__cause__ = e   # returned, not raised: chain the cause by hand
            return total, err
        if not chunk:
            break
        if expected is not None and total + len(chunk) > expected:
            raise HttpBodyReadError("could not read HTTP response body (excess data)")
        out.write(chunk)
        total += len(chunk)
    if expected is not None and total != expected:
        return total, HttpBodyReadError(
            "could not read HTTP response body (%d of %d bytes)"
            % (total, expected))
    return total, None


def download_to_file(url, path, headers=None, timeout=None,
                     attempts=_DOWNLOAD_ATTEMPTS, backoff=0.25, sleep=None):
    """Stream `url` to `path` in chunks, resuming after transient failures.

    A completed, paid generation must never lose its output to a flaky CDN
    read. Some edges cut long urllib responses mid-body at random points
    (the 2026-12-10 VibeMV output died exactly this way, repeatedly), so a
    from-scratch retry can fail forever on a large file: retries here send
    `Range: bytes=<received>-` and APPEND to the same temp file, banking
    every byte each attempt manages to deliver. The download gives up only
    after `attempts` requests or _DOWNLOAD_STALL_LIMIT consecutive attempts
    that gained no bytes, and then raises the real error — HttpBodyReadError
    for a body that failed mid-stream, NanoodleError otherwise. The temp
    file lives in the destination directory and is renamed over `path`
    only once complete: a failed download leaves NO file at `path`, never
    a partial one. Returns the response Content-Type ("" if absent).
    Error text never carries the URL's query string (it may hold tokens).
    """
    if attempts < 1:
        raise ValueError("attempts must be positive")
    if sleep is None:
        sleep = time.sleep
    if origin_of(url) is None:      # urllib would open a file: address
        raise NanoodleError("%s is not an http(s) address" % shown_url(url), code="download")
    dest_dir = os.path.dirname(os.path.abspath(path))
    fd, tmp_path = tempfile.mkstemp(dir=dest_dir, prefix=".nanoodle-dl-",
                                    suffix=".part")
    os.close(fd)
    received = 0          # bytes banked in tmp_path
    expected_total = None  # full body size, once any response declares it
    ctype = ""
    validator = None
    last_error = None
    stalled = 0
    try:
        for attempt in range(1, attempts + 1):
            before = received
            req = urllib.request.Request(url, method="GET", headers=headers or {})
            if received:
                req.add_header("Range", "bytes=%d-" % received)
                if validator:
                    req.add_header("If-Range", validator[1])
            try:
                response = urllib.request.urlopen(req, timeout=timeout)
            except urllib.error.HTTPError as e:
                status = e.code
                e.close()
                # Same wording as the engine's fetch_media error here.
                err = NanoodleError("could not download media (%d)" % status, code="download", status=status)
                if may_pass(status):
                    last_error = err
                else:
                    raise err
            except (urllib.error.URLError, OSError) as e:
                reason = getattr(e, "reason", e)
                last_error = NanoodleError("could not reach %s (%s)"
                                           % (url.split("?")[0], reason), code="download")
            else:
                # Keep disk errors outside the network retry handler.
                with response as resp:
                    if resp.status == 206:
                        span, expected_total = _resume_span(
                            resp, received, expected_total, validator)
                    elif resp.status == 200:
                        # A server ignoring Range or replacing a changed
                        # object sends a fresh full representation.
                        received = 0
                        span = expected_total = _content_length(resp)
                        ctype = resp.getheader("Content-Type") or ""
                        etag = resp.getheader("ETag")
                        modified = resp.getheader("Last-Modified")
                        validator = None
                        if etag and etag.startswith('"'):
                            validator = ("ETag", etag)
                        elif modified:
                            validator = ("Last-Modified", modified)
                    else:
                        raise NanoodleError("could not download media (%s)" % resp.status, code="download",
                                            status=resp.status)
                    with open(tmp_path, "ab" if received else "wb") as out:
                        written, err = _stream_body(resp, out, span)
                    received += written
                    if err is None and (expected_total is None or received == expected_total):
                        os.replace(tmp_path, path)
                        tmp_path = None
                        return ctype
                    last_error = err or HttpBodyReadError("could not read HTTP response body")
            if received > before:
                stalled = 0
            else:
                stalled += 1
                if stalled >= _DOWNLOAD_STALL_LIMIT:
                    break
            if attempt < attempts:
                sleep(backoff * min(attempt, 4))
        raise last_error
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def encode_multipart(fields, file_field, filename, file_bytes, file_mime):
    """Build a multipart/form-data body. Returns (content_type, body_bytes).

    ``fields`` are plain text form fields; the file part is named ``file_field``
    (the NanoGPT transcription endpoint REQUIRES the name "file")."""
    boundary = "----nanoodle" + uuid.uuid4().hex
    lines = []
    for name, value in fields.items():
        lines.append(b"--" + boundary.encode("ascii"))
        lines.append(('Content-Disposition: form-data; name="%s"' % name).encode("utf-8"))
        lines.append(b"")
        lines.append(str(value).encode("utf-8"))
    lines.append(b"--" + boundary.encode("ascii"))
    lines.append(('Content-Disposition: form-data; name="%s"; filename="%s"'
                  % (file_field, filename)).encode("utf-8"))
    lines.append(("Content-Type: %s" % (file_mime or "application/octet-stream")).encode("utf-8"))
    lines.append(b"")
    lines.append(file_bytes)
    lines.append(b"--" + boundary.encode("ascii") + b"--")
    lines.append(b"")
    body = b"\r\n".join(lines)
    return "multipart/form-data; boundary=%s" % boundary, body


def resolve_api_key(api_key):
    """The caller's key, else the environment's, without the spaces around it. "" is no key."""
    key = api_key if api_key is not None else os.environ.get("NANOGPT_API_KEY")
    return js_trim(key) if isinstance(key, str) else key
