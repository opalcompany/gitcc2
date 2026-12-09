"""The remote selection, offered wherever a remote is shown (remote box, Push page).

One selection per repository (`RepoState.selected_remote`, Repo.select_remote): a
choice made here or in the branch bar changes it on every page. The menu lists every
remote with its URL (credentials redacted, CLAUDE.md §3) and marks the selected one
and the ones whose protocol is not allowed.
"""

from __future__ import annotations

from gi.repository import Gio, GLib, Gtk

from gitcc.git.models import RepoState
from gitcc.git.runner import redact
from gitcc.git.urls import blocked_protocol


def remote_picker() -> Gtk.MenuButton:
    button = Gtk.MenuButton(icon_name="pan-down-symbolic", valign=Gtk.Align.CENTER,
                            tooltip_text="Choose the remote (for every page)", visible=False)
    button.add_css_class("flat")
    button.update_property([Gtk.AccessibleProperty.LABEL], ["Choose the remote"])
    return button


def update_group_remote_button(button: Gtk.MenuButton, choice, selected: str | None) -> None:
    """Group mode: the group's one remote choice (group_push.RemoteChoice), only the
    names every project has; the label is the chosen name."""
    key = (choice.common if choice else (), selected)
    if getattr(button, "_gitcc_key", None) != key:
        button._gitcc_key = key
        menu = Gio.Menu()
        for name in choice.common if choice else ():
            item = Gio.MenuItem.new(f"{'✓ ' if name == selected else ''}{name}", None)
            item.set_action_and_target_value("win.select-remote", GLib.Variant("s", name))
            menu.append_item(item)
        button.set_menu_model(menu)
    button.set_label(selected or "No common remote")
    button.set_sensitive(bool(choice and len(choice.common) > 1))


def missing_remotes_text(choice) -> str:
    """"Not offered, not in every project: nas (missing in website)", or ""."""
    missing = "; ".join(f"{name} (missing in {', '.join(labels)})" for name, labels in choice.missing) \
        if choice else ""
    return f"Not offered, not in every project: {missing}" if missing else ""


def update_remote_picker(button: Gtk.MenuButton, state: RepoState | None) -> None:
    """Shown only when there is more than one remote to choose from."""
    remotes = state.remotes if state is not None else ()
    button.set_visible(len(remotes) > 1)
    key = (tuple((r.name, r.fetch_url) for r in remotes), state.selected_remote if state else None)
    if getattr(button, "_gitcc_key", None) == key:
        return  # unchanged: keep the menu (it may be open)
    button._gitcc_key = key
    menu = Gio.Menu()
    for remote in remotes:
        url = redact(remote.fetch_url) if remote.fetch_url else "(no URL)"
        mark = "✓ " if state is not None and remote.name == state.selected_remote else ""
        blocked = " · protocol not allowed" if blocked_protocol(remote.fetch_url) else ""
        item = Gio.MenuItem.new(f"{mark}{remote.name}   {url}{blocked}", None)
        item.set_action_and_target_value("win.select-remote", GLib.Variant("s", remote.name))
        menu.append_item(item)
    button.set_menu_model(menu)
