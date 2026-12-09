"""A unified diff, read into files, hunks and lines for the diff pane (owner,
2026-12-08: a clearer diff view, steps D1–D3). Pure: it reads the text the diff
pane already received; no git command changes (CLAUDE.md §3 untouched).

The text may hold more than git's output: the group Push page puts "### <project>"
before each project's diff, the H files' patches come with "commit <id> <summary>"
lines (`Repo.history_diff`), and `Repo.diff` adds lines such as "New file x: too
large to show". Anything that is not part of a file's diff becomes a `Note`.

Hunks are read by their line counts (`@@ -a,b +c,d @@`), so a removed line that
itself reads "--- x" or "diff --git" stays a line of the hunk.
"""

from __future__ import annotations

import dataclasses
import difflib
import re
from dataclasses import dataclass, field

from .parsers import c_unquote

CONTEXT, ADDED, REMOVED, NO_NEWLINE = "context", "added", "removed", "no-newline"
# Rows that are not lines of a file (see `rows`).
FILE, HUNK, HEADING, COMMIT, NOTE = "file", "hunk", "heading", "commit", "note"

# Changed words (D3) only for lines up to this long and at least this similar
# (difflib's ratio over words): a line rewritten from scratch shows no words.
MAX_WORD_LINE = 400
MIN_SIMILAR = 0.5

# Characters GTK's text buffer takes as a line end besides "\n" (written by number:
# invisible in the source otherwise), and what is shown instead.
CR_SHOWN = chr(0x240D)  # SYMBOL FOR CARRIAGE RETURN
PARAGRAPH_SEPARATOR = chr(0x2029)
REPLACEMENT = chr(0xFFFD)

_HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)")
_TOKEN = re.compile(r"\w+|\s+|[^\w\s]")
_HEADER_LINES = (
    "index ", "old mode ", "new mode ", "deleted file mode ", "new file mode ",
    "similarity index ", "dissimilarity index ", "rename from ", "rename to ",
    "copy from ", "copy to ", "--- ", "+++ ", "Binary files ", "GIT binary patch",
)


@dataclass(frozen=True)
class Line:
    kind: str  # CONTEXT, ADDED, REMOVED, NO_NEWLINE
    text: str  # without git's leading sign
    old: int | None = None  # line number in the old version
    new: int | None = None  # line number in the new version
    words: tuple[tuple[int, int], ...] = ()  # changed parts, (start, end) in `text`


@dataclass
class Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    where: str = ""  # git's function context after "@@ … @@"
    lines: list[Line] = field(default_factory=list)


@dataclass
class FileDiff:
    path: str = ""
    old_path: str = ""  # renames and copies
    status: str = "modified"  # modified, added, deleted, renamed, copied
    similarity: int | None = None
    old_mode: str = ""
    new_mode: str = ""
    binary: bool = False
    hunks: list[Hunk] = field(default_factory=list)

    @property
    def added(self) -> int:
        return sum(line.kind == ADDED for h in self.hunks for line in h.lines)

    @property
    def removed(self) -> int:
        return sum(line.kind == REMOVED for h in self.hunks for line in h.lines)


@dataclass(frozen=True)
class Note:
    kind: str  # HEADING ("### <project>"), COMMIT ("commit <id> <summary>"), NOTE
    text: str


Block = FileDiff | Note


def one_line(text: str) -> str:
    """GTK's text buffer also ends a line at a carriage return or U+2029: a line of
    the diff must stay one line on screen (or the line numbers would drift). A
    trailing CR (Windows line ends) is dropped, any other is shown as CR_SHOWN,
    U+2029 as REPLACEMENT."""
    return (text.removesuffix("\r").replace("\r", CR_SHOWN)
            .replace(PARAGRAPH_SEPARATOR, REPLACEMENT))


def _unquote(text: str) -> str:
    return c_unquote(text)[0] if text.startswith('"') else text


def _same_path(a: str, b: str) -> str | None:
    """The path both sides of "diff --git" name: "a/x" "b/x" (any one-letter
    prefixes: diff.mnemonicPrefix), or "x" "x" (diff.noPrefix). None for a rename."""
    if a == b:
        return a
    if len(a) > 2 and a[1] == "/" and b[1:2] == "/" and a[2:] == b[2:]:
        return a[2:]
    return None


def _header_path(rest: str) -> str | None:
    """The path of a "diff --git <a> <b>" line (`rest` = after "diff --git ")."""
    if rest.startswith('"'):
        a, end = c_unquote(rest)
        tail = rest[end:].lstrip(" ")
        b = c_unquote(tail)[0] if tail.startswith('"') else tail
        return _same_path(a, b)
    if '"' in rest:
        return None  # one side quoted, the other not: a rename; its lines tell
    half = len(rest) // 2
    if len(rest) % 2 == 1 and rest[half] == " ":
        return _same_path(rest[:half], rest[half + 1:])
    return None


