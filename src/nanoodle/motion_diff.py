"""Apply a Motion director reply to its one in-memory file (docs/SPEC-motion-diff.md).

The input is a normalized plan with at most 93 short lines. Every match is against
that same original, and one failed hunk invalidates the entire edit. No file access
or model-assisted repairs. The caller checks the resulting JSON as a motion plan.
"""

import re
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher

from .errors import NanoodleError
from .prompt_caps import _to_units, utf16_len
from .unset import _JS_SPACE, js_trim

_FENCE = "```"
_GIT = "diff --git a/motion.json b/motion.json"
_INDEX = re.compile(r"index [0-9a-f]+\.\.[0-9a-f]+(?: [0-7]+)?", re.I | re.ASCII)
_RANGE = re.compile(r"@@ -([0-9]{1,32})(?:,([0-9]{1,32}))? \+([0-9]{1,32})(?:,([0-9]{1,32}))? @@")
_END = r"\ No newline at end of file"
_THINKING = re.compile(r">[%s]*Reasoning" % re.escape(_JS_SPACE))
_DOTS = {"..", "...", "....", "…"}
_WORD = re.compile("[A-Za-z_][A-Za-z_0-9]*")
_SPACES = str.maketrans("", "", _JS_SPACE)


def _refuse(message="Motion director could not apply this edit. Try a smaller change."):
    raise NanoodleError(message, code="empty-result")


def _mixed(text):
    return "\r" in text and re.search(r"(?:^|[\n\r\u2028\u2029])(?:diff --git |--- |@@)[^\r\n]*\n", text) is not None


def _lines(text):
    return text.split("\n") if _mixed(text) else re.split(r"\r\n?|\n", text)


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
    if not isinstance(answer, str) or len(answer) > 16384 or utf16_len(answer) > 16384:
        _refuse("Motion director needs a text reply of at most 16,384 characters. Try a smaller change.")
    if answer.lstrip(_JS_SPACE).startswith(("--- ", "diff --git ")) and _FENCE not in answer:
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
    return diff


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


@dataclass
class _Hunk:
    hint: int
    rows: list[str]      # keep the initial ' ', '-' or '+' on each operation
    old_end: bool
    new_end: bool
    raw: list[str]       # a hunk may have its own line endings


def _side(rows, signs):
    return [row[1:] for row in rows if row[0] in signs]


def _header(header):
    if header == "@@":
        return 0, None
    match = _RANGE.match(header)
    if not match:
        _refuse()
    old, count, new, size = map(int, match.groups("1"))
    if max(old, count, new, size) >= 2**53 or (not old and count) or (not new and size):
        _refuse()
    # Only the literal ",0" means the position after the given line.
    hint = max(0, old if match[2] == "0" else old - 1)
    return hint, (count, size)


def _hunk(raw, indexed):
    hint, counts = _header(raw[0])
    rows = []
    old_end = new_end = False
    for i, row in enumerate(raw[1:], 1):
        if row == _END:
            if i == 1 or raw[i - 1] == _END:
                _refuse()
            old_end |= rows[-1][0] != "+"
            new_end |= rows[-1][0] != "-"
        elif (not row or row[0] not in " +-" or (old_end and row[0] != "+") or (new_end and row[0] != "-")):
            _refuse()
        else:
            rows.append(row)
    if not any(row[0] != " " for row in rows) or not any(row[0] != "+" for row in rows):
        _refuse()
    if indexed and counts and counts != (len(_side(rows, " -")), len(_side(rows, " +"))):
        _refuse()
    return _Hunk(hint, rows, old_end, new_end, raw)


def _file_section(diff):
    _check_file(diff)
    if "\0" in diff:
        _refuse()
    lines = _lines(diff)
    if js_trim(diff)[:6].lower() == "index " and any(map(_opens, lines)):
        return None  # an embedded fence under a leading index hides the headers
    # Once an unrecognized preamble is gone, a CR in the remaining file
    # section can be a line ending again. Read that section independently.
    for i, line in enumerate(lines):
        if line.startswith(("diff --git ", "--- ")):
            return "\n".join(lines[i:]).removesuffix("\n")
    return None


def _parse(section):
    lines = _lines(section)
    if lines[-1] == "":
        lines.pop()
    git = lines[0].startswith("diff --git ")
    first = next((i for i, line in enumerate(lines) if line.startswith("@@")), 0)
    if first < 2:
        _refuse()
    if git and any(line.endswith("\r") for line in lines[first - 2:first]):
        _refuse()
    indexed = git and first == 4 and lines[1].islower()
    starts = [i for i in range(first, len(lines)) if lines[i].startswith("@@")] + [len(lines)]
    return [_hunk(lines[a:b], indexed) for a, b in zip(starts, starts[1:])]


