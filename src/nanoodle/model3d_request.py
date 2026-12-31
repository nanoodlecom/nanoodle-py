"""What a 3D model is asked with: the views, the reference picture and the settings, under the names that its
catalog row lists. Shared by the checks before a run, the step and the estimate."""

import re
from collections import namedtuple

from .catalog import catalog_item, model3d_input_mods, no_entry
from .errors import NanoodleError
from .graph import EDIT_IMG_RE, display_name
from .mesh_file import held_mesh, written
from .models import MESH_KINDS, MESH_MODE_MODELS, ONE_MESH_FORMAT, QUAD_FBX_RE
from .steps import as_dict, port_number
from .unset import _JS_SPACE, js_string, js_trim, js_truthy
from .video_jobs import described, first_given, is_set, params_of, show_when_ok
from .video_reference import is_link_only

_VIEW_KEYS = ("images", "image_urls", "view_images", "multiview_image_urls")
_REFERENCE_KEYS = ("texture_image", "texture_image_url", "style_image", "ref_image")
# The keys that a list of views takes the place of.
SINGLE_PICTURE_KEYS = ("images", "image_urls", "imageDataUrl", "image_url")
# The key of a list of views that goes out beside a 3D file.
BESIDE_MESH_KEY = "multiview_image_urls"

# ``sides`` are what the ports show, in order, when the model names them: image is the first, imageN the Nth.
# ``named`` says that each picture goes out with its side.
Views = namedtuple("Views", "key min max named sides")
# One of them: the number of its port, its place among the pictures of that port, and its side or None.
View = namedtuple("View", "port nth side")
# ``image`` is the port number of the single picture, ``views`` go into the list ``key``, ``reference`` is the key for the
# reference picture, and ``left`` counts the pictures of lists that are too many.
PicturePlan = namedtuple("PicturePlan", "image key views reference left")


def mesh_for(model, url):
    """The wired 3D file as this model takes it. Meshy refuses a data URL that names a 3D type."""
    if not model.startswith("meshy/"):
        return url
    return re.sub(r"\Adata:[^,]*?(;base64)?,", r"data:application/octet-stream\1,", url, flags=re.I)


def _whole(value):
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    return int(value) if number and float(value).is_integer() else None


def model3d_views(row):
    """How a model takes several pictures, as Views, or None when it takes one."""
    params = params_of(row)
    key = next((key for key in _VIEW_KEYS if as_dict(params.get(key)).get("type") == "array"), None)
    if key is None:
        return None
    param = params[key]
    listed = as_dict(as_dict(as_dict(param.get("items")).get("properties")).get("view")).get("enum")
    if isinstance(listed, list):
        return Views(key, 1, len(listed) + 1, True, ["front", *listed])
    words = re.search(r"\bfront(?:, (?:back|left|right|top|bottom))+", str(param.get("description") or "").lower())
    least, most = _whole(param.get("minItems")), _whole(param.get("maxItems"))
    return Views(key, 1 if least is None else least, 4 if most is None else most, False,
                 words[0].split(", ") if words else None)


def in_any_order(row):
    """Do all pictures of a list go to this model, one after the other? Without its entry nobody knows, and plan_pictures
    refuses them."""
    views = model3d_views(row)
    return not row or (views is not None and views.sides is None)


def needs_model3d_entry(link):
    """Can only the entry of its model say how to send what this wire brings to a 3D step? A single picture at ``image``
    has one name everywhere."""
    port = link.to_port
    return port == "reference" or (EDIT_IMG_RE.match(port) is not None
                                   and (port_number(port) > 1 or link.from_port == "images"))


def _view(side):
    return side.replace("_", " ") + " view"


def _unsupported(message):
    return NanoodleError(message, code="unsupported-model-input")


def _missing(message):
    return NanoodleError(message, code="missing-input")