def _marker_path(text: str) -> str | None:
    """The name on a "--- " / "+++ " line, without its prefix; None for /dev/null.
    Git ends a name with a space by a tab."""
    name = _unquote(text.rstrip("\t"))
    if name == "/dev/null":
        return None
    return name[2:] if len(name) > 2 and name[1] == "/" else name


def _header_line(f: FileDiff, line: str) -> None:
    key, _, value = line.partition(" ")
    if line.startswith("new file mode "):
        f.status, f.new_mode = "added", line.rsplit(" ", 1)[1]
    elif line.startswith("deleted file mode "):
        f.status, f.old_mode = "deleted", line.rsplit(" ", 1)[1]
    elif line.startswith("old mode "):
        f.old_mode = value.partition(" ")[2]
    elif line.startswith("new mode "):
        f.new_mode = value.partition(" ")[2]
    elif line.startswith("similarity index "):
        digits = line.rsplit(" ", 1)[1].rstrip("%")
        f.similarity = int(digits) if digits.isdigit() else None
    elif line.startswith(("rename from ", "copy from ")):
        f.status = "renamed" if key == "rename" else "copied"
        f.old_path = _unquote(line.split(" ", 2)[2])
    elif line.startswith(("rename to ", "copy to ")):
        f.path = _unquote(line.split(" ", 2)[2])
    elif line.startswith(("--- ", "+++ ")):
        # Only when the "diff --git" line could not tell (renames name both sides).
        if not f.path and (name := _marker_path(line[4:])):
            f.path = name
    elif line.startswith(("Binary files ", "GIT binary patch")):
        f.binary = True


def _note(line: str) -> Note | None:
    if not line.strip():
        return None
    if line.startswith("### "):
        return Note(HEADING, line[4:])
    match = re.match(r"commit ([0-9a-f]{4,64}) (.*)", line)
    if match:
        return Note(COMMIT, f"{match.group(1)} · {match.group(2)}")
    return Note(NOTE, line)


def parse(text: str) -> list[Block]:
    """Files (with hunks and numbered lines, changed words marked) and notes, in
    the order of `text`."""
    blocks: list[Block] = []
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    current: FileDiff | None = None
    hunk: Hunk | None = None
    old = new = old_left = new_left = 0
    i = 0
    while i < len(lines):
        line = lines[i]
        if hunk is not None and (old_left or new_left):
            sign, body = line[:1], one_line(line[1:])
            if sign in (" ", "") and old_left and new_left:
                hunk.lines.append(Line(CONTEXT, body, old, new))
                old, new, old_left, new_left = old + 1, new + 1, old_left - 1, new_left - 1
            elif sign == "-" and old_left:
                hunk.lines.append(Line(REMOVED, body, old=old))
                old, old_left = old + 1, old_left - 1
            elif sign == "+" and new_left:
                hunk.lines.append(Line(ADDED, body, new=new))
                new, new_left = new + 1, new_left - 1
            elif sign == "\\":
                hunk.lines.append(Line(NO_NEWLINE, ""))
            else:
                old_left = new_left = 0  # shorter than announced: read the line again
                continue
            i += 1
            continue
        if line.startswith("\\") and hunk is not None and hunk.lines and hunk.lines[-1].kind != NO_NEWLINE:
            hunk.lines.append(Line(NO_NEWLINE, ""))
        elif line.startswith("diff --git "):
            current, hunk = FileDiff(path=_header_path(line[len("diff --git "):]) or ""), None
            blocks.append(current)
        elif current is not None and (match := _HUNK.fullmatch(line)):
            old, old_count, new, new_count = (
                int(match.group(1)), int(match.group(2) or 1), int(match.group(3)), int(match.group(4) or 1))
            hunk = Hunk(old, old_count, new, new_count, one_line(match.group(5)))
            old_left, new_left = old_count, new_count
            current.hunks.append(hunk)
        elif current is not None and not current.hunks and line.startswith(_HEADER_LINES):
            _header_line(current, line)
        else:
            current = hunk = None
            if note := _note(one_line(line)):
                blocks.append(note)
        i += 1
    for block in blocks:
        if isinstance(block, FileDiff):
            for h in block.hunks:
                h.lines = mark_words(h.lines)
    return blocks


def _tokens(text: str) -> list[tuple[str, int, int]]:
    return [(m.group(), m.start(), m.end()) for m in _TOKEN.finditer(text)]


