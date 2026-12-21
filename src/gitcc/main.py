"""Application entry point. See CLAUDE.md §6.

`gitcc [path]` opens the repository at `path`; without a path the last repository
is reopened, or the Init page is shown when there is none.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.events import GLibEventLoopPolicy  # noqa: E402
from gi.repository import Adw, Gdk, Gio, Gtk  # noqa: E402

from gitcc import APP_ID, config, datadir, shortcuts, system  # noqa: E402
from gitcc.git.runner import GitRunner  # noqa: E402
from gitcc.settings import Settings  # noqa: E402
from gitcc.widgets import branch_style  # noqa: E402

ICONS_DIR = Path(__file__).parent / "data" / "icons"


class GitccApplication(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN)
        # gitcc's own files live in its data folder, never in ~/.config (datadir.py).
        folder_problem = []
        try:
            datadir.ensure(datadir.folder())
        except OSError as exc:
            folder_problem = [config.Problem(
                "data folder", f"{datadir.folder()} cannot be created or written ({exc.strerror}): "
                               "settings and history are not saved. Choose another folder with "
                               "\"Data folder\" in the console bar.")]
        if system.on_windows_drive(datadir.folder()):  # WSL (owner, 2026-12-19)
            folder_problem.append(config.Problem("data folder",
                                                 f"{datadir.folder()} {system.WINDOWS_DRIVE_DATA}"))
        self.settings = Settings()
        self.runner = GitRunner()
        self._window = None
        # First start: write the commented template, so every option is discoverable.
        config.write_template(config.config_path())
        self.config_problems = folder_problem + config.reload()  # shown by the window once it exists

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(str(ICONS_DIR))
        # Owner's rule (milestone 24 audit, M3): nothing written outside the data folder.
        # The file dialogs would otherwise add every folder opened to GNOME's list of
        # recent files (~/.local/share/recently-used.xbel).
        settings = Gtk.Settings.get_default()
        if settings is not None and settings.find_property("gtk-recent-files-enabled") is not None:
            settings.set_property("gtk-recent-files-enabled", False)
        branch_style.install()
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda *_: self.quit())
        self.add_action(quit_action)
        # One list for the accelerators and the shortcuts window (shortcuts.py).
        for action, accels in shortcuts.accelerators().items():
            self.set_accels_for_action(action, accels)

    def _get_window(self):
        if self._window is None:
            from gitcc.window import MainWindow

            self._window = MainWindow(self, self.settings, self.runner)
            self._window.report_config_problems(self.config_problems)
        return self._window

    def do_activate(self) -> None:
        window = self._get_window()
        window.present()
        last = self.settings.get("last_repo")
        if window.repo is None and last and Path(last).is_dir():
            window.open_repository(last)

    def do_open(self, files, _n_files, _hint) -> None:
        window = self._get_window()
        window.present()
        if files and files[0].get_path():
            window.open_repository(files[0].get_path())


def main() -> int:
    # Let asyncio coroutines run on the GLib main loop (PyGObject >= 3.50).
    asyncio.set_event_loop_policy(GLibEventLoopPolicy())
    return GitccApplication().run(sys.argv)