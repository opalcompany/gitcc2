"""The Commit page's filters (full spec §9 "Commit page filters", M20, approved by the
owner 2026-12-04). Pure: no GTK, no git, so the rules are unit-tested.

Two filters, both only hide rows (nothing is sent to git):
- by name: patterns separated by spaces or commas; a file is shown when it matches
  any pattern and no `!pattern`. With `*`, `?` or `[`: a glob, case-insensitive,
  against the file name and the whole path; ending in `/`: everything under that
  folder; otherwise a substring of the path.
- by kind: every file is in exactly one kind (Changes, Untracked, Ignored,
  Unchanged), so with every kind on and no name filter, every file of the work tree
  is shown (owner: no file may be invisible). Conflicts are always shown.

Boxes by symbol and by work left (owner, 2026-12-08): one checkbox per symbol a row
ends with and state of work, shown as a grid (rows: symbols, columns: states). The
symbols are three-letter codes (owner, 2026-12-19; models.CODES). To work on (strong
tint): mod, del not staged yet, new files, and conflicts (cnf, always shown, no
box). Ready to commit (calm tint): mod, add, del, ren staged. Everything else
(faint tint): nch unchanged, the ignored files framed together by where their rule
is (exl info/exclude, ign .gitignore, exg the global excludes file; one kind, split
like the changes), der deleted earlier. Colors warm to
cool along the work (`palette_key`): every change to work on one hot color, new
files and conflicts their own, every staged change one green, the rest each its own.
A file partly staged is in two boxes (its staged and its not staged part).
"""

from __future__ import annotations

import enum
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from gitcc.git.models import IGNORED_GLOBAL, IGNORED_LOCAL, IGNORED_SHARED, FileChange


class Kind(enum.Enum):
    CHANGES = "changes"  # tracked, with changes (conflicts too)
    UNTRACKED = "untracked"
    IGNORED = "ignored"
    UNCHANGED = "unchanged"  # tracked, no changes
    DELETED = "deleted"  # Files page (M26): deleted in the branch's history, not there now


# What the page starts with, at every start (owner: no memory between runs).
DEFAULT_KINDS = frozenset({Kind.CHANGES, Kind.UNTRACKED})


class Tier(enum.Enum):
    """How much work a row still asks for; sets the strength of its tint."""

    TODO = "todo"  # to work on: not staged yet, new, conflicts
    DONE = "done"  # ready to commit: staged
    REST = "rest"  # everything else: unchanged, ignored, deleted earlier


TIER_TITLES = {Tier.TODO: "To work on", Tier.DONE: "Ready to commit", Tier.REST: "Everything else"}

# What a row is, by the symbol it ends with.
MODIFIED, ADDED, GONE, RENAMED = "modified", "added", "deleted", "renamed"
UNTRACKED, CONFLICTS = "untracked", "conflicts"
UNCHANGED, IGNORED, REMOVED = "unchanged", "ignored", "removed"
# Ignored files by where their rule is (owner, 2026-12-19): IGNORED stays the
# .gitignore one; info/exclude and the global excludes file have their own.
EXCLUDED_LOCAL, EXCLUDED_GLOBAL = "excluded_local", "excluded_global"
_IGNORED_HUES = {IGNORED_LOCAL: EXCLUDED_LOCAL, IGNORED_SHARED: IGNORED, IGNORED_GLOBAL: EXCLUDED_GLOBAL}

# The colors, warm to cool along the work (owner, 2026-12-08): every change to work on
# one hot color, new files and conflicts their own, every staged change one calm
# green, the rest each its faint one. Keys of [colors.file_kinds].
TO_WORK_ON, READY = "to_work_on", "ready"
FILE_COLORS = (TO_WORK_ON, UNTRACKED, CONFLICTS, READY, UNCHANGED, EXCLUDED_LOCAL, IGNORED, EXCLUDED_GLOBAL,
               REMOVED)


def palette_key(key: str) -> str:
    """The [colors.file_kinds] entry of a row color key ("todo-modified" ->
    "to_work_on", "done-added" -> "ready", "rest-ignored" -> "ignored")."""
    tier, what = key.split("-", 1)
    if tier == Tier.TODO.value:
        return what if what in (UNTRACKED, CONFLICTS) else TO_WORK_ON
    if tier == Tier.DONE.value:
        return READY
    return what

_LETTER_HUES = {"M": MODIFIED, "T": MODIFIED, "A": ADDED, "C": ADDED, "D": GONE, "R": RENAMED}


def color_key(tier: Tier, hue: str) -> str:
    """A row's color: its tier and its hue ("todo-modified")."""
    return f"{tier.value}-{hue}"


def _hue(letter: str) -> str:
    return _LETTER_HUES.get(letter, MODIFIED)