def _merge(spans: list[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return tuple(merged)


def changed_words(a: str, b: str) -> tuple[tuple[tuple[int, int], ...], tuple[tuple[int, int], ...]] | None:
    """The parts of the removed line `a` and the added line `b` that differ, by
    words; None when the lines are too long or too different to pair."""
    if len(a) > MAX_WORD_LINE or len(b) > MAX_WORD_LINE:
        return None
    ta, tb = _tokens(a), _tokens(b)
    matcher = difflib.SequenceMatcher(None, [t[0] for t in ta], [t[0] for t in tb], autojunk=False)
    if matcher.ratio() < MIN_SIMILAR:
        return None
    spans_a: list[tuple[int, int]] = []
    spans_b: list[tuple[int, int]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if i2 > i1:
            spans_a.append((ta[i1][1], ta[i2 - 1][2]))
        if j2 > j1:
            spans_b.append((tb[j1][1], tb[j2 - 1][2]))
    return _merge(spans_a), _merge(spans_b)


def mark_words(lines: list[Line]) -> list[Line]:
    """Pairs each run of removed lines with the added lines right after it, line
    by line in order, and marks the words that changed (D3)."""
    out = list(lines)
    i = 0
    while i < len(out):
        if out[i].kind != REMOVED:
            i += 1
            continue
        start = i
        while i < len(out) and out[i].kind == REMOVED:
            i += 1
        added_start = i
        while i < len(out) and out[i].kind == ADDED:
            i += 1
        for k in range(min(added_start - start, i - added_start)):
            r, a = start + k, added_start + k
            words = changed_words(out[r].text, out[a].text)
            if words:
                out[r] = dataclasses.replace(out[r], words=words[0])
                out[a] = dataclasses.replace(out[a], words=words[1])
    return out


# -- what the pane shows --------------------------------------------------------------

@dataclass(frozen=True)
class Row:
    """One line on screen: a file's title, a hunk's title, a line of a file, or a
    note. `style` is the line's kind (CONTEXT, ADDED, …) or FILE, HUNK, HEADING,
    COMMIT, NOTE."""
    style: str
    text: str
    old: int | None = None
    new: int | None = None
    words: tuple[tuple[int, int], ...] = ()


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _mode_words(old: str, new: str) -> str:
    if (old, new) == ("100644", "100755"):
        return "made executable"
    if (old, new) == ("100755", "100644"):
        return "no longer executable"
    return f"mode {old} → {new}"


def file_title(f: FileDiff) -> str:
    """"src/app.py · Modified · +12 −3", "new.py · Renamed from old.py (92%
    similar) · +1 −1", "logo.png · New file · binary"."""
    parts = [f.path or "(unnamed file)"]
    if f.status in ("renamed", "copied"):
        similar = f" ({f.similarity}% similar)" if f.similarity is not None and f.similarity < 100 else ""
        parts.append(f"{'Renamed' if f.status == 'renamed' else 'Copied'} from {f.old_path}{similar}")
    else:
        parts.append({"added": "New file", "deleted": "Deleted"}.get(f.status, "Modified"))
    if f.old_mode and f.new_mode and f.old_mode != f.new_mode:
        parts.append(_mode_words(f.old_mode, f.new_mode))
    if f.binary:
        parts.append("binary")
    elif f.hunks:
        parts.append(f"+{f.added} −{f.removed}")
    return one_line(" · ".join(parts))


def hunk_title(h: Hunk) -> str:
    """"Lines 40–58 · def refresh(self):" (lines of the new version; a hunk that
    only removes: of the old version)."""
    start, count = (h.new_start, h.new_count) if h.new_count else (h.old_start, h.old_count)
    words = f"Line {start}" if count == 1 else f"Lines {start}–{start + count - 1}"
    if not h.new_count:
        words += " of the old version"
    return f"{words} · {h.where.strip()}" if h.where.strip() else words


def rows(blocks: list[Block]) -> list[Row]:
    out: list[Row] = []
    for block in blocks:
        if isinstance(block, Note):
            out.append(Row(block.kind, block.text))
            continue
        out.append(Row(FILE, file_title(block)))
        if block.binary and not block.hunks:
            out.append(Row(NOTE, "A binary file: its contents are not shown."))
        for h in block.hunks:
            out.append(Row(HUNK, hunk_title(h)))
            for line in h.lines:
                if line.kind == NO_NEWLINE:
                    out.append(Row(NO_NEWLINE, "No newline at end of file"))
                else:
                    out.append(Row(line.kind, line.text, line.old, line.new, line.words))
    return out


def summary(blocks: list[Block]) -> str:
    """"2 files · +12 −3" for a section's title."""
    files = [b for b in blocks if isinstance(b, FileDiff)]
    if not files:
        return ""
    return f"{_plural(len(files), 'file')} · +{sum(f.added for f in files)} −{sum(f.removed for f in files)}"


def number_width(rows_: list[Row]) -> int:
    return max((len(str(n)) for r in rows_ for n in (r.old, r.new) if n is not None), default=1)


def gutter(row: Row, width: int) -> str:
    """Old and new line numbers and the sign, for the column left of the text: the
    text itself holds only the file's own line (copying copies just that)."""
    old = "" if row.old is None else str(row.old)
    new = "" if row.new is None else str(row.new)
    if row.style == CONTEXT:
        return f"{old:>{width}} {new:>{width}}  "
    if row.style == ADDED:
        return f"{'':>{width}} {new:>{width}} +"
    if row.style == REMOVED:
        return f"{old:>{width}} {'':>{width}} -"
    return ""
