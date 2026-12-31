"""How long a file plays by its own bytes, where the kit cannot show it: files that were made to cost time or memory. Twin
of nanoodle-js tests/sound-length.test.mjs."""

import struct
import time
import unittest

from nanoodle.sound_length import stated_seconds


def box(kind, *parts):
    return struct.pack(">I4s", 8 + sum(map(len, parts)), kind) + b"".join(parts)


def numbers(*values):
    return struct.pack(">%dI" % len(values), *values)


def track(kind, times, edit=None, delay=None):
    """A track with these [count, ticks] pairs, at 1000 ticks a second. ``edit``: (length, start) in the same ticks."""
    edits = [box(b"edts", box(b"elst", numbers(0, 1, *edit, 0x10000)))] if edit else []
    durations = box(b"stts", numbers(0, len(times), *(n for pair in times for n in pair)))
    offsets = b"" if delay is None else box(b"ctts", numbers(0, 1, sum(count for count, _ in times), delay))
    return box(b"trak", *edits, box(
        b"mdia", box(b"mdhd", numbers(0, 0, 0, 1000, 0, 0)), box(b"hdlr", bytes(8), kind, bytes(12)),
        box(b"minf", box(b"stbl", durations, offsets))))


def film(*tracks):
    return box(b"ftyp", b"M4A ", bytes(4)) + box(b"moov", box(b"mvhd", numbers(0, 0, 0, 1000), bytes(80)), *tracks)


def aac(count, blocks=1):
    """Frames of 7 bytes: AAC with 48,000 samples a second, ``blocks`` in each frame."""
    return bytes((0xff, 0xf1, 0x4c, 0x40, 0, 0xff, 0xfc | blocks - 1)) * count


OGG = b"OggS\0\2" + bytes(20) + b"\1\x13OpusHead\1\1"


class SoundLengthTest(unittest.TestCase):
    def test_an_mp4_plays_as_long_as_its_longest_track_and_its_sound_as_long_as_its_edit_list_says(self):
        data = film(track(b"vide", [(40, 100)]), track(b"soun", [(2, 1000), (1, 500)], (2300, 50)),
                    track(b"soun", [(9, 1000)]))
        self.assertEqual(stated_seconds(data), 9)
        self.assertEqual(stated_seconds(data, only_sound=True), 2.3)
        self.assertIsNone(stated_seconds(film(track(b"vide", [(40, 100)])), only_sound=True))
        self.assertIsNone(stated_seconds(film(track(b"soun", []))))
        self.assertIsNone(stated_seconds(film()))
        for length in range(len(data)):
            self.assertIn(stated_seconds(data[:length]), (None, 4, 9))

    def test_a_video_edit_already_accounts_for_the_delay_before_the_first_picture(self):
        times = [(91, 100)]
        self.assertEqual(stated_seconds(film(track(b"vide", times, (9100, 200), delay=200))), 9.1)
        self.assertEqual(stated_seconds(film(track(b"vide", times, (7000, 200), delay=200))), 7)
        self.assertEqual(stated_seconds(film(track(b"vide", times, (9100, 200)))), 8.9)
        self.assertEqual(stated_seconds(film(track(b"soun", times, (9100, 200), delay=200)), only_sound=True), 8.9)

    def test_the_frames_of_a_bare_aac_are_counted_and_anything_between_them_is_no_guess(self):
        self.assertEqual(stated_seconds(aac(375)), 8)
        self.assertEqual(stated_seconds(aac(375, 2)), 16)
        self.assertEqual(stated_seconds(aac(375)[:-3]), 374 * 1024 / 48000)
        self.assertIsNone(stated_seconds(aac(10) + bytes(20) + aac(10)))
        self.assertIsNone(stated_seconds(b"\xff\xf1\x4c\x40" + bytes(96)))      # a frame without a length

    def test_what_a_wav_says_about_its_size(self):
        head = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 0, b"WAVE", b"fmt ", 16, 1, 1, 1000, 2000, 2, 16, b"data", 0)
        self.assertEqual(stated_seconds(head + bytes(3000)), 1.5)       # it was streamed

    def test_a_file_that_was_made_to_cost_time_or_memory_costs_neither(self):
        size = 10_000_000
        one = film(track(b"soun", [(1, 1000)]))
        for name, data, expected in (
                ("300 tracks that claim a million samples each", film(*[track(b"soun", [(1000000, 5)])] * 300), 5000),
                ("more times than there are", film(track(b"soun", [(0xffffffff, 1)])), 4294967.295),
                ("millions of empty chunks", b"RIFF\0\0\0\0WAVE" + bytes(size), None),
                ("millions of empty boxes", one + box(b"free") * (size // 8), 1),
                ("an OGG without an end", OGG + bytes(size), None),
                ("an OGG full of false ends", OGG + b"O" * size, None),
                ("an MP3 of the smallest frames", (b"\xff\xf3\x14\xc0" + bytes(20)) * (size // 24), size // 24 * 0.024),
                ("a bare AAC of the smallest frames", aac(size // 7), size // 7 * 1024 / 48000)):
            with self.subTest(name):
                before = time.process_time()
                found = stated_seconds(data)
                spent = time.process_time() - before
                self.assertTrue(found is None if expected is None else abs(found - expected) < 1, found)
                self.assertLess(spent, 10)     # about one here, and minutes or all the memory with a list of the parts


if __name__ == "__main__":
    unittest.main()
