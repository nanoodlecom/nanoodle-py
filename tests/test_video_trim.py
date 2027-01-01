"""Trim video: the plan, the same bytes in every run, and what the shared cases cannot see."""

import hashlib
import os
import subprocess
import sys
import tempfile
import unittest

from tests.harness.mp4 import assert_unmarked_mp4
from tests.test_local_programs import HAS_FFMPEG, SRC, media

from nanoodle import MediaRef, NanoodleError, media_from_file, mp4cat
from nanoodle.inputs import input_value
from nanoodle.iodef import InputSpec
from nanoodle.media import MEDIA_INLINE_MAX
from nanoodle.video_trim import trim_plan, trim_video

LATE = os.path.join(os.path.dirname(SRC), "conformance", "cases", "media", "fixtures", "pictures-late.mp4")
SCRIPT = """
import sys
from nanoodle import media_from_file
from nanoodle.video_trim import trim_video
sys.stdout.write(trim_video(media_from_file(sys.argv[1]).url, 0.5, None, sys.argv[2]))
"""


class PlanTest(unittest.TestCase):
    def plan(self, width, height, seconds, **more):
        *size, most, rate = trim_plan(width, height, seconds, **more)
        if "size" not in more:
            self.assertLessEqual(rate * seconds / 8 + more.get("sound", 0), 2.76e6 + 10)
        return "%dx%d at %d" % (*size, most)

    def test_a_longer_part_gets_a_smaller_picture_and_fits(self):
        self.assertEqual(self.plan(1920, 1080, 4, fps=60), "1920x1080 at 30")
        self.assertEqual(self.plan(1920, 1080, 8), "1280x720 at 30")
        self.assertEqual(self.plan(1080, 1920, 30), "360x640 at 30")
        self.assertEqual(self.plan(832, 480, 5, fps=24), "832x480 at 30")
        self.assertEqual(self.plan(1920, 1080, 90, sound=5e5), "360x202 at 30")
        self.assertEqual(self.plan(1000, 563, 60, size="keep", fps=60), "1000x564 at 60")
        self.assertEqual(self.plan(1080, 1920, 60, size=1280), "720x1280 at 60")
        self.assertEqual(self.plan(640, 360, 60, size=1280), "640x360 at 60")
        with self.assertRaisesRegex(NanoodleError, "too long to fit in 3 MB") as ctx:
            self.plan(1920, 1080, 600)
        self.assertEqual(ctx.exception.code, "media-failed")

    def test_what_is_too_large_to_send_says_which_step_helps(self):
        for kind, mime, helps in (("video", "video/mp4", "Trim video step"), ("audio", "audio/mpeg", "Trim audio step"),
                                  ("model3d", "model/gltf-binary", "Use a smaller file")):
            spec = InputSpec("Clip", "x", kind, kind, "Clip")
            with self.subTest(kind), self.assertRaisesRegex(NanoodleError, "too large to send.*" + helps):
                input_value(spec, "data:%s;base64,%s" % (mime, "A" * int(MEDIA_INLINE_MAX)), True)


