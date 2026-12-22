"""How a step's executor reads its fields and its wired media."""

import re

from .errors import NanoodleError
from .fields import text_of
from .media import as_url
from .unset import js_trim


def text_field(node, field, default=""):
    """A field as text; ``default`` only when it is missing."""
    text = text_of(node.fields.get(field), "node %s: %s" % (node.id, field))
    return default if text is None else text


def model_of(node):
    """The step's model id. check_step has made sure that there is one."""
    return js_trim(text_field(node, "model"))


def prompt_of(node, missing):
    """The step's prompt, trimmed; ``missing`` is the message when there is none."""
    prompt = js_trim(text_field(node, "prompt"))
    if not prompt:
        raise NanoodleError(missing, code="missing-input")
    return prompt


def port_number(name):
    """image -> 1, image2 -> 2: the order of numbered ports."""
    m = re.search(r"(\d+)$", name)
    return int(m.group(1)) if m else 1


def media_ports(inp, pattern):
    """The URLs wired into the numbered ports ``pattern`` names, in port order. A port can
    bring several pictures."""
    keys = sorted((k for k in inp if pattern.match(k)), key=port_number)
    return [as_url(v) for k in keys if inp[k] for v in (inp[k] if isinstance(inp[k], list) else [inp[k]])]


def first_text(*values):
    """The first value that is non-empty text: providers fill the others with null or ""."""
    return next((v for v in values if isinstance(v, str) and v), None)


def as_dict(value):
    return value if isinstance(value, dict) else {}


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
