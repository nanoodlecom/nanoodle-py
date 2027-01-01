"""Apply a Motion director reply to its one in-memory file (docs/SPEC-motion-diff.md).

The input is a normalized plan with at most 93 short lines. Every match is against
that same original, and one failed hunk invalidates the entire edit. No file access
or model-assisted repairs. The caller checks the resulting JSON as a motion plan.
"""

import re
from collections import Counter
from difflib import SequenceMatcher
from itertools import groupby

from .errors import NanoodleError
from .prompt_caps import _to_units, utf16_len
from .unset import _JS_SPACE, js_trim

_FENCE = "```"
_GIT = "diff --git a/motion.json b/motion.json"
_INDEX = re.compile(r"index [0-9a-f]+\.\.[0-9a-f]+(?: [0-7]+)?", re.I | re.ASCII)
_RANGE = re.compile(r"@@(?: -([0-9]{1,32})(?:,([0-9]{1,32}))? \+([0-9]{1,32})(?:,([0-9]{1,32}))?)? @@")
_END = r"\ No newline at end of file"
_THINKING = re.compile(r">[%s]*Reasoning" % re.escape(_JS_SPACE))
_DOTS = {"..", "...", "....", "…"}
_WORD = re.compile("[A-Za-z_][A-Za-z_0-9]*")
_USE = re.compile(r"""(["'`]?)([A-Za-z_][A-Za-z_0-9]*)\1(?:[ \t]*(:)(?!:))?""")
_SPACES = str.maketrans("", "", _JS_SPACE)
_BLANKS = " \t\r\n\v\f"  # the ones that Patchling takes for blank in a diff


def _refuse(message="Motion director could not apply this edit. Try a smaller change."):
    raise NanoodleError(message, code="empty-result")


def _lines(text):
    mixed = "\r" in text and re.search(r"(?:^|[\n\r\u2028\u2029])(?:diff --git |--- |@@|\*\*\* Begin Patch)[^\r\n]*\n", text)
    return text.split("\n") if mixed else re.split(r"\r\n?|\n", text)


def _without_thinking(text):
    # Separate searches keep a long sequence of unfinished markers linear.
    parts, at = [], 0
    while match := _THINKING.search(text, at):
        stop = text.find("Reasoned", match.end())
        if stop < 0:
            break
        end = text.find("seconds", stop + len("Reasoned"))
        if end < 0:
            break
        parts.append(text[at:match.start()])
        at = end + len("seconds")
    return js_trim("".join(parts) + text[at:])


def _opens(line):
    text = js_trim(line)
    return text.startswith(_FENCE) and js_trim(text[3:]) == "diff"


def _extract(answer):
    """The diff, and whether the answer itself closes the last fence. An open one may have been cut off."""
    if not isinstance(answer, str) or len(answer) > 16384 or utf16_len(answer) > 16384:
        _refuse("Motion director needs a text reply of at most 16,384 characters. Try a smaller change.")
    fenced = _FENCE in answer
    if answer.lstrip(_JS_SPACE).startswith(("--- ", "diff --git ")) and not fenced:
        answer = _FENCE + "diff\n" + js_trim(answer) + "\n" + _FENCE
    parts, indent = [], None
    for line in _lines(_without_thinking(js_trim(answer))):
        if indent is None:
            if _opens(line):
                indent = line[:line.index(_FENCE)]
                parts.append([])
        elif line.rstrip(_JS_SPACE) in (_FENCE, indent + _FENCE):
            indent = None
        else:
            parts[-1].append(line + "\n")
    diff = "\n".join("".join(rows) for rows in parts)
    if not js_trim(diff):
        _refuse("Motion director returned no diff. Ask for a specific change.")
    return diff, fenced and indent is None


def _check_file(diff):
    # Validate the whole envelope, including lines after the final edit, before
    # interpreting any of the contents. Only one pair of file headers is legal.
    lines = re.split(r"\r?\n", js_trim(diff))
    i = int(lines[0] == _GIT)
    if i < len(lines) and _INDEX.fullmatch(lines[i]):
        i += 1
    if (len(lines) < i + 3 or lines[i] not in ("--- motion.json", "--- a/motion.json")
            or lines[i + 1] not in ("+++ motion.json", "+++ b/motion.json")
            or not lines[i + 2].startswith("@@")
            or any(row not in ("", _END) and not re.match(r"@@| |[+-](?![+-])", row) for row in lines[i + 2:])):
        _refuse("Motion director needs a diff for motion.json alone.")


