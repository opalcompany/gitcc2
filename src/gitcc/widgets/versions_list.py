"""The Versions tab of the Files page (full spec §9 M26, approved 2026-12-07): one row
per version of the selected file, its branch as a chip in its kind's color (§4.11)
and what the file is there ("same as on disk", "different · 2 commits there", "file
not there"); remote branches grouped by remote under a header that folds them. A
click asks the page to compare that version with the file on disk.
"""

from __future__ import annotations

from gi.repository import GObject, Gtk

from gitcc.git.file_versions import DISK, HEAD, LOCAL, REMOTE, FileVersion, FileVersions, version_words
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.branch_style import Chip, Dim, Sentence
from gitcc.widgets.status_stack import StatusStack

_KINDS = {DISK: BranchKind.CURRENT, HEAD: BranchKind.CURRENT, LOCAL: BranchKind.LOCAL, REMOTE: BranchKind.REMOTE}


class _VersionRow(Gtk.ListBoxRow):
    def __init__(self, version: FileVersion, words: str):
        super().__init__()
        self.version = version
        box = Gtk.Box(spacing=8, margin_top=4, margin_bottom=4, margin_start=18 if version.remote else 0)
        sentence = Sentence(hexpand=True)
        sentence.set_parts([Chip(version.name, _KINDS[version.kind]), Dim(words)])
        box.append(sentence)
        box.append(Gtk.Label(label="›", css_classes=["dim-label"]))
        self.set_child(box)
        self.set_tooltip_text(f"{version.ref or 'the file on disk'}: {words}")


class _RemoteHeader(Gtk.ListBoxRow):
    def __init__(self, remote: str, count: int, folded: bool):
        super().__init__(selectable=False)
        self.remote = remote
        self._label = Gtk.Label(xalign=0, css_classes=["caption-heading"])
        self._count = count
        self.set_child(self._label)
        self.set_folded(folded)

    def set_folded(self, folded: bool) -> None:
        self._label.set_label(f"{'▸' if folded else '▾'} ☁ {self.remote} · {self._count}")
        self.update_property([Gtk.AccessibleProperty.LABEL],
                             [f"{self.remote}, {self._count} remote branches, {'folded' if folded else 'open'}"])


class VersionsList(Gtk.Box):
    """Emits "selected" with the FileVersion clicked."""

    __gtype_name__ = "GitccVersionsList"

    __gsignals__ = {"selected": (GObject.SignalFlags.RUN_FIRST, None, (object,))}

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
        self._list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, css_classes=["navigation-sidebar"])
        self._list.connect("row-activated", self._on_activated)
        self._folded: set[str] = set()  # remotes folded, kept while gitcc runs
        self._stack = StatusStack(Gtk.ScrolledWindow(child=self._list, vexpand=True,
                                                     hscrollbar_policy=Gtk.PolicyType.NEVER),
                                  "gitcc-branch-symbolic")
        self.append(self._stack)

    def show_message(self, title: str, description: str = "") -> None:
        self._stack.show_message(title, description)

    def show(self, versions: FileVersions, selected: FileVersion | None) -> None:
        """Every row; `selected` (a version of the same file) stays selected."""
        self._list.remove_all()
        remotes: dict[str, int] = {}
        for version in versions.branches:
            if version.remote:
                remotes[version.remote] = remotes.get(version.remote, 0) + 1
        header_done: set[str] = set()
        for version in versions.rows:
            if version.remote and version.remote not in header_done:
                header_done.add(version.remote)
                self._list.append(_RemoteHeader(version.remote, remotes[version.remote],
                                                version.remote in self._folded))
            row = _VersionRow(version, version_words(version, versions))
            row.set_visible(not (version.remote and version.remote in self._folded))
            self._list.append(row)
            if selected is not None and (version.kind, version.ref) == (selected.kind, selected.ref):
                self._list.select_row(row)
        self._stack.show_body()

    def _on_activated(self, _list, row: Gtk.ListBoxRow) -> None:
        if isinstance(row, _RemoteHeader):
            folded = row.remote not in self._folded
            (self._folded.add if folded else self._folded.discard)(row.remote)
            row.set_folded(folded)
            child = row.get_next_sibling()
            while isinstance(child, _VersionRow) and child.version.remote == row.remote:
                child.set_visible(not folded)
                child = child.get_next_sibling()
        elif isinstance(row, _VersionRow):
            self.emit("selected", row.version)
