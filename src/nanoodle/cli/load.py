"""What `run` and `inspect` need before a workflow exists: the key, the model list, the graph."""

import json
import os
import re

from .. import NanoodleError, Workflow
from ..errors import file_error_code
from ..unset import js_trim
from .report import say

DEFAULT_BASE_URL = "https://nano-gpt.com"
_CATALOG_LISTS = ("chat", "image", "video", "audio", "model3d", "decision")
_ENV_LINE = re.compile(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.]*)\s*=\s*(.*)")


def unreadable(what, path, error):
    """A file the user named cannot be read, as an error of its own."""
    return NanoodleError("cannot read %s%r: %s" % (what and what + " ", path, error.strerror or error),
                         code=file_error_code(error))


def _given(value):
    return js_trim(value or "") or None


# ---- key and address -------------------------------------------------------------

def read_env_file(path):
    """The variables of a .env file, read as dotenv does: an optional ``export``, quotes, a
    `` #`` comment after an unquoted value, Windows line ends, and the last entry wins."""
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            lines = f.read().split("\n")
    except OSError as error:
        raise unreadable("--env-file", path, error) from error
    found = {}
    for line in lines:
        entry = _ENV_LINE.fullmatch(line.strip())
        if entry:
            name, raw = entry.groups()
            quoted = re.match(r"([\"'`])(.*?)\1", raw)
            found[name] = quoted[2] if quoted else re.sub(r"(^|\s+)#.*", "", raw)
    return found


def _api_key(args):
    """The flag, then the file that was asked for, then the environment. Blank counts as missing."""
    ambient = _given(os.environ.get("NANOGPT_API_KEY"))
    if not args.env_file:
        return _given(args.api_key) or ambient
    variables = read_env_file(args.env_file)
    for name, value in variables.items():
        if "\0" not in value:
            os.environ.setdefault(name, value)
    key = _given(args.api_key) or _given(variables.get("NANOGPT_API_KEY"))
    if key is None and args.cmd == "run" and not args.pay:
        raise NanoodleError("--env-file: %s in %r" % (
            "NANOGPT_API_KEY is empty" if "NANOGPT_API_KEY" in variables else "no NANOGPT_API_KEY entry",
            args.env_file), code="no-key")
    if not _given(args.api_key) and ambient and key and ambient != key:
        say("warning: using the key from %r, not the different one in the NANOGPT_API_KEY variable" % args.env_file)
    return key


def _base_url(args):
    return _given(args.base_url) or _given(os.environ.get("NANOGPT_BASE_URL")) or DEFAULT_BASE_URL


# ---- model list ------------------------------------------------------------------

def _read_catalog(flag, path):
    """Lists by kind, or a saved /api/v1/video-models response or its rows. Nothing is fetched,
    and an error never repeats what is in the file: it may be the wrong one."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except OSError as error:
        raise unreadable(flag, path, error) from error
    except (ValueError, RecursionError):
        raise NanoodleError("Could not read %s. Supply a local JSON file, such as one from /api/v1/video-models."
                            % flag, code="invalid-json") from None
    kinds = [kind for kind in _CATALOG_LISTS if isinstance(data, dict) and kind in data]
    if kinds:
        catalog = {kind: data[kind].get("data") if isinstance(data[kind], dict) else data[kind] for kind in kinds}
        for kind, rows in catalog.items():
            if not isinstance(rows, list):
                raise NanoodleError('Invalid %s file. Its "%s" must be a list of models.' % (flag, kind),
                                    code="invalid-input")
        return catalog
    rows = data.get("data") if isinstance(data, dict) else data
    if (not isinstance(rows, list) or not rows
            or any(not isinstance(row, dict) or not _given(row["id"] if isinstance(row.get("id"), str) else "")
                   for row in rows)
            or not any(isinstance(row.get("supported_parameters"), dict)
                       and isinstance(row["supported_parameters"].get("parameters"), dict)
                       for row in rows)):
        raise NanoodleError("Invalid %s file. Save the JSON response from /api/v1/video-models, or give lists "
                            "under chat, image, video, audio, model3d and decision." % flag, code="invalid-input")
    return {"video": rows}


# ---- workflow --------------------------------------------------------------------

def _print_invoice(inv):
    # accountless x402: print the Nano invoice on stderr and let the engine wait
    # for the deposit. The send happens in the user's own wallet — never here.
    say()
    usd = " (~$%s)" % inv["amountUsd"] if inv.get("amountUsd") is not None else ""
    say("⚡ payment required: %s%s" % (inv.get("amount") or inv.get("amountRaw") + " raw", usd))
    say("send with your Nano wallet:")
    say("  %s" % inv.get("payTo"))
    say("  %s" % inv.get("uri"))
    if inv.get("explorerUrl"):
        say("  explorer: %s" % inv["explorerUrl"])
    say("waiting for the deposit… (Ctrl-C aborts)\n")


def load_workflow(args, parts=None):
    """The Workflow for a parsed command line. Every failure is a NanoodleError with a code. ``parts``: where what is
    paid for of a long text or recording is kept."""
    # "" and not None, which would let the library look in the environment again: --pay must
    # never charge an account.
    options = {"api_key": _api_key(args) or "", "parts": parts}
    if args.catalog:
        options["catalog"] = _read_catalog(*args.catalog)
    if args.cmd == "run":
        options["base_url"] = _base_url(args)
        if args.pay:
            options.update(api_key="", payment=_print_invoice)
        if args.submit_timeout_ms is not None:
            options["timeouts"] = {"submit": args.submit_timeout_ms / 1000 or None}
        if args.poll_interval_ms is not None:
            seconds = args.poll_interval_ms / 1000
            options["poll_intervals"] = dict.fromkeys(
                ("video", "model3d", "audio", "transcribe", "x402"), seconds)
    try:
        return Workflow.load(args.graph, **options)
    except OSError as error:
        raise unreadable("", args.graph, error) from error
