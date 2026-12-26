"""Read and write MP4 files, and join matching clips by copying their compressed pictures and sound.

For a join nothing is decoded, so nothing is lost and no other program is needed. That
is only right for clips made the same way; ``join`` answers None whenever there is
any doubt, and ffmpeg encodes them anew instead.

The edit list says where a track starts playing: a picture track with B-frames
and an AAC track both begin a little late. It is read and written again.
"""

import struct
from itertools import accumulate, groupby

_IDENTITY = (65536, 0, 0, 0, 65536, 0, 0, 0, 1 << 30)
_MAX_SAMPLES = 1_000_000
_MOVIE_SCALE = 1000


class _Doubt(Exception):
    """This file holds something a plain copy may get wrong."""


_UNREADABLE = _Doubt, struct.error, IndexError, ZeroDivisionError, OverflowError


# ---- reading ---------------------------------------------------------------------

def _boxes(data, start, end):
    """{kind: [(start, body, end), ...]} of the boxes in a range."""
    found, at = {}, start
    while at + 8 <= end:
        size, kind = struct.unpack_from(">I4s", data, at)
        body = at + 8
        if size == 1:
            size, = struct.unpack_from(">Q", data, body)
            body += 8
        elif size == 0:
            size = end - at
        if size < body - at or at + size > end:
            break
        found.setdefault(kind, []).append((at, body, at + size))
        at += size
    return found


def _inside(data, boxes, *path):
    """The boxes within the first box of every kind on ``path``."""
    for kind in path:
        _start, body, end = _only(boxes, kind)
        boxes = _boxes(data, body, end)
    return boxes


def _only(boxes, kind):
    if len(boxes.get(kind, ())) != 1:
        raise _Doubt("no single %s box" % kind.decode("latin-1"))
    return boxes[kind][0]


def _table(data, boxes, kind, row, skip=0):
    """The rows of a table box: a count, then that many ``row`` structs."""
    _start, body, end = _only(boxes, kind)
    count, = struct.unpack_from(">I", data, body + 4 + skip)
    size = struct.calcsize(">" + row)
    first = body + 8 + skip
    if count > _MAX_SAMPLES or first + count * size > end:
        raise _Doubt("the %s table is cut short" % kind.decode("latin-1"))
    return list(struct.iter_unpack(">" + row, data[first:first + count * size]))


def _spread(runs, count):
    """Run lengths as one value per sample."""
    values = [value for repeat, value in runs for _ in range(min(repeat, count))]
    if len(values) != count:
        raise _Doubt("a sample table has another length")
    return values


def _named(raw, kind):
    """The bytes of a box somewhere inside ``raw``. Sample entries nest boxes at odd places."""
    at = raw.find(kind)
    while at >= 4:
        size, = struct.unpack_from(">I", raw, at - 4)
        if 8 <= size <= len(raw) - at + 4:
            return raw[at - 4:at - 4 + size]
        at = raw.find(kind, at + 1)
    return None


def _aac_setup(entry):
    """The decoder's part of an esds box. The rest holds each clip's own bit rate."""
    esds = _named(entry, b"esds")
    if esds is None:
        raise _Doubt("unknown sound codec")
    at = 12
    for tag, fields in ((3, 3), (4, 13), (5, 0)):   # stream, decoder, decoder setup: each inside the last
        if esds[at] != tag:
            raise _Doubt("an unusual esds box")
        size, at = 0, at + 1
        while True:     # seven bits of the size at a time
            size, more, at = size << 7 | esds[at] & 127, esds[at] & 128, at + 1
            if not more:
                break
        if tag != 5:
            at += fields
    return esds[at:at + size]


def _read_edit(data, track, movie, scale):
    """(first tick, end tick) that plays; (0, None) without an edit list."""
    if b"edts" not in track:
        return 0, None
    _start, body, _end = _only(_inside(data, track, b"edts"), b"elst")
    version, count = data[body], struct.unpack_from(">I", data, body + 4)[0]
    if version > 1 or count != 1:
        raise _Doubt("several edits")
    duration, first, rate = struct.unpack_from(">Qqi" if version else ">Iii", data, body + 8)
    if first < 0 or rate != 65536:
        raise _Doubt("a pause or another speed")
    _start, body, _end = _only(movie, b"mvhd")
    movie_scale, = struct.unpack_from(">I", data, body + (20 if data[body] == 1 else 12))
    # A length of 0 is how a file written in one go says "to the end".
    return first, first + duration * scale / movie_scale if duration else None