# Hunks

class _Hunk:
    def __init__(self, hint, rows, old_end, new_end):
        self.hint = hint        # index of the line that the header names, or None
        self.rows = rows        # each with its ' ', '-' or '+'
        self.old_end = old_end  # an end mark on the last old line, and on the last new one
        self.new_end = new_end
        self.old = _side(rows, " -")
        self.new = _side(rows, " +")
        self.added = _side(rows, "+")
        self.removed = _side(rows, "-")
        self.changes = [k for k, row in enumerate(rows) if row[0] != " "]
        if not self.changes or not self.old:
            _refuse()
        self.first, self.last = self.changes[0], self.changes[-1]


def _side(rows, signs):
    return [row[1:] for row in rows if row[0] in signs]


def _context(lines):
    return [" " + line for line in lines]


def _header(header):
    """The line hint, and how many old and new lines the hunk should have. None without numbers."""
    match = _RANGE.match(header)
    if not match:
        if header.rstrip(_BLANKS) != "@@":
            _refuse()
    elif match[1]:
        old, count, new, size = map(int, match.groups("1"))
        if max(old, count, new, size) >= 2**53 or (not old and count) or (not new and size):
            _refuse()
        # Only the literal ",0" means the position after the given line.
        return max(0, old if match[2] == "0" else old - 1), (count, size)
    return None, None


def _hunk(header, body, indexed, open_end):
    hint, counts = _header(header)
    while body and not body[-1]:
        body.pop()
    rows = []
    old_end = new_end = False
    for i, row in enumerate(body):
        if row == _END:
            if not i or body[i - 1] in ("", _END):
                _refuse()
            old_end |= rows[-1][0] != "+"
            new_end |= rows[-1][0] != "-"
            continue
        row = row or " "  # an editor can strip the space of an empty context line
        if row[0] not in " +-" or (old_end and row[0] != "+") or (new_end and row[0] != "-"):
            _refuse()
        rows.append(row)
    hunk = _Hunk(hint, rows, old_end, new_end)
    if counts:
        old, new = counts[0] - len(hunk.old), counts[1] - len(hunk.new)
        cut = open_end and rows[-1][0] != " " and min(old, new) >= 0 and old != new
        if cut or (indexed and (old or new)):
            _refuse()
    return hunk


def _keeps_returns(diff):
    """A lone carriage return, or a line that is replaced by itself with another end, makes each one part of its line."""
    if re.search(r"\r(?!\n)", diff):
        return True
    for part in re.split(r"\n(?=@@)", diff):
        old, new = (set(_side(filter(None, part.split("\n")), sign)) for sign in "-+")
        if any(line + "\r" in new for line in old) or any(line + "\r" in old for line in new):
            return True
    return False


def _parse(diff, closed):
    if "\0" in diff:
        _refuse()
    lines = diff.split("\n")
    if not _keeps_returns(diff):
        lines = [line.removesuffix("\r") for line in lines]
    starts = [i for i, line in enumerate(lines) if line.startswith("@@")] + [len(lines)]
    headers = [line.removesuffix("\r") for line in lines[:starts[0]]]
    git = _GIT in headers
    if not git and any(line.endswith(_GIT) for line in headers):
        _refuse()  # spaces in front make it text outside the edit
    indexed = git and any(line.startswith("index ") and line.islower() for line in headers)
    return [_hunk(lines[a].removesuffix("\r"), lines[a + 1:b], indexed, b == len(lines) and not closed) for a, b in zip(starts, starts[1:])]


# As it stands

def _positions(lines, block, start=0):
    return [i for i in range(start, len(lines) - len(block) + 1) if lines[i:i + len(block)] == block]


