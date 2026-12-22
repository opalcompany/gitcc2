"""The "Delete a branch…" button, one repository and group mode: on the Repository
page since 2026-12-22 (owner: deleting moved there from the Branches page, where it
sat under the panels; owner 2026-12-09: never a ⋮ in the current branch's header,
where it read as deleting the current branch). It lists the local branches that
can go; the window confirms (win.delete-branch).
"""

from __future__ import annotations

from collections.abc import Sequence

from gi.repository import Gio, GLib, Gtk

LABEL = "Delete a branch…"


def delete_menu_button(tooltip: str) -> Gtk.MenuButton:
    button = Gtk.MenuButton(label=LABEL, tooltip_text=tooltip)
    button.update_property([Gtk.AccessibleProperty.LABEL], [LABEL])
    return button


def delete_menu(deletable: Sequence[str], empty: str) -> Gio.Menu:
    """One item per branch that can go (win.delete-branch asks first), or `empty`
    (insensitive) when none can."""
    menu = Gio.Menu()
    for name in deletable:
        item = Gio.MenuItem.new(f"{name}…", None)
        item.set_action_and_target_value("win.delete-branch", GLib.Variant("s", name))
        menu.append_item(item)
    if not deletable:
        menu.append(empty, None)
    return menu
