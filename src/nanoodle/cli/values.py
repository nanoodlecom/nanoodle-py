"""--input and --set values: plain text, @PATH for a file, @@ for a value that starts with @."""

from .. import NanoodleError, media_from_file
from ..inputs import MEDIA_KINDS
from ..iodef import InputResolver, SettingResolver
from .load import unreadable


def _text_file(path, what, node_id, code):
    with open(path, "rb") as f:
        data = f.read()
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise NanoodleError("%s file %r is not UTF-8 text (invalid bytes at offset %d, node %s)"
                            % (what, path, error.start, node_id), code=code, node_id=node_id) from None


def _read(pairs, flag, resolver, code):
    values = {}
    for key, value in pairs:
        if value.startswith("@@"):
            value = value[1:]
        elif value.startswith("@"):
            # What a file holds follows from the input it is for, not from its name.
            spec, path = resolver.resolve(key), value[1:]
            try:
                value = (media_from_file(path) if spec.kind in MEDIA_KINDS
                         else _text_file(path, flag, spec.node_id, code))
            except OSError as error:
                raise unreadable(flag + " file", path, error) from error
        values[key] = value
    return values


def read_inputs(wf, pairs):
    return _read(pairs, "--input", InputResolver(wf.inputs, wf.graph, wf._unlisted_inputs), "invalid-input")


def read_settings(wf, pairs):
    return _read(pairs, "--set", SettingResolver(wf.settings, wf.graph), "invalid-setting")
