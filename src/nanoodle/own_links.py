"""Links to the user's own computer or network on their way to a step at the provider.

NanoGPT cannot open them, so the step gets the file (wired_media.py). Whoever writes such a link chooses what is read
there, so only one that the user put into an input step is read, or that a custom endpoint on that network returned.
"""

import re

from .errors import NanoodleError
from .media import as_url
from .transport import shown_url
from .unset import js_trim
from .web_address import is_local_link

# The steps that take the link to a sound as a setting too -> the links that they take.
LINKED_SOUND_STEPS = {"transcribe": re.compile("https:", re.I), "cleanvoice": re.compile("https?:", re.I)}


def closed_link(link, why, instead):
    error = NanoodleError("NanoGPT can't open %s, which is on your own computer or network, and %s. %s, or use "
                          "a public link" % (shown_url(link), why, instead), code="download")
    error.url = link
    return error


def written_link(link):
    return closed_link(link, "only an input step or a custom endpoint may bring such a link",
                       "Put the file into an input step")


def is_users_link(link, nodes):
    """Did the user put this link into an input step, or into the setting of a step that takes one?"""
    def held(node):
        if node.type.endswith("upload"):
            return node.fields.values()
        return (node.fields.get("url"),) if node.type in LINKED_SOUND_STEPS else ()
    return any(isinstance(value, str) and js_trim(value) == js_trim(link)
               for node in nodes for value in map(as_url, held(node)))


def check_written_link(link, nodes):
    """Raise for a link that a text is sure to bring to a step at the provider. The step would stop, after others were
    paid for."""
    if link and is_local_link(link) and not is_users_link(link, nodes):
        raise written_link(link)
