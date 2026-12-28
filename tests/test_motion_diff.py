"""Motion director's in-memory edits, independent of the provider and a browser."""

import json
import unittest

from nanoodle.errors import NanoodleError
from nanoodle.motion_diff import apply_motion_diff
from nanoodle.motion_plan import read_plan, write_plan

_BEFORE = write_plan(read_plan())
_HEADERS = "--- a/motion.json\n+++ b/motion.json\n"
_CHANGE = '@@\n-  "cycles": 1,\n+  "cycles": 3,'
_AFTER = _BEFORE.replace('"cycles": 1', '"cycles": 3')
_END = r"\ No newline at end of file"


class TestMotionDiff(unittest.TestCase):
    def refused(self, answer, reason="could not apply", before=_BEFORE):
        with self.assertRaises(NanoodleError) as caught:
            apply_motion_diff(before, answer)
        self.assertEqual(caught.exception.code, "empty-result")
        self.assertIn(reason, str(caught.exception))

    def test_one_file(self):
        self.assertEqual(apply_motion_diff(_BEFORE, _HEADERS + _CHANGE), _AFTER)
        self.refused("Here's the edit:\n" + _HEADERS + _CHANGE, "returned no diff")
        self.refused(_HEADERS + _CHANGE + "\n--- a/other\n+++ b/other\n" + _CHANGE, "motion.json alone")
        self.refused(_HEADERS + _CHANGE + "\0")
        self.refused(_HEADERS + _CHANGE + "\n@@\n+{}")

    def test_fences_and_reasoning(self):
        answer = ("> Reasoning\n```diff\nother\n```\n> Reasoned for 2 seconds\n"
                  "The change:\n  ``` diff \n" + _HEADERS + _CHANGE + "\n  ```\nDone")
        self.assertEqual(apply_motion_diff(_BEFORE, answer), _AFTER)
        self.refused(answer.replace("  ``` diff ", "  ``` DIFF "), "returned no diff")
        self.refused(answer.replace("  ```\nDone", "    ```\nDone"), "motion.json alone")

    def test_immutable_hunk_positions(self):
        # The first edit is already there. It still occupies its context.
        satisfied = '@@\n   "y": 50,\n-  "size": 17,\n+  "size": 42,\n   "travel": 18,\n'
        self.assertEqual(apply_motion_diff(_BEFORE, _HEADERS + satisfied + _CHANGE), _AFTER)
        self.refused(_HEADERS + satisfied + '@@\n-  "travel": 18,\n+  "travel": 19,')
        self.refused(_HEADERS + _CHANGE + "\n" + _CHANGE)
        self.refused(_HEADERS + _CHANGE + '\n@@\n-  "size": 42,\n+  "size": 17,')
        self.refused(_HEADERS + _CHANGE + '\n@@\n-  "trail": 7,\n+  "trail": 1,')

    def test_declared_counts(self):
        wrong = _HEADERS + _CHANGE.replace("@@", "@@ -12,3 +4,3 @@")
        self.assertEqual(apply_motion_diff(_BEFORE, wrong), _AFTER)
        self.refused("diff --git a/motion.json b/motion.json\nindex 0..a\n" + wrong)
        self.refused(_HEADERS + _CHANGE.replace("@@", "@@ -9007199254740992 +8 @@"))
        self.refused(_HEADERS + _CHANGE.replace("@@", "@@ -" + "0" * 32 + "8 +8 @@"))

    def test_recover_only_anchored_changes(self):
        stale = '@@\n   "tilt": 25,\n-\t"cycles": 1,;\n+\t"cycles": 3,\n ...'
        self.assertEqual(apply_motion_diff(_BEFORE, _HEADERS + stale), _AFTER)
        self.refused(_HEADERS + stale.replace('"cycles": 1', '"cycles": 2'))
        # Both old lines exist, but the intervening travel and tilt are missing.
        self.refused(_HEADERS + '@@\n   "size": 42,\n-  "cycles": 1,\n+  "cycles": 3,')

    def test_context_corrects_names_on_added_lines_only(self):
        move = ('@@\n-  "size": 42,\n@@\n "sizes": 40,\n "trail": 0,\n'
                '-"effect": "none",\n+"effect": "stars",\n+"sizes": 30,')
        self.assertEqual(json.loads(apply_motion_diff(_BEFORE, _HEADERS + move)),
                         {**json.loads(_BEFORE), "effect": "stars", "size": 30})

    def test_renamed_edit_replaces_or_preserves_final_line(self):
        move = '@@\n-  "size": 42,\n@@\n   "sizes": 40,\n-  "points": []\n'
        added = '+  "sizes": 22,\n+  "points": []\n'
        shifted = _BEFORE.replace('  "size": 42,\n', '').replace('  "points"', '  "size": 22,\n  "points"')
        keeps_last = _HEADERS + move + added + ' }'
        new_last = _HEADERS + move + '-}\n' + added + '+}\n   "stale": 0'
        self.assertEqual(apply_motion_diff(_BEFORE, keeps_last), shifted)
        self.assertEqual(apply_motion_diff(_BEFORE, new_last), shifted + "\n")

    def test_insertion_needs_context_from_both_directions(self):
        move = '@@\n-  "tilt": 0,\n@@\n   "cycles": 1 ,\n+  "tilt": 9,\n   "trail": 0 ,'
        edited = apply_motion_diff(_BEFORE, _HEADERS + move)
        self.assertIn('  "cycles": 1,\n  "tilt": 9,\n  "trail": 0,', edited)
        self.refused(_HEADERS + move.replace('"trail": 0 ,', '"effect": "none",'))

    def test_mixed_line_endings(self):
        size = '@@ -5 +5 @@\r\n-  "size": 42,\r\n+  "size": 30,\r\n'
        self.assertEqual(apply_motion_diff(_BEFORE, _HEADERS + size + _CHANGE),
                         _AFTER.replace('"size": 42', '"size": 30'))
        self.refused(_HEADERS + size.replace("42", "41") + _CHANGE)
        self.refused(_HEADERS + _CHANGE.replace("1,\n", "1,\r\n"))

    def test_end_of_file(self):
        answer = _HEADERS + _CHANGE + "\n@@\n-}\n" + _END + "\n+}"
        self.assertEqual(apply_motion_diff(_BEFORE, answer), _AFTER + "\n")
        self.assertEqual(apply_motion_diff(_BEFORE, answer + "\n" + _END), _AFTER)
        self.refused(_HEADERS + _CHANGE + "\n" + _END)
        # A CR can delimit an end marker and prevent a fuzzy retry.
        self.refused(_HEADERS + _CHANGE.replace("@@", "@@\n ..") + "\r" + _END)

    def test_preamble_does_not_control_line_endings(self):
        git = "\t\rdiff --git a/motion.json b/motion.json\n"
        headers = _HEADERS.replace("\n", "\r\n", 1)
        change = _CHANGE.replace("\n", "\r\n", 1)
        answer = "```diff\n" + git + headers + change + "\n```"
        self.assertEqual(apply_motion_diff(_BEFORE, answer), _AFTER)

    def test_largest_plan_and_ambiguous_places(self):
        points = [[4 * i, 50, 77] for i in range(16)]
        raw = json.dumps({"path": "custom", "points": points})
        raw = raw[:-1] + " " * (16384 - len(raw)) + "}"
        before = write_plan(read_plan(raw))
        self.assertEqual(len(before.splitlines()), 93)
        # A line number cannot distinguish the same coordinate in different points.
        update = _HEADERS + '@@ -90 +90 @@\n-      77\n+      88'
        self.refused(update, before=before)
        # The end-marker fallback uses the nearest hint for repeated lines.
        changed = json.loads(apply_motion_diff(before, update + "\n" + _END))
        self.assertEqual(changed["points"], points[:-1] + [[60, 50, 88]])
        for count, index in (("0", 1), ("00", 0)):
            edit = update.replace("-90", "-17," + count) + "\n" + _END
            self.assertEqual(json.loads(apply_motion_diff(before, edit))["points"][index][2], 88)

    def test_reply_cap_counts_utf16_units(self):
        answer = "```diff\n" + _HEADERS + _CHANGE + "\n```"
        padding = 16384 - len(answer) - 1
        answer = ("🚀" * (padding // 2) + "x" * (padding % 2)) + "\n" + answer
        self.assertEqual(apply_motion_diff(_BEFORE, answer), _AFTER)
        self.refused("x" + answer, "16,384")

    def test_many_context_rows_without_recursion(self):
        answer = _HEADERS + _CHANGE.replace("@@\n", "@@\n" + " ...\n" * 3000)
        self.assertEqual(apply_motion_diff(_BEFORE, answer), _AFTER)
