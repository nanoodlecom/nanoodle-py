"""What an answer holds that several models or servers write in different ways."""

from .steps import as_dict
from .unset import js_trim


def reply_text(content):
    """The text of a chat answer, or None when it has none. Some send it as a list of texts, or of parts with a text."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    parts = (part if isinstance(part, str) else as_dict(part).get("text") for part in content)
    return "".join(part for part in parts if isinstance(part, str))


def first_link(*values):
    """The first of these that can be a link: a text that is not blank. A number or an object is no result that could be
    opened."""
    return next((value for value in values if isinstance(value, str) and js_trim(value)), None)
