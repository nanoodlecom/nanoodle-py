"""Options of a model whose text an earlier step still has to write, on wires into modelOpts.<key> or modelOpts.
What a step needs can depend on them. So a step is refused only when it would fail with the saved value and every
choice there is. Its real texts are checked when its turn comes.
"""

from .errors import NanoodleError
from .setting_kit import setting_kit
from .setting_ports import option_key
from .steps import as_dict
from .video_jobs import option_values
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

    def check_texts(texts):
        fields = fill_wired_settings(node.type, node.fields, texts, kit)
        check(as_dict(fields.get("modelOpts")))

    _passes_once(tries, check_texts)


def check_each_job(entry, check):
    """Which input ports could a video model accept while all of its options are still to come?"""
    params = entry.params or {}
    deciding = dict.fromkeys(("generation_mode", "mode", "people", "task"))
    for desc in params.values():
        deciding.update(as_dict(as_dict(desc).get("showWhen")))
    tries = [{}]
    for key in deciding:
        desc = as_dict(params.get(key))
        values = (True, False) if desc.get("type") in ("switch", "boolean") else option_values(desc)
        if len(tries) * (len(values) + 1) > _MOST_TRIES:
            return
        tries = [more for opts in tries for more in (opts, *({**opts, key: value} for value in values))]
    _passes_once(tries, check)


def _passes_once(tries, check):
    failure = None
    for choice in tries:
        try:
            check(choice)
            return
        except NanoodleError as error:
            failure = failure or error
    raise failure
