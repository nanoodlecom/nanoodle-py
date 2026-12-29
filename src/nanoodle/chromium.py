"""Opens one of this package's own pages in a local headless Chromium, for the steps that draw there.

Only files of the page's own folder load, through Playwright's routes. No CDN or provider is involved.
What the page draws from reaches it as local files. A page that also exchanges streams with this program,
such as the pictures of a film, comes from a PageServer on this computer instead.
"""
import contextlib
import os
import re
import shutil
import signal
import socket
import sys
import threading
import time
from concurrent.futures import Future, wait
from functools import partial
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import ThreadingTCPServer
from urllib.parse import parse_qsl

from .errors import NanoodleError
from .local_media import browser_in_use, work_folder

# Seconds for one step that draws here.
LIMIT_S = 120.0
_ORIGIN = "https://render.invalid/"
_TYPES = {".html": "text/html", ".js": "text/javascript", ".mjs": "text/javascript",
          ".json": "application/json", ".woff2": "font/woff2"}
# The check before a run asks once for all steps, so this names none of them.
_INSTALL = ("This step needs Chromium. Run python -m pip install 'nanoodle[render3d]' "
            "and python -m playwright install chromium, or open this workflow in the editor.")
# Linux can allow the installed Chrome's sandbox while refusing a Playwright download.
_INSTALLED_CHROME = (
    "/opt/google/chrome/chrome", "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable",
) if sys.platform == "linux" else ()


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
    def program(path):
        return path and os.path.isfile(path) and os.access(path, os.X_OK)

    named = os.environ.get("NANOODLE_CHROME")
    if named:
        if program(named):
            return named
        raise NanoodleError(_INSTALL, code="missing-tool")
    for path in (os.environ.get("CHROME_PATH"), *_INSTALLED_CHROME, pw.chromium.executable_path):
        if program(path):
            return path
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        if path := shutil.which(name):
            return path
    raise NanoodleError(_INSTALL, code="missing-tool")


def did_not_start(step):
    return NanoodleError("%s: Chromium did not start. %s" % (step, _INSTALL), code="missing-tool")


def disconnected(step):
    return NanoodleError(step + ": Chromium disconnected", code="media-failed")


def has_ended(error):
    """Does this error of Playwright say that the browser has gone? A page cannot close itself, so it is either Chromium
    that has ended or Playwright's helper program."""
    return "browser has been closed" in str(error)


def on_own_thread(work, stopped=lambda: False):
    """What ``work`` returns, or None when ``stopped()`` came first. Playwright does not start on a thread that runs an
    asyncio loop, and in a notebook the caller's does."""
    made = Future()

    def run():
        try:
            made.set_result(work())
        except BaseException as error:  # noqa: BLE001 - raised below
            made.set_exception(error)
    # A daemon, because Playwright cannot be interrupted while it waits for a browser to start.
    threading.Thread(target=run, daemon=True).start()
    try:
        while not stopped() and not wait([made], 0.05).done:
            pass
    finally:
        wait([made], 2)
    if made.done() and not (stopped() and made.exception()):
        return made.result()


def require_browser():
    def look():
        with _playwright() as pw:
            _browser(pw)
    on_own_thread(look)


def _asset(assets, name):
    """(path, type) of a file that a page may load, else None."""
    path = assets / name
    mime = _TYPES.get(path.suffix) if re.fullmatch(r"(?:[\w-][\w.-]*/)*[\w-][\w.-]*", name) else None
    return (path, mime) if mime and path.is_file() else None


def _serve_asset(assets, route):
    found = _asset(assets, route.request.url.removeprefix(_ORIGIN)) if route.request.method == "GET" else None
    if found:
        route.fulfill(path=found[0], content_type=found[1])
    else:
        route.abort()


class PageServer(ThreadingTCPServer):
    """Serves a page on 127.0.0.1: the folder ``assets`` and ``files``, {address: (path, type)}. ``answers``,
    {address: function(query, pieces)}, take what the page sends in a POST, piece by piece, and return None or
    what to send back, a generator of bytes. Requests are answered at the same time, each on its own thread."""

    def __init__(self, assets, files, answers):
        self.assets, self.files, self.answers = assets, files, answers
        self._connections = {}      # thread -> socket
        super().__init__(("127.0.0.1", 0), _PageRequest)
        self.origin = "http://127.0.0.1:%d" % self.server_address[1]

    def __enter__(self):
        threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True).start()
        return self

    def process_request(self, request, client_address):
        self._connections = {thread: one for thread, one in self._connections.items() if thread.is_alive()}
        # A daemon, so that a program that exits does not wait for it.
        thread = threading.Thread(target=self.process_request_thread, args=(request, client_address), daemon=True)
        thread.start()
        self._connections[thread] = request

    def handle_error(self, request, client_address):
        """The page has gone in the middle of a request."""

    def __exit__(self, *_exc):
        self.shutdown()
        self.server_close()
        for connection in self._connections.values():
            with contextlib.suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)
        for thread in self._connections:
            thread.join()


