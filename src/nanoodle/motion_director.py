"""Change a motion plan in memory with one billed chat answer (docs/SPEC-motion-diff.md)."""

import re

from .chat_nodes import ask_director
from .errors import NanoodleError
from .motion_diff import apply_motion_diff
from .motion_plan import parse_json, read_plan, write_plan
from .steps import model_of
from .unset import _JS_SPACE, js_trim

# The editor's brief (page_assets/motion/director.mjs) followed by Patchling's diff instructions.
_INSTRUCTIONS = """Edit only motion.json, the plan for one 2D animation. Return a unified diff with headers --- a/motion.json and +++ b/motion.json. Quote removed lines exactly. Keep every key and leave every unrequested setting unchanged. Keep the file valid JSON. Never add code or links.

path is drift (sway and bank), orbit (clockwise), figure8, bounce (vertical), still or custom.
x and y set the center in percent across and down the frame, 0 to 100. size is 1 to 100 percent of the shorter side. Leave room around the subject.
travel is the distance from center in percent, 0 to 45. tilt is clockwise degrees, -360 to 360. cycles is 1 to 6 whole repeats per movie. trail is 0 to 8 whole afterimages.
effect selects particles behind the subject. Use none, fireflies (a twilight meadow), current (silk ribbons of light), stars (star trails), aurora (northern lights over a lake), petals (cherry blossoms), galaxy (spiral galaxy) or rain (neon rain over a city). Change it only when asked.
For custom, keep x, y and travel in the file. Movement comes from points, a list of 2 to 16 [timePercent, xPercent, yPercent] triples. Start time at 0 and increase it strictly below 100. The path returns to the first point at 100. Coordinates range from 0 to 100. For every other path, points must be [].
Output a full unified git diff into a "```diff" block.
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


def check_director(fields, known):
    """Check what is known before the run, then what arrives at the step."""
    if known("plan"):
        read_plan(fields.get("plan"))
    for field, blank, message, code in (
            ("prompt", "missing-input", "Describe how the subject should move.", "invalid-input"),
            ("model", "no-model", "Choose a chat model for Motion director.", "invalid-setting")):
        if known(field):
            text = fields.get(field)
            if not isinstance(text, str) or not js_trim(text):
                raise NanoodleError(message, code=blank)
            if _FILE.search(text):
                raise NanoodleError("Motion director takes text. Connect the picture to Animate 2D.", code=code)


def _edited_plan(original, before, answer):
    """A manual plan can omit settings. An edit must keep every one, exactly once."""
    edited = apply_motion_diff(before, answer)
    try:
        changed = parse_json(edited)
    except (ValueError, RecursionError):
        raise NanoodleError("Motion director returned invalid JSON. Try a smaller change.", code="empty-result") from None
    if not isinstance(changed, dict) or original.keys() - changed.keys():
        raise NanoodleError("Motion director removed a setting. Try a smaller change.", code="empty-result")
    after = write_plan(read_plan(changed, code="empty-result"))
    # Only a key delimiter in a valid plan can hold a colon. A repeated key would disappear on loading.
    if edited.count(":") != len(changed):
        raise NanoodleError("Motion director repeated a setting. Try a smaller change.", code="empty-result")
    if after == before:
        raise NanoodleError("The motion plan did not change. Ask for a specific change.", code="empty-result")
    return after


def run_director(engine, node, inp, on_cost):
    """Only the two texts go out. An unusable edit stays paid and is never asked for again."""
    original = read_plan(node.fields.get("plan"))
    before = write_plan(original)
    prompt = js_trim(node.fields["prompt"])
    if _GEMINI.match(model_of(node)):
        prompt = _INSTRUCTIONS + "\n" + prompt
    messages = [{"role": "system", "content": _INSTRUCTIONS},
                {"role": "user", "content": prompt + "\nFile: motion.json\nContent:\n" + before}]
    answer = ask_director(engine, node, on_cost, messages)
    engine.check_cancel()
    return {"text": _edited_plan(original, before, answer)}
