"""The voice sample of a Speech step: what conformance/cases/provider/voice-sample.json does not show."""

import unittest

from nanoodle import NanoodleError
from nanoodle.graph import Node
from nanoodle.models import VOICE_SAMPLES
from nanoodle.requirements import check_step
from nanoodle.voice_sample import UNKNOWN, _sample_key, is_unknown_sampler
from tests._util import MockedTest
from tests.harness import binary_response


class VoiceSampleTest(MockedTest):
    def test_only_an_entry_of_its_own_names_the_key(self):
        def key(parameters):
            return _sample_key("m", {"supported_parameters": parameters})
        self.assertEqual(key({"ref_audio": True, "reference_audio_url": {"required": True}}),
                         {"key": "reference_audio_url", "link": True, "only": True})
        self.assertEqual(key({"reference_audio": {"type": "string"}}),
                         {"key": "reference_audio", "link": False, "only": False})
        for odd in ({"ref_audio": "yes"}, {"ref_audio": None}, {"my_ref_audio": {}}, {"ref_audios": {}}, {}, None, 5, []):
            with self.subTest(odd):
                self.assertIsNone(key(odd))
        self.assertIs(_sample_key("m", None), UNKNOWN)

    def test_a_known_model_needs_no_list(self):
        for model in VOICE_SAMPLES:
            self.assertFalse(is_unknown_sampler(model, None))
        self.assertTrue(is_unknown_sampler("some-voice", None))
        self.assertFalse(is_unknown_sampler("some-voice", {"audio": [{"id": "some-voice"}]}))

    def test_a_model_that_cannot_copy_a_voice_is_named_before_a_missing_text(self):
        with self.assertRaises(NanoodleError) as caught:
            check_step(Node("s", "tts", {"model": "some-voice"}), ["audio"],
                       catalog={"audio": [{"id": "some-voice", "supported_parameters": {}}]})
        self.assertEqual(caught.exception.code, "unsupported-model-input")

    def test_nothing_is_looked_up_for_a_graph_that_needs_no_list(self):
        self.mock.script("POST", "/api/v1/audio/speech", binary_response(b"ID3\4sound", cost=0))
        self.wf_dict({"nodes": [{"id": "s", "type": "tts",
                                 "fields": {"model": "some-voice", "prompt": "hi", "voice": "ash"}}], "links": []}).run()
        self.assertEqual([request.path for request in self.mock.requests], ["/api/v1/audio/speech"])


if __name__ == "__main__":
    unittest.main()
