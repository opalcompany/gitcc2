"""Forms of the Init page: clone, and the helpers shared with "New repository"
(new_repo_form.py). See CLAUDE.md §4.8 and the mockups in §9.

Every form shows the exact commands it will run (built by git.init_ops, the same
lists that then run) and enables its primary button only when nothing is missing.
The forms run their operations through the page (`host.run`), which collects the
commands for the new repository's history and keeps one operation at a time.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from gi.repository import Adw, GLib, Gtk, Pango

from gitcc import config
from gitcc.git import init_ops
from gitcc.git.init_ops import (
    check_new_target,
    check_remote_url,
    clone_args,
    folder_name_from_url,
    normalize_remote_url,
)
from gitcc.git.models import Identity
from gitcc.git.runner import display_command
from gitcc.widgets import dialogs

if TYPE_CHECKING:
    from gitcc.widgets.init_page import InitPage

CHECK_DELAY_MS = 400


def default_parent() -> Path:
    projects = config.current().projects_folder()
    return projects if projects.is_dir() else Path.home()


def _esc(text: str) -> str:
    return GLib.markup_escape_text(text)


def _label(*css: str) -> Gtk.Label:
    label = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
    for name in css:
        label.add_css_class(name)
    return label


def _preview_label() -> Gtk.Label:
    label = _label("monospace")
    label.set_selectable(True)
    return label


def _set_status(label: Gtk.Label, text: str, css: str | None) -> None:
    for name in ("success", "warning", "error", "dim-label"):
        label.remove_css_class(name)
    if css:
        label.add_css_class(css)
    label.set_label(text)


def _show_problem(label: Gtk.Label, problem: str | None) -> None:
    label.set_label(problem or "")
    label.set_visible(bool(problem))


def _folder_button(tooltip: str, on_click) -> Gtk.Button:
    button = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER, tooltip_text=tooltip)
    button.add_css_class("flat")
    button.update_property([Gtk.AccessibleProperty.LABEL], [tooltip])
    button.connect("clicked", lambda *_: on_click())
    return button


def _buttons(*buttons: Gtk.Button) -> Gtk.Box:
    box = Gtk.Box(spacing=8, halign=Gtk.Align.END)
    for button in buttons:
        box.append(button)
    return box


def _path_from_entry(text: str) -> Path | None:
    text = text.strip()
    if not text:
        return None
    return Path(text).expanduser()


# ---------------------------------------------------------------------------
# Identity group (shared)
# ---------------------------------------------------------------------------


class IdentityGroup(Adw.PreferencesGroup):
    __gtype_name__ = "GitccIdentityGroup"

    def __init__(self, on_change):
        super().__init__(title="Identity for this repository")
        self._switch = Adw.SwitchRow(title="Set name and email for this repository only")
        self._name = Adw.EntryRow(title="Name")
        self._email = Adw.EntryRow(title="Email")
        for row in (self._switch, self._name, self._email):
            self.add(row)
        self._switch.connect("notify::active", lambda *_: (self._sync(), on_change()))
        self._name.connect("changed", lambda *_: on_change())
        self._email.connect("changed", lambda *_: on_change())
        self._sync()

    def _sync(self) -> None:
        on = self._switch.get_active()
        self._name.set_visible(on)
        self._email.set_visible(on)

    def set_global(self, identity: Identity) -> None:
        if identity.complete:
            text = (f"Off: commits use {identity.name.value} <{identity.email.value}> "
                    f"({identity.email.scope} config)")
        else:
            text = ("Off: no global name and email are set, so commits would fail. "
                    "Turn this on, or set a global identity.")
        self._switch.set_subtitle(_esc(text))
        if not identity.complete and not self._name.get_text() and not self._email.get_text():
            self._switch.set_active(True)

    def value(self) -> tuple[str, str] | None:
        if not self._switch.get_active():
            return None
        return self._name.get_text().strip(), self._email.get_text().strip()

    def problem(self) -> str | None:
        value = self.value()
        if value is None:
            return None
        if not value[0] or not value[1]:
            return "Enter both name and email for this repository."
        if "@" not in value[1]:
            return "The email address looks incomplete."
        return None


class CreatedResult(Adw.PreferencesGroup):
    """Shown after a push target was created (it is not opened): its path, "Push
    <repo> to it" when it was added as a remote, and one more action."""

    __gtype_name__ = "GitccCreatedResult"

    def __init__(self, title: str, other_label: str, on_push, on_other):
        super().__init__(title=title, visible=False)
        self._row = Adw.ActionRow()
        self._push = Gtk.Button(valign=Gtk.Align.CENTER)
        self._push.connect("clicked", lambda *_: on_push())
        self._row.add_suffix(self._push)
        other = Gtk.Button(label=other_label, valign=Gtk.Align.CENTER)
        other.connect("clicked", lambda *_: on_other())
        self._row.add_suffix(other)
        self.add(self._row)

    def show(self, path: Path, repo: Path | None) -> None:
        self._row.set_title(_esc(str(path)))
        self._push.set_label(f"Push {repo.name} to it" if repo else "")
        self._push.set_visible(repo is not None)
        self.set_visible(True)


