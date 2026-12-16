"""Project chips of group mode (M19): "Projects: [app] [api] [web]", toggles saying
whose commits a list shows. Used by the explorer in group mode (explorer step B);
the Branches and Workspace pages follow the window's project filter instead (owner,
2026-12-08; the sidebar's rows since M28, repo_list.py).

The chips wrap onto more lines (a WrapBox): in one row, a large group asked the
window for thousands of pixels ("AdwToastOverlay exceeds GitccMainWindow width",
owner 2026-12-08), also from a page not shown (the pages share one width).
"""

from __future__ import annotations

from collections.abc import Sequence

from gi.repository import GObject, Gtk

from gitcc.widgets.wrap_box import WrapBox


class ProjectChips(Gtk.Box):
    """Emits "changed" when a chip is toggled; `shown` is the set of projects shown,
    None when all are."""

    __gtype_name__ = "GitccProjectChips"

    __gsignals__ = {"changed": (GObject.SignalFlags.RUN_FIRST, None, ())}

    def __init__(self, **kwargs):
        super().__init__(spacing=6, **kwargs)
        self._buttons: dict[str, Gtk.ToggleButton] = {}
        self._caption = Gtk.Label(label="Projects:", valign=Gtk.Align.START, margin_top=6,
                                  css_classes=["caption", "dim-label"], visible=False)
        self._flow = WrapBox(spacing=6, row_spacing=4, hexpand=True)
        self.append(self._caption)
        self.append(self._flow)

    def set_projects(self, labels: Sequence[str], what: str = "commits", shown: set[str] | None = None) -> None:
        """New chips, on for the projects in `shown` (None: all; the explorer starts
        as the window's project filter); `what` the list shows, for the tooltips."""
        self._flow.remove_all()
        self._buttons = {}
        self._caption.set_visible(bool(labels))
        for label in labels:
            button = Gtk.ToggleButton(label=label, active=shown is None or label in shown,
                                      tooltip_text=f"Show {label}'s {what}")
            button.connect("toggled", lambda *_: self.emit("changed"))
            self._flow.append(button)
            self._buttons[label] = button

    @property
    def shown(self) -> set[str] | None:
        shown = {label for label, button in self._buttons.items() if button.get_active()}
        return None if len(shown) == len(self._buttons) else shown
