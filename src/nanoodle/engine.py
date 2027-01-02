"""Run one step at a time against NanoGPT: sending, paying, polling and stopping.

``Engine`` owns what every step shares. The requests themselves are put together
in chat_nodes, image_nodes, audio_nodes and video_nodes. A run may fetch
public model lists for settings. The node type determines its endpoint.
"""

import atexit
import contextlib
import json
import re
import sys
import threading
import time
import urllib.parse
import warnings as _warnings
from concurrent.futures import Future, wait
from functools import partial

from . import audio_nodes, billing, chat_nodes, content, image_nodes, video_nodes
from .audio_nodes import AUDIO_ENDPOINT, TRANSCRIBE_ENDPOINT, is_json_type
from .branches import is_run_if
from .catalog import MODEL_KINDS, catalog_item
from .chat_stream import ChatStream, is_chat_stream
from .compare import compare_text
from .documents import document_text
from .drawing_turns import my_turn
from .errors import NanoodleError
from .fields import chosen_option, choice_options, json_text, number_of, yes_no
from .fitted_sound import with_fitted_sounds
from .game_networks import network_recipe
from .graph import (CLIP_PORT_RE, EDIT_IMG_RE, GAME_NETWORKS, MAKER_TYPES, MOTION_FILMS, VID_PORT_RE,
                    display_name)
from .link_only import link_kind
from .media import (GENERIC_MIMES, MEDIA_INLINE_MAX, MediaRef, as_url, inline_sizes, is_page_type, media_type,
                    request_too_large, sniff_mime)
from .model_settings import not_sent_message
from .motion_director import run_director
from .paid_parts import LAST_ANSWER_S, PaidParts, in_parts
from .public_link import input_media
from .requirements import IMG_INPUT_ROLES, check_step, lipsync_needs_portrait, mesh_source   # noqa: F401 - roles public
from .result_files import ResultFiles
from .sound_limit import check_sound_length
from .split_text import split_text
from .steps import (WAITING, api_message, as_dict, job_status, model_of, port_media, port_number, sound_ports,
                    text_field)
from .transport import (DOWNLOAD_IDLE_S, HttpBodyReadError, RequestNotSent, SilentDownload, ask_once, default_http,
                        download_to_file, follow_download, link_age, may_pass, send, shown_url, within_origin)
from .video_nodes import VIDEO_SUBMIT
from .wav import sound_for
from .x402 import assert_payment_option, looks_like_result, parse_json, parse_nano_invoice

# Not used here. These could be imported from this module in 0.9 and still can.
from .audio_nodes import AUDIO_STATUS   # noqa: F401
from .chat_nodes import CHAT_ENDPOINT   # noqa: F401
from .decide import DECIDE_ENDPOINT, DecideGateClosed, decide_image_limits, decide_run   # noqa: F401
from .graph import IMG_PORT_RE, REF_PORT_RE, optional_node   # noqa: F401
from .image_nodes import IMG_ENDPOINT   # noqa: F401
from .media import TRANSCRIBE_MAX_BYTES, b64_image_mime, make_data_url, parse_data_url   # noqa: F401
from .transport import encode_multipart   # noqa: F401
from .unset import is_unset, js_number, js_trim   # noqa: F401 - the first two are public here
from .video_nodes import VIDEO_STATUS   # noqa: F401
from .web_address import web_address

# Image→3D usually lands in a couple of minutes.
MODEL3D_TIMEOUT_S = MODEL3D_DEADLINE_S = 25 * 60.0     # the second name is that of 0.9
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


def _text_of(resp):
    try:
        return resp.text()
    except HttpBodyReadError:
        return ""


def user_agent():
    from . import __version__   # set after this module has loaded
    return "nanoodle-py/" + __version__


class NodeCancelled(NanoodleError):
    """The run or this step was stopped, by its time limit (code "timeout") or by the caller."""

    code = "cancelled"


def _maybe_billed(error):
    """The same failure of a paid request that left, saying what it may have cost."""
    kind = HttpBodyReadError if isinstance(error, HttpBodyReadError) else NanoodleError
    return kind("%s — the request may have been billed; it was not sent again" % error,
                code=error.code, status=error.status)


class _Bill(object):
    """What is known about the price of one request that can bill."""

    __slots__ = ("node_id", "unknown", "stated")

    def __init__(self, node_id):
        self.node_id = node_id
        self.unknown = False    # it left, or a deposit was made for it, and no price was counted yet
        self.stated = None      # (usd, balance) from the headers, while the rest is under way


def _refused_unbilled(resp, usd):
    """Whether an error answer shows that nothing was started and nothing was charged."""
    return resp.status in (400, 413, 415, 422) and not usd and not getattr(resp, "redirects", ())


