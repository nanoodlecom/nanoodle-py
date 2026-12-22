"""Run one step at a time against NanoGPT: sending, paying, polling and stopping.

``Engine`` owns what every step shares. The requests themselves are put together
in chat_nodes, image_nodes and audio_nodes, and for video and 3D below. The
catalog is never fetched: endpoint choice is by node TYPE only.
"""

import atexit
import contextlib
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import warnings as _warnings
from functools import partial

from . import audio_nodes, billing, chat_nodes, content, image_nodes
from .audio_nodes import AUDIO_ENDPOINT, is_json_type
from .catalog import catalog_item
from .errors import NanoodleError
from .fields import chosen_option, choice_options, json_text, number_of
from .graph import MAX_FRAMES, REF_PORT_RE, VIEW_PORT_RE, display_name
from .lora import lora_params
from .media import GENERIC_MIMES, MEDIA_INLINE_MAX, MODEL_FILE_MIMES, MediaRef, as_url
from .requirements import IMG_INPUT_ROLES, check_step, lipsync_needs_portrait   # noqa: F401 - roles are public here
from .steps import (DONE, FAILED, WAITING, as_dict, failure_reason, first_text, job_status,
                    media_ports, model_of, prompt_of, text_field)
from .transport import (HttpBodyReadError, RequestNotSent, default_http, download_to_file, may_pass, origin_of,
                        send, shown_url, to_any_host, within_origin)
from .unset import is_unset
from .x402 import assert_payment_option, looks_like_result, parse_json, parse_nano_invoice

VIDEO_SUBMIT = "/api/generate-video"
VIDEO_STATUS = "/api/video/status"
# Image→3D usually lands in a couple of minutes. Stop polling at 25 minutes.
# A shorter timeouts["video"] still wins, so tests don't wait the full cap.
MODEL3D_DEADLINE_S = 25 * 60
# An answer can take many minutes, and one that is not waited for is paid and lost.
SUBMIT_TIMEOUT_S = 1800.0
# A job is given up on after this many failed status checks in a row.
MAX_POLL_FAILURES = 60
# Waits before the second and third try of something that is only read.
_READ_RETRY_DELAYS_S = (0.25, 1.0)

_FUNDS_RE = re.compile(r"insufficient|balance|funds|not enough|payment required", re.I)
_FUNDS_ON_5XX_RE = re.compile(r"(?:insufficient|not enough) (?:funds|balance|credits?)|payment required", re.I)
_CHALLENGE_PAGE_RE = re.compile(r"\s*<(?:!doctype\s+html|html)\b.*<title>\s*Vercel Security Checkpoint\s*</title>",
                                re.I | re.S)


def disclose(msg):
    """Tell the caller something about their own run. This can never fail the run.

    nanoodle-js discloses with process.emitWarning, which is advisory by construction. The
    Python twin of that is warnings.warn, which is NOT: under PYTHONWARNINGS=error or
    warnings.simplefilter("error") — the normal setting in a strict CI job or test suite —
    a warning is raised instead of printed. Raised inside a node, it was collected as that
    node's error and escalated to RunError, so telling the user about a trim KILLED the run
    that the trim exists to save. A report must never cost more than what it reports.

    So: warn (a filter, a logging bridge and assertWarns all keep working), and if the
    warning is configured to raise, catch it and put the same sentence on stderr instead.
    The disclosure is never lost, and neither is the run. The progress-event channels —
    ``prompt-trimmed`` / ``node-note`` and ``result.prompt_trims`` — are unaffected either way.
    """
    try:
        _warnings.warn(msg, RuntimeWarning, stacklevel=3)
    except Exception:   # noqa: BLE001 - warnings-as-errors must not fail a run
        try:
            print("nanoodle: %s" % msg, file=sys.stderr)
        except Exception:   # noqa: BLE001 - a closed stderr must not fail a run either
            pass


def user_agent():
    from . import __version__   # set after this module has loaded
    return "nanoodle-py/" + __version__


class NodeCancelled(NanoodleError):
    """The run or this step was stopped, by its time limit (code "timeout") or by the caller."""

    code = "cancelled"


class _X402CompletionError(NanoodleError):
    code = "x402"

    def __init__(self, invoice, response, detail):
        self.response = response
        self.payment_id = invoice["paymentId"]
        self.status_url = invoice.get("statusUrl")
        recovery = self.status_url or invoice.get("completeUrl") or "the original payment status"
        super().__init__(f"NanoGPT x402 completion {detail} (HTTP {response.status}). "
                         f"Payment {self.payment_id} was sent. Check {recovery} before paying again.")


def _x402_completion_response(resp, invoice, request_path):
    """Return the replayed result or allow a retry on a positive receipt only."""
    mime = (resp.header("content-type") or "").split(";", 1)[0].strip().lower()
    try:
        body = resp.body
    except HttpBodyReadError as exc:
        raise _X402CompletionError(invoice, resp, "returned an unreadable response") from exc

    speech = request_path.endswith(AUDIO_ENDPOINT)
    if speech and (mime.startswith("audio/") or mime in GENERIC_MIMES):
        if body:
            return resp
        raise _X402CompletionError(invoice, resp, "returned empty audio")
    if not is_json_type(mime):
        raise _X402CompletionError(invoice, resp, "returned an unsupported content type")

    receipt = parse_json(body)
    if not isinstance(receipt, dict):
        raise _X402CompletionError(invoice, resp, "returned no readable JSON receipt")
    if "paymentId" in receipt and receipt["paymentId"] != invoice["paymentId"]:
        raise _X402CompletionError(invoice, resp, "returned a receipt for a different payment")
    if receipt.get("error") is None:
        if looks_like_result(receipt):
            return resp
        # Audio and video submissions also accept `id` as their provider job ID.
        job_id = receipt.get("id")
        if ((speech or request_path.endswith(VIDEO_SUBMIT)) and "paymentId" not in receipt
                and isinstance(job_id, str) and job_id and job_id != invoice["paymentId"]):
            return resp
        if receipt.get("status") == "completed":
            return None
    raise _X402CompletionError(invoice, resp, "returned neither a result nor a confirmed settlement receipt")


# ---- money-critical sections -----------------------------------------------
# Pool workers are DAEMON threads (workflow._DaemonPool), so a node the run
# deadline abandoned cannot hold interpreter exit. A daemon thread is frozen at
# finalization, which is fine for a poll loop and NOT fine in the middle of a
# wallet callback or the request a settled deposit already paid for. Those two
# spans mark themselves money-critical, and exit waits a short, bounded time for
# them. The trade-off is explicit: exit waits at most EXIT_MONEY_GRACE seconds,
# then goes anyway. The request bytes are already on the wire by then; only its
# reply is lost, and an abandoned run discards that reply in any case.
EXIT_MONEY_GRACE = 5.0

_MONEY = threading.Condition()
_MONEY_INFLIGHT = [0]


class _money_critical(object):
    """Context manager: 'this thread is moving money, do not exit under it'."""

    def __enter__(self):
        with _MONEY:
            _MONEY_INFLIGHT[0] += 1
        return self

    def __exit__(self, *exc):
        with _MONEY:
            _MONEY_INFLIGHT[0] -= 1
            _MONEY.notify_all()
        return False


def _wait_for_money_in_flight(timeout=EXIT_MONEY_GRACE):
    """Block until no money-critical section is running, or the grace runs out.

    Returns True when the sections finished. Registered as an atexit hook:
    atexit callbacks run BEFORE daemon threads are frozen.
    """
    end = time.monotonic() + timeout
    with _MONEY:
        while _MONEY_INFLIGHT[0] > 0:
            left = end - time.monotonic()
            if left <= 0:
                return False
            _MONEY.wait(left)
    return True


atexit.register(_wait_for_money_in_flight)


