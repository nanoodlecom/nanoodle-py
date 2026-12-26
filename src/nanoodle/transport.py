"""HTTP transport: a small injectable client, redirect rules and a multipart encoder.

The transport is a callable:
    http(method, url, headers=None, body=None, timeout=None) -> HttpResponse
Non-2xx responses, redirects included, are RETURNED (status + body), never
raised — the engine owns error mapping and ``send`` owns redirects. Only genuine
connection failures raise NanoodleError. ``timeout`` is in seconds. The default
transport limits a whole exchange with it, except for the body of a GET, which
may be a long file: there it limits each wait.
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
from .unset import js_string, js_trim, well_formed
from .web_address import is_local_link, web_address

# Characters left as they are in a URL; the rest (spaces, accents) is escaped,
# as a browser does. "%" is among them, so an escaped URL does not change.
_URL_SAFE = "%:/?#[]@!$&'()*+,;=-._~|"


class RequestNotSent(NanoodleError):
    """No byte of the request left (no route, refused), so nothing can have been billed for it."""

    code = "network"


class HttpBodyReadError(NanoodleError):
    """The response headers arrived, but its body could not be read."""

    code = "network"


class HttpResponse(object):
    __slots__ = ("_body", "body_error", "headers", "redirects", "status")

    def __init__(self, status, headers, body, *, body_error=None):
        self.status = status
        self.headers = {str(k).lower(): v for k, v in (headers or {}).items()}
        self._body = body if body is not None else b""
        self.body_error = body_error
        self.redirects = ()     # the redirect answers that led here, the last one first

    @property
    def body(self):
        if self.body_error is not None:
            raise self.body_error
        return self._body

    @property
    def complete(self):
        return self.body_error is None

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


def _ran_out(error, timeout):
    """Whether our own limit ended the wait. The operating system reports a dead connection
    with the same class, but gives it a number."""
    return isinstance(error, TimeoutError) and error.errno is None and timeout is not None


def _read_in_pieces(resp, arrived):
    pieces = []
    while piece := resp.read1(65536):
        pieces.append(piece)
        arrived(piece)
    if resp.length:     # the server said that there is more
        raise IncompleteRead(b"".join(pieces), resp.length)
    return b"".join(pieces)


def _read_response(resp, url, timeout, answered, enough, arrived):
    status, headers = resp.status, dict((resp.headers or {}).items())
    if answered is not None:
        answered(HttpResponse(status, headers, None))
    try:
        if arrived and status < 300:
            return HttpResponse(status, headers, _read_in_pieces(resp, arrived))
        body = resp.read(enough)
        if enough and len(body) < enough and resp.length:   # read(n) does not say that the body broke off
            raise IncompleteRead(body, resp.length)
        return HttpResponse(status, headers, body)
    except (HTTPException, OSError) as error:
        # A failed read can still carry the provider's charge in the headers.
        # Do not pass incomplete content off as a usable JSON or media body.
        body_error = (HttpBodyReadError("no complete answer from %s within %g s" % (shown_url(url), timeout),
                                        code="timeout")
                      if _ran_out(error, timeout) else HttpBodyReadError("could not read HTTP response body"))
        return HttpResponse(status, headers, None, body_error=body_error)


def shown_url(url):
    """A URL for an error message: without its query, which can hold a signature."""
    return re.split(r"[?#]", str(url), maxsplit=1)[0]


def shown_host(url):
    try:
        parts = urlsplit(url)
    except ValueError:
        return "an address that cannot be read"
    host = parts.netloc.rpartition("@")[2]
    return "%s://%s" % (parts.scheme, host) if host else "an address that is not http(s)"


def _not_sent(url, reason, timeout=None):
    if _ran_out(reason, timeout) and timeout <= http_pool.CONNECT_TIMEOUT_S:
        return RequestNotSent("could not connect to %s within %g s — nothing was sent" % (shown_url(url), timeout),
                              code="timeout")
    return RequestNotSent("could not reach %s (%s)" % (shown_url(url), reason))


def _no_answer(url, error, timeout):
    """The request left, its answer did not come: the server may have done the work."""
    if _ran_out(error, timeout):
        return NanoodleError("no answer from %s within %g s" % (shown_url(url), timeout), code="timeout")
    return NanoodleError("could not reach %s (%s)" % (shown_url(url), error or type(error).__name__), code="network")


class _ProxyHandler(urllib.request.HTTPSHandler, urllib.request.HTTPHandler):
    """urllib's way through a proxy, on a connection that follows our limits."""

    def __init__(self, timeout, leaving):
        super().__init__(context=http_pool.tls_context())
        self.conn = None
        self._timeout = timeout
        self._leaving = leaving

    def _open(self, connection_class, req, **options):
        def connection(host, timeout, **options):
            self.conn = connection_class(host, timeout=http_pool.connect_limit(self._timeout), **options)
            self.conn.start(self._timeout, leaving=self._leaving)
            return self.conn
        return self.do_open(connection, req, **options)

    def http_open(self, req):
        return self._open(http_pool.HttpConnection, req)

    def https_open(self, req):
        return self._open(http_pool.HttpsConnection, req, context=http_pool.tls_context())


