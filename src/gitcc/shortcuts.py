"""Keyboard shortcuts: one list for the accelerators (main.py) and the shortcuts
window (Ctrl+?, milestone 22, F17, mockup M10), so the two cannot drift apart.

`<Primary>` is Ctrl on Linux and ⌘ on macOS (CLAUDE.md §4.14). No GTK here: the
tests run without a display.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Shortcut:
    group: str
    title: str
    accels: tuple[str, ...]
    action: str | None  # detailed action name; None: handled by a page itself


SHORTCUTS: tuple[Shortcut, ...] = (
    Shortcut("General", "Open repository", ("<Primary>o",), "win.open"),
    Shortcut("General", "Open a folder's repositories as a group", ("<Primary><Shift>o",), "win.open-group"),
    Shortcut("General", "Search repositories", ("<Primary>k",), "win.search-repos"),
    Shortcut("General", "Show or hide the sidebar", ("F9",), "win.toggle-sidebar"),
    Shortcut("General", "Refresh", ("<Primary>r", "F5"), "win.refresh"),
    Shortcut("General", "Show or hide the console", ("<Primary>grave",), "win.toggle-console"),
    Shortcut("General", "Search the console", ("<Primary>f",), "win.console-search"),
    Shortcut("General", "Keyboard shortcuts", ("<Primary>question",), "win.shortcuts"),
    Shortcut("General", "Quit", ("<Primary>q",), "app.quit"),
    Shortcut("Pages", "Workspace", ("<Alt>1",), "win.page::workspace"),
    Shortcut("Pages", "Push", ("<Alt>2",), "win.page::push"),
    Shortcut("Pages", "Branches", ("<Alt>3",), "win.page::branches"),
    Shortcut("Pages", "Pipelines", ("<Alt>4",), "win.page::pipelines"),
    Shortcut("Pages", "Repository", ("<Alt>5",), "win.page::repository"),
    Shortcut("Pages", "Init", ("<Alt>6",), "win.page::init"),
    # The panel with the focus (owner, 2026-12-19; widgets/zoom.KEYS, zoom_control).
    Shortcut("Panels", "Larger text in the panel", ("<Primary>plus",), None),
    Shortcut("Panels", "Smaller text in the panel", ("<Primary>minus",), None),
    Shortcut("Panels", "Text back to 100%", ("<Primary>0",), None),
    Shortcut("Commit", "Commit", ("<Primary>Return",), None),
    Shortcut("Commit", "Write the commit message", ("<Primary>l",), "win.focus-message"),
    Shortcut("Sync", "Fetch", ("<Primary><Shift>f",), "win.fetch"),
    Shortcut("Sync", "Pull", ("<Primary><Shift>l",), "win.pull"),
    Shortcut("Sync", "Push…", ("<Primary><Shift>p",), "win.push"),
)


def accelerators() -> dict[str, list[str]]:
    """Detailed action name -> accelerators, for Gtk.Application.set_accels_for_action."""
    return {s.action: list(s.accels) for s in SHORTCUTS if s.action}


def groups() -> list[tuple[str, list[Shortcut]]]:
    """The shortcuts by group, in the order of the list."""
    result: dict[str, list[Shortcut]] = {}
    for shortcut in SHORTCUTS:
        result.setdefault(shortcut.group, []).append(shortcut)
    return list(result.items())