class Engine(object):
    def __init__(self, api_key, base_url, http, poll_intervals=None, timeouts=None,
                 on_progress=None, payment=None, max_poll_failures=MAX_POLL_FAILURES):
        self._api_key = api_key
        assert_payment_option(payment)  # a callback or nothing — never a seed/private key
        self._payment = payment
        self.base_url = (base_url or "https://nano-gpt.com").rstrip("/")
        self.http = http
        pi = poll_intervals or {}
        to = timeouts or {}
        self.poll_video = pi.get("video", 5.0)
        self.poll_audio = pi.get("audio", 3.0)
        self.poll_x402 = pi.get("x402", 3.0)
        # video: no default deadline — NanoGPT jobs keep running server-side and long
        # renders routinely exceed 10 min. Pass timeouts={"video": N} (seconds) to cap
        # a headless/CI run. None means wait forever (cancel/run deadline still apply).
        self.timeout_video = to["video"] if "video" in to else None
        self.timeout_audio = to.get("audio", 300.0)
        self.http_timeout = to.get("http", 120.0)     # polls and downloads
        # Requests that can bill. A caller's own "http" limit covers them too, as it always did.
        self.submit_timeout = to.get("submit", to.get("http", SUBMIT_TIMEOUT_S))
        self.max_poll_failures = max_poll_failures
        # Socket budget for the one request a SETTLED x402 deposit has already
        # paid for, when the run that ordered it is already abandoned. It must
        # be long enough for that request to reach the API, and short enough
        # that it never re-creates the process hang this module removes.
        self.redeem_grace = to.get("redeem", 15.0)
        self.on_progress = on_progress
        # Set by Workflow._execute when a run-level timeout is active so local
        # media / long poll loops can stop promptly.
        self._deadline = None          # time.monotonic() absolute, or None
        self._timeout_secs = None      # original timeout for error messages
        # Latched by cancel() / the deadline. Poll loops wait on it instead of
        # time.sleep(), so an abandoned node wakes in milliseconds and its
        # thread can die. Without it the non-daemon pool threads keep polling
        # and the interpreter's atexit thread-join hangs the whole process.
        self._cancel = threading.Event()
        self._stop_error = None        # why, as the NodeCancelled every open step reports
        # x402 deposits this engine asked the wallet to send. Money that left
        # the wallet must stay traceable even when the worker thread that sent
        # it is abandoned, so the record lives on the engine, not in the
        # worker's exception.
        self._payments = []
        self._payments_lock = threading.Lock()
        # node id -> the provider's job id for an async video, 3D or audio
        # step. The submit is the charge: once it returns, the job runs and
        # bills on NanoGPT's side whatever happens here, so a timed-out or
        # abandoned step must still say which job it started.
        self._run_ids = {}
        # node id -> requests sent that can bill and have reported no price (yet).
        self._unpriced = {}
        # What steps left out of their requests (RunResult.notices).
        self.notices = []
        # Which node the calling thread is executing, and that step's own time limit.
        self._tls = threading.local()
        # opt-in raw model catalogs (Workflow(catalog=...)) — data only, never fetched.
        # decide reads chat[].decision_input for a decision model's image limits.
        self.catalog = None

    def set_run_deadline(self, deadline, timeout_secs=None):
        self._deadline = deadline
        self._timeout_secs = timeout_secs

    def timed_out(self):
        return NodeCancelled("run timed out after %ss" % self._timeout_secs, code="timeout")

    @contextlib.contextmanager
    def step_limit(self, deadline, error):
        """Give the calling thread's step its own deadline; ``error`` says it passed.

        Everything that waits asks _deadline_now(), so the nearer of the run's
        and the step's deadline always applies. The scheduler gives up on the
        step by itself, so this only has to stop the thread soon after.
        """
        self._tls.limit = (deadline, error) if deadline is not None else None
        try:
            yield
        finally:
            self._tls.limit = None

    def _step_limit_now(self):
        return getattr(self._tls, "limit", None)

    def _deadline_now(self):
        """The nearest deadline for the calling thread (time.monotonic()), or None."""
        limit = self._step_limit_now()
        if limit is None:
            return self._deadline
        return limit[0] if self._deadline is None else min(limit[0], self._deadline)

    def cancel(self, error=None):
        """Abandon every in-flight node now. Poll loops and interruptible sleeps
        wake immediately. ``error`` says why; the scheduler passes it.

        The payments lock is held while the flag latches. _record_payment takes
        the same lock and re-checks the flag under it, so once cancel() returns
        no NEW deposit can ever be recorded. Every deposit that will ever exist
        is therefore already visible to the caller that just cancelled.
        """
        with self._payments_lock:
            self._stop_error = self._stop_error or error
            self._cancel.set()

    def cancelled(self):
        """True once the run is cancelled or a deadline has passed.

        The deadline latches the event, so a thread already blocked in
        ``sleep()`` wakes on the next slice instead of the next poll timeout.
        A step's own deadline stops only the thread that runs the step.
        With no deadline and no cancel this is always False.
        """
        if self._cancel.is_set():
            return True
        now = None if self._deadline_now() is None else time.monotonic()
        if self._deadline is not None and now >= self._deadline:
            self._cancel.set()
            return True
        limit = self._step_limit_now()
        return limit is not None and now >= limit[0]

    def check_cancel(self):
        """Raise if the run is cancelled. Safe no-op when no deadline is set."""
        if not self.cancelled():
            return
        if self._cancel.is_set():
            error = self._stop_error or (
                self.timed_out() if self._timeout_secs is not None else NodeCancelled("run cancelled"))
        else:
            error = self._step_limit_now()[1]
        # A new exception each time: many threads raise it.
        raise NodeCancelled(str(error), code=error.code)

    def sleep(self, seconds):
        """Sleep, but wake early when the run is cancelled or the deadline passes.

        Always wait on the event, including without a deadline, so an explicit
        cancel or Ctrl-C wakes a sleeping poll promptly.
        """
        if seconds is None or seconds <= 0:
            return
        deadline = self._deadline_now()
        if deadline is not None:
            # cap the wait at the remaining deadline so the caller re-checks
            # promptly even if nobody calls cancel()
            seconds = min(seconds, max(0.0, deadline - time.monotonic()))
        self._cancel.wait(seconds)

    def _timeout_now(self, limit):
        """``limit`` (seconds or None) for the next request, clamped to the nearest deadline.

        Without a deadline this is the limit, unchanged. With one it never
        exceeds the time left, so an abandoned node cannot block inside a
        single read.
        """
        deadline = self._deadline_now()
        if deadline is None:
            return limit
        self.check_cancel()
        left = max(0.05, deadline - time.monotonic())
        return left if limit is None else min(limit, left)

    def _redeem_timeout(self):
        """Socket timeout for the request a SETTLED deposit already paid for.

        Two rules meet here and both must hold:

        - The user's XNO is gone, so this request must go out and be given a
          real chance to land. The run deadline must not cancel it.
        - It runs on a worker the run may already have abandoned, so it must
          not block for the full submit_timeout. Measured, when that was 120 s:
          it did, and that put the process hang back at 120 s instead of 600 s.

        So it gets whatever the run has left, never less than ``redeem_grace``
        and never more than ``submit_timeout``. Exactly, with the defaults:

        - no deadline (``run()`` with no ``timeout=``): submit_timeout, 1800 s.
        - live run, 60 s of deadline left: 60 s.
        - live run, less than 15 s left: redeem_grace, 15 s.
        - cancelled, or the deadline has passed: redeem_grace, 15 s.

        A run WITH a deadline can therefore get less than submit_timeout here.
        That is deliberate: the run dies at its deadline whatever this one call
        does, and redeem_grace is the floor that still lets the request land.
        On an abandoned run redeem_grace is also what bounds process exit.
        """
        deadline = self._deadline_now()
        if deadline is None and not self._cancel.is_set():
            return self.submit_timeout
        left = 0.0
        if deadline is not None and not self._cancel.is_set():
            left = max(0.0, deadline - time.monotonic())
        left = max(self.redeem_grace, left)
        return left if self.submit_timeout is None else min(self.submit_timeout, left)

    # ---- x402 payment ledger ------------------------------------------------

    def payments(self):
        """Every x402 deposit this engine asked the wallet to send, oldest first.

        Each entry is a dict: node_id, payment_id, amount, pay_to, explorer_url,
        trace (one human-readable line), status, send_error and redeemed.

        ``status`` is the money fact, and the three values are different states:

        - ``"sending"`` — the wallet callback was entered and has not returned.
          Whether XNO left is not known yet.
        - ``"sent"`` — the callback returned without raising. Money moved.
        - ``"failed"`` — the callback raised. The send outcome is unknown:
          a wallet can broadcast before raising. ``send_error`` carries the reason.

        ``redeemed`` is True once the request the deposit paid for came back
        with a 2xx. Any other status leaves it False: the XNO is gone and the
        caller got nothing for it, so the payment id belongs in the node's
        error message next to the API's own message.
        """
        with self._payments_lock:
            return [dict(p) for p in self._payments]

    def note_run_id(self, node, run_id):
        """Record and announce the job id a paid async submit returned."""
        with self._payments_lock:
            self._run_ids[node.id] = str(run_id)
        self._progress({"type": "node-run-id", "node_id": node.id,
                        "name": display_name(node), "run_id": str(run_id)})

    def note_poll(self, node, run_id, status, seconds, **extra):
        """Announce one look at a running job. ``elapsed`` (seconds) predates ``elapsed_ms``."""
        self._progress({"type": "poll", "node_id": node.id, "name": display_name(node), "status": status,
                        **extra, "elapsed": seconds, "elapsed_ms": int(seconds * 1000), "run_id": str(run_id)})

    def run_ids(self):
        """node id -> job id of every async job this engine submitted."""
        with self._payments_lock:
            return dict(self._run_ids)

    def unpriced_requests(self):
        """How many requests that can bill were sent without a price coming back.
        While this is not 0 the run's cost is a lower bound."""
        with self._payments_lock:
            return sum(self._unpriced.values())

    def _count_unpriced(self, step):
        nid = getattr(self._tls, "node_id", None)
        self._unpriced[nid] = max(0, self._unpriced.get(nid, 0) + step)

    def unredeemed_payments(self):
        """Deposits whose request never returned a result — any send status.

        A failed callback is reported too: it may have broadcast before raising,
        so callers need the payment id to verify before attempting another send.
        """
        return [p for p in self.payments() if not p["redeemed"]]

    def _record_payment(self, invoice, trace):
        """Open a ledger entry, BEFORE the callback and atomically with cancel.

        Written before the callback because the worker thread can be abandoned
        at any point after this line, and its exception then reaches nobody, so
        the payment id has to live on the engine. It starts at "sending": no
        money has moved yet, and the entry must never claim otherwise.

        The cancel check sits INSIDE the lock that cancel() takes. That closes
        the race where a worker clears check_cancel() microseconds before
        Workflow calls cancel() and then records a deposit that no sweep and no
        result snapshot could see.
        """
        record = {"node_id": getattr(self._tls, "node_id", None),
                  "payment_id": invoice["paymentId"],
                  "amount": invoice.get("amount") or invoice.get("amountRaw"),
                  "pay_to": invoice.get("payTo"),
                  "explorer_url": invoice.get("explorerUrl") or invoice.get("statusUrl"),
                  "trace": trace,
                  "status": "sending",
                  "send_error": None,
                  "redeemed": False}
        with self._payments_lock:
            self.check_cancel()
            self._payments.append(record)
        return record

    def _mark_sent(self, record):
        """The wallet callback returned. Only now did money really move."""
        with self._payments_lock:
            record["status"] = "sent"

    def _mark_send_failed(self, record, exc):
        """The callback raised; whether it broadcast a deposit is unknown."""
        with self._payments_lock:
            record["status"] = "failed"
            record["send_error"] = str(exc) or exc.__class__.__name__

    def _mark_redeemed(self, record):
        if record is None:
            return
        with self._payments_lock:
            record["redeemed"] = True

    def local_fetcher(self):
        """Adapter for local_media: callable(url) -> bytes (drops content-type).

        Local media ops run INSIDE the run, so their downloads obey the run
        deadline.
        """
        def fetch(url):
            data, _ctype = self.fetch_media(url, run_bound=True)
            return data
        return fetch

    def _local_opts(self):
        """Shared kwargs for local_media ops (fetcher + cancel/deadline)."""
        return {
            "fetcher": self.local_fetcher(),
            "cancel_check": self.check_cancel,
            "deadline": self._deadline_now(),
        }

    # ---- transport helpers -------------------------------------------------

    def _auth_headers(self):
        return {"User-Agent": user_agent(), **self._key_headers()}

    def _key_headers(self):
        # Every keyed JSON call carries BOTH headers. The key must never be
        # logged or echoed into error messages. Keyless with a payment
        # callback opts into accountless x402 invoices instead.
        if self._api_key:
            return {"Authorization": "Bearer " + self._api_key,
                    "x-api-key": self._api_key}
        if self._payment is not None:
            return {"x-x402": "true"}
        return {"Authorization": "Bearer ", "x-api-key": ""}

    def _paid_send(self, method, url, headers, body):
        """Send a request, settling HTTP 402 via x402 when running keyless with a
        payment callback: parse the Nano invoice → callback sends XNO (its own
        wallet/signer — this library never touches funds) → poll the complete
        URL until the deposit is seen → return the replayed result, or re-send
        the original request stamped with the settled payment id. Each API call
        pays at most once; a second 402 after settling is an error, never a
        second send."""
        timeout = self._timeout_now(self.submit_timeout)
        with self._payments_lock:
            # Under the lock cancel() takes: once a run stopped, no request that
            # its report does not know about can still go out.
            self.check_cancel()
            self._count_unpriced(+1)
        try:
            resp = self._send_keyed(method, url, headers, body, timeout)
        except RequestNotSent:
            with self._payments_lock:
                self._count_unpriced(-1)
            raise
        except NanoodleError as error:
            if error.code != "timeout" or isinstance(error, NodeCancelled):
                raise
            raise NanoodleError("%s — the request may have been billed; it was not sent again" % error,
                                code="timeout") from None
        if resp.status != 402 or self._payment is None or self._api_key:
            return resp
        settled = self._settle_402(resp, urllib.parse.urlsplit(url).path)
        record = settled.get("record")
        if settled.get("response") is not None:
            self._mark_redeemed(record)
            return settled["response"]  # complete replayed the stored request
        retry_headers = dict(headers)
        retry_headers["x-x402-payment-id"] = settled["paymentId"]
        # The deposit is settled: real XNO has left the wallet and the API owes
        # this request. The run deadline governs work the run MAY abandon, so it
        # must not cancel the one request the user already paid for. It gets its
        # own budget, independent of the deadline — but a BOUNDED one, see
        # _redeem_timeout: an unbounded budget here re-created the process hang.
        with _money_critical():
            resp2 = self._send_keyed(method, url, retry_headers, body, self._redeem_timeout())
        if resp2.status == 402:
            raise NanoodleError(
                "payment %s settled, but the API still answered 402 on retry — check %s "
                "before paying again" % (settled["paymentId"], settled.get("statusUrl") or "the payment status"),
                code="x402", status=402)
        # Only a 2xx redeems the deposit. On a 500 (or any other error status)
        # the XNO is gone and the caller got nothing for it, so the deposit
        # stays unredeemed and Workflow names it in the node error next to the
        # API's own message. Marking it redeemed here hid the payment id from
        # the one sentence the user actually reads.
        if 200 <= resp2.status < 300:
            self._mark_redeemed(record)
        return resp2

    def _settle_402(self, resp, request_path):
        body = parse_json(resp.text())
        invoice = parse_nano_invoice(body, self.base_url) if body else None
        if not invoice or not invoice.get("paymentId") or not invoice.get("completeUrl"):
            raise NanoodleError(
                "payment required, but the 402 response offered no usable Nano option"
                + (" — " + resp.text()[:200] if body else ""), code="x402", status=402)
        if not re.fullmatch(r"[0-9]+", invoice.get("amountRaw") or "") or not int(invoice["amountRaw"]):
            raise NanoodleError("payment required, but the Nano invoice has no positive integer raw amount", code="x402")
        if invoice.get("expiresAt") is not None and invoice["expiresAt"] <= time.time() * 1000:
            raise NanoodleError("payment window expired before the wallet callback — no send attempted",
                                code="x402-expired")
        trace = ("(payment %s, %s to %s) — check %s"
                 % (invoice["paymentId"], invoice.get("amount") or invoice.get("amountRaw"),
                    invoice.get("payTo"),
                    invoice.get("explorerUrl") or invoice.get("statusUrl")))
        # Never start a NEW deposit on a run that is already abandoned: nothing
        # would ever redeem it. This closes the window before money moves.
        # _record_payment re-checks under the cancel lock.
        self.check_cancel()
        record = self._record_payment(invoice, trace)   # status "sending"
        # The callback does the actual XNO send. Mark the entry "sent" only
        # after it RETURNS. If it raises, it may have broadcast before losing
        # its connection; keep the attempt traceable without claiming no send.
        with _money_critical():
            try:
                self._payment(invoice)
            except BaseException as exc:   # noqa: BLE001 - re-raised below
                self._mark_send_failed(record, exc)
                raise
            self._mark_sent(record)
        # The complete endpoint doubles as the poll: 402 = not seen on-chain yet.
        deadline = (invoice["expiresAt"] / 1000.0) if invoice.get("expiresAt") else time.time() + 15 * 60
        while True:
            # A run deadline outranks the payment window. Stop here rather than
            # poll for 15 more minutes on a run whose result is already
            # discarded. Name the payment so a sent deposit stays traceable —
            # this check is FIRST so its message beats the generic cancel
            # message that _timeout_now() would raise below.
            if self.cancelled():
                raise NodeCancelled(
                    "run cancelled before the Nano deposit was detected " + trace)
            cr = self._send_keyed("POST", invoice["completeUrl"],
                                  {"Content-Type": "application/json", "x-x402": "true"},
                                  "{}", self._timeout_now(self.http_timeout))
            if 200 <= cr.status < 300:
                replay = _x402_completion_response(cr, invoice, request_path)
                return {"paymentId": invoice["paymentId"], "statusUrl": invoice.get("statusUrl"),
                        "record": record, "response": replay}
            if cr.status != 402:
                self._raise_http(cr)
            if time.time() >= deadline:
                raise NanoodleError(
                    "payment window expired before the Nano deposit was detected " + trace, code="x402-expired")
            self.sleep(self.poll_x402)   # wakes early on cancel/deadline

    def _send_keyed(self, method, url, headers, body=None, timeout=None):
        """Every request that carries the key or a payment: it never leaves the host it was meant for."""
        return send(self.http, method, url, headers, body, timeout, may_follow=within_origin)

    def _raise_http(self, resp):
        try:
            body = resp.text()
        except HttpBodyReadError:
            body = ""
        status = resp.status
        if status == 403 and (resp.header("x-vercel-mitigated") == "challenge" or _CHALLENGE_PAGE_RE.match(body)):
            raise NanoodleError("NanoGPT's automated traffic protection challenged this request (HTTP 403).",
                                code="blocked", status=status)
        if status in (401, 403):
            raise NanoodleError("API key rejected (HTTP %d) — check your NanoGPT key / NANOGPT_API_KEY" % status,
                                code="auth", status=status)
        # Some models report an empty balance with another status. A server error
        # must say so in full: "load balancer" is not a balance.
        if status == 402 or (_FUNDS_RE if status < 500 else _FUNDS_ON_5XX_RE).search(body):
            raise NanoodleError("out of balance — this run needs more credit. "
                                "Top up at nano-gpt.com, then run again.", code="funds", status=status)
        raise NanoodleError("%d: %s" % (status, body[:160]), code="http", status=status)

    def _post(self, path, content_type, body):
        """POST a generation once. Nothing here may send it a second time."""
        resp = self._paid_send("POST", self.base_url + path,
                               {**self._auth_headers(), "Content-Type": content_type}, body)
        if not (200 <= resp.status < 300):
            self._note_refusal(resp)
            self._raise_http(resp)
        return resp

    def _note_refusal(self, resp):
        """What an error answer to a paid request says about money. A price in its
        headers was charged. Without one, only the statuses that refuse a request
        before any work is done are known to be free."""
        usd, balance = billing.cost_from_headers(resp)
        on_reply = getattr(self._tls, "on_reply", None)
        if usd is not None and on_reply:
            on_reply(usd, balance)
        elif resp.status in (401, 402, 403, 404):
            with self._payments_lock:
                self._count_unpriced(-1)

    def _post_json(self, path, body):
        payload = json_text(body)
        try:
            size = len(payload) if payload.isascii() else len(payload.encode("utf-8"))
        except UnicodeEncodeError:      # half a surrogate pair, which only an escape can carry
            payload = json.dumps(json.loads(payload))
            size = len(payload)
        if size > MEDIA_INLINE_MAX:
            raise NanoodleError(
                "the request is too large (~4 MB limit) — nanoodle sends media "
                "inline rather than uploading it; use smaller/shorter media", code="body-too-large")
        return self._post(path, "application/json", payload)

    def together(self, calls):
        """Make independent paid calls at the same time and return their results in
        order. All of them are waited for, so that when one fails the bill of the
        others is still counted; then the first failure is raised."""
        results, errors = [None] * len(calls), [None] * len(calls)
        step = dict(vars(self._tls))

        def call(i):
            vars(self._tls).update(step)
            try:
                results[i] = calls[i]()
            except BaseException as error:   # noqa: BLE001 - raised below, on the step's own thread
                errors[i] = error

        # Daemons, like the run's own workers: an abandoned call must not hold up exit.
        others = [threading.Thread(target=call, args=(i,), daemon=True) for i in range(1, len(calls))]
        for thread in others:
            thread.start()
        call(0)
        for thread in others:
            thread.join()
        for error in errors:
            if error is not None:
                raise error
        return results

    def _poll_time_left(self, deadline):
        remaining = deadline - time.monotonic()
        self.check_cancel()
        return remaining

    def _poll_statuses(self, path, interval, deadline, job=None):
        """Yield status objects until the poll budget is spent or the run is cancelled.

        A check that fails says nothing about the job, which was paid for and
        goes on, so it is made again; only a long row of failures ends the wait.
        """
        nearest = self._deadline_now()
        if nearest is not None:
            deadline = min(deadline, nearest)
        url = self.base_url + path
        failures = 0
        while (remaining := self._poll_time_left(deadline)) > 0:
            self.sleep(min(interval or 0, remaining))
            remaining = self._poll_time_left(deadline)
            if remaining <= 0:
                return
            timeout = self.http_timeout
            if deadline != float("inf"):
                timeout = remaining if timeout is None else min(timeout, remaining)
            answer = self._poll_once(url, timeout, job)
            # A socket timeout can be per read, and custom transports can return late.
            if self._poll_time_left(deadline) <= 0:
                return
            if answer is not None:
                failures = 0
                yield answer
                continue
            failures += 1
            if failures >= self.max_poll_failures:
                raise NanoodleError("gave up after %d failed status checks in a row — NanoGPT job %s "
                                    "may still finish and bill" % (failures, job), code="poll-timeout")

    def _poll_once(self, url, timeout, job):
        """One status check: the status object, or None when the check failed."""
        try:
            resp = self._send_keyed("GET", url, self._auth_headers(), timeout=timeout)
            if 400 <= resp.status < 500 and not may_pass(resp.status):
                self._raise_http(resp)
            value = json.loads(resp.text()) if 200 <= resp.status < 300 else None
        except NodeCancelled:
            raise
        except NanoodleError as error:
            if error.status is None or error.code == "redirect":
                return None
            raise NanoodleError("%s (status check of NanoGPT job %s)" % (error, job),
                                code=error.code, status=error.status) from None
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    def poll_job(self, path, interval, limit, job, what):
        """Yield (answer, status word, seconds waited) until the caller has seen the end of the
        job. ``limit`` is in seconds, None for none; past it the step fails naming the job."""
        started = time.monotonic()
        deadline = float("inf") if limit is None else started + limit
        unknown = 0
        for answer in self._poll_statuses(path, interval, deadline, job):
            status = job_status(answer)
            yield answer, status, time.monotonic() - started
            unknown = 0 if status in WAITING else unknown + 1
            if unknown >= self.max_poll_failures:
                raise NanoodleError("gave up after %d unknown statuses in a row (%s) — NanoGPT job %s "
                                    "may still finish and bill" % (unknown, status or "none", job), code="poll-timeout")
        # Out of the poll budget, unless it is the run or the step that ran out of time.
        self.check_cancel()
        raise NanoodleError("%s timed out (%d s) — NanoGPT job %s may still finish and bill"
                            % (what, limit, job), code="timeout")

    def fetch_media(self, url, run_bound=False):
        """Download bytes of an https media URL (no auth headers — provider CDNs).

        The run deadline governs work the RUN is still doing, never a caller who
        asks a returned MediaRef for its bytes. Those are different lifetimes:
        every MediaRef carries this method as its lazy fetcher (``_media_ref``)
        and the caller may call it long after ``run()`` returned, or after a
        SIBLING lane timed out and cancelled the engine. So the default is
        deadline-free. Fetches the run itself makes pass run_bound=True and stop
        with the run.
        """
        resp = self._read_public(url, run_bound)
        if not (200 <= resp.status < 300):
            raise NanoodleError("could not download media (%d)" % resp.status, code="download", status=resp.status)
        return resp.body, resp.header("content-type") or ""

    def _read(self, ask, run_bound):
        """``ask(timeout)`` for a file. Reading bills nothing, so a passing failure is tried again."""
        for delay in (*_READ_RETRY_DELAYS_S, None):
            timeout = self._timeout_now(self.http_timeout) if run_bound else self.http_timeout
            try:
                resp = ask(timeout)
                if delay is None or not (may_pass(resp.status) or (resp.status < 300 and not resp.complete)):
                    return resp
            except NodeCancelled:
                raise
            except NanoodleError as error:
                if error.code == "redirect":
                    raise
                if delay is None:
                    raise NanoodleError(str(error), code="download") from None
            (self.sleep if run_bound else time.sleep)(delay)

    def _read_public(self, url, run_bound):
        """Any host's file, asked for without credentials."""
        headers = {"User-Agent": user_agent()}
        return self._read(lambda timeout: send(self.http, "GET", url, headers, None, timeout,
                                               may_follow=to_any_host), run_bound)

    def read_media(self, url):
        """(mime or None, bytes) of public media the run needs inline."""
        if origin_of(url) is None:
            raise NanoodleError("media must be a data: or http(s) URL", code="invalid-input")
        return content.media_of(self._read_public(url, True), url)

    def fit_image(self, node, url):
        """An image that fits into a request: inline ones over the limit are made smaller."""
        from .inline_images import fit_image_inline
        fitted = fit_image_inline(url, self.check_cancel)
        if fitted is not url:
            self.note(node, "an image was made smaller to fit the ~4 MB send limit")
        return fitted

    def note(self, node, message):
        """Say that a request differs from what the graph asks for."""
        self._progress({"type": "node-note", "node_id": node.id, "name": display_name(node), "message": message})
        disclose("node %s: %s" % (node.id, message))

    def input_dropped(self, node, message):
        """Say, also in the result, that wired media is left out because the model does not take it."""
        self.notices.append({"code": "input-dropped", "message": message,
                             "node_id": node.id, "name": display_name(node)})
        self.note(node, message)

    def download_media(self, url, path, run_bound=False):
        """Stream an https media URL to a local file (fetch_media's disk twin).

        Same lifetime rules as fetch_media — deadline-free by default, since a
        caller saving a returned MediaRef may do so long after run() — but the
        body streams to disk in chunks with retries and lands atomically, so
        a completed generation's output is not lost to one flaky CDN read.
        Returns the response content type.
        """
        timeout = self._timeout_now(self.http_timeout) if run_bound else self.http_timeout
        return download_to_file(url, path, headers={"User-Agent": user_agent()},
                                timeout=timeout)

    def _media_ref(self, url, mime=None):
        # An injected HTTP transport must also own saves. Only the default
        # transport can stream directly through urllib.
        return MediaRef(url, mime=mime, fetcher=self.fetch_media,
                        downloader=self.download_media if self.http is default_http else None)

    def resolve_content_url(self, url):
        """A media link anybody can open. NanoGPT's own content paths need the key, so
        they are fetched here (see content.py); every other link comes back as it is."""
        if not isinstance(url, str) or not url:
            return url
        # On the API host only Authorization is needed, so x-api-key is not sent.
        headers = {k: v for k, v in self._auth_headers().items() if k.lower() != "x-api-key"}

        def read(link):
            try:
                return self._read(lambda timeout: self.http("GET", link, headers=headers, timeout=timeout), True)
            except NodeCancelled:
                raise
            except Exception:
                # Transport errors may contain signed URLs or credentials.
                raise NanoodleError("could not fetch provider media %s" % shown_url(link), code="download") from None
        return content.resolve(url, self.base_url, read)

    # ---- cost ---------------------------------------------------------------

    _cost_from_json = staticmethod(billing.cost_from_json)
    _cost_from_headers = staticmethod(billing.cost_from_headers)

    _cost_with_headers = staticmethod(billing.cost_of)

    def _billed_json(self, resp, on_cost, *, usage_cost=False):
        """Record a billed response once, even if its JSON cannot be decoded."""
        pricing = None
        try:
            body = json.loads(resp.text())
            pricing = body
            if usage_cost and isinstance(body, dict):
                cost = as_dict(body.get("usage")).get("cost")
                if isinstance(cost, (int, float)) and not isinstance(cost, bool):
                    pricing = dict(body, cost=cost)
            return body
        except ValueError:
            raise NanoodleError("the answer is not readable JSON", code="empty-result") from None
        finally:
            on_cost(*billing.cost_of(pricing, resp))

    # ---- progress ----------------------------------------------------------

    def _progress(self, evt):
        if self.on_progress:
            try:
                self.on_progress(evt)
            except Exception:
                pass  # a broken progress callback must never kill the run

    # ---- node dispatch -----------------------------------------------------

    def run_node(self, node, inp, on_cost):
        """Execute one node. ``inp`` = declared/dynamic port values; field
        overrides are already merged into node.fields by the workflow layer.
        Returns the node's out dict (primary output under its port name)."""
        fn = _EXECUTORS.get(node.type)
        if fn is None:
            raise NanoodleError("node type %r cannot be executed" % node.type, code="unknown-node-type")
        check_step(node, [port for port, value in inp.items() if value], catalog=self.catalog)

        def on_reply(usd, balance):
            if usd is not None:
                with self._payments_lock:
                    self._count_unpriced(-1)
            on_cost(usd, balance)

        # Stamp the worker thread so an x402 deposit sent inside this node can
        # be reported against it later, even if the node itself is abandoned.
        self._tls.node_id = node.id
        self._tls.on_reply = on_reply
        try:
            if node.spec().get("network"):
                # A link typed into a text step has not been through publish.
                inp = {port: self.resolve_content_url(value) if isinstance(value, str) and port != "text" else value
                       for port, value in inp.items()}
            return content.publish(self, node, inp, fn(self, node, inp, on_reply))
        except _X402CompletionError as exc:
            # A bad 2xx completion can still carry a charge. Keep the amount
            # when known and leave the deposit traceable as unredeemed.
            on_reply(*billing.cost_from_headers(exc.response))
            raise
        except NanoodleError as error:
            # Local steps only read, convert and draw media, in many modules.
            if error.code is None and node.type != "endpoint" and not node.spec().get("network"):
                error.code = "media-failed"
            raise
        finally:
            self._tls.node_id = self._tls.on_reply = None