class _X402CompletionError(NanoodleError):
    code = "x402"

    def __init__(self, invoice, response, detail):
        self.status_url = invoice.get("statusUrl")
        recovery = self.status_url or invoice.get("completeUrl") or "the original payment status"
        super().__init__(f"NanoGPT x402 completion {detail} (HTTP {response.status}). "
                         f"Payment {self.payment_id} was sent. Check {recovery} before paying again.")
        self.payment_id = invoice["paymentId"]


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
# Pool workers are DAEMON threads (scheduler._DaemonPool), so a node the run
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
        self.base_url = js_trim(base_url or "https://nano-gpt.com").rstrip("/")
        self.http = http
        pi = poll_intervals or {}
        to = timeouts or {}
        self.poll_video = pi.get("video", 5.0)
        self.poll_model3d = pi.get("model3d", self.poll_video)
        self.poll_audio = pi.get("audio", 3.0)
        self.poll_transcribe = pi.get("transcribe", 3.0)
        self.poll_x402 = pi.get("x402", 3.0)
        # video: no default deadline — NanoGPT jobs keep running server-side and long
        # renders routinely exceed 10 min. Pass timeouts={"video": N} (seconds) to cap
        # a headless/CI run. None means wait forever (cancel/run deadline still apply).
        self.timeout_video = to["video"] if "video" in to else None
        self.timeout_model3d = to.get("model3d", MODEL3D_TIMEOUT_S)
        self.timeout_audio = to.get("audio", 300.0)
        self.timeout_transcribe = to.get("transcribe", 1800.0)      # NanoGPT asks to allow 30 minutes
        self.http_timeout = to.get("http", 120.0)     # one status check
        self.download_timeout = to.get("http", DOWNLOAD_IDLE_S)     # each wait of a download
        # Requests that can bill. A caller's own "http" limit covers them too, as it always did.
        self.submit_timeout = to.get("submit", to.get("http", SUBMIT_TIMEOUT_S))
        self.max_poll_failures = max_poll_failures
        self.on_progress = on_progress
        # Set by scheduler.GraphRun when the run has a time limit, so that local
        # media and long poll loops can stop promptly.
        self._deadline = None          # time.monotonic() absolute, or None
        self._timeout_secs = None      # original timeout for error messages
        # Latched by cancel() / the deadline. Poll loops wait on it instead of
        # time.sleep(), so an abandoned node wakes in milliseconds and its
        # thread stops asking about a job that no run waits for.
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
        self._bills = []        # a _Bill per request that can bill
        # What steps left out of their requests or sent otherwise (RunResult.notices).
        self.notices = []
        self._lost_files = {}   # (node id, port) -> URL, see output_dropped
        self.drawings = {}      # Texture maker recipe -> Future of its picture (page_drawing.py)
        # A step's id -> the wires that take its results, as [(link, the step it leads to)].
        self.takers = lambda node_id: ()
        # A step's id -> its inputs whose sound was cut here. A request gets a smaller copy of it (fitted_sound.py).
        self.cuts = lambda node_id: ()
        # A step's id and a port -> what the 3D inputs wired into it hold, see wired_meshes.
        self.held_meshes = lambda node_id, port: ()
        self.sources = lambda node_id, port: ()  # outputs that supplied a value, see sources_of
        self.foreign = ()       # the ids of the steps whose output a custom endpoint wrote, see WiredMedia
        self.parts = PaidParts()        # the parts that are paid for of long texts and recordings
        self.steps_in_parts = set()     # the ids of the steps that are at them now
        self.prompt_caps = {}   # the limits that this Workflow has learned (prompt_caps.py)
        # Which node the calling thread is executing, and that step's own time limit.
        self._tls = threading.local()
        # The model lists of Workflow(catalog=...), and those that this run had to ask for (model_lists.py).
        self.catalog = None
        self.asked_lists = ()   # the kinds that the run asked for before it began
        self._lists = {}        # kind -> Future of the provider's list, see find_row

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
        step by itself, so this only has to stop the thread soon after. A step
        can set itself a nearer limit inside.
        """
        outer = self._step_limit_now()
        if deadline is not None and (outer is None or deadline < outer[0]):
            self._tls.limit = (deadline, error)
        try:
            yield
        finally:
            self._tls.limit = outer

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

    def _timeout_now(self, limit, more=0):
        """``limit`` (seconds or None) for the next request, clamped to the nearest deadline, or ``more`` seconds later.

        Without a deadline this is the limit, unchanged. With one it never
        exceeds the time left, so an abandoned node cannot block inside a
        single read.
        """
        deadline = self._deadline_now()
        if deadline is None:
            return limit
        self.check_cancel()
        left = max(0.05, deadline + more - time.monotonic())
        return left if limit is None else min(limit, left)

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

    def note_run_id(self, node, run_id, job=None):
        """Record and announce the job that a paid step waits for: a new one, or that of an earlier run. ``job``: what a
        status check wants to know."""
        with self._payments_lock:
            self._run_ids[node.id] = str(run_id)
        sending = getattr(self._tls, "sending", None)
        if sending is not None and not sending.part.job:
            sending.became(job or {"runId": run_id})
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
            return sum(bill.unknown for bill in self._bills)

    def take_stated_prices(self):
        """[(node id, usd, balance)] of answers whose headers name a price and whose body nobody
        waited for. Each is given out once, and then counts as priced."""
        with self._payments_lock:
            open_bills = [bill for bill in self._bills if bill.stated]
            found = [(bill.node_id, *bill.stated) for bill in open_bills]
            for bill in open_bills:
                bill.unknown, bill.stated = False, None
        return found

    def settle_bill(self):
        """The calling thread's last paid request turned out to be free, or its price is counted."""
        bill = getattr(self._tls, "bill", None)
        if bill is not None:
            with self._payments_lock:
                bill.unknown, bill.stated = False, None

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
            if (bill := getattr(self._tls, "bill", None)) is not None:
                bill.unknown = True       # from here on only a price can say what it cost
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
        """Adapter for local_media: callable(url) -> bytes of a picture, sound or video.

        Local media ops run INSIDE the run, so their downloads obey the run
        deadline. A page or nothing in place of a file is a failed download. A file
        counts, whatever type the server gives it.
        """
        def fetch(url):
            data, ctype = self.fetch_media(url, run_bound=True)
            if not data or (is_page_type(media_type(ctype)) and sniff_mime(data, None) is None):
                error = NanoodleError("%s answered with %s instead of a file"
                                      % (shown_url(url), "a page or message" if data else "nothing"), code="download")
                error.url = url
                raise error
            return data
        return fetch

    def model_fetcher(self):
        """The same for a 3D model. The step itself says when it got something else."""
        return lambda url: self.fetch_media(url, run_bound=True)[0]

    def program_limits(self):
        """When a program that a step started has to stop."""
        return {"cancel_check": self.check_cancel, "deadline": self._deadline_now()}

    def _local_opts(self):
        """Shared kwargs for local_media ops (fetcher + cancel/deadline)."""
        return {"fetcher": self.local_fetcher(), **self.program_limits()}

    @contextlib.contextmanager
    def drawing_limit(self, step):
        """All work of a step that draws in Chromium, downloads too, must fit into two minutes. Gives a
        function that any thread can call to say that work goes on: from then on it has two more minutes."""
        from .chromium import LIMIT_S
        outer = self._step_limit_now()

        def two_minutes(message):
            own = time.monotonic() + LIMIT_S, NodeCancelled(step + message, code="timeout")
            return own if outer is None or own[0] < outer[0] else outer

        limit = self._tls.limit = list(two_minutes(" exceeded the two-minute limit"))

        def alive():
            limit[:] = two_minutes(": no new picture for two minutes")
        try:
            yield alive
        finally:
            self._tls.limit = outer

    @contextlib.contextmanager
    def chromium_opts(self, step):
        """_local_opts for a step that draws in Chromium."""
        with self.drawing_limit(step):
            yield self._local_opts()

    @contextlib.contextmanager
    def drawing_turn(self, step):
        """The same for a drawing that waits for those before it. Its two minutes count from then on."""
        with my_turn(self.check_cancel), self.chromium_opts(step) as opts:
            yield opts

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

    def pays_per_call(self):
        """Whether each request is paid for by itself, with x402. Such an answer comes in one piece."""
        return self._payment is not None and not self._api_key

    def _paid_send(self, method, url, headers, body, arrived=None):
        """Send a request, settling HTTP 402 via x402 when running keyless with a
        payment callback: parse the Nano invoice → callback sends XNO (its own
        wallet/signer — this library never touches funds) → poll the complete
        URL until the deposit is seen → return the replayed result, or re-send
        the original request stamped with the settled payment id. Each API call
        pays at most once; a second 402 after settling is an error, never a
        second send."""
        sending = getattr(self._tls, "sending", None)       # a part of a long text or recording: paid_parts.py
        timeout = self._timeout_now(self.submit_timeout, LAST_ANSWER_S if sending and sending.lingers else 0)
        bill = self._tls.bill = _Bill(getattr(self._tls, "node_id", None))
        with self._payments_lock:
            self._bills.append(bill)

        def leaving():
            # Under the lock cancel() takes: once a run or step stopped, no request can still go
            # out, not even one that was only waiting for its connection or was redirected.
            with self._payments_lock:
                self.check_cancel()
                bill.unknown = True
                if sending:
                    sending.has_left = True

        try:
            resp = self._send_keyed(method, url, headers, body, timeout, leaving, self._note_stated, arrived)
        except RequestNotSent:
            self.settle_bill()
            raise
        except NodeCancelled:
            raise
        except NanoodleError as error:
            for hop in getattr(error, "redirects", ())[:1]:      # answered, perhaps with a price
                self._note_price(hop)
            raise (_maybe_billed(error) if error.code in ("timeout", "network") else error) from None
        if not getattr(resp, "complete", True) and resp.body_error.code == "timeout":
            resp.body_error = _maybe_billed(resp.body_error)
        if resp.status != 402 or not self.pays_per_call():
            return resp
        if not getattr(resp, "redirects", ()):      # it costs nothing until the wallet is asked
            self.settle_bill()
        invoice, record = self._accept_invoice(resp)
        settled = self._settle_402(invoice, record, urllib.parse.urlsplit(url).path)
        if settled.get("response") is not None:
            self._mark_redeemed(record)
            return settled["response"]  # complete replayed the stored request
        retry_headers = dict(headers)
        retry_headers["x-x402-payment-id"] = settled["paymentId"]
        # A step that was given up on meanwhile does not send it: nobody would read the answer.
        # The payment stays in the ledger as not redeemed, with its id.
        with _money_critical():
            try:
                resp2 = self._send_keyed(method, url, retry_headers, body, self._timeout_now(self.submit_timeout),
                                         self.check_cancel, self._note_stated)
            except NodeCancelled:
                raise
            except NanoodleError as error:
                raise self._paid_error(error, record) from None
        if resp2.status == 402:
            raise self._paid_error(NanoodleError(
                "payment %s settled, but the API still answered 402 on retry — check %s "
                "before paying again" % (settled["paymentId"], settled.get("statusUrl") or "the payment status"),
                status=402), record)
        # Only a 2xx redeems the deposit. On a 500 (or any other error status)
        # the XNO is gone and the caller got nothing for it, so the deposit
        # stays unredeemed and Workflow names it in the node error next to the
        # API's own message. Marking it redeemed here hid the payment id from
        # the one sentence the user actually reads.
        if 200 <= resp2.status < 300:
            self._mark_redeemed(record)
            return resp2
        self._raise_paid(resp2, record)

    def _paid_error(self, error, record):
        """A failure of a request a deposit was sent for. Code "x402" keeps every caller from
        sending the request again, which would ask for a second deposit."""
        found = NanoodleError(str(error), code="timeout" if error.code == "timeout" else "x402", status=error.status)
        found.payment_id = record["payment_id"]
        return found

    def _raise_paid(self, resp, record):
        self._note_price(resp)      # without one the charge is unknown: the deposit is gone
        try:
            self._raise_http(resp)
        except NanoodleError as error:
            raise self._paid_error(error, record) from None

    def _accept_invoice(self, resp):
        """(the invoice of a 402 answer, its open ledger entry). Raises while no money has moved."""
        body = parse_json(resp.text())
        invoice = parse_nano_invoice(body, self.base_url) if body else None
        if not invoice or not isinstance(invoice.get("paymentId"), str) or not invoice["paymentId"] or not invoice.get(
                "completeUrl"):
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
        return invoice, self._record_payment(invoice, trace)   # status "sending"

    def _settle_402(self, invoice, record, request_path):
        trace = record["trace"]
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
            # This call can run the request and carry its result, so it may take as long as a submit.
            try:
                limit = self._timeout_now(self.submit_timeout)
                cr = self._send_keyed("POST", invoice["completeUrl"],
                                      {"Content-Type": "application/json", "x-x402": "true"}, "{}", limit,
                                      self.check_cancel, self._note_stated)
            except NodeCancelled as error:
                # The run ended since the check above.
                raise NodeCancelled("%s before the Nano deposit was detected %s" % (error, trace),
                                    code=error.code) from None
            except NanoodleError as error:
                # Asking again never pays again, so a connection that failed is no reason to give up.
                passing = error.code == "network" or isinstance(error, RequestNotSent)
                if not passing or time.time() >= deadline:
                    raise self._paid_error(NanoodleError("%s — a Nano deposit was already sent %s before paying again"
                                                         % (error, trace), code=error.code), record) from None
                self.sleep(self.poll_x402)
                continue
            if 200 <= cr.status < 300:
                try:
                    replay = _x402_completion_response(cr, invoice, request_path)
                except _X402CompletionError:
                    # It can still carry a charge. The deposit stays traceable as unredeemed.
                    self._tls.on_reply(*billing.cost_from_headers(cr))
                    raise
                return {"paymentId": invoice["paymentId"], "statusUrl": invoice.get("statusUrl"),
                        "response": replay}
            passing = cr.status == 402 or may_pass(cr.status)
            if not passing or (cr.status != 402 and time.time() >= deadline):
                self._raise_paid(cr, record)
            if time.time() >= deadline:
                raise NanoodleError(
                    "payment window expired before the Nano deposit was detected " + trace, code="x402-expired")
            self.sleep(self.poll_x402)   # wakes early on cancel/deadline

    def _send_keyed(self, method, url, headers, body, timeout, leaving, answered, arrived=None):
        """Every request that carries the key or a payment: it never leaves the host it was meant for."""
        return send(self.http, method, url, headers, body, timeout, may_follow=within_origin, leaving=leaving,
                    answered=answered, arrived=arrived)

    def _raise_http(self, resp):
        body = _text_of(resp)
        status = resp.status
        if status == 403 and (resp.header("x-vercel-mitigated") == "challenge" or _CHALLENGE_PAGE_RE.match(body)):
            raise NanoodleError("NanoGPT's automated traffic protection challenged this request (HTTP 403).",
                                code="blocked", status=status)
        if status in (401, 403):
            raise NanoodleError("API key rejected (HTTP %d) — check your NanoGPT key / NANOGPT_API_KEY" % status,
                                code="auth", status=status)
        # Some models report an empty balance with another status. A server error
        # must say so in full: "load balancer" is not a balance. Nor does the field that states the balance say so.
        if status == 402 or (_FUNDS_RE if status < 500 else _FUNDS_ON_5XX_RE).search(
                body.replace('"remainingBalance"', "")):
            raise NanoodleError("out of balance — this run needs more credit. "
                                "Top up at nano-gpt.com, then run again.", code="funds", status=status)
        # The reason in full: how to go on can stand at its end. Anything else may be a whole page.
        said = api_message(body)
        raise NanoodleError("%d: %s" % (status, said[:1000] if said else body[:160]), code="http", status=status)

    def _post(self, path, content_type, body, arrived=None):
        """POST a generation once. Nothing here may send it a second time."""
        resp = self._paid_send("POST", self.base_url + path,
                               {**self._auth_headers(), "Content-Type": content_type}, body, arrived)
        if not (200 <= resp.status < 300):
            # A price was charged. Without one, only the statuses that refuse a request before
            # any work is done are known to be free. After a redirect the status speaks for the
            # new address and not for the one that took the request.
            usd = self._note_price(resp)
            if usd is None and resp.status in (401, 402, 403, 404) and not getattr(resp, "redirects", ()):
                self.settle_bill()
            job = self._note_refused_job(path, resp)
            try:
                self._raise_http(resp)
            except NanoodleError as error:
                error.unbilled = _refused_unbilled(resp, usd) and job is None
                raise
        return resp

    def _note_refused_job(self, path, resp):
        """The job an error answer names, which may have started all the same."""
        starts_job = path in (VIDEO_SUBMIT, AUDIO_ENDPOINT, TRANSCRIBE_ENDPOINT)
        answer = as_dict(parse_json(_text_of(resp))) if starts_job else {}
        job = next((answer[key] for key in ("runId", "run_id", "id") if answer.get(key) is not None), None)
        node = getattr(self._tls, "node", None)
        if not isinstance(job, str) or not job:
            return None
        if node is not None:
            self.note_run_id(node, job)
        return job

    def _note_stated(self, resp):
        """A price in the headers is known before the body, which may never end."""
        usd, balance = billing.cost_from_headers(resp)
        if usd is not None and resp.status != 402:
            with self._payments_lock:
                self._tls.bill.stated = usd, balance

    def _note_price(self, resp):
        """Count the price an error answer to a paid request names, in its headers or its body,
        and return it. None when it names none."""
        usd, balance = billing.cost_of(parse_json(_text_of(resp)), resp)
        on_reply = getattr(self._tls, "on_reply", None)
        if usd is not None and on_reply:
            on_reply(usd, balance)
        return usd

    def _post_json(self, path, body, arrived=None):
        payload = json_text(body)
        if (len(payload) if payload.isascii() else len(payload.encode("utf-8"))) > MEDIA_INLINE_MAX:
            raise request_too_large(inline_sizes(payload))
        return self._post(path, "application/json", payload, arrived)

    def as_this_step(self, work):
        """``work`` as a function that another thread can call for the step of the calling one."""
        step = dict(vars(self._tls))

        def run(*args):
            vars(self._tls).update(step)
            return work(*args)
        return run

    def on_own_thread(self, sending, work):
        """Do ``work()`` for the step of the calling thread on a thread that goes on when the step ends. ``sending``
        (paid_parts.py) hears what becomes of its paid request, and at the end the result or the error."""
        @self.as_this_step
        def run():
            self._tls.sending, answer, error = sending, None, None
            try:
                answer = work()
            except BaseException as caught:   # noqa: BLE001 - whoever waits for it raises it
                error = caught
            sending.finish(answer, error)
        try:
            threading.Thread(target=run, daemon=True).start()
        except RuntimeError as error:       # the system has no thread left
            sending.finish(None, error)

    def in_parts(self, node, name, count, send, finish, **how):
        """See paid_parts.in_parts. ``name`` says what the parts are for, apart from the step and the provider."""
        self.steps_in_parts.add(node.id)
        try:
            return in_parts(self, self.parts, json_text([self.base_url, node.id, *name]), count, send, finish, **how)
        finally:
            self.steps_in_parts.discard(node.id)

    def find_row(self, node):
        """The catalog row of the step's model. When no list has it, the provider's is asked for, once in a run."""
        kind = MODEL_KINDS[node.type]
        row = catalog_item(self.catalog, kind, model_of(node))
        if row or kind in self.asked_lists:
            return row
        from .model_lists import with_model_lists
        listed = self.shared(self._lists, kind, lambda: with_model_lists(self, {}, [kind]))
        self.check_cancel()
        return catalog_item(listed, kind, model_of(node))

    def shared(self, found, key, make):
        """What ``make()`` gives, made once for all steps of a run that ask for ``key``; ``found`` keeps it.

        The work belongs to the step that asked first. When that one is stopped, a step that still waits
        does it.
        """
        mine = Future()
        while (first := found.setdefault(key, mine)) is not mine:
            while not first.done():
                self.check_cancel()
                wait([first], timeout=0.1)
            error = first.exception()
            if error is None:
                return first.result()
            if found.get(key) is first:
                raise NanoodleError(str(error), code=getattr(error, "code", None))
        try:
            mine.set_result(make())
        except BaseException as error:
            if self.cancelled():
                del found[key]
            mine.set_exception(error)
            raise
        return mine.result()

    def together(self, calls):
        """Make independent paid calls at the same time and return their results in
        order. All of them are waited for, so that when one fails the bill of the
        others is still counted; then the first failure is raised."""
        results, errors = [None] * len(calls), [None] * len(calls)

        @self.as_this_step
        def call(i):
            try:
                results[i] = calls[i]()
            except BaseException as error:   # noqa: BLE001 - raised below, on the step's own thread
                errors[i] = error

        # Daemons, like the run's own workers: an abandoned call must not hold up exit.
        others = []
        for i in range(1, len(calls)):
            thread = threading.Thread(target=call, args=(i,), daemon=True)
            try:
                thread.start()
                others.append(thread)
            except RuntimeError:    # the system has no thread left: one after the other also works
                call(i)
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

    def _poll_statuses(self, path, interval, deadline, job, body, answered, max_failures):
        """Yield status objects until the poll budget is spent or the run is cancelled.

        A check that fails says nothing about the job, which was paid for and
        goes on, so it is made again; only a long row of failures ends the wait.
        """
        nearest = self._deadline_now()
        if nearest is not None:
            deadline = min(deadline, nearest)
        url = self.base_url + path
        failures, pause = 0, interval

        def on_answer(resp):
            nonlocal pause
            pause = answered(resp)
        while (remaining := self._poll_time_left(deadline)) > 0:
            self.sleep(min(pause or 0, remaining))
            remaining = self._poll_time_left(deadline)
            if remaining <= 0:
                return
            timeout = self.http_timeout
            if deadline != float("inf"):
                timeout = remaining if timeout is None else min(timeout, remaining)
            pause = interval
            answer = self._poll_once(url, timeout, job, body, answered and on_answer)
            # A socket timeout can be per read, and custom transports can return late.
            if self._poll_time_left(deadline) <= 0:
                return
            if answer is not None:
                failures = 0
                yield answer
                continue
            failures += 1
            if failures >= max_failures:
                raise NanoodleError("gave up after %d failed status checks in a row — NanoGPT job %s "
                                    "may still finish and bill" % (failures, job), code="poll-timeout")

    def _poll_once(self, url, timeout, job, body=None, answered=None):
        """One status check: the status object, or None when the check failed."""
        try:
            # A status is short, so the limit is for all of it: a slow drip is a failed check.
            http = partial(default_http, whole=True) if self.http is default_http else self.http
            ask = ("GET", url, self._auth_headers(), None) if body is None else (
                "POST", url, {**self._auth_headers(), "Content-Type": "application/json"}, json_text(body))
            resp = send(http, *ask, timeout, may_follow=within_origin, answered=answered)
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

    def poll_job(self, path, interval, limit, job, what, *, body=None, answered=None, status_of=job_status,
                 max_failures=None):
        """Yield (answer, status word, seconds waited) until the caller has seen the end of the
        job. ``limit`` is in seconds, None for none; past it the step fails naming the job.

        A check is a POST when it has a ``body``. ``answered(response)`` hears every answer, also a refusal,
        and gives the seconds until the next check, which are ``interval`` without it.
        """
        max_failures = self.max_poll_failures if max_failures is None else max_failures
        started = time.monotonic()
        deadline = float("inf") if limit is None else started + limit
        unknown = 0
        for answer in self._poll_statuses(path, interval, deadline, job, body, answered, max_failures):
            status = status_of(answer)
            yield answer, status, time.monotonic() - started
            unknown = 0 if status in WAITING else unknown + 1
            if unknown >= max_failures:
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
            error = NanoodleError("could not download media (%d): %s%s" % (
                resp.status, shown_url(url), link_age(resp.status)), code="download", status=resp.status)
            error.url = url
            raise error
        return resp.body, resp.header("content-type") or ""

    def _read(self, url, ask, run_bound):
        """``ask(timeout)`` for the file at ``url``. Reading bills nothing, so a passing failure is tried again."""
        for delay in (*_READ_RETRY_DELAYS_S, None):
            timeout = self._timeout_now(self.download_timeout) if run_bound else self.download_timeout
            try:
                resp = ask(timeout)
                broken = resp.body_error if resp.status < 300 and not resp.complete else None
                if broken is not None and (delay is None or broken.code == "timeout"):
                    raise broken
                if delay is None or not (may_pass(resp.status) or broken):
                    return resp
            except NodeCancelled:
                raise
            except NanoodleError as error:
                if run_bound:
                    self.check_cancel()     # that is the reason, not the silence
                if error.code in ("redirect", "download", "body-too-large"):    # refused, and would be again
                    raise
                if error.code == "timeout":     # asking again would wait as long once more
                    raise SilentDownload(url, timeout) from None
                if delay is None:
                    raise NanoodleError(str(error), code="download") from None
            (self.sleep if run_bound else time.sleep)(delay)

    def _read_public(self, url, run_bound, **reading):
        """Any host's file, asked for without credentials. ``reading``: as for ``send``."""
        headers = {"User-Agent": user_agent()}
        try:
            return self._read(url, lambda timeout: follow_download(
                lambda address: ask_once(self.http, "GET", address, headers, None, timeout, **reading), url), run_bound)
        except NanoodleError as error:
            if error.code == "download" and error.url is None:
                error.url = url     # it can be signed, so the message does not have all of it
            raise

    def read_media(self, url, *, json=False, page=False, most=None, enough=None):
        """(mime or None, bytes) of public media the run needs inline. ``json`` and ``page``: as in
        ``content.media_of``. More than ``most`` bytes are refused as soon as that is known. After ``enough``
        bytes the rest is left."""
        def refuse(size):
            if most and size > most:
                raise NanoodleError("%s is too large" % shown_url(url), code="body-too-large")

        def announced(resp):
            length = resp.header("content-length") or ""
            refuse(int(length) if length.isdecimal() else 0)
        if web_address(url) is None:
            raise NanoodleError("media must be a data: or http(s) URL", code="invalid-input")
        try:
            mime, data = content.media_of(self._read_public(
                url, True, answered=announced, enough=enough or most and most + 1), url, json, page)
            refuse(len(data))
            return mime, data
        except NanoodleError as error:
            if error.code == "download" and error.url is None:
                error.url = url     # it can be signed, so the message does not have all of it
            raise

    def note(self, node, message):
        """Say that a request differs from what the graph asks for."""
        self._progress({"type": "node-note", "node_id": node.id, "name": display_name(node), "message": message})
        disclose("node %s: %s" % (node.id, message))

    def note_percent(self, node, percent):
        """Say how much of a long drawing is done."""
        self._progress({"type": "node-note", "node_id": node.id, "name": display_name(node),
                        "message": "drawing… %d%%" % percent, "percent": percent})

    def note_going(self, node, message):
        """Say what a step that takes long is doing."""
        self._progress({"type": "node-note", "node_id": node.id, "name": display_name(node), "message": message})

    def note_live(self, node, info):
        """Hand on how a program that a model writes is coming along."""
        self._progress({"type": "node-live", "node_id": node.id, "name": display_name(node), **info})

    def sent_changed(self, node, code, message):
        """Say, also in the result, that something else went out than what was wired or set."""
        self.notices.append({"code": code, "message": message, "node_id": node.id, "name": display_name(node)})
        self.note(node, message)

    def input_dropped(self, node, message):
        """Say, also in the result, that wired media is left out because the model does not take it."""
        self.sent_changed(node, "input-dropped", message)

    def own_settings(self, node, settings):
        """The request keys of model_settings' answer, after saying, also in the result, which of the
        step's settings its model does not use."""
        send, not_sent = settings
        for entry in not_sent:
            self.sent_changed(node, "setting-dropped", not_sent_message(entry, model_of(node)))
        return send

    def output_dropped(self, node, message, url, port=None):
        """Say, also in the result, that the step worked but one of its files could not be collected.
        ``url`` may be signed, so only the result has it. ``port`` is the output that lacks it, "" when that is
        not known, None when the output still has something."""
        if port is not None:
            self._lost_files[node.id, port] = url or ""
        self.notices.append({"code": "download", "message": message,
                             "node_id": node.id, "name": display_name(node), "url": url})
        self.note(node, message)

    def lost_file(self, link):
        """The URL of the file that ``link`` should bring and that got lost, None when nothing did."""
        found = self._lost_files.get((link.from_node, link.from_port))
        return self._lost_files.get((link.from_node, "")) if found is None else found

    def is_lost_picture(self, nid, number):
        return (nid, "picture%d" % number) in self._lost_files

    def lost_pictures(self, nid):
        """How many pictures of this step could not be collected."""
        return sum(node_id == nid and port.startswith("picture") for node_id, port in self._lost_files)

    def download_media(self, url, path, run_bound=False):
        """Stream an https media URL to a local file (fetch_media's disk twin).

        Same lifetime rules as fetch_media — deadline-free by default, since a
        caller saving a returned MediaRef may do so long after run() — but the
        body streams to disk in chunks with retries and lands atomically, so
        a completed generation's output is not lost to one flaky CDN read.
        Returns the response content type.
        """
        timeout = self._timeout_now(self.download_timeout) if run_bound else self.download_timeout
        return download_to_file(url, path, headers={"User-Agent": user_agent()},
                                timeout=timeout)

    def file_kind(self, link, **options):
        """What kind of file is behind a link of the step that the calling thread runs, see ResultFiles.kind_of."""
        return self._tls.files.kind_of(link, **options)

    def open_file(self, link):
        """The file behind a link of the calling thread's step as a data: URL, see ResultFiles.open."""
        return self._tls.files.open(link)

    def _media_ref(self, url, mime=None):
        # An injected HTTP transport must also own saves. Only the default
        # transport can stream directly through urllib.
        return MediaRef(url, mime=mime, fetcher=self.fetch_media,
                        downloader=self.download_media if self.http is default_http else None)

    def resolve_content_url(self, url, json=False):
        """A media link anybody can open. NanoGPT's own content paths need the key, so
        they are fetched here (see content.py); every other link comes back as it is.
        ``json``: the file may be JSON."""
        if not isinstance(url, str) or not url:
            return url
        # On the API host only Authorization is needed, so x-api-key is not sent. Without a key
        # there is nothing to send: a download is not paid for with x402.
        headers = {"User-Agent": user_agent()}
        if self._api_key:
            headers["Authorization"] = "Bearer " + self._api_key

        def read(link):
            try:
                return self._read(link, lambda timeout: self.http("GET", link, headers=headers, timeout=timeout), True)
            except (NodeCancelled, SilentDownload):
                raise
            except Exception:
                # Transport errors may contain signed URLs or credentials.
                raise NanoodleError("could not fetch provider media %s" % shown_url(link), code="download") from None
        return content.resolve(url, self.base_url, read, json)

    # ---- cost ---------------------------------------------------------------

    def _billed_json(self, resp, on_cost, *, usage_cost=False, priced_later=lambda body: False):
        """Record a billed response once, even if its JSON cannot be decoded. When it names no price and
        ``priced_later(body)``, nothing is recorded: the request stays one without a price until then."""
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
            usd, balance = billing.cost_of(pricing, resp)
            if usd is not None or not (isinstance(pricing, dict) and priced_later(pricing)):
                on_cost(usd, balance)

    def _streamed_json(self, path, body, heard, on_cost):
        """The JSON object of an answer that comes in pieces, billed once like _billed_json, however it
        ends. ``heard`` as in ChatStream."""
        stream = ChatStream(heard)

        def arrived(piece):
            self.check_cancel()
            stream.feed(piece)

        resp = self._post_json(path, body, arrived)
        if not is_chat_stream(resp):
            return self._billed_json(resp, on_cost)
        broken = getattr(resp, "body_error", None)
        if not stream.begun and not broken:     # another transport hands it over as a whole
            stream.feed(resp.body)
        answer, error = stream.answer(broken)
        on_cost(*billing.cost_of(answer, resp))
        if error:
            raise error
        return answer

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
        filled = [port for port, value in inp.items() if value]
        taken = {link.from_port for link, _step in self.takers(node.id)}
        check_step(node, filled, catalog=self.catalog, blank=inp.keys() - filled,
                   lists={port: len(value) for port, value in inp.items() if isinstance(value, list)},
                   text_wired="text" in taken, taken=taken, prompt_caps=self.prompt_caps,
                   link=lambda port: link_kind(inp.get(port)), meshes=partial(self.held_meshes, node.id),
                   sources=partial(self.sources, node.id))

        def on_reply(usd, balance):
            # The amount first: a run that is over does not take it, and must then still know
            # that a price is missing.
            if on_cost(usd, balance) is not False and usd is not None:
                self.settle_bill()

        # Stamp the worker thread so an x402 deposit sent inside this node can
        # be reported against it later, even if the node itself is abandoned.
        self._tls.node_id, self._tls.node = node.id, node
        self._tls.on_reply = on_reply
        try:
            self._tls.files = ResultFiles(self, node)
            sent = inp
            if node.type == "endpoint" or node.spec().get("network"):
                check_sound_length(self, node, inp)
                sent = with_fitted_sounds(self, node, inp)
            return content.publish(self, node, inp, fn(self, node, sent, on_reply), self._tls.files)
        except NanoodleError as error:
            # Local steps only read, convert and draw media, in many modules.
            if error.code is None and node.type != "endpoint" and not node.spec().get("network"):
                error.code = "media-failed"
            raise
        finally:
            self._tls.node_id = self._tls.node = self._tls.on_reply = self._tls.files = None


