"""A Chromium for pages that nobody should trust: what a model wrote for Game, Draw 2D and Build 3D, and the page
that runs these steps (makers.py), which reads what models write.

Its sandbox is on, each request is refused except the one for the page itself, and each page gets a fresh profile. The
rules are in page_assets/makers/README.md. Playwright's asyncio side lets every wait have a limit, also while a page loads
or never stops computing.
"""

import asyncio
import contextlib
import os
import re
import secrets
import sys
import tempfile
import time
from pathlib import Path

from .chromium import (_INSTALL, PageServer, _browser, browser_folder, did_not_start, disconnected, end_at_once, has_ended, main_process,
                       on_own_thread)
from .errors import NanoodleError
from .local_media import browser_in_use

START_S = 60.0
# Chromium looks up no name with the first flag, which also stops popups and WebSockets. The others stop WebRTC: full
# Chrome knows one name, the headless shell the other.
_FLAGS = ("--host-resolver-rules=MAP * ~NOTFOUND", "--webrtc-ip-handling-policy=disable_non_proxied_udp",
          "--force-webrtc-ip-handling-policy=disable_non_proxied_udp")
# Without these a page finds the same window in every executor: a scroll bar, and no mouse.
_NOT_PLAYWRIGHTS = ("--hide-scrollbars", "--disable-popup-blocking", "--force-color-profile=srgb",
                    "--blink-settings=primaryHoverType=2,availableHoverTypes=2,primaryPointerType=4,availablePointerTypes=4")
_WINDOW = {"viewport": {"width": 1100, "height": 700}, "screen": {"width": 800, "height": 600}}
_SECRET = re.compile("key|token|secret|passw|credential", re.I)


class PageError(Exception):
    """A page threw something, or its browser gave it up."""


def check_start(step, stopped, *, probe=None):
    """Raise when Chromium does not start with its sandbox on: only a start can tell. ``step`` is what messages call the
    step. A probe can use the same browser before it closes. Nothing is known when ``stopped()`` came first."""
    async def start(folder):
        # asyncio would print the error of a start that nobody waits for any more.
        asyncio.get_running_loop().set_exception_handler(lambda _loop, _context: None)
        browser = SealedBrowser(step, folder)
        task = browser.started
        try:
            while not stopped():
                if (await asyncio.wait({task}, timeout=0.05))[0]:
                    task.result()
                    if probe is None or task is not browser.started:
                        return
                    task = asyncio.create_task(probe(browser))
        finally:
            if task is not browser.started:
                task.cancel()
            await browser.close()

    def work():
        with browser_in_use(), browser_folder() as folder:
            asyncio.run(start(folder))
    on_own_thread(work)


