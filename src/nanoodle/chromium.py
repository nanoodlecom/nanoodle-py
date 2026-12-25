"""Opens one of this package's own pages in a local headless Chromium, for the steps that draw there.

Only files of the page's own folder load, through Playwright's routes. No web server, CDN or
provider is involved. What the page draws from reaches it as local files.
"""
import contextlib
import os
import re
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial

from .errors import NanoodleError
from .local_media import browser_in_use

# Seconds for one step that draws here.
LIMIT_S = 120.0
_ORIGIN = "https://render.invalid/"
_TYPES = {".html": "text/html", ".js": "text/javascript", ".mjs": "text/javascript",
          ".json": "application/json", ".woff2": "font/woff2"}
# The check before a run asks once for all steps, so this names none of them.
_INSTALL = ("This step needs Chromium. Run python -m pip install 'nanoodle[render3d]' "
            "and python -m playwright install chromium, or open this workflow in the editor.")


@contextlib.contextmanager
def _playwright():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as error:
        raise NanoodleError(_INSTALL, code="missing-tool") from error
    try:
        pw = sync_playwright().start()
    except Exception as error:   # noqa: BLE001 - its helper program is broken, or Ctrl-C ended that too
        raise NanoodleError("Playwright did not start. " + _INSTALL, code="missing-tool") from error
    try:
        yield pw
    finally:
        pw.stop()


def _browser(pw):
    path = (os.environ.get("NANOODLE_CHROME") or os.environ.get("CHROME_PATH")
            or pw.chromium.executable_path)
    if not os.path.isfile(path) or not os.access(path, os.X_OK):
        found = [shutil.which(name) for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable")]
        path = next(filter(None, found), None)
    if path is None:
        raise NanoodleError(_INSTALL, code="missing-tool")
    return path


def require_browser():
    def look():
        with _playwright() as pw:
            _browser(pw)
    # Playwright does not start on a thread that runs an asyncio loop, and in a notebook the caller's does.
    with ThreadPoolExecutor(1) as own:
        own.submit(look).result()


def _serve_asset(assets, route):
    name = route.request.url.removeprefix(_ORIGIN)
    path = assets / name
    mime = _TYPES.get(path.suffix) if re.fullmatch(r"(?:[\w-][\w.-]*/)*[\w-][\w.-]*", name) else None
    if route.request.method == "GET" and mime and path.is_file():
        route.fulfill(path=path, content_type=mime)
    else:
        route.abort()


class _Page(object):
    """The open page. Each call first asks whether the step may go on."""

    def __init__(self, page, check):
        self._page = page
        self._check = check

    def evaluate(self, script, arg=None):
        self._check()
        return self._page.evaluate(script, arg)

    def wait_for(self, script):
        """The first value of ``script`` that is not null, so that a stop is noticed while the page works."""
        while (value := self.evaluate(script)) is None:
            self._page.wait_for_timeout(50)
        return value


@contextlib.contextmanager
def open_page(step, assets, address, files, temp, *, cancel_check, deadline):
    """The page ``address`` of the folder ``assets`` in a browser that is gone afterwards.

    ``step`` is what messages call the step. ``files``: id of a file input on the page -> path of the
    file it gets. ``temp`` is the step's own temporary folder.
    """
    def left_ms():
        cancel_check()
        return max(0, int((deadline - time.monotonic()) * 1000)) + 1

    # Chrome makes a folder for its lock in the temporary folder, and leaves it there when it is killed. In
    # the step's own it goes too. With a longer path Chrome does not start: a socket's has 107 characters at
    # most on Linux and 103 on macOS.
    fits = len(temp + "/org.chromium.Chromium.XXXXXX/SingletonSocket") <= 103
    with browser_in_use(), _playwright() as pw:
        from playwright.sync_api import Error as BrowserError
        try:
            # Playwright answers every request itself. Two flags keep Chromium from looking up or
            # connecting to the page's made-up host first. SwiftShader makes the pictures the same everywhere.
            # A limit that comes while Playwright prepares the start makes it forget its folders on the disk, so the
            # start gets a second more. A limit that has passed by then ends the step at the next left_ms().
            browser = pw.chromium.launch(
                executable_path=_browser(pw), headless=True, timeout=left_ms() + 1000,
                env={**os.environ, "TMPDIR": temp} if fits else None,
                args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--no-proxy-server",
                      "--host-resolver-rules=MAP * ~NOTFOUND"])
            try:
                context = browser.new_context(service_workers="block")
                context.route("**/*", partial(_serve_asset, assets))
                page = context.new_page()
                page.goto(_ORIGIN + address, timeout=left_ms())
                for name, path in files.items():
                    page.locator("#" + name).set_input_files(path, timeout=left_ms())
                yield _Page(page, cancel_check)
            finally:
                browser.close()
        except BrowserError as error:
            cancel_check()      # a stop is the reason, not its symptom
            raise NanoodleError("%s failed in Chromium. %s" % (step, _INSTALL)) from error
