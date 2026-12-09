"""user.name/user.email with their scope, remote name and exact URL. See CLAUDE.md §4.3."""

from __future__ import annotations

from gi.repository import Gdk, Gio, GLib, Gtk

from gitcc.git.models import ConfigValue, RemoteInfo, RepoState
from gitcc.git.runner import redact
from gitcc.git.urls import AMBIGUOUS, CREDENTIALS_ADVICE, blocked_message, blocked_protocol, has_credentials
from gitcc.widgets import summaries
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.branch_style import accessible_label, set_tint
from gitcc.widgets.remote_picker import remote_picker, update_remote_picker

_SCOPE_LABELS = {
    "local": "repo config",
    "worktree": "worktree config",
    "global": "global",
    "system": "system",
    "command": "command line",
}


def _caption(text: str = "") -> Gtk.Label:
    label = Gtk.Label(label=text, xalign=0)
    label.add_css_class("caption")
    return label


def _toggle_class(widget: Gtk.Widget, css_class: str, on: bool) -> None:
    if on:
        widget.add_css_class(css_class)
    else:
        widget.remove_css_class(css_class)


class IdentityBox(Gtk.Box):
    __gtype_name__ = "GitccIdentityBox"

    def __init__(self):
        # Two framed boxes side by side (milestone 21): who commits (theme accent
        # color) and where things go (remote color); a warning border when something
        # needs a look. Names in bold, email and URL in full.
        super().__init__(spacing=12)

        # -- identity -----------------------------------------------------------
        self._who = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER,
                            css_classes=["gitcc-frame", "gitcc-identity"])
        self._who_icon = Gtk.Image(icon_name="avatar-default-symbolic")
        self._who.append(self._who_icon)
        self._name = Gtk.Label(xalign=0, selectable=True, ellipsize=3, css_classes=["heading"],
                               valign=Gtk.Align.BASELINE)
        self._who.append(self._name)
        self._email = Gtk.Label(xalign=0, selectable=True, ellipsize=3, valign=Gtk.Align.BASELINE)
        self._who.append(self._email)
        self._scope = _caption()
        self._scope.set_valign(Gtk.Align.BASELINE)
        self._scope.add_css_class("caption-heading")
        self._who.append(self._scope)
        # Name and email for this repository only (the window's dialog does the work).
        edit = Gtk.Button(icon_name="document-edit-symbolic", valign=Gtk.Align.CENTER,
                          action_name="win.edit-identity",
                          tooltip_text="Set the name and email for this repository only")
        edit.add_css_class("flat")
        accessible_label(edit, "Edit identity")
        self._edit = edit
        self._who.append(edit)
        self.append(self._who)

        # -- remote ---------------------------------------------------------------
        where = Gtk.Box(spacing=8, hexpand=True, valign=Gtk.Align.CENTER,
                        css_classes=["gitcc-frame", BranchKind.REMOTE.css_class])
        # Tinted in the remote color: where things go (milestone 22, M1); a warning
        # replaces the tint (branch_css).
        set_tint(where, BranchKind.REMOTE)
        self._where = where
        # Icon, remote name and URL on one row, aligned on the text baseline (bold and
        # monospace text have different heights); the warning line goes below.
        lines = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER)
        top = Gtk.Box(spacing=8)
        top.append(Gtk.Image(icon_name="network-server-symbolic", valign=Gtk.Align.CENTER))
        self._remote_name = Gtk.Label(xalign=0, valign=Gtk.Align.BASELINE, css_classes=["heading"])
        top.append(self._remote_name)
        # The remote selection (the same as the branch bar's and the Push page's).
        self._picker = remote_picker()
        top.append(self._picker)
        self._url = Gtk.Label(xalign=0, selectable=True, ellipsize=2,  # MIDDLE
                              hexpand=True, valign=Gtk.Align.BASELINE)
        self._url.add_css_class("monospace")
        top.append(self._url)
        lines.append(top)
        # Blocked transport or credentials in the URL (CLAUDE.md §3).
        self._warning = Gtk.Box(spacing=6, visible=False)
        self._warning.append(Gtk.Image(icon_name="dialog-warning-symbolic"))
        self._warning_label = _caption()
        self._warning_label.set_wrap(True)
        self._warning.append(self._warning_label)
        self._warning.add_css_class("warning")
        lines.append(self._warning)
        where.append(lines)
        self._copy = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER)
        self._copy.add_css_class("flat")
        self._copy.set_tooltip_text("Copy URL")
        accessible_label(self._copy, "Copy URL")
        self._copy.connect("clicked", self._on_copy)
        where.append(self._copy)
        # Group mode: one line ("10 projects"), every URL in this popover (owner,
        # 2026-12-03: a URL per project at the top of the window takes too much room).
        self._group_urls = Gtk.Label(xalign=0, yalign=0, selectable=True, css_classes=["monospace"])
        self._group_urls_button = Gtk.MenuButton(
            label="URLs", valign=Gtk.Align.CENTER, visible=False, tooltip_text="The URL of every project",
            popover=Gtk.Popover(child=Gtk.ScrolledWindow(
                child=self._group_urls, max_content_height=360, max_content_width=900,
                propagate_natural_height=True, propagate_natural_width=True)))
        where.append(self._group_urls_button)
        # Manage remotes: add one more, or remove one (window actions do the work).
        self._menu_names: list[str] | None = None
        self._remotes_menu = Gio.Menu()
        self._remotes_button = Gtk.MenuButton(icon_name="view-more-symbolic", valign=Gtk.Align.CENTER,
                                              menu_model=self._remotes_menu)
        self._remotes_button.add_css_class("flat")
        self._remotes_button.set_tooltip_text("Add or remove remotes")
        accessible_label(self._remotes_button, "Add or remove remotes")
        where.append(self._remotes_button)
        self.append(where)

        self.update(None)

    def update_group(self, identity_state: RepoState, remote: str | None,
                     projects: list[tuple[str, RemoteInfo | None]]) -> None:
        """Group mode (M15): the group's identity (F) and the group's remote on one line
        ("origin · 10 projects"); every project's URL in the "URLs" popover (credentials
        redacted). A blocked protocol or credentials in any URL is a warning naming the
        projects. Adding or removing remotes stays per project (Project mode); the
        remote is chosen in the group's bar."""
        self._edit.set_tooltip_text("Set the name and email for every project of the group")
        self._set_identity(identity_state.identity.name, identity_state.identity.email)
        self._picker.set_visible(False)
        self._remotes_button.set_visible(False)
        self._copy.set_visible(False)
        self._remote_name.set_label(remote or "No common remote")
        summary = summaries.group_remote_summary(projects, remote)
        self._url.set_label(summary.line)
        self._url.set_tooltip_text(summary.line)
        self._group_urls.set_label("\n".join(summary.urls))
        self._group_urls_button.set_visible(True)
        self._warning.set_visible(summary.warning is not None)
        self._warning_label.set_label(summary.warning or "")
        self._warning.set_tooltip_text(summary.advice)
        _toggle_class(self._where, "gitcc-warning", summary.warning is not None)

    def update(self, state: RepoState | None) -> None:
        self._edit.set_tooltip_text("Set the name and email for this repository only")
        self._group_urls_button.set_visible(False)
        self._update_remotes_menu(state)
        if state is None:
            self._set_identity(None, None)
            self._set_remote(None, None, ())
            update_remote_picker(self._picker, None)
            return
        self._set_identity(state.identity.name, state.identity.email)
        update_remote_picker(self._picker, state)
        remote_name = state.selected_remote
        if remote_name is None and state.remotes:
            remote_name = state.remotes[0].name
        remote = state.remote(remote_name)
        if remote:
            self._set_remote(remote.name, remote.fetch_url, remote.push_urls)
        else:
            self._set_remote(None, None, ())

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
            self._scope.set_label(_SCOPE_LABELS.get(scope, scope))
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

    def _set_remote(self, name: str | None, fetch_url: str | None, push_urls: tuple[str, ...]) -> None:
        self._set_warning(fetch_url, push_urls)
        if name is None:
            self._remote_name.set_label("No remote")
            self._url.set_label("")
            self._copy.set_visible(False)
            return
        self._remote_name.set_label(name)
        # Credentials in URLs are never shown or copied (CLAUDE.md §3).
        fetch_url = redact(fetch_url) if fetch_url else None
        push_urls = tuple(redact(u) for u in push_urls)
        text = fetch_url or ""
        extra = [u for u in push_urls if u != fetch_url]
        if extra:
            text += "\npush: " + "\npush: ".join(extra)
        self._url.set_label(text)
        self._url.set_tooltip_text(text)
        self._copy.set_visible(bool(fetch_url))

    def _set_warning(self, fetch_url: str | None, push_urls: tuple[str, ...]) -> None:
        """Called with the URLs before redaction: credentials must be detected first."""
        urls = [u for u in (fetch_url, *push_urls) if u]
        protocol = next((p for p in map(blocked_protocol, urls) if p), None)
        if protocol == AMBIGUOUS:
            self._warning_label.set_label("Misleading URL: Git would connect to another computer")
            self._warning.set_tooltip_text(blocked_message(protocol))
        elif protocol:
            scheme = f"{protocol}://" if protocol in ("git", "http") else protocol
            self._warning_label.set_label(f"Protocol not allowed: {scheme}")
            self._warning.set_tooltip_text(blocked_message(protocol))
        elif any(has_credentials(u) for u in urls):
            self._warning_label.set_label("This URL contains credentials")
            self._warning.set_tooltip_text(CREDENTIALS_ADVICE)
        warn = bool(protocol) or any(has_credentials(u) for u in urls)
        self._warning.set_visible(warn)
        _toggle_class(self._where, "gitcc-warning", warn)

    def _update_remotes_menu(self, state: RepoState | None) -> None:
        names = [r.name for r in state.remotes] if state else []
        self._remotes_button.set_visible(state is not None)
        if self._menu_names == names:
            return  # unchanged: keep the menu (it may be open)
        self._menu_names = names
        self._remotes_menu.remove_all()
        add = Gio.Menu()
        add.append("Add remote…", "win.add-remote")
        self._remotes_menu.append_section(None, add)
        if names:
            remove = Gio.Menu()
            for name in names:
                item = Gio.MenuItem.new(f"Remove {name}…", None)
                item.set_action_and_target_value("win.remove-remote", GLib.Variant("s", name))
                remove.append_item(item)
            self._remotes_menu.append_section(None, remove)

    def _on_copy(self, *_args) -> None:
        url = self._url.get_label().split("\n", 1)[0]
        Gdk.Display.get_default().get_clipboard().set(url)