"""Mix audio and a soundtrack that keeps the video's sound: what the shared cases cannot see."""

import array
import os
import shutil
import tempfile
import unittest
from unittest import mock

from tests import fixture
from tests._util import tripwire_http
from tests.test_local_programs import HAS_FFMPEG, media

from nanoodle import MediaRef, NanoodleError, Workflow, estimate_graph_cost, wav
from nanoodle.audio_mix import loudness, mix_sounds, mix_soundtrack, start_of
from nanoodle.local_media import _NoAudioStream, _exit_error, mux_soundtrack
from nanoodle.media import make_data_url


def sound(samples, rate=44100):
    """16-bit samples of one channel as a WAV data URL."""
    data = array.array("h", samples).tobytes()
    return make_data_url(wav.header(len(data), rate, 1) + data, "audio/wav")


def steady(level, seconds):
    return sound([level] * round(seconds * 44100))


def samples_of(data):
    return array.array("h", data[44:])


def link(source, port, target, to):
    return {"from": {"node": source, "port": port}, "to": {"node": target, "port": to}}


class SettingsTest(unittest.TestCase):
    def test_ffmpeg_8_can_leave_the_map_blank_and_name_it_in_the_next_error(self):
        blank = "Stream map '' matches no streams."
        advice = "To ignore this, add a trailing '?' to the map."
        failed = "Failed to set value '%s' for option 'map': Invalid argument"
        for stream in ("0:a:0", "1:a:0"):
            lines = [blank, advice, failed % stream, "Error parsing options for output file out.mp4.",
                     "Error opening output files: Invalid argument"]
            prefixed = "[out#0/wav] " + blank + "\r\n[AVFormat @ 0x1] " + failed % stream
            for text in ("\n".join(lines), prefixed + "\r\n" + "p" * 500 + "/private.wav"):
                error = _exit_error("ffmpeg", mock.Mock(returncode=234), text)
                self.assertIsInstance(error, _NoAudioStream)
                self.assertEqual(str(error), "ffmpeg failed (exit 234): Stream map '%s' matches no streams." % stream)

        audio, video = failed % "0:a:0", failed % "0:V:0"
        for lines in ([blank], [audio], [audio, blank], [blank, advice, video], [blank, video, audio],
                      [blank, "Invalid data found when processing input", audio],
                      ["Error opening /tmp/" + blank, audio], [blank, audio + ".mp4"],
                      ["Stream map '0:V:0' matches no streams.", audio]):
            with self.subTest(lines=lines):
                error = _exit_error("ffmpeg", mock.Mock(returncode=234), "\n".join(lines))
                self.assertNotIsInstance(error, _NoAudioStream)

    def test_long_ffmpeg_diagnostics_keep_the_audio_failure_without_the_paths(self):
        for index, stream in enumerate(("0:a:0", "1:A:0")):
            line = "Stream map '%s' matches no streams." % stream
            text = "[out#0/wav @ 0x1234] %s\r\nError parsing options for output file /%s/private.wav." % (line, "p" * 500)
            error = _exit_error("ffmpeg", mock.Mock(returncode=1), text)
            self.assertEqual(error.code, "media-failed")
            self.assertEqual(str(error), "ffmpeg failed (exit 1): Stream map '%d:a:0' matches no streams." % index)
            self.assertNotIn("private.wav", repr(vars(error)))
        other = _exit_error("ffmpeg", mock.Mock(returncode=1), "x" * 600 + "\n/nanoodle-media-private/out.wav")
        self.assertEqual(str(other), "ffmpeg failed (exit 1): " + ("x" * 600 + "\nout.wav")[-400:])

    def test_what_is_no_number(self):
        self.assertEqual([loudness(value) for value in (None, "", "x", True, "50", -3, "1e9")], [1, 1, 1, 1, .5, 0, 4])
        self.assertEqual([start_of(value) for value in (None, "", "x", -3, " 2.5 ")], [0, 0, 0, 0, 2.5])


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg and ffprobe are not on PATH")
class MixTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.temp, True)
        patch = mock.patch.object(tempfile, "tempdir", self.temp)
        patch.start()
        self.addCleanup(patch.stop)

    def left(self):
        return os.listdir(self.temp)

    def test_a_sound_that_starts_later_has_no_seam(self):
        mixed = samples_of(MediaRef(mix_sounds([(steady(100, 3), 1, 0), (steady(1000, 2), .5, 65535 / 44100)], False)).bytes())
        self.assertEqual(len(mixed), 65535 + 2 * 44100)
        self.assertEqual([mixed[i] for i in (0, 65534, 65535, 65536, 131071, 131072)], [100, 100, 600, 600, 600, 600])
        self.assertEqual([mixed[i] for i in (3 * 44100 - 1, 3 * 44100, len(mixed) - 1)], [600, 500, 500])
        self.assertEqual(self.left(), [])

    def test_a_repeated_sound_goes_on_with_its_first_sample_right_after_its_last_one(self):
        # The video has no sound.
        seconds, limits = 3.5, {"cancel_check": lambda: None, "deadline": None}
        for length in (1, 100, 70_001):
            samples = [i % 30_011 + 5 for i in range(length)]
            path = os.path.join(self.temp, "sound.wav")
            with open(path, "wb") as f:
                f.write(MediaRef(sound(samples, 48000)).bytes())
            out = mix_soundtrack(fixture("media/clipSilent.mp4"), path, seconds, True, (1, 1), self.temp, limits)
            with open(out, "rb") as f:
                mixed = samples_of(f.read())
            self.assertEqual(len(mixed), seconds * 48000 * 2)
            wrong = sum(abs(value - samples[(i >> 1) % length]) > 1 for i, value in enumerate(mixed))
            self.assertEqual(wrong, 0, "%d samples" % length)

    def test_a_long_path_cannot_hide_a_missing_track_or_turn_a_decode_failure_into_silence(self):
        limits = {"cancel_check": lambda: None, "deadline": None}
        video = os.path.join(self.temp, "silent-" + "x" * max(0, 202 - len(self.temp)) + ".mp4")
        shutil.copyfile(fixture("media/clipSilent.mp4"), video)
        audio = os.path.join(self.temp, "sound.wav")
        with open(audio, "wb") as f:
            f.write(MediaRef(steady(1000, .1)).bytes())
        out = mix_soundtrack(video, audio, .1, False, (1, 1), self.temp, limits)
        with open(out, "rb") as f:
            self.assertAlmostEqual(samples_of(f.read())[100], 1000, delta=1)
        with self.assertRaisesRegex(NanoodleError, "^the audio input has no sound in it$"):
            mix_soundtrack(video, video, .1, False, (1, 1), self.temp, limits)

        broken = os.path.join(self.temp, "matches no streams.mp4")
        with open(broken, "wb") as f:
            f.write(b"broken")
        with self.assertRaisesRegex(NanoodleError, "read the video’s own sound"):
            mix_soundtrack(broken, audio, .1, False, (1, 1), self.temp, limits)

    def test_files_are_removed_after_a_failure(self):
        with self.assertRaisesRegex(NanoodleError, "read one of the sounds") as ctx:
            mix_sounds([(steady(1, .1), 1, 0), ("data:audio/wav;base64,AAAA", 1, 0)], False)
        self.assertEqual((ctx.exception.code, self.left()), ("media-failed", []))

        def stop():
            raise NanoodleError("stop", code="cancelled")
        with self.assertRaises(NanoodleError) as ctx:
            mux_soundtrack(media("clipA.mp4"), steady(1, .1), True, volumes=(1, 1), cancel_check=stop)
        self.assertEqual((ctx.exception.code, self.left()), ("cancelled", []))