class SealedBrowser(object):
    """It has a Playwright of its own. A page can send so much that Playwright's helper program ends, and the other
    browser of the step does not notice."""

    def __init__(self, step, folder, three=False):
        """``step`` is what messages call the step, and ``folder`` is there for all temporary files.
        ``three``: its pages draw in 3D, which Chromium then does on the processor. Wait for ``started`` first."""
        self._step, self._folder = step, folder
        self._helper = self._playwright = self._fetcher = self._browser = self._pid = self._fonts = None
        self.started = asyncio.ensure_future(self._start(three))

    async def _start(self, three):
        from playwright.async_api import Error, async_playwright
        loop = asyncio.get_running_loop()

        async def start_helper(*command, env=None, **options):
            # Playwright has no option for this. The profiles are made in the temporary folder of its helper program, and
            # stay there when that is killed.
            env = {**(env or os.environ), "TMPDIR": self._folder}
            self._helper, protocol = await type(loop).subprocess_exec(loop, *command, env=env, **options)
            return self._helper, protocol
        loop.subprocess_exec = start_helper
        try:
            self._playwright = await async_playwright().start()
        except Exception as error:   # noqa: BLE001 - its helper program is broken, or Ctrl-C ended that too
            raise NanoodleError("Playwright did not start. " + _INSTALL, code="missing-tool") from error
        finally:
            del loop.subprocess_exec
        path = _browser(self._playwright)
        sandbox = os.environ.get("NANOODLE_CHROME_NO_SANDBOX") != "1"
        env = {name: value for name, value in os.environ.items() if not _SECRET.search(name)}
        try:
            self._browser = await self._playwright.chromium.launch(
                executable_path=path, chromium_sandbox=sandbox, timeout=START_S * 1000, env={**env, "TMPDIR": self._folder},
                # Ctrl-C goes to every program of a terminal. The step ends its browsers itself, in order.
                handle_sigint=False, ignore_default_args=list(_NOT_PLAYWRIGHTS),
                args=[*_FLAGS, *(("--use-angle=swiftshader", "--enable-unsafe-swiftshader") if three
                                 else ("--disable-gpu",))])
        except Error as error:
            # The log starts with the command, which has the path of the program.
            said = "\n".join(line for line in str(error).splitlines() if "<launching>" not in line)
            if sandbox and re.search("sandbox", said, re.I):
                raise NanoodleError(
                    self._step + ": Chromium could not start its sandbox on this computer. The page is code that a model "
                    "wrote, so it is not run without one. Allow unprivileged user namespaces, or set "
                    "NANOODLE_CHROME_NO_SANDBOX=1 if this already runs in a container of its own.",
                    code="missing-tool") from error
            raise did_not_start(self._step) from error
        self._ended = loop.create_future()
        self._browser.once("disconnected", self._ended.set_result)
        with self._errors():
            session = await self._browser.new_browser_cdp_session()
            self._pid = main_process(await session.send("SystemInfo.getProcessInfo"))
            self._fetcher = await self._playwright.request.new_context()
        # Playwright gives the headless shell the fonts of a full Chrome. A page is drawn with the shell's own instead.
        if "headless" in os.path.basename(path):
            self._fonts = {"fixed": "Menlo" if sys.platform == "darwin" else "Courier New", "cursive": "Script"}

    @contextlib.contextmanager
    def _errors(self):
        """Playwright's errors as PageError, in the browser's own words. When the browser itself has ended, it is a
        NanoodleError."""
        from playwright.async_api import Error
        try:
            yield
        except Error as error:
            if has_ended(error):
                raise disconnected(self._step) from error
            raise PageError(re.sub(r"(?s)^.*Protocol error \([\w.]+\): ", "", str(error))) from error

    async def new_profile(self):
        with self._errors():
            return await self._browser.new_context(accept_downloads=False, **_WINDOW)

    async def _new_page(self, profile):
        """profile.new_page() would wait for ever when Chromium ends just then."""
        made = asyncio.ensure_future(profile.new_page())
        try:
            await asyncio.wait({made, self._ended}, return_when=asyncio.FIRST_COMPLETED)
            if not made.done():
                raise disconnected(self._step)
            return made.result()
        finally:
            made.cancel()

    async def hold(self, html):
        """These bytes as a page that open() can give any number of times. Playwright's helper program fetches it from
        here and keeps it: what goes to that program in a message takes long, half a minute for 60 MB."""
        with tempfile.TemporaryDirectory(dir=self._folder) as folder, self._errors():
            path = Path(folder, secrets.token_hex(16) + ".html")
            path.write_bytes(html)
            with PageServer(Path(folder), {}, {}) as server:
                return await self._fetcher.get("%s/%s" % (server.origin, path.name), timeout=0)

    async def open(self, profile, address, held, once=False):
        """The function ``evaluate(expression, **options)`` of a new page in ``profile``, which gets ``held`` as the
        answer to ``address``, only the first time with ``once``. It gives the value or raises PageError."""
        served = False

        async def answer(route):
            nonlocal served
            with contextlib.suppress(PageError, NanoodleError), self._errors():     # the page may have gone meanwhile
                if route.request.url == address and not (once and served):
                    served = True
                    await route.fulfill(response=held, headers={"content-type": "text/html; charset=utf-8"})
                else:
                    await route.abort("blockedbyclient")

        async def evaluate(expression, **options):
            with self._errors():
                answer = await session.send("Runtime.evaluate", {"expression": expression, "awaitPromise": True,
                                                                 "returnByValue": True, **options})
            if "exceptionDetails" in answer:
                details = answer["exceptionDetails"]
                raise PageError((details.get("exception") or {}).get("description") or details["text"])
            return answer["result"].get("value")

        with self._errors():
            await profile.route("**/*", answer)
            page = await self._new_page(profile)
            session = await profile.new_cdp_session(page)
            if self._fonts:
                await session.send("Page.setFontFamilies", {"fontFamilies": self._fonts})
            await page.goto(address, wait_until="commit", timeout=0)
        return evaluate

    async def close(self):
        """It is gone after this, whatever it was doing."""
        # A start that is under way is done in a moment.
        await asyncio.wait({self.started}, timeout=1)
        if self._browser:
            end_at_once(self._browser, self._pid)
        ended = asyncio.ensure_future(self._end())
        await asyncio.wait({ended}, timeout=1)
        # The helper program ends by itself, but not while it is at work on something large or still starts.
        if self._helper:
            self._helper.close()
            # Python prints an error when its loop ends before the loop has seen the program end.
            limit = time.monotonic() + 1
            while self._helper.get_returncode() is None and time.monotonic() < limit:
                await asyncio.sleep(0.01)
        await asyncio.wait({ended}, timeout=1)

    async def _end(self):
        with contextlib.suppress(Exception):     # the helper program may have ended already
            if self._browser:
                await self._browser.close()
        if self._playwright:
            await self._playwright.stop()
