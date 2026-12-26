"""Paid parts (paid_parts.py) in a folder, so that they outlive the process: a folder for each take, with a JSON file for
each part. Other executors do not read them.
"""

import atexit
import contextlib
import hashlib
import json
import os
import re
import shutil
import socket
import threading
import time
import uuid
import weakref
from collections.abc import Callable
from typing import Optional

from .paid_parts import PaidParts, _Part

_LOCK = "running"
# A take whose process gave no sign for this many seconds is free.
_SILENT_S = 30
# So long can another process need that found the same dead lock.
_RACE_S = 0.05

# The folders that this process uses.
_HELD, _HELD_LOCK = set(), threading.Lock()
_STORES = weakref.WeakSet()


@atexit.register
def _wait_for_answers():
    """A process that ends waits for the answers to parts that may be paid for."""
    for store in list(_STORES):
        store.wait()


def _is_running(lock):
    """Does a process still use the take with this lock?"""
    try:
        if time.time() - os.stat(lock).st_mtime > _SILENT_S:
            return False
        with open(lock, encoding="utf-8") as f:
            owner = json.load(f)
        pid, host = owner["pid"], owner["host"]
    except ValueError:
        return True     # just begun
    except (OSError, KeyError, TypeError):
        return False
    if host != socket.gethostname() or os.name == "nt":     # there, looking at a process can end it
        return True
    if pid == os.getpid():
        return False    # an earlier process with the same number, as in a container
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass
    return True


def _write_private(path, text, flags=os.O_TRUNC):
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | flags, 0o600), "w", encoding="utf-8") as f:
        f.write(text)


def _claim(folder):
    """Claim a take for this process. False when somebody uses it."""
    with _HELD_LOCK:
        if folder in _HELD:
            return False
        _HELD.add(folder)
    lock = os.path.join(folder, _LOCK)
    content = json.dumps({"pid": os.getpid(), "host": socket.gethostname(), "id": str(uuid.uuid4())})

    def take():
        try:
            _write_private(lock, content, os.O_EXCL)
            return True
        except FileExistsError:
            return False
    mine = False
    try:
        mine = take()
        if not mine and not _is_running(lock):
            with contextlib.suppress(FileNotFoundError):
                os.unlink(lock)
            mine = take()
            if mine:    # another process can have found the same dead lock, and removed this one instead
                time.sleep(_RACE_S)
                with open(lock, encoding="utf-8") as f:
                    mine = f.read() == content
        return mine
    except FileNotFoundError:
        return False
    finally:
        if not mine:
            _HELD.discard(folder)


def _read_parts(folder):
    parts = {}
    for name in os.listdir(folder):
        nth = re.fullmatch(r"part-([1-9]\d*)\.json", name, re.A)
        if nth:
            with contextlib.suppress(ValueError, TypeError, AttributeError):    # cut off: it is sent again
                with open(os.path.join(folder, name), encoding="utf-8") as f:
                    kept = json.load(f)
                parts[int(nth[1]) - 1] = _Part(kept.get("job"), kept.get("answer"))
    return parts


class PartsFolder(PaidParts):
    """``folder`` is made when the first part goes out, and removed again when it is empty. ``on_failure`` is told the
    error when parts cannot be kept there. They are then in memory only."""

    def __init__(self, folder: "str | os.PathLike", on_failure: Optional[Callable[[Exception], None]] = None) -> None:
        super().__init__()
        self.folder, self.failure = os.path.abspath(folder), None
        self._on_failure = on_failure
        self._made = None       # the topmost folder that had to be made for it
        self._in_folder = {}    # _Take -> (its folder, the Event that ends its sign of life)
        self._gave_up = False
        _STORES.add(self)

    def wait(self) -> None:
        """Wait for the parts of ended steps that may be paid for, two minutes at the most. An interruption ends this for
        good."""
        try:
            while not self._gave_up and self.sending:
                time.sleep(0.05)
        except BaseException:
            self.give_up()
            raise

    def give_up(self) -> None:
        """Let the process end without these answers."""
        self._gave_up = True

    @contextlib.contextmanager
    def _telling(self):
        try:
            yield
        except OSError as error:
            if self.failure is None:
                self.failure = error
                if self._on_failure:
                    self._on_failure(error)

    def _prepare(self, take):
        """Give the take a folder: one that an earlier run left, else a new one."""
        with self._telling():
            name = hashlib.sha256(take.name.encode("utf-8", "surrogatepass")).hexdigest()[:32]
            self._make_folder()
            old = [one for one in os.listdir(self.folder) if one.split("-")[0] == name]
            if any(self._use(take, one) for one in old):
                return
            number = 1
            while True:
                one, number = name if number == 1 else "%s-%d" % (name, number), number + 1
                if one not in old:
                    os.makedirs(os.path.join(self.folder, one), 0o700, exist_ok=True)
                    if self._use(take, one):
                        return

    def _make_folder(self):
        above, made = self.folder, None
        while not os.path.isdir(above):
            above, made = os.path.dirname(above), above
        os.makedirs(self.folder, 0o700, exist_ok=True)
        self._made = self._made or made

    def _use(self, take, name):
        folder = os.path.join(self.folder, name)
        if not _claim(folder):
            return False
        ended = threading.Event()
        self._in_folder[take] = folder, ended
        take.parts = _read_parts(folder)

        def give_sign():
            while not ended.wait(_SILENT_S / 6):
                with contextlib.suppress(OSError):
                    os.utime(os.path.join(folder, _LOCK))
        threading.Thread(target=give_sign, daemon=True).start()
        return True

    def _keep(self, take, i):
        if take not in self._in_folder:
            return
        part, path = take.parts[i], os.path.join(self._in_folder[take][0], "part-%d.json" % (i + 1))
        with self._telling():
            if not part.is_paid():
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(path)
                return
            _write_private(path + ".new", json.dumps({"job": part.job, "answer": part.answer}))
            os.replace(path + ".new", path)

    def _release(self, take):
        """Free what is unfinished, and remove what is not needed."""
        if take not in self._in_folder:
            return
        self._forget(take)       # the next run looks into the folder again, which another process may have used
        folder, ended = self._in_folder.pop(take)
        ended.set()
        with self._telling():
            try:
                if take.is_finished or not any(part.is_paid() for part in take.parts.values()):
                    shutil.rmtree(folder, ignore_errors=True)
                else:
                    os.unlink(os.path.join(folder, _LOCK))
            finally:
                _HELD.discard(folder)
        # The folders that were made for it go too. After a stop somebody may be saving there.
        top = self._made if take.is_finished and self._made else self.folder
        above = self.folder
        with contextlib.suppress(OSError):      # it is not empty
            while len(above) >= len(top):
                os.rmdir(above)
                above = os.path.dirname(above)
