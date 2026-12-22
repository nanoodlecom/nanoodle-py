"""Node execution engine — server-side re-implementation of play.html RUNTIME_JS.

Endpoints, payloads, polling and error mapping follow SPEC-engine.md verbatim.
The catalog is never fetched: model ids pass through as typed, endpoint choice
is by node TYPE only.
"""

import atexit
import contextlib
import json
import math
import os
import re
import sys
import threading
import time
import urllib.parse
import warnings as _warnings

from .decide import DECIDE_ENDPOINT, DecideGateClosed, decide_image_limits, decide_run
from .errors import NanoodleError
from .fields import chosen_option, choice_options, is_true, number_of, text_of
from .graph import (EDIT_IMG_RE, IMG_PORT_RE, MAX_FRAMES, REF_PORT_RE, VIEW_PORT_RE, display_name,
                    optional_node)
from .media import (MEDIA_INLINE_MAX, MODEL_FILE_MIMES, TRANSCRIBE_MAX_BYTES, MediaRef,
                    b64_image_mime, make_data_url, parse_data_url)
from .requirements import IMG_INPUT_ROLES, check_step, lipsync_needs_portrait   # noqa: F401 - roles are public here
from .transport import (HttpBodyReadError, RequestNotSent, default_http, download_to_file,
                        encode_multipart)
from .unset import is_unset, js_number, js_trim
from .x402 import assert_payment_option, looks_like_result, parse_json, parse_nano_invoice

IMG_ENDPOINT = "/v1/images/generations"          # note: NOT /api/v1
CHAT_ENDPOINT = "/api/v1/chat/completions"
VIDEO_SUBMIT = "/api/generate-video"
VIDEO_STATUS = "/api/video/status"
AUDIO_ENDPOINT = "/api/v1/audio/speech"
AUDIO_STATUS = "/api/tts/status"
TRANSCRIBE_ENDPOINT = "/api/v1/audio/transcriptions"
# Image→3D usually lands in a couple of minutes. Stop polling at 25 minutes.
# A shorter timeouts["video"] still wins, so tests don't wait the full cap.
MODEL3D_DEADLINE_S = 25 * 60

_FUNDS_RE = re.compile(r"insufficient|balance|funds|not enough|payment required", re.I)
_AUDIO_MIME = {"mp3": "audio/mpeg", "opus": "audio/ogg", "aac": "audio/aac",
               "flac": "audio/flac", "wav": "audio/wav", "pcm": "audio/wav"}
_GENERIC_BINARY_MIMES = ("application/octet-stream", "binary/octet-stream")
# Native music endpoints use prompt for musical direction; lyrics remain separate.
_AUDIO_PROMPT_MODEL_RE = re.compile(
    r"(?:^|/)(?:prompt-to-song|generate-bgm)$|(?:^|/)mureka-ai/[^/]+/generate-song$|^minimax/music-3$",
    re.I)
# Read as JavaScript reads them: ASCII only when ignoring case (without re.ASCII
# the long s "ſ" matches "s"), and \Z rather than $, which also matches before
# a final newline. Otherwise a key the JavaScript runner sends was dropped here.
_SONG_COUNT_RE = re.compile(
    r"^(number_of_songs|n|num_songs|song_count|generation_count|generation_count_parameter)\Z", re.I | re.ASCII)
_SONG_COUNT_LOOSE_RE = re.compile(r"generation_count|num_?songs|song_?count", re.I | re.ASCII)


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


def _as_url(value):
    """Accept str or MediaRef for a media value; return the URL string."""
    if isinstance(value, MediaRef):
        return value.url
    return value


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


def _response_mime(resp):
    return (resp.header("content-type") or "").split(";", 1)[0].strip().lower()


def _is_json_mime(mime):
    return mime in ("application/json", "text/json") or mime.endswith("+json")