def _inside_track(data, box):
    """(the boxes of a track, those of its media, its kind)."""
    _start, body, end = box
    track = _boxes(data, body, end)
    media = _inside(data, track, b"mdia")
    return track, media, bytes(data[_only(media, b"hdlr")[1] + 8:][:4])


class _Track:
    """One track: its settings, and [offset, size, duration, shown later by, is a key frame] of every sample.

    ``start`` and ``end`` are the ticks between which it plays. When its edit list says something else than
    that, they are those of the whole track, and ``odd_edit`` is the reason why it cannot be joined.
    """

    def __init__(self, data, box, movie):
        track, media, self.kind = _inside_track(data, box)
        _start, mdhd, _end = _only(media, b"mdhd")
        self.scale, = struct.unpack_from(">I", data, mdhd + (20 if data[mdhd] == 1 else 12))
        if self.kind not in (b"vide", b"soun") or not self.scale:
            raise _Doubt("a track that is neither picture nor sound")
        table = _inside(data, media, b"minf", b"stbl")
        start, body, end = _only(table, b"stsd")
        self.entry = bytes(data[start:end])
        _start, _body, end = _only(track, b"tkhd")
        self.matrix = struct.unpack_from(">9i", data, end - 44)
        self.size = struct.unpack_from(">II", data, end - 8)
        self.odd_edit = None
        try:
            self.start, self.end = _read_edit(data, track, movie, self.scale)
        except _Doubt as doubt:
            self.start, self.end, self.odd_edit = 0, None, doubt
        self.samples = self._read_samples(data, table)

    @staticmethod
    def _read_samples(data, table):
        _start, body, _end = _only(table, b"stsz")
        size, count = struct.unpack_from(">II", data, body + 4)
        if not 0 < count <= min(_MAX_SAMPLES, len(data)):
            raise _Doubt("an empty track")
        sizes = [size] * count if size else [row[0] for row in _table(data, table, b"stsz", "I", skip=4)]
        durations = _spread(_table(data, table, b"stts", "II"), count)
        later = _spread(_table(data, table, b"ctts", "Ii"), count) if b"ctts" in table else [0] * count
        keys = {row[0] for row in _table(data, table, b"stss", "I")} if b"stss" in table else None
        chunks = _table(data, table, b"stco", "I") if b"stco" in table else _table(data, table, b"co64", "Q")
        runs = _table(data, table, b"stsc", "III")
        if any(entry != 1 for _first, _count, entry in runs):
            raise _Doubt("settings that change on the way")
        samples, run = [], 0
        for number, (offset,) in enumerate(chunks, 1):
            while run + 1 < len(runs) and runs[run + 1][0] <= number:
                run += 1
            for _ in range(runs[run][1]):
                i = len(samples)
                if i == count:
                    break
                if offset + sizes[i] > len(data):
                    raise _Doubt("the file is cut short")
                samples.append([offset, sizes[i], durations[i], later[i], keys is None or i + 1 in keys])
                offset += sizes[i]
        if len(samples) != count:
            raise _Doubt("samples without a place")
        return samples

    def check_all_shown(self):
        at = 0
        for _offset, _size, duration, later, _key in self.samples:
            if at + later < self.start or (self.end is not None and at + later >= self.end):
                raise _Doubt("hidden pictures")
            at += duration

    def settings(self):
        """What has to be the same in every clip."""
        if self.kind == b"vide":
            setups = (_named(self.entry, kind) for kind in (b"avcC", b"hvcC", b"vpcC", b"av1C"))
            codec = next(filter(None, setups), None)
            if codec is None or self.matrix != _IDENTITY:
                raise _Doubt("unknown codec, or a rotated picture")
            return self.size, codec
        sound = _named(self.entry, b"mp4a")
        if sound is None:
            raise _Doubt("unknown sound codec")
        return struct.unpack_from(">H", sound, 24), struct.unpack_from(">H", sound, 32), _aac_setup(self.entry)