# ---- local nodes --------------------------------------------------------------

def _run_text(engine, node, inp, on_cost):
    return {"text": text_field(node, "text")}


def _run_mupload(engine, node, inp, on_cost):
    source = mesh_source(node.fields)
    return {"model": source if isinstance(source, MediaRef) or not source else engine._media_ref(source)}


def _run_upload(field):
    def run(engine, node, inp, on_cost):
        v = input_media(node.type, node.fields, field)
        if not v:
            # skipped optional input: yield an empty value and let the run continue.
            # Consumers drop empty media (_collect_ports filters falsy values).
            return {field: ""}
        if isinstance(v, dict):     # a Texture maker recipe, see graph.materialize
            from .page_drawing import draw_texture
            return {field: engine._media_ref(draw_texture(engine, v))}
        url = as_url(v)
        # Resolve only the public input files shipped with the article examples.
        if re.fullmatch(r"examples/field-notes/media/\d{2}-[a-z0-9-]+\.(?:wav|mp3|mp4|jpg|png|webp)", url):
            url = "https://nanoodle.com/" + url
        return {field: engine._media_ref(url) if not isinstance(v, MediaRef) else v}
    return run


def _run_dupload(engine, node, inp, on_cost):
    url = js_trim(text_field(node, "document"))
    out, text = {"document": engine._media_ref(url) if url else ""}, document_text(url)
    return out if text is None else {**out, "text": text}      # a PDF has none


