"""Paid requests that make one result together, sent one after another: the parts of a long text or a long recording. What
is paid for is kept until the step has its result, so after a stop, a lost connection or a failed part the next run sends
only the rest.
"""

import threading
import time
from functools import partial

from .errors import NanoodleError

# The most parts of one text or one recording.
MOST_PARTS = 40
# How long the answer to a part that is on its way is waited for once its step has ended, in seconds.
LAST_ANSWER_S = 120.0
# How often a step that waits for a part looks whether its run was stopped.
_LOOK_S = 0.05


class _Sending:
    """A part that is on its way. The engine tells it when its request goes out and which job it became."""

    def __init__(self, store, take, i, lingers):
        self.store, self.take, self.i = store, take, i
        self.lingers = lingers      # goes on for a while when its step has ended
        self.has_left = False       # from here on it may be paid for
        self.stopped = None         # when its step ended without it
        self.done = threading.Event()
        self.error = None

    @property
    def part(self):
        return self.take.parts[self.i]

    def is_given_up(self):
        return self.stopped is not None and not (
            self.lingers and time.monotonic() - self.stopped < LAST_ANSWER_S)

    def is_awaited(self):
        """Can only its answer bring what it paid for? A job can be asked for later."""
        return self.has_left and self.lingers and not self.part.job and not self.is_given_up()

    def became(self, job):
        with self.store._lock:
            if self.part.sending is self:
                self.part.job = job
                self.store._keep(self.take, self.i)

    def finish(self, answer, error):
        with self.store._lock:
            part = self.part
            if part.sending is self:
                if error is None:
                    part.answer, part.job = answer, None
                # Any other failure leaves the job to be asked for again.
                elif getattr(error, "code", None) in ("job-failed", "empty-result") or (
                        part.job and getattr(error, "status", None) in (404, 410)):
                    part.job = None
                part.sending = None
                self.store._keep(self.take, self.i)
            self.error = error
            self.store._arrived(self)
        self.done.set()


class _Part:
    """``job``: as the provider named it. ``answer``: as JSON has it. ``sending``: while it is on its way."""

    __slots__ = ("job", "answer", "sending")

    def __init__(self, job=None, answer=None):
        self.job, self.answer, self.sending = job, answer, None

    def is_paid(self):
        return self.answer is not None or bool(self.job)


class _Take:
    """What one run makes: the parts by their number, from 0."""

    def __init__(self, name):
        self.name, self.parts, self.users, self.is_finished = name, {}, 0, False

    def is_of_use(self):
        """Does it hold something that is paid for, or is that on its way?"""
        return any(part.is_paid() or (part.sending and part.sending.is_awaited()) for part in self.parts.values())


class PaidParts:
    """Where paid parts are kept, by a name that says exactly what was asked for. This one has them in memory. For parts
    that outlive the process see PartsFolder. Runs can share one: ``Workflow(..., parts=)``."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._left = False      # has a run ended with parts that a later one can use?
        self._takes = {}        # name -> [_Take, ...]
        self._on_way = set()

    @property
    def left(self) -> bool:
        """Are there parts that a later run can use? Those of a step that still runs count, because a program that ends
        now leaves them."""
        with self._lock:
            return self._left or any(take.is_of_use() for takes in self._takes.values() for take in takes)

    @property
    def sending(self) -> int:
        """How many parts of steps that have ended are still waited for, because they may be paid for."""
        with self._lock:
            return sum(one.stopped is not None and one.is_awaited() for one in self._on_way)

    def _open(self, name, shared):
        """The take of a run. One that an earlier run left unfinished comes first. Runs at the same time have one each,
        because each pays for a sound of its own; ``shared`` gives them the same."""
        with self._lock:
            takes = self._takes.setdefault(name, [])
            take = next((take for take in takes if shared or not take.users), None)
            if take is None:
                take = _Take(name)
                takes.append(take)
                self._prepare(take)
            take.users += 1
            return take

    def _close(self, take, finished):
        """The run needs the take no longer. ``finished``: its result is made, so the parts can go."""
        with self._lock:
            take.users -= 1
            take.is_finished = finished
            if finished:
                self._forget(take)
            elif take.is_of_use():
                self._left = True
            self._release_unused(take)

    def _forget(self, take):
        rest = [one for one in self._takes.get(take.name, ()) if one is not take]
        if rest:
            self._takes[take.name] = rest
        else:
            self._takes.pop(take.name, None)

    def _begin(self, take, i, lingers):
        """(the answer to a part, its _Sending when it has none yet, whether this caller has to send it)."""
        with self._lock:
            part = take.parts.setdefault(i, _Part())
            is_mine = part.answer is None and (not part.sending or part.sending.is_given_up())
            if is_mine:
                part.sending = _Sending(self, take, i, lingers)
                self._on_way.add(part.sending)
            return part.answer, part.sending, is_mine

    def _arrived(self, sending):
        self._on_way.discard(sending)
        self._release_unused(sending.take)

    def _release_unused(self, take):
        if not take.users and not any(part.sending for part in take.parts.values()):
            self._release(take)

    # What a store of another kind does. Each is called with the lock.

    def _prepare(self, take):
        """A new take begins."""

    def _keep(self, take, i):
        """A part has a job, an answer, or neither any more."""

    def _release(self, take):
        """No run uses the take, and nothing of it is on its way."""


def in_parts(engine, store, name, count, send, finish, *, shared=False, step=lambda i: None,
             is_last=lambda answer, i, replace: False):
    """Send ``count`` parts and make their result.

    ``name`` says what the parts are for: the step, its model and settings, and the text or the sound. ``shared``: may
    runs at the same time use the same parts? ``send(i, job)`` sends part ``i``, or waits for the ``job`` that it became,
    and gives its answer. ``finish(answers, replace)`` makes the result; ``replace(i, answer)`` keeps a better form of an
    answer. ``step(i)`` is told before a part goes out. ``is_last(answer, i, replace)``: is the rest of no use after it?
    """
    engine.check_cancel()
    take, answers, finished, i = store._open(name, shared), [], False, 0

    def replace(i, answer):
        with store._lock:
            take.parts[i].answer = answers[i] = answer
            store._keep(take, i)
    try:
        while i < count:
            engine.check_cancel()
            # A payment for one request at a time has to end with its step.
            answer, sending, is_mine = store._begin(take, i, lingers=not engine.pays_per_call())
            if is_mine:
                step(i)
                engine.on_own_thread(sending, partial(send, i, sending.part.job))
            if answer is None:
                _wait_for(engine, sending, is_mine, i, count)
                continue    # to its answer. When the run that sent it has stopped, it is this one's to send
            answers.append(answer)
            if is_last(answer, i, replace):
                break
            i += 1
        result = finish(answers, replace)
        finished = True
        return result
    finally:
        store._close(take, finished)


def _wait_for(engine, sending, is_mine, i, count):
    """Wait until a part has arrived or is given up. Raises when it failed."""
    try:
        while not sending.done.wait(_LOOK_S) and not sending.is_given_up():
            engine.check_cancel()
        engine.check_cancel()
    except NanoodleError:
        if is_mine:
            sending.stopped = time.monotonic()
        raise
    error = sending.error
    if error is None or (sending.stopped is not None and getattr(error, "code", None) in ("cancelled", "timeout")):
        return
    if count < 2 or not isinstance(error, NanoodleError):
        raise error
    told = NanoodleError("%s Part %d of %d failed. Run this step again: it sends only the parts that are missing."
                         % (error, i + 1, count))
    vars(told).update(vars(error))
    raise told from error
