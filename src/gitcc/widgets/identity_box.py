"""user.name/user.email with their scope: the left of the one-row context band
(milestone 29). See CLAUDE.md §4.3. The remote and its URLs, shown here until M29,
are on the remote chip (widgets/remote_chip.py); its warning on the band's line.
"""

from __future__ import annotations

from gi.repository import Gtk

from gitcc.git.models import ConfigValue, RepoState
from gitcc.widgets.branch_style import accessible_label
from gitcc.widgets.summaries import identity_scope


def _toggle_class(widget: Gtk.Widget, css_class: str, on: bool) -> None:
    if on:
        widget.add_css_class(css_class)
    else:
        widget.remove_css_class(css_class)


class IdentityBox(Gtk.Box):
    __gtype_name__ = "GitccIdentityBox"

    def __init__(self):
        # One framed box (milestone 21; one line since M29): who commits, in the theme
        # accent color; a warning border and icon when not set. Name in bold, email.
        super().__init__(spacing=8, valign=Gtk.Align.CENTER,
                         css_classes=["gitcc-frame", "gitcc-identity"])
        self._who = self
        self._who_icon = Gtk.Image(icon_name="avatar-default-symbolic")
        self.append(self._who_icon)
        self._name = Gtk.Label(xalign=0, selectable=True, ellipsize=3, css_classes=["heading"],
                               valign=Gtk.Align.BASELINE, max_width_chars=24)
        self.append(self._name)
        self._email = Gtk.Label(xalign=0, selectable=True, ellipsize=3, valign=Gtk.Align.BASELINE,
                                max_width_chars=32)
        self.append(self._email)
        self._scope = Gtk.Label(xalign=0, valign=Gtk.Align.BASELINE, css_classes=["caption", "caption-heading"])
        self.append(self._scope)
        # Name and email for this repository only (the window's dialog does the work).
        edit = Gtk.Button(icon_name="document-edit-symbolic", valign=Gtk.Align.CENTER,
                          action_name="win.edit-identity", css_classes=["flat"])
        accessible_label(edit, "Edit identity")
        self._edit = edit
        self.append(edit)
        self.update(None)

    def update(self, state: RepoState | None, group: bool = False) -> None:
        """`group`: the group's identity (M15, F), written into every project."""
        self._edit.set_tooltip_text("Set the name and email for every project of the group" if group
                                    else "Set the name and email for this repository only")
        if state is None:
            self._set_identity(None, None)
        else:
            self._set_identity(state.identity.name, state.identity.email)

    def _set_identity(self, name: ConfigValue | None, email: ConfigValue | None) -> None:
        self._scope.remove_css_class("warning")
        self._scope.remove_css_class("accent")
        missing = name is None or email is None
        # Not set: warning border and icon instead of the accent color (milestone 21).
        _toggle_class(self._who, "gitcc-identity", not missing)
        _toggle_class(self._who, "gitcc-warning", missing)
        self._who_icon.set_from_icon_name("dialog-warning-symbolic" if missing else "avatar-default-symbolic")
        if missing:
            self._scope.set_label("not set")
            self._scope.add_css_class("warning")
        else:
            scope = name.scope if name.scope == email.scope else f"{name.scope}/{email.scope}"
            self._scope.set_label(identity_scope(name, email))
            if "local" in scope:
                self._scope.add_css_class("accent")
        self._name.set_label(name.value if name else "No user.name")
        self._email.set_label(email.value if email else "No user.email")
        tooltip = "\n".join(
            f"{key}: {value.value} ({value.scope}, {value.origin})"
            for key, value in (("user.name", name), ("user.email", email))
            if value
        )
        self._name.set_tooltip_text(tooltip or "Identity not configured")
        self._email.set_tooltip_text(tooltip or "Identity not configured")
