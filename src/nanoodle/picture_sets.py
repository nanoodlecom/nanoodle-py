"""Picture sets: an Image, Edit or Inpaint step can make several pictures at once. ``image`` is the chosen one, ``images``
all of them, and picture1 to picture99 one each, by their place in the answer. How many there will be is known before the
run in most cases, so that a wire from a picture that nobody makes stops it before anything is paid.
"""

import re
from collections import namedtuple

from .catalog import catalog_item, image_limit, supported
from .errors import NanoodleError
from .fields import number_of
from .graph import PICTURE_STEPS, picture_number
from .setting_ports import option_key
from .steps import as_dict, model_of

# The most pictures in a set.
MAX_PICTURES = 99
# The options of a model that decide how many pictures it makes.
_DECIDES = ("vector_operation", "nano_banana_3_mode")

# A step with its fields as far as they are known before the run, and the names of those that only the run can tell.
Settled = namedtuple("Settled", "node later")


def _variations(node):
    return max(1, int(number_of(node.fields.get("variations")) or 1))


def _fixed_count(row):
    """The number of pictures that a model makes whatever it is asked for, 0 when it makes what it is asked for."""
    fixed = number_of(as_dict(supported(row)).get("fixed_image_count")) or 0
    return int(fixed) if fixed > 1 else 0


def _model_opts(node):
    return as_dict(node.fields.get("modelOpts"))


def pictures_asked(node, row):
    """How many pictures a step asks its model for, which is what it pays for. Some models always make the same number,
    and a conversion always makes one. Without a catalog row nothing says what the model takes, so the step asks for what
    is set."""
    if not row:
        return _variations(node)
    if _fixed_count(row):
        return _fixed_count(row)
    if _model_opts(node).get("vector_operation") == "convert":
        return 1
    return min(image_limit(row, "max_output_images"), _variations(node))


def pictures_planned(settled, catalog):
    """The same number before the run, or 0 when only the run can tell: for a model that the catalog does not have, one
    that splits a picture into layers or makes a set of its own size, and while a wire still has to bring what decides it."""
    node, later = settled.node, settled.later
    model = model_of(node)
    row = None if "model" in later else catalog_item(catalog, "image", model)
    if not row or "modelOpts" in later or any(option_key(port) in _DECIDES for port in later):
        return 0
    if re.search("layer", model, re.I) or _model_opts(node).get("nano_banana_3_mode") == "layer-decomposition":
        return 0
    asked = pictures_asked(node, row)
    if not _fixed_count(row) and ("variations" in later or (asked == 1 and re.search("sequential", model, re.I))):
        return 0
    return asked


def counts_pictures(node, outbound):
    """Does it matter for the run how many pictures this step makes? Then its model is looked up before the first
    payment."""
    return node.type in PICTURE_STEPS and (
        _variations(node) > 1 or any(picture_number(node.type, link.from_port) > 1 for link in outbound))


def list_asked_for(settled, catalog):
    """The number that an Image step asks for, or 0. A model that takes no list is not worth a set of pictures."""
    return pictures_planned(settled, catalog) if settled.node.type == "image" else 0


def planned_list(settled, catalog):
    """How many pictures the list ``images`` will bring: 1, or 0 when it can be more. An edit can bring more than it was
    asked for."""
    return int(list_asked_for(settled, catalog) == 1)


def first_of_each(inp):
    """The inputs with one value each: the first of a list."""
    return {port: next(iter(value), None) if isinstance(value, (list, tuple)) else value for port, value in inp.items()}


def count_pictures(ports, lists):
    """(at least, likely) how many pictures these ``ports`` bring when some of them bring a list. ``lists``: port -> how
    many, 0 as long as nobody knows. Likely, a list that nobody has counted yet is enough for two."""
    counts = lists.values()
    least = ports + sum(max(1, count) - 1 for count in counts)
    return least, max(2, least) if 0 in counts else least


def check_pictures_planned(links, settled, name_of, catalog):
    """Raise for a wire that is sure to stay empty. ``links``: those into one step. ``settled``: node id -> Settled."""
    for link in links:
        source = settled[link.from_node]
        number = picture_number(source.node.type, link.from_port)
        planned = pictures_planned(source, catalog) if number > 1 else 0
        if planned and number > planned:
            raise NanoodleError("There will be no picture %d: %s is set to make %d. Change that or remove the wire."
                                % (number, name_of(link.from_node), planned), code="missing-input")


def picture_out(out, number, is_lost):
    """One picture of a finished step, None when it did not make that one. A picture that could not be collected is no
    longer in ``images``, and the ones after it keep their number: ``is_lost(number)`` says which those are."""
    if is_lost(number):
        return None
    place = number - 1 - sum(map(is_lost, range(1, number)))
    pictures = out.get("images") or [out.get("image")]
    return pictures[place] if place < len(pictures) else None
