"""Wires from a step that finished without what they should carry. The step they lead to must stop before it
sends anything: without the input it would be paid for something else."""

from .errors import NanoodleError
from .graph import picture_number

# The paid steps whose answer decides which of their outputs there are.
_MAY_LACK = ("model3d", "splitsong", "videosound")


def check_still_render(links, is_still, brings=lambda link: True):
    """Render 3D makes a picture or a video, never both. A step that is wired to its video stops when it is
    set to a still image, unless the picture of the same render goes to that step too, or another wire fills
    the port. ``is_still(node id)``: is this a Render 3D that makes a picture? ``brings(link)``: does this wire
    carry something?"""
    for link in links:
        if link.from_port != "video" or not is_still(link.from_node):
            continue
        if not any(other.from_port == "image" if other.from_node == link.from_node
                   else other.to_port == link.to_port and brings(other) for other in links):
            raise NanoodleError("Render 3D is set to Still image. Set its Output to Video to use its video.",
                                code="missing-input")


def check_missing_files(links, finished, brings, lost, made, name_of):
    """A paid step can finish without a file that is wired on: it was lost on the way, a 3D model did not return it, or
    there were fewer pictures. Another wire that fills the same port will do, but not for a picture: the wire says which
    one is meant. ``finished(node id)`` is the node if it finished, else None. ``lost(link)`` is the URL of a file that
    was lost, "" when it is not known, else None. ``made(node id)``: the number of pictures."""
    for link in links:
        node = finished(link.from_node)
        if node is None or brings(link):
            continue
        url, number = lost(link), picture_number(node.type, link.from_port)
        if number and url is None:
            raise NanoodleError("There is no picture %d: %s made %d. Wire another picture or remove the wire."
                                % (number, name_of(node.id), made(node.id)), code="missing-input")
        if any(brings(other) for other in links if other.to_port == link.to_port):
            continue
        if url is not None:
            error = NanoodleError('the %s file of "%s" could not be downloaded, so this step was not run'
                                  % (link.from_port, name_of(node.id)), code="download")
            error.url = url
            raise error
        if node.type in _MAY_LACK:
            raise NanoodleError('"%s" did not return "%s" — change its settings, or remove that wire'
                                % (name_of(node.id), link.from_port), code="missing-input")