# ---- video family (submit + poll) ------------------------------------------

def _js_truthy(v):
    """Whether JavaScript reads a catalog value as true: None, False, 0, NaN
    and blank are false; anything else, an empty dict or list too, is true."""
    if v is None or v is False or v == "":
        return False
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v == v and v != 0
    return True


def _lists_param(params, key):
    """Whether the catalog lists a parameter, tested as JavaScript does: an
    entry that is None, False, 0 or blank lists nothing (an empty dict does).
    The estimate reads the catalog the same way, so it prices what goes out."""
    return _js_truthy(params.get(key))


def _video_dims(node, catalog=None):
    out = {}
    f = node.fields
    # Use the selected model's actual keys, including models chosen by a
    # wire at execution time. Preserve the established no-catalog behavior.
    model = catalog_item(catalog, "video", model_of(node)) or {}
    spec = model.get("supported_parameters")
    params = spec.get("parameters") if isinstance(spec, dict) else None
    # An empty, False or zero dim (is_unset: 0, "0", " ", ...) is no setting:
    # it backfills the catalog default like a blank one, and never goes out.
    # The estimate prices it the same way.
    if isinstance(params, dict) and node.type in ("tvideo", "ivideo", "vedit", "lipsync"):
        soft = node.type in ("tvideo", "ivideo")
        if _lists_param(params, "resolution") and not is_unset(f.get("resolution")):
            out["resolution"] = f["resolution"]
        for field, keys in (("aspect", ("aspect_ratio", "orientation", "resolution_ratio")),
                            ("duration", ("duration", "seconds"))):
            key = next((key for key in keys if _lists_param(params, key)), keys[0])
            param = params.get(key)
            value = f.get(field)
            if is_unset(value) and isinstance(param, dict) and not is_unset(param.get("default")):
                value = param.get("default")
            if (soft or _lists_param(params, key)) and not is_unset(value):
                out[key] = value
        return out
    if not is_unset(f.get("resolution")):
        out["resolution"] = f["resolution"]
    if not is_unset(f.get("aspect")):
        out["aspect_ratio"] = f["aspect"]
    if not is_unset(f.get("duration")):
        out["duration"] = f["duration"]
    return out