def _run_choice(engine, node, inp, on_cost):
    return {"text": chosen_option(choice_options(node.fields.get("options")), node.fields.get("selected"))}


def _run_split(engine, node, inp, on_cost):
    return split_text(node.fields, inp.get("text"))


def _run_compare(engine, node, inp, on_cost):
    return compare_text(node.fields, inp.get("text") or "")


def _run_join(engine, node, inp, on_cost):
    sep = text_field(node, "sep", " ").replace("\\n", "\n")
    return {"text": sep.join(v for v in (inp.get("a"), inp.get("b")) if v)}


# ---- local media --------------------------------------------------------------

def _run_render3d(engine, node, inp, on_cost):
    from .render3d import render
    with engine.chromium_opts("Render 3D") as opts:
        port, data = render(inp["model"], node.fields, **{**opts, "fetcher": engine.model_fetcher()})
    return {port: engine._media_ref(data)}


def _run_lettering(engine, node, inp, on_cost):
    from .page_drawing import draw_lettering
    pictures = {port: inp.get(port) for port in ("material", "background")}
    with engine.drawing_turn("Lettering") as opts:
        return {"image": engine._media_ref(draw_lettering(node.fields, pictures, **opts))}


def _run_vlettering(engine, node, inp, on_cost):
    from .vlettering import draw_film
    with engine.drawing_limit("Video lettering") as alive:
        return {"video": engine._media_ref(draw_film(
            node.fields, inp, alive=alive, note=partial(engine.note, node),
            percent=partial(engine.note_percent, node), **engine._local_opts()))}