def plan_pictures(catalog, model, counts, mesh, reference):
    """Which picture goes where, as a PicturePlan. Raises when the model cannot take the pictures as they are
    wired: it would be paid for a result that lacks one. ``counts``: how many pictures come at each image port, by its
    number, and 0 when only the run can tell. ``mesh`` and ``reference`` say whether those are wired."""
    row, wired = catalog_item(catalog, "model3d", model), sorted(counts)
    takes, params, spec = model3d_input_mods(catalog, model), params_of(row), model3d_views(row)
    # The website leaves out the picture at ``image`` for such a model and says so. It refuses the others, and so
    # do we.
    if not takes["image"] and any(port > 1 for port in wired):
        raise _unsupported("this 3D model takes no pictures — remove the image wires, or pick a model that does")
    if mesh and takes["mesh"] is False:
        raise _unsupported("Choose a model that accepts a 3D file.")
    ports, reference_key = wired if takes["image"] else [], None
    if not row and (reference or any(port > 1 or counts[port] != 1 for port in ports)):
        raise no_entry("3D", (catalog or {}).get("model3d"), model)
    if reference:
        reference_key = next((key for key in _REFERENCE_KEYS if js_truthy(params.get(key))), None)
        if not reference_key:
            raise _unsupported("this 3D model takes no reference picture — remove that wire, or pick a model that does")
    if ports and ports[0] != 1 and spec and spec.sides:
        raise _missing("connect the %s to the image port too — the other views cannot be sent without it"
                       % _view(spec.sides[0]))
    plan = PicturePlan(ports[0] if ports else None, None, [], reference_key, 0)
    # Of a list, only the first picture goes to a port that stands for one side, or for the only picture.
    pictures = [View(port, nth, None) for port in ports
                for nth in range((counts[port] or 1) if in_any_order(row) else 1)]
    if len(pictures) < 2:
        return plan
    if mesh and not (spec and spec.key == BESIDE_MESH_KEY):
        raise _unsupported("this model takes a 3D file or several pictures, not both — remove one of them")
    if not spec:
        raise _unsupported("this 3D model takes one picture, and %d are wired — remove the others, or pick a model "
                           "that takes several" % len(ports))
    if (ports[-1] if spec.named else len(ports)) > spec.max:
        raise _unsupported("this 3D model takes at most %d pictures — remove the others, or pick a model that takes "
                           "more" % spec.max)
    if reference_key == "texture_image_url" and js_truthy(params.get("texture_image_urls")):
        plan = plan._replace(reference="texture_image_urls")
    if spec.named:
        return plan._replace(key=spec.key, views=[view._replace(side=spec.sides[view.port - 1]) for view in pictures[1:]])
    gap = next((side for i, side in enumerate(spec.sides or (), 1) if i <= len(ports) and i not in ports), None)
    if gap:
        raise _missing("connect the %s too — this model takes the views in a fixed order" % _view(gap))
    if len(pictures) < spec.min and all(counts[port] for port in ports):
        raise _missing("this 3D model needs at least %d pictures, or a single one" % spec.min)
    return plan._replace(image=None, key=spec.key, views=pictures[:spec.max], left=max(0, len(pictures) - spec.max))


def settings_in_use(opts, catalog, model, mesh=False):
    """(what a step has set, without the settings that only count beside another one that is set differently, an entry of
    not_sent (model_settings.py) for each of those). Its card does not show them, and the model may refuse them. A 3D file
    decides the mode of the models that have one for it."""
    entry = described(catalog_item(catalog, "model3d", model))
    settings, idle = {**opts, **({"input_mode": "mesh"} if mesh and model in MESH_MODE_MODELS else {})}, []
    for key, value in opts.items():
        param = as_dict(entry.params.get(key))
        requires = param.get("requires")
        when = {**({requires: True} if isinstance(requires, str) else {}), **as_dict(param.get("showWhen"))}
        if show_when_ok(when, settings, entry):
            continue
        settings.pop(key, None)
        if is_set(value) and js_string(value) != js_string(
                first_given(entry.defaults.get(key), param.get("default"), "")):
            idle.append({"field": key, "value": value, "when": when})
    return settings, idle


