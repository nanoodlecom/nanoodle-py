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


class HttpBodyReadError(NanoodleError):
    """The response headers arrived, but its body could not be read."""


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
        raise NanoodleError("could not reach %s (%s)" % (url.split("?")[0], e.reason))
    except OSError as e:
        raise NanoodleError("could not reach %s (%s)" % (url.split("?")[0], e))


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
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _stream_body(resp, out):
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
    expected = _content_length(resp)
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
    if sleep is None:
        sleep = time.sleep
    dest_dir = os.path.dirname(os.path.abspath(path))
    fd, tmp_path = tempfile.mkstemp(dir=dest_dir, prefix=".nanoodle-dl-",
                                    suffix=".part")
    os.close(fd)
    received = 0          # bytes banked in tmp_path
    expected_total = None  # full body size, once any response declares it
    ctype = ""
    last_error = None
    stalled = 0
    try:
        for attempt in range(1, attempts + 1):
            before = received
            gained = False
            try:
                req = urllib.request.Request(url, method="GET")
                for k, v in (headers or {}).items():
                    req.add_header(k, v)
                if received:
                    req.add_header("Range", "bytes=%d-" % received)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    if not ctype:
                        ctype = resp.headers.get("Content-Type") or ""
                    base = received
                    mode = "ab"
                    if received and resp.status == 206:
                        m = _CONTENT_RANGE_RE.match(
                            resp.headers.get("Content-Range") or "")
                        if m is None or int(m.group(1)) != received:
                            # A slice we cannot place: unusable body.
                            last_error = HttpBodyReadError(
                                "could not read HTTP response body "
                                "(bad Content-Range)")
                            base = None
                        elif m.group(3) != "*":
                            expected_total = int(m.group(3))
                    elif received:
                        # Range ignored (or a redirect lost it): this body
                        # restarts the file — take it from byte zero.
                        base = 0
                        mode = "wb"
                        expected_total = _content_length(resp)
                    else:
                        expected_total = _content_length(resp)
                    if base is not None:
                        with open(tmp_path, mode) as out:
                            written, err = _stream_body(resp, out)
                        received = base + written
                        gained = received > before
                        if err is None and (expected_total is None
                                            or received >= expected_total):
                            os.replace(tmp_path, path)
                            tmp_path = None
                            return ctype
                        last_error = err or HttpBodyReadError(
                            "could not read HTTP response body")
            except urllib.error.HTTPError as e:
                status = e.code
                e.close()
                # Same wording as the engine's fetch_media error here.
                err = NanoodleError("could not download media (%d)" % status)
                if status in _DOWNLOAD_RETRY_STATUSES or status >= 500:
                    last_error = err
                else:
                    raise err
            except (urllib.error.URLError, OSError) as e:
                reason = getattr(e, "reason", e)
                last_error = NanoodleError("could not reach %s (%s)"
                                           % (url.split("?")[0], reason))
            if gained:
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
