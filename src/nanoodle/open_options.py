"""Options of a model whose text an earlier step still has to write, on wires into modelOpts.<key>. What a step needs can
depend on them. So such a step is refused only when it would fail with the saved value and with every choice there is.
Its real texts are checked when its turn comes.
"""

from .errors import NanoodleError
from .setting_kit import setting_kit
from .setting_ports import option_key
from .steps import as_dict
from .wired_settings import fill_wired_settings, option_choices

# More combinations than this are left to the turn of the step.
_MOST_TRIES = 500


def check_each_option(node, pending, catalog, check):
    """Do ``check(options)`` for the model options of a step, with each set of them that it can still get. Raises the
    first failure when all of them fail. ``node`` has its fields as far as they are known, ``pending`` are the ports whose
    text is still to come."""
    ports = list(filter(option_key, pending))
    kit = setting_kit(node, catalog) if ports else None
    tries = [{}]
    for port in ports if kit else ():
        choices = option_choices(port, kit)
        tries = [more for texts in tries for more in (texts, *({**texts, port: choice} for choice in choices))]
        if len(tries) > _MOST_TRIES:
            return
    failure = None
    for texts in tries:
        try:
            check(as_dict(fill_wired_settings(node.type, node.fields, texts, kit).get("modelOpts")))
            return
        except NanoodleError as error:
            failure = failure or error
    raise failure