def _run_mask(engine, node, inp, on_cost):
    from .mask import mask_image
    f = node.fields
    level = number_of(f.get("level"))
    return {"image": engine._media_ref(mask_image(
        as_url(inp["image"]), f.get("from"), 50 if level is None else level, number_of(f.get("grow")) or 0,
        yes_no(f.get("invert")) is True, **engine._local_opts()))}


def _run_qr(engine, node, inp, on_cost):
    from .page_drawing import draw_qr, option
    from .qr_code import or_plain, own_sides, plain_qr
    pictures = {name: as_url(inp.get(port)) for name, port in (
        ("picture", "image"), ("material", "material"), ("background", "background"))}
    own = own_sides(node.fields, [port for port, value in inp.items() if value])
    if option(node.fields, "look") == "plain" and not own:
        return {"image": engine._media_ref(plain_qr(text_field(node, "text"), pictures["picture"],
                                                    option(node.fields, "place"), **engine._local_opts()))}
    try:
        with engine.drawing_turn("QR code") as opts:
            made = draw_qr(node.fields, pictures, **opts)
    except NanoodleError as error:
        raise or_plain(error) if error.code == "missing-tool" and not own else error
    if made.get("note"):
        engine.sent_changed(node, "qr-colors", made["note"])
    return {"image": engine._media_ref(made["picture"])}


