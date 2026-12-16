"""The remote chip of the one-row context band (milestone 29): "[☁ origin ▾]".

Its popover holds what the remote box showed: the remotes to choose from (the one
selection of the repository, `win.select-remote`), the selected remote's fetch and
push URLs (monospace, selectable, copy; credentials redacted, CLAUDE.md §3), Add
remote… and Remove remote…. In group mode: the remote names every project has, the
group's line ("10 projects · 1 without origin") and every project's URL.

A warning (blocked protocol, misleading URL, credentials) gives the chip the warning
color and icon; the band says it in words on a line of its own (never only here).
"""

from __future__ import annotations

from collections.abc import Callable

from gi.repository import Gdk, GLib, Gtk, Pango

from gitcc.git.models import RepoState
from gitcc.git.runner import redact
from gitcc.git.urls import blocked_protocol
from gitcc.widgets import layout, upstream_text
from gitcc.widgets.band_text import shown_remote
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.branch_style import BranchChip, accessible_label


def _caption(text: str) -> Gtk.Label:
    return Gtk.Label(label=text, xalign=0, css_classes=["caption-heading", "dim-label"])


class RemoteChip(Gtk.MenuButton):
    __gtype_name__ = "GitccRemoteChip"

    def __init__(self):
        # Looks like the branch dropdowns beside it (owner, 2026-12-15): a button
        # with the chip and the ▾ arrow, not a flat chip.
        super().__init__(valign=Gtk.Align.CENTER, always_show_arrow=True)
        face = Gtk.Box(spacing=4)
        self._warn_icon = Gtk.Image(icon_name="dialog-warning-symbolic", visible=False,
                                    css_classes=["warning"])
        face.append(self._warn_icon)
        self._chip = BranchChip("", BranchKind.REMOTE)
        self._chip.set_has_tooltip(False)  # the button's tooltip says it in words
        face.append(self._chip)
        self.set_child(face)
        self._body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER,
                             margin_top=layout.INNER, margin_bottom=layout.INNER,
                             margin_start=layout.INNER, margin_end=layout.INNER)
        self.set_popover(Gtk.Popover(child=Gtk.ScrolledWindow(
            child=self._body, max_content_height=420, max_content_width=900,
            propagate_natural_height=True, propagate_natural_width=True,
            hscrollbar_policy=Gtk.PolicyType.NEVER)))
        self._key = None

    # -- one repository -----------------------------------------------------------

    def update(self, state: RepoState | None, warning: bool) -> None:
        remote = shown_remote(state)
        self.set_visible(remote is not None)
        self._set_face(remote.name if remote else "", warning)
        if remote is None:
            return
        self.set_tooltip_text(f"Remote {remote.name}: choose the remote, see its URLs, add or remove remotes")
        remotes = state.remotes
        # Milestone 30: the remote holding the default (the upstream) is marked; the
        # same branch on another remote offers "Make default".
        marks = upstream_text.remote_marks(state)
        default_note = upstream_text.default_note(state)
        key = ("one", tuple((r.name, r.fetch_url, r.push_urls) for r in remotes), remote.name,
               tuple(sorted(marks.items())), default_note)
        if key == self._key:
            return  # unchanged: keep the popover as it is (it may be open)
        self._key = key
        self._clear()
        if len(remotes) > 1:
            self._body.append(_caption("Remote (for every page)"))
            for other in remotes:
                url = redact(other.fetch_url) if other.fetch_url else "(no URL)"
                note = "protocol not allowed" if blocked_protocol(other.fetch_url) else ""
                mark = marks.get(other.name, upstream_text.RemoteMark())
                self._body.append(self._choice(other.name, url, other.name == remote.name, note,
                                               default_note if mark.default else "", mark.make_default))
        fetch = redact(remote.fetch_url) if remote.fetch_url else None
        self._body.append(_caption(f"{remote.name}: fetch URL"))
        self._body.append(self._url_row(fetch or "(no URL)", bool(fetch)))
        pushes = [redact(u) for u in remote.push_urls]
        if pushes and pushes != [fetch]:
            self._body.append(_caption(f"{remote.name}: push URLs" if len(pushes) > 1 else f"{remote.name}: push URL"))
            for url in pushes:
                self._body.append(self._url_row(url, True))
        self._body.append(Gtk.Separator())
        self._body.append(self._action_button("Add remote…", "win.add-remote"))
        for other in remotes:
            self._body.append(self._action_button(f"Remove {other.name}…", "win.remove-remote",
                                                  GLib.Variant("s", other.name)))

    # -- group mode -----------------------------------------------------------------

    def update_group(self, common: tuple[str, ...], selected: str | None, line: str,
                     urls: tuple[str, ...], warning: bool) -> None:
        """`common`: the names every project has (group_push.RemoteChoice); `line`
        and `urls`: summaries.group_remote_summary (redacted)."""
        self.set_visible(True)
        self._set_face(selected or "No common remote", warning)
        self.set_tooltip_text("The group's remote: the same name in every project; its URL in each project")
        key = ("group", common, selected, line, urls)
        if key == self._key:
            return
        self._key = key
        self._clear()
        if len(common) > 1:
            self._body.append(_caption("Remote (the same name in every project)"))
            for name in common:
                self._body.append(self._choice(name, "", name == selected, ""))
        self._body.append(_caption(f"{selected or 'No common remote'} · {line}"))
        listing = Gtk.Label(label="\n".join(urls), xalign=0, selectable=True, css_classes=["monospace"])
        self._body.append(listing)
        self._body.append(Gtk.Label(label="Remotes are added or removed in each project (Open alone).",
                                    xalign=0, wrap=True, css_classes=["caption", "dim-label"]))

    # -- parts --------------------------------------------------------------------

    def _set_face(self, name: str, warning: bool) -> None:
        self._chip.set_branch(name, BranchKind.REMOTE)
        self._chip.set_has_tooltip(False)
        self._warn_icon.set_visible(warning)
        if warning:
            self.add_css_class("warning")
        else:
            self.remove_css_class("warning")
        accessible_label(self, f"Remote {name}{', with a warning' if warning else ''}")

    def _clear(self) -> None:
        while (child := self._body.get_first_child()) is not None:
            self._body.remove(child)

    def _choice(self, name: str, url: str, selected: bool, note: str,
                default: str = "", make_default: str | None = None) -> Gtk.Widget:
        """One remote to choose; `default` the mark's words when it holds the
        default, `make_default` the remote branch offered as the new default
        (milestone 30)."""
        row = Gtk.Box(spacing=layout.INNER)
        row.append(Gtk.Image(icon_name="object-select-symbolic", opacity=1.0 if selected else 0.0))
        row.append(Gtk.Label(label=name, xalign=0, css_classes=["heading"]))
        if url:
            row.append(Gtk.Label(label=url, xalign=0, css_classes=["monospace", "dim-label"]))
        if default:
            row.append(Gtk.Label(label=default, xalign=0, css_classes=["caption", "success"]))
        if note:
            warn = Gtk.Box(spacing=4, css_classes=["warning"])
            warn.append(Gtk.Image(icon_name="dialog-warning-symbolic"))
            warn.append(Gtk.Label(label=note, css_classes=["caption"]))
            row.append(warn)
        button = Gtk.Button(child=row, css_classes=["flat"], hexpand=True)
        accessible_label(button, f"Choose {name}{' (selected)' if selected else ''}{f', {default}' if default else ''}")
        button.connect("clicked", self._then_close(
            lambda: self.activate_action("win.select-remote", GLib.Variant("s", name))))
        if make_default is None:
            return button
        line = Gtk.Box(spacing=layout.INNER)
        line.append(button)
        offer = Gtk.Button(label="Make default…", valign=Gtk.Align.CENTER, css_classes=["flat"],
                           tooltip_text=f"Make {make_default} the default: gitcc and git push there from now on")
        accessible_label(offer, f"Make {make_default} the default")
        offer.connect("clicked", self._then_close(
            lambda: self.activate_action("win.make-default", GLib.Variant("s", make_default))))
        line.append(offer)
        return line

    def _url_row(self, url: str, copy: bool) -> Gtk.Widget:
        row = Gtk.Box(spacing=layout.INNER)
        row.append(Gtk.Label(label=url, xalign=0, hexpand=True, selectable=True, wrap=True,
                             wrap_mode=Pango.WrapMode.WORD_CHAR, css_classes=["monospace"]))
        if copy:
            button = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER,
                                css_classes=["flat"], tooltip_text="Copy URL")
            accessible_label(button, "Copy URL")
            # The URL as shown: already redacted (credentials are never copied, §3).
            button.connect("clicked", lambda *_: Gdk.Display.get_default().get_clipboard().set(url))
            row.append(button)
        return row

    def _action_button(self, label: str, action: str, target: GLib.Variant | None = None) -> Gtk.Button:
        button = Gtk.Button(label=label, css_classes=["flat"], halign=Gtk.Align.START)
        button.connect("clicked", self._then_close(lambda: self.activate_action(action, target)))
        return button

    def _then_close(self, run: Callable[[], None]):
        def clicked(*_args) -> None:
            self.popdown()
            run()
        return clicked
