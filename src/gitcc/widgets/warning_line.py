"""A one-line warning: the warning icon and its words, in the warning color (never
color alone, CLAUDE.md §4.11). Hidden while it has nothing to say."""

from __future__ import annotations

from gi.repository import Gtk


class WarningLine(Gtk.Box):
    __gtype_name__ = "GitccWarningLine"

    def __init__(self, text: str | None = None, caption: bool = True):
        super().__init__(spacing=6, css_classes=["warning"])
        self.append(Gtk.Image(icon_name="dialog-warning-symbolic"))
        self._label = Gtk.Label(xalign=0, wrap=True, css_classes=["caption"] if caption else [])
        self.append(self._label)
        self.set_text(text)

    def set_text(self, text: str | None) -> None:
        """Show `text`; None or "" hides the line."""
        self._label.set_label(text or "")
        self.set_visible(bool(text))