def _run_sprite(engine, node, inp, on_cost):
    from .sprite_stack import run_sprite
    return run_sprite(engine, node, inp, on_cost)


def _run_resize(engine, node, inp, on_cost):
    from .pictures import resize_crop_image
    img = inp["image"]
    return {"image": engine._media_ref(resize_crop_image(
        as_url(img), node.fields.get("mode") or "fit",
        node.fields.get("width"), node.fields.get("height"),
        focus_x=node.fields.get("focusX"), focus_y=node.fields.get("focusY"),
        **engine._local_opts()))}


def _run_composite(engine, node, inp, on_cost):
    from .pictures import composite_images
    f = node.fields
    # Keep the original port number when an optional upload is blank or brings a list.
    entries = [(port_number(port) or 1, url) for port in inp if EDIT_IMG_RE.fullmatch(port)
               for url in port_media(inp[port]) if url]
    entries.sort(key=lambda pair: pair[0])
    return {"image": engine._media_ref(composite_images(
        [url for _, url in entries], f.get("layout") or "over", number_of(f.get("gap")) or 0,
        f.get("background"), slots=[slot for slot, _ in entries], fields=f, **engine._local_opts()))}


def _run_depthshift(engine, node, inp, on_cost):
    from .local_media import depth_shift_video
    f = node.fields
    return {"video": engine._media_ref(depth_shift_video(
        as_url(inp["image"]), as_url(inp["depth"]), f.get("shiftX"), f.get("shiftY"),
        f.get("frames"), f.get("fps"), **engine._local_opts()))}