def _movie(data):
    top = _boxes(data, 0, len(data))
    if b"ftyp" not in top or b"moof" in top:
        raise _Doubt("not a plain MP4")
    return _inside(data, top, b"moov")


def _read(data):
    """{kind: track} of one clip, pictures first."""
    movie = _movie(data)
    tracks = [_Track(data, box, movie) for box in movie.get(b"trak", ())]
    by_kind = {track.kind: track for track in sorted(tracks, key=lambda track: track.kind != b"vide")}
    if len(by_kind) != len(tracks) or b"vide" not in by_kind:
        raise _Doubt("other tracks than one picture and one sound")
    for track in tracks:
        if track.odd_edit:
            raise track.odd_edit
    by_kind[b"vide"].check_all_shown()
    return by_kind


def is_mp4(data):
    return data[4:8] == b"ftyp"


def is_plain_aac(entry):
    """Can the packets of this sound track go into another file as they are? QuickTime has other versions of it."""
    return _named(entry, b"esds") is not None and entry[32:34] == b"\0\0"


def first_track(data, kind):
    """The first track of a kind, b"vide" or b"soun". None when there is none, or it holds something unknown."""
    try:
        movie = _movie(data)
        box = next((box for box in movie.get(b"trak", ()) if _inside_track(data, box)[2] == kind), None)
        return box and _Track(data, box, movie)
    except _UNREADABLE:
        return None


def seconds_of(data):
    """How long the pictures and the sound of an MP4 play, None when it does not say. Its edit list leaves out what an
    encoder put in front of the sound."""
    def played(track):
        ticks = _length(track.samples)
        return ((ticks if track.end is None else min(ticks, track.end)) - track.start) / track.scale
    tracks = [track for track in (first_track(data, b"vide"), first_track(data, b"soun")) if track]
    return max(map(played, tracks), default=None)


# ---- joining ---------------------------------------------------------------------

def _length(samples):
    return sum(sample[2] for sample in samples)


def _rescaled(track, scale, start):
    """A clip's samples in another clock, shown as late after decoding as those of the first clip."""
    factor = scale / track.scale
    shift = start - round(track.start * factor) if track.kind == b"vide" else 0
    return [[offset, size, round(duration * factor), round(later * factor) + shift, key]
            for offset, size, duration, later, key in track.samples]


def _follow_pictures(sounds, starts, scale, pictures, picture_scale):
    """Start each clip's sound with its pictures.

    Sound comes in packets that never end exactly where the pictures do, and an
    AAC clip begins with a silent one, so without this the delay grows with every
    clip. Packets past the end of the pictures go; sound that ends early leaves a pause.
    """
    shown = at = 0
    for i, clip in enumerate(sounds):
        if i:
            wanted = round(shown * scale / picture_scale) + starts[0] - starts[i]
            before = sounds[i - 1]
            while len(before) > 1 and at - wanted > before[-1][2] / 2:
                at -= before.pop()[2]
            if wanted - at > before[-1][2] / 2:
                before[-1][2] += wanted - at
                at = wanted
        at += _length(clip)
        shown += _length(pictures[i])


def _box(kind, *parts):
    return struct.pack(">I4s", 8 + sum(map(len, parts)), kind) + b"".join(parts)


def _full(kind, *parts, version=0, flags=0):
    return _box(kind, struct.pack(">I", version << 24 | flags), *parts)


def _rows(row, rows):
    return struct.pack(">I", len(rows)) + b"".join(struct.pack(">" + row, *values) for values in rows)


def _runs(values):
    return [(len(list(same)), value) for value, same in groupby(values)]


