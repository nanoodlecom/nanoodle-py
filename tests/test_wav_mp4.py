"""Trimming WAV files and joining matching MP4 clips. Neither needs ffmpeg."""

import array
import math
import os
import shutil
import struct
import subprocess
import unittest
from unittest import mock

from tests import fixture

from nanoodle import MediaRef, NanoodleError
from nanoodle import mp4cat, wav
from nanoodle.local_media import concat_videos, trim_audio_to_wav
from nanoodle.media import make_data_url, media_from_file


def tone(seconds, rate=48000, channels=2, claimed=None):
    samples = array.array("h", (round(12000 * math.sin(2 * math.pi * 440 * (i // channels) / rate))
                                for i in range(int(seconds * rate) * channels)))
    raw = samples.tobytes()
    size = len(raw) if claimed is None else claimed
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + size & 0xFFFFFFFF, b"WAVE", b"fmt ", 16, 1, channels, rate,
                       rate * channels * 2, channels * 2, 16, b"data", size) + raw


def samples_of(data):
    return array.array("h", data[44:])


class WavTest(unittest.TestCase):
    def test_a_piece_without_ffmpeg(self):
        with mock.patch("nanoodle.local_media.shutil.which", return_value=None):
            url = trim_audio_to_wav(make_data_url(tone(2), "audio/wav"), "0.5", "1")
        data = MediaRef(url).bytes()
        self.assertEqual(struct.unpack_from("<HHI", data, 20), (1, 1, 16000))
        samples = samples_of(data)
        self.assertEqual(len(samples), 16000)
        self.assertAlmostEqual(max(samples), 12000, delta=200)
        rising = sum(a < 0 <= b for a, b in zip(samples, samples[1:]))
        self.assertAlmostEqual(rising, 440, delta=1)

    def test_lengths(self):
        clip = tone(3, rate=8000, channels=1)
        for start, length, default, seconds in ((0, 0, None, 3), (1, 0, None, 2), (0, 0, 2, 2), (2.5, 9, None, .5)):
            with self.subTest(start=start, length=length, default=default):
                self.assertEqual(len(samples_of(wav.cut(clip, start, length, 8000, default))), seconds * 8000)

    def test_a_header_that_claims_too_much(self):
        self.assertEqual(len(samples_of(wav.cut(tone(1, 8000, 1, claimed=0xFFFFFFFF), 0, 0, 8000))), 8000)

    def test_start_past_the_end(self):
        with self.assertRaisesRegex(NanoodleError, r"\(9s\) is past the end of this clip, which is only 1\.0s") as ctx:
            wav.cut(tone(1, 8000, 1), 9, 1, 8000)
        self.assertEqual(ctx.exception.code, "media-failed")
        with self.assertRaisesRegex(NanoodleError, "is past the end of this clip"):
            wav.cut(tone(1, 8000, 1), 1e308, 1, 8000)

    def test_the_steps_that_take_a_sound_decide_its_quality(self):
        for takers, sound in (((), "full"), (("trim", "remix"), "full"), (("remix", "transcribe"), "full"),
                              (("llm", "lipsync", "transcribe"), "speech"), (("game", "llm"), "fit")):
            self.assertEqual(wav.sound_for(takers), sound, takers)

    def test_a_clip_keeps_its_own_sound_up_to_a_size(self):
        clip, told = tone(1, 48000, 2), []
        self.assertEqual(wav.cut(clip, 0, 0, "full", on_reduced=told.append), clip)
        self.assertEqual(wav.cut(clip, 0.5, 0, "fit"), wav.header(96000, 48000, 2) + clip[-96000:])
        full = 192000 * 4 / 3 + 100
        for word in ("full", "fit"):
            for room, rate, channels in ((full, 48000, 2), (full - 1, 44100, 1), (64200, 24000, 1), (1, 16000, 1)):
                with self.subTest(word, room=room), mock.patch.dict(wav.MOST_CHARS, {word: room}):
                    made = wav.cut(clip, 0, 0, word, on_reduced=told.append)
                    self.assertEqual(struct.unpack_from("<HHI", made, 20), (1, channels, rate))
                    self.assertAlmostEqual(len(samples_of(made)), rate * channels, delta=1)
        self.assertEqual(told, [44100, 24000, 16000])       # for a request nobody has to know

    def test_numbers_of_another_kind_become_whole_ones(self):
        raw = array.array("f", (0, 0.5, -1, 1.5)).tobytes()
        clip = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(raw), b"WAVE", b"fmt ", 16, 3, 2, 8000, 64000, 8, 32,
                           b"data", len(raw)) + raw
        self.assertEqual(list(samples_of(wav.cut(clip, 0, 0, "full"))), [0, 16384, -32768, 32767])

    def test_what_is_halfway_between_two_numbers_is_rounded_as_in_javascript(self):
        # At the second of the new moments the mean is a third of 3, halved: 0.5, or a hair less.
        raw = array.array("h", (0, 0, 0, 0, 3, 0, 3, 0)).tobytes()
        cut = wav.cut(wav.header(len(raw), 32000, 2) + raw, 0, 0, 24000)
        self.assertEqual(array.array("h", cut[44:]).tolist(), [0, 1, 2])

    def test_many_channels_become_one_without_ffmpeg(self):
        clip = tone(1, 16000, 6)
        self.assertIsNone(wav.cut(clip, 0, 0, "full"))
        with mock.patch("nanoodle.local_media.shutil.which", return_value=None):
            made = MediaRef(trim_audio_to_wav(make_data_url(clip, "audio/wav"), 0, 1, "full")).bytes()
        self.assertEqual(struct.unpack_from("<HHI", made, 20), (1, 1, 16000))

    def test_other_files_are_left_to_ffmpeg(self):
        self.assertIsNone(wav.cut(b"ID3\x04", 0, 1, 16000))
        compressed = bytearray(tone(1, 8000, 1))
        compressed[20] = 17
        self.assertIsNone(wav.cut(bytes(compressed), 0, 1, 16000))

    def test_a_stop_is_noticed_within_a_long_clip(self):
        check = mock.Mock(side_effect=[None, None, NanoodleError("stop", code="cancelled")])
        with self.assertRaisesRegex(NanoodleError, "stop"):
            wav.cut(tone(20, 16000, 1), 0, 0, 8000, None, check)


class Mp4JoinTest(unittest.TestCase):
    def clip(self, name):
        return media_from_file(fixture(os.path.join("media", name + ".mp4")))

    def test_matching_clips_without_ffmpeg(self):
        with mock.patch("nanoodle.local_media.shutil.which", return_value=None):
            joined = MediaRef(concat_videos([self.clip("clipA"), self.clip("clipB")], dedup=False)).bytes()
        self.assertGreater(len(joined), 20000)
        if shutil.which("ffprobe"):
            said = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-show_entries",
                                   "stream=nb_read_frames,duration", "-of", "csv=p=0", "pipe:0"],
                                  input=joined, capture_output=True, check=True)
            self.assertEqual(said.stderr, b"")
            picture, sound = (line.split(",") for line in said.stdout.decode().split())
            self.assertEqual((float(picture[0]), picture[1]), (2, "50"))
            self.assertAlmostEqual(float(sound[0]), 2, delta=.05)

    def test_doubt_is_left_to_ffmpeg(self):
        a, other, silent = (self.clip(name).bytes() for name in ("clipA", "clipC", "clipSilent"))
        for name, clips in (("other size", [a, other]), ("no sound", [a, silent]), ("cut off", [a, a[:-4000]]),
                            ("not MP4", [a, b"nothing"]), ("empty", [a, b""])):
            with self.subTest(name):
                self.assertIsNone(mp4cat.join(clips))


if __name__ == "__main__":
    unittest.main()