def change_boxes(change: FileChange) -> set[str]:
    """The boxes a changed file is in: its staged part (index letter) and its not
    staged part (work tree letter); both for a partly staged file."""
    boxes = set()
    if change.has_staged:
        boxes.add(color_key(Tier.DONE, _hue(change.index)))
    if change.kind in ("ordinary", "renamed") and change.worktree != ".":
        boxes.add(color_key(Tier.TODO, _hue(change.worktree)))
    return boxes


def ignored_key(change: FileChange) -> str:
    """An ignored file's box and color by where its rule is: "rest-excluded_local"
    (exl), "rest-ignored" (ign), "rest-excluded_global" (exg)."""
    return color_key(Tier.REST, _IGNORED_HUES.get(change.ignored_by, IGNORED))


def color_of(change: FileChange) -> str:
    """The color key of a file's row. A change still not fully staged is to work on,
    in the hue of its work tree letter; a fully staged one is ready, in the hue of
    its index letter."""
    if change.kind == "unmerged":
        return color_key(Tier.TODO, CONFLICTS)
    kind = kind_of(change)
    if kind is Kind.UNTRACKED:
        return color_key(Tier.TODO, UNTRACKED)
    if kind is Kind.IGNORED:
        return ignored_key(change)
    if kind is Kind.UNCHANGED:
        return color_key(Tier.REST, UNCHANGED)
    if kind is Kind.DELETED:
        return color_key(Tier.REST, REMOVED)
    if change.kind in ("ordinary", "renamed") and change.worktree != ".":
        return color_key(Tier.TODO, _hue(change.worktree))
    if change.has_staged:
        return color_key(Tier.DONE, _hue(change.index))
    return color_key(Tier.TODO, MODIFIED)  # any other change (never seen on these pages)


# A folder row has the color of the most important kind among the files shown under
# it (owner, 2026-12-08): a collapsed folder still says where the work is.
COLOR_PRIORITY = tuple(color_key(tier, hue) for tier, hue in (
    (Tier.TODO, CONFLICTS), (Tier.TODO, MODIFIED), (Tier.TODO, GONE), (Tier.TODO, UNTRACKED),
    (Tier.DONE, MODIFIED), (Tier.DONE, ADDED), (Tier.DONE, GONE), (Tier.DONE, RENAMED),
    (Tier.REST, REMOVED), (Tier.REST, EXCLUDED_LOCAL), (Tier.REST, IGNORED), (Tier.REST, EXCLUDED_GLOBAL),
    (Tier.REST, UNCHANGED)))


COLOR_KEYS = COLOR_PRIORITY  # every row color key there is


def strongest(keys: Iterable[str]) -> str | None:
    """The most important of the color keys, or None (no file)."""
    present = set(keys)
    return next((key for key in COLOR_PRIORITY if key in present), None)


def kind_of(change: FileChange) -> Kind:
    if change.kind == "untracked":
        return Kind.UNTRACKED
    if change.kind == "ignored":
        return Kind.IGNORED
    if change.kind == "unchanged":
        return Kind.UNCHANGED
    if change.kind == "removed":
        return Kind.DELETED
    return Kind.CHANGES


