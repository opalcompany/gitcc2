"""The History tab of the Files page (full spec §9 M26, approved 2026-12-07): the
commits that changed the selected file, newest first by commit date, in the rows of
M25 (one height, the day change inside the row). This branch follows renames; All
branches lists every branch's commits, each with the chips of the branches that
contain it, ○ and "not on <current>" for those the current branch lacks.

Clicking a commit selects it alone (its change to the file); ticking a second one
compares the two versions. The page reads the diffs.
"""

from __future__ import annotations

import time

from gi.repository import GObject, Gtk

from gitcc.git.file_versions import FileHistory, HistoryEntry
from gitcc.widgets import timeline
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.branch_style import Chip, Dim, Sentence
from gitcc.widgets.commit_rows import CommitRow
from gitcc.widgets.status_stack import StatusStack
from gitcc.widgets.summaries import plural, relative_time

MAX_CHIPS = 3  # branches named on a row; the others counted ("+4")


class HistoryList(Gtk.Box):
    """Emits "selected" with the chosen entries (none, one, or two, newest first) and
    "mode-changed" with True for All branches."""

    __gtype_name__ = "GitccHistoryList"

    __gsignals__ = {
        "selected": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "mode-changed": (GObject.SignalFlags.RUN_FIRST, None, (bool,)),
    }

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6, vexpand=True)
        top = Gtk.Box(spacing=12)
        modes = Gtk.Box(css_classes=["linked"])
        self._this = Gtk.ToggleButton(label="This branch", active=True,
                                      tooltip_text="The commits of the current branch, renames followed")
        self._all = Gtk.ToggleButton(label="All branches", group=self._this,
                                     tooltip_text="The commits of every local and remote branch")
        self._all.connect("toggled", lambda b: self.emit("mode-changed", b.get_active()))
        modes.append(self._this)
        modes.append(self._all)
        top.append(modes)
        self._note = Gtk.Label(xalign=0, wrap=True, hexpand=True, css_classes=["caption", "dim-label"])
        top.append(self._note)
        self.append(top)
        self._list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["navigation-sidebar"])
        self._list.connect("row-activated", self._on_activated)
        self._stack = StatusStack(Gtk.ScrolledWindow(child=self._list, vexpand=True,
                                                     hscrollbar_policy=Gtk.PolicyType.NEVER),
                                  "document-open-recent-symbolic")
        self.append(self._stack)
        self._entries: dict[str, HistoryEntry] = {}
        self._checks: dict[str, Gtk.CheckButton] = {}
        self._ticked: list[str] = []  # full ids, in the order they were chosen
        self._quiet = False

    @property
    def all_branches(self) -> bool:
        return self._all.get_active()

    def show_message(self, title: str, description: str = "") -> None:
        self._stack.show_message(title, description)

    def clear_choice(self) -> None:
        """Another file: nothing chosen."""
        self._ticked = []

    def show(self, history: FileHistory, current: str | None, local_names: set[str]) -> None:
        """The commits; the ones chosen before stay chosen if they are still listed."""
        self._note.set_label("Renames are followed only in This branch." if history.all_branches else
                             "Older names are followed through renames.")
        self._list.remove_all()
        self._entries = {e.commit.oid: e for e in history.entries}
        self._checks = {}
        self._ticked = [oid for oid in self._ticked if oid in self._entries]
        if not history.entries:
            self.show_message("No history", "No commit has changed this file yet." if not history.all_branches
                              else "No branch has a commit changing this file.")
            return
        items = timeline.with_gaps(timeline.side([e.commit for e in history.entries], None), time.time())
        for item in items:
            entry = self._entries[item.commit.oid]
            self._list.append(self._row(entry, item.gap, history, current, local_names))
        if history.truncated:
            self._list.append(Gtk.ListBoxRow(child=Gtk.Label(label=f"Only the newest {len(history.entries)} commits",
                                                             css_classes=["caption", "dim-label"]),
                                             activatable=False, selectable=False))
        self._sync_checks()
        self._stack.show_body()

    def _row(self, entry: HistoryEntry, gap: str | None, history: FileHistory, current: str | None,
             local_names: set[str]) -> CommitRow:
        commit = entry.commit
        meta = [relative_time(commit.when)]  # after the author, in its color (CommitRow)
        if entry.path != history.path:
            meta.append(f"as {entry.path}")
        if not entry.on_current and current:
            meta.append(f"not on {current}")
        check = Gtk.CheckButton(valign=Gtk.Align.CENTER, tooltip_text="Tick a second commit to compare the two")
        check.update_property([Gtk.AccessibleProperty.LABEL], [f"Compare {commit.short}"])
        check.connect("toggled", lambda b, oid=commit.oid: self._on_tick(oid, b.get_active()))
        self._checks[commit.oid] = check
        trailing = None
        if history.all_branches and entry.branches:
            parts = [Chip(name, BranchKind.CURRENT if name == current else
                          BranchKind.LOCAL if name in local_names else BranchKind.REMOTE)
                     for name in entry.branches[:MAX_CHIPS]]
            if len(entry.branches) > MAX_CHIPS:
                parts.append(Dim(f"+{len(entry.branches) - MAX_CHIPS}"))
            trailing = Sentence()
            trailing.set_parts(parts)
        where = ", ".join(entry.branches) if entry.branches else ""
        return CommitRow(commit, meta=" · ".join(meta), author=commit.author,
                         mark="●" if entry.on_current else "○", selectable=False, activatable=True, check=check, day_change=gap, trailing=trailing,
                         tooltip=f"{commit.oid}\n{commit.summary}\n{entry.path}"
                                 + (f"\non {plural(len(entry.branches), 'branch', 'branches')}: {where}"
                                    if where else ""))

    # -- choosing ------------------------------------------------------------------

    def _on_activated(self, _list, row: Gtk.ListBoxRow) -> None:
        if isinstance(row, CommitRow) and row.oid in self._entries:
            self._ticked = [row.oid]  # a click: this commit alone
            self._sync_checks()
            self._emit()

    def _on_tick(self, oid: str, on: bool) -> None:
        if self._quiet:
            return
        if on and oid not in self._ticked:
            self._ticked = (self._ticked + [oid])[-2:]  # two at most: the oldest choice goes
        elif not on and oid in self._ticked:
            self._ticked.remove(oid)
        self._sync_checks()
        self._emit()

    def _sync_checks(self) -> None:
        self._quiet = True
        try:
            for oid, check in self._checks.items():
                check.set_active(oid in self._ticked)
        finally:
            self._quiet = False

    def _emit(self) -> None:
        chosen = [self._entries[oid] for oid in self._ticked]
        chosen.sort(key=lambda e: -e.commit.when)
        self.emit("selected", chosen)

    def chosen(self) -> list[HistoryEntry]:
        """The entries chosen now, newest first."""
        return sorted((self._entries[oid] for oid in self._ticked if oid in self._entries),
                      key=lambda e: -e.commit.when)
