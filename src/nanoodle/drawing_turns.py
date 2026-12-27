"""Without a graphics chip Chromium draws on the processor, and one drawing keeps every core busy for up to a minute.
Several at once only share the cores, until all of them are over their time limit. So they take turns, those of all runs
in this process, in the order in which they were asked for.
"""

import contextlib
import threading

_LOCK = threading.Lock()
_LINE = []      # an Event for each drawing that is made or waits. The first one's is set


@contextlib.contextmanager
def my_turn(check_cancel):
    """Wait until the drawings before this one have ended. When ``check_cancel`` raises, the wait is over and the next
    one moves up."""
    mine = threading.Event()
    with _LOCK:
        _LINE.append(mine)
        _LINE[0].set()
    try:
        check_cancel()
        while not mine.wait(0.05):
            check_cancel()
        yield
    finally:
        with _LOCK:
            _LINE.remove(mine)
            if _LINE:
                _LINE[0].set()