def _model3d_status_url(s):
    """GLB URL from a completed 3D status. A bare video url is not a model."""
    data = s.get("data") if isinstance(s.get("data"), dict) else {}
    out = data.get("output") if isinstance(data.get("output"), dict) else None
    if out is None:
        out = s.get("output") if isinstance(s.get("output"), dict) else {}
    kind = str(out.get("kind") or "").lower()
    fmt = str(out.get("format") or "").lower()
    if kind != "3d" and fmt != "glb":
        return ""
    listing = out.get("videoUrls") if isinstance(out.get("videoUrls"), list) else []
    first = listing[0] if listing else None
    if isinstance(first, str):
        from_list = first
    elif isinstance(first, dict):
        from_list = first.get("url") or ""
    else:
        from_list = ""
    model = out.get("model") if isinstance(out.get("model"), dict) else {}
    video = out.get("video") if isinstance(out.get("video"), dict) else {}
    return out.get("model_url") or model.get("url") or video.get("url") or from_list or ""


# ---- S1: labeled companion assets (twin of nanoodle-js parseStatusAssets) ----
# Completed jobs return more than the primary output: MoGe-3 ships depth /
# normals / mask / point cloud beside its GLB; LTX AlphaGen ships an alpha
# matte + ProRes cutout beside its video — as output.model3d_assets[] /
# output.processing_assets[] ({label, url, filename?, contentType?}).

