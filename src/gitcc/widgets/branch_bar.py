"""Local/remote branch dropdowns, New branch (+), ahead/behind, tracked badge, fetch
freshness. See CLAUDE.md §4.2.

The selected branches are shown as chips (current-branch color and laptop icon on the
left, remote color and cloud icon on the right, CLAUDE.md §4.11); the popup lists
plain names. The bar only reports what the user picked (signals); the window decides
what to do.
"""

from __future__ import annotations

import time

from gi.repository import GLib, GObject, Gtk

from gitcc import config
from gitcc.git.models import RepoState
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.branch_style import branch_dropdown
from gitcc.widgets.summaries import relative_time


class BranchBar(Gtk.Box):
    __gtype_name__ = "GitccBranchBar"

    __gsignals__ = {
        "switch-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "compare-changed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),  # "" = none
        "set-upstream-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "fetch-requested": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "add-remote-requested": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self):
        # One row (milestone 21): no captions above the dropdowns; the chips' icon and
        # color say which is which, the tooltips say it in words.
        super().__init__(spacing=12)
        # Two groups: side by side, or stacked in a narrow window (M3, set_narrow).
        self._row1 = Gtk.Box(spacing=12)
        self._row2 = Gtk.Box(spacing=12, hexpand=True)
        super().append(self._row1)
        super().append(self._row2)
        self._narrow = False
        self._updating = False
        self._local_names: list[str | None] = []  # None = detached placeholder row
        self._remote_names: list[str | None] = []  # None = "no remote branch"
        self._placeholders: set[str] = set()  # labels of the None rows (see _update)
        self._last_fetch: float | None = None

        self._local, self._local_model = branch_dropdown(BranchKind.CURRENT, self._is_branch)
        self._local.set_tooltip_text("Local branch you are working on: choose another to switch to it")
        self._local.set_valign(Gtk.Align.CENTER)
        self._local.connect("notify::selected", self._on_local_selected)
        self._row1.append(self._local)
        # Milestone 20.1: a new branch from a local branch (the window's dialog).
        new_branch = Gtk.Button(icon_name="list-add-symbolic", valign=Gtk.Align.CENTER,
                                action_name="win.new-branch", css_classes=["flat"],
                                tooltip_text="New branch… (from a local branch)")
        new_branch.update_property([Gtk.AccessibleProperty.LABEL], ["New branch"])
        self._row1.append(new_branch)

        # Ahead/behind, between the two dropdowns.
        self._ab_label = Gtk.Label(tooltip_text="Commits ahead of (↑) and behind (↓) the remote branch")
        self._ab_label.add_css_class("monospace")
        self._row1.append(self._ab_label)

        self._remote, self._remote_model = branch_dropdown(BranchKind.REMOTE, self._is_branch)
        self._remote.set_tooltip_text("Remote branch to compare, pull from and push to")
        self._remote.set_valign(Gtk.Align.CENTER)
        self._remote.connect("notify::selected", self._on_remote_selected)
        self._remote_field = self._remote
        self._row2.append(self._remote)
        self._add_remote = Gtk.Button(label="Add remote…", valign=Gtk.Align.CENTER)
        self._add_remote.set_tooltip_text("This repository has no remote yet")
        self._add_remote.connect("clicked", lambda *_: self.emit("add-remote-requested"))
        self._row2.append(self._add_remote)

        self._badge = Gtk.Label(valign=Gtk.Align.CENTER)
        self._badge.add_css_class("caption-heading")
        self._row2.append(self._badge)

        self._upstream_button = Gtk.Button(label="Set as upstream", valign=Gtk.Align.CENTER)
        self._upstream_button.add_css_class("flat")
        self._upstream_button.connect("clicked", self._on_set_upstream)
        self._row2.append(self._upstream_button)

        # Fetch freshness, at the end of the row (click: fetch now).
        self._fetch_button = Gtk.Button(valign=Gtk.Align.CENTER, halign=Gtk.Align.END, hexpand=True)
        self._fetch_button.add_css_class("flat")
        fetch_box = Gtk.Box(spacing=4)
        # Stale or never fetched: warning icon too, not color alone (F20).
        self._fetch_warn = Gtk.Image(icon_name="dialog-warning-symbolic", visible=False,
                                     css_classes=["warning"])
        fetch_box.append(self._fetch_warn)
        # Narrow window (M3): the icon only, its text in the tooltip.
        self._fetch_icon = Gtk.Image(icon_name="gitcc-fetch-symbolic", visible=False)
        fetch_box.append(self._fetch_icon)
        self._fetch_label = Gtk.Label()
        self._fetch_label.add_css_class("caption")
        fetch_box.append(self._fetch_label)
        self._fetch_button.set_child(fetch_box)
        self._fetch_button.connect("clicked", lambda *_: self.emit("fetch-requested"))
        self._row2.append(self._fetch_button)

        GLib.timeout_add_seconds(60, self._tick)
        self.update(None)

    # -- update from state --------------------------------------------------------

    def update(self, state: RepoState | None) -> None:
        self._updating = True
        try:
            self._update(state)
        finally:
            self._updating = False

    def _update(self, state: RepoState | None) -> None:
        self.set_sensitive(state is not None)
        no_remote = state is not None and not state.remotes
        self._remote_field.set_visible(not no_remote)
        self._add_remote.set_visible(no_remote)
        if state is None:
            self._local_model.splice(0, self._local_model.get_n_items(), [])
            self._remote_model.splice(0, self._remote_model.get_n_items(), [])
            self._ab_label.set_label("")
            self._badge.set_visible(False)
            self._upstream_button.set_visible(False)
            self._last_fetch = None
            self._fetch_button.set_visible(False)
            return

        head = state.head
        # Local branches; a detached HEAD gets its own first row.
        names: list[str | None] = [b.name for b in state.local_branches]
        labels = list(names)
        # Labels of rows that are not branches, shown without a chip. Branch names
        # cannot contain spaces, so a placeholder never hides a branch.
        self._placeholders = set()
        if head.detached:
            names.insert(0, None)
            labels.insert(0, f"(detached at {(head.oid or '')[:7]})")
            self._placeholders.add(labels[0])
        elif head.unborn and head.head not in names:
            names.insert(0, head.head)
            labels.insert(0, f"{head.head} (no commits yet)")
        self._local_names = names
        self._local_model.splice(0, self._local_model.get_n_items(), labels)
        current = None if head.detached else head.head
        self._local.set_selected(names.index(current) if current in names else 0)

        # Remote branches; the selection is the compare ref (default: upstream).
        remote_names: list[str | None] = [b.name for b in state.remote_branches]
        remote_labels = list(remote_names)
        if not remote_names:
            remote_names = [None]
            remote_labels = [f"{state.selected_remote}: {head.head} not there yet"
                             if state.selected_remote and head.head else "(no remote branches)"]
        elif state.compare_ref is None:
            # Show the truth instead of preselecting a branch nobody chose: the selected
            # remote without this branch yet (a push creates it), or nothing.
            remote_names.insert(0, None)
            remote_labels.insert(0, f"{state.selected_remote}: {head.head} not there yet"
                                 if state.selected_remote and head.head else "(none selected)")
        if remote_names[0] is None:
            self._placeholders.add(remote_labels[0])
        self._remote_names = remote_names
        self._remote_model.splice(0, self._remote_model.get_n_items(), remote_labels)
        if state.compare_ref in remote_names:
            self._remote.set_selected(remote_names.index(state.compare_ref))
        else:
            self._remote.set_selected(0)

        # Ahead/behind relative to the compare ref.
        if state.compare_ahead is not None:
            self._ab_label.set_label(f"↑{state.compare_ahead} ↓{state.compare_behind}")
        else:
            self._ab_label.set_label("")

        # Tracked badge and "Set as upstream".
        compare = state.compare_ref
        self._badge.remove_css_class("success")
        self._badge.remove_css_class("warning")
        if compare is None:
            self._badge.set_label("no remote" if not state.remotes else "no upstream")
            self._badge.add_css_class("warning")
        elif compare == head.upstream:
            self._badge.set_label("tracked")
            self._badge.add_css_class("success")
        else:
            self._badge.set_label("not tracked")
            self._badge.add_css_class("warning")
        self._badge.set_visible(True)
        can_track = compare is not None and compare != head.upstream and not head.detached
        self._upstream_button.set_visible(can_track)

        self._last_fetch = state.last_fetch
        self._fetch_button.set_visible(bool(state.remotes))
        self._update_fetch_label()

    def _update_fetch_label(self) -> None:
        self._fetch_label.remove_css_class("warning")
        self._fetch_label.remove_css_class("dim-label")
        self._fetch_label.set_visible(not self._narrow)
        if self._last_fetch is None:
            self._fetch_label.set_label("never fetched")
            self._fetch_label.add_css_class("warning")
            self._fetch_warn.set_visible(True)
            self._fetch_icon.set_visible(False)
            self._fetch_button.set_tooltip_text("Never fetched. Click to fetch now.")
            return
        self._fetch_label.set_label(f"fetched {relative_time(self._last_fetch)}")
        stale = time.time() - self._last_fetch > config.current()["fetch.warning_hours"] * 3600
        self._fetch_label.add_css_class("warning" if stale else "dim-label")
        self._fetch_warn.set_visible(stale)
        self._fetch_icon.set_visible(self._narrow and not stale)
        exact = time.strftime("%Y-%m-%d %H:%M", time.localtime(self._last_fetch))
        self._fetch_button.set_tooltip_text(
            f"Fetched {relative_time(self._last_fetch)} ({exact}). Click to fetch now.")
        self._fetch_button.update_property([Gtk.AccessibleProperty.LABEL],
                                           [f"Fetched {relative_time(self._last_fetch)}. Fetch now"])

    def set_narrow(self, narrow: bool) -> None:
        """Narrow window (M3): the two groups stack, the freshness becomes an icon."""
        self._narrow = narrow
        self.set_orientation(Gtk.Orientation.VERTICAL if narrow else Gtk.Orientation.HORIZONTAL)
        self.set_spacing(6 if narrow else 12)
        self._update_fetch_label()

    def _tick(self) -> bool:
        self.apply_config()
        return GLib.SOURCE_CONTINUE

    def apply_config(self) -> None:
        """Re-evaluate the fetch warning (every minute, and after a reload)."""
        if self._fetch_button.get_visible():
            self._update_fetch_label()

    def _is_branch(self, label: str) -> bool:
        return label not in self._placeholders

    # -- user input ---------------------------------------------------------------

    def _on_local_selected(self, *_args) -> None:
        if self._updating:
            return
        index = self._local.get_selected()
        if 0 <= index < len(self._local_names) and self._local_names[index]:
            self.emit("switch-requested", self._local_names[index])

    def _on_remote_selected(self, *_args) -> None:
        if self._updating:
            return
        index = self._remote.get_selected()
        if 0 <= index < len(self._remote_names):
            self.emit("compare-changed", self._remote_names[index] or "")

    def _on_set_upstream(self, *_args) -> None:
        index = self._remote.get_selected()
        if 0 <= index < len(self._remote_names) and self._remote_names[index]:
            self.emit("set-upstream-requested", self._remote_names[index])