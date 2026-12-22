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
from .result import main_port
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
    """``link`` as a browser on the provider's site reads it. Raises when that is no web address."""
    try:
        url = urllib.parse.urljoin(base_url + "/", link)
    except ValueError:
        url = None
    if origin_of(url) is None:
        raise NanoodleError("the result is not an http(s) link", code="download")
    return url


def _file_id(url):
    """The id in a content link, for a message that must leave the rest of the query out. It is
    all that is left to find the file by when the answer named no job."""
    try:
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    except ValueError:
        return None
    ids = [query[name][0] for name in ("id", "rid", "runId", "requestId") if name in query]
    return next((i for i in ids if re.fullmatch(r"[\w.:-]{1,128}", i, re.ASCII)), None)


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

    Only the step's own output decides whether it worked. Another picture or a
    companion file that cannot be fetched is left out, with a notice.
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
            resolved[ref.url] = ref if url == ref.url else engine._media_ref(url, mime=ref.mime)
        return resolved[ref.url]

    def uncollected(ref, error):
        """What to say about a paid file that cannot be fetched, with a way to find it."""
        job, file_id = engine.run_ids().get(node.id), _file_id(ref.url)
        if job is not None:
            return "%s — the finished result is NanoGPT job %s" % (error, job)
        return "%s — the finished file has the id %s" % (error, file_id) if file_id else str(error)

    def collect(ref):
        try:
            return usable(ref)
        except NanoodleError as error:
            if error.code not in ("download", "redirect"):
                raise
            raise NanoodleError(uncollected(ref, error), code=error.code, status=error.status) from error

    def collect_extra(port, ref):
        """The file, or None when it was left out."""
        if ref.url not in lost:
            try:
                return usable(ref)
            except NanoodleError as error:
                if error.code not in ("download", "redirect"):
                    raise
                lost.add(ref.url)
                engine.output_dropped(node, "%s left out: %s" % (port, uncollected(ref, error)))
        return None

    lost = set()
    main = main_port(node, out)
    done = {main: collect(out[main]) if isinstance(out.get(main), MediaRef) else out.get(main)}
    for port, value in out.items():
        if port == main:
            continue
        if isinstance(value, MediaRef):
            value = collect_extra(port, value)
            if value is None:
                continue
        elif isinstance(value, list) and value and all(isinstance(v, MediaRef) for v in value):
            kept = [(i, ref) for i, ref in enumerate(collect_extra("%s %d" % (port, n), v)
                                                     for n, v in enumerate(value, 1)) if ref is not None]
            value = [ref for _i, ref in kept]
            if port == "images" and isinstance(out.get("layers"), list):
                done["layers"] = [out["layers"][i] for i, _ref in kept]     # one entry per picture
        elif port in done:
            continue
        done[port] = value
    return {port: done[port] for port in out if port in done}