_ASSET_MODEL_EXT = re.compile(r"\.(glb|gltf|fbx|obj|stl|ply|usdz|3mf)$")
_ASSET_IMAGE_EXT = re.compile(r"\.(png|jpe?g|webp|gif|avif)$")
_ASSET_VIDEO_EXT = re.compile(r"\.(mp4|mov|webm|mkv)$")
_ASSET_AUDIO_EXT = re.compile(r"\.(mp3|wav|ogg|flac|m4a)$")


def _asset_kind(a):
    ct = str(a.get("contentType") or "").lower()
    if ct.startswith("image/"):
        return "image"
    if ct.startswith("video/"):
        return "video"
    if ct.startswith("audio/"):
        return "audio"
    if "gltf" in ct or "model/" in ct:
        return "model3d"
    path = re.split(r"[?#]", str(a.get("url") or ""))[0].lower()
    if _ASSET_MODEL_EXT.search(path):
        return "model3d"
    if _ASSET_IMAGE_EXT.search(path):
        return "image"
    if _ASSET_VIDEO_EXT.search(path):
        return "video"
    if _ASSET_AUDIO_EXT.search(path):
        return "audio"
    return "file"


def _parse_status_assets(s):
    data = s.get("data") if isinstance(s.get("data"), dict) else {}
    out = data.get("output") if isinstance(data.get("output"), dict) else None
    if out is None:
        out = s.get("output") if isinstance(s.get("output"), dict) else {}
    raw = []
    for key in ("model3d_assets", "processing_assets"):
        if isinstance(out.get(key), list):
            raw.extend(out[key])
    assets = []
    for a in raw:
        if not isinstance(a, dict) or not isinstance(a.get("url"), str) or not a["url"]:
            continue
        assets.append({"label": str(a.get("label") or a.get("filename") or ""),
                       "url": a["url"], "kind": _asset_kind(a)})
    return assets