def _track_box(number, track, start, samples, offsets):
    """(trak box, its duration in the movie's clock)."""
    picture = track.kind == b"vide"
    ticks = _length(samples)
    begun = accumulate((sample[2] for sample in samples), initial=0)
    shown_until = max(at + sample[2] + sample[3] for at, sample in zip(begun, samples)) if start else ticks
    duration = round((shown_until - start) / track.scale * _MOVIE_SCALE)

    table = [track.entry, _full(b"stts", _rows("II", _runs(sample[2] for sample in samples)))]
    later = [sample[3] for sample in samples]
    if any(later):
        table.append(_full(b"ctts", _rows("Ii", _runs(later)), version=int(min(later) < 0)))
    keys = [(i,) for i, sample in enumerate(samples, 1) if sample[4]]
    if picture and len(keys) != len(samples):
        table.append(_full(b"stss", _rows("I", keys)))
    table += [_full(b"stsc", _rows("III", [(1, 1, 1)])),
              _full(b"stsz", struct.pack(">I", 0), _rows("I", [(sample[1],) for sample in samples])),
              _full(b"stco", _rows("I", [(offset,) for offset in offsets]))]
    media = _box(
        b"mdia",
        _full(b"mdhd", struct.pack(">IIII", 0, 0, track.scale, ticks), b"\x55\xc4\0\0"),
        _full(b"hdlr", bytes(4), track.kind, bytes(12), b"VideoHandler\0" if picture else b"SoundHandler\0"),
        _box(b"minf", _full(b"vmhd", bytes(8), flags=1) if picture else _full(b"smhd", bytes(4)),
             _box(b"dinf", _full(b"dref", struct.pack(">I", 1), _full(b"url ", flags=1))),
             _box(b"stbl", *table)))
    header = _full(b"tkhd", struct.pack(">5I8xHHHH", 0, 0, number, 0, duration, 0, 0, 0 if picture else 0x0100, 0),
                   struct.pack(">9i", *_IDENTITY), struct.pack(">II", *track.size), flags=7)
    edit = [_box(b"edts", _full(b"elst", _rows("IiI", [(duration, start, 65536)])))] if start else []
    return _box(b"trak", header, *edit, media), duration


def join(clips):
    """The clips after each other as one MP4, or None when ffmpeg has to make it."""
    try:
        return _join([bytes(clip) for clip in clips])
    except _UNREADABLE:
        return None


def _join(clips):
    parsed = [_read(clip) for clip in clips]
    first = parsed[0]
    wanted = {kind: track.settings() for kind, track in first.items()}
    if any({kind: track.settings() for kind, track in clip.items()} != wanted for clip in parsed[1:]):
        return None
    merged, starts = {}, {}
    for kind, track in first.items():
        starts[kind] = [round(clip[kind].start * track.scale / clip[kind].scale) for clip in parsed]
        merged[kind] = [_rescaled(clip[kind], track.scale, starts[kind][0]) for clip in parsed]
    if b"soun" in merged:
        _follow_pictures(merged[b"soun"], starts[b"soun"], first[b"soun"].scale, merged[b"vide"], first[b"vide"].scale)

    return write([(track, starts[kind][0], [sample for clip in merged[kind] for sample in clip],
                   [packet for data, samples in zip(clips, merged[kind]) for packet in packets_of(data, samples)])
                  for kind, track in first.items()])


def packets_of(data, samples):
    return [data[offset:offset + size] for offset, size, *_rest in samples]


def write(tracks, tables_first=False):
    """An MP4 of (track, the tick where it starts to play, its samples, their bytes), without a date in it.
    ``tables_first``: a player can start before it has the whole file."""
    def tables(at):
        boxes, longest = [], 0
        for number, (track, start, samples, packets) in enumerate(tracks, 1):
            *offsets, at = accumulate(map(len, packets), initial=at)
            box, duration = _track_box(number, track, start, samples, offsets)
            boxes.append(box)
            longest = max(longest, duration)
        return _box(
            b"moov",
            _full(b"mvhd", struct.pack(">5IH10x", 0, 0, _MOVIE_SCALE, longest, 65536, 0x0100),
                  struct.pack(">9i", *_IDENTITY), bytes(24), struct.pack(">I", len(tracks) + 1)),
            *boxes)

    file_type = _box(b"ftyp", b"isom", struct.pack(">I", 512), b"isomiso2avc1mp41")
    media = [packet for *_rest, packets in tracks for packet in packets]
    head = struct.pack(">I4s", 8 + sum(map(len, media)), b"mdat")
    at = len(file_type) + len(head)
    if tables_first:
        return b"".join((file_type, tables(at + len(tables(0))), head, *media))
    return b"".join((file_type, head, *media, tables(at)))
