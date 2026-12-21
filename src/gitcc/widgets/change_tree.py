"""Folder tree of changed files with tri-state checkboxes. See CLAUDE.md §4.4, §4.10.

This module holds the display-independent part (testable without a window):
- build_tree(): FileChange list -> nested FolderNode/FileNode structure
- each node's check state (checked / unchecked / partial) = its staged state
- TreeItem + sync_store(): the Gio.ListStore model behind the widget, updated in
  place by path, so a refresh never rebuilds the tree (CLAUDE.md §4.10)

The widget itself (Gtk.ListView over a Gtk.TreeListModel) is in change_tree_view.py.
"""

from __future__ import annotations

import enum
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field

from gi.repository import Gio, GObject

from gitcc.git.models import CODES, IGNORED_CODES, FileChange
from gitcc.widgets.commit_filter import color_of, strongest


class CheckState(enum.Enum):
    UNCHECKED = 0
    PARTIAL = 1
    CHECKED = 2
    NONE = 3  # not in the index as a change (ignored, unchanged): no checkbox


# Look of a file name by its state (owner, 2026-12-04): a theme text color as its
# letter; never the only sign (the letter stays). Style keys used by the view.
def file_style(change: FileChange) -> str:
    if change.kind == "unchanged":
        return "unwatched" if change.unwatched else "unchanged"
    if change.kind in ("ignored", "untracked", "unmerged", "removed"):
        return change.kind
    letter = change.letter
    if letter == "A":
        return "added"
    if letter == "D":
        return "deleted"
    return "modified"


@dataclass
class FileNode:
    name: str
    path: str
    change: FileChange

    @property
    def check_state(self) -> CheckState:
        c = self.change
        if c.kind in ("ignored", "unchanged", "removed") or (c.is_untracked and c.path.endswith("/")):
            return CheckState.NONE  # nothing to tick; a nested repository is never staged (M6)
        if c.has_staged and c.has_unstaged:
            return CheckState.PARTIAL
        return CheckState.CHECKED if c.has_staged else CheckState.UNCHECKED

    @property
    def file_count(self) -> int:
        return 1

    def stage_paths(self) -> list[str]:
        return [self.path]

    def unstage_paths(self) -> list[str]:
        # A staged rename also stages the deletion of the old path: unstage both.
        orig = self.change.orig_path
        return [self.path, orig] if orig else [self.path]


@dataclass
class FolderNode:
    name: str
    path: str  # "" for the root, otherwise "src/auth" (no trailing slash)
    folders: dict[str, FolderNode] = field(default_factory=dict)
    files: dict[str, FileNode] = field(default_factory=dict)

    @property
    def children(self) -> list[FolderNode | FileNode]:
        """Folders first, then files, each sorted case-insensitively."""

        def key(n: FolderNode | FileNode) -> tuple[str, str]:
            return n.name.lower(), n.name

        return [*sorted(self.folders.values(), key=key), *sorted(self.files.values(), key=key)]

    @property
    def file_count(self) -> int:
        return sum(child.file_count for child in self.children)

    @property
    def letter_summary(self) -> str:
        """Its files counted by the code their rows end with, "18 mod · 5 new · 400 nch"
        (owner, 2026-12-08: a folder says what it holds, not only how many; codes
        since 2026-12-19). "mod+" right after "mod"."""
        counted = Counter(file.change.code for file in self.iter_files())
        rank = {code: i for i, code in enumerate(CODE_ORDER)}
        ordered = sorted(counted, key=lambda code: (rank.get(code.rstrip("+"), len(rank)), code))
        return " · ".join(f"{counted[code]} {code}" for code in ordered)

    @property
    def color(self) -> str | None:
        """The color key of the most important kind among its files (owner,
        2026-12-08; commit_filter.strongest)."""
        return strongest(color_of(file.change) for file in self.iter_files())

    @property
    def check_state(self) -> CheckState:
        """From the files that can be staged; NONE when it holds only ignored or
        unchanged files (nothing to tick)."""
        states = {child.check_state for child in self.children} - {CheckState.NONE}
        if not states:
            return CheckState.NONE
        if states == {CheckState.CHECKED}:
            return CheckState.CHECKED
        if states <= {CheckState.UNCHECKED}:
            return CheckState.UNCHECKED
        return CheckState.PARTIAL

    def pathspec(self) -> str:
        """Path to pass to git for the whole folder."""
        return f"{self.path}/" if self.path else "."

    def iter_files(self) -> Iterator[FileNode]:
        yield from self.files.values()
        for folder in self.folders.values():
            yield from folder.iter_files()

    def iter_folders(self) -> Iterator[FolderNode]:
        for folder in self.folders.values():
            yield folder
            yield from folder.iter_folders()

    def stage_paths(self) -> list[str]:
        return [self.pathspec()]

    def unstage_paths(self) -> list[str]:
        """The folder, plus old paths of renames into it from elsewhere."""
        prefix = f"{self.path}/" if self.path else ""
        paths = [self.pathspec()]
        for file in self.iter_files():
            orig = file.change.orig_path
            if orig and not orig.startswith(prefix) and orig not in paths:
                paths.append(orig)
        return paths