class MetadataTest(unittest.TestCase):
    def test_only_metadata_counts_even_when_a_picture_or_sound_contains_the_same_letters(self):
        data = MediaRef(media("clipA.mp4")).bytes()
        video, sound = (mp4cat.first_track(data, kind) for kind in (b"vide", b"soun"))
        collision = b"lAVc x264 openh264 Lavf mvhd tkhd mdhd arbitrary bytes"
        picture = (1 + len(collision)).to_bytes(4, "big") + b"\x65" + collision

        def clip(frame=picture, audio=b"\x01" + collision):
            return mp4cat.write([(track, 0, [[0, len(packet), 512, 0, True]], [packet])
                                 for track, packet in ((video, frame), (sound, audio))], tables_first=True)

        # The fixture includes all three kinds of encoder marks. Test each in isolation.
        with self.assertRaisesRegex(AssertionError, "compressor name"):
            assert_unmarked_mp4(self, clip())
        video.entry = video.entry[:66] + bytes(32) + video.entry[98:]
        clean = clip()
        assert_unmarked_mp4(self, clean)
        with self.assertRaisesRegex(AssertionError, "SEI"):
            assert_unmarked_mp4(self, clip(frame=picture + mp4cat.packets_of(data, video.samples)[0]))
        for tagged in (mp4cat.packets_of(data, sound.samples)[0], b"\xdc\x00Lavc61.3.100\x00", b"\xcc\x00Lavc\x00"):
            with self.assertRaisesRegex(AssertionError, "AAC encoder"):
                assert_unmarked_mp4(self, clip(audio=tagged))
        assert_unmarked_mp4(self, clip(audio=b"\xc0\x00" + collision))  # empty fill before the data
        assert_unmarked_mp4(self, clip(audio=b"\xca\x00Lavc"))  # the tag crosses the five-byte fill boundary
        with self.assertRaisesRegex(AssertionError, "encoder tag"):
            assert_unmarked_mp4(self, clean + b"\x00\x00\x00\x0cudtaLavf")
        for kind in (b"mvhd", b"tkhd", b"mdhd"):
            dated = bytearray(clean)
            dated[clean.index(kind) + 15] = 1  # last byte of the modification time, before the media
            with self.subTest(kind), self.assertRaisesRegex(AssertionError, "dates"):
                assert_unmarked_mp4(self, dated)


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg and ffprobe are not on PATH")
class TrimTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def make(self, name, *args):
        path = os.path.join(self.folder, name)
        subprocess.run(["ffmpeg", "-v", "error", *args, path], check=True, timeout=60)
        return path

    def refused(self, message, url, *part, **options):
        with self.assertRaisesRegex(NanoodleError, message) as ctx:
            trim_video(url, *part, **options)
        return ctx.exception.code

    def test_separate_processes_make_the_same_file_with_no_date_and_no_name_of_a_program_in_it(self):
        # PCM sound in a MOV, so that both the pictures and the sound are encoded.
        clip = self.make("clip.mov", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=2,noise=alls=12:allf=t",
                         "-f", "lavfi", "-i", "sine=440:d=2", "-c:v", "mpeg4", "-q:v", "4", "-c:a", "pcm_s16le")
        for size in ("send", "320"):
            files = [MediaRef(subprocess.run(
                [sys.executable, "-c", SCRIPT, clip, size], env={**os.environ, "PYTHONPATH": SRC}, check=True,
                capture_output=True, timeout=120).stdout.decode()).bytes() for _ in range(3)]
            self.assertEqual(len({hashlib.sha256(file).digest() for file in files}), 1, "size " + size)
            assert_unmarked_mp4(self, files[0])

    def test_sound_that_cannot_be_decoded_fails_the_step(self):
        path = self.make("clip.mp4", "-f", "lavfi", "-i", "color=red:s=32x32:r=5:d=1", "-f", "lavfi", "-i", "sine=440:d=1",
                         "-c:v", "mpeg4", "-c:a", "alac")
        with open(path, "rb") as f:
            strange = f.read().replace(b"alac", b"zzzz")
        with open(path, "wb") as f:
            f.write(strange)
        self.assertEqual(self.refused("read this video’s sound", media_from_file(path).url, .4), "media-failed")

    def test_a_part_without_a_picture_says_so(self):
        late = media_from_file(LATE).url
        for part in ((None, .3), (1, .0005)):
            self.assertEqual(self.refused("no picture in this part", late, *part), "media-failed")

    def test_a_run_that_was_stopped_ends_the_step(self):
        def stop():
            raise NanoodleError("stop", code="cancelled")
        self.assertEqual(self.refused("stop", media("clipA.mp4"), .1, cancel_check=stop), "cancelled")


if __name__ == "__main__":
    unittest.main()