def _asset_outputs(engine, assets, primary_url, media_kind):
    """Role ports for companion assets (twin of JS assetOutputs). The `assets`
    port always carries the full normalized list as JSON (JS-stringify shape:
    no spaces), so nothing is dropped; canonical roles surface as media refs."""
    if not assets:
        return {}
    out = {"assets": json.dumps(assets, separators=(",", ":"), ensure_ascii=False)}
    taken = set()

    def media_ref(a):
        path = re.split(r"[?#]", a["url"], maxsplit=1)[0]
        mime = MODEL_FILE_MIMES.get(os.path.splitext(path)[1].lower()) if a["kind"] == "model3d" else None
        return engine._media_ref(a["url"], mime=mime)

    def claim(role, test):
        for a in assets:
            if id(a) not in taken and test(a):
                taken.add(id(a))
                out[role] = media_ref(a)
                return

    def has(a, word):
        return word in a["label"].lower()

    if media_kind == "model3d":
        claim("depth", lambda a: a["kind"] == "image" and has(a, "depth"))
        claim("normals", lambda a: a["kind"] == "image" and has(a, "normal"))
        claim("mask", lambda a: a["kind"] == "image" and has(a, "mask"))
        claim("points", lambda a: a["kind"] == "model3d" and (
            has(a, "point") or re.split(r"[?#]", a["url"], maxsplit=1)[0].lower().endswith(".ply")))
        n = 2
        for a in assets:
            if a["kind"] != "model3d" or id(a) in taken or a["url"] == primary_url:
                continue
            taken.add(id(a))
            out["model%d" % n] = media_ref(a)
            n += 1
    elif media_kind == "video":
        claim("matte", lambda a: a["kind"] == "video" and has(a, "matte"))
        claim("cutout", lambda a: a["kind"] == "video" and a["url"] != primary_url
              and (has(a, "cutout") or has(a, "alpha")))
    return out


def _gen_video(engine, node, on_cost, prompt, extra_body, media_kind=None, want_assets=False):
    body = {"model": model_of(node)}
    # 3D omits an empty prompt so an image-only model isn't sent a blank string.
    if not (media_kind == "model3d" and not str(prompt or "").strip()):
        body["prompt"] = prompt
    dims = _video_dims(node, getattr(engine, "catalog", None))
    body.update(dims)
    body.update(extra_body.pop("_sources", {}))
    if node.type in ("tvideo", "ivideo", "vedit"):
        # authored LoRAs (play.html: only these runs pass opts.lora to genVideo)
        body.update(lora_params(node))
    model_opts = node.fields.get("modelOpts") or {}
    drop_opts = extra_body.pop("_drop_opts", ())
    if isinstance(model_opts, dict):
        body.update({k: v for k, v in model_opts.items() if k not in drop_opts})
    body.update(dims)  # node-owned dims win over stale modelOpts keys
    body.update(extra_body)  # wired refs LAST — a wired port always wins the key
    if media_kind == "model3d" and len(json.dumps(body)) > MEDIA_INLINE_MAX:
        raise NanoodleError(
            "This 3D photo is a bit large (~4 MB max). nanoodle sends it inline rather "
            "than uploading it, so NanoGPT's edge won't accept it. Use a smaller photo.", code="body-too-large")
    j = as_dict(engine._billed_json(engine._post_json(VIDEO_SUBMIT, body), on_cost))
    run_id = j.get("runId") or j.get("id")
    if not run_id:
        raise NanoodleError("no runId returned", code="empty-result")
    engine.note_run_id(node, run_id)
    # None = wait forever (default). Finite seconds = headless/CI cap. Run deadline
    # still outranks via check_cancel/sleep. 3D always stops at 25 minutes.
    is_3d = media_kind == "model3d"
    cap = engine.timeout_video
    if is_3d:
        cap = MODEL3D_DEADLINE_S if cap is None else min(cap, MODEL3D_DEADLINE_S)
    path = VIDEO_STATUS + "?requestId=" + urllib.parse.quote(str(run_id), safe="")
    for s, st, seconds in engine.poll_job(path, engine.poll_video, cap, run_id, "3D" if is_3d else "video"):
        data = as_dict(s.get("data"))
        engine.note_poll(node, run_id, st, seconds)
        if st in DONE:
            if is_3d:
                url = _model3d_status_url(s)
                if not url:
                    raise NanoodleError("completed but no model url", code="empty-result")
                ref = engine._media_ref(url, mime="model/gltf-binary")
            else:
                url = _video_status_url(as_dict(data.get("output") or s.get("output")))
                if not url:
                    raise NanoodleError("completed but no video url", code="empty-result")
                ref = engine._media_ref(url)
            if want_assets:
                return ref, _asset_outputs(engine, _parse_status_assets(s), url, "model3d" if is_3d else "video")
            return ref
        if st in FAILED:
            raise NanoodleError(("3D failed: " if is_3d else "video failed: ") + failure_reason(s, st),
                                code="job-failed")


