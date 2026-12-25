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
import sys

from .chromium import _INSTALL, _browser, end_at_once, main_process, temp_in
from .errors import NanoodleError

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


class SealedBrowser(object):
    def __init__(self, step, browser, pid, fonts):
        self._step, self._browser, self._pid, self._fonts = step, browser, pid, fonts

    @classmethod
    async def start(cls, playwright, step, folder, three=False):
        """``step`` is what messages call the step, and ``folder`` is there for the browser's temporary files.
        ``three``: its pages draw in 3D, which Chromium then does on the processor."""
        from playwright.async_api import Error
        path = _browser(playwright)
        sandbox = os.environ.get("NANOODLE_CHROME_NO_SANDBOX") != "1"
        env = {name: value for name, value in os.environ.items() if not _SECRET.search(name)}
        try:
            browser = await playwright.chromium.launch(
                executable_path=path, chromium_sandbox=sandbox, timeout=START_S * 1000, env={**env, **temp_in(folder)},
                # Ctrl-C goes to every program of a terminal. The step ends its browsers itself, in order.
                handle_sigint=False, ignore_default_args=list(_NOT_PLAYWRIGHTS),
                args=[*_FLAGS, *(("--use-angle=swiftshader", "--enable-unsafe-swiftshader") if three
                                 else ("--disable-gpu",))])
        except Error as error:
            # The log starts with the command, which has the path of the program.
            said = "\n".join(line for line in str(error).splitlines() if "<launching>" not in line)
            if sandbox and re.search("sandbox", said, re.I):
                raise NanoodleError(
                    step + ": Chromium could not start its sandbox on this computer. The page is code that a model wrote, "
                    "so it is not run without one. Allow unprivileged user namespaces, or set NANOODLE_CHROME_NO_SANDBOX=1 "
                    "if this already runs in a container of its own.", code="missing-tool") from error
            raise NanoodleError("%s: Chromium did not start. %s" % (step, _INSTALL), code="missing-tool") from error
        found = await (await browser.new_browser_cdp_session()).send("SystemInfo.getProcessInfo")
        # Playwright gives the headless shell the fonts of a full Chrome. A page is drawn with the shell's own instead.
        shell = "headless" in os.path.basename(path)
        return cls(step, browser, main_process(found), {"fixed": "Menlo" if sys.platform == "darwin" else "Courier New",
                                                  "cursive": "Script"} if shell else None)

    @contextlib.contextmanager
    def _errors(self):
        """Playwright's errors as PageError, in the browser's own words."""
        from playwright.async_api import Error
        try:
            yield
        except Error as error:
            said = re.sub(r"(?s)^.*Protocol error \([\w.]+\): ", "", str(error))
            raise PageError(said if self._browser.is_connected() else self._step + ": Chromium disconnected") from error

    async def new_profile(self):
        with self._errors():
            return await self._browser.new_context(**_WINDOW)

    async def open(self, profile, address, html, once=False):
        """The function ``evaluate(expression, **options)`` of a new page in ``profile``, which gets ``html`` as the
        answer to ``address``, only the first time with ``once``. It gives the value or raises PageError."""
        served = False

        async def answer(route):
            nonlocal served
            with contextlib.suppress(PageError), self._errors():    # the page may have gone meanwhile
                if route.request.url == address and not (once and served):
                    served = True
                    await route.fulfill(body=html, content_type="text/html; charset=utf-8")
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
            page = await profile.new_page()
            session = await profile.new_cdp_session(page)
            if self._fonts:
                await session.send("Page.setFontFamilies", {"fontFamilies": self._fonts})
            await page.goto(address, wait_until="commit", timeout=0)
        return evaluate

    async def close(self):
        end_at_once(self._browser, self._pid)
        await self._browser.close()