def place_pictures(settings, plan, url_of=lambda view: None, reference=None):
    """The settings of a request: without what the views replace, and with the pictures ``url_of(view)`` in their
    places."""
    extra = dict(settings)
    if plan.views:
        for key in (*SINGLE_PICTURE_KEYS, *("view_%s" % view.side for view in plan.views if view.side)):
            extra.pop(key, None)
        extra[plan.key] = [{"view": view.side, "image_url": url_of(view)} if view.side else url_of(view)
                           for view in plan.views]
    if plan.reference:
        extra[plan.reference] = [reference] if plan.reference == "texture_image_urls" else reference
    return extra


def check_json_settings(settings, catalog, model):
    """A setting that must be a list or an object and is still text has a mistake in its JSON."""
    params = params_of(catalog_item(catalog, "model3d", model))
    for key, value in settings.items():
        param = as_dict(params.get(key))
        if isinstance(value, str) and param.get("type") in ("array", "object"):
            raise NanoodleError('there is a mistake in the JSON of "%s"' % (param.get("label") or key),
                                code="invalid-setting")


def move_views(inp, chosen, runs, catalog):
    """The inputs of a 3D step into which a model was wired. The ports still show the sides of the one that was
    chosen in the step. Where both name their sides, each picture moves to the port that has its side on the
    model that runs."""
    before, after = (model3d_views(catalog_item(catalog, "model3d", model)) for model in (chosen, runs))
    if not (before and before.sides and after and after.sides) or before.sides == after.sides:
        return inp
    moved = {}
    for port, value in inp.items():
        number = port_number(port) if EDIT_IMG_RE.match(port) else 0
        if not 0 < number <= len(before.sides):
            moved[port] = value
            continue
        side = before.sides[number - 1]
        if side not in after.sides:
            raise _unsupported("the model %s takes no %s — remove that wire, or name another model"
                               % (runs, _view(side)))
        at = after.sides.index(side) + 1
        moved["image" if at == 1 else "image%d" % at] = value
    return moved


def is_mesh_link(node, link, read):
    """Does this wire bring a link to a 3D file as text to the ``model`` port of a 3D step, and not the name of a model?
    ``read()`` gives what it brings."""
    if node.type != "model3d" or link.to_port != "model":
        return False
    text = read()
    return isinstance(text, str) and re.fullmatch("https://[^%s]+" % re.escape(_JS_SPACE), js_trim(text), re.I) is not None


def check_paint_model(settings, pictured, catalog, model):
    """Meshy N1 paints from a picture. ``pictured``: is one wired?"""
    if (js_truthy(params_of(catalog_item(catalog, "model3d", model)).get("texture_model"))
            and settings.get("texture_model") == "meshy-n1"
            and js_string(settings.get("should_texture")) != "false" and not pictured):
        raise _missing("Meshy N1 paints from a picture. Connect one, or pick another texture model.")


# The steps that open a 3D file here: the port for it, and the kinds of file they read.
_READS_MESH = {"render3d": ("model", ("GLB", "GLTF")), "slice-3d": ("model", ("GLB", "GLTF", "PLY")),
               "game": ("mesh[0-9]*", ("GLB",)), "skeleton": ("mesh", ("GLB",)),
               "localskeleton": ("mesh", ("GLB",)),
               "moveset": ("mesh", ("GLB",)), "build3d": ("mesh", ("GLB",)), "animated": ("mesh", ("GLB",)),
               "facerig": ("mesh", ("GLB",)), "lipsync3d": ("mesh", ("GLB",))}


def wired_meshes(links, graph, wires):
    """What the 3D inputs on these wires hold (mesh_file.held_mesh), "" where nobody knows: for another step, and when a
    wire brings the file into the input."""
    def held(nid):
        source = graph.node(nid)
        return held_mesh(source.fields if source.type == "mupload" and not wires.inbound(nid) else {})
    return [held(link.from_node) for link in links]