def _video_status_url(output):
    video = output.get("video")
    listed = video[0] if isinstance(video, list) and video else None
    return first_text(as_dict(video).get("url"), output.get("url"), as_dict(listed).get("url"))


def _video_references(engine, node, inp):
    """Send the ordered reference ports using the catalog's key and limit."""
    refs = media_ports(inp, REF_PORT_RE)
    if not refs:
        return {}
    model = model_of(node)
    item = catalog_item(getattr(engine, "catalog", None), "video", model)
    params = (item or {}).get("supported_parameters") or {}
    params = params.get("parameters") or params
    pricing = (item or {}).get("pricing") or {}
    keys = ("reference_images", "reference_image_urls", "referenceImages")
    key = next((k for k in keys if k in params), None)
    modes = (params.get("mode") or {}).get("options") or []
    if not key:
        from .estimate import pricing_advertises_refs
        advertised = pricing_advertises_refs(pricing) or any(
            isinstance(m, dict) and re.match(r"reference\b", str(m.get("value")), re.I)
            for m in modes)
        if item is not None and not advertised:
            return {}
        key = "reference_images"
    spec = params.get(key) or {}
    spec = spec if isinstance(spec, dict) else {}
    limit = spec.get("max") or spec.get("maxItems") or spec.get("max_items")
    if not limit:
        # Match the JS runner when providers document a family limit separately.
        if re.search("seedance|minimax-h3", model, re.I):
            limit = 9
        elif re.search(r"gemini-omni-flash/v1\.2", model, re.I):
            limit = 6
        elif re.search("luma|ray", model, re.I):
            limit = 4
        else:
            limit = pricing.get("included_reference_images") or 4
    try:
        cap = int(limit)
    except (TypeError, ValueError, OverflowError):
        cap = 4
    return {key: refs[:cap if cap > 0 else 4]}


def _run_tvideo(engine, node, inp, on_cost):
    prompt = prompt_of(node, "no prompt")
    extra = _video_references(engine, node, inp)
    ref, assets = _gen_video(engine, node, on_cost, prompt, extra, want_assets=True)
    return {"video": ref, **assets}


def _run_ivideo(engine, node, inp, on_cost):
    prompt = text_field(node, "prompt").strip()
    extra = {"_sources": {"imageDataUrl": as_url(inp["image"])}}
    if inp.get("endframe"):
        extra["_sources"]["last_image"] = as_url(inp["endframe"])
    ref, assets = _gen_video(engine, node, on_cost, prompt, extra, want_assets=True)
    return {"video": ref, **assets}


def _vedit_takes_keyframes(engine, model_id):
    """True unless the opt-in catalog shows the model has no `keyframes`
    array param. Mirror of nanoodle-js vEditTakesKeyframes: no catalog /
    unknown model sends the wire (it was authored deliberately)."""
    it = catalog_item(getattr(engine, "catalog", None), "video", model_id)
    if it is None:
        return True
    sp = it.get("supported_parameters") or {}
    pp = sp.get("parameters") or sp
    kf = pp.get("keyframes") or {}
    return kf.get("type") == "array"


def _keyframe_time(node):
    """The node's keyframe timestamp in seconds (fields.keyframeTime; default 0)."""
    try:
        t = float(node.fields.get("keyframeTime") or 0)
    except (TypeError, ValueError):
        return 0
    if t != t or t <= 0:  # NaN / non-positive
        return 0
    return int(t) if t == int(t) else t


def _run_vedit(engine, node, inp, on_cost):
    prompt = text_field(node, "prompt").strip()
    src = as_url(inp["video"])
    sources = {"videoUrl": src} if re.match(r"^https?:", src) else {"videoDataUrl": src}
    extra = {"_sources": sources, **_video_references(engine, node, inp)}
    item = catalog_item(getattr(engine, "catalog", None), "video", model_of(node))
    if inp.get("image"):
        # Motion transfer models take a character image alongside the video.
        # A stale wire must not send a photo to a plain video-edit model.
        arch = (item or {}).get("architecture") or {}
        mods = arch.get("input_modalities")
        if not isinstance(mods, list):
            mods = str(arch.get("modality") or "").split("->")[0].split("+")
        if item is None or ("image" in mods and "video" in mods and "text" not in mods):
            extra["imageDataUrl"] = as_url(inp["image"])
    # Keyframe still (models whose catalog declares a `keyframes` array param —
    # LTX-2.5 Shot Edit REQUIRES one): the wired still + fields.keyframeTime
    # ride as keyframes=[{time, image_url}]; _gen_video applies extra_body
    # after modelOpts, so the wire wins over any stored copy. Catalog-gated
    # like the JS twin: a stale wire on a model without the param never sends.
    if inp.get("keyframe") and _vedit_takes_keyframes(engine, model_of(node)):
        kf_url = as_url(inp["keyframe"])
        extra["keyframes"] = [{"time": _keyframe_time(node), "image_url": kf_url}]
    elif (catalog_item(getattr(engine, "catalog", None), "video", model_of(node)) is not None
          and not _vedit_takes_keyframes(engine, model_of(node))):
        # A model the catalog KNOWS lacks the param never receives one — a
        # stored modelOpts copy from an earlier keyframes model is dropped
        # too. Catalog miss: unknowable, the blob rides as authored.
        extra["_drop_opts"] = ("keyframes",)
    sp = (item or {}).get("supported_parameters") or {}
    if item is not None and "background_image" not in (sp.get("parameters") or sp):
        extra["_drop_opts"] = (*extra.get("_drop_opts", ()), "background_image")
    elif inp.get("background"):
        if ((node.fields.get("modelOpts") or {}).get("output_format") or "mp4") != "mp4":
            raise NanoodleError("Choose MP4 to use a background image.")
        bg = as_url(inp["background"])
        if not re.fullmatch(r"https://\S+", bg, re.IGNORECASE):
            raise NanoodleError("Use the sample background or connect an image with a public HTTPS URL.")
        extra["background_image"] = bg
    ref, assets = _gen_video(engine, node, on_cost, prompt, extra, want_assets=True)
    return {"video": ref, **assets}


def _run_lipsync(engine, node, inp, on_cost):
    needs_portrait = lipsync_needs_portrait(model_of(node), engine.catalog)
    prompt = text_field(node, "prompt").strip()
    aud = as_url(inp["audio"])
    sources = {}
    if needs_portrait and inp.get("image"):
        # A wired image is NOT forwarded for audio-only models (JS twin):
        # their submit takes the track alone.
        sources["imageDataUrl"] = as_url(inp["image"])
    sources.update({"audioUrl": aud} if re.match(r"^https?:", aud) else {"audioDataUrl": aud})
    return {"video": _gen_video(engine, node, on_cost, prompt, {"_sources": sources})}


# ---- local nodes --------------------------------------------------------------

def _run_text(engine, node, inp, on_cost):
    return {"text": text_field(node, "text")}


def _run_upload(field):
    def run(engine, node, inp, on_cost):
        v = node.fields.get(field)
        if not v:
            # skipped optional input: yield an empty value and let the run continue.
            # Consumers drop empty media (_collect_ports filters falsy values).
            return {field: ""}
        url = as_url(v)
        # Resolve only the public input files shipped with the article examples.
        if re.fullmatch(r"examples/field-notes/media/\d{2}-[a-z0-9-]+\.(?:wav|mp3|mp4|jpg|png|webp)", url):
            url = "https://nanoodle.com/" + url
        return {field: engine._media_ref(url) if not isinstance(v, MediaRef) else v}
    return run


def _run_choice(engine, node, inp, on_cost):
    return {"text": chosen_option(choice_options(node.fields.get("options")), node.fields.get("selected"))}


def _run_join(engine, node, inp, on_cost):
    sep = text_field(node, "sep", " ").replace("\\n", "\n")
    return {"text": sep.join(v for v in (inp.get("a"), inp.get("b")) if v)}


# ---- local media (ffmpeg on PATH) ---------------------------------------------


def _run_render3d(engine, node, inp, on_cost):
    from .render3d import render
    port, data = render(inp["model"], node.fields, **engine._local_opts())
    return {port: engine._media_ref(data)}


def _run_sprite(engine, node, inp, on_cost):
    from .sprite_stack import run_sprite
    return run_sprite(engine, node, inp, on_cost)