def _x402_completion_response(resp, invoice, request_path):
    """Return the replayed result or allow a retry on a positive receipt only."""
    mime = _response_mime(resp)
    try:
        body = resp.body
    except HttpBodyReadError as exc:
        raise _X402CompletionError(invoice, resp, "returned an unreadable response") from exc

    speech = request_path.endswith(AUDIO_ENDPOINT)
    if speech and (mime.startswith("audio/") or mime in _GENERIC_BINARY_MIMES):
        if body:
            return resp
        raise _X402CompletionError(invoice, resp, "returned empty audio")
    if not _is_json_mime(mime):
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
                 on_progress=None, payment=None):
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
        self.http_timeout = to.get("http", 120.0)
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

    def _http_timeout_now(self):
        """Socket timeout for the next request, clamped to the nearest deadline.

        Without a deadline this is the configured http timeout, unchanged. With
        one it never exceeds the time left, so an abandoned node cannot block
        for the full 120 s inside a single read.
        """
        deadline = self._deadline_now()
        if deadline is None:
            return self.http_timeout
        self.check_cancel()
        left = max(0.05, deadline - time.monotonic())
        return left if self.http_timeout is None else min(self.http_timeout, left)

    def _redeem_timeout(self):
        """Socket timeout for the request a SETTLED deposit already paid for.

        Two rules meet here and both must hold:

        - The user's XNO is gone, so this request must go out and be given a
          real chance to land. The run deadline must not cancel it.
        - It runs on a worker the run may already have abandoned, so it must
          not block for the full http_timeout (120 s). Measured: it did, and
          that put the process hang back at 120 s instead of 600 s.

        So it gets whatever the run has left, never less than ``redeem_grace``
        and never more than ``http_timeout``. Exactly, with the defaults:

        - no deadline (``run()`` with no ``timeout=``): http_timeout, 120 s.
        - live run, more than 120 s of deadline left: 120 s.
        - live run, 60 s of deadline left: 60 s.
        - live run, less than 15 s left: redeem_grace, 15 s.
        - cancelled, or the deadline has passed: redeem_grace, 15 s.

        A run WITH a deadline can therefore get less than http_timeout here.
        That is deliberate: the run dies at its deadline whatever this one call
        does, and redeem_grace is the floor that still lets the request land.
        On an abandoned run redeem_grace is also what bounds process exit.
        """
        deadline = self._deadline_now()
        if deadline is None and not self._cancel.is_set():
            return self.http_timeout
        left = 0.0
        if deadline is not None and not self._cancel.is_set():
            left = max(0.0, deadline - time.monotonic())
        return min(self.http_timeout, max(self.redeem_grace, left))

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
        timeout = self._http_timeout_now()
        with self._payments_lock:
            # Under the lock cancel() takes: once a run stopped, no request that
            # its report does not know about can still go out.
            self.check_cancel()
            self._count_unpriced(+1)
        try:
            resp = self.http(method, url, headers=headers, body=body, timeout=timeout)
        except RequestNotSent:
            with self._payments_lock:
                self._count_unpriced(-1)
            raise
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
            resp2 = self.http(method, url, headers=retry_headers, body=body,
                              timeout=self._redeem_timeout())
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
            # message that _http_timeout_now() would raise below.
            if self.cancelled():
                raise NodeCancelled(
                    "run cancelled before the Nano deposit was detected " + trace)
            cr = self.http("POST", invoice["completeUrl"],
                           headers={"Content-Type": "application/json", "x-x402": "true"},
                           body="{}", timeout=self._http_timeout_now())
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

    def _raise_http(self, resp):
        if resp.status == 403 and resp.header("x-vercel-mitigated") == "challenge":
            raise NanoodleError("NanoGPT's automated traffic protection challenged this request (HTTP 403).",
                                code="blocked", status=403)
        if resp.status in (401, 403):
            raise NanoodleError("API key rejected (HTTP %d) — sign in at nano-gpt.com and use a valid key"
                                % resp.status, code="auth", status=resp.status)
        try:
            body = resp.text()
        except HttpBodyReadError:
            body = ""
        if resp.status == 402 or _FUNDS_RE.search(body or ""):
            raise NanoodleError("out of balance — this run needs more credit. "
                                "Top up at nano-gpt.com, then run again.", code="funds", status=resp.status)
        raise NanoodleError("%d: %s" % (resp.status, (body or "")[:160]), code="http", status=resp.status)

    def _post_json(self, path, body):
        payload = json.dumps(body)
        if len(payload) > MEDIA_INLINE_MAX:
            raise NanoodleError(
                "request media is too large (~4 MB inline limit) — nanoodle sends media "
                "inline rather than uploading it; use smaller/shorter media", code="body-too-large")
        headers = self._auth_headers()
        headers["Content-Type"] = "application/json"
        resp = self._paid_send("POST", self.base_url + path, headers, payload)
        if not (200 <= resp.status < 300):
            self._raise_http(resp)
        return resp

    def _poll_time_left(self, deadline):
        remaining = deadline - time.monotonic()
        self.check_cancel()
        return remaining

    def _poll_statuses(self, path, interval, deadline):
        """Yield status objects until the poll budget is spent or the run is cancelled."""
        nearest = self._deadline_now()
        if nearest is not None:
            deadline = min(deadline, nearest)
        url = self.base_url + path
        while (remaining := self._poll_time_left(deadline)) > 0:
            self.sleep(min(interval or 0, remaining))
            remaining = self._poll_time_left(deadline)
            if remaining <= 0:
                return
            timeout = self.http_timeout
            if deadline != float("inf"):
                timeout = remaining if timeout is None else min(timeout, remaining)
            try:
                resp = self.http("GET", url, headers=self._auth_headers(), timeout=timeout)
            except NodeCancelled:
                raise
            except NanoodleError:
                continue
            # A socket timeout can be per read, and custom transports can return late.
            if self._poll_time_left(deadline) <= 0:
                return
            if not (200 <= resp.status < 300):
                if 400 <= resp.status < 500 and resp.status not in (408, 409, 425, 429):
                    self._raise_http(resp)
                continue
            try:
                value = json.loads(resp.text())
            except (ValueError, HttpBodyReadError):
                continue
            if isinstance(value, dict) and self._poll_time_left(deadline) > 0:
                yield value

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
        timeout = self._http_timeout_now() if run_bound else self.http_timeout
        resp = self.http("GET", url, headers={"User-Agent": "nanoodle-py"}, timeout=timeout)
        if not (200 <= resp.status < 300):
            raise NanoodleError("could not download media (%d)" % resp.status, code="download", status=resp.status)
        return resp.body, resp.header("content-type") or ""

    def download_media(self, url, path, run_bound=False):
        """Stream an https media URL to a local file (fetch_media's disk twin).

        Same lifetime rules as fetch_media — deadline-free by default, since a
        caller saving a returned MediaRef may do so long after run() — but the
        body streams to disk in chunks with retries and lands atomically, so
        a completed generation's output is not lost to one flaky CDN read.
        Returns the response content type.
        """
        timeout = self._http_timeout_now() if run_bound else self.http_timeout
        return download_to_file(url, path, headers={"User-Agent": "nanoodle-py"},
                                timeout=timeout)

    def _media_ref(self, url, mime=None):
        # An injected HTTP transport must also own saves. Only the default
        # transport can stream directly through urllib.
        return MediaRef(url, mime=mime, fetcher=self.fetch_media,
                        downloader=self.download_media if self.http is default_http else None)

    def resolve_content_url(self, url):
        """Resolve NanoGPT content paths before chaining video, without CDN auth.

        An injected HTTP transport must return raw redirect responses, as the
        default transport does here; the engine owns these authenticated hops.
        """
        if not isinstance(url, str) or not url:
            return url
        origin = urllib.parse.urlsplit(self.base_url)
        current = urllib.parse.urljoin(self.base_url + "/", url)

        def content_path(path):
            return path in ("/api", "/v1") or path.startswith(("/api/", "/v1/"))

        def api_url(value):
            u = urllib.parse.urlsplit(value)
            return (u.scheme, u.netloc) == (origin.scheme, origin.netloc) and content_path(u.path)

        if not api_url(current):
            return current if url.startswith("/") and not url.startswith("//") else url
        for _ in range(5):
            self.check_cancel()
            try:
                # Authorization stays on the API host; never send x-api-key on
                # a content request or follow a redirect inside urllib.
                opts = {"headers": {k: v for k, v in self._auth_headers().items()
                                    if k.lower() == "authorization"},
                        "timeout": self._http_timeout_now()}
                if self.http is default_http:
                    opts.update(follow_redirects=False, max_bytes=MEDIA_INLINE_MAX)
                resp = self.http("GET", current, **opts)
            except NodeCancelled:
                raise
            except Exception:
                # Transport errors may contain signed URLs or credentials.
                raise NanoodleError("could not fetch provider media", code="download") from None
            if 300 <= resp.status < 400:
                location = resp.header("location")
                if not location:
                    raise NanoodleError("provider media redirect had no location", code="redirect")
                target = urllib.parse.urljoin(current, location)
                parsed = urllib.parse.urlsplit(target)
                if parsed.scheme not in ("http", "https") or parsed.username or parsed.password:
                    raise NanoodleError("provider media redirect had no usable location", code="redirect")
                if not api_url(target):
                    return target  # retain signed query for the next provider, never fetch with auth
                current = target
                continue
            if not 200 <= resp.status < 300:
                raise NanoodleError("could not fetch provider media (HTTP %d)" % resp.status,
                                    code="download", status=resp.status)
            mime = (resp.header("content-type") or "").split(";")[0].strip().lower()
            if mime in ("", "application/octet-stream", "binary/octet-stream"):
                mime = None
            result = make_data_url(resp.body, mime)
            if len(result) > MEDIA_INLINE_MAX:
                raise NanoodleError("provider media is too large to send inline (~4 MB max) "
                                    "and did not redirect to a fetchable file", code="body-too-large")
            return result
        raise NanoodleError("provider media redirect did not resolve to a fetchable file", code="redirect")

    # ---- cost extraction (play.html costFromJson / costFromHeaders) --------

    @staticmethod
    def _cost_from_json(j):
        """USD priority: j.cost (>0), x_nanogpt_pricing.(costUsd|cost|amount),
        metadata.cost, then j.cost even when 0. Present-but-zero = known-free
        (kept); absent = unknown. A figure that is not a cost (see
        _reported_usd) counts as absent, so the next source is read."""
        if not isinstance(j, dict):
            return None, None
        p = j.get("x_nanogpt_pricing") or None
        p_usd = None
        if isinstance(p, dict):
            for k in ("costUsd", "cost", "amount"):
                p_usd = _reported_usd(p.get(k))
                if p_usd is not None:
                    break
        m_usd = _reported_usd(j["metadata"].get("cost")) if isinstance(j.get("metadata"), dict) else None
        jc = j.get("cost")
        j_usd = _reported_usd(jc) if isinstance(jc, (int, float)) and not isinstance(jc, bool) else None
        if j_usd is not None and j_usd > 0:
            usd = j_usd
        elif p_usd is not None:
            usd = p_usd
        elif m_usd is not None:
            usd = m_usd
        else:
            usd = j_usd  # present-but-zero = known-free, keep 0
        balance = None
        if isinstance(j.get("remainingBalance"), (int, float)) and not isinstance(j.get("remainingBalance"), bool):
            balance = float(j["remainingBalance"])
        elif isinstance(p, dict) and isinstance(p.get("remainingBalance"), (int, float)):
            balance = float(p["remainingBalance"])
        return usd, balance

    @staticmethod
    def _cost_from_headers(resp):
        """An x-cost that is not a cost counts as absent, so x-nano-cost is read,
        as in _cost_from_json."""
        def num(name):
            v = resp.header(name)
            try:
                return float(v) if v not in (None, "") else None
            except ValueError:
                return None
        usd = _reported_usd(resp.header("x-cost"))
        if usd is None:
            usd = _reported_usd(resp.header("x-nano-cost"))
        return usd, num("x-remaining-balance")

    def _cost_with_headers(self, j, resp):
        usd, balance = self._cost_from_json(j)
        h_usd, h_balance = self._cost_from_headers(resp)
        if h_balance is not None:
            balance = h_balance  # header wins
        if usd is None and h_usd is not None:
            usd = h_usd
        return usd, balance

    def _billed_json(self, resp, on_cost, *, usage_cost=False):
        """Record a billed response once, even if its JSON cannot be decoded."""
        pricing = None
        try:
            body = json.loads(resp.text())
            pricing = body
            if usage_cost and isinstance(body, dict) and isinstance(body.get("usage"), dict):
                cost = body["usage"].get("cost")
                if isinstance(cost, (int, float)) and not isinstance(cost, bool):
                    pricing = dict(body, cost=cost)
            return body
        finally:
            on_cost(*self._cost_with_headers(pricing, resp))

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
        try:
            return fn(self, node, inp, on_reply)
        except _X402CompletionError as exc:
            # A bad 2xx completion can still carry a charge. Keep the amount
            # when known and leave the deposit traceable as unredeemed.
            on_reply(*self._cost_from_headers(exc.response))
            raise
        except NanoodleError as error:
            # Local steps only read, convert and draw media, in many modules.
            if error.code is None and node.type != "endpoint" and not node.spec().get("network"):
                error.code = "media-failed"
            raise
        finally:
            self._tls.node_id = None


