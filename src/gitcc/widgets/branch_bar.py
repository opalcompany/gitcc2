"""Local branch dropdown, New branch (+), ahead/behind, remote chip and the remote's
branch dropdown, tracked badge, fetch freshness. See CLAUDE.md §4.2; the band's
center since milestone 29 (the identity on its left, widgets/context_band.py).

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
from gitcc.widgets import upstream_text
from gitcc.widgets.band_text import SyncPill, remote_branch_choices, sync_pill
from gitcc.widgets.branch_css import BranchKind, sync_css_class
from gitcc.widgets.remote_chip import RemoteChip
from gitcc.widgets.branch_style import accessible_label, branch_dropdown
from gitcc.widgets.summaries import relative_time


def _word(text: str) -> Gtk.Label:
    """A word of the band's sentence (owner, 2026-12-15), dim: the chips stand out."""
    return Gtk.Label(label=text, valign=Gtk.Align.CENTER, css_classes=["dim-label"])


def _chip_button(icon: str, label: str, kind: BranchKind, action: str, tooltip: str) -> Gtk.Button:
    """An action as a chip with its words, in the color of what it acts on (owner,
    2026-12-15): New branch (local blue), Fetch (remote purple)."""
    chip = Gtk.Box(spacing=4, css_classes=["branch-chip", kind.css_class])
    chip.append(Gtk.Image(icon_name=icon))
    chip.append(Gtk.Label(label=label))
    button = Gtk.Button(child=chip, valign=Gtk.Align.CENTER, action_name=action,
                        css_classes=["flat", "gitcc-pill-button"], tooltip_text=tooltip)
    button.update_property([Gtk.AccessibleProperty.LABEL], [label])
    return button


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
        # Three groups: the local branch, the remote branch, and at the right the
        # actions and counts (owner, 2026-12-15: New branch, ↑↓, Fetch, freshness);
        # side by side, or stacked in a narrow window (M3, set_narrow).
        self._row1 = Gtk.Box(spacing=12)
        self._row2 = Gtk.Box(spacing=12)
        self._row3 = Gtk.Box(spacing=12, hexpand=True, halign=Gtk.Align.END)
        super().append(self._row1)
        super().append(self._row2)
        super().append(self._row3)
        self._narrow = False
        self._updating = False
        self._local_names: list[str | None] = []  # None = detached placeholder row
        self._remote_names: list[str | None] = []  # None = "no remote branch"
        self._placeholders: set[str] = set()  # labels of the None rows (see _update)
        self._last_fetch: float | None = None

        # The band reads as a sentence (owner, 2026-12-15): "Committing as [identity]
        # on [develop ▾] compared with remote [☁ origin ▾] / [develop ▾] default …
        # [+ New branch] [↑2 ↓1] [Fetch] fetched 2 h ago"; the words are dim, the
        # chips carry the colors.
        self._row1.append(_word("on"))
        self._local, self._local_model = branch_dropdown(BranchKind.CURRENT, self._is_branch)
        self._local.set_tooltip_text("Local branch you are working on: choose another to switch to it")
        self._local.set_valign(Gtk.Align.CENTER)
        self._local.connect("notify::selected", self._on_local_selected)
        self._row1.append(self._local)

        # Milestone 29: "compared with [☁ origin ▾] [develop ▾]": the remote on its
        # chip (its popover holds the URLs and Add / Remove remote), then that
        # remote's branch (the reference for ↑↓, Pull and Push).
        self._arrow = _word("compared with remote")
        self._row2.append(self._arrow)
        self.remote_chip = RemoteChip()
        self._row2.append(self.remote_chip)
        # "[☁ origin ▾] / [develop ▾]": read as origin/develop (owner, 2026-12-15).
        self._slash = _word("/")
        self._row2.append(self._slash)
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

        # Milestone 30: the default remote branch is git's upstream; "Make default"
        # sets it (confirmed in words by the window, upstream_text.make_default_texts).
        self._upstream_button = Gtk.Button(label="Make default…", valign=Gtk.Align.CENTER)
        self._upstream_button.add_css_class("flat")
        self._upstream_button.connect("clicked", self._on_set_upstream)
        self._row2.append(self._upstream_button)

        # At the right (owner, 2026-12-15): New branch, the counts, Fetch, freshness.
        # Milestone 20.1: a new branch from a local branch (the window's dialog); a
        # chip in the local branch color with its words (the lone "+" was not read as
        # "New branch"); Fetch the same way, in the remote color.
        self._row3.append(_chip_button("list-add-symbolic", "New branch", BranchKind.LOCAL,
                                       "win.new-branch", "New branch… (from a local branch)"))
        # Ahead/behind in a pill colored as the groups' (red to push, light blue to
        # pull, both split; band_text.sync_pill), the numbers kept.
        self._ab_pill = Gtk.Box(valign=Gtk.Align.CENTER, css_classes=["gitcc-pill"], visible=False)
        self._ab_label = Gtk.Label(css_classes=["caption", "numeric"])
        self._ab_pill.append(self._ab_label)
        self._ab_sync: str | None = None
        self._row3.append(self._ab_pill)
        self._fetch_chip = _chip_button("gitcc-fetch-symbolic", "Fetch", BranchKind.REMOTE, "win.fetch",
                                        "Fetch the selected remote: see what it has new (nothing is merged)")
        self._row3.append(self._fetch_chip)

        # Fetch freshness, at the end of the row (click: fetch now).
        self._fetch_button = Gtk.Button(valign=Gtk.Align.CENTER)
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
        self._row3.append(self._fetch_button)

        GLib.timeout_add_seconds(60, self._tick)
        self.update(None)

    # -- update from state --------------------------------------------------------

    def update(self, state: RepoState | None, remote_warning: bool = False) -> None:
        """`remote_warning`: the chip's remote has a blocked protocol or credentials
        in a URL (band_text.remote_warning; the band says it in words)."""
        self._updating = True
        try:
            self._update(state)
            self.remote_chip.update(state, remote_warning)
        finally:
            self._updating = False

    def _update(self, state: RepoState | None) -> None:
        self.set_sensitive(state is not None)
        no_remote = state is not None and not state.remotes
        self._remote_field.set_visible(state is not None and not no_remote)
        self._arrow.set_visible(state is not None and not no_remote)
        self._slash.set_visible(state is not None and not no_remote)
        self._add_remote.set_visible(no_remote)
        if state is None:
            self._local_model.splice(0, self._local_model.get_n_items(), [])
            self._remote_model.splice(0, self._remote_model.get_n_items(), [])
            self._set_pill(None)
            self._badge.set_visible(False)
            self._upstream_button.set_visible(False)
            self._last_fetch = None
            self._fetch_button.set_visible(False)
            self._fetch_chip.set_visible(False)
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

        # The selected remote's branches (M29: the remote is on its chip); the
        # selection is the compare ref (default: upstream); a first row says the truth
        # when none is chosen (band_text.remote_branch_choices).
        choices = remote_branch_choices(state)
        self._placeholders |= choices.placeholders
        self._remote_names = list(choices.names)
        self._remote_model.splice(0, self._remote_model.get_n_items(), list(choices.labels))
        self._remote.set_selected(choices.selected)

        # Ahead/behind relative to the compare ref.
        self._set_pill(sync_pill(state.compare_ahead, state.compare_behind, state.compare_ref))

        # The default badge and "Make default" (milestone 30: the default is the
        # upstream, said in words so a push to the other remote is not missed).
        compare = state.compare_ref
        self._badge.remove_css_class("success")
        self._badge.remove_css_class("warning")
        if compare is None:
            self._badge.set_label("no remote" if not state.remotes else "no upstream")
            self._badge.set_tooltip_text("")
            self._badge.add_css_class("warning")
        else:
            label, tooltip, warning = upstream_text.badge(state, compare)
            self._badge.set_label(label)
            self._badge.set_tooltip_text(tooltip)
            self._badge.add_css_class("warning" if warning else "success")
        self._badge.set_visible(True)
        can_default = upstream_text.can_make_default(state, compare)
        self._upstream_button.set_visible(can_default)
        if can_default:
            self._upstream_button.set_tooltip_text(
                f"Make {compare} the default for {head.head}: gitcc and git push there from now on")

        self._last_fetch = state.last_fetch
        self._fetch_button.set_visible(bool(state.remotes))
        self._fetch_chip.set_visible(bool(state.remotes))
        self._update_fetch_label()

    def _set_pill(self, pill: SyncPill | None) -> None:
        self._ab_pill.set_visible(pill is not None)
        if self._ab_sync is not None:
            self._ab_pill.remove_css_class(sync_css_class(self._ab_sync))
        self._ab_sync = pill.sync if pill else None
        if self._ab_sync is not None:
            self._ab_pill.add_css_class(sync_css_class(self._ab_sync))
        self._ab_label.set_label(pill.text if pill else "")
        self._ab_pill.set_tooltip_text(pill.tooltip if pill else None)
        accessible_label(self._ab_pill, pill.tooltip if pill else "")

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
        """Narrow window (M3): the three groups stack (the actions at the left then),
        the freshness becomes an icon."""
        self._narrow = narrow
        self.set_orientation(Gtk.Orientation.VERTICAL if narrow else Gtk.Orientation.HORIZONTAL)
        self.set_spacing(6 if narrow else 12)
        self._row3.set_halign(Gtk.Align.START if narrow else Gtk.Align.END)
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