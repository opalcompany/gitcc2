"""The console bar's status buttons (CLAUDE.md §4.1): gitcc's data folder, https and
Hooks and LFS, always in sight, also with the console collapsed; the Data folder
dialog (CLAUDE.md §4.12). Split from window.py (refactoring R4).

This only shows https and hooks as on or off: what turning them on means, and the
dialogs that do it, are the window's (win/trust.py, CLAUDE.md §3).
"""

from __future__ import annotations

import os
from pathlib import Path

from gi.repository import Adw, Gtk, Pango

from gitcc import datadir, system
from gitcc.git import urls
from gitcc.settings import Settings
from gitcc.widgets import branch_style, dialogs


class ConsoleStatus:
    def __init__(self, window, settings: Settings):
        """`window`: MainWindow (dialogs' parent, toast, close)."""
        self._window = window
        self._settings = settings
        self._narrow = False
        # gitcc's own files (config.toml, settings.json, history without a repository):
        # where they are is always in sight, and can be changed (datadir.py, §4.12).
        self._data_button, data_box = self._status_switch("Data folder", None)
        self._data_caption = data_box.get_first_child()
        branch_style.accessible_label(self._data_button, "Data folder")
        self._data_button.connect("clicked", lambda *_: self._show_data_folder())
        self._data_icon = Gtk.Image(icon_name="drive-harddisk-symbolic")
        data_box.prepend(self._data_icon)
        self._data_label = Gtk.Label(ellipsize=Pango.EllipsizeMode.START, max_width_chars=26,
                                     css_classes=["monospace", "caption"])
        data_box.append(self._data_label)
        # What is off by default and can be turned on (CLAUDE.md §3): always in sight.
        self._https_button, https_box = self._status_switch("https", "win.https")
        self._https_state = Gtk.Label(css_classes=["caption-heading"])
        self._https_warn = Gtk.Image(icon_name="dialog-warning-symbolic", visible=False,
                                     css_classes=["warning"])
        https_box.prepend(self._https_warn)
        https_box.append(self._https_state)
        self._hooks_button, hooks_box = self._status_switch("Hooks and LFS", "win.hooks")
        self._hooks_state = Gtk.Label(css_classes=["caption-heading"])
        self._hooks_warn = Gtk.Image(icon_name="dialog-warning-symbolic", visible=False,
                                     css_classes=["warning"])
        hooks_box.prepend(self._hooks_warn)
        hooks_box.append(self._hooks_state)
        self.update_data_button()
        self.update_switches(None)

    @property
    def buttons(self) -> tuple[Gtk.Button, ...]:
        """Data folder, https, Hooks and LFS: in this order in the console bar."""
        return self._data_button, self._https_button, self._hooks_button

    def set_narrow(self, on: bool) -> None:
        """Narrow window (M8): icons only; the caller updates the switches next."""
        self._narrow = on
        self.update_data_button()

    @staticmethod
    def _status_switch(caption: str, action: str | None) -> tuple[Gtk.Button, Gtk.Box]:
        """A flat button "caption value" for the console bar: the value is appended by
        the caller."""
        button = Gtk.Button(css_classes=["flat"], valign=Gtk.Align.CENTER, action_name=action)
        box = Gtk.Box(spacing=6)
        box.append(Gtk.Label(label=caption, css_classes=["caption", "dim-label"]))
        button.set_child(box)
        return button, box

    @staticmethod
    def _show_on(state: Gtk.Label, icon: Gtk.Image, on: bool) -> None:
        """Something turned on that is off by default: warning color and icon
        (milestone 21)."""
        state.set_label("on" if on else "off")
        icon.set_visible(on)
        if on:
            state.add_css_class("warning")
        else:
            state.remove_css_class("warning")

    def update_switches(self, repo) -> None:
        """https (every repository) and hooks / Git LFS (`repo`, the open repository): on or off."""
        # Narrow window (M8): the words "on"/"off" go; what is on keeps its warning icon.
        self._https_state.set_visible(not self._narrow)
        self._hooks_state.set_visible(not self._narrow)
        https = urls.https_allowed()
        self._show_on(self._https_state, self._https_warn, https)
        self._https_button.set_tooltip_text(
            "https is allowed for every repository. Click to turn it off." if https else
            "Only SSH and local folders are used. Click to allow https.")
        if repo is None:
            self._hooks_state.set_label("–")
            self._hooks_state.remove_css_class("warning")
            self._hooks_warn.set_visible(False)
            self._hooks_button.set_tooltip_text("Hooks and LFS: open a repository first.")
            return
        on = repo.hooks_enabled
        self._show_on(self._hooks_state, self._hooks_warn, on)
        self._hooks_button.set_tooltip_text(
            f"Hooks and LFS run in {repo.name}. Click to review or turn them off." if on else
            f"No hook and no Git LFS transfer runs in {repo.name}. Click to review or turn them on.")

    def update_data_button(self, pending: Path | None = None) -> None:
        current = datadir.folder()
        problem = self._settings.save_error
        # Narrow window (M8): the icon only, the path in the tooltip.
        self._data_caption.set_visible(not self._narrow)
        self._data_label.set_visible(not self._narrow)
        self._data_icon.set_from_icon_name("dialog-warning-symbolic" if problem else "drive-harddisk-symbolic")
        if pending is not None and pending != current:
            self._data_label.set_label(f"{datadir.shown(pending)} (next start)")
        else:
            self._data_label.set_label(datadir.shown(current))
        tooltip = (f"gitcc's data folder: {current}\n"
                   "config.toml, settings.json and the history of commands run without a "
                   "repository. Click to open or change it.")
        if problem:
            tooltip += f"\n\nIt cannot be written: {problem}"
        self._data_button.set_tooltip_text(tooltip)

    def _show_data_folder(self) -> None:
        window = self._window
        current = datadir.folder()
        default = datadir.default_folder()
        files = [name for name in datadir.FILES if (current / name).exists()]
        body = (f"{current}\n\n"
                "gitcc keeps its own files here: config.toml (your preferences), settings.json "
                "(window, recent repositories, trusted settings, hooks), and the history of "
                "the commands run with no repository open. Each repository's own history stays "
                "in its .git folder.\n\n"
                f"Files now: {', '.join(files) if files else 'none yet'}.")
        if current != default:
            body += f"\n\nDefault folder: {default}"
        if self._settings.save_error:
            body += f"\n\nThis folder cannot be written: {self._settings.save_error}"
        actions = [("open", "Open folder", Adw.ResponseAppearance.DEFAULT)]
        if os.environ.get(datadir.ENV):
            body += f"\n\nSet by {datadir.ENV} in the environment: change it there."
        else:
            if current != default:
                actions.append(("default", "Use default", Adw.ResponseAppearance.DEFAULT))
            actions.append(("change", "Change…", Adw.ResponseAppearance.SUGGESTED))

        def chosen(response: str) -> None:
            if response == "open":
                system.open_path(window, current, window.toast)
            elif response == "default":
                self._move_data_folder(None)
            else:
                self._choose_data_folder()

        dialogs.choose(window, "Data folder", body, actions, chosen, cancel_label="Close")

    def _choose_data_folder(self) -> None:
        dialogs.choose_folder(self._window, "Choose gitcc's data folder", datadir.folder().parent,
                              self._move_data_folder)

    def _move_data_folder(self, target: Path | None) -> None:
        """Use `target` (None: the default) from the next start; the files are copied
        there when it has none of its own. Nothing is deleted."""
        window = self._window
        self._settings.save()  # the copy gets everything up to now
        try:
            copied = datadir.choose(target)
        except OSError as exc:
            window.toast(f"Cannot use that folder: {exc.strerror or exc}")
            return
        new = target.expanduser().absolute() if target else datadir.default_folder()
        self.update_data_button(pending=new)
        body = (f"From the next start, gitcc keeps its files in\n{new}\n\n"
                + (f"Copied there: {', '.join(copied)}. " if copied else "")
                + f"The files in {datadir.folder()} stay where they are: delete them yourself "
                  "if you no longer need them.")
        dialogs.confirm(window, "Data folder changed", body, ("quit", "Quit gitcc now"), window.close,
                        appearance=Adw.ResponseAppearance.DEFAULT, cancel_label="Later")
