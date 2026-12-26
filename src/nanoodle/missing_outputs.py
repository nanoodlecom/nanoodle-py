"""Wires from a step that finished without what they should carry. The step they lead to must stop before it
sends anything: without the input it would be paid for something else."""

from .errors import NanoodleError
from .fields import is_true, number_of
from .graph import picture_number

# The steps that make a picture or a video, never both, and what to change to get the video.
_STILL = {
    "render3d": "Render 3D is set to Still image. Set its Output to Video to use its video.",
    "sprite-stack-render": "Sprite stack render made a still picture. Turn on “Record turntable” to use its video.",
}
# The paid steps whose answer decides which of their outputs there are.
MAY_LACK = frozenset(("model3d", "splitsong", "videosound"))


def is_still_render(nid, graph, wires_to, is_pending):
    """Is this step sure to make a picture and no video? Not while a wire decides it. A strip with several poses gives a
    video without a turntable too, and only one that Slice 3D makes with a single pose is sure to have no more.
    ``wires_to(id)``: the wires into a step that bring something. ``is_pending(id, field)``: does a wire decide the
    field?"""
    node = graph.node(nid)
    if node.type == "render3d":
        return not is_pending(nid, "mode") and node.fields.get("mode") != "video"
    if (node.type != "sprite-stack-render" or is_pending(nid, "turntable")
            or is_true(node.fields.get("turntable"))):
        return False
    strips = [link.from_node for link in wires_to(nid) if link.to_port == "sheet"]
    return bool(strips) and all(
        graph.node(source).type == "slice-3d" and not is_pending(source, "frames")
        and not (number_of(graph.node(source).fields.get("frames")) or 0) > 1 for source in strips)


def check_still_render(links, still_of, brings):
    """A step that is wired to the video of a render stops when that makes a still image, unless the picture of the
    same render goes to that step too, or another wire fills the port. ``still_of(node id)``: the type of a step that
    made a picture and no video, else None. ``brings(link)``: does this wire carry something?"""
    for link in links:
        message = _STILL.get(still_of(link.from_node)) if link.from_port == "video" else None
        if message and not any(other.from_port == "image" if other.from_node == link.from_node
                               else other.to_port == link.to_port and brings(other) for other in links):
            raise NanoodleError(message, code="missing-input")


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
        if node.type in MAY_LACK:
            raise NanoodleError('"%s" did not return "%s" — change its settings, or remove that wire'
                                % (name_of(node.id), link.from_port), code="missing-input")