def _vote(lines, old):
    """Where a hunk that fits nowhere would stand. This only constrains the order, and never places an edit."""
    cursor, gap = 0, False
    for i, line in enumerate(old):
        if line not in lines[cursor:]:
            break
        pos = lines.index(line, cursor)
        gap |= i > 0 and pos > cursor
        cursor = pos + 1
    else:
        if gap:
            _refuse()
    votes = Counter(i - j for j, line in enumerate(old) for i, source in enumerate(lines)
                    if source == line and 0 <= i - j <= len(lines) - len(old)).most_common(2)
    if not votes:
        return None
    start = votes[0][0]
    # When all lines fit, only an end mark contradicts them.
    if (len(votes) == 2 and votes[0][1] == votes[1][1]) or lines[start:start + len(old)] == old:
        _refuse()
    return start


def _check_twice(lines, rows, start, end):
    """Refuse added lines that the file already has there. `start` and `end` enclose the old lines of these rows."""
    new = _side(rows, " +")
    signs = "".join(row[0] for row in rows)
    if "+" in signs and any(i < end and i + len(new) > start and (i < start or i + len(new) > end)
                            for i in _positions(lines, new)):
        _refuse()
    if "-" not in signs:
        above, below = new[:signs.index(" ")], new[signs.rindex(" ") + 1:]
        if (above and lines[max(0, start - len(above)):start] == above) or (below and lines[end:end + len(below)] == below):
            _refuse()


def _exact(lines, hunks):
    """Match complete hunks, including those that are in the file already. None when one is missing."""
    edits, cursor, missing = [], 0, False
    for h in hunks:
        old, new = h.old, h.new
        hits, done = _positions(lines, old), []
        if h.old_end or h.new_end:
            hits = [i for i in hits if i + len(old) == len(lines)]
        if h.rows[0][0] == h.rows[-1][0] == " " and (old != new or h.old_end != h.new_end):
            done = [i for i in _positions(lines, new) if not h.new_end or i + len(new) == len(lines)]
        if h.hint is None and any(i >= cursor for i in hits + done):
            hits, done = [i for i in hits if i >= cursor], [i for i in done if i >= cursor]
        if len(hits) + len(done) > 1:
            _refuse()
        blank = 0  # context lines that the plan does not have at its end
        while (not hits and not done and not h.old_end and len(old) > 1
               and h.rows[-1 - blank][0] == " " and not old[-1].strip(_BLANKS)):
            blank += 1
            old, new = old[:-1], new[:-1]
            if lines[-len(old):] == old:
                hits = [len(lines) - len(old)]
        if hits:
            start = hits[0]
            _check_twice(lines, h.rows[:len(h.rows) - blank], start, start + len(old))
        elif done:
            start, old = done[0], new
        else:
            missing, old = True, h.old
            start = _vote(lines, old)
            if start is None:
                continue
        if start < cursor:
            _refuse()
        cursor = start + len(old)
        edits.append((start, cursor, new))
    return None if missing else _write(lines, edits)


def _write(lines, edits):
    result, cursor = [], 0
    for start, end, new in edits:
        result += lines[cursor:start] + new
        cursor = end
    return result + lines[cursor:]


# With other lines around

def _body(text):
    return text.strip(" \t").rstrip(";")


def _key(text):
    return text.translate(_SPACES).rstrip(";")


def _shape(text):
    return _WORD.sub("\0", _body(text))


def _telling(text):
    return re.search("[A-Za-z0-9]", text) is not None


def _dots(text):
    return js_trim(text) in _DOTS


def _alike(text, line, least=0.55):
    """How much of both lines matches. 0 when that cannot be as much as the least."""
    left, right = _to_units(_key(text)), _key(line)  # a canonical plan is ASCII
    if left == right:
        return 1
    short = min(len(left), len(right))
    if short < 4 or 2 * short / (len(left) + len(right)) < least:
        return 0
    return SequenceMatcher(None, left, right, autojunk=False).ratio()


def _indent(text):
    return text[:len(text) - len(text.lstrip(" \t"))]


def _sideways(rows, lines):
    """How to move an added line, so that the old rows get the indentation of their lines. None if nothing does."""
    first = next((i for i, row in enumerate(rows) if _body(row)), 0)
    old, new = _indent(rows[first]), _indent(lines[first])
    while old and new and old[-1] == new[-1]:
        old, new = old[:-1], new[:-1]

    def move(text):
        if not text:
            return text
        return new + text[len(old):] if text.startswith(old) else None

    if all(not _body(row) or (_indent(row).startswith(old) and new + _indent(row)[len(old):] == _indent(line))
           for row, line in zip(rows, lines)):
        return move
    return None