def _positions(lines, old, cursor=0, at_end=False):
    last = len(lines) - len(old)
    first = max(cursor, last) if at_end else cursor
    return [i for i in range(first, last + 1) if lines[i:i + len(old)] == old]


def _estimate(lines, old):
    """A loose match can veto a later retry, never authorize a replacement."""
    cursor = 0
    gap = False
    for i, line in enumerate(old):
        try:
            pos = lines.index(line, cursor)
        except ValueError:
            break
        if i and pos != cursor:
            gap = True
        cursor = pos + 1
    else:
        if gap:
            _refuse()

    votes = Counter(i - j for j, line in enumerate(old) for i, source in enumerate(lines)
                    if source == line and 0 <= i - j <= len(lines) - len(old))
    best = votes.most_common(2)
    if not best or (len(best) == 2 and best[0][1] == best[1][1]):
        return None
    start = best[0][0]
    if lines[start:start + len(old)] == old:
        _refuse()  # the line text fits but the end marker contradicts it
    return start


def _exact(lines, hunks, *, retry_end=False):
    """First match complete hunks, including edits already in the file.
    For an end-marker retry, use only literal old lines and the nearest hint.
    """
    result, cursor, missing = [], 0, False
    for h in hunks:
        old, new = _side(h.rows, " -"), _side(h.rows, " +")
        if retry_end:
            hits = _positions(lines, old, cursor)
            if not hits:
                return None
            start = min(hits, key=lambda i: abs(i - h.hint))
        else:
            hits = _positions(lines, old, at_end=h.old_end or h.new_end)
            post = []
            if h.rows[0][0] == h.rows[-1][0] == " " and (old != new or h.old_end != h.new_end):
                post = _positions(lines, new, at_end=h.new_end)
            if len(hits) + len(post) > 1:
                _refuse()
            if post:
                start, old = post[0], new
            elif hits:
                start = hits[0]
            else:
                missing = True
                start = _estimate(lines, old)
                if start is None:
                    continue
        if start < cursor:
            _refuse()
        result.extend(lines[cursor:start])
        result.extend(new)
        cursor = start + len(old)
    if missing:
        return None
    # A new last line gets a newline unless marked. An untouched final line
    # (including context at EOF) keeps the plan's original lack of one.
    if cursor == len(lines) and hunks[-1].rows[-1][0] != " " and not hunks[-1].new_end:
        result.append("")
    return result + lines[cursor:]


def _key(text):
    return text.translate(_SPACES).rstrip(";")


def _closest(text, lines, positions, minimum, *, inclusive=False):
    """The closest line above a threshold. Equal scores keep the earlier line."""
    left = _to_units(_key(text))
    best = None
    for i in positions:
        right = _key(lines[i])  # a canonical plan is ASCII
        if left == right:
            return i
        short = min(len(left), len(right))
        if short < 4 or 2 * short < minimum * (len(left) + len(right)):
            continue
        score = SequenceMatcher(None, left, right, autojunk=False).ratio()
        if score > minimum or (inclusive and best is None and score == minimum):
            minimum, best = score, i
    return best


def _names(lines, rows, start, end):
    """Only nearby context may rename a word, never a guess over an explicit rename."""
    names, conflicts = {}, set()
    window = range(max(0, start - 40), min(len(lines), end + 40))
    for text in dict.fromkeys(_side(rows, " ")):
        words = _WORD.findall(text)
        if not words:
            continue
        i = _closest(text, lines, window, 0.55)
        if i is None:
            continue
        targets = _WORD.findall(lines[i])
        if len(words) == len(targets):
            for a, b in zip(words, targets):
                if a != b and names.setdefault(a, b) != b:
                    conflicts.add(a)
    removed = set(_WORD.findall("\n".join(_side(rows, "-"))))
    added = set(_WORD.findall("\n".join(_side(rows, "+"))))
    replaced = removed - added
    return {a: b for a, b in names.items()
            if a not in conflicts and not (b in replaced and a not in removed)}, conflicts


def _rename(text, names):
    return _WORD.sub(lambda m: names.get(m[0], m[0]), text) if names else text


def _shift(text, delta):
    if delta >= 0:
        return " " * delta + text
    return text[-delta:] if text.startswith(" " * -delta) else None


