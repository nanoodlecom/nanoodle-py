"""Chat answers that arrive in pieces (server-sent events)."""

import codecs
import re

from .errors import NanoodleError
from .fields import strict_json
from .steps import as_dict
from .unset import js_string, js_trim


def is_chat_stream(resp):
    """Whether it comes in pieces. A provider may answer in one although a stream was asked for."""
    return re.match(r"text/event-stream\b", resp.header("content-type") or "", re.I) is not None


class ChatStream(object):
    """Puts the pieces together into the JSON object that the same request gives without streaming.
    ``heard(text, reasoning)`` gets all of both so far, as functions, after each piece that brings some."""

    def __init__(self, heard=lambda text, reasoning: None):
        self._heard = heard
        self._decoder = codecs.getincrementaldecoder("utf-8-sig")("replace")
        self._rest = ""
        self._json, self._text, self._reasoning = {}, [], []
        self._finish = self._refused = None
        self._ended = self.begun = False

    def feed(self, data):
        self.begun = True
        *lines, self._rest = re.split("\r?\n", self._rest + self._decoder.decode(data))
        before = len(self._text) + len(self._reasoning)
        for line in lines:
            self._line(line)
        if len(self._text) + len(self._reasoning) > before:
            self._heard(lambda: "".join(self._text), lambda: "".join(self._reasoning))

    def _line(self, line):
        if not line.startswith("data:"):
            return      # a comment keeps the line open
        data = js_trim(line[5:])
        if data == "[DONE]":
            self._ended = True
            return
        try:
            piece = as_dict(strict_json(data))
        except ValueError:
            return
        # The price and the usage come with the last pieces. An empty field does not wipe out a known one.
        self._json.update((key, value) for key, value in piece.items() if key != "choices" and value is not None)
        self._refused = piece.get("error") or self._refused
        choices = piece.get("choices")
        choice = as_dict(choices[0]) if isinstance(choices, list) and choices else {}
        delta = as_dict(choice.get("delta"))
        thought = delta.get("reasoning_content") if delta.get("reasoning") is None else delta["reasoning"]
        for said, more in ((self._text, delta.get("content")), (self._reasoning, thought)):
            if isinstance(more, str) and more:
                said.append(more)
        if choice.get("finish_reason") is not None:
            self._finish = choice["finish_reason"]

    def answer(self, broken=None):
        """(the JSON object, what went wrong or None). ``broken`` is why the body has no end, if it has none.
        The part that arrived can hold the price, so it is there in any case."""
        self._line(self._rest)
        error = broken
        if self._refused:
            said = as_dict(self._refused).get("message")
            error = NanoodleError("the provider stopped the answer: "
                                  + js_string(self._refused if said is None else said)[:300], code="http")
        elif not (broken or self._ended or self._finish):
            error = NanoodleError("the answer broke off before its end. It may have been billed", code="network")
        reasoning = "".join(self._reasoning)
        message = {"content": "".join(self._text), **({"reasoning": reasoning} if reasoning else {})}
        return {**self._json, "choices": [{"message": message, "finish_reason": self._finish}]}, error
