"""What model_settings decides where Python and JavaScript count or read values
differently. The expected values are those of nanoodle-js. What goes out in a
run is checked by the kit (provider/image-settings, jobs/video-settings, ...).
"""

import unittest

from nanoodle.audio_nodes import extra_json
from nanoodle.errors import NanoodleError
from nanoodle.graph import Node
from nanoodle.model_settings import image_settings, not_sent_message, video_settings


def _video(entry, value):
    node = Node("v", "tvideo", {"model": "m", "duration": value})
    send, not_sent = video_settings(node, {"supported_parameters": {"parameters": {"duration": entry}}})
    return send.get("duration"), len(not_sent)


class LongRanges(unittest.TestCase):
    """More than 120 steps: the length is a number on a step of the range."""

    def test_a_half_goes_up(self):
        for low, step, value, used in ((0, 0.5, "7.25", 7.5), (0, 0.25, "7.125", 7.25), (2.5, None, "9", 10),
                                       (0.5, None, "7", 8)):
            entry = {"min": low, "max": 400, "step": step, "default": 5}
            self.assertEqual(_video(entry, value), (used, 1), entry)

    def test_a_whole_number_is_not_sent_as_a_float(self):
        for value in ("42", 42.0, "42.0"):
            length, warnings = _video({"min": 1, "max": 600, "step": 0.1}, value)
            self.assertEqual((repr(length), warnings), ("42", 0))

    def test_what_is_no_length_becomes_the_default_or_the_start_of_the_range(self):
        entry = {"min": 1, "max": 400, "step": 0.1}
        self.assertEqual(_video({**entry, "default": 30}, "soon"), (30, 1))
        self.assertEqual(_video(entry, "soon"), (1, 1))
        self.assertEqual(_video(entry, ""), (None, 0))


class Reading(unittest.TestCase):
    def test_a_row_that_lists_nothing_still_says_something(self):
        # An empty list is true in JavaScript: the model is known and takes no aspect.
        node = Node("i", "image", {"model": "m", "aspect": "16:9"})
        self.assertEqual(image_settings(node, {"supported_parameters": []}), ({"size": "1024x1024"}, [], None))
        self.assertEqual(image_settings(node, {})[1], [{"field": "aspect", "value": "16:9"}])

    def test_the_warning_quotes_values_as_javascript_writes_them(self):
        for value, shown in ((5.0, "5"), (True, "true"), ("é" * 70, "é" * 60)):
            message = not_sent_message({"field": "fps", "value": value, "used": 24}, "m")
            self.assertEqual(message, 'fps "%s" is not offered by m, so "24" is used. '
                                      'Change or clear the setting.' % shown)

    def test_advanced_parameters_are_strict_json(self):
        for text in ('{"seed": NaN}', '{"seed": Infinity}', "[" * 100000, '{"n":' + "[" * 600 + "]" * 600 + "}"):
            with self.assertRaises(NanoodleError) as caught:
                extra_json(Node("m", "music", {"extraJson": text}))
            self.assertEqual(caught.exception.code, "invalid-setting")
            self.assertIn("invalid JSON in extraJson", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