def _under_names(lines, h, cursor):
    """The one place where the old lines differ from the file only in what they call one or two things."""
    if len(h.changes) == len(h.rows):
        return None
    bodies = set(map(_body, lines))
    signs = [row[0] for row in h.rows if row[0] != "+"]
    found = []
    for start in range(cursor, len(lines) - len(h.old) + 1):
        there = lines[start:start + len(h.old)]
        names, same = {}, False
        for sign, text, line in zip(signs, h.old, there):
            if _body(text) == _body(line):
                same = same or _telling(text)
            elif sign == "-" or _body(text) in bodies or _shape(text) != _shape(line):
                break
            if any(a != b and names.setdefault(a, b) != b
                   for a, b in zip(_WORD.findall(text), _WORD.findall(line))):
                break
        else:
            move = _sideways(h.old, there)
            if same and len(names) <= 2 and move:
                found.append((start, names, move))
    if len(found) != 1:
        return None
    start, names, move = found[0]
    if h.last - h.first >= len(h.changes) and not any(
            word in names for text in h.added for word in _WORD.findall(text)):
        return None
    return _in_order(h, start), move


def _in_order(h, start):
    """The line of each row when all old lines stand one below the other. An added row has the line that it goes before."""
    at = []
    for row in h.rows:
        at.append(start)
        start += row[0] != "+"
    return at


def _confirm(keys, contexts, start, end):
    count = 0
    for text in contexts:
        if not _dots(text) and _key(text) in keys[start:end]:
            start = keys.index(_key(text), start) + 1
            count += 1
    return count


def _other_point(lines, keys, h, start, end):
    """Whether the context tells of another point of the path, and no line of it speaks for this place."""
    def depth(i):
        return len(_indent(lines[i]))

    elsewhere = False
    for k, row in enumerate(h.rows):
        text = row[1:]
        if row[0] != " " or not _telling(text) or _dots(text):
            continue
        above = k < h.first
        hits = [i for i, key in enumerate(keys) if key == _key(text)]
        reach = 2 * (h.first - k if above else k - h.last) + 3
        near = any(0 < (start - i if above else i - end + 1) <= reach for i in hits)
        if (above and len(hits) == 1 and hits[0] < start and (not near or depth(hits[0]) < depth(start))
                and any(depth(i) < depth(start) and depth(i) <= depth(hits[0]) and lines[i].strip(" ,") not in ("]", "}")
                        for i in range(hits[0] + 1, start))):
            elsewhere = True
        elif near:
            return False
    return elsewhere


def _changed_elsewhere(lines, h, start):
    """Whether more old lines fit away from there, where the removed ones are only similar. Then those have changed."""
    bodies = list(map(_body, lines))
    fits = Counter(i - j for j, text in enumerate(h.old) if _telling(text)
                   for i, body in enumerate(bodies) if body == _body(text))
    size = len(h.old)
    here = max((count for i, count in fits.items() if abs(i - start) < size), default=0)
    signs = [row[0] for row in h.rows if row[0] != "+"]
    return any(count > here and abs(i - start) >= size
               and all(sign == " " or (0 <= i + j < len(lines) and _alike(text, lines[i + j]) > 0.55)
                       for j, (sign, text) in enumerate(zip(signs, h.old)))
               for i, count in fits.items())


def _by_removed(lines, h, cursor):
    size = len(h.removed)
    if h.last - h.first >= len(h.changes):
        return None
    candidates = _positions(list(map(_body, lines)), list(map(_body, h.removed)), cursor)
    if not candidates:
        return None
    keys = list(map(_key, lines))
    above, below = _side(h.rows[:h.first], " "), _side(h.rows[h.last + 1:], " ")
    scores = [_confirm(keys, above, cursor, i) + _confirm(keys, below, i + size, len(lines)) for i in candidates]
    best = [i for i, score in zip(candidates, scores) if score == max(scores)]
    if len(best) > 1:  # the same indentation decides
        best = [i for i in best if lines[i:i + size] == h.removed]
    if len(best) != 1:
        return None
    start = best[0]
    move = _sideways(h.removed, lines[start:start + size])
    if not move or _changed_elsewhere(lines, h, start - h.first) or _other_point(lines, keys, h, start, start + size):
        return None
    at = [None] * len(h.rows)
    for k in h.changes:
        at[k] = start
        start += h.rows[k][0] == "-"
    # Context counts where it stands right beside the change.
    for k, i, step in (h.first - 1, at[h.first] - 1, -1), (h.last + 1, start, 1):
        while 0 <= k < len(h.rows) and 0 <= i < len(lines) and h.rows[k] == " " + lines[i]:
            at[k] = i
            k, i = k + step, i + step
    return at, move