# A reported cost: plain decimal text or a number. The pattern has one way to
# match each digit (the point is not optional between two digit runs), so a
# long string that fails is rejected in linear time.
_COST_RE = re.compile(r"\+?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def _reported_usd(v):
    """A reported cost as money, or None when it is not one.

    A run can only spend, so a negative, NaN or infinite figure is unknown
    rather than a refund: added to the run total it would lower what a paid
    server charges while the total still looked exact. Blank text and values
    that are not numbers (True, [0.1]) are not figures either, and neither is
    text that is not a plain decimal number ("0x10", "12abc", "1_000"), of
    which float() would read a figure the provider never wrote.
    """
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        n = js_number(v)
    elif isinstance(v, str) and _COST_RE.fullmatch(js_trim(v)):
        n = float(js_trim(v))
    else:
        return None
    return n if math.isfinite(n) and n >= 0 else None


def _mdl(node):
    """The step's model id. check_step has made sure that there is one."""
    return js_trim(_fstr(node, "model"))


def _fstr(node, field, default=""):
    text = text_of(node.fields.get(field), "node %s: %s" % (node.id, field))
    return default if text is None else text


def _prompt_of(node, required=True, err="no prompt"):
    p = _fstr(node, "prompt").strip()
    if required and not p:
        raise NanoodleError(err, code="missing-input")
    return p


def _sel_index(node, count):
    """Baked gallery pick: clamp(parseInt(fields.sel)||0, 0, count-1) (play.html)."""
    try:
        sel = int(float(node.fields.get("sel")))
    except (TypeError, ValueError):
        sel = 0
    return min(max(0, sel), count - 1)


# ---- LoRA params (play.html normalizeLoraUrl / loraFamily / loraParams) ------

def _normalize_lora_url(raw):
    u = str(raw or "").strip()
    if not u:
        return ""
    if re.search(r"\b(civitai\.com|civitai\.red|civit\.ai)\b", u, re.I):
        raise NanoodleError("CivitAI links can't be fetched directly — download the "
                            ".safetensors and re-host it (e.g. on HuggingFace), then paste that URL.")
    if re.search(r"(^|//|\.)huggingface\.co/", u, re.I):
        u = u.replace("/blob/", "/resolve/")
        if not re.search(r"/resolve/.+\.safetensors(\?|$)", u, re.I):
            raise NanoodleError("Link the .safetensors file on HuggingFace: open it and use "
                                "Copy download link (…/resolve/main/your-lora.safetensors).")
        return u
    if re.match(r"^[\w.-]+/[\w.-]+$", u):
        raise NanoodleError("That looks like a HuggingFace repo id — open the .safetensors file "
                            "and copy its download link (…/resolve/main/your-lora.safetensors).")
    if not re.match(r"^https?://", u, re.I):
        raise NanoodleError("LoRA must be a direct https URL to a .safetensors file "
                            "(HuggingFace or any host).")
    return u


def _lora_family(model):
    m = str(model or "")
    if re.search(r"spicy", m, re.I):
        return None
    if re.search(r"p-image", m, re.I):
        return "pimage"
    if re.search(r"klein", m, re.I):
        return "flux2klein"
    if re.search(r"flux-2", m, re.I):
        return "flux2dev"
    if re.search(r"z-image", m, re.I):
        return "zimage"
    if re.search(r"ltx", m, re.I):
        return "ltx"
    if re.search(r"lora", m, re.I):
        return "flux"
    return None


def _image_takes_lora(model_id):
    mid = str(model_id or "")
    if re.search(r"inpaint", mid, re.I):
        return False
    if re.search(r"klein", mid, re.I):
        return True
    return re.search(r"(^|[-/])lora($|[-/])", mid, re.I) is not None


def _model_takes_lora(kind, model_id):
    if not model_id or _lora_family(model_id) is None:
        return False
    return True if kind == "video" else _image_takes_lora(model_id)


def _lora_cap(model):
    fam = _lora_family(model)
    if fam == "flux2dev":
        return 4
    if fam in ("flux2klein", "zimage", "ltx"):
        return 3
    return 1  # flux-lora, pimage — single slot


def _node_loras(node):
    f = node.fields
    if isinstance(f.get("loras"), list):
        return f["loras"]
    if str(f.get("loraUrl") or "").strip() or (f.get("loraStrength") or "") != "":
        return [{"url": f.get("loraUrl") or "", "strength": f.get("loraStrength") or ""}]
    return []


def _lora_scale(strength):
    if strength is None or strength == "":
        return 1
    try:
        n = float(strength)
    except (TypeError, ValueError):
        return 1  # play.html: isNaN → 1
    return int(n) if n == int(n) else n


def _lora_body_for(model, items):
    fam = _lora_family(model)
    if fam == "pimage":
        return {"lora_weights": items[0]["url"], "lora_scale": items[0]["scale"]}
    if fam in ("flux2dev", "flux2klein", "zimage", "ltx"):
        body = {}
        for i, it in enumerate(items):
            body["lora_url_%d" % (i + 1)] = it["url"]
            body["lora_scale_%d" % (i + 1)] = it["scale"]
        return body
    if len(items) == 1:
        return {"lora_url": items[0]["url"], "lora_strength": items[0]["scale"]}
    return {"loras": [{"path": it["url"], "scale": it["scale"]} for it in items]}


def _lora_kind(node_type):
    return "image" if node_type in ("image", "edit", "inpaint") else "video"


def _lora_params(node):
    """Authored LoRAs -> the per-family request keys (play.html loraParams)."""
    model = node.fields.get("model")
    if not _model_takes_lora(_lora_kind(node.type), model):
        return {}
    rows = [r for r in _node_loras(node)
            if isinstance(r, dict) and str(r.get("url") or "").strip()]
    if not rows:
        return {}
    items = [{"url": _normalize_lora_url(r.get("url")), "scale": _lora_scale(r.get("strength"))}
             for r in rows[:_lora_cap(model)]]
    return _lora_body_for(model, items)


# ---- custom-civitai AIR (play.html normalizeCustomCivitaiAir / isValidCustomAir)

_AIR_VALID_RE = re.compile(
    r"^(civitai:\d+@\d+|persona:\d+@\d+|runware:[^\s@]+@[^\s@]+)$", re.I)


def _normalize_custom_civitai_air(raw):
    s = str(raw or "").strip()
    if not s:
        return ""
    if re.match(r"^civitai:\d+@\d+", s, re.I):
        return re.sub(r"^civitai:", "civitai:", s, flags=re.I)
    if re.match(r"^persona:\d+@\d+", s, re.I):
        return re.sub(r"^persona:", "persona:", s, flags=re.I)
    if re.match(r"^runware:[^\s@]+@[^\s@]+$", s, re.I):
        return re.sub(r"^runware:", "runware:", s, flags=re.I)
    bare = re.match(r"^(\d+)@(\d+)$", s)
    if bare:
        return "civitai:%s@%s" % (bare.group(1), bare.group(2))
    mid = re.search(r"civitai\.com/models/(\d+)", s, re.I)
    vid = re.search(r"[?&]modelVersionId=(\d+)", s, re.I)
    if mid and vid:
        return "civitai:%s@%s" % (mid.group(1), vid.group(1))
    return s


def _collect_ports(inp, rx):
    def idx(name):
        m = re.search(r"(\d+)$", name)
        return int(m.group(1)) if m else 1
    keys = sorted((k for k in inp if rx.match(k)), key=idx)
    return [_as_url(inp[k]) for k in keys if inp[k]]


def _audio_input_part(url):
    """Wired audio data: URL -> OpenAI-style input_audio part (play.html audioInputPart).

    Callers must inline https URLs first (engine.fetch_media) — SPEC-engine
    mandates base64 bytes ("data:<base64 body, no data: prefix>"), and shipping
    a raw URL string as "base64 data" makes a paid call with garbage audio.
    """
    url = _as_url(url)
    if not url:
        return None
    if not re.match(r"^data:", url, re.I):
        raise NanoodleError("audio input must be a data: URL — download the clip "
                            "and inline it before building the chat part", code="invalid-input")
    if len(url) > MEDIA_INLINE_MAX:
        raise NanoodleError("audio clip is too large to inline (~4 MB send limit) — use a shorter clip", code="body-too-large")
    comma = url.find(",")
    head = url[:comma] if comma >= 0 else ""
    data = url[comma + 1:] if comma >= 0 else url
    m = re.match(r"data:([^;]+)", head)
    fmt = ((m.group(1).split("/")[1] if m else "") or "wav").lower()
    if fmt in ("mpeg", "mp3"):
        fmt = "mp3"
    elif fmt in ("x-wav", "wave"):
        fmt = "wav"
    return {"type": "input_audio", "input_audio": {"data": data, "format": fmt}}


# ---- chat family -----------------------------------------------------------

def _chat_body(node, messages):
    temperature = number_of(node.fields.get("temperature"))
    return {"model": _mdl(node), "messages": messages,
            "temperature": 0.8 if temperature is None else temperature}


def _build_user_message(prompt, imgs, audio_part=None):
    parts_needed = bool(imgs) or audio_part is not None
    if not parts_needed:
        return {"role": "user", "content": prompt}
    content = [{"type": "text", "text": prompt}]
    content += [{"type": "image_url", "image_url": {"url": u}} for u in imgs]
    if audio_part is not None:
        content.append(audio_part)
    return {"role": "user", "content": content}


def _parse_chat_text(j, show_thinking=False):
    msg = ((j.get("choices") or [{}])[0] or {}).get("message") or {}
    txt = msg.get("content")
    if txt is None or txt == "":  # SPEC-engine: null/EMPTY content both error
        raise NanoodleError("no text in response")
    if isinstance(txt, list):
        txt = "".join(p.get("text") or "" for p in txt)
    if show_thinking and msg.get("reasoning"):
        txt = "```thinking\n%s\n```\n\n%s" % (msg["reasoning"], txt)
    return txt


def _inline_hosted_audio(engine, url):
    """Hosted audio (music/tts nodes return https CDN URLs verbatim) -> download
    and inline as a data: URL: the chat input_audio part carries bytes, never a
    URL (mirrors JS client.fetchMediaDataUrl)."""
    data, ctype = engine.fetch_media(url, run_bound=True)
    mime = (ctype or "").split(";")[0].strip().lower()
    if not mime or mime in ("application/octet-stream", "binary/octet-stream"):
        mime = None  # make_data_url sniffs magic bytes when the CDN's type is generic
    return make_data_url(data, mime)


def _run_llm(engine, node, inp, on_cost):
    f = node.fields
    prompt = _prompt_of(node)
    imgs = _collect_ports(inp, IMG_PORT_RE)
    audio_src = _as_url(inp["audio"]) if inp.get("audio") else None
    if audio_src and re.match(r"^https?:", audio_src, re.I):
        audio_src = _inline_hosted_audio(engine, audio_src)
    audio_part = _audio_input_part(audio_src) if audio_src else None
    messages = []
    if _fstr(node, "system").strip():
        messages.append({"role": "system", "content": _fstr(node, "system").strip()})
    messages.append(_build_user_message(prompt, imgs, audio_part))
    body = _chat_body(node, messages)
    # A blank or zero cap (" ", "0") is no cap, as the estimate prices it
    # (is_unset); non-numeric degrades gracefully (play.html: +maxTokens -> NaN -> null)
    if not is_unset(f.get("maxTokens")) and math.isfinite(js_number(f["maxTokens"])):
        body["max_tokens"] = int(js_number(f["maxTokens"]))
    if f.get("format") == "JSON":
        body["response_format"] = {"type": "json_object"}
    if f.get("reasoningEffort") and f["reasoningEffort"] != "default":
        body["reasoning_effort"] = f["reasoningEffort"]
    j = engine._billed_json(engine._post_json(CHAT_ENDPOINT, body), on_cost)
    show = is_true(f.get("showThinking"))
    return {"text": _parse_chat_text(j, show_thinking=show)}


def _run_vision(engine, node, inp, on_cost):
    q = (_fstr(node, "q") or "Describe this image.").strip() or "Describe this image."
    messages = [{"role": "user", "content": [
        {"type": "text", "text": q},
        {"type": "image_url", "image_url": {"url": _as_url(inp["image"])}},
    ]}]
    j = engine._billed_json(engine._post_json(CHAT_ENDPOINT, _chat_body(node, messages)), on_cost)
    return {"text": _parse_chat_text(j)}


def _catalog_item(catalog, kind, model_id):
    items = catalog.get(kind) if isinstance(catalog, dict) else None
    if not isinstance(items, list):
        return None
    for it in items:
        if isinstance(it, dict) and it.get("id") == model_id:
            return it
    return None


def _run_decide(engine, node, inp, on_cost):
    """⚖️ Decide: one typed question to a NanoGPT decision model (twin of nanoodle-js / the editor).

    Bills the response's real usage.cost (pick = both calls). A closed yes/no gate raises
    decide.DecideGateClosed, which Workflow.run() settles as status "gated" (not an error).
    """
    model = _mdl(node)
    it = _catalog_item(engine.catalog, "chat", model)
    # a catalog row WITHOUT decision_input (e.g. the non-detailed /api/v1/models list) is
    # "unknown" (permissive launch limits), not text-only
    di = it.get("decision_input") if it else None
    lim = decide_image_limits(di, bool(di))

    def send(body):
        return engine._billed_json(engine._post_json(DECIDE_ENDPOINT, body), on_cost, usage_cost=True)

    def fit(url, max_dim, budget):
        from .local_media import fit_image_jpeg
        return fit_image_jpeg(url, max_dim, budget, **engine._local_opts())

    text = inp.get("text")
    if isinstance(text, MediaRef):
        text = text.url
    def media(out):
        if out and out.get("image") and not isinstance(out["image"], MediaRef):
            out["image"] = engine._media_ref(out["image"])
        return out

    try:
        return media(decide_run(node.fields, model, text, _collect_ports(inp, IMG_PORT_RE),
                                lim, send, fit))
    except DecideGateClosed as e:
        media(e.out)
        raise


# ---- image family (/v1/images/generations) ---------------------------------

def _multi_out(urls, layers):
    """edit/inpaint surface EVERY image a model returns. ``image`` stays the
    first — the long-standing single-output contract, unchanged for existing
    graphs — ``images`` carries them all in response order (mirroring the
    image node's variations output), and when response items carry layer
    metadata (layer-decomposition models), ``layers`` carries it aligned by
    index with ``images``. Fixed-batch models (midjourney fixed_image_count: 4)
    surface their variants the same way; nothing returned is dropped silently."""
    out = {"image": urls[0], "images": urls}
    if layers is not None:
        out["layers"] = layers
    return out


def _image_model_opts(opts):
    """Model knobs cannot replace node-owned request fields or routing/auth."""
    if not isinstance(opts, dict):
        return {}
    protected = re.compile(r"^(?:model|prompt|size|n|responseformat|image|images|imageurl|imagedataurl|mask|maskurl|maskdataurl|key|apikey|xapikey|token|accesstoken|authorization|auth|headers|url|endpoint|baseurl|method|body|credentials|proxy|runid|requestid|isapirequest|paymentsource|paymentid|tojson|proto|prototype|constructor)$", re.I)
    return {k: v for k, v in opts.items()
            if not protected.match(re.sub(r"[_-]", "", k))}


def _gen_image(engine, node, on_cost, prompt, n=1, image_data_url=None, mask_data_url=None, items=False):
    f = node.fields
    # A blank or zero size (is_unset: " ", "0") is no size: the default goes
    # out, as the estimate prices it.
    body = {"model": _mdl(node), "size": "1024x1024" if is_unset(f.get("size")) else f["size"],
            "n": n, "response_format": "b64_json"}
    if prompt:
        body["prompt"] = prompt  # omit when blank — upscalers run with no instruction
    if image_data_url:
        body["imageDataUrl"] = image_data_url
    if mask_data_url:
        body["maskDataUrl"] = mask_data_url
    body.update(_image_model_opts(f.get("modelOpts")))
    body.update(_lora_params(node))  # authored LoRAs ride on image/edit/inpaint (imgExtra)
    seed = number_of(f.get("seed"))
    if seed is not None:
        body["seed"] = seed
    if f.get("model") == "custom-civitai":
        # normalize + validate the AIR BEFORE the paid call (play.html imgExtra)
        air = _normalize_custom_civitai_air(f.get("customCivitaiAir"))
        if not air:
            raise NanoodleError("select an AIR model — pick a Runware preset or paste "
                                "civitai:/runware:/persona:…")
        if not _AIR_VALID_RE.match(air):
            raise NanoodleError("AIR must look like civitai:MODEL@VERSION, runware:id@rev, "
                                "or persona:MODEL@VERSION")
        body["customCivitaiAir"] = air
    j = engine._billed_json(engine._post_json(IMG_ENDPOINT, body), on_cost)
    pairs = []
    for d in (j.get("data") or []):
        if d.get("b64_json"):
            pairs.append(("data:%s;base64,%s" % (b64_image_mime(d["b64_json"]), d["b64_json"]), d.get("layer")))
        elif d.get("url"):
            pairs.append((d["url"], d.get("layer")))
    if not pairs:
        raise NanoodleError("no image in response")
    urls = [engine._media_ref(u) for u, _layer in pairs]
    if not items:
        return urls
    # items=True: also return the per-item `layer` metadata aligned by index
    # (layer-decomposition models return {z_index, name, description,
    # bounding_box} per item), or None when no item carries any. Items with
    # neither b64_json nor url drop out of both lists.
    layers = [layer for _u, layer in pairs]
    return urls, (layers if any(l is not None for l in layers) else None)


def _run_image(engine, node, inp, on_cost):
    prompt = _prompt_of(node)
    want = max(1, int(number_of(node.fields.get("variations")) or 1))
    urls = _gen_image(engine, node, on_cost, prompt, n=want)
    return {"image": urls[_sel_index(node, len(urls))], "images": urls}


def _run_edit(engine, node, inp, on_cost):
    imgs = _collect_ports(inp, EDIT_IMG_RE)
    prompt = _fstr(node, "prompt").strip()
    if sum(len(u) for u in imgs) > MEDIA_INLINE_MAX:
        raise NanoodleError("reference images too large (~4 MB combined limit) — use fewer or smaller images", code="body-too-large")
    src = imgs if len(imgs) > 1 else imgs[0]
    urls, layers = _gen_image(engine, node, on_cost, prompt, image_data_url=src, items=True)
    return _multi_out(urls, layers)


def _run_inpaint(engine, node, inp, on_cost):
    source = _as_url(inp.get("image")) or node.fields.get("image")
    mask = _as_url(inp.get("mask")) or node.fields.get("mask")
    prompt = _prompt_of(node, err="no prompt — say what to paint into the brushed area")
    # v1 caveat: the browser composites the mask onto black at source size; this
    # library passes the mask through verbatim (white = repaint).
    urls, layers = _gen_image(engine, node, on_cost, prompt, image_data_url=source, mask_data_url=mask, items=True)
    return _multi_out(urls, layers)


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
    model = _catalog_item(catalog, "video", _mdl(node)) or {}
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
    body = {"model": _mdl(node)}
    # 3D omits an empty prompt so an image-only model isn't sent a blank string.
    if not (media_kind == "model3d" and not str(prompt or "").strip()):
        body["prompt"] = prompt
    dims = _video_dims(node, getattr(engine, "catalog", None))
    body.update(dims)
    body.update(extra_body.pop("_sources", {}))
    if node.type in ("tvideo", "ivideo", "vedit"):
        # authored LoRAs (play.html: only these runs pass opts.lora to genVideo)
        body.update(_lora_params(node))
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
    j = engine._billed_json(engine._post_json(VIDEO_SUBMIT, body), on_cost)
    run_id = j.get("runId") or j.get("id")
    if not run_id:
        raise NanoodleError("no runId returned", code="job-failed")
    engine.note_run_id(node, run_id)
    t0 = time.monotonic()
    # None = wait forever (default). Finite seconds = headless/CI cap. Run deadline
    # still outranks via check_cancel/sleep. 3D always stops at 25 minutes.
    cap = engine.timeout_video
    if media_kind == "model3d":
        cap = MODEL3D_DEADLINE_S if cap is None else min(cap, MODEL3D_DEADLINE_S)
    deadline = float("inf") if cap is None else t0 + cap
    path = VIDEO_STATUS + "?requestId=" + urllib.parse.quote(str(run_id))
    for s in engine._poll_statuses(path, engine.poll_video, deadline):
        data = s.get("data") if isinstance(s.get("data"), dict) else None
        st = str((data or {}).get("status") or s.get("status") or "").upper()
        engine.note_poll(node, run_id, st, time.monotonic() - t0)
        if engine._poll_time_left(deadline) <= 0:
            break
        if st in ("COMPLETED", "SUCCEEDED"):
            if media_kind == "model3d":
                url = _model3d_status_url(s)
                if not url:
                    raise NanoodleError("completed but no model url")
                ref = engine._media_ref(url, mime="model/gltf-binary")
                if want_assets:
                    return ref, _asset_outputs(engine, _parse_status_assets(s), url, "model3d")
                return ref
            out = (data or {}).get("output") or s.get("output") or {}
            url = None
            video = out.get("video")
            if isinstance(video, dict):
                url = video.get("url")
            if not url:
                url = out.get("url")
            if not url and isinstance(video, list) and video:
                url = (video[0] or {}).get("url")
            if not url:
                raise NanoodleError("completed but no video url")
            ref = engine._media_ref(engine.resolve_content_url(url))
            if want_assets:
                return ref, _asset_outputs(engine, _parse_status_assets(s), url, "video")
            return ref
        if st in ("FAILED", "ERROR", "CANCELED", "CANCELLED", "CONTENT_POLICY_VIOLATION"):
            prefix = "3D failed: " if media_kind == "model3d" else "video failed: "
            raise NanoodleError(prefix + str((data or {}).get("error") or st), code="job-failed")
    if (media_kind == "model3d" and cap >= MODEL3D_DEADLINE_S
            and (engine.timeout_video is None or engine.timeout_video >= MODEL3D_DEADLINE_S)):
        raise NanoodleError(
            "still building after 25 minutes — the job may still be running on NanoGPT's side", code="timeout")
    raise NanoodleError("video timed out (%d s) — the job may still be running on NanoGPT's side"
                        % int(cap if cap is not None else engine.timeout_video), code="timeout")


def _video_references(engine, node, inp):
    """Send the ordered reference ports using the catalog's key and limit."""
    refs = _collect_ports(inp, REF_PORT_RE)
    if not refs:
        return {}
    model = _mdl(node)
    item = _catalog_item(getattr(engine, "catalog", None), "video", model)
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
    return {key: [engine.resolve_content_url(url) for url in refs[:cap if cap > 0 else 4]]}


def _run_tvideo(engine, node, inp, on_cost):
    prompt = _prompt_of(node)
    extra = _video_references(engine, node, inp)
    ref, assets = _gen_video(engine, node, on_cost, prompt, extra, want_assets=True)
    return {"video": ref, **assets}


def _run_ivideo(engine, node, inp, on_cost):
    prompt = _fstr(node, "prompt").strip()
    extra = {"_sources": {"imageDataUrl": _as_url(inp["image"])}}
    if inp.get("endframe"):
        extra["_sources"]["last_image"] = _as_url(inp["endframe"])
    ref, assets = _gen_video(engine, node, on_cost, prompt, extra, want_assets=True)
    return {"video": ref, **assets}


def _vedit_takes_keyframes(engine, model_id):
    """True unless the opt-in catalog shows the model has no `keyframes`
    array param. Mirror of nanoodle-js vEditTakesKeyframes: no catalog /
    unknown model sends the wire (it was authored deliberately)."""
    it = _catalog_item(getattr(engine, "catalog", None), "video", model_id)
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
    prompt = _fstr(node, "prompt").strip()
    src = engine.resolve_content_url(_as_url(inp["video"]))
    sources = {"videoUrl": src} if re.match(r"^https?:", src) else {"videoDataUrl": src}
    extra = {"_sources": sources, **_video_references(engine, node, inp)}
    item = _catalog_item(getattr(engine, "catalog", None), "video", _mdl(node))
    if inp.get("image"):
        # Motion transfer models take a character image alongside the video.
        # A stale wire must not send a photo to a plain video-edit model.
        arch = (item or {}).get("architecture") or {}
        mods = arch.get("input_modalities")
        if not isinstance(mods, list):
            mods = str(arch.get("modality") or "").split("->")[0].split("+")
        if item is None or ("image" in mods and "video" in mods and "text" not in mods):
            extra["imageDataUrl"] = engine.resolve_content_url(_as_url(inp["image"]))
    # Keyframe still (models whose catalog declares a `keyframes` array param —
    # LTX-2.5 Shot Edit REQUIRES one): the wired still + fields.keyframeTime
    # ride as keyframes=[{time, image_url}]; _gen_video applies extra_body
    # after modelOpts, so the wire wins over any stored copy. Catalog-gated
    # like the JS twin: a stale wire on a model without the param never sends.
    if inp.get("keyframe") and _vedit_takes_keyframes(engine, _mdl(node)):
        kf_url = engine.resolve_content_url(_as_url(inp["keyframe"]))
        extra["keyframes"] = [{"time": _keyframe_time(node), "image_url": kf_url}]
    elif (_catalog_item(getattr(engine, "catalog", None), "video", _mdl(node)) is not None
          and not _vedit_takes_keyframes(engine, _mdl(node))):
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
        bg = engine.resolve_content_url(_as_url(inp["background"]))
        if not re.fullmatch(r"https://\S+", bg, re.IGNORECASE):
            raise NanoodleError("Use the sample background or connect an image with a public HTTPS URL.")
        extra["background_image"] = bg
    ref, assets = _gen_video(engine, node, on_cost, prompt, extra, want_assets=True)
    return {"video": ref, **assets}


def _run_lipsync(engine, node, inp, on_cost):
    needs_portrait = lipsync_needs_portrait(_mdl(node), engine.catalog)
    prompt = _fstr(node, "prompt").strip()
    aud = _as_url(inp["audio"])
    sources = {}
    if needs_portrait and inp.get("image"):
        # A wired image is NOT forwarded for audio-only models (JS twin):
        # their submit takes the track alone.
        sources["imageDataUrl"] = _as_url(inp["image"])
    sources.update({"audioUrl": aud} if re.match(r"^https?:", aud) else {"audioDataUrl": aud})
    return {"video": _gen_video(engine, node, on_cost, prompt, {"_sources": sources})}


# ---- audio family (music / tts / remix) -------------------------------------

# (field, type, default) — sent only when non-empty and != default (play.html AUDIO_PARAMS)
_AUDIO_PARAMS = {
    "music": [("lyrics", "text", None), ("instrumental", "boolean", None),
              ("duration", "number", None), ("negative_prompt", "text", None),
              ("seed", "number", None), ("response_format", "text", "mp3")],
    "tts": [("voice", "text", None), ("speed", "number", 1),
            ("instructions", "text", None), ("response_format", "text", "mp3")],
    "remix": [("lyrics", "text", None), ("duration", "number", None),
              ("response_format", "text", "mp3")],
}


def _sends_audio_length(node, catalog):
    """Whether a Music or Remix length may go out, decided from the catalog as
    the JavaScript runner decides it.

    A model the catalog lists with parameters gets a length only when its entry
    gives a duration range (min_duration and max_duration), and a Remix model
    only when it also bills per second. Any other such model makes its own
    default length, so the length is left out and the estimate prices that
    default. With no catalog, a model it does not list, or an entry with no
    parameters, the length goes out as set.
    """
    model = node.fields.get("model")
    item = _catalog_item(catalog, "audio", model) if model else None
    sp = item.get("supported_parameters") if item else None
    if not _js_truthy(sp):
        return True
    if not (isinstance(sp, dict) and sp.get("min_duration") is not None and sp.get("max_duration") is not None):
        return False
    if node.type != "remix":
        return True
    pricing = item.get("pricing")
    return js_number(pricing.get("per_second") if isinstance(pricing, dict) else None) > 0


def _collect_audio_params(node, catalog=None):
    body = {}
    for (fid, ftype, default) in _AUDIO_PARAMS.get(node.type, []):
        v = node.fields.get(fid)
        if ftype == "boolean":
            if is_true(v):
                body[fid] = True
            continue
        if v is None or v == "":
            continue
        if fid == "duration":
            # A zero or False length (is_unset) is no length: left out, as the
            # estimate prices it. A length is read the way the estimate reads it,
            # so "0x10" is 16 s, and goes out only where the catalog takes it
            # (_sends_audio_length). Written as JavaScript writes it: text past
            # the largest number ("1e400") goes out as null, and a whole number
            # from 1e21 up in exponent form.
            num = math.nan if is_unset(v) else js_number(v)
            if num == num and _sends_audio_length(node, catalog):
                if not math.isfinite(num):
                    body[fid] = None
                else:
                    body[fid] = int(num) if num == int(num) and abs(num) < 1e21 else num
            continue
        if ftype == "number":
            num = number_of(v)
            if num is None or (default is not None and num == default):
                continue
            body[fid] = num
            continue
        if default is not None and v == default:
            continue
        body[fid] = v
    extra = str(node.fields.get("extraJson") or "").strip()
    if extra:
        try:
            body.update(json.loads(extra))
        except ValueError:
            raise NanoodleError("advanced params: invalid JSON", code="invalid-setting")
    if node.type in ("music", "remix"):
        # surface-one-track contract: drop every song-count key (omit = one track)
        for k in list(body.keys()):
            if _SONG_COUNT_RE.match(k) or _SONG_COUNT_LOOSE_RE.search(k):
                del body[k]
    return body


def _poll_audio(engine, node, model, submit_json):
    run_id = submit_json.get("runId") or submit_json.get("id")
    engine.note_run_id(node, run_id)
    qs = {"runId": str(run_id), "model": model}
    if submit_json.get("cost") is not None:
        qs["cost"] = str(submit_json["cost"])
    if submit_json.get("paymentSource"):
        qs["paymentSource"] = str(submit_json["paymentSource"])
    if submit_json.get("isApiRequest") is not None:
        v = submit_json["isApiRequest"]
        qs["isApiRequest"] = "true" if v is True else ("false" if v is False else str(v))
    query = urllib.parse.urlencode(qs)
    t0 = time.monotonic()
    deadline = t0 + engine.timeout_audio
    for s in engine._poll_statuses(AUDIO_STATUS + "?" + query, engine.poll_audio, deadline):
        st = str(s.get("status") or "").lower()
        engine.note_poll(node, run_id, st, time.monotonic() - t0, queue=s.get("queuePosition"))
        if engine._poll_time_left(deadline) <= 0:
            break
        if st in ("completed", "succeeded"):
            data = s.get("data") if isinstance(s.get("data"), dict) else {}
            url = s.get("audioUrl") or s.get("url") or data.get("audioUrl") or data.get("url")
            if not url:
                raise NanoodleError("completed but no audio url")
            return url
        if st in ("error", "failed", "content_policy_violation", "canceled", "cancelled"):
            raise NanoodleError("audio failed: " + str(s.get("error") or s.get("message") or st), code="job-failed")
    raise NanoodleError("audio timed out (%d s)" % int(engine.timeout_audio), code="timeout")


def _gen_audio(engine, node, on_cost, text, extra):
    body = dict({"model": _mdl(node), "input": text})
    body.update(extra)
    if _AUDIO_PROMPT_MODEL_RE.search(_mdl(node).strip()):
        if body.get("prompt") is None or not str(body["prompt"]).strip():
            body["prompt"] = text
        body.pop("input", None)
    resp = engine._post_json(AUDIO_ENDPOINT, body)
    mime = _response_mime(resp)
    if _is_json_mime(mime):
        j = engine._billed_json(resp, on_cost)
        data = j.get("data") if isinstance(j.get("data"), dict) else {}
        url = j.get("url") or j.get("audioUrl") or data.get("url") or data.get("audioUrl")
        if not url and (j.get("runId") or j.get("id")):
            url = _poll_audio(engine, node, body["model"], j)
        if not url:
            raise NanoodleError("no audio url in response")
        return engine._media_ref(url)
    # binary body: the audio bytes; pin the mime from the requested format when
    # the response type is missing or generic
    on_cost(*engine._cost_from_headers(resp))
    if not mime or mime in _GENERIC_BINARY_MIMES:
        fmt = str(extra.get("response_format") or "mp3")
        mime = _AUDIO_MIME.get(fmt, "audio/mpeg")
    return MediaRef(make_data_url(resp.body, mime), mime=mime, fetcher=engine.fetch_media)


def _run_music(engine, node, inp, on_cost):
    text = _fstr(node, "prompt").strip()
    if not text:
        raise NanoodleError("no text", code="missing-input")
    params = _collect_audio_params(node, getattr(engine, "catalog", None))
    return {"audio": _gen_audio(engine, node, on_cost, text, params)}


def _run_tts(engine, node, inp, on_cost):
    text = _fstr(node, "prompt").strip()
    if not text:
        raise NanoodleError("no text", code="missing-input")
    return {"audio": _gen_audio(engine, node, on_cost, text, _collect_audio_params(node))}


def _run_remix(engine, node, inp, on_cost):
    text = _fstr(node, "prompt").strip()
    if not text:
        raise NanoodleError("no prompt — describe the cover / extension first", code="missing-input")
    extra = _collect_audio_params(node, getattr(engine, "catalog", None))
    src = _as_url(inp["audio"])
    # Match the editor. MiniMax Cover takes a hosted source in audio_url.
    # A source saved in advanced parameters wins over the connected track.
    hosted = re.match(r"^https?:", src, re.I)
    cover = str(_mdl(node)).strip().lower() == "minimax/music-cover"
    saved = str(extra.get("audio_url") or "").strip()
    if cover and (saved or hosted):
        if not saved:
            extra["audio_url"] = src
        extra.pop("audio", None)
    else:
        if not hosted and len(src) > MEDIA_INLINE_MAX:
            raise NanoodleError("source audio is too large to inline (~4 MB send limit) — use a shorter clip", code="body-too-large")
        extra["audio"] = src
    return {"audio": _gen_audio(engine, node, on_cost, text, extra)}


# ---- transcribe --------------------------------------------------------------

def _run_transcribe(engine, node, inp, on_cost):
    src = _as_url(inp["audio"])
    if src.startswith("data:"):
        mime, data = parse_data_url(src)
    else:
        data, ctype = engine.fetch_media(src, run_bound=True)
        mime = (ctype or "audio/mpeg").split(";")[0].strip() or "audio/mpeg"
    if len(data) > TRANSCRIBE_MAX_BYTES:
        raise NanoodleError("this clip is too big to transcribe directly (~3.5 MB max) — use a shorter clip",
                            code="body-too-large")
    ext = (mime.split("/")[1] if "/" in mime else "mp3").split(";")[0] or "mp3"
    fields = {"model": _mdl(node)}
    language = (_fstr(node, "language") or "auto").strip()
    if language:
        fields["language"] = language
    ctype, body = encode_multipart(fields, "file", "audio." + ext, data, mime)
    headers = engine._auth_headers()
    headers["Content-Type"] = ctype  # boundary set by our encoder; no other Content-Type
    resp = engine._paid_send("POST", engine.base_url + TRANSCRIBE_ENDPOINT, headers, body)
    if not (200 <= resp.status < 300):
        engine._raise_http(resp)
    j = engine._billed_json(resp, on_cost)
    data_obj = j.get("data") if isinstance(j.get("data"), dict) else {}
    txt = j.get("transcription")
    if txt is None:
        txt = j.get("text")
    if txt is None:
        txt = data_obj.get("transcription")
    if txt is None:
        txt = data_obj.get("text")
    if txt is None:
        raise NanoodleError("no transcription in response")
    return {"text": txt}


# ---- local nodes --------------------------------------------------------------

def _run_text(engine, node, inp, on_cost):
    return {"text": _fstr(node, "text")}


def _run_upload(field):
    def run(engine, node, inp, on_cost):
        v = node.fields.get(field)
        if not v:
            # skipped optional input: yield an empty value and let the run continue.
            # Consumers drop empty media (_collect_ports filters falsy values).
            return {field: ""}
        url = _as_url(v)
        # Resolve only the public input files shipped with the article examples.
        if re.fullmatch(r"examples/field-notes/media/\d{2}-[a-z0-9-]+\.(?:wav|mp3|mp4|jpg|png|webp)", url):
            url = "https://nanoodle.com/" + url
        return {field: engine._media_ref(url) if not isinstance(v, MediaRef) else v}
    return run


def _run_choice(engine, node, inp, on_cost):
    return {"text": chosen_option(choice_options(node.fields.get("options")), node.fields.get("selected"))}


def _run_join(engine, node, inp, on_cost):
    sep = _fstr(node, "sep", " ").replace("\\n", "\n")
    return {"text": sep.join(v for v in (inp.get("a"), inp.get("b")) if v)}


# ---- local media (ffmpeg on PATH) ---------------------------------------------

def _media_url(v):
    if isinstance(v, MediaRef):
        return v.url
    return v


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
        _media_url(img), node.fields.get("mode") or "fit",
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
        _media_url(vid),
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
    ordered = [clip for k in keys if (clip := _media_url(inp[k]))]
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
        _media_url(inp["video"]), _media_url(inp["audio"]), loop=loop,
        **engine._local_opts()))}