class _PageRequest(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def _head(self, status, **headers):
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()

    def _refuse(self):
        # What came with the request may be unread, so the connection cannot be used again.
        self._head(404, Content_Length="0", Connection="close")

    def _pieces(self):
        left = int(self.headers.get("Content-Length") or 0)
        while left:
            piece = self.rfile.read(min(left, 65536))
            if not piece:
                raise ConnectionError("the page has gone")
            left -= len(piece)
            yield piece

    def do_GET(self):
        address = self.path.split("?")[0]
        found = self.server.files.get(address) or _asset(self.server.assets, address[1:])
        if not found:
            self._refuse()
            return
        path, mime = found
        with open(path, "rb") as file:
            self._head(200, Content_Type=mime, Content_Length=str(os.path.getsize(path)),
                       X_Content_Type_Options="nosniff", Cache_Control="no-store")
            shutil.copyfileobj(file, self.wfile)

    def do_POST(self):
        address, _, query = self.path.partition("?")
        answer = self.server.answers.get(address)
        # Any website on this computer can send something here. A browser names the sender, so only the page is answered.
        if not answer or self.headers.get("Origin") != self.server.origin:
            self._refuse()
            return
        try:
            stream = answer(dict(parse_qsl(query)), self._pieces())
        except Exception:   # noqa: BLE001 - the page is told, and says what it could not do
            self._refuse()
            return
        if stream is None:
            self._head(204)
            return
        with contextlib.closing(stream):
            self._head(200, Content_Type="application/octet-stream", Connection="close")
            for piece in stream:
                self.wfile.write(piece)


class _Page(object):
    """The open page. Each call first asks whether the step may go on."""

    def __init__(self, page, check):
        self._page = page
        self._check = check
        self._answers = []
        page.expose_function("answered", self._answers.append)

    def evaluate(self, script, arg=None):
        self._check()
        return self._page.evaluate(script, arg)

    def wait_for(self, script):
        """The first value of ``script`` that is not null, so that a stop is noticed while the page works."""
        while (value := self.evaluate(script)) is None:
            self._page.wait_for_timeout(50)
        return value

    def ask(self, script, arg):
        """What the page gives to its function ``answered`` after ``script``. Until then the page itself is
        not asked, for it can be busy for minutes, and a stop would have to wait."""
        self.evaluate(script, arg)
        while not self._answers:
            self._page.wait_for_timeout(50)
            self._check()
        return self._answers.pop()


def main_process(answer):
    """The id of the browser's main process, from its answer to SystemInfo.getProcessInfo. None when the
    browser runs in a sandbox that has ids of its own."""
    pid = parent = next(process["id"] for process in answer["processInfo"] if process["type"] == "browser")
    if sys.platform == "linux":
        try:
            while parent not in (0, os.getpid()):
                parent = int(Path("/proc/%d/stat" % parent).read_text().rpartition(")")[2].split()[1])
        except OSError:
            return None
    return pid if parent else None


def end_at_once(browser, pid):
    """A graceful end waits for the page that is at work, which can take seconds or for ever."""
    if pid and browser.is_connected():
        with contextlib.suppress(OSError):
            os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))


@contextlib.contextmanager
def browser_folder(temp=None):
    """Keep the socket in a private folder that goes away with the browser. Unix limits socket paths
    in bytes. A long inherited TMPDIR would also prevent Chromium from starting."""
    with work_folder() if temp is None else contextlib.nullcontext(temp) as folder:
        longest = 103 if sys.platform == "darwin" else 107
        if os.name == "posix" and len(os.fsencode(folder) + b"/org.chromium.Chromium.XXXXXX/SingletonSocket") > longest:
            with work_folder(parent="/tmp") as short:
                yield short
        else:
            yield folder


@contextlib.contextmanager
def open_page(step, assets, address, files, temp, *, cancel_check, deadline, server=None):
    """The page ``address`` of the folder ``assets`` in a browser that is gone afterwards.

    ``step`` is what messages call the step. ``files``: id of a file input on the page -> path of the
    file it gets. ``temp`` is the step's own temporary folder. ``server``: the PageServer it comes from.
    """
    def left_ms():
        cancel_check()
        return max(0, int((deadline - time.monotonic()) * 1000)) + 1

    with browser_in_use(), _playwright() as pw, browser_folder(temp) as folder:
        from playwright.sync_api import Error as BrowserError
        browser = None
        try:
            # Playwright answers every request itself, or a server on this computer does. Two flags keep Chromium from
            # looking up or connecting to any other host. SwiftShader makes the pictures the same everywhere.
            # A limit that comes while Playwright prepares the start makes it forget its folders on the disk, so the
            # start gets a second more. A limit that has passed by then ends the step at the next left_ms().
            browser = pw.chromium.launch(
                executable_path=_browser(pw), headless=True, timeout=left_ms() + 1000,
                env={**os.environ, "TMPDIR": folder},
                args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--no-proxy-server",
                      "--host-resolver-rules=MAP * ~NOTFOUND" + (", EXCLUDE 127.0.0.1" if server else "")])
            session = browser.new_browser_cdp_session()
            pid = main_process(session.send("SystemInfo.getProcessInfo"))
            try:
                context = browser.new_context(service_workers="block")
                if server is None:
                    context.route("**/*", partial(_serve_asset, assets))
                # context.new_page() would wait for ever when Chromium ends just then.
                with context.expect_page(timeout=left_ms()) as made:
                    [profile] = session.send("Target.getBrowserContexts")["browserContextIds"]
                    session.send("Target.createTarget", {"url": "about:blank", "browserContextId": profile})
                page = made.value
                opened = _Page(page, cancel_check)
                while True:
                    try:
                        page.goto((server.origin + "/" if server else _ORIGIN) + address, timeout=left_ms())
                        break
                    except BrowserError as error:
                        # A network of the computer came or went, and Chromium dropped the page.
                        if "net::ERR_NETWORK_CHANGED" not in str(error):
                            raise
                for name, path in files.items():
                    page.locator("#" + name).set_input_files(path, timeout=left_ms())
                yield opened
            except BaseException:
                end_at_once(browser, pid)
                raise
            finally:
                browser.close()
        except BrowserError as error:
            cancel_check()      # a stop is the reason, not its symptom
            if not browser:
                raise did_not_start(step) from error
            if has_ended(error):
                raise disconnected(step) from error
            raise NanoodleError("%s failed in Chromium: %s" % (step, str(error).split("\n")[0]),
                                code="media-failed") from error