def _by_context(lines, h, cursor):
    """Each added line has to go to the same place, whether the context is followed down or up."""
    contexts = sum(not _dots(text) for text in h.old)
    # At least half of the lines of a long hunk have to find a line of their own.
    if not 0 < contexts <= 2 * (len(lines) - cursor):
        return None

    def follow(step):
        at, pending, found = [None] * len(h.rows), [], 0
        last = cursor - 1 if step > 0 else len(lines)
        for k in range(len(h.rows))[::step]:
            text = h.rows[k][1:]
            if h.rows[k][0] == "+":
                pending.append(k)
            elif not _dots(text):
                places = range(last + 1, len(lines)) if step > 0 else range(last - 1, cursor - 1, -1)
                best = max(places, key=lambda i: _alike(text, lines[i], 0.91), default=None)
                if best is not None and _alike(text, lines[best], 0.91) >= 0.91:
                    at[k] = last = best
                    found += 1
                    for add in pending:
                        at[add] = last + (step < 0)
                    pending = []
        for add in pending:
            at[add] = last + (step > 0)
        return at if found and 2 * found >= contexts else None

    down, up = follow(1), follow(-1)
    if not down or not up or any(down[k] != up[k] for k in h.changes):
        return None

    # One of the lines right beside has to hold an added line in place.
    def holds(k, step):
        beside = next((i for i in range(k, len(h.rows) if step > 0 else -1, step) if h.rows[i][0] == " "), k)
        return beside != k and down[beside] is not None and down[beside] == up[beside] == down[k] - (step < 0)

    if not all(holds(k, 1) or holds(k, -1) for k in h.changes) or _changed_elsewhere(lines, h, down[h.first] - h.first):
        return None
    return down, lambda text: text


def _between(lines, h, low, high):
    """Whether the added lines are between or beside their context already, each block of several on its own."""
    bodies = list(map(_body, lines))
    blocks = [[_body(row[1:]) for row in group] for sign, group in groupby(h.rows, lambda row: row[0]) if sign == "+"]
    return all(len(block) > 1 and any(map(_telling, block))
               and any(i <= high for i in _positions(bodies, block, max(0, low - len(block)))) for block in blocks)


def _named_elsewhere(lines, h, start):
    """Whether the numbers point to lines that are nearly the same, away from the place that was found."""
    size = len(h.old)
    for i in range(max(0, h.hint - 3), min(h.hint + 3, len(lines) - size) + 1):
        pairs = list(zip(h.old, lines[i:]))
        if (abs(i - start) > size and any(_telling(text) and _shape(text) == _shape(line) for text, line in pairs)
                and all(_alike(text, line) > 0.55 for text, line in pairs)):
            return True
    return False


def _pairs(lines, h, at):
    """The line of the file for each old row, or None."""
    found = [at[k] if row[0] == "-" else None for k, row in enumerate(h.rows)]
    for step in (1, -1):
        expected, reach = None, 3
        for k in range(len(h.rows))[::step]:
            row = h.rows[k]
            if row[0] != " ":
                expected, reach = at[k] + (row[0] == "-" if step > 0 else -1), 3
                continue
            if expected is None:
                continue
            if found[k] is None:
                if at[k] is not None and abs(at[k] - expected) <= reach:
                    found[k] = at[k]
                elif _telling(row):
                    near = [i for i in range(expected, expected + step * (reach + 1), step) if 0 <= i < len(lines)]
                    best = max(near, key=lambda i: _alike(row[1:], lines[i]), default=None)
                    if best is not None and _alike(row[1:], lines[best]) > 0.55:
                        found[k] = best
            if found[k] is None:
                reach += 1
            else:
                expected, reach = found[k] + step, 3
    return found


