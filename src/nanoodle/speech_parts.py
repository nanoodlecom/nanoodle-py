"""A text that is longer than a Speech model takes: it is spoken in parts, one paid request each, and the sounds become
one.
"""

import re

from .catalog import catalog_item
from .errors import NanoodleError
from .media import is_data_url, make_data_url, parse_data_url
from .models import audio_dropped_keys
from .paid_parts import MOST_PARTS
from .prompt_caps import _node_fields, _to_units, prompt_cap, speaks_in_parts, utf8_speech_cap, utf16_len, weights_han
from .sound_files import join_sounds
from .steps import model_of
from .unset import _JS_SPACE, js_trim, well_formed

# Where a text can be cut, best first: after a sentence or a line, after a comma or a dash, and between words.
_ENDS = [re.compile(source.replace("SPACE", "[%s]" % _JS_SPACE)) for source in (
    r"""[.!?…]["'”’»)\]]*(?=SPACE)|[。！？]["'”’」』）]*|\n""", "[,;:](?=SPACE)|SPACE[—–](?=SPACE)|[、，；：]", "SPACE")]
_SPACES = re.compile("[%s]*" % _JS_SPACE)
# A part is not shorter than this share of the limit because of a better place for the cut.
_LEAST = 0.4

HAN_TOO_WIDE = "A Han character needs two units, but this model allows only one. Choose another model."
UTF8_TOO_WIDE = "A character needs more UTF-8 bytes than this model allows. Choose another model."

# Unicode 17 Script=Han, as used by the JavaScript executor. Python's re has no script properties.
_HAN = re.compile(
    r"[\u2e80-\u2e99\u2e9b-\u2ef3\u2f00-\u2fd5\u3005\u3007\u3021-\u3029\u3038-\u303b"
    r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufa6d\ufa70-\ufad9\U00016fe2-\U00016fe3\U00016ff0-\U00016ff6"
    r"\U00020000-\U0002a6df\U0002a700-\U0002b81d\U0002b820-\U0002cead\U0002ceb0-\U0002ebe0"
    r"\U0002ebf0-\U0002ee5d\U0002f800-\U0002fa1d\U00030000-\U0003134a\U00031350-\U00033479]")


def _byte_length(text):
    return len(text.encode("utf-8"))


def weighted_length(text):
    if len(text) == 1:
        return 2 if _HAN.fullmatch(text) else 1
    return len(text) + sum(1 for _ in _HAN.finditer(text))


def speech_counter(row):
    """The function counting units of the exact input of one request."""
    if utf8_speech_cap(row):
        return _byte_length
    return weighted_length if weights_han(row) else utf16_len


def character_too_wide(row):
    return UTF8_TOO_WIDE if utf8_speech_cap(row) else HAN_TOO_WIDE


def takes_speech_input(node):
    return speaks_in_parts(node) and not audio_dropped_keys(model_of(node))


def speech_input(node, settings):
    """The exact input override of a Speech request, if it can be spoken in parts."""
    if "input" not in settings or not takes_speech_input(node):
        return None
    text = settings["input"]
    if not isinstance(text, str) or not js_trim(text):
        raise NanoodleError("The extraJson.input setting for Speech must be a nonempty string.", code="invalid-setting")
    return text


def _weighted_window(text, start, cap, length):
    """First and last acceptable cut positions in code points, with both limits measured in billed units."""
    used, first, least = 0, 1, cap * _LEAST
    for index in range(start, len(text)):
        used += length(text[index])
        if used > cap:
            return first, index - start
        if used < least:
            first += 1
    return first, len(text) - start


def _speech_texts(text, cap, length):
    """Keep code points whole. The default limit counts UTF-16 units."""
    text = js_trim(text)
    weighted = length is not utf16_len
    parts, units, start = [], text if weighted else _to_units(text), 0
    while cap and cap > 0 and start < len(units):
        first, last = _weighted_window(units, start, cap, length) if weighted else (cap * _LEAST, cap)
        if not last:
            return None
        if last >= len(units) - start:
            break
        head = units[start:start + last + 1]
        ends = (max((m.end() for m in pattern.finditer(head) if m.end() <= last), default=0) for pattern in _ENDS)
        at = next((end for end in ends if end >= first), None)
        if at is None:      # not between the two halves of an emoji
            at = (last - 1 or 2) if not weighted and "\ud800" <= head[last - 1] <= "\udbff" else last
        parts.append(js_trim(head[:at]))
        start = _SPACES.match(units, start + at).end()
    rest = units[start:]
    if rest:
        parts.append(rest)
    if weighted:
        return parts
    # The halves of an emoji come together again. One that was alone in the text stays as it is.
    return [part.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass") for part in parts]


def texts_to_speak(node, text, catalog=None, learned=None, *, override=None):
    """One text per paid request, or None if a single character cannot fit within the model's cap."""
    if not speaks_in_parts(node):
        return [text]
    length = speech_counter(catalog_item(catalog, "audio", _node_fields(node).get("model")))
    cap = prompt_cap(node, catalog, learned)
    text = override if override is not None else text
    if length is _byte_length:
        text = well_formed(text)
    if override is not None:
        # A fitting advanced input used to go out verbatim, including the spaces at its ends.
        if not cap or length(text) <= cap:
            return [text]
    return _speech_texts(text, cap, length)


def planned_speech(node, text, catalog, learned, override):
    """Check weighted text and explicit inputs against the same learned cap the run will use."""
    row = catalog_item(catalog, "audio", _node_fields(node).get("model"))
    use_learned = override is not None or speech_counter(row) is not utf16_len
    return texts_to_speak(node, text, catalog, learned if use_learned else None, override=override)


def _spoken_length(texts, row):
    length = speech_counter(row)
    return utf16_len(" ".join(texts)) if length is utf16_len else sum(map(length, texts))


def _unit(row):
    return "UTF-8 bytes" if utf8_speech_cap(row) else "characters"


def check_speech_texts(texts, row=None):
    """Refuse a text that cannot fit or would take too many requests."""
    if texts is None:
        raise NanoodleError(character_too_wide(row), code="unsupported-model-input")
    if len(texts) > MOST_PARTS:
        raise NanoodleError("This text is too long for this model: %d %s, and at most about %d go in one run. "
                            "Shorten it, or choose another model."
                            % (_spoken_length(texts, row), _unit(row), _spoken_length(texts[:MOST_PARTS], row)),
                            code="unsupported-model-input")


def speak_in_parts(engine, node, texts, settings, speak, row=None):
    """The link of one sound for all the texts. ``settings``: what else makes the sound what it is. ``speak(text, job)``
    buys the sound of one text, or waits for the ``job`` that it became, and gives its link."""
    check_speech_texts(texts, row)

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
                "The parts can’t be joined here, so only the first %d of %d %s are read out."
                % (_spoken_length(texts[:len(files) or 1], row), _spoken_length(texts, row), _unit(row))))
        if len(files) < 2:
            return files[0] if files else links[0]
        mimes_and_bytes = map(parse_data_url, files)
        data, mime = join_sounds([(data, mime) for mime, data in mimes_and_bytes], engine.program_limits())
        return make_data_url(data, mime)
    return engine.in_parts(node, ["speech", settings, texts], len(texts), lambda i, job: speak(texts[i], job), finish,
                           step=lambda i: engine.note_going(node, "speaking part %d/%d…" % (i + 1, len(texts))),
                           is_last=is_last)