def _run_trim(engine, node, inp, on_cost):
    from .local_media import trim_audio_to_wav
    engine.check_cancel()
    start = number_of(node.fields.get("start")) or 0
    length = number_of(node.fields.get("length")) or 0
    if length <= 0:
        length = 30
    return {"audio": engine._media_ref(trim_audio_to_wav(
        _media_url(inp["audio"]), start, length, 16000, **engine._local_opts()))}


def _run_extractaudio(engine, node, inp, on_cost):
    from .local_media import extract_audio_to_wav
    engine.check_cancel()
    start = number_of(node.fields.get("start")) or 0
    length = max(0, number_of(node.fields.get("length")) or 0)
    return {"audio": engine._media_ref(extract_audio_to_wav(
        _media_url(inp["video"]), start, length, 16000, **engine._local_opts()))}


def _run_mupload(engine, node, inp, on_cost):
    v = node.fields.get("model")
    if not v:   # skipped optional input
        return {"model": ""}
    ref = v if isinstance(v, MediaRef) else engine._media_ref(_as_url(v))
    if not ref.mime:
        path = urllib.parse.urlsplit(ref.url).path
        ref.mime = MODEL_FILE_MIMES.get(os.path.splitext(path)[1].lower(), "model/gltf-binary")
    return {"model": ref}


