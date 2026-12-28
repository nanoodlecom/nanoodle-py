"""Change a motion plan in memory with one billed chat answer (docs/SPEC-motion-diff.md)."""

import re

from .chat_nodes import ask_director
from .errors import NanoodleError
from .graph import MOTION_STEPS
from .motion_diff import apply_motion_diff
from .motion_plan import director_target, parse_json, read_plan, write_plan
from .steps import model_of
from .unset import _JS_SPACE, js_trim

# The editor's brief (page_assets/motion/director.mjs) followed by Patchling's diff instructions.
_EDIT = """Edit only motion.json, the plan for one 2D animation. Return a unified diff with headers --- a/motion.json and +++ b/motion.json. Quote removed lines exactly. Keep every key and leave every unrequested setting unchanged. Keep the file valid JSON. Never add code or links.

"""
_ANIMATION = """path is drift (sway and bank), orbit (clockwise), figure8, bounce (vertical), still or custom.
x and y set the center in percent across and down the frame, 0 to 100. size is 1 to 100 percent of the shorter side. Leave room around the subject.
travel is the distance from center in percent, 0 to 45. tilt is clockwise degrees, -360 to 360. cycles is 1 to 6 whole repeats per movie. trail is 0 to 8 whole afterimages.
effect selects particles behind the subject. Use none, fireflies (a twilight meadow), current (silk ribbons of light), stars (star trails), aurora (northern lights over a lake), petals (cherry blossoms), galaxy (spiral galaxy) or rain (neon rain over a city). Change it only when asked.
For custom, keep x, y and travel in the file. Movement comes from points, a list of 2 to 16 [timePercent, xPercent, yPercent] triples. Start time at 0 and increase it strictly below 100. The path returns to the first point at 100. Coordinates range from 0 to 100. For every other path, points must be [].
"""
_TRANSITION = """duration is the entire clip length in seconds, 1 to 30. playback is once (first image to last) or loop (there and back).
hold is the percentage of each pass to pause at EACH end, 0 to 40. seed is a whole number from 0 to 9999. Change seed only to request a new pattern. Keep numbers numeric. The artwork is supplied separately.
"""
_BRIEFS = {
    "animate2d": _ANIMATION,
    "particlemorph": "Particle morph. scatter controls the spread of the particles, 0 to 150 percent.\n" + _TRANSITION,
    "inktransition": ("Ink transition. detail controls the roughness of the ink edge, 0 to 150 percent. direction is "
                      "right, left, up, down or center (spread out from the center).\n" + _TRANSITION),
}
_DIFF = """Output a full unified git diff into a "```diff" block.
Return a unified diff that git apply can read. Use relative paths, both file headers and accurate hunk counts. Include unchanged context when available.
```diff
diff --git a/file.py b/file.py
--- a/file.py
+++ b/file.py
@@ -1,2 +1,2 @@
-def old():
+def new():
     return 42
```
Use --- /dev/null to create a file and +++ /dev/null to delete one. A deletion must remove the entire original file. Preserve unrelated text and final newlines.
"""
_GEMINI = re.compile(r"^(?:google/|models/)?gemini(?:-|$)")
# A Join can put a picture right after the last word of the prompt.
_FILE = re.compile(r"data:[^:,%s]*,|blob:" % re.escape(_JS_SPACE), re.I | re.ASCII)


def check_motion_targets(node, graph, links, certain=None, *, effect_known=True):
    """Use the overridden target, after settings are applied. Uncertain wires wait until they carry a result."""
    if node.type not in MOTION_STEPS:
        return
    target = director_target(node.fields) if node.type == "motiondirector" else node.type
    plans = []
    for link in links:
        if certain is not None and link.from_node not in certain:
            continue
        source = graph.node(link.from_node)
        if source.type != "motiondirector":
            continue
        if link.to_port in ("word", "effect", "layout", "clip"):
            raise NanoodleError("Connect Motion director to Motion plan.", code="invalid-input")
        if link.to_port == "plan":
            plans.append(source)
    if node.type == "transitionimage":
        if not effect_known:
            return
        target = node.fields.get("effect") or "particlemorph"
    if any(director_target(source.fields, node_id=source.id) != target for source in plans):
        raise NanoodleError("Choose the matching animation in Motion director before running.", code="invalid-setting")


def _director_plan(target, value, *, code="invalid-setting"):
    if target == "animate2d":
        return read_plan(value, code=code)
    from .motion import read_transition_plan
    return read_transition_plan(target, value, code=code)


def check_director(fields, known):
    """Check what is known before the run, then what arrives at the step."""
    target = director_target(fields)
    if known("plan"):
        _director_plan(target, fields.get("plan"))
    for field, blank, message, code in (
            ("prompt", "missing-input", "Describe how the subject should move.", "invalid-input"),
            ("model", "no-model", "Choose a chat model for Motion director.", "invalid-setting")):
        if known(field):
            text = fields.get(field)
            if not isinstance(text, str) or not js_trim(text):
                raise NanoodleError(message, code=blank)
            if _FILE.search(text):
                raise NanoodleError("Motion director takes text. Connect the picture to the animation step.", code=code)


def _edited_plan(target, original, before, answer):
    """A manual plan can omit settings. An edit must keep every one, exactly once."""
    edited = apply_motion_diff(before, answer)
    try:
        changed = parse_json(edited)
    except (ValueError, RecursionError):
        raise NanoodleError("Motion director returned invalid JSON. Try a smaller change.", code="empty-result") from None
    if not isinstance(changed, dict) or original.keys() - changed.keys():
        raise NanoodleError("Motion director removed a setting. Try a smaller change.", code="empty-result")
    after = write_plan(_director_plan(target, changed, code="empty-result"))
    # Only a key delimiter in a valid plan can hold a colon. A repeated key would disappear on loading.
    if edited.count(":") != len(changed):
        raise NanoodleError("Motion director repeated a setting. Try a smaller change.", code="empty-result")
    if after == before:
        raise NanoodleError("The motion plan did not change. Ask for a specific change.", code="empty-result")
    return after


def run_director(engine, node, inp, on_cost):
    """Only the two texts go out. An unusable edit stays paid and is never asked for again."""
    target = director_target(node.fields)
    original = _director_plan(target, node.fields.get("plan"))
    before = write_plan(original)
    instructions = _EDIT + _BRIEFS[target] + _DIFF
    prompt = js_trim(node.fields["prompt"])
    if _GEMINI.match(model_of(node)):
        prompt = instructions + "\n" + prompt
    messages = [{"role": "system", "content": instructions},
                {"role": "user", "content": prompt + "\nFile: motion.json\nContent:\n" + before}]
    answer = ask_director(engine, node, on_cost, messages)
    engine.check_cancel()
    return {"text": _edited_plan(target, original, before, answer)}