def check_meshes(node, model, ports, meshes, link, catalog):
    """Refuse a 3D file that this step or its model cannot open. A paid step would send it for nothing. ``model``: that of
    a 3D step, None for the others. ``meshes(port)``: the kinds of file that the wires into a port bring, ""
    where nobody knows. ``link(port)`` is "file" when it has no public link."""
    is_3d = node.type == "model3d"
    if is_3d and link("model") == "file" and is_link_only(described(catalog_item(catalog, "model3d", model)), "model_url"):
        raise NanoodleError("“model” only takes a file with a public web link. Connect one made by another step, or pick "
                            "another model.", code="invalid-input")
    port, reads = _READS_MESH.get(node.type, ("", None))
    if is_3d:
        port, reads = "model", next((kinds for models, kinds in MESH_KINDS if models.search(model or "")), None)
    for own in ports if reads else ():
        if not re.fullmatch(port, own):
            continue
        kind = next((held for held in meshes(own) if held and held.upper() not in reads), None)
        if kind:
            raise NanoodleError(
                "This 3D file is %s, and %s takes %s. Save it as GLB, or convert it with a 3D model step first." % (
                    written(kind), display_name(node), ", ".join(map(written, reads))),
                code="unsupported-model-input" if is_3d else "media-failed")


def mesh_readers(takers):
    """Those that take the 3D file of a step on these wires (engine.takers): [(name, kinds that it reads)]."""
    readers = []
    for link, step in takers:
        port, reads = _READS_MESH.get(step.type, (None, ()))
        if port and link.from_port == "model" and re.fullmatch(port, link.to_port):
            readers.append((display_name(step), reads))
    return readers


def _only_format(model, settings):
    """The only kind of file that a model makes, or None. Tripo makes its quad meshes as FBX."""
    quad = settings.get("quad")
    return "FBX" if js_truthy(quad) and quad != "false" and QUAD_FBX_RE.search(model) else ONE_MESH_FORMAT.get(model)


def unopened_mesh(settings, model, readers):
    """What to say when the next step cannot open what this model makes, or "". The file is still good to save, so the
    run goes on."""
    made = _only_format(model, settings)
    name = made and next((name for name, reads in readers if made not in reads), None)
    if not name:
        return ""
    if made == "FBX":
        return "Quads make this an FBX file, which %s can’t open. Turn quads off." % name
    return "This model makes a %s file, which %s can’t open. Pick another model." % (made, name)


def glb_setting(settings, catalog, model, readers):
    """The setting to change so that the model is exported as GLB, or as glTF where it has no GLB and one of the next
    steps reads that: (key, value, the value now, the kind). None when it is already, or cannot be."""
    if not readers or _only_format(model, settings):
        return None
    row = catalog_item(catalog, "model3d", model)
    defaults = as_dict(as_dict(as_dict(row).get("supported_parameters")).get("defaults"))

    def kind_of(option):
        return js_string(option.get("value") if isinstance(option, dict) else option).upper()
    for key, param in params_of(row).items():
        options = as_dict(param).get("options")
        if not re.search(r"(?:^|_)format\Z|^target_formats\Z", key) or not isinstance(options, list):
            continue
        listed = {kind_of(option): option for option in reversed(options)}
        opens = next((kind for kind in ("GLB", "GLTF")
                      if kind in listed and any(kind in reads for _name, reads in readers)), None)
        if opens is None:
            continue
        value = listed[opens]["value"] if isinstance(listed[opens], dict) else listed[opens]
        was = next((v for v in (settings.get(key), defaults.get(key), param.get("default")) if v is not None), None)
        if param.get("type") == "multiselect":
            if isinstance(was, list) and was and opens not in map(kind_of, was):
                return key, [*was, value], was, opens
        elif was is not None and was != "" and kind_of(was) != opens:
            return key, value, was, opens
    return None