def _through_proxy(method, url, headers, body, timeout, whole, leaving, answered, enough, arrived):
    """One request through the proxy the environment names, on its own connection."""
    handler = _ProxyHandler(timeout, leaving)

    def read(resp):
        if not whole:
            handler.conn.limit_each_read()
        return _read_response(resp, url, timeout, answered, enough, arrived)

    try:
        with urllib.request.build_opener(_NoRedirect(), handler).open(
                urllib.request.Request(url, data=body, method=method, headers=headers), timeout=timeout) as resp:
            return read(resp)
    except urllib.error.HTTPError as e:
        with e:
            return read(e)
    except (HTTPException, OSError) as e:
        reason = e.reason if isinstance(e, urllib.error.URLError) else e
        sent = handler.conn is not None and handler.conn.began
        raise (_no_answer(url, reason, timeout) if sent else _not_sent(url, reason, timeout)) from None


def _exchange(conn, method, target, headers, body, may_retry):
    """(answer, whether the request left whole)."""
    try:
        conn.request(method, target, body=body, headers=headers)
    except OSError as error:
        if not conn.began or may_retry or isinstance(error, TimeoutError):
            raise
        # A server may refuse a request (a wrong key, a large body) and close before it has all of it.
        try:
            return conn.getresponse(), False
        except (HTTPException, OSError):
            raise error from None
    return conn.getresponse(), True


def default_http(method, url, headers=None, body=None, timeout=None, *, whole=None, leaving=None, answered=None,
                 enough=None, arrived=None):
    """Send one request and return its answer, a redirect included: whoever sends
    credentials decides where they may go (see ``send``).

    ``whole``: ``timeout`` limits the exchange with its body. The default is every method but GET.
    ``leaving()`` is called right before the first byte of the request leaves, and stops it by
    raising. ``answered(response)`` is called with the status and the headers, before the body, which
    it stops by raising. After ``enough`` bytes the rest of the body is left. ``arrived(bytes)`` hears
    each piece of the body of a 2xx answer, and gives up the rest by raising.
    """
    since = time.monotonic()
    if isinstance(body, str):
        body = body.encode("utf-8")
    whole = method != "GET" if whole is None else whole
    origin = origin_of(url)
    if origin is None:
        raise RequestNotSent("%s is not an http(s) address" % shown_url(url))
    url = quote(url, safe=_URL_SAFE, errors="replace")
    headers = dict(headers or {})
    if any(re.search("[^\t -~\x80-\xff]", value) for value in headers.values()):
        raise _not_sent(url, "a header (the key, for one) holds a line break or another character that cannot be sent")
    if http_pool.uses_proxy(url):
        return _through_proxy(method, url, headers, body, timeout, whole, leaving, answered, enough, arrived)
    parts = urlsplit(url)
    target = (parts.path or "/") + ("?" + parts.query if parts.query else "")
    conn = http_pool.POOL.take(origin, http_pool.IDLE_GET_S if method == "GET" else http_pool.IDLE_POST_S)
    while True:
        may_retry = conn is not None and method == "GET"
        try:
            conn = conn or http_pool.connect(origin, timeout)
            conn.start(timeout, since, leaving)
            resp, sent_whole = _exchange(conn, method, target, headers, body, may_retry)
            break
        except (HTTPException, OSError) as e:
            if conn is not None:
                conn.close()
            if may_retry and not isinstance(e, TimeoutError):
                conn = None     # the server closed it meanwhile; only a GET may go out again
                continue
            sent = conn is not None and conn.began
            raise (_no_answer(url, e, timeout) if sent else _not_sent(url, e, timeout)) from None
        except ValueError:
            raise _not_sent(url, "the host name is not valid") from None
        except NanoodleError:   # leaving() stopped it
            conn.close()
            raise
    if not whole:
        conn.limit_each_read()
    try:
        result = _read_response(resp, url, timeout, answered, enough, arrived)
    except NanoodleError:       # answered() or arrived() stopped it
        conn.close()
        raise
    # Only a connection whose answer was read to its end can carry another request.
    if sent_whole and resp.status >= 200 and resp.isclosed() and not resp.will_close and result.complete:
        http_pool.POOL.put(origin, conn)
    else:
        conn.close()
    return result