def _align(lines, h, cursor):
    # Try literal indentation first, then only shifts that match an old line.
    # Preserve discovery order to break ties between equally good shifts.
    widths = {}
    for line in lines:
        widths.setdefault(line.lstrip(" "), []).append(len(line))
    shifts = {0: None}
    for old in _side(h.rows, " -"):
        for length in widths.get(old.lstrip(" "), ()):
            shifts[length - len(old)] = None

    best = None
    deleted = len(_side(h.rows, "-"))
    added = _side(h.rows, "+")
    for shift in shifts:
        if shift < 0 and any(_shift(line, shift) is None for line in added):
            continue
        # For each possible start, remember the most context we can keep from
        # the remaining rows. A removed line must match. An earlier context wins
        # ties. Walk backwards so even very long replies require no recursion.
        paths = [()] * (len(lines) + 1)
        for k in range(len(h.rows) - 1, -1, -1):
            row = h.rows[k]
            if row[0] == "+":
                continue
            text = _shift(row[1:], shift)
            for i in range(cursor, len(lines)):
                tail = paths[i + 1] if lines[i] == text else None
                if row[0] == "-":
                    paths[i] = tail
                elif tail is not None and (paths[i] is None or len(tail) + 1 >= len(paths[i])):
                    paths[i] = (k,) + tail
            if row[0] == "-":
                paths[-1] = None
        for i in range(cursor, len(lines) + 1):
            path = paths[i]
            if path is not None:
                rank = len(path), -abs(i - h.hint), -i
                if best is None or rank > best[0]:
                    best = rank, i, path, shift
        if best and shift == 0:
            break
    if not best or not (deleted or best[2]):
        return None
    _, start, kept, shift = best
    return start, start + len(kept) + deleted, kept, shift


def _adapt(lines, hunks):
    result, cursor, changed, terminated = [], 0, False, False
    for h in hunks:
        fit = _align(lines, h, cursor)
        if fit is None:
            return None, False, False
        start, end, kept, shift = fit
        names, _ = _names(lines, h.rows, start, end)
        result.extend(lines[cursor:start])
        for k, row in enumerate(h.rows):
            # Ignore stale context when deciding whether the final line
            # keeps the original file's missing newline.
            if row[0] == " " and k not in kept:
                continue
            terminated = row[0] != " "
            if row[0] == "+":
                text = _rename(row[1:], names)
                changed |= text != row[1:]
                result.append(_shift(text, shift))
            elif row[0] == " ":
                result.append(_shift(row[1:], shift))
        cursor = end
    return result + lines[cursor:], changed, terminated and cursor == len(lines)


def _confirm(lines, contexts, start, end):
    count = 0
    for text in contexts:
        if js_trim(text) in _DOTS:
            continue
        key = _key(text)
        for i in range(start, end):
            if _key(lines[i]) == key:
                start = i + 1
                count += 1
                break
    return count


def _replacement(lines, rows, cursor):
    changes = [i for i, row in enumerate(rows) if row[0] != " "]
    if changes[-1] - changes[0] + 1 != len(changes):
        return None
    removed = _side(rows, "-")

    def body(line):
        return line.strip(" \t").rstrip(";")

    candidates = _positions(list(map(body, lines)), list(map(body, removed)), cursor)
    if not candidates:
        return None
    start = candidates[0]
    if len(candidates) > 1:
        before = _side(rows[:changes[0]], " ")
        after = _side(rows[changes[-1] + 1:], " ")
        scores = [_confirm(lines, before, cursor, i) + _confirm(lines, after, i + len(removed), len(lines))
                  for i in candidates]
        if scores.count(max(scores)) != 1:
            return None
        start = candidates[scores.index(max(scores))]
    end = start + len(removed)

    def indent(line):
        return line[:len(line) - len(line.lstrip(" \t"))]

    old, new = indent(removed[0]), indent(lines[start])
    while old and new and old[-1] == new[-1]:
        old, new = old[:-1], new[:-1]

    def translate(line):
        return new + line[len(old):] if line.startswith(old) else None

    if any(translate(indent(text)) != indent(lines[start + i]) for i, text in enumerate(removed)):
        return None
    names, conflicts = _names(lines, rows, start, end)
    result = []
    for text in _side(rows, "+"):
        shifted = translate(text) if text else ""
        if shifted is None or conflicts.intersection(_WORD.findall(text)):
            return None
        result.append(_rename(shifted, names))
    return start, end, result


def _sites(lines, rows, cursor, backwards):
    # A plan has at most 93 lines. A long diff can contain thousands of
    # context rows, of which at least half have to find distinct matches.
    contexts = sum(js_trim(text) not in _DOTS for text in _side(rows, " "))
    if not contexts or contexts > 2 * (len(lines) - cursor):
        return None
    step = -1 if backwards else 1
    last = len(lines) if backwards else cursor - 1
    bound = cursor - 1 if backwards else len(lines)
    sites = []
    matched = pending = 0
    for row in reversed(rows) if backwards else rows:
        if row[0] == "+":
            pending += 1
        elif js_trim(row[1:]) not in _DOTS:
            pos = _closest(row[1:], lines, range(last + step, bound, step), 0.91, inclusive=True)
            if pos is not None:
                matched += 1
                last = pos
                sites.extend([last + int(backwards)] * pending)
                pending = 0
    if matched * 2 < contexts:
        return None
    sites.extend([last + int(not backwards)] * pending)
    return sites[::-1] if backwards else sites


