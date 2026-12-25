"""Wires from a step that finished without what they should carry. The step they lead to must stop before it
sends anything: without the input it would be paid for something else."""

from .errors import NanoodleError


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


def check_missing_files(links, finished, brings, lost, name_of):
    """A paid step can finish without a file that is wired on: it was lost on the way, or a 3D model did not
    return it. Another wire that fills the same port will do. ``finished(node id)`` is the node if it
    finished, else None. ``lost(link)`` is the URL of a file that was lost, "" when it is not known, else None."""
    for link in links:
        node = finished(link.from_node)
        if node is None or any(brings(other) for other in links if other.to_port == link.to_port):
            continue
        url = lost(link)
        if url is not None:
            error = NanoodleError('the %s file of "%s" could not be downloaded, so this step was not run'
                                  % (link.from_port, name_of(node.id)), code="download")
            error.url = url
            raise error
        if node.type == "model3d":
            raise NanoodleError('"%s" did not return "%s" — change its settings, or remove that wire'
                                % (name_of(node.id), link.from_port), code="missing-input")
