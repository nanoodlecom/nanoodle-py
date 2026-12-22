"""Links to results: which are fetched with the key, which are handed on as they are.

The provider answers with links of three kinds. A content path on its own host
needs the key, so nobody else can open it: it is fetched here, and either leads
to a file host (whose link is handed on) or answers with the file. Any other API
address is refused, because its answer would be fetched with the caller's key and
end up in an output. Every other link is public and is not touched.
"""

import re
import urllib.parse

from .errors import NanoodleError
from .media import MediaRef, is_page_type, make_data_url, media_type
from .transport import MAX_REQUESTS, origin_of, redirect_target, same_origin, shown_url
from .unset import js_trim

# The exact paths that answer with a file. A prefix is not enough.
CONTENT_PATHS = frozenset((
    "/api/generate-video/content",
    "/api/images/content",
    "/v1/audio/content",
    "/v1/media/content",
))


def _on_api(url, base_url):
    path = urllib.parse.urlsplit(url).path
    return same_origin(url, base_url) and re.match(r"/(?:api|v1)(?:/|$)", path) is not None


def _is_content(url, base_url):
    """True for a content path, False for a public link; raises for the rest of the API."""
    if not _on_api(url, base_url):
        return False
    if urllib.parse.urlsplit(url).path not in CONTENT_PATHS:
        raise NanoodleError("%s is not a content file, so it was not fetched" % shown_url(url), code="download")
    return True


def _absolute(link, base_url):
    """``link`` as a browser on the provider's site reads it."""
    return urllib.parse.urljoin(base_url + "/", link)


def media_of(resp, url):
    """(mime, bytes) of a file that was asked for; mime is None when the server did not name it."""
    if not 200 <= resp.status < 300:
        raise NanoodleError("could not fetch %s (HTTP %d)" % (shown_url(url), resp.status),
                            code="download", status=resp.status)
    mime = media_type(resp.header("content-type"))
    if is_page_type(mime) or not resp.body:
        raise NanoodleError("%s answered with %s instead of a file" % (shown_url(url), mime if resp.body else "nothing"),
                            code="download")
    return mime, resp.body


def resolve(url, base_url, read):
    """A link anybody can open, or a data: URL. ``read(url)`` asks with the key and follows nothing."""
    link = js_trim(url)
    if re.match(r"(?:data|blob):", link[:5], re.I):
        return link
    if origin_of(link) is None and not link.startswith("/"):
        return link     # not a link to anything here, e.g. a sample's relative path
    current = _absolute(link, base_url)
    if not _is_content(current, base_url):
        return link if origin_of(link) else current
    for _ in range(MAX_REQUESTS):
        resp = read(current)
        target = redirect_target(resp, current)
        if target is None:
            mime, data = media_of(resp, current)
            return make_data_url(data, mime)
        if origin_of(target) is None or urllib.parse.urlsplit(target).username is not None:
            raise NanoodleError("%s redirects to no usable location" % shown_url(current), code="download")
        if not _is_content(target, base_url):
            return target   # with its signature, which the next reader needs
        current = target
    raise NanoodleError("%s redirects did not resolve to a file" % shown_url(current), code="download")


def _links(value):
    """The links of a port's value: media, or a list of them."""
    return {getattr(v, "url", v) for v in (value if isinstance(value, list) else [value])
            if isinstance(v, (str, MediaRef))}


def publish(engine, node, inp, out):
    """A finished step's media with every link made usable outside this run, each
    link once. The step has been paid for, so a failure names its job.

    Media that only passes through was published by the step it came from. It is
    left alone, because it may be another server's: such a link must never be
    asked for with the key.
    """
    if not isinstance(out, dict) or node.type == "endpoint":
        return out
    from_provider = node.spec().get("network")
    arrived = set().union(*map(_links, inp.values()))
    resolved = {}

    def usable(ref):
        if not ref.url or ref.url.startswith("data:") or ref.url in arrived:
            return ref
        if ref.url not in resolved:
            url = engine.resolve_content_url(ref.url)
            if from_provider and origin_of(url) is None and not url.startswith("data:"):
                url = _absolute(url, engine.base_url)
                if origin_of(url) is None:
                    raise NanoodleError("the result is not an http(s) link", code="download")
            resolved[ref.url] = ref if url == ref.url else engine._media_ref(url, mime=ref.mime)
        return resolved[ref.url]

    def value_of(value):
        if isinstance(value, MediaRef):
            return usable(value)
        if isinstance(value, list) and value and all(isinstance(v, MediaRef) for v in value):
            return [usable(v) for v in value]
        return value

    try:
        return {port: value_of(value) for port, value in out.items()}
    except NanoodleError as error:
        job = engine.run_ids().get(node.id)
        if job is None or error.code not in ("download", "redirect"):
            raise
        raise NanoodleError("%s — the finished result is NanoGPT job %s" % (error, job),
                            code=error.code, status=error.status) from error