# The order of a folder's counts by letter: conflicts, changes, new, ignored, gone,
# unchanged (the most urgent first, as the folder colors).
LETTER_ORDER = ("U", "M", "A", "D", "R", "T", "C", "H", "?", "!", "×", "=", "S")
# Ignored files by where their rule is: exl, ign, exg (owner, 2026-12-19).
CODE_ORDER = tuple(code for letter in LETTER_ORDER
                   for code in (IGNORED_CODES.values() if letter == "!" else (CODES[letter],)))

# File rows' color ends at this share of the tree's width, all at the same place
# whatever their depth; folders' runs to the end (owner, 2026-12-08: folders stand
# out, files read as their contents).
FILE_COLOR_SHARE = 0.75


def file_color_gap(width: int) -> int:
    """The uncolored room at the right of a file row in a tree `width` pixels wide."""
    return max(0, round(width * (1 - FILE_COLOR_SHARE)))


def files_under(files: Iterable[FileChange], path: str, is_folder: bool) -> list[FileChange]:
    """The files a tree row stands for: the file itself, or every file inside the
    folder (the root folder, path "", holds them all). Used by every diff pane."""
    if is_folder and not path:
        return list(files)
    prefix = f"{path}/"
    return [f for f in files if f.path == path or (is_folder and f.path.startswith(prefix))]


def diff_paths(files: Iterable[FileChange]) -> list[str]:
    """The paths to diff for `files`: each one's path, and a rename's old path too, so
    git shows it as a rename instead of an added file."""
    return sorted({p for f in files for p in (f.path, f.orig_path) if p})


def build_tree(changes: Sequence[FileChange]) -> FolderNode:
    """Every entry in its folder (the Commit page passes ignored and unchanged files
    only when its filter shows them)."""
    root = FolderNode("", "")
    for change in changes:
        parts = change.path.rstrip("/").split("/")
        node = root
        for i, part in enumerate(parts[:-1]):
            node = node.folders.setdefault(part, FolderNode(part, "/".join(parts[: i + 1])))
        node.files[parts[-1]] = FileNode(parts[-1], change.path, change)
    return root


# ---------------------------------------------------------------------------
# List model: one TreeItem per row, kept alive across refreshes
# ---------------------------------------------------------------------------


def _ident(node: FolderNode | FileNode) -> tuple[bool, str]:
    return isinstance(node, FolderNode), node.name