def _changes(lines, hunks):
    """Try just the changed lines. An insertion needs agreement from both directions."""
    result, cursor = [], 0
    for h in hunks:
        if any(row[0] == "-" for row in h.rows):
            replacement = _replacement(lines, h.rows, cursor)
            if replacement is None:
                return None
            start, end, chunk = replacement
            result.extend(lines[cursor:start])
            result.extend(chunk)
            cursor = end
        else:
            sites = _sites(lines, h.rows, cursor, False)
            if not sites or sites != _sites(lines, h.rows, cursor, True):
                return None
            for pos, text in zip(sites, _side(h.rows, "+")):
                result.extend(lines[cursor:pos])
                result.append(text)
                cursor = pos
    return result + lines[cursor:]


def _accounts_for_changes(lines, result, hunks):
    """Match the output against the original and account for every changed row."""
    def key(text):
        return _key(text).replace('"', "'")

    original = Counter(lines)
    bodies = [key(line) for line in lines]
    removed = Counter()
    additions = []
    for h in hunks:
        additions.extend(_side(h.rows, "+"))
        for line in _side(h.rows, "-"):
            body = key(line)
            if line not in original and bodies.count(body) == 1:
                line = lines[bodies.index(body)]
            removed[line] += 1
    added = Counter(map(key, additions))
    i = j = 0
    while i < len(lines) or j < len(result):
        if i < len(lines) and j < len(result) and lines[i] == result[j]:
            i += 1
            j += 1
        elif j < len(result) and added[key(result[j])]:
            added[key(result[j])] -= 1
            j += 1
        elif i < len(lines) and removed[lines[i]]:
            removed[lines[i]] -= 1
            i += 1
        else:
            return False
    for line in additions:
        if removed[line] and original[line] and added[key(line)]:
            original[line] -= 1
            removed[line] -= 1
            added[key(line)] -= 1
    return not (removed.total() or added.total())


def _mixed_hunks(lines, hunks, replay):
    """A single hunk may use CRLF inside an LF diff. Its own numbered or
    named lines must identify one place, and the complete edit must agree.
    """
    result, cursor = [], 0
    for h in hunks:
        rows = _lines("\n".join(h.raw) + "\n")[1:-1]
        if any(not row or (row[0] not in " +-" and row != _END) for row in rows):
            return None
        old = _side(rows, " -")
        anchors = [(k, js_trim(line)) for k, line in enumerate(old) if re.search(r"[a-zA-Z0-9_]", line)]
        hits = [pos for pos in range(len(lines) - len(old) + 1) if anchors
                and all(js_trim(lines[pos + k]) == text for k, text in anchors)]
        if len(hits) != 1 or hits[0] < cursor or lines[hits[0]:hits[0] + len(old)] != old:
            return None
        result.extend(lines[cursor:hits[0]])
        for row in _side(rows, " +"):
            text = row.removesuffix("\r")
            if "\r" in text:
                return None
            result.append(text)
        cursor = hits[0] + len(old)
    result.extend(lines[cursor:])
    if replay is not None:
        return result if result == replay else None
    return result if _accounts_for_changes(lines, result, hunks) else None


def apply_motion_diff(before: str, answer: str) -> str:
    """Read one model answer and apply all its edits to the original motion.json."""
    section = _file_section(_extract(answer))
    if section is None:
        return before
    hunks = _parse(section)
    lines = before.split("\n")
    result = _exact(lines, hunks)
    if result is not None:
        return "\n".join(result)

    # Even in mixed line endings, a standalone mark between JavaScript
    # line terminators disables both approximate passes.
    marked = _END in re.split(r"[\r\n\u2028\u2029]", section)
    if marked:
        result = _exact(lines, hunks, retry_end=True)
        if result is not None:
            return "\n".join(result)
    mixed = len(hunks) > 1 and _mixed(section)
    if marked and not mixed:
        _refuse()
    replay, renamed, terminated = _adapt(lines, hunks)
    if not marked:
        if renamed:
            return "\n".join(replay) + ("\n" if terminated else "")
        result = _changes(lines, hunks)
    if result is None and mixed:
        result = _mixed_hunks(lines, hunks, replay)
    if result is None:
        _refuse()
    return "\n".join(result)