def _run_vframes(engine, node, inp, on_cost):
    from .local_media import extract_video_frames
    # The scheduler raises the count to the highest wired frame.
    # Keep direct engine calls within the supported range too.
    f = node.fields
    frames = extract_video_frames(
        as_url(inp["video"]), count=f.get("frames"), gap=f.get("gap"), dir=f.get("dir") or "end",
        stride=f.get("stride"), start_sec=f.get("startSec"), end_sec=f.get("endSec"), **engine._local_opts())
    return {k: engine._media_ref(v) for k, v in frames.items()}


def _run_combine(engine, node, inp, on_cost):
    from .local_media import concat_videos, drops_seam
    # Keep repeated takes. The numbered ports set the order on the timeline.
    ports = sorted((k for k in inp if inp[k] and (CLIP_PORT_RE.match(k) or VID_PORT_RE.match(k))),
                   key=lambda k: (port_number(k), k))
    return {"video": engine._media_ref(concat_videos(
        [as_url(inp[k]) for k in ports], dedup=drops_seam(node.fields.get("dedup")), **engine._local_opts()))}


def _run_soundtrack(engine, node, inp, on_cost):
    from .audio_mix import loudness
    from .local_media import mux_soundtrack
    f = node.fields
    loop, keep = (str(f.get(name)).strip().lower() in ("true", "1") for name in ("loop", "keepSound"))
    volumes = (loudness(f.get("videoVolume")), loudness(f.get("audioVolume"))) if keep else None
    return {"video": engine._media_ref(mux_soundtrack(
        as_url(inp["video"]), as_url(inp["audio"]), loop=loop, volumes=volumes, **engine._local_opts()))}