def parse_patterns(text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """"*.java !test/" -> (("*.java",), ("test/",)), lower case."""
    include, exclude = [], []
    for word in re.split(r"[\s,]+", text.strip().lower()):
        if not word or word == "!":
            continue
        if word.startswith("!"):
            exclude.append(word[1:])
        else:
            include.append(word)
    return tuple(include), tuple(exclude)


def _matches(path: str, pattern: str) -> bool:
    whole = path.lower()
    if pattern.endswith("/"):
        folder = pattern.rstrip("/")
        return whole.startswith(f"{folder}/") or f"/{folder}/" in f"/{whole}"
    if any(ch in pattern for ch in "*?["):
        name = PurePosixPath(whole.rstrip("/")).name
        return fnmatchcase(name, pattern) or fnmatchcase(whole, pattern)
    return pattern in whole


def name_matches(path: str, include: Iterable[str], exclude: Iterable[str]) -> bool:
    include = tuple(include)
    if include and not any(_matches(path, p) for p in include):
        return False
    return not any(_matches(path, p) for p in exclude)


# The boxes of changed files (to work on and ready to commit).
CHANGE_BOXES = frozenset({color_key(Tier.TODO, MODIFIED), color_key(Tier.TODO, GONE),
                          color_key(Tier.DONE, MODIFIED), color_key(Tier.DONE, ADDED),
                          color_key(Tier.DONE, GONE), color_key(Tier.DONE, RENAMED)})
# Ticked at first: only "To work on" (owner, 2026-12-15; with Kind.UNTRACKED in
# DEFAULT_KINDS: M, D, ?). Staged files are in "Will be committed", never filtered.
START_CHANGES = frozenset({color_key(Tier.TODO, MODIFIED), color_key(Tier.TODO, GONE)})
# The boxes of ignored files by where their rule is (exl, ign, exg; owner, 2026-12-19):
# one kind, read once, split like the changed files.
IGNORED_BOXES = frozenset(color_key(Tier.REST, hue) for hue in (EXCLUDED_LOCAL, IGNORED, EXCLUDED_GLOBAL))


@dataclass(frozen=True)
class Filter:
    text: str = ""
    kinds: frozenset[Kind] = field(default=DEFAULT_KINDS)
    # Of the changed files (Kind.CHANGES), the boxes ticked (of CHANGE_BOXES).
    changes: frozenset[str] = field(default=START_CHANGES)
    # Of the ignored files (Kind.IGNORED), the boxes ticked (of IGNORED_BOXES); all
    # of them while the kind is off, so one view has one Filter.
    ignored: frozenset[str] = field(default=IGNORED_BOXES)

    @property
    def patterns(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        return parse_patterns(self.text)

    def by_name(self, change: FileChange) -> bool:
        return name_matches(change.path, *self.patterns)

    def by_kind(self, change: FileChange) -> bool:
        if change.is_conflicted:
            return True  # always: they block the commit
        kind = kind_of(change)
        if kind not in self.kinds:
            return False
        if kind is Kind.CHANGES:
            boxes = change_boxes(change)
            # A change in no box (never seen here) stays visible: no file is invisible.
            return not boxes or bool(boxes & self.changes)
        if kind is Kind.IGNORED:
            return ignored_key(change) in self.ignored
        return True

    def shows(self, change: FileChange) -> bool:
        return self.by_kind(change) and self.by_name(change)

    def hides_changes(self, changes: Iterable[FileChange]) -> bool:
        """Some changed or untracked file is hidden: a folder's checkbox then stands
        for the files shown only."""
        return any(not self.shows(c) for c in changes if kind_of(c) in (Kind.CHANGES, Kind.UNTRACKED))


def counts(changes: Iterable[FileChange], name_filter: Filter) -> dict[Kind, int]:
    """Files per kind among those the name filter lets through (the toggles' counts:
    "Untracked 28" = 28 untracked files matching the name filter)."""
    result = {kind: 0 for kind in Kind}
    for change in changes:
        if name_filter.by_name(change):
            result[kind_of(change)] += 1
    return result


@dataclass(frozen=True)
class Box:
    """One checkbox of the filter bar (owner, 2026-12-08): its key (its rows' color
    key), its tier, its label, the symbol its rows end with (in parentheses), the
    tooltip saying in plain words what it shows (§4.16), and the kind of file it
    belongs to (CHANGES for the changed files' boxes)."""

    key: str
    tier: Tier
    label: str
    symbol: str
    tooltip: str
    kind: Kind

    @property
    def text(self) -> str:
        return f"{self.label} ({self.symbol})"


def _box(tier: Tier, hue: str, label: str, symbol: str, tooltip: str, kind: Kind = Kind.CHANGES) -> Box:
    return Box(color_key(tier, hue), tier, label, symbol, tooltip, kind)


BOXES = (
    _box(Tier.TODO, MODIFIED, "Modified", "mod", "Files you changed and did not stage yet. mod+: part of "
         "the change is staged, part not (only the staged part goes into the commit)"),
    _box(Tier.TODO, GONE, "Deleted", "del", "Tracked files you deleted, not staged yet"),
    _box(Tier.TODO, UNTRACKED, "New", "new", "New files Git does not track yet (untracked). A file you "
         "renamed shows as Deleted (old name) and New (new name) until you stage both.", Kind.UNTRACKED),
    _box(Tier.DONE, MODIFIED, "Modified", "mod", "Changed files staged for the next commit"),
    _box(Tier.DONE, ADDED, "Added", "add", "New files staged for the next commit"),
    _box(Tier.DONE, GONE, "Deleted", "del", "Deletions staged for the next commit"),
    _box(Tier.DONE, RENAMED, "Renamed", "ren", "Renamed or moved files staged for the next commit"),
    _box(Tier.REST, UNCHANGED, "Unchanged", "nch", "Tracked files without changes, the same as in the last "
         "commit. skp instead of nch: Git is told not to look at the file (assume-unchanged or "
         "skip-worktree)", Kind.UNCHANGED),
    # Ignored files by where their rule is, side by side in one frame (owner,
    # 2026-12-19): this copy only, everyone, every repository of yours.
    _box(Tier.REST, EXCLUDED_LOCAL, "Excluded here only", "exl", "Files a rule in .git/info/exclude leaves "
         "out: only in this copy of the repository, nobody else has the rule", Kind.IGNORED),
    _box(Tier.REST, IGNORED, "Ignored by .gitignore", "ign", "Files a .gitignore rule leaves out: the "
         "rule is committed, so it holds for everyone", Kind.IGNORED),
    _box(Tier.REST, EXCLUDED_GLOBAL, "Excluded in all your repositories", "exg", "Files a rule of your "
         "global excludes file leaves out (core.excludesFile, usually ~/.config/git/ignore): in every "
         "repository of yours, nobody else has the rule", Kind.IGNORED),
)
DELETED_BOX = _box(Tier.REST, REMOVED, "Deleted earlier", "der", "Files the current branch's history deleted and "
                   "that are not there now (each with its deletion); read only while this is on", Kind.DELETED)


def box_on(f: Filter, box: Box) -> bool:
    """Whether `box` is ticked for filter `f`."""
    if box.kind is Kind.CHANGES:
        return Kind.CHANGES in f.kinds and box.key in f.changes
    if box.kind is Kind.IGNORED:
        return Kind.IGNORED in f.kinds and box.key in f.ignored
    return box.kind in f.kinds


def filter_of(f: Filter, boxes: Iterable[Box], ticked: set[str]) -> Filter:
    """`f` with the kinds and change boxes of the `ticked` boxes (the name filter
    kept): the changed files' kind is on while any of their boxes is, the ignored
    files' likewise (none ticked: all three kept, the kind off)."""
    boxes = tuple(boxes)
    split = (Kind.CHANGES, Kind.IGNORED)
    kinds = {box.kind for box in boxes if box.key in ticked and box.kind not in split}
    changes = frozenset(box.key for box in boxes if box.key in ticked and box.kind is Kind.CHANGES)
    if changes:
        kinds.add(Kind.CHANGES)
    ignored = frozenset(box.key for box in boxes if box.key in ticked and box.kind is Kind.IGNORED)
    if ignored:
        kinds.add(Kind.IGNORED)
    return replace(f, kinds=frozenset(kinds), changes=changes, ignored=ignored or IGNORED_BOXES)


def shows_every_kind(f: Filter, boxes: Iterable[Box]) -> bool:
    """Every box ticked: every file is shown (but for the name filter)."""
    return all(box_on(f, box) for box in boxes)


def all_files(f: Filter, boxes: Iterable[Box], on: bool, before: Filter | None, start: Filter) -> Filter:
    """The Filters line's overall switch (M27, owner 2026-12-14: "if I want the mode
    where I see every file, one button is enough"). On: every box ticked. Off: the
    boxes ticked before it was turned on (`before`), else the page's start. The
    name filter is kept either way: it is typed, not a box."""
    if on:
        return filter_of(f, boxes, {box.key for box in boxes})
    return replace(before or start, text=f.text)


def box_counts(changes: Iterable[FileChange], name_filter: Filter, read: set[Kind]) -> dict[str, int | None]:
    """Each box's count among the files the name filter lets through; None for a kind
    whose files were not read (Ignored, Unchanged, Deleted earlier while off). A
    partly staged file counts in both of its boxes."""
    shown = [c for c in changes if name_filter.by_name(c)]
    result: dict[str, int | None] = {key: 0 for key in CHANGE_BOXES}
    for change in shown:
        if kind_of(change) is Kind.CHANGES and not change.is_conflicted:
            for key in change_boxes(change):
                result[key] = result.get(key, 0) + 1
    per_kind = counts(shown, Filter())
    per_ignored = Counter(ignored_key(c) for c in shown if kind_of(c) is Kind.IGNORED)
    for box in (*BOXES, DELETED_BOX):
        if box.kind is not Kind.CHANGES:
            known = box.kind is Kind.UNTRACKED or box.kind in read
            number = per_ignored[box.key] if box.kind is Kind.IGNORED else per_kind[box.kind]
            result[box.key] = number if known else None
    return result


def ticked_counts(boxes: Iterable[Box], f: Filter, number: dict[str, int | None]) -> list[tuple[Box, int]]:
    """The closed Filters section's summary (owner, 2026-12-09: the grid closed by
    default, to leave the height to the tree): the ticked boxes that have files, in
    the grid's order, each with its count."""
    return [(box, n) for box in boxes if box_on(f, box) and (n := number.get(box.key) or 0) > 0]


def ticked_words(items: Iterable[tuple[Box, int]]) -> str:
    """The summary for screen readers and its tooltip: "12 Modified (mod), to work
    on; 3 Added (add), ready to commit"; "No files in the ticked boxes" when empty."""
    words = [f"{n} {box.text}, {TIER_TITLES[box.tier].lower()}" for box, n in items]
    return "; ".join(words) if words else "No files in the ticked boxes"


def showing_line(shown: int, total: int, text: str) -> str:
    """"Showing 41 of 340 · *.java !test/"; "" when nothing is hidden."""
    if shown == total and not text.strip():
        return ""
    line = f"Showing {shown} of {total}"
    return f"{line} · {text.strip()}" if text.strip() else line
