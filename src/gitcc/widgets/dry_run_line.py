"""The dry-run line of every merge and cherry-pick (Branches page, group Branches
view, the explorer's Pick commits, the group cherry-pick): a spinner while it runs,
then an icon and neutral text. Only the icon carries a color (warning, error), never
the success green, which could be confused with a branch color (CLAUDE.md §4.6,
§4.11)."""

from __future__ import annotations

from gi.repository import Gtk

from gitcc.git.merge import Badge


class DryRunLine(Gtk.Box):
    __gtype_name__ = "GitccDryRunLine"

    def __init__(self, caption: bool = True, selectable: bool = False):
        super().__init__(spacing=6)
        self._spinner = Gtk.Spinner(visible=False, valign=Gtk.Align.START)
        self.append(self._spinner)
        self._icon = Gtk.Image(visible=False, valign=Gtk.Align.START)
        self.append(self._icon)
        self._label = Gtk.Label(xalign=0, wrap=True, selectable=selectable,
                                css_classes=["caption"] if caption else [])
        self.append(self._label)
        self.set_text("")

    def set_text(self, text: str, badge: Badge | None = None, running: bool = False) -> None:
        """Any text: a refusal, several projects' results on their own lines, or ""."""
        self._spinner.set_visible(running)
        self._spinner.set_spinning(running)
        self._label.set_label(text)
        self._label.set_visible(bool(text))
        self._icon.set_visible(badge is not None)
        for css in ("warning", "error"):
            self._icon.remove_css_class(css)
        if badge is not None:
            self._icon.set_from_icon_name(badge.value)
            if badge is Badge.WARNING:
                self._icon.add_css_class("warning")
            elif badge is Badge.ERROR:
                self._icon.add_css_class("error")

    def set_running(self, text: str = "dry run…") -> None:
        self.set_text(text, running=True)

    def set_failed(self, error: str) -> None:
        self.set_text(f"dry run failed: {error}", Badge.ERROR)

    def set_verdict(self, text: str, badge: Badge | None = None) -> None:
        """"dry run: no conflicts expected" from a verdict's "No conflicts expected"."""
        self.set_text(f"dry run: {text[:1].lower()}{text[1:]}", badge)
