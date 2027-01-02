"""Game, Draw 2D and Build 3D play and repair a generated program.
Train Network does so with a program that makes examples. Then a small network learns from them in the page.
Animated edits a set of keyframes and checks the new clip in the exported GLB.
Art Director edits one plan. Spell Forge and Living Worlds render locally without a model call.

All of that logic is in page_assets/makers/page.html, which is made from nanoodle-js and runs in a Chromium of its own. This
module is its driver: it answers the page's questions, with files, chat requests and plays in a second Chromium, and
refuses whatever breaks a rule of the README beside the page. The page reads what models write, so it is not trusted either.
"""

import asyncio
import base64
import contextlib
import json
import math
import os
import re
import threading
import time
from pathlib import Path

from .catalog import chat_model_can
from .chat_nodes import ask_maker, inlined
from .chromium import browser_folder, on_own_thread
from .engine import NodeCancelled
from .errors import NanoodleError
from .fields import is_blank, number_of, strict_json
from .graph import ART_GENERATORS, ART_STEPS, NETWORK_PORTS, NODE_TYPES, TRAINED_PORT_RE
from .iodef import SETTING_SPECS
from .inline_images import fit_picture, model_pictures, tell_fitted
from .local_media import browser_in_use, video_stills
from .media import as_url, is_data_url
from .sealed_browser import PageError, SealedBrowser
from .steps import model_of, port_media, text_field
from .unset import js_string, js_trim

_PAGE = Path(__file__).parent / "page_assets" / "makers" / "page.html"
_LOOP, _GAME = "http://makers.invalid/", "http://game.invalid/"
_READY = "location.href === %s && !!window.__makers" % json.dumps(_LOOP)
# Characters of an answer in one message, and the most that is taken as one text. More than FILES_MAX in a played page
# does not reach Chromium, which gets it in base64 and in one message.
_PIECE, _MOST_TEXT, _FILES_MAX = 1_000_000, 512 * 1024 * 1024, 78_000_000
_MOST_MESSAGES = 100_000
_HEAR_EVERY_S = 0.2
# Seconds the loop page may compute at a time, and seconds for one play.
_COMPUTE_S, _PLAY_S = 60.0, 120.0

# The rounds without a setting, and at most.
_ROUNDS = {"game": (3, 8), "draw2d": (2, 6), "build3d": (2, 6), "trainnet": (2, 6), "animated": (2, 6)}
_METHODS = {"localskeleton": ("humanoid",), "skeleton": ("humanoid",), "moveset": ("humanoid",),
            "game": ("info", "basics", "view", "play", "replay", "sheet", "survey"), "draw2d": ("drawing", "survey"),
            "build3d": ("sculpture", "survey"), "trainnet": ("examples", "dataset", "survey"), "animated": ("survey", "animate"),
            "facerig": ("preview",), "lipsync3d": ("decode", "preview"),
            "artdirector": (), **dict.fromkeys(ART_GENERATORS, ("palette", "preview"))}
# The type of a port depends on its step. Game.map is an image and Living Worlds.map is text.
_OUTPUTS = {kind: dict(NODE_TYPES[kind]["outputs"]) for kind in _METHODS}
_FILE_TYPES = {"game": "text/html", "preview": "text/html", "model": "model/gltf-binary", "audio": "audio/[a-z0-9.+-]+"}
# What a live remark may hold: texts, numbers, yes or no, and the two numbers of "usual".
_LIVE_TEXTS, _LIVE_NUMBERS = ("stage", "code", "picture", "label"), (
    "round", "rounds", "passed", "checks", "thinking", "lines", "step", "steps", "examples", "closeness")
_LIVE_FLAGS = ("fight", "training")


class _LoopError(NanoodleError):
    """The loop page itself went wrong. That ends the step, also when it comes up in the middle of an answer."""


def _refuse(why):
    raise _LoopError("the loop page asked for what it may not have: " + why)


def _whole(value):
    return type(value) is int and abs(value) < 2 ** 53


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _only(value, keys):
    return isinstance(value, dict) and all(key in keys for key in value)


def _picked_effort(value):
    effort = "" if value is None or isinstance(value, (dict, list)) else js_string(value)
    return "" if effort == "default" else effort


