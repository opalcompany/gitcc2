"""The context band under the header bar (CLAUDE.md §4.1–§4.3, §4.15), in one row
since milestone 29 (owner, 2026-12-13): **left** the identity, **center** local
branch → remote → remote branch (the branch bar, or the group's bar in group mode).
A remote warning (blocked protocol, misleading URL, credentials) is a line of its own
under the row: seen, never only inside the remote chip's popover (§3). A narrow
window gets two rows again (identity, then branches). Its own shade, edge to edge
(branch_style.BARS_CSS, milestone 21).

The window keeps its signal handlers: it connects to the parts directly.
"""

from __future__ import annotations

from gi.repository import Gtk

from gitcc.git.models import RepoState
from gitcc.widgets import branch_style, layout, summaries
from gitcc.widgets.band_text import RemoteWarning, remote_warning, shown_remote
from gitcc.widgets.branch_bar import BranchBar
from gitcc.widgets.group_bar import GroupBar
from gitcc.widgets.identity_box import IdentityBox


class ContextBand(Gtk.Box):
    __gtype_name__ = "GitccContextBand"

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER,
                         css_classes=[branch_style.CONTEXT_BAND])
        self.branch_bar = BranchBar()
        # Group mode (M15): the group's branch, its remote and counts per project.
        self.group_bar = GroupBar()
        self.group_bar.set_visible(False)
        self.identity_box = IdentityBox()
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER,
                        margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                        margin_top=layout.INNER, margin_bottom=layout.GAP)
        self._row = Gtk.Box(spacing=layout.GAP)
        # The sentence's start (owner, 2026-12-15): "Committing as [identity] on
        # [develop ▾] …" (branch_bar.py goes on).
        self._identity = Gtk.Box(spacing=layout.INNER)
        self._identity.append(Gtk.Label(label="Committing as", valign=Gtk.Align.CENTER,
                                        css_classes=["dim-label"]))
        self._identity.append(self.identity_box)
        self._row.append(self._identity)
        self.branch_bar.set_hexpand(True)
        self.group_bar.set_hexpand(True)
        self._row.append(self.branch_bar)
        self._row.append(self.group_bar)
        inner.append(self._row)
        # Blocked transport or credentials in a URL (CLAUDE.md §3).
        self._warning = Gtk.Box(spacing=6, visible=False, css_classes=["warning"])
        self._warning.append(Gtk.Image(icon_name="dialog-warning-symbolic"))
        self._warning_label = Gtk.Label(xalign=0, wrap=True, css_classes=["caption"])
        self._warning.append(self._warning_label)
        inner.append(self._warning)
        self.append(inner)

    def update(self, state: RepoState | None) -> None:
        """One repository: identity, branch bar with the remote chip, warning line."""
        warning = remote_warning(shown_remote(state))
        self.identity_box.update(state)
        self.branch_bar.update(state, warning is not None)
        self._set_warning(warning)

    def update_group(self, identity_state: RepoState, group, alert: str | None,
                     remote: summaries.GroupRemote) -> None:
        """Group mode: the group's identity (F) and the group's bar; a warning names
        the projects (summaries.group_remote_summary)."""
        self.identity_box.update(identity_state, group=True)
        self.group_bar.update(group, alert, remote)
        self._set_warning(RemoteWarning(remote.warning, remote.advice or "") if remote.warning else None)

    def _set_warning(self, warning: RemoteWarning | None) -> None:
        self._warning.set_visible(warning is not None)
        self._warning_label.set_label(warning.line if warning else "")
        self._warning.set_tooltip_text(warning.advice if warning else None)

    def set_narrow(self, on: bool) -> None:
        """Narrow window (milestone 21; M29): identity, then branches; the branch bar
        takes two rows."""
        self._row.set_orientation(Gtk.Orientation.VERTICAL if on else Gtk.Orientation.HORIZONTAL)
        self._row.set_spacing(layout.INNER if on else layout.GAP)
        self._identity.set_halign(Gtk.Align.START if on else Gtk.Align.FILL)
        self.branch_bar.set_narrow(on)
