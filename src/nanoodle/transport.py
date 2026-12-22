"""HTTP transport: a tiny injectable urllib wrapper + multipart encoder.

The transport is a callable:
    http(method, url, headers=None, body=None, timeout=None) -> HttpResponse
Non-2xx responses are RETURNED (status + body), never raised — the engine owns
error mapping. Only genuine connection failures raise NanoodleError.
"""

import os
import re
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from http.client import IncompleteRead

from .errors import NanoodleError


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


def _read_response(resp, max_bytes):
    headers = dict((resp.headers or {}).items())
    try:
        data = resp.read() if max_bytes is None else resp.read(max_bytes + 1)
    except (IncompleteRead, OSError):
        # A failed read can still carry the provider's charge in the headers.
        # Do not pass incomplete content off as a usable JSON or media body.
        return HttpResponse(resp.code, headers, None, body_error=HttpBodyReadError(
            "could not read HTTP response body"))
    return HttpResponse(resp.code, headers, data)


def default_http(method, url, headers=None, body=None, timeout=None,
                 follow_redirects=True, max_bytes=None):
    if isinstance(body, str):
        body = body.encode("utf-8")
    req = urllib.request.Request(url, data=body, method=method)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        open_url = (urllib.request.urlopen if follow_redirects else
                    urllib.request.build_opener(_NoRedirect()).open)
        with open_url(req, timeout=timeout) as resp:
            return _read_response(resp, max_bytes)
    except urllib.error.HTTPError as e:
        with e:
            return _read_response(e, max_bytes)
    except urllib.error.URLError as e:
        # never echo headers/keys — the reason string is connection-level only
        raise RequestNotSent("could not reach %s (%s)" % (url.split("?")[0], e.reason))
    except OSError as e:
        # Sent, but the answer did not arrive: the server may have done the work.
        raise NanoodleError("could not reach %s (%s)" % (url.split("?")[0], e), code="network")


_DOWNLOAD_CHUNK = 256 * 1024
# Resume attempts are cheap progress, not restarts: the cap bounds the
# request count, and the stall guard in download_to_file stops a download
# that stops gaining bytes long before the cap matters.
_DOWNLOAD_ATTEMPTS = 30
_DOWNLOAD_STALL_LIMIT = 3
# HTTP statuses worth another attempt; any other non-2xx is final.
_DOWNLOAD_RETRY_STATUSES = frozenset((408, 409, 425, 429))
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
                if status in _DOWNLOAD_RETRY_STATUSES or status >= 500:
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
    return api_key if api_key is not None else os.environ.get("NANOGPT_API_KEY")
