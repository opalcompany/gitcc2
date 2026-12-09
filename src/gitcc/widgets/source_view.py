"""GtkSourceView helpers shared by the diff pane and the explorer's file view.

GtkSourceView 5 is checked before the window opens (selfcheck.py, CLAUDE.md §4.14).
"""

from __future__ import annotations

import gi

gi.require_version("GtkSource", "5")
from gi.repository import Adw, Gtk, GtkSource  # noqa: E402

from gitcc.widgets.status_stack import set_status  # noqa: E402

GtkSource.init()


def displayable(text: str) -> str:
    """Git output is decoded with surrogateescape (non-UTF-8 file contents);
    GTK only accepts valid UTF-8, so undecodable bytes become U+FFFD."""
    return text.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def follow_scheme(*buffers: GtkSource.Buffer) -> None:
    """Color `buffers` with the Adwaita source scheme of the current light or dark
    mode, now and whenever the mode changes."""
    def apply(*_args) -> None:
        dark = Adw.StyleManager.get_default().get_dark()
        scheme = GtkSource.StyleSchemeManager.get_default().get_scheme("Adwaita-dark" if dark else "Adwaita")
        if scheme:
            for buffer in buffers:
                buffer.set_style_scheme(scheme)

    Adw.StyleManager.get_default().connect("notify::dark", apply)
    apply()


class ContentView(Gtk.Stack):
    """A file's stored content, read-only, highlighted by its name when GtkSourceView
    knows the language; a message for binary or large files (explorer, M24)."""

    __gtype_name__ = "GitccContentView"

    def __init__(self):
        super().__init__(vexpand=True, hexpand=True)
        self._status = Adw.StatusPage(icon_name="text-x-generic-symbolic", css_classes=["compact"])
        self.add_named(self._status, "message")
        self._buffer = GtkSource.Buffer()
        view = GtkSource.View(buffer=self._buffer, editable=False, cursor_visible=False, monospace=True,
                              show_line_numbers=True, top_margin=4, bottom_margin=8, left_margin=4)
        self._scroller = Gtk.ScrolledWindow(child=view)
        self.add_named(self._scroller, "text")
        follow_scheme(self._buffer)

    def show_message(self, title: str, description: str = "") -> None:
        set_status(self._status, title, description)
        self.set_visible_child_name("message")

    def show_text(self, path: str, text: str) -> None:
        language = GtkSource.LanguageManager.get_default().guess_language(path, None)
        self._buffer.set_language(language)
        self._buffer.set_highlight_syntax(language is not None)
        self._buffer.set_text(displayable(text))
        self._scroller.get_vadjustment().set_value(0)
        self.set_visible_child_name("text")
