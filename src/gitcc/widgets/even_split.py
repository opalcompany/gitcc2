"""Two panels half and half at the start (owner, 2026-12-19: on Workspace and Push
the right panel was much wider than the left).

The divider goes to the middle the first time the panes have a real size, and
again when the page switches between side by side and stacked (narrow window).
After that GTK keeps it in proportion when the window is resized (both children
resize), and wherever the user drags it, it stays: nothing is remembered between
runs.
"""

from __future__ import annotations

from gi.repository import GLib, Gtk

from gitcc.widgets.layout import half_position


def even_split(paned: Gtk.Paned) -> None:
    """Put `paned`'s divider in the middle once it has a size (and after each
    change of orientation)."""
    state = {"pending": True, "idle": 0}

    def center() -> bool:
        state["idle"] = 0
        horizontal = paned.get_orientation() == Gtk.Orientation.HORIZONTAL
        size = paned.get_width() if horizontal else paned.get_height()
        if size <= 1:
            return GLib.SOURCE_REMOVE  # not allocated yet: max-position will change again
        state["pending"] = False
        paned.set_position(half_position(size, paned.get_property("min-position"),
                                         paned.get_property("max-position")))
        return GLib.SOURCE_REMOVE

    def on_size(*_args) -> None:
        # Not inside the allocation that notified: after it, once.
        if state["pending"] and not state["idle"]:
            state["idle"] = GLib.idle_add(center)

    def on_orientation(*_args) -> None:
        state["pending"] = True
        on_size()

    paned.connect("notify::max-position", on_size)
    paned.connect("notify::orientation", on_orientation)