def _run_model3d(engine, node, inp, on_cost):
    from .estimate import MODEL3D_IMAGE_DEFAULT, MODEL3D_IMAGE_KEYS, model3d_input_mods, model3d_view_spec
    node.fields["model"] = _mdl(node) or MODEL3D_IMAGE_DEFAULT
    mods = model3d_input_mods(node.fields["model"], engine.catalog)
    prompt = _fstr(node, "prompt").strip() if mods["text"] else ""
    image = ""
    if mods["image"]:
        raw = inp.get("image") if inp.get("image") not in (None, "") else node.fields.get("image")
        image = (_as_url(raw) or "") if raw else ""
        if isinstance(image, str):
            image = image.strip()
        else:
            image = ""
    mesh = ""
    if mods.get("mesh"):
        raw = inp.get("model")
        mesh = (_as_url(raw) or "") if raw else ""
        mesh = mesh.strip() if isinstance(mesh, str) else ""
    views = [_as_url(view) for view in _collect_ports(inp, VIEW_PORT_RE)] if image and not mesh else []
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


def _run_cleanvoice(engine, node, inp, on_cost):
    from . import cleanvoice as cv
    src = cv.clean_voice_source(inp, node.fields)
    # Attribute lookup so tests can patch nanoodle.cleanvoice.clean_voice_media_seconds.
    secs = cv.clean_voice_media_seconds(src["url"], cancel_check=engine.check_cancel,
                                       deadline=engine._deadline_now())
    if not str(node.fields.get("model") or "").strip():
        node.fields["model"] = cv.CLEANVOICE_DEFAULT_MODEL
    extra = cv.clean_voice_extra(src["url"], secs)
    try:
        audio = _gen_audio(engine, node, on_cost, "", extra)
    except NodeCancelled:
        raise
    except NanoodleError as e:
        mapped = cv.clean_voice_error(e)
        if mapped is not e:
            raise mapped from e
        raise
    return {"audio": audio}


