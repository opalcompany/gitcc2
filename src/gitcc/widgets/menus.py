"""Context menus (right click, Shift+F10, the Menu key). See CLAUDE.md §4.16."""

from __future__ import annotations

from gi.repository import Gdk, Gio, GLib, Gtk


def popup_menu_at(widget: Gtk.Widget, model: Gio.MenuModel, x: float, y: float) -> Gtk.PopoverMenu:
    """Open `model` as a context menu pointing at (x, y) of `widget`, without the
    arrow; the popover is removed from `widget` once closed."""
    popover = Gtk.PopoverMenu.new_from_model(model)
    popover.set_has_arrow(False)
    popover.set_parent(widget)
    rect = Gdk.Rectangle()
    rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
    popover.set_pointing_to(rect)
    popover.connect("closed", lambda p: GLib.idle_add(p.unparent))
    popover.popup()
    return popover