class WorkflowTest(unittest.TestCase):
    def test_a_large_sound_may_go_into_a_mix_because_the_mix_is_what_is_sent(self):
        graph = {"nodes": [{"id": "s", "type": "aupload"}, {"id": "m", "type": "mixaudio"},
                           {"id": "t", "type": "transcribe", "fields": {"model": "m1"}},
                           {"id": "d", "type": "aupload", "name": "Direct"},
                           {"id": "u", "type": "llm", "fields": {"model": "m1", "prompt": "What is this?"}}],
                 "links": [link("s", "audio", "m", "audio2"), link("m", "audio", "t", "audio"), link("d", "audio", "u", "audio")]}
        big, small = "data:audio/wav;base64," + "A" * 5 * 1024 * 1024, steady(1, .1)

        def refusal(inputs):
            with self.assertRaises((NanoodleError, AssertionError)) as ctx:
                Workflow.from_dict(graph, api_key="k", http=tripwire_http).run(inputs)
            return getattr(ctx.exception, "code", None), str(ctx.exception)
        code, message = refusal({"Direct": big, "Audio": small})
        self.assertEqual(code, "body-too-large")
        self.assertIn("cut it with a Trim audio step", message)
        self.assertNotEqual(refusal({"Direct": small, "Audio": big})[0], "body-too-large")

    def test_the_steps_are_free(self):
        nodes = [{"id": "m", "type": "mixaudio", "fields": {}}, {"id": "s", "type": "soundtrack", "fields": {"keepSound": True}},
                 {"id": "k", "type": "mask", "fields": {}}, {"id": "q", "type": "qr", "fields": {}},
                 {"id": "t", "type": "trimvideo", "fields": {}}]
        cost = estimate_graph_cost({"nodes": nodes, "links": []}, {})
        self.assertEqual((cost.usd, cost.exact, cost.unpriced), (0, True, 0))


if __name__ == "__main__":
    unittest.main()