MAX_REQUESTS = 5    # the first one and four redirects


def redirect_target(resp, url):
    """Where a 3xx answer points, as an absolute URL; None when it is no redirect. An address
    that cannot be read comes back as it is: it has no origin, so nobody follows it."""
    location = resp.header("location") if 300 <= resp.status < 400 else None
    if not location:
        return None
    try:
        return urljoin(url, location.strip())
    except ValueError:
        return location


def same_origin(a, b):
    a = origin_of(a)
    return a is not None and a == origin_of(b)


def ask_once(http, method, url, headers=None, body=None, timeout=None, *, leaving=None, answered=None, enough=None,
             arrived=None):
    """One request, without its redirects. The hooks are those of ``default_http``. Another transport cannot
    say when a request leaves, so there ``leaving`` and ``answered`` come before and after its call. It always
    gives the whole body, and ``arrived`` does not come.
    """
    given = {} if body is None else {"body": body}
    if http is default_http:
        hooks = {"leaving": leaving, "answered": answered, "enough": enough, "arrived": arrived}
        given.update((name, hook) for name, hook in hooks.items() if hook)
        leaving = answered = None
    if leaving:
        leaving()
    resp = http(method, url, headers=headers, timeout=timeout, **given)
    if answered:
        answered(resp)
    return resp


def send(http, method, url, headers=None, body=None, timeout=None, *, may_follow, leaving=None, answered=None,
         arrived=None):
    """Send a request and follow the redirects ``may_follow(status, from_url, to_url)`` allows.

    Everything this library sends goes through here, because a redirect carries
    the headers and the body along. A refused hop raises code "redirect" and
    nothing is sent to the new address. The answer, or the error, has the answers
    on the way in ``redirects``: they can say what the request cost.

    ``leaving``, ``answered`` and ``arrived`` as in ``ask_once``, for each hop.
    """
    hops = ()
    try:
        for _ in range(MAX_REQUESTS):
            resp = ask_once(http, method, url, headers, body, timeout, leaving=leaving, answered=answered,
                            arrived=arrived)
            if isinstance(resp, HttpResponse):
                resp.redirects = hops
            target = redirect_target(resp, url)
            if target is None:
                return resp
            hops = (resp, *hops)
            if not may_follow(resp.status, url, target):
                raise NanoodleError("%s redirects to %s, which was not followed" % (shown_url(url), shown_host(target)),
                                    code="redirect", status=resp.status)
            if method != "GET" and resp.status not in (307, 308):
                method, body = "GET", None      # as every HTTP client does for 301, 302 and 303
                headers = {name: value for name, value in (headers or {}).items() if name.lower() != "content-type"}
            url = target
        raise NanoodleError("%s redirects too many times" % shown_url(url), code="redirect")
    except NanoodleError as error:
        if not hops:
            raise
        if isinstance(error, RequestNotSent):       # this hop was not, but the first request was
            error = NanoodleError(str(error), code="network")
        error.redirects = hops
        raise error from None


def within_origin(_status, url, target):
    """Requests that carry the key: only hops on the same host."""
    return same_origin(url, target)


DOWNLOAD_REDIRECTS = 20     # as many as a browser follows


def follow_download(ask, url):
    """The answer of ``ask(address)`` to a request without credentials for the file at ``url``, after its redirects.

    A link to somebody else's server may not lead to this computer or its network, where whoever wrote the link
    could choose what is read.
    """
    def refuse(why):
        error = NanoodleError("the link to %s %s" % (shown_host(url), why), code="download")
        error.url = url
        return error

    here, public = web_address(url), not is_local_link(url)
    address = here.href     # the host that was looked at: urllib finds another one in "http://a.example\\@10.0.0.1/"
    for _ in range(DOWNLOAD_REDIRECTS + 1):
        resp = ask(address)
        location = resp.headers.get("location") if resp.status in (301, 302, 303, 307, 308) else None
        if not location:
            return resp
        here = web_address(location, here)
        if here is None:
            raise refuse("redirected to no usable location")
        if public and is_local_link(here.href):
            raise refuse("leads to your own computer or network, so it was not followed. Use a public one")
        address = here.href
    raise refuse("redirected more than %d times" % DOWNLOAD_REDIRECTS)


# Statuses worth asking again for something that is only read.
RETRY_STATUSES = frozenset((408, 409, 425, 429))


def may_pass(status):
    return status in RETRY_STATUSES or status >= 500


def link_age(status):
    """What to add to the message about a file that a site did not give."""
    return " — its link may have expired" if status in (401, 403, 404, 410) else ""