def _run_mixaudio(engine, node, inp, on_cost):
    from .audio_mix import loudness, mix_sounds, start_of
    f = node.fields
    sounds = [(url, loudness(f.get(port.replace("audio", "volume"))), start_of(f.get(port.replace("audio", "start"))))
              for port in sound_ports(inp) for url in port_media(inp[port])]
    return {"audio": engine._media_ref(mix_sounds(sounds, f.get("mode") == "sequence", **engine._local_opts()))}


def _run_trimvideo(engine, node, inp, on_cost):
    from .video_trim import trim_video
    f = node.fields
    return {"video": engine._media_ref(trim_video(
        as_url(inp["video"]), f.get("start"), f.get("length"), f.get("size"), **engine._local_opts()))}


def _run_transitionvideo(engine, node, inp, on_cost):
    from .video_transition import transition_video
    return {"video": engine._media_ref(transition_video(
        as_url(inp["video"]), as_url(inp["video2"]), node.fields, partial(engine.note_going, node), **engine._local_opts()))}


def _run_overlayvideo(engine, node, inp, on_cost):
    from .video_overlay import overlay_video
    return {"video": engine._media_ref(overlay_video(
        as_url(inp["video"]), as_url(inp["top"]), node.fields, partial(engine.note_going, node), **engine._local_opts()))}


def _cut_sound(engine, node, cut, source):
    sound = sound_for([step.type for link, step in engine.takers(node.id) if not is_run_if(link)])

    def on_reduced(rate):
        engine.sent_changed(node, "sound-reduced",
                            "this sound is too long to keep as it is, so it is in mono at %g kHz" % (rate / 1000))
    return {"audio": engine._media_ref(cut(as_url(source), node.fields.get("start"), node.fields.get("length"), sound,
                                           on_reduced=on_reduced, **engine._local_opts()))}


def _run_trim(engine, node, inp, on_cost):
    from .local_media import trim_audio_to_wav
    return _cut_sound(engine, node, trim_audio_to_wav, inp["audio"])


def _run_extractaudio(engine, node, inp, on_cost):
    from .local_media import extract_audio_to_wav
    return _cut_sound(engine, node, extract_audio_to_wav, inp["video"])


def _run_endpoint(engine, node, inp, on_cost):
    from . import endpoint as ep
    target = ep.endpoint_resolve_target(node, inp)
    url = ep.endpoint_url(target["url"])
    engine.check_cancel()
    body = ep.endpoint_request_body(target["mode"], node, inp, partial(chat_nodes.endpoint_audio, engine))
    headers = ep.endpoint_headers(node.fields.get("auth"))
    try:
        resp = send(engine.http, "POST", url, headers, json_text(body),
                    engine._timeout_now(engine.submit_timeout), may_follow=ep.endpoint_may_follow,
                    leaving=engine.check_cancel)
        if not getattr(resp, "complete", True):
            raise resp.body_error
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
    return ep.endpoint_parse_response(target["mode"], resp, engine, url)


def _run_network(engine, node, inp, on_cost):
    return {"network": json_text(network_recipe(node))}


def _run_maker(engine, node, inp, on_cost):
    from .makers import run_maker       # it needs the optional browser
    if node.type in ("game", "trainnet"):
        from .trained_network import check_trained
        check_trained(node.type, inp)
    return run_maker(engine, node, inp, on_cost)


def _run_motion(engine, node, inp, on_cost):
    from .motion import draw_motion
    return draw_motion(engine, node, inp, on_cost)


_EXECUTORS = {
    "text": _run_text,
    "upload": _run_upload("image"),
    "aupload": _run_upload("audio"),
    "vupload": _run_upload("video"),
    "mupload": _run_mupload,
    "dupload": _run_dupload,
    "choice": _run_choice,
    "join": _run_join,
    "split": _run_split,
    "compare": _run_compare,
    "slice-3d": _run_sprite,
    "sprite-stack-render": _run_sprite,
    "render3d": _run_render3d,
    "lettering": _run_lettering,
    "vlettering": _run_vlettering,
    "mask": _run_mask,
    "qr": _run_qr,
    "resize": _run_resize,
    "composite": _run_composite,
    "depthshift": _run_depthshift,
    "vframes": _run_vframes,
    "combine": _run_combine,
    "soundtrack": _run_soundtrack,
    "mixaudio": _run_mixaudio,
    "trimvideo": _run_trimvideo,
    "transitionvideo": _run_transitionvideo,
    "overlayvideo": _run_overlayvideo,
    "trim": _run_trim,
    "extractaudio": _run_extractaudio,
    "llm": chat_nodes.run_llm,
    "vision": chat_nodes.run_vision,
    "decide": chat_nodes.run_decide,
    **dict.fromkeys(MAKER_TYPES, _run_maker),
    **dict.fromkeys(GAME_NETWORKS, _run_network),
    **dict.fromkeys(MOTION_FILMS, _run_motion),
    "motiondirector": run_director,
    "image": image_nodes.run_image,
    "edit": image_nodes.run_edit,
    "inpaint": image_nodes.run_inpaint,
    "tvideo": video_nodes.run_tvideo,
    "ivideo": video_nodes.run_ivideo,
    "model3d": video_nodes.run_model3d,
    "vedit": video_nodes.run_vedit,
    "lipsync": video_nodes.run_lipsync,
    "music": audio_nodes.run_music,
    "tts": audio_nodes.run_tts,
    "remix": audio_nodes.run_remix,
    "transcribe": audio_nodes.run_transcribe,
    "cleanvoice": audio_nodes.run_cleanvoice,
    "splitsong": audio_nodes.run_splitsong,
    "videosound": audio_nodes.run_videosound,
    "endpoint": _run_endpoint,
}