# ---------------------------------------------------------------------------
# Clone
# ---------------------------------------------------------------------------


class CloneForm(Gtk.Box):
    __gtype_name__ = "GitccCloneForm"

    def __init__(self, host: InitPage):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        self._host = host
        self._parent = default_parent()
        self._name_edited = False
        self._setting_name = False
        self._branches: list[str | None] = [None]
        self._tested_url: str | None = None
        self._cloning = False

        group = Adw.PreferencesGroup()
        self._url = Adw.EntryRow(title="Remote URL")
        self._url.connect("changed", self._on_url_changed)
        self._url_status = _label("caption")
        self._url_status.set_valign(Gtk.Align.CENTER)
        self._url.add_suffix(self._url_status)
        group.add(self._url)

        self._parent_row = Adw.ActionRow(title="Into folder")
        button = _folder_button("Choose the folder to clone into", self._choose_parent)
        self._parent_row.add_suffix(button)
        self._parent_row.set_activatable_widget(button)
        group.add(self._parent_row)

        self._name = Adw.EntryRow(title="Folder name")
        self._name.connect("changed", self._on_name_changed)
        group.add(self._name)

        self._branch_model = Gtk.StringList.new(["Remote default"])
        self._branch = Adw.ComboRow(title="Branch", model=self._branch_model)
        self._branch.set_subtitle("Test the connection to choose another branch")
        self._branch.connect("notify::selected", lambda *_: self._update())
        group.add(self._branch)
        self.append(group)

        self._identity = IdentityGroup(self._update)
        self.append(self._identity)

        self._preview = _preview_label()
        self.append(self._preview)
        self._problem = _label("error")
        self.append(self._problem)

        self._progress_box = Gtk.Box(spacing=8, visible=False)
        self._progress = Gtk.ProgressBar(show_text=True, hexpand=True, valign=Gtk.Align.CENTER)
        self._progress_box.append(self._progress)
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda *_: self._host.cancel())
        self._progress_box.append(cancel)
        self.append(self._progress_box)

        self._test = Gtk.Button(label="Test connection")
        self._test.connect("clicked", lambda *_: self._on_test())
        self._go = Gtk.Button(label="Clone and open")
        self._go.add_css_class("suggested-action")
        self._go.connect("clicked", lambda *_: self._on_clone())
        self.append(_buttons(self._test, self._go))
        self._update()

    # -- context ------------------------------------------------------------------

    def refresh_context(self) -> None:
        self._identity.set_global(self._host.global_identity)
        self._update()

    def prefill(self, url: str) -> None:
        self._url.set_text(url)

    def focus_default(self) -> None:
        self._url.grab_focus()

    # -- input ---------------------------------------------------------------------

    def _choose_parent(self) -> None:
        def chosen(path: Path) -> None:
            self._parent = path
            self._update()
        dialogs.choose_folder(self, "Clone into folder", self._parent, chosen)

    def _on_url_changed(self, *_args) -> None:
        url = self._url.get_text()
        if not self._name_edited:
            self._setting_name = True
            self._name.set_text(folder_name_from_url(url) if url.strip() else "")
            self._setting_name = False
        if url != self._tested_url:
            self._set_branches([None], ["Remote default"])
            self._branch.set_subtitle("Test the connection to choose another branch")
            _set_status(self._url_status, "", None)
        self._update()

    def _on_name_changed(self, *_args) -> None:
        if not self._setting_name:
            self._name_edited = bool(self._name.get_text())
        self._update()

    def _set_branches(self, names: list[str | None], labels: list[str]) -> None:
        self._branches = names
        self._branch_model.splice(0, self._branch_model.get_n_items(), labels)
        self._branch.set_selected(0)

    # -- state ----------------------------------------------------------------------

    def _target(self) -> Path | None:
        name = self._name.get_text().strip()
        return self._parent / name if name else None

    def _selected_branch(self) -> str | None:
        index = self._branch.get_selected()
        return self._branches[index] if 0 <= index < len(self._branches) else None

    def _problem_text(self) -> str | None:
        url = self._url.get_text()
        if not url.strip():
            return "Enter the URL of the repository to clone."
        problem = check_remote_url(url)
        if problem:
            return problem
        name = self._name.get_text().strip()
        if not name or "/" in name or name in (".", ".."):
            return "Enter a folder name."
        problem = check_new_target(self._target())
        if problem:
            return f"{problem} Choose another folder name."
        return self._identity.problem()

    def _args(self) -> list[str]:
        return clone_args(normalize_remote_url(self._url.get_text()), self._target(),
                          self._selected_branch(), self._identity.value())

    def _update(self) -> None:
        self._parent_row.set_subtitle(_esc(str(self._parent)))
        url = self._url.get_text()
        url_problem = check_remote_url(url) if url.strip() else None
        if url_problem:
            self._url.add_css_class("error")
        else:
            self._url.remove_css_class("error")
        problem = self._problem_text()
        _show_problem(self._problem, problem if url.strip() else None)
        target = self._target()
        if target is not None and not problem:
            head = (f"Will clone into the empty folder {target} and run:" if target.exists()
                    else f"Will create {target} and run:")
            self._preview.set_label(f"{head}\n{display_command(['git', *self._args()])}")
        else:
            self._preview.set_label("")
        busy = self._host.busy
        self._go.set_sensitive(problem is None and not busy)
        self._test.set_sensitive(bool(url.strip()) and url_problem is None and not busy)
        self._progress_box.set_visible(busy and self._cloning)

    def set_busy(self, _busy: bool) -> None:
        self._update()

    # -- actions --------------------------------------------------------------------

    def _on_test(self) -> None:
        url_text = self._url.get_text()
        _set_status(self._url_status, "testing…", "dim-label")
        self._host.run(
            init_ops.ls_remote(self._host.runner, normalize_remote_url(url_text)),
            on_done=lambda heads, _records: self._tested(url_text, heads),
            on_error=lambda _msg: _set_status(self._url_status, "✗ not reachable", "error"),
        )

    def _tested(self, url_text: str, heads) -> None:
        self._tested_url = url_text
        if not heads.branches:
            _set_status(self._url_status, "✓ reachable, empty", "success")
            self._set_branches([None], ["(empty repository)"])
            self._branch.set_subtitle("")
            return
        n = len(heads.branches)
        _set_status(self._url_status, f"✓ reachable, {n} branch{'es' if n != 1 else ''}", "success")
        names = sorted(heads.branches, key=lambda b: (b != heads.default_branch, b))
        labels = [f"{b} (remote default)" if b == heads.default_branch else b for b in names]
        self._set_branches(list(names), labels)
        self._branch.set_subtitle("")

    def _on_clone(self) -> None:
        if self._problem_text() is not None:
            return
        target = self._target()
        self._cloning = True
        self._progress.set_fraction(0)
        self._progress.set_text("Starting…")

        def finished(path: Path, records) -> None:
            self._cloning = False
            self._host.emit("repository-created", str(path), records)

        def failed(_message: str) -> None:
            self._cloning = False
            self._update()

        self._host.run(
            init_ops.clone(self._host.runner, normalize_remote_url(self._url.get_text()), target,
                           self._selected_branch(), self._identity.value(), self._on_progress),
            on_done=finished,
            on_error=failed,
        )

    def _on_progress(self, phase: str, fraction: float) -> None:
        self._progress.set_fraction(fraction)
        self._progress.set_text(f"{phase} · {round(fraction * 100)} %")