def _run_resize(engine, node, inp, on_cost):
    from .local_media import resize_crop_image
    engine.check_cancel()
    img = inp["image"]
    return {"image": engine._media_ref(resize_crop_image(
        as_url(img), node.fields.get("mode") or "fit",
        node.fields.get("width"), node.fields.get("height"),
        **engine._local_opts()))}


def _run_vframes(engine, node, inp, on_cost):
    from .local_media import extract_video_frames
    engine.check_cancel()
    vid = inp["video"]
    # The scheduler raises the count to the highest wired frame.
    # Keep direct engine calls within the supported range too.
    count = max(1, min(MAX_FRAMES, int(number_of(node.fields.get("frames")) or 1)))
    frames = extract_video_frames(
        as_url(vid),
        count=count,
        gap=node.fields.get("gap", 0.5),
        dir=node.fields.get("dir") or "end",
        stride=node.fields.get("stride"),
        start_sec=node.fields.get("startSec"),
        end_sec=node.fields.get("endSec"),
        **engine._local_opts())
    return {k: engine._media_ref(v) for k, v in frames.items()}


def _run_combine(engine, node, inp, on_cost):
    from .local_media import concat_videos
    from .graph import CLIP_PORT_RE, VID_PORT_RE

    engine.check_cancel()

    def port_idx(name):
        m = re.search(r"(\d+)$", name)
        return int(m.group(1)) if m else 1

    # Keep repeated takes. The numbered ports set the order on the timeline.
    keys = sorted(
        [k for k in inp if CLIP_PORT_RE.match(k) or VID_PORT_RE.match(k)],
        key=lambda k: (port_idx(k), k))
    ordered = [clip for k in keys if (clip := as_url(inp[k]))]
    dedup_raw = node.fields.get("dedup")
    dedup = dedup_raw is None or str(dedup_raw).lower() in ("true", "1")
    return {"video": engine._media_ref(concat_videos(
        ordered, dedup=dedup, **engine._local_opts()))}


def _run_soundtrack(engine, node, inp, on_cost):
    from .local_media import mux_soundtrack
    engine.check_cancel()
    loop_raw = node.fields.get("loop")
    loop = str(loop_raw).lower() in ("true", "1") if loop_raw is not None else False
    return {"video": engine._media_ref(mux_soundtrack(
        as_url(inp["video"]), as_url(inp["audio"]), loop=loop,
        **engine._local_opts()))}


def _run_trim(engine, node, inp, on_cost):
    from .local_media import trim_audio_to_wav
    engine.check_cancel()
    start = number_of(node.fields.get("start")) or 0
    length = number_of(node.fields.get("length")) or 0
    if length <= 0:
        length = 30
    return {"audio": engine._media_ref(trim_audio_to_wav(
        as_url(inp["audio"]), start, length, 16000, **engine._local_opts()))}


def _run_extractaudio(engine, node, inp, on_cost):
    from .local_media import extract_audio_to_wav
    engine.check_cancel()
    start = number_of(node.fields.get("start")) or 0
    length = max(0, number_of(node.fields.get("length")) or 0)
    return {"audio": engine._media_ref(extract_audio_to_wav(
        as_url(inp["video"]), start, length, 16000, **engine._local_opts()))}


def _run_mupload(engine, node, inp, on_cost):
    v = node.fields.get("model")
    if not v:   # skipped optional input
        return {"model": ""}
    ref = v if isinstance(v, MediaRef) else engine._media_ref(as_url(v))
    if not ref.mime:
        path = urllib.parse.urlsplit(ref.url).path
        ref.mime = MODEL_FILE_MIMES.get(os.path.splitext(path)[1].lower(), "model/gltf-binary")
    return {"model": ref}


def _run_model3d(engine, node, inp, on_cost):
    from .estimate import MODEL3D_IMAGE_DEFAULT, MODEL3D_IMAGE_KEYS, model3d_input_mods, model3d_view_spec
    node.fields["model"] = model_of(node) or MODEL3D_IMAGE_DEFAULT
    mods = model3d_input_mods(node.fields["model"], engine.catalog)
    prompt = text_field(node, "prompt").strip() if mods["text"] else ""
    image = ""
    if mods["image"]:
        raw = inp.get("image") if inp.get("image") not in (None, "") else node.fields.get("image")
        image = (as_url(raw) or "") if raw else ""
        if isinstance(image, str):
            image = image.strip()
        else:
            image = ""
    mesh = ""
    if mods.get("mesh"):
        raw = inp.get("model")
        mesh = (as_url(raw) or "") if raw else ""
        mesh = mesh.strip() if isinstance(mesh, str) else ""
    views = [as_url(view) for view in media_ports(inp, VIEW_PORT_RE)] if image and not mesh else []
    extra = {}
    if views:
        views = [image] + views
        spec = model3d_view_spec(engine.catalog, node.fields["model"])
        if spec and len(views) >= spec["min"]:
            sent = views[:spec["cap"]]
            if sum(map(len, sent)) > MEDIA_INLINE_MAX:
                raise NanoodleError("view images are too large to send inline (~4 MB max) — "
                                    "use fewer or smaller images", code="body-too-large")
            # Wired views are the whole input: no stale image saved under another model.
            extra, image = {spec["key"]: sent, "_drop_opts": MODEL3D_IMAGE_KEYS}, ""
            if len(views) > len(sent):
                disclose("node %s: dropped %d view image(s) over this model's limit of %d"
                         % (node.id, len(views) - len(sent), spec["cap"]))
        else:
            disclose("node %s: %s" % (node.id, (
                "this model needs at least %d views for multi-view — using the first image only" % spec["min"]
                if spec else "extra view image(s) ignored — this model takes a single image")))
    if image:
        extra["_sources"] = {"imageDataUrl": image}
    if mesh:
        extra["model_url"] = mesh
    ref, assets = _gen_video(engine, node, on_cost, prompt, extra, media_kind="model3d", want_assets=True)
    return {"model": ref, **assets}


def _run_endpoint(engine, node, inp, on_cost):
    from . import endpoint as ep
    target = ep.endpoint_resolve_target(node, inp)
    ok = ep.endpoint_url_ok(target["url"])
    if ok is not True:
        raise NanoodleError(str(ok), code="invalid-setting")
    engine.check_cancel()
    body = ep.endpoint_request_body(target["mode"], node, inp, partial(chat_nodes.audio_input, engine))
    headers = ep.endpoint_headers(node.fields.get("auth"))
    try:
        resp = send(engine.http, "POST", target["url"], headers, json_text(body),
                    engine._timeout_now(engine.submit_timeout), may_follow=ep.endpoint_may_follow)
    except NodeCancelled:
        raise
    except NanoodleError as e:
        message = str(e)
        if e.code == "timeout":
            message += " — it was not asked again, and may have done the work"
        raise NanoodleError(message, code=e.code or "network") from e
    if not (200 <= resp.status < 300):
        raise NanoodleError(ep.endpoint_http_error(resp.status, resp.text()), code="http", status=resp.status)
    # The graph's own server. Never the NanoGPT key, never x402, never on_cost.
    return ep.endpoint_parse_response(target["mode"], resp, engine, target["url"])


_EXECUTORS = {
    "text": _run_text,
    "upload": _run_upload("image"),
    "aupload": _run_upload("audio"),
    "vupload": _run_upload("video"),
    "mupload": _run_mupload,
    "choice": _run_choice,
    "join": _run_join,
    "slice-3d": _run_sprite,
    "sprite-stack-render": _run_sprite,
    "render3d": _run_render3d,
    "resize": _run_resize,
    "vframes": _run_vframes,
    "combine": _run_combine,
    "soundtrack": _run_soundtrack,
    "trim": _run_trim,
    "extractaudio": _run_extractaudio,
    "llm": chat_nodes.run_llm,
    "vision": chat_nodes.run_vision,
    "decide": chat_nodes.run_decide,
    "image": image_nodes.run_image,
    "edit": image_nodes.run_edit,
    "inpaint": image_nodes.run_inpaint,
    "tvideo": _run_tvideo,
    "ivideo": _run_ivideo,
    "model3d": _run_model3d,
    "vedit": _run_vedit,
    "lipsync": _run_lipsync,
    "music": audio_nodes.run_music,
    "tts": audio_nodes.run_tts,
    "remix": audio_nodes.run_remix,
    "transcribe": audio_nodes.run_transcribe,
    "cleanvoice": audio_nodes.run_cleanvoice,
    "endpoint": _run_endpoint,
}