def _tooltip(node: FolderNode | FileNode) -> str:
    if isinstance(node, FolderNode):
        n = node.file_count
        return f"{node.path}/ · {n} file{'s' if n != 1 else ''} shown"
    c = node.change
    if c.note:
        return f"{node.path}\n{c.note}"
    if c.is_untracked and c.path.endswith("/"):
        return f"{node.path}\nanother Git repository inside this one: gitcc does not look into it"
    # "mod+" (owner, 2026-12-19): the "+" said in words.
    partly = "\npartly staged: only the staged part goes into the commit" if c.has_staged and c.has_unstaged else ""
    if c.orig_path:
        return f"{node.path}\nrenamed from {c.orig_path}{partly}"
    if partly:
        return f"{node.path}{partly}"
    if c.is_conflicted:
        return f"{node.path}\nconflict: resolve it in your editor, then stage it"
    if c.is_untracked:
        return f"{node.path}\nnew file, not tracked yet"
    if c.kind == "history":
        return (f"{node.path}\nnot in the final state (e.g. added, then deleted), but inside "
                "the commits: the push sends it too")
    return node.path


class TreeItem(GObject.Object):
    """One row of the change tree. Folders own the list store of their children.

    The same TreeItem stays in the model as long as its path is in the status, so
    the row keeps its expansion and selection; `changed` tells bound rows to redraw.
    """

    __gtype_name__ = "GitccTreeItem"
    __gsignals__ = {"changed": (GObject.SignalFlags.RUN_FIRST, None, ())}

    def __init__(self, node: FolderNode | FileNode):
        super().__init__()
        self.is_folder = isinstance(node, FolderNode)
        self.name = node.name
        self.path = node.path
        self.children: Gio.ListStore | None = (
            Gio.ListStore(item_type=TreeItem) if self.is_folder else None
        )
        self.check_state = CheckState.UNCHECKED
        self.letter = ""
        self.file_count = 0
        self.tooltip = ""
        self.stage_paths: list[str] = []
        self.unstage_paths: list[str] = []
        self.style = ""  # file_style(); "" for a folder
        self.change: FileChange | None = None  # files only
        self.color: str | None = None  # color key of its kind; a folder's strongest one
        self.summary = ""  # a folder's files by code ("18 mod · 5 new"); "" for a file
        self.dirty = False  # the row shows a state the user just clicked, not git's
        self.seen_generation = -1  # used by the view to track expansion changes
        self.update(node, notify=False)

    @property
    def ident(self) -> tuple[bool, str]:
        return self.is_folder, self.name

    def update(self, node: FolderNode | FileNode, notify: bool = True) -> None:
        folder = isinstance(node, FolderNode)
        values = (
            node.check_state,
            "" if folder else node.change.code,
            node.file_count,
            _tooltip(node),
            node.stage_paths(),
            node.unstage_paths(),
            "" if folder else file_style(node.change),
            None if folder else node.change,
            node.color if folder else color_of(node.change),
            node.letter_summary if folder else "",
        )
        current = (self.check_state, self.letter, self.file_count, self.tooltip,
                   self.stage_paths, self.unstage_paths, self.style, self.change, self.color, self.summary)
        changed = values != current or self.dirty
        (self.check_state, self.letter, self.file_count, self.tooltip,
         self.stage_paths, self.unstage_paths, self.style, self.change, self.color, self.summary) = values
        self.dirty = False
        if isinstance(node, FolderNode):
            sync_store(self.children, node.children)
        if changed and notify:
            self.emit("changed")


def sync_store(store: Gio.ListStore, nodes: Sequence[FolderNode | FileNode]) -> None:
    """Make `store` match `nodes`, reusing the TreeItems of paths that stay.

    Only the rows that really changed are removed or inserted, so the tree keeps
    its expanded folders, selection and scroll position (CLAUDE.md §4.10).
    """
    wanted = {_ident(node) for node in nodes}
    i = 0
    for node in nodes:
        # Drop rows that disappeared, up to the next row that stays.
        start = i
        while i < store.get_n_items() and store.get_item(i).ident not in wanted:
            i += 1
        if i > start:
            store.splice(start, i - start, [])
            i = start
        current = store.get_item(i) if i < store.get_n_items() else None
        if current is not None and current.ident == _ident(node):
            current.update(node)
        else:
            store.insert(i, TreeItem(node))
        i += 1
    if i < store.get_n_items():
        store.splice(i, store.get_n_items() - i, [])
