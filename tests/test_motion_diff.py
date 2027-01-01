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

    def test_names_come_from_the_lines_beside_the_change(self):
        # The plan has "effect" where the reply has "glow". Keys and values are told apart.
        move = '@@\n   "trail": 0,\n-  "glow": "none",\n+  "glow": "stars",\n   "points": []'
        self.refused(_HEADERS + move)
        kept = '@@\n   "glow": "none",\n-  "points": []\n+  "glow": "stars",\n+  "points": []\n }'
        self.assertEqual(apply_motion_diff(_BEFORE, _HEADERS + kept),
                         _BEFORE.replace('  "points"', '  "effect": "stars",\n  "points"'))
        both = '@@\n   "drift": "drift",\n-  "x": 50,\n+  "x": 40,\n+  "note": "drift",\n   "y": 50,'
        self.assertEqual(apply_motion_diff(_BEFORE, _HEADERS + both),
                         _BEFORE.replace('"x": 50,', '"x": 40,\n  "note": "drift",'))
        # A line that is gone names nothing, so the next one is taken. The repeated key is refused later.
        gone = '@@\n-  "size": 42,\n@@\n   "sizes": 40,\n-  "points": []\n+  "sizes": 22,\n+  "points": []\n }'
        edited = apply_motion_diff(_BEFORE, _HEADERS + gone)
        self.assertEqual(edited.count('"tilt"'), 2)

    def test_insertion_needs_context_from_both_directions(self):
        move = '@@\n-  "tilt": 0,\n@@\n   "cycles": 1 ,\n+  "tilt": 9,\n   "trail": 0 ,'
        edited = apply_motion_diff(_BEFORE, _HEADERS + move)
        self.assertIn('  "cycles": 1,\n  "tilt": 9,\n  "trail": 0,', edited)
        self.refused(_HEADERS + move.replace('"trail": 0 ,', '"effect": "none",'))

    def test_added_lines_that_are_there_already(self):
        again = '@@\n   "x": 50,\n+  "y": 50,\n'
        # With lines on both sides it is clear that the edit is made. Otherwise the plan can want the line twice.
        self.assertEqual(apply_motion_diff(_BEFORE, _HEADERS + again + '   "size": 42,'), _BEFORE)
        self.refused(_HEADERS + again)
        self.refused(_HEADERS + '@@\n   "x": 50 ,\n+  "y": 50,')
        block = '@@\n   "xs": 50,\n+  "y": 50,\n+  "size": 42,\n   "travel": 18,'
        self.refused(_HEADERS + block)

    def test_an_added_line_is_held_by_the_line_beside_it(self):
        for stale in ('   "note": 1,', ' ', ' ['):
            self.refused(_HEADERS + '@@\n   "y": 50,\n' + stale + '\n+  "note": 2,')

    def test_a_removed_line_goes_where_the_context_is(self):
        before = write_plan(read_plan({"path": "custom", "points": [[0, 50, 20], [20, 60, 20], [40, 50, 20]]}))
        # Two lines of the last point changed. Its first line still tells the place from the other points.
        edit = '@@\n       40,\n       51,\n-      20\n+      25\n     ]'
        self.assertEqual(json.loads(apply_motion_diff(before, _HEADERS + edit))["points"][2], [40, 50, 25])
        self.refused(_HEADERS + edit.replace("40", "41"), before=before)
        # The line that should go has another value there. The same line in the next point is not meant.
        self.refused(_HEADERS + '@@ -14,3 +14,2 @@\n       0,\n-      60,\n       20', before=before)

    def test_numbers_that_point_elsewhere(self):
        before = write_plan(read_plan({"path": "custom", "x": 51, "y": 50, "points": [[0, 50, 20], [20, 60, 20]]}))
        edit = '@@ -%d,2 +%d,2 @@\n       0 ,\n-      50,\n+      55,'
        self.assertEqual(json.loads(apply_motion_diff(before, _HEADERS + edit % (13, 13)))["points"][0], [0, 55, 20])

    def test_a_last_hunk_that_is_cut_off(self):
        size = '@@ -5,4 +5,5 @@\n-  "size": 42,\n+  "size": 30,'
        self.refused(_HEADERS + size)
        self.refused("```diff\n" + _HEADERS + size)
        self.assertIn('"size": 30', apply_motion_diff(_BEFORE, _HEADERS + size + "\n" + _CHANGE))
        # The fence shows that the answer is whole, and that only the numbers are wrong.
        self.assertIn('"size": 30', apply_motion_diff(_BEFORE, "```diff\n" + _HEADERS + size + "\n```"))

    def test_mixed_line_endings(self):
        size = '@@ -5 +5 @@\r\n-  "size": 42,\r\n+  "size": 30,\r\n'
        self.assertEqual(apply_motion_diff(_BEFORE, _HEADERS + size + _CHANGE),
                         _AFTER.replace('"size": 42', '"size": 30'))
        self.refused(_HEADERS + size.replace("42", "41") + _CHANGE)
        self.assertEqual(apply_motion_diff(_BEFORE, _HEADERS + _CHANGE.replace("1,\n", "1,\r\n")), _AFTER)
        # A line that only gets another end shows that the ends are meant as they are.
        same = '@@\n   "trail": 0,\n-  "effect": "none",\n+  "effect": "none",\r\n+  "note": 1,\r\n'
        self.assertEqual(apply_motion_diff(_BEFORE, _HEADERS + same),
                         _BEFORE.replace('"none",', '"none",\r\n  "note": 1,'))

    def test_end_of_file(self):
        answer = _HEADERS + _CHANGE + "\n@@\n-}\n" + _END + "\n+}"
        self.assertEqual(apply_motion_diff(_BEFORE, answer), _AFTER)
        self.assertEqual(apply_motion_diff(_BEFORE, answer + "\n" + _END), _AFTER)
        self.refused(_HEADERS + _CHANGE + "\n" + _END)
        # A CR can delimit an end marker and prevent a fuzzy retry.
        self.refused(_HEADERS + _CHANGE.replace("@@", "@@\n ..") + "\r" + _END)

    def test_preamble_does_not_control_line_endings(self):
        git = "\t\rdiff --git a/motion.json b/motion.json\n"
        headers = _HEADERS.replace("\n", "\r\n", 1)
        change = _CHANGE.replace("\n", "\r\n", 1)
        answer = "```diff\n" + headers + change + "\n```"
        self.assertEqual(apply_motion_diff(_BEFORE, answer), _AFTER)
        # A Git header with spaces in front is text beside the edit.
        self.refused(answer.replace("diff\n", "diff\n" + git))

    def test_largest_plan_and_ambiguous_places(self):
        points = [[4 * i, 50, 77] for i in range(16)]
        raw = json.dumps({"path": "custom", "points": points})
        raw = raw[:-1] + " " * (16384 - len(raw)) + "}"
        before = write_plan(read_plan(raw))
        self.assertEqual(len(before.splitlines()), 93)
        # A line number cannot distinguish the same coordinate in different points.
        update = _HEADERS + '@@ -90 +90 @@\n-      77\n+      88'
        self.refused(update, before=before)
        # Nor can an end mark, which belongs to the last line of the file.
        self.refused(update + "\n" + _END, before=before)
        # The other lines of the point can.
        points[-1][2] = 88
        edited = apply_motion_diff(before, update.replace("-      77", "       60,\n       50,\n-      77"))
        self.assertEqual(json.loads(edited)["points"], points)

    def test_reply_cap_counts_utf16_units(self):
        answer = "```diff\n" + _HEADERS + _CHANGE + "\n```"
        padding = 16384 - len(answer) - 1
        answer = ("🚀" * (padding // 2) + "x" * (padding % 2)) + "\n" + answer
        self.assertEqual(apply_motion_diff(_BEFORE, answer), _AFTER)
        self.refused("x" + answer, "16,384")

    def test_many_context_rows_without_recursion(self):
        answer = _HEADERS + _CHANGE.replace("@@\n", "@@\n" + " ...\n" * 3000)
        self.assertEqual(apply_motion_diff(_BEFORE, answer), _AFTER)
