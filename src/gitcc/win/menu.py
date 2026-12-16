"""The main menu and its neighbours: open a repository, clear the command history,
the configuration file (CLAUDE.md §4.12), About, the shortcuts window, the sidebar
search. Moved verbatim from window.py (refactoring R4)."""

from __future__ import annotations

from gi.repository import Adw, Gtk

from gitcc import APP_NAME, config, shortcuts, system
from gitcc.widgets import branch_style, dialogs


class MenuMixin:
    """Uses: repo, toast, open_repository, _history, _console, _groups, _split,
    _sidebar_list, _branch_bar, _close_sidebar_overlay, _apply_sidebar_width,
    _update_recent_menu."""

    def _show_shortcuts(self) -> None:
        """Gtk.ShortcutsWindow (GTK 4.14; Adw.ShortcutsDialog needs libadwaita 1.8),
        built from shortcuts.SHORTCUTS, the same list main.py registers."""
        window = Gtk.ShortcutsWindow(transient_for=self, modal=True)
        section = Gtk.ShortcutsSection(section_name="main", visible=True)
        for title, items in shortcuts.groups():
            group = Gtk.ShortcutsGroup(title=title, visible=True)
            for item in items:
                group.add_shortcut(Gtk.ShortcutsShortcut(title=item.title, accelerator=" ".join(item.accels),
                                                         visible=True))
            section.add_group(group)
        window.add_section(section)
        window.present()

    def _search_repos(self) -> None:
        """Ctrl+K: show the sidebar and its search field (M2)."""
        self._split.set_show_sidebar(True)
        self._sidebar_list.toggle_search(True)

    def _choose_folder(self) -> None:
        self._close_sidebar_overlay()
        start = self.repo.root.parent if self.repo else None
        dialogs.choose_folder(self, "Open repository", start, self.open_repository)

    def _confirm_clear_history(self) -> None:
        where = self.repo.name if self.repo else "the global history"

        def clear() -> None:
            self._history.clear()
            self._console.load_history([])
            self.toast("Command history cleared")

        dialogs.confirm(self, "Clear command history?",
                        f"All saved commands of {where} will be deleted. This cannot be undone.",
                        ("clear", "Clear history"), clear)

    # -- configuration file (CLAUDE.md §4.12) -----------------------------------------

    def _open_config(self) -> None:
        path = config.config_path()
        config.write_template(path)  # deleted since the start: write the template again
        system.open_path(self, path, self.toast)

    def _reload_config(self) -> None:
        """Apply config.toml without restarting. Limits and thresholds are read when
        used; what is already on screen is updated here."""
        problems = config.reload()
        branch_style.refresh()
        self._apply_sidebar_width()
        self._console.apply_config()
        self._branch_bar.apply_config()
        self._update_recent_menu()  # also redraws the group dots
        if problems or self._groups.unknown_colors(config.current().group_palette()):
            self.report_config_problems(problems)
        else:
            self.toast("Configuration reloaded")

    def report_config_problems(self, problems: list[config.Problem]) -> None:
        """One toast naming the keys; the details in a dialog on click. Groups whose
        color is not in [colors.groups] are reported here too (CLAUDE.md §4.13)."""
        problems = [*problems, *self._groups.unknown_colors(config.current().group_palette())]
        if not problems:
            return
        keys = ", ".join(dict.fromkeys(p.key for p in problems))
        self.toast(f"Problems in config.toml: {keys}", "Details", on_click=lambda: self._show_config_problems(problems))

    def _show_config_problems(self, problems: list[config.Problem]) -> None:
        listing = "\n".join(f"• {p}" for p in problems)
        dialogs.confirm(
            self, "Problems in the configuration file",
            (f"{config.config_path()}\n\n{listing}\n\n"
             "Fix the file, then use Menu → Reload configuration."),
            ("open", "Open file"), self._open_config,
            appearance=Adw.ResponseAppearance.DEFAULT, default_action=True, cancel_label="Close")

    def _show_about(self) -> None:
        about = Adw.AboutDialog(
            application_name=APP_NAME,
            application_icon="folder-symbolic",
            version="0.1.0",
            comments="A lightweight Git client that acts on folders, not just files.",
            license_type=Gtk.License.GPL_3_0,
        )
        about.present(self)