def _messages(text):
    """What next() answers: a list with one message at least, because it waits for that."""
    try:
        news = strict_json(text)
    except (TypeError, ValueError, RecursionError):     # no text, no JSON, lists in lists without an end
        news = None
    if not news or not isinstance(news, list) or not all(isinstance(message, dict) for message in news):
        _refuse("something unknown")
    return news


def _chat_limit(job):
    """The most requests that a step can come to: the build, and for each round a diff and its repair."""
    if job["type"] in ("localskeleton", "moveset", "lipsync3d", *ART_GENERATORS):
        return 0
    if job["type"] in ("skeleton", "facerig", "artdirector"):
        return 1
    usual, most = _ROUNDS[job["type"]]
    if job["type"] == "animated":
        return 1 + (usual if job["rounds"] is None else max(0, min(most, int(job["rounds"]))))
    return 1 + 2 * (usual if job["rounds"] is None else max(1, min(most, int(job["rounds"]))))


def _chat_fault(message, own):
    """Why the messages of a chat request are refused, or None. ``own``: the effort that the step asks for."""
    effort, messages = message.get("effort"), message.get("messages")
    if message.get("model") not in ("step", "repair"):
        return "a chat with another model"
    if effort is not None and effort != own and not (
            isinstance(effort, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,20}", effort)):
        return "an effort that is no word"
    if type(message.get("stream")) is not bool or not isinstance(messages, list) or not messages:
        return "a chat without messages"

    def good_part(part):
        if not isinstance(part, dict):
            return False
        if part.get("type") == "text":
            return _only(part, ("type", "text")) and isinstance(part.get("text"), str)
        picture = part.get("image_url")
        return (part.get("type") == "image_url" and _only(part, ("type", "image_url")) and _only(picture, ("url",))
                and isinstance(picture.get("url"), str) and is_data_url(picture["url"]))

    def good(one):
        if not _only(one, ("role", "content")) or one.get("role") not in ("system", "user", "assistant"):
            return False
        content = one.get("content")
        return isinstance(content, str) or (isinstance(content, list) and all(map(good_part, content)))
    return None if all(map(good, messages)) else "a chat message of another shape"


@contextlib.asynccontextmanager
async def _checking_game():
    try:
        async with asyncio.timeout(_COMPUTE_S):
            yield
    except (PageError, TimeoutError):
        raise _LoopError("The maker page could not check the saved Game networks.") from None


async def game_network_checker(browser):
    """Use only the bundled unpacker in the preflight browser. Never navigate to or play a saved page."""
    async with _checking_game():
        profile = await browser.new_profile()
        trusted = await browser.hold(_PAGE.read_bytes())
        evaluate = await browser.open(profile, _LOOP, trusted, once=True)

        async def call(expression):
            return await evaluate(expression, allowUnsafeEvalBlockedByCSP=False)

        while not await call(_READY):
            await asyncio.sleep(.02)

    async def check(start, ports):
        async with _checking_game():
            # A Game can be larger than Chromium's message limit. Pass the page only as JSON string data.
            await call("window.__heldGame = []")
            for offset in range(0, len(start), _PIECE):
                await call("window.__heldGame.push(%s)" % json.dumps(start[offset:offset + _PIECE]))
            result = await call("__makers.checkGameNetworks(window.__heldGame.join(''), %s)" % json.dumps(ports))
        if result == {}:
            return
        error = result.get("error") if isinstance(result, dict) else None
        if isinstance(error, dict) and error.get("code") == "invalid-input" and isinstance(error.get("message"), str):
            raise NanoodleError(error["message"], code="invalid-input")
        raise _LoopError("The maker page returned an unexpected Game network check.")

    return check


class _Host(object):
    """What the page may ask for, done by this library. Each function runs on a thread of its own."""

    def __init__(self, engine, node, inp, on_cost):
        self.engine, self.node, self.on_cost = engine, node, on_cost
        # A port can bring several pictures.
        # Network recipes stay as text, outside the ports a page can ask us to fetch.
        networks = {port: value for port, value in inp.items() if node.type == "game" and value
                    and (port in NETWORK_PORTS or TRAINED_PORT_RE.fullmatch(port))}
        self.files = {port: port_media(value) for port, value in inp.items() if value and port not in networks}
        saved = node.fields.get("game")
        # The game to change is wired in, or kept in the step: as a data URL, or as the text of a saved page.
        if node.type == "game" and "game" not in self.files and not is_blank(saved):
            self.files["game"] = [js_string(as_url(saved))]
        model, rounds = model_of(node), number_of(node.fields.get("rounds"))
        self.job = {"type": node.type, "model": model, "prompt": js_trim(text_field(node, "prompt")), "rounds": rounds,
                    "effort": node.fields.get("reasoningEffort"), "sees": chat_model_can(engine.catalog, model, "vision"),
                    "ports": list(self.files)}
        if networks:
            self.job["networks"] = networks
        if node.type == "lipsync3d":
            self.job.update({f: node.fields.get(f) for f in ("mode", "take", "strength", "expression", "blink", "dialogue", "cues")})
        if node.type == "trainnet":
            self.job["training"] = node.fields.get("training")
        if node.type == "animated":
            self.job.update({field: node.fields.get(field) for field in ("clip", "duration", "loop")})
        if node.type in ART_STEPS:
            # An absent target selects the default. A null target would be an invalid design.
            self.job.update({key: node.fields[key] for key, *_ in SETTING_SPECS[node.type]
                             if key in node.fields and key != "model"})
        if node.type == "moveset":
            self.job.update({field: node.fields.get(field) for field in ("moves", "take", "speed")})
        # Messages call the step by its title.
        self.step = "game" if node.type == "game" else NODE_TYPES[node.type]["title"]

    def file(self, port):
        if port == "network":       # its text, which the page reads with a whitelist
            return self.files[port]
        page = port == "game"
        return [source if page and re.match(r"\s*<", source) else inlined(self.engine, source, page)
                for source in self.files[port]]

    def picture(self, port):
        what = "game picture" if self.node.type == "game" else "reference picture"
        files = self.file(port)
        pictures = []
        ready = model_pictures(self.engine, self.node, [(url, what) for url in files])
        for original, (url, _what) in zip(files, ready, strict=True):
            url, before, after = fit_picture(url, check_cancel=self.engine.check_cancel, deadline=self.engine._deadline_now())
            tell_fitted(self.engine, self.node, what, before, after)
            pictures.append({"file": original, "picture": url} if original != url else url)
        return pictures

    def stills(self, url):
        return video_stills(url, cancel_check=self.engine.check_cancel, deadline=self.engine._deadline_now())

    def chat(self, messages, repair, effort, heard):
        return ask_maker(self.engine, self.node, self.on_cost, messages, repair, effort, heard)


class _Step(object):
    """One step, with the loop page asking. All of it runs in one asyncio loop."""

    def __init__(self, engine, host, folder):
        self.engine, self.host, self.job, self.folder = engine, host, host.job, folder
        self.kind = self.job["type"]
        self.effort = _picked_effort(self.job["effort"])
        self.given, self.failures, self.pages = set(), {}, {}
        self.tasks, self.browsers = set(), []
        self.plays, self.opened = None, False       # the browser that plays, and whether it was asked for
        self.chats, self.chatting, self.working, self.messages = 0, False, 0, 0
        self.questions = {"file": self._file, "picture": self._file, "stills": self._stills, "open": self._open,
                          "play": self._play, "chat": self._chat}
        if self.kind == "artdirector":
            self.questions = {"chat": self._chat}
        elif self.kind in ART_GENERATORS:
            self.questions = {"file": self._file, "open": self._open, "play": self._play}

    async def run(self):
        loop = asyncio.get_running_loop()
        # An error is raised where it is waited for. asyncio would print it when nobody waits any more.
        loop.set_exception_handler(lambda _loop, _context: None)
        self.broken = loop.create_future()      # why the step cannot go on
        self.slots = asyncio.Semaphore(max(2, min(4, (os.cpu_count() or 1) - 1)))
        try:
            self._begin(self._watch())
            browser = await self._launch()
            profile = await self._first(browser.new_profile())
            page = await self._first(browser.hold(_PAGE.read_bytes()))
            self.loop = await self._first(browser.open(profile, _LOOP, page, once=True))
            return await self._talk()
        except PageError as error:
            raise _LoopError("the loop page failed: " + str(error)[:400]) from error
        finally:
            for task in self.tasks:
                task.cancel()
            await asyncio.gather(*(browser.close() for browser in self.browsers), return_exceptions=True)

    # ---- tasks --------------------------------------------------------------

    def _begin(self, work):
        """Let ``work`` go on by itself. When it fails, so does the step."""
        def over(task):
            self.tasks.discard(task)
            if not task.cancelled() and task.exception() and not self.broken.done():
                self.broken.set_exception(task.exception())
        task = asyncio.ensure_future(work)
        self.tasks.add(task)
        task.add_done_callback(over)
        return task

    async def _watch(self):
        while True:
            self.engine.check_cancel()
            await asyncio.sleep(0.05)

    async def _first(self, work, limit=None):
        """What ``work`` returns, or the error that ends the step meanwhile. TimeoutError after ``limit`` seconds."""
        task = asyncio.ensure_future(work)
        await asyncio.wait({task, self.broken}, timeout=limit, return_when=asyncio.FIRST_COMPLETED)
        if self.broken.done():
            task.cancel()
            raise self.broken.exception()
        if not task.done():
            raise TimeoutError
        return task.result()

    async def _aside(self, work, *args):
        """``work(*args)`` on a thread of its own. A daemon, for an answer that nobody waits for any more."""
        loop = asyncio.get_running_loop()
        made = loop.create_future()

        def settle(value, error):
            if made.cancelled():
                return
            if error is None:
                made.set_result(value)
            else:
                made.set_exception(error)

        @self.engine.as_this_step
        def run():
            try:
                found = work(*args), None
            except BaseException as error:   # noqa: BLE001 - raised where it is waited for
                found = None, error
            with contextlib.suppress(RuntimeError):     # the step is over
                loop.call_soon_threadsafe(settle, *found)
        threading.Thread(target=run, daemon=True).start()
        return await made

    async def _launch(self, three=False):
        browser = SealedBrowser(self.host.step, self.folder, three)
        self.browsers.append(browser)
        await self._first(asyncio.shield(browser.started))
        return browser

    # ---- the loop page ------------------------------------------------------

    async def _call(self, expression, waits=False):
        """What the page answers. It only computes then, and that has a limit. next() also waits for what is
        being worked on."""
        call = asyncio.ensure_future(self.loop(expression, allowUnsafeEvalBlockedByCSP=False))
        while True:
            try:
                return await self._first(call, _COMPUTE_S)
            except TimeoutError:
                if not (waits and self.working):
                    call.cancel()
                    raise _LoopError("the loop page stopped answering") from None

    def _count(self, messages):
        self.messages += messages
        if self.messages > _MOST_MESSAGES:
            _refuse("too much")

    async def _take(self, text):
        """A long text of the page, piece by piece."""
        if not _only(text, ("text", "length")) or not _whole(text.get("text")) or not _whole(text.get("length")) \
                or not 0 <= text["length"] <= _MOST_TEXT:
            _refuse("a text of another shape")
        parts, at = [], 0
        while at < text["length"]:
            self._count(1)
            part = await self._call("__makers.take(%d, %d)" % (text["text"], at))
            if not isinstance(part, str) or not part or at + len(part) > text["length"]:
                _refuse("a text of another length")
            parts.append(part)
            at += len(part)
        return "".join(parts)

    async def _answer(self, number, value):
        text = json.dumps(value)        # all ASCII, so half a surrogate pair arrives as it is
        for at in range(0, len(text), _PIECE):
            await self._call("__makers.answer(%d, %s, %s)" % (
                number, json.dumps(text[at:at + _PIECE]), "false" if at + _PIECE < len(text) else "true"))

    async def _talk(self):
        until = time.monotonic() + _COMPUTE_S
        while not await self._call(_READY):
            if time.monotonic() > until:
                raise _LoopError("the loop page stopped answering")
            await self._first(asyncio.sleep(0.02))
        await self._call("__makers.start(%s)" % json.dumps(self.job))
        while True:
            news = _messages(await self._call("__makers.next()", waits=True))
            self._count(len(news))
            for message in news:
                if message.get("type") == "progress":
                    if not isinstance(message.get("message"), str):
                        _refuse("a remark of another shape")
                    self.engine.note_going(self.host.node, message["message"])
                elif message.get("type") == "live":
                    self._live(message.get("info"))
                elif message.get("type") == "end":
                    return await self._finish(message)
                else:
                    self._begin(self._handle(message))

    def _live(self, info):
        if not isinstance(info, dict) or not isinstance(info.get("stage"), str):
            _refuse("a live report of nothing")

        def good(key, value):
            if key in _LIVE_TEXTS:
                return isinstance(value, str) and (key != "picture" or value.startswith("data:image/"))
            if key == "usual":
                return isinstance(value, list) and len(value) == 2 and all(map(_number, value))
            return type(value) is bool if key in _LIVE_FLAGS else key in _LIVE_NUMBERS and _number(value)
        self.engine.note_live(self.host.node, {key: value for key, value in info.items() if good(key, value)})

    async def _handle(self, message):
        kind, number = message.get("type"), message.get("id")
        if not _whole(number) or not isinstance(kind, str) or kind not in self.questions:
            _refuse("something unknown")
        self.working += 1
        try:
            value = {"value": await self.questions[kind](message)}
        except (_LoopError, NodeCancelled):
            raise
        except Exception as error:   # noqa: BLE001 - the page goes on without it, or ends with it
            self.engine.check_cancel()      # a stop is the reason, not its symptom
            self.failures[number] = error
            # The words can hold an address or a path. Only what a play said is for the model.
            value = {"error": {"code": getattr(error, "code", None),
                               **({"message": str(error)} if kind == "play" else {})}}
        finally:
            self.working -= 1
        await self._answer(number, value)

    def _with_words(self, text, before, most=None):
        """The page does not know what an error said. It leaves a mark at the end of the text. Anywhere else,
        a model wrote it."""
        def words(mark):
            error = self.failures.get(int(mark[2]))
            return mark[0] if error is None else mark[1] + str(error)[:most]
        return re.sub(r"(%s)\[\[error ([0-9]+)\]\]\Z" % before, words, text)

    async def _finish(self, message):
        if message.get("error"):
            said = message["error"]
            if not _only(said, ("message", "code", "from")) or not isinstance(said.get("message"), str):
                _refuse("an error of another shape")
            words, own = self._with_words(said["message"], r"\A"), None
            if _whole(said.get("from")):
                own = self.failures.get(said["from"])
            if isinstance(own, NanoodleError):      # it knows more: a status, an address, a price
                own.args = (words,)
                raise own
            raise NanoodleError(words, code=said["code"] if isinstance(said.get("code"), str) else None)
        outputs, out = message.get("outputs"), {}
        if not _only(outputs, _OUTPUTS[self.kind]):
            _refuse("other outputs")
        for port, kind in _OUTPUTS[self.kind].items():
            value = outputs.get(port)
            if kind == "text" and port in outputs:
                if not isinstance(value, str):
                    _refuse("an output of another kind")
                out[port] = self._with_words(value, "\nstopped early: ", 240)
            elif value is not None:     # else a picture that did not come out
                url = await self._take(value)
                if not re.fullmatch("data:%s;base64,[A-Za-z0-9+/]+=*" % _FILE_TYPES.get(port, "image/(?:png|jpeg)"), url):
                    _refuse("an output that is no file")
                out[port] = self.engine._media_ref(url)
        return out

    # ---- the questions ------------------------------------------------------

    async def _file(self, message):
        port, picture = message.get("port"), message["type"] == "picture"
        if port not in self.job["ports"] or port in self.given or (
                picture and not re.fullmatch("image[0-9]*", port)):
            _refuse("the port %s" % (port,))
        self.given.add(port)
        return await self._aside(self.host.picture if picture else self.host.file, port)

    async def _stills(self, message):
        url = await self._take(message.get("video"))
        if not is_data_url(url):
            _refuse("stills of something that is no file")
        return await self._aside(self.host.stills, url)

    async def _open(self, message):
        three, size = message.get("three"), message.get("size")
        if self.opened or type(three) is not bool or not _whole(size):
            _refuse("another browser")
        if self.kind in ART_GENERATORS and three != (self.kind == "livingworlds"):
            _refuse("a browser of another kind")
        self.opened = True
        if size > _FILES_MAX:
            raise NanoodleError("%s: the wired files are too large to be tried out in a page (%d MB, 55 MB fit). Use a "
                                "shorter sound, as MP3, or smaller files" % (self.host.step, -(-size * 3 // 4 // 2 ** 20)),
                                code="body-too-large")
        self.plays = await self._launch(three)

    async def _play(self, message):
        method, args = message.get("method"), message.get("args")
        if not self.plays or method not in _METHODS[self.kind] or not isinstance(args, list):
            _refuse("a play of another kind")
        page = await self._page_of(message.get("page"))
        call = ("window.__kit && location.href === %s ? Promise.resolve(__kit[%s](...%s)).then(JSON.stringify) : 'loading'"
                % (json.dumps(_GAME), json.dumps(method), json.dumps(args)))
        async with self.slots:
            profile = None
            try:
                async with asyncio.timeout(_PLAY_S):
                    profile = await self.plays.new_profile()
                    evaluate = await self.plays.open(profile, _GAME, page)
                    while (found := await evaluate(call)) == "loading":
                        await asyncio.sleep(0.02)
                    return found
            except TimeoutError:
                raise PageError("the page stopped answering (an endless loop?)") from None
            finally:
                if profile:
                    self._begin(self._forget(profile))

    @staticmethod
    async def _forget(profile):
        with contextlib.suppress(Exception):
            await profile.close()

    @staticmethod
    async def _drop(page):
        with contextlib.suppress(Exception):
            await (await page).dispose()

    async def _page_of(self, page):
        """A page to play, held by the browser that plays. The two newest are kept, as in the loop page."""
        number = page.get("text") if _only(page, ("text", "length")) else None
        if not _whole(number):
            _refuse("a text of another shape")

        async def fetch():
            return await self.plays.hold(base64.b64decode(await self._take(page)))
        if number not in self.pages:
            self.pages[number] = asyncio.ensure_future(fetch())
            if len(self.pages) > 2:
                self._begin(self._drop(self.pages.pop(next(iter(self.pages)))))
        return await asyncio.shield(self.pages[number])

    async def _chat(self, message):
        fault = _chat_fault(message, self.effort)
        if self.kind in ("skeleton", "animated", "facerig", "artdirector") and message.get("model") != "step":
            fault = "a chat with another model"
        if not fault and self.kind == "artdirector" and (
                message["stream"] or message.get("effort") != "low"
                or any(not isinstance(row["content"], str) for row in message["messages"])):
            fault = "something other than a single text edit"
        if not fault and self.chatting:
            fault = "two chats at once"
        if not fault and not self.plays and self.kind != "artdirector":
            fault = "a chat before a browser"
        self.chats += not fault
        if self.chats > _chat_limit(self.job):
            fault = "more than %d chats" % _chat_limit(self.job)
        if fault:
            _refuse(fault)
        loop, last, telling = asyncio.get_running_loop(), 0.0, None

        def hear(text, reasoning):
            nonlocal telling
            if telling is None or telling.done():
                telling = self._begin(self._call("__makers.hear(%d, %s, %s)" % (
                    message["id"], json.dumps(text), json.dumps(reasoning))))

        def heard(text, reasoning):     # on the thread of the request
            nonlocal last
            if time.monotonic() - last >= _HEAR_EVERY_S:
                last = time.monotonic()
                with contextlib.suppress(RuntimeError):     # the step is over, and the answer is still paid for
                    loop.call_soon_threadsafe(hear, text(), reasoning())

        self.chatting = True
        try:
            return await self._aside(self.host.chat, message["messages"], message["model"] == "repair",
                                     message.get("effort"), heard if message["stream"] else None)
        finally:
            self.chatting = False
            if telling:
                await asyncio.wait({telling})


def run_maker(engine, node, inp, on_cost):
    """Run one maker in its own browser."""
    host = _Host(engine, node, inp, on_cost)

    @engine.as_this_step
    def work():
        with browser_in_use(), browser_folder() as folder:
            return asyncio.run(_Step(engine, host, folder).run())
    out = on_own_thread(work, engine.cancelled)
    if out is None:
        engine.check_cancel()
    return out
