"""Metadata checks for videos that the executor encodes and writes with mp4cat."""

from nanoodle import mp4cat


def assert_unmarked_mp4(test, data):
    # Compressed pictures and sound can contain the same bytes as a box name or an encoder tag.
    headers = {b"moov": b"mvhd", b"trak": b"tkhd", b"mdia": b"mdhd"}

    def check_boxes(start, end, required=None):
        found = 0
        for kind, _, body, limit in mp4cat.walk(data, start, end):
            if kind in headers:
                check_boxes(body, limit, headers[kind])
            elif kind == required:
                found += 1
                test.assertIn(data[body], (0, 1))
                # Creation and modification times are 32 bits in version 0, 64 bits in version 1.
                size = 16 if data[body] else 8
                test.assertLessEqual(body + 4 + size, limit)
                test.assertEqual(data[body + 4:body + 4 + size], bytes(size), "%s dates" % kind)
            elif kind in (b"udta", b"meta", b"hdlr"):
                test.assertNotRegex(data[body:limit], rb"(?i)x264|openh264|Lavc|Lavf", "encoder tag")
        if required:
            test.assertEqual(found, 1, "expected one %s" % required)

    check_boxes(0, len(data))
    video = mp4cat.first_track(data, b"vide")
    test.assertIsNotNone(video)
    test.assertEqual(video.entry[20:24], b"avc1")
    test.assertEqual(video.entry[66:98], bytes(32), "avc1 compressor name")
    _, codec = video.settings()
    test.assertEqual(codec[4:8], b"avcC")
    width = (codec[12] & 3) + 1  # bytes in each H.264 unit's length prefix
    for packet in mp4cat.packets_of(data, video.samples):
        test.assertTrue(packet, "empty H.264 packet")
        at = 0
        while at < len(packet):
            test.assertLess(at + width, len(packet))
            size = int.from_bytes(packet[at:at + width], "big")
            at += width
            test.assertGreater(size, 0)
            test.assertLessEqual(at + size, len(packet))
            test.assertNotEqual(packet[at] & 31, 6, "H.264 SEI message")
            at += size

    # FFmpeg can put its version in a leading AAC fill element. The tag needs
    # at least six bytes of fill including padding. A count of 15 adds a length byte.
    sound = mp4cat.first_track(data, b"soun")
    if sound:
        for packet in mp4cat.packets_of(data, sound.samples):
            count = (packet[0] >> 1) & 15
            if packet[0] >> 5 == 6 and count >= 6:
                start = 3 if count == 15 else 2
                test.assertNotEqual(packet[start:start + 4].lower(), b"lavc", "AAC encoder tag")
