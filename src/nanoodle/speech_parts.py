"""A text that is longer than a Speech model takes: it is spoken in parts, one paid request each, and the sounds become
one.
"""

import re

from .errors import NanoodleError
from .media import is_data_url, make_data_url, parse_data_url
from .paid_parts import MOST_PARTS
from .prompt_caps import _to_units, prompt_cap, speaks_in_parts, utf16_len
from .sound_files import join_sounds
from .unset import _JS_SPACE, js_trim

# Where a text can be cut, best first: after a sentence or a line, after a comma or a dash, and between words.
_ENDS = [re.compile(source.replace("SPACE", "[%s]" % _JS_SPACE)) for source in (
    r"""[.!?…]["'”’»)\]]*(?=SPACE)|[。！？]["'”’」』）]*|\n""", "[,;:](?=SPACE)|SPACE[—–](?=SPACE)|[、，；：]", "SPACE")]
_SPACES = re.compile("[%s]*" % _JS_SPACE)
# A part is not shorter than this share of the limit because of a better place for the cut.
_LEAST = 0.4


def _speech_texts(text, cap):
    """Split at ``cap`` UTF-16 units, keeping emoji whole even at a cap of one. Without a cap it is one."""
    parts, units, start = [], _to_units(js_trim(text)), 0
    while cap and 0 < cap < len(units) - start:
        head = units[start:start + cap + 1]
        ends = (max((m.end() for m in pattern.finditer(head) if m.end() <= cap), default=0) for pattern in _ENDS)
        at = next((end for end in ends if end and end >= cap * _LEAST), None)
        if at is None:      # not between the two halves of an emoji
            at = (cap - 1 or 2) if "\ud800" <= head[cap - 1] <= "\udbff" else cap
        parts.append(js_trim(head[:at]))
        start = _SPACES.match(units, start + at).end()
    rest = units[start:]
    # The halves of an emoji come together again. One that was alone in the text stays as it is.
    return [part.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")
            for part in ([*parts, rest] if rest else parts)]


def texts_to_speak(node, text, catalog=None, learned=None):
    """The texts that a step makes of this one, each of them a paid request. ``catalog`` and ``learned``: see
    prompt_cap."""
    return _speech_texts(text, prompt_cap(node, catalog, learned)) if speaks_in_parts(node) else [text]


def _spoken_length(texts):
    return utf16_len(" ".join(texts))


def check_speech_texts(texts):
    """Refuse a text that would take too many requests."""
    if len(texts) > MOST_PARTS:
        raise NanoodleError("This text is too long for this model: %d characters, and at most about %d go in one run. "
                            "Shorten it, or choose another model."
                            % (_spoken_length(texts), _spoken_length(texts[:MOST_PARTS])), code="unsupported-model-input")


def speak_in_parts(engine, node, texts, settings, speak):
    """The link of one sound for all the texts. ``settings``: what else makes the sound what it is. ``speak(text, job)``
    buys the sound of one text, or waits for the ``job`` that it became, and gives its link."""
    check_speech_texts(texts)

    def is_last(link, i, replace):
        """A sound that cannot be read here cannot be joined, so nothing more is paid for."""
        file = link if is_data_url(link) else engine.open_file(link)
        if file and file is not link:
            replace(i, file)
        return not file

    def finish(links, _replace):
        files = [link for link in links if is_data_url(link)]
        if len(files) < len(texts):
            engine.sent_changed(node, "text-cut", (
                "The parts can’t be joined here, so only the first %d of %d characters are read out."
                % (_spoken_length(texts[:len(files) or 1]), _spoken_length(texts))))
        if len(files) < 2:
            return files[0] if files else links[0]
        mimes_and_bytes = map(parse_data_url, files)
        data, mime = join_sounds([(data, mime) for mime, data in mimes_and_bytes], engine.program_limits())
        return make_data_url(data, mime)
    return engine.in_parts(node, ["speech", settings, texts], len(texts), lambda i, job: speak(texts[i], job), finish,
                           step=lambda i: engine.note_going(node, "speaking part %d/%d…" % (i + 1, len(texts))),
                           is_last=is_last)