def _run_endpoint(engine, node, inp, on_cost):
    from . import endpoint as ep
    target = ep.endpoint_resolve_target(node, inp)
    ok = ep.endpoint_url_ok(target["url"])
    if ok is not True:
        raise NanoodleError(str(ok), code="invalid-setting")
    engine.check_cancel()
    body = ep.endpoint_request_body(target["mode"], node, inp)
    headers = ep.endpoint_headers(node.fields.get("auth"))
    try:
        resp = engine.http("POST", target["url"], headers=headers, body=json.dumps(body),
                           timeout=engine._http_timeout_now())
    except NodeCancelled:
        raise
    except NanoodleError as e:
        raise NanoodleError(ep.endpoint_fetch_error(e, target["url"]), code=e.code or "network") from e
    if not (200 <= resp.status < 300):
        raise NanoodleError(ep.endpoint_http_error(resp.status, resp.text()), code="http", status=resp.status)
    # The graph's own server. Never the NanoGPT key, never x402, never on_cost.
    return ep.endpoint_parse_response(target["mode"], resp, engine)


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
    "llm": _run_llm,
    "vision": _run_vision,
    "decide": _run_decide,
    "image": _run_image,
    "edit": _run_edit,
    "inpaint": _run_inpaint,
    "tvideo": _run_tvideo,
    "ivideo": _run_ivideo,
    "model3d": _run_model3d,
    "vedit": _run_vedit,
    "lipsync": _run_lipsync,
    "music": _run_music,
    "tts": _run_tts,
    "remix": _run_remix,
    "transcribe": _run_transcribe,
    "cleanvoice": _run_cleanvoice,
    "endpoint": _run_endpoint,
}