_DOWNLOAD_CHUNK = 256 * 1024
# A download that gets nothing for this long is given up. It may take as long as it likes otherwise.
DOWNLOAD_IDLE_S = 300.0


class SilentDownload(NanoodleError):
    """Nothing came for too long. Asking again would only wait as long once more."""

    code = "download"

    def __init__(self, url, timeout):
        super().__init__("no data from %s for %g s" % (shown_url(url), timeout))


# Resume attempts are cheap progress, not restarts: the cap bounds the
# request count, and the stall guard in download_to_file stops a download
# that stops gaining bytes long before the cap matters.
_DOWNLOAD_ATTEMPTS = 30
_DOWNLOAD_STALL_LIMIT = 3
_CONTENT_RANGE_RE = re.compile(r"bytes (\d+)-(\d+)/(\d+|\*)")


def _open_url(request, timeout):
    """urlopen, but a redirect is an answer, without its body."""
    try:
        return urllib.request.build_opener(_NoRedirect()).open(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        if error.code >= 400:
            raise
        with error:
            return HttpResponse(error.code, error.headers, None)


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
    if web_address(url) is None:    # urllib would open a file: address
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
            asked = dict(headers or {})
            if received:
                asked["Range"] = "bytes=%d-" % received
                if validator:
                    asked["If-Range"] = validator[1]
            try:
                response = follow_download(lambda address: _open_url(
                    urllib.request.Request(address, method="GET", headers=asked), timeout), url)
            except urllib.error.HTTPError as e:
                status = e.code
                e.close()
                # Same wording as the engine's fetch_media error here.
                err = NanoodleError("could not download media (%d)%s" % (status, link_age(status)), code="download",
                                    status=status)
                if may_pass(status):
                    last_error = err
                else:
                    raise err
            except (urllib.error.URLError, OSError) as e:
                reason = getattr(e, "reason", e)
                if _ran_out(reason, timeout):
                    raise SilentDownload(url, timeout) from None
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
                    if err is not None and _ran_out(err.__cause__, timeout):
                        raise SilentDownload(url, timeout) from None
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

    ``fields`` are plain text form fields, a list as several with the name and "[]". The file part is named
    ``file_field`` (the NanoGPT transcription endpoint REQUIRES the name "file"). The type of the file comes from its
    data: URL, so a line break in it must not begin a header or a field: this writes both as a browser does."""
    boundary = "----nanoodle" + uuid.uuid4().hex
    filename = well_formed(filename).replace("\r", "%0D").replace("\n", "%0A").replace('"', "%22")
    if not re.fullmatch("[ -~]+", file_mime or ""):
        file_mime = "application/octet-stream"
    lines = []
    for name, value in ((name + "[]" * isinstance(value, list), item) for name, value in fields.items()
                        for item in (value if isinstance(value, list) else [value])):
        lines.append(b"--" + boundary.encode("ascii"))
        lines.append(('Content-Disposition: form-data; name="%s"' % name).encode("utf-8"))
        lines.append(b"")
        lines.append(well_formed(js_string(value)).encode("utf-8"))
    lines.append(b"--" + boundary.encode("ascii"))
    lines.append(('Content-Disposition: form-data; name="%s"; filename="%s"'
                  % (file_field, filename)).encode("utf-8"))
    lines.append(("Content-Type: %s" % file_mime).encode("utf-8"))
    lines.append(b"")
    lines.append(file_bytes)
    lines.append(b"--" + boundary.encode("ascii") + b"--")
    lines.append(b"")
    body = b"\r\n".join(lines)
    return "multipart/form-data; boundary=%s" % boundary, body


def check_api_key(key):
    """Refuse a key that no request can carry. It is not quoted."""
    if key and not re.fullmatch(r"[\x20-\x7e]*", str(key)):
        raise NanoodleError("the API key holds a line break or a character that no key has — check your NanoGPT "
                            "key / NANOGPT_API_KEY", code="auth")


def check_base_url(url):
    """Refuse an API address that is not http(s). It is not quoted: it may hold a login."""
    if origin_of(url) is None or re.search(r"[\x00-\x20\x7f\\]", url):
        raise NanoodleError("the base URL is not an http(s) address — check base_url / NANOGPT_BASE_URL",
                            code="invalid-setting")
    if "@" in urlsplit(url).netloc:
        raise NanoodleError("the base URL holds a user name or password, which cannot be sent — check base_url / "
                            "NANOGPT_BASE_URL", code="invalid-setting")


def resolve_api_key(api_key):
    """The caller's key, else the environment's, without the spaces around it. "" is no key."""
    key = api_key if api_key is not None else os.environ.get("NANOGPT_API_KEY")
    return js_trim(key) if isinstance(key, str) else key
