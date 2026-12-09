"""A page body that can give way to a message or a loading spinner. See CLAUDE.md
§4.16 (empty states say what to do next, with its button; loading shows a spinner
after 300 ms).

Children: "body", "message" (an Adw.StatusPage with an optional button) and, with a
`loading_title`, "loading". Pages may add their own children (add_named).
"""

from __future__ import annotations

from gi.repository import Adw, GLib, Gtk

# A spinner only when loading takes longer than this (milestone 22, F7).
LOADING_DELAY_MS = 300


def set_status(page: Adw.StatusPage, title: str, description: str) -> None:
    """A status page's text. The description is plain text, escaped here: a path,
    a rule or a git message may hold "<" or "&", which would break the markup."""
    page.set_title(title)
    page.set_description(GLib.markup_escape_text(description))


class StatusStack(Gtk.Stack):
    __gtype_name__ = "GitccStatusStack"

    def __init__(self, body: Gtk.Widget, icon_name: str, loading_title: str | None = None,
                 compact: bool = True):
        super().__init__(vexpand=True)
        self.add_named(body, "body")
        self._message = Adw.StatusPage(icon_name=icon_name, vexpand=True)
        # The step that solves the situation, when there is one (F2, F8).
        self._button = Gtk.Button(halign=Gtk.Align.CENTER, visible=False, css_classes=["pill", "suggested-action"])
        self._message.set_child(self._button)
        self.add_named(self._message, "message")
        if loading_title is not None:
            loading = Adw.StatusPage(title=loading_title, vexpand=True,
                                     child=Gtk.Spinner(spinning=True, halign=Gtk.Align.CENTER))
            self.add_named(loading, "loading")
            if compact:
                loading.add_css_class("compact")
        if compact:
            self._message.add_css_class("compact")
        self._timer = 0

    def show_body(self) -> None:
        self.stop_loading()
        self.set_visible_child_name("body")

    def show_message(self, title: str, description: str, button: str | None = None,
                     action: str | None = None) -> None:
        """`description` is plain text (escaped here: paths and git messages may hold
        "<" or "&"). `button` runs the action `action`."""
        self.stop_loading()
        set_status(self._message, title, description)
        self._button.set_visible(button is not None)
        if button is not None:
            self._button.set_label(button)
            self._button.set_action_name(action)
        self.set_visible_child_name("message")

    def focus_button(self) -> None:
        """Initial focus on the message's button, when it has one (F18)."""
        if self.get_visible_child_name() == "message" and self._button.get_visible():
            self._button.grab_focus()

    def loading_soon(self) -> None:
        """Show the spinner if nothing else is shown within LOADING_DELAY_MS."""
        if not self._timer and self.get_visible_child_name() != "loading":
            self._timer = GLib.timeout_add(LOADING_DELAY_MS, self._show_loading)

    def stop_loading(self) -> None:
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0

    def _show_loading(self) -> bool:
        self._timer = 0
        self.set_visible_child_name("loading")
        return GLib.SOURCE_REMOVE
