"""Sound files read and joined by their bytes, and the room that sounds share in a request. The numbers of the sharing are
the editor's. Twin of nanoodle-js tests/sound-files.test.mjs."""

import struct
import unittest

from nanoodle import wav
from nanoodle.fitted_sound import Sound, share_room
from nanoodle.sound_files import join_sounds, mp3_frames
from nanoodle.sound_length import stated_seconds


def mp3(count, tag=None):
    """Silent frames: MPEG 1, 44.1 kHz, 128 kbit/s, mono, 417 bytes each. ``tag`` goes into a first frame that describes
    the file."""
    def frame(fill=b""):
        return (b"\xff\xfb\x90\xc0".ljust(21, b"\0") + fill).ljust(417, b"\0")
    return (frame(tag) if tag else b"") + frame() * count


def silence(seconds, rate=8000):
    size = int(seconds * rate) * 2
    return wav.header(size, rate, 1) + bytes(size)


def ogg(packet, samples):
    """One packet in the first page. The last page counts ``samples``."""
    def page(count, data):
        return struct.pack("<4sHq12xBB", b"OggS", 0, count, 1, len(data)) + data
    return page(0, packet) + page(samples, b"\1\2\3")


OPUS = ogg(b"OpusHead\1\1\x38\1\x80\xbb\0\0\0\0\0", 96312)
VORBIS = ogg(b"\1vorbis\0\0\0\0\1\x44\xac\0\0" + bytes(15), 88200)
FLAC = b"fLaC\0\0\0\x22\x10\0\x10\0\0\0\0\0\0\0\x0a\xc4\x40\xf0\0\1\x58\x88" + bytes(16)
# What an encoder wrote about itself: 576 samples in front and 1000 behind.
ENCODER = b"Info\0\0\0\0LAME3.100" + bytes(12) + b"\x24\x03\xe8"
FRAME = 1152 / 44100


class SoundFilesTest(unittest.TestCase):
    def test_the_bytes_of_a_file_say_how_long_it_plays(self):
        self.assertEqual(stated_seconds(silence(1.5)), 1.5)
        self.assertAlmostEqual(stated_seconds(mp3(100)), 100 * FRAME)
        # Without what the encoder added.
        self.assertAlmostEqual(stated_seconds(mp3(100, ENCODER)), 100 * FRAME - 1576 / 44100)
        for data in (OPUS, VORBIS, FLAC):
            self.assertEqual(stated_seconds(data), 2, data[:40])
        self.assertIsNone(stated_seconds(b"no sound at all, only words"))

    def test_a_file_that_is_cut_off_anywhere_is_no_reason_to_fail(self):
        for whole in (silence(0.01), mp3(3, ENCODER), OPUS, VORBIS, FLAC):
            for length in range(min(len(whole), 1400)):
                seconds = stated_seconds(whole[:length])
                self.assertTrue(seconds is None or seconds >= 0, "%d bytes gave %s" % (length, seconds))

    def test_mp3s_of_one_kind_become_one_with_all_their_frames_and_a_first_one_that_describes_it(self):
        parts = mp3(30, ENCODER), mp3(20), mp3(50, b"Xing\0\0\0\0")
        data, mime = join_sounds([(part, "audio/mpeg") for part in parts], {})
        self.assertEqual(mime, "audio/mpeg")
        self.assertEqual(len(mp3_frames(data)[1]), 100)
        self.assertAlmostEqual(stated_seconds(data), 100 * FRAME)
        self.assertEqual(struct.unpack_from(">4sIII", data, 21), (b"Info", 7, 100, len(data)))
        places = data[37:137]
        self.assertEqual(sorted(places), list(places))
        self.assertLess(abs(places[50] - 128), 3)

    def test_wavs_with_the_same_format_become_one_and_others_are_put_together_as_far_as_anything_can_read_them(self):
        data, mime = join_sounds([(silence(0.5), "audio/wav"), (silence(0.25), "audio/wav")], {})
        self.assertEqual((mime, stated_seconds(data)), ("audio/wav", 0.75))
        self.assertEqual(join_sounds([(b"one", "audio/x-raw"), (b"two", "audio/x-raw")], {}), (b"onetwo", "audio/x-raw"))

    def test_sounds_share_the_room_as_in_the_editor(self):
        def sound(seconds, rate, channels):
            return Sound("audio", seconds, rate, channels, round(seconds * rate * channels * 2 * 4 / 3) + 100)
        for sounds, pictures, rates in (
                ([sound(10, 48000, 2)], [], [0]),
                ([sound(30, 48000, 2)], [], [44100]),
                ([sound(30, 48000, 2), sound(30, 48000, 2)], [], [24000, 24000]),
                ([sound(3, 48000, 2), sound(60, 48000, 2)], [], [0, 16000]),
                ([sound(20, 48000, 2)], [3000000], [24000]),
                ([sound(104, 48000, 1), Sound("audio", 200, 48000, 2, 9e6)], [], [16000, 0])):
            self.assertEqual(share_room(sounds, 4482662, pictures), rates)
