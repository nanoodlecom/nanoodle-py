"""How a step's executor reads its fields and its wired media."""

import json
import re
import time

from .errors import NanoodleError
from .fields import text_of
from .graph import KEYFRAME_PORT_RE, SOUND_PORT_RE
from .media import as_url
from .models import current_model
from .unset import js_trim


def until(deadline, cancel):
    """For a check before the run: whether the run is over by now, and a function that raises when it is."""
    def is_over():
        return (deadline is not None and time.monotonic() >= deadline) or (cancel is not None and cancel.is_set())

    def cancel_check():
        if is_over():
            raise NanoodleError("nobody waits for this check", code="cancelled")
    return is_over, cancel_check


def text_field(node, field, default=""):
    """A field as text; ``default`` only when it is missing."""
    text = text_of(node.fields.get(field), "node %s: %s" % (node.id, field))
    return default if text is None else text


def model_of(node):
    """The step's model id. check_step has made sure that there is one."""
    return current_model(node.type, text_field(node, "model"))


def prompt_of(node, missing):
    """The step's prompt, trimmed; ``missing`` is the message when there is none."""
    prompt = js_trim(text_field(node, "prompt"))
    if not prompt:
        raise NanoodleError(missing, code="missing-input")
    return prompt


def port_number(name):
    """image -> 1, image2 -> 2: the order of numbered ports."""
    digits = name[len(name.rstrip("0123456789")):]
    return int(digits[:4000] or 1)      # Python reads no whole number of more than 4300 digits


def media_ports(inp, pattern):
    """The URLs wired into the numbered ports ``pattern`` names, in port order. A port can
    bring several pictures."""
    return [url for port in sorted(filter(pattern.match, inp), key=port_number) for url in port_media(inp[port])]


def port_media(value):
    """The URLs that one port brings."""
    return [as_url(v) for v in (value if isinstance(value, list) else [value])] if value else []


def _in_order(family, names):
    return sorted(filter(family.fullmatch, names), key=lambda name: (port_number(name), len(name)))


def sound_ports(names):
    """The ports of a Mix audio step among these names, in the order their sounds play."""
    return _in_order(SOUND_PORT_RE, names)


def keyframe_ports(names):
    """The keyframes of a Video edit step among these names, in the order of their numbers."""
    return _in_order(KEYFRAME_PORT_RE, names)


def first_text(*values):
    """The first value that is non-empty text: providers fill the others with null or ""."""
    return next((v for v in values if isinstance(v, str) and v), None)


def as_dict(value):
    return value if isinstance(value, dict) else {}


def api_message(body):
    """The reason in the JSON of an error answer, None when it has none."""
    try:
        answer = as_dict(json.loads(re.sub(r"^\d{3}:\s*", "", body or "")))
    except ValueError:
        return None
    error = answer.get("error")
    said = first_text(error, as_dict(error).get("message"), *(answer.get(key) for key in ("message", "detail", "title")))
    return " ".join((said or "").split()) or None


DONE = frozenset(("COMPLETED", "SUCCEEDED"))
FAILED = frozenset(("FAILED", "ERROR", "CANCELED", "CANCELLED", "CONTENT_POLICY_VIOLATION"))
# Every other word is waited for as well, but not forever (Engine.poll_job).
WAITING = frozenset((
    "PENDING", "QUEUED", "IN_QUEUE", "WAITING", "SCHEDULED", "SUBMITTED", "CREATED", "ACCEPTED", "NOT_STARTED",
    "STARTING", "STARTED", "INITIALIZING", "PREPARING", "PROCESSING", "IN_PROGRESS", "RUNNING", "ACTIVE",
    "GENERATING", "RENDERING", "UPLOADING", "FINALIZING"))


def job_status(answer):
    """The status word of a job's answer in capitals, "" when it has none."""
    return js_trim(first_text(as_dict(answer.get("data")).get("status"), answer.get("status")) or "").upper()


def failure_reason(answer, status):
    """Why a job failed, in the provider's words: they come under several names,
    as text or as an object with a message."""
    data = as_dict(answer.get("data"))
    for value in (data.get("error"), answer.get("error"), answer.get("message")):
        reason = first_text(value, as_dict(value).get("message"))
        if reason:
            return reason
    return status