def _uses(text):
    """Each word with how it is used. A key and a value can have the same word, but different names."""
    return [(m[2], bool(m[1]), bool(m[3])) for m in _USE.finditer(text)]


def _names(lines, h, at):
    """What the file calls the words of the added lines. The edit fails when that is not certain."""
    called, kept = {}, set()
    for row, i in zip(h.rows, _pairs(lines, h, at)):
        if row[0] == "+" or i is None:
            continue
        uses, there = _uses(row[1:]), _uses(lines[i])
        if row[0] == "-" and _body(row[1:]) == _body(lines[i]):
            kept.update(uses)
        if len(uses) != len(there):
            uses = there = [use for use in uses if use in there]
        for use, name in zip(uses, there):
            called.setdefault(use, set()).add(name[0])
    old, removed, added = (set(_WORD.findall("\n".join(side))) for side in (h.old, h.removed, h.added))
    present = set(_uses("\n".join(lines)))
    names = {}
    for use in set(_uses("\n".join(h.added))) - kept:
        word = use[0]
        if word not in old:
            continue
        found, still = called.get(use), use in present
        if not found:  # another use of the word can tell
            found = {name for other, known in called.items() if other[0] == word for name in known}
            still = any(other[0] == word for other in present)
        # A name that the edit itself removes is no new name.
        if (len(found) == 1 and found <= {word} | (removed - added)) or (not found and still):
            continue
        if len(found) != 1 or still:
            _refuse()
        names[use] = min(found)
    return names


def _renamed(text, names):
    def name(m):
        word = names.get((m[2], bool(m[1]), bool(m[3])), m[2])
        return m[0][:m.start(2) - m.start()] + word + m[0][m.end(2) - m.start():]
    return _USE.sub(name, text)


def _drifted(lines, hunks):
    """Place every hunk by what it changes, where the lines around it may be wrong."""
    edits, cursor = [], 0
    for h in hunks:
        names, move = {}, lambda text: text
        literal = h.hint is not None and lines[h.hint:h.hint + len(h.old)] == h.old
        if literal:
            at = _in_order(h, h.hint)
        else:
            around = h.rows[0][0] == h.rows[-1][0] == " " and _telling(h.old[0]) and _telling(h.old[-1])
            if around or not h.removed:
                bodies = list(map(_body, lines))
                if _positions(bodies, list(map(_body, h.new))) and not _positions(bodies, list(map(_body, h.old))):
                    _refuse()
            site = _under_names(lines, h, cursor) or (_by_removed if h.removed else _by_context)(lines, h, cursor)
            if not site:
                _refuse()
            at, move = site
            if h.hint is not None and _named_elsewhere(lines, h, at[h.first] - h.first):
                _refuse()
            names = _names(lines, h, at)
        start = end = at[h.first]
        if start < cursor:
            _refuse()
        rows = []
        for k in h.changes:
            rows += _context(lines[end:at[k]])  # what stands between the changes
            end = at[k]
            if h.rows[k][0] == "-":
                rows.append("-" + lines[end])
                end += 1
                continue
            text = move(h.rows[k][1:])
            if text is None:
                _refuse()
            rows.append("+" + _renamed(text, names))
        if not literal:
            context = [i for row, i in zip(h.rows, at) if row[0] == " " and i is not None]
            low, high = min([start] + context[:1]), max([end] + [i + 1 for i in context[-1:]])
            if not h.removed and _between(lines, h, low, high):
                _refuse()
            _check_twice(lines, _context(lines[low:start]) + rows + _context(lines[end:high]), low, high)
        edits.append((start, end, _side(rows, " +")))
        cursor = end
    return _write(lines, edits)


def apply_motion_diff(before: str, answer: str) -> str:
    """Read one model answer and apply all its edits to the original motion.json."""
    diff, closed = _extract(answer)
    _check_file(diff)
    hunks = _parse(diff, closed)
    lines = before.split("\n")
    result = _exact(lines, hunks)
    if result is None:
        if _END in re.split(r"[\r\n]", diff):
            _refuse()
        result = _drifted(lines, hunks)
    return "\n".join(result)
