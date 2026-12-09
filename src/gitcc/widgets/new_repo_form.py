"""Init page, "New repository": the local repository on the left, its remote on the
right, the link between them below (milestone 22, mockup M7b; CLAUDE.md §4.8).

- Local repository: any folder. Checked 400 ms after typing (init_ops.inspect_folder):
  not a repository yet → it will be initialized (its files stay untouched); already
  the top of a repository → shown with its branch and remotes, nothing initialized;
  inside another repository or a bare one → refused, with "Open this repository".
  Empty → only a new remote repository is created (a push target).
- Remote: None for now · Existing URL · New bare repository · New folder that accepts
  pushes.
- Link: the remote's name in the local repository (an existing name is re-pointed
  only after a confirmation), and the identity for this repository only.

The commands come from init_ops.new_repository_steps, the same list that runs.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from gi.repository import Adw, GLib, Gtk

from gitcc import config, system
from gitcc.git import init_ops
from gitcc.git.init_ops import (
    FolderInfo,
    FolderKind,
    NewRepository,
    RemoteKind,
    bare_dir_name,
    check_remote_url,
    count_entries,
    new_repository_problem,
    new_repository_steps,
    normalize_remote_url,
    suggest_remote_name,
)
from gitcc.git.runner import GitError, display_command
from gitcc.widgets import background, dialogs, layout
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.branch_style import set_tint
from gitcc.widgets.init_forms import (
    CHECK_DELAY_MS,
    CreatedResult,
    IdentityGroup,
    _buttons,
    _esc,
    _folder_button,
    _label,
    _path_from_entry,
    _preview_label,
    _set_status,
    _show_problem,
    default_parent,
)

if TYPE_CHECKING:
    from gitcc.widgets.init_page import InitPage

_KINDS = (
    (RemoteKind.NONE, "None for now", "Add one later from the remote box"),
    (RemoteKind.URL, "Existing URL", "GitHub, GitLab, a server, or a repository on your NAS"),
    (RemoteKind.BARE, "New bare repository", "No files, only the history: for a NAS or server"),
    (RemoteKind.PUSH_FOLDER, "New folder that accepts pushes",
     "Its files stay visible and up to date after each push (e.g. on a NAS)"),
)


class _FolderCheck:
    """Debounced inspect_folder for one entry: calls `on_result` with the folder
    and what it is, only while the entry still shows that folder."""

    def __init__(self, host: InitPage, entry: Adw.EntryRow, on_result):
        self._host = host
        self._entry = entry
        self._on_result = on_result
        self._timer = 0
        self.folder: Path | None = None  # the folder `info` is about
        self.info: FolderInfo | None = None

    def changed(self) -> None:
        self.folder, self.info = None, None
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0
        folder = _path_from_entry(self._entry.get_text())
        if folder is not None and folder.is_absolute() and self._host.runner is not None:
            self._timer = GLib.timeout_add(CHECK_DELAY_MS, self._start, folder)

    def recheck(self) -> None:
        """After an operation: the folder may be a repository now."""
        self.changed()

    def _start(self, folder: Path) -> bool:
        self._timer = 0
        background.start(self._run(folder))
        return GLib.SOURCE_REMOVE

    async def _run(self, folder: Path) -> None:
        try:
            info = await init_ops.inspect_folder(self._host.runner, folder)
        except (GitError, OSError):
            return
        if _path_from_entry(self._entry.get_text()) == folder:
            self.folder, self.info = folder, info
            self._on_result()

    def current(self) -> FolderInfo | None:
        """What the entry's folder is, once checked (None: not yet, or empty)."""
        folder = _path_from_entry(self._entry.get_text())
        return self.info if folder is not None and folder == self.folder else None


def _panel(title: str, kind: BranchKind) -> tuple[Gtk.Box, Adw.PreferencesGroup]:
    """A tinted card (local: current-branch color, remote: remote color) with a
    preferences group inside."""
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER, hexpand=True,
                   css_classes=["gitcc-section"])
    set_tint(card, kind)
    group = Adw.PreferencesGroup(title=title)
    card.append(group)
    return card, group


class NewRepositoryForm(Gtk.Box):
    __gtype_name__ = "GitccNewRepositoryForm"

    def __init__(self, host: InitPage):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=layout.PAGE_MARGIN)
        self._host = host
        self._kind = RemoteKind.NONE
        self._location = default_parent()
        self._branch_edited = False
        self._target_branch_edited = False
        self._remote_edited = False
        self._setting = False
        self._created: Path | None = None

        # -- local ------------------------------------------------------------------
        local_card, local = _panel("Local repository", BranchKind.CURRENT)
        self._folder = Adw.EntryRow(title="Folder")
        self._folder.add_suffix(_folder_button("Choose the local folder", self._choose_folder))
        local.add(self._folder)
        self._branch = Adw.EntryRow(title="Initial branch", text=host.default_branch)
        self._branch.connect("changed", lambda *_: self._on_branch_changed())
        local.add(self._branch)
        self._local_status = _label("caption")
        local_card.append(self._local_status)
        self._open_button = Gtk.Button(label="Open this repository", halign=Gtk.Align.START)
        self._open_button.connect("clicked", lambda *_: self._open_local())
        local_card.append(self._open_button)
        self._local_check = _FolderCheck(host, self._folder, self._on_local_checked)
        self._auto_name = ""  # the bare repository's name as suggested, until the user types one
        self._folder.connect("changed", lambda *_: (self._suggest_name(), self._local_check.changed(),
                                                     self._update()))

        # -- remote -----------------------------------------------------------------
        remote_card, remote = _panel("Remote", BranchKind.REMOTE)
        first = None
        for kind, title, subtitle in _KINDS:
            check = Gtk.CheckButton(group=first, valign=Gtk.Align.CENTER, active=kind is RemoteKind.NONE)
            check.connect("toggled", lambda button, k=kind: button.get_active() and self._set_kind(k))
            row = Adw.ActionRow(title=title, subtitle=subtitle, activatable_widget=check)
            row.add_prefix(check)
            remote.add(row)
            first = first or check
        details = Adw.PreferencesGroup()
        self._url = Adw.EntryRow(title="URL")
        self._url.connect("changed", lambda *_: self._on_url_changed())
        self._url_status = _label("caption")
        self._url_status.set_valign(Gtk.Align.CENTER)
        self._url.add_suffix(self._url_status)
        details.add(self._url)
        self._location_row = Adw.ActionRow(title="Location")
        button = _folder_button("Choose where to create it", self._choose_location)
        self._location_row.add_suffix(button)
        self._location_row.set_activatable_widget(button)
        details.add(self._location_row)
        self._name = Adw.EntryRow(title="Name")
        self._name.connect("changed", lambda *_: self._update())
        details.add(self._name)
        self._push_folder = Adw.EntryRow(title="Folder")
        self._push_folder.add_suffix(_folder_button("Choose the folder that accepts pushes",
                                                    self._choose_push_folder))
        details.add(self._push_folder)
        self._target_branch = Adw.EntryRow(title="Initial branch")
        self._target_branch.connect("changed", lambda *_: self._on_target_branch_changed())
        details.add(self._target_branch)
        remote_card.append(details)
        self._details = details
        self._push_check = _FolderCheck(host, self._push_folder, self._update)
        self._push_folder.connect("changed", lambda *_: (self._push_check.changed(), self._update()))

        # Side by side, changes flow left to right (→); stacked in a narrow window.
        panels = Gtk.Box(spacing=layout.GAP, homogeneous=False)
        panels.append(local_card)
        self._arrow = Gtk.Image(icon_name="go-next-symbolic", valign=Gtk.Align.CENTER)
        panels.append(self._arrow)
        panels.append(remote_card)
        local_card.set_size_request(300, -1)
        remote_card.set_size_request(300, -1)
        bin_ = Adw.BreakpointBin(child=panels)
        bin_.set_size_request(320, 100)
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 700sp"))
        narrow.add_setter(panels, "orientation", Gtk.Orientation.VERTICAL)
        narrow.add_setter(self._arrow, "icon-name", "go-down-symbolic")
        bin_.add_breakpoint(narrow)
        self.append(bin_)

        # -- link -------------------------------------------------------------------
        self._link = Adw.PreferencesGroup(title="Link")
        self._remote_name = Adw.EntryRow(title="Remote name",
                                         text=config.current()["repositories.default_remote"])
        self._remote_name.connect("changed", lambda *_: self._on_remote_name_changed())
        self._link.add(self._remote_name)
        self.append(self._link)
        self._identity = IdentityGroup(self._update)
        self.append(self._identity)

        # -- preview, messages, buttons ---------------------------------------------
        preview_frame = Gtk.Frame()
        preview_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER,
                              margin_start=layout.GAP, margin_end=layout.GAP,
                              margin_top=layout.INNER, margin_bottom=layout.GAP)
        title = _label("caption-heading")
        title.set_label("Will run")
        preview_box.append(title)
        self._preview = _preview_label()
        preview_box.append(self._preview)
        preview_frame.set_child(preview_box)
        self._preview_frame = preview_frame
        self.append(preview_frame)
        self._warning = _label("warning")
        self.append(self._warning)
        self._problem = _label("error")
        self.append(self._problem)

        self._test = Gtk.Button(label="Test connection")
        self._test.connect("clicked", lambda *_: self._on_test())
        self._go = Gtk.Button(label="Create and open")
        self._go.add_css_class("suggested-action")
        self._go.connect("clicked", lambda *_: self._on_create())
        self.append(_buttons(self._test, self._go))

        self._result = CreatedResult("Repository created", "Clone it", lambda: None, self._on_clone_it)
        self.append(self._result)
        self._update()

    # -- context ------------------------------------------------------------------

    def refresh_context(self) -> None:
        self._identity.set_global(self._host.global_identity)
        self._apply_suggestions()
        self._update()

    def set_busy(self, _busy: bool) -> None:
        self._update()

    def focus_default(self) -> None:
        self._folder.grab_focus()

    # -- input ----------------------------------------------------------------------

    def _choose_folder(self) -> None:
        current = _path_from_entry(self._folder.get_text())
        dialogs.choose_folder(self, "Local folder", current or default_parent(),
                              lambda path: self._folder.set_text(str(path)))

    def _choose_location(self) -> None:
        def chosen(path: Path) -> None:
            self._location = path
            self._update()
        dialogs.choose_folder(self, "Location of the bare repository", self._location, chosen)

    def _choose_push_folder(self) -> None:
        current = _path_from_entry(self._push_folder.get_text())
        dialogs.choose_folder(self, "Folder that accepts pushes", current or default_parent(),
                              lambda path: self._push_folder.set_text(str(path)))

    def _set_kind(self, kind: RemoteKind) -> None:
        self._kind = kind
        _set_status(self._url_status, "", None)
        self._apply_suggestions()
        self._update()

    def _on_local_checked(self) -> None:
        # Its branch and remote names are known now: suggestions follow.
        self._apply_suggestions()
        self._update()

    def _on_url_changed(self) -> None:
        _set_status(self._url_status, "", None)
        self._update()

    def _on_branch_changed(self) -> None:
        if not self._setting:
            self._branch_edited = self._branch.get_text() != self._host.default_branch
            self._apply_suggestions()
        self._update()

    def _on_target_branch_changed(self) -> None:
        if not self._setting:
            self._target_branch_edited = self._target_branch.get_text() != self._local_branch_name()
        self._update()

    def _on_remote_name_changed(self) -> None:
        if not self._setting:
            self._remote_edited = True
        self._update()

    def _set_text(self, entry: Adw.EntryRow, text: str) -> None:
        if entry.get_text() != text:
            self._setting = True
            entry.set_text(text)
            self._setting = False

    def _apply_suggestions(self) -> None:
        """Branches and remote name follow the local repository until edited: a new
        remote gets the local branch (a push target updates its files only for its
        own branch), the name is the first free one (origin, else nas…)."""
        if not self._branch_edited:
            self._set_text(self._branch, self._host.default_branch)
        if not self._target_branch_edited:
            self._set_text(self._target_branch, self._local_branch_name())
        info = self._local_check.current()
        if not self._remote_edited:
            existing = info.remotes if info and info.kind is FolderKind.REPOSITORY else ()
            self._set_text(self._remote_name, suggest_remote_name(list(existing)))

    # -- state ----------------------------------------------------------------------

    def _local_info(self) -> FolderInfo | None:
        return self._local_check.current()

    def _local_branch_name(self) -> str:
        """The branch the local repository will be on."""
        info = self._local_info()
        if info and info.kind is FolderKind.REPOSITORY and info.branch:
            return info.branch
        return self._branch.get_text().strip() or self._host.default_branch

    def prefill_folder(self, folder: str) -> None:
        self._folder.set_text(folder)

    def _suggest_name(self) -> None:
        """The new bare repository is named after the local folder (".git" is added),
        unless the user typed another name (audit, usability)."""
        if getattr(self, "_name", None) is None:
            return  # still being built
        path = _path_from_entry(self._folder.get_text())
        suggestion = path.name if path is not None else ""
        if self._name.get_text().strip() in ("", self._auto_name):
            self._auto_name = suggestion
            self._name.set_text(suggestion)

    def _target(self) -> Path | None:
        if self._kind is RemoteKind.BARE:
            name = self._name.get_text().strip()
            if not name or "/" in name or name in (".", ".."):
                return None
            return self._location / bare_dir_name(name)
        if self._kind is RemoteKind.PUSH_FOLDER:
            return _path_from_entry(self._push_folder.get_text())
        return None

    def _plan(self) -> NewRepository:
        local = _path_from_entry(self._folder.get_text())
        info = self._local_info()
        existing = info.remotes if info and info.kind is FolderKind.REPOSITORY else ()
        remote = self._remote_name.get_text().strip()
        url = self._url.get_text()
        return NewRepository(
            local=local,
            initialize=not (info and info.kind is FolderKind.REPOSITORY),
            local_branch=self._branch.get_text().strip(),
            kind=self._kind,
            url=normalize_remote_url(url) if url.strip() else None,
            target=self._target(),
            target_branch=self._target_branch.get_text().strip(),
            remote=remote,
            change_url=remote in existing,
            identity=self._identity.value() if local is not None else None,
        )

    def _problem_text(self, plan: NewRepository) -> str | None:
        if plan.local is not None:
            info = self._local_info()
            if info is None:
                return "Checking the folder…"
            if info.kind is FolderKind.INSIDE:
                where = f" {info.root}" if info.root else ""
                return f"This folder is inside the repository{where}. Open it instead."
            if info.kind is FolderKind.BARE:
                return "This folder is a bare repository: choose a working folder."
            if plan.initialize and not plan.local_branch:
                return "Enter the initial branch name."
        if plan.kind is RemoteKind.BARE and plan.target is None:
            return "Enter a name for the bare repository, for example notes (it becomes notes.git)."
        if plan.kind is RemoteKind.PUSH_FOLDER and plan.target is not None and plan.target.is_absolute():
            push = self._push_check.current()
            if push is None:
                return "Checking the folder that accepts pushes…"
            if push.kind is not FolderKind.NEW:
                return f"{plan.target} is already a Git repository or inside one."
        if plan.kind in (RemoteKind.BARE, RemoteKind.PUSH_FOLDER) and not plan.target_branch:
            return "Enter the initial branch of the remote repository."
        problem = new_repository_problem(plan)
        if problem:
            return problem
        return self._identity.problem() if plan.local is not None else None

    def _update(self) -> None:
        plan = self._plan()
        info = self._local_info()
        local = plan.local
        is_repo = info is not None and info.kind is FolderKind.REPOSITORY

        # Local panel.
        self._branch.set_visible(local is None or not is_repo)
        self._open_button.set_visible(info is not None and info.kind in (FolderKind.REPOSITORY,
                                                                           FolderKind.INSIDE))
        self._local_status.set_label(self._local_text(local, info))

        # Remote panel: only the fields of the chosen kind.
        new_remote = self._kind in (RemoteKind.BARE, RemoteKind.PUSH_FOLDER)
        self._details.set_visible(self._kind is not RemoteKind.NONE)
        self._url.set_visible(self._kind is RemoteKind.URL)
        self._location_row.set_visible(self._kind is RemoteKind.BARE)
        self._location_row.set_subtitle(_esc(str(self._location)))
        self._name.set_visible(self._kind is RemoteKind.BARE)
        self._push_folder.set_visible(self._kind is RemoteKind.PUSH_FOLDER)
        self._target_branch.set_visible(new_remote)
        url_problem = check_remote_url(self._url.get_text()) if self._url.get_text().strip() else None
        if url_problem:
            self._url.add_css_class("error")
        else:
            self._url.remove_css_class("error")

        # Link: only with both sides.
        self._link.set_visible(plan.links)
        self._identity.set_visible(local is not None)

        problem = self._problem_text(plan)
        touched = local is not None or self._kind is not RemoteKind.NONE
        _show_problem(self._problem, problem if touched else None)
        self._warning.set_label("\n".join(self._warnings(plan)))
        self._warning.set_visible(bool(self._warning.get_label()))
        if problem is None:
            self._preview.set_label("\n".join(self._preview_lines(plan)))
        self._preview_frame.set_visible(problem is None)

        if local is None:
            label = "Create repository"
        elif is_repo:
            label = ("Add remote and open" if plan.links
                     else "Save identity and open" if plan.identity else "Open")
        else:
            label = "Create and open"
        self._go.set_label(label)
        busy = self._host.busy
        self._go.set_sensitive(problem is None and not busy)
        self._test.set_visible(self._kind is RemoteKind.URL)
        self._test.set_sensitive(bool(self._url.get_text().strip()) and url_problem is None and not busy)

    @staticmethod
    def _local_text(local: Path | None, info: FolderInfo | None) -> str:
        if local is None:
            return "Leave it empty to create only a remote repository."
        if not local.is_absolute():
            return ""
        if info is None:
            return "Checking…"
        if info.kind is FolderKind.REPOSITORY:
            on = f"on {info.branch}" if info.branch else "not on a branch"
            remotes = f"remotes: {', '.join(info.remotes)}" if info.remotes else "no remote yet"
            return f"✓ Git repository, {on}, {remotes}. Nothing is initialized."
        if info.kind is FolderKind.INSIDE:
            return f"Inside the repository {info.root}." if info.root else "Inside a repository's .git folder."
        if info.kind is FolderKind.BARE:
            return "A bare repository (no files to work on)."
        if not local.exists():
            return "Not a Git repository yet: the folder will be created and initialized."
        n = count_entries(local)
        items = f"its {n} item{'s' if n != 1 else ''} stay untouched" if n else "it is empty"
        return f"Not a Git repository yet: it will be initialized; {items}."

    def _warnings(self, plan: NewRepository) -> list[str]:
        warnings = []
        if plan.links and plan.change_url:
            warnings.append(f"The local repository already has a remote named {plan.remote}: its URL "
                            "will be changed (you will be asked to confirm).")
        new_remote = plan.kind in (RemoteKind.BARE, RemoteKind.PUSH_FOLDER)
        if new_remote and plan.local is not None and plan.target_branch \
                and plan.target_branch != self._local_branch_name():
            branch = self._local_branch_name()
            warnings.append(f"The local repository is on {branch}, the remote starts with "
                            f"{plan.target_branch}: pushing {branch} creates a second branch there"
                            + (", and the folder's files stay empty." if plan.kind is RemoteKind.PUSH_FOLDER
                               else ", and a clone starts empty."))
        if new_remote and plan.target is not None:
            network = system.network_path_warning(plan.target)
            if network:
                warnings.append(network)
        return warnings

    @staticmethod
    def _preview_lines(plan: NewRepository) -> list[str]:
        lines = []
        if plan.kind is RemoteKind.PUSH_FOLDER and plan.target and not plan.target.exists():
            lines.append(f"Create the folder {plan.target}")
        if plan.local is not None and not plan.local.exists():
            lines.append(f"Create the folder {plan.local}")
        for step in new_repository_steps(plan):
            where = "from /" if step.cwd == init_ops.NEUTRAL_CWD else f"in {step.cwd}"
            lines.append(f"{display_command(['git', *step.args])}    ({where})")
        return lines

    # -- actions --------------------------------------------------------------------

    def _open_local(self) -> None:
        info = self._local_info()
        if info is not None and info.root is not None:
            self._host.emit("recent-activated", str(info.root))

    def _on_test(self) -> None:
        url = normalize_remote_url(self._url.get_text())
        _set_status(self._url_status, "testing…", "dim-label")
        self._host.run(
            init_ops.ls_remote(self._host.runner, url),
            on_done=lambda heads, _records: self._tested(heads),
            on_error=lambda _msg: _set_status(self._url_status, "✗ not reachable", "error"),
        )

    def _tested(self, heads) -> None:
        if not heads.branches:
            _set_status(self._url_status, "✓ reachable, empty", "success")
            return
        n = len(heads.branches)
        _set_status(self._url_status, f"reachable, {n} branch{'es' if n != 1 else ''}", "warning")
        self._url_status.set_tooltip_text(
            "The remote is not empty. Pushing a new, unrelated history there is rejected; "
            "to work on its content, clone it instead.")

    def _on_create(self) -> None:
        plan = self._plan()
        if self._problem_text(plan) is not None:
            return
        if not (plan.links and plan.change_url):
            self._create(plan)
            return
        dialogs.confirm(
            self.get_root(), f"Change the URL of {plan.remote}?",
            (f"{plan.local.name} already has a remote named {plan.remote}. Its URL will be "
             f"changed to {plan.location}. Pushes and fetches through {plan.remote} then go "
             "there."),
            ("change", "Change URL"), lambda: self._create(plan))

    def _create(self, plan: NewRepository) -> None:
        def finished(path: Path, records) -> None:
            target = str(plan.target) if plan.kind in (RemoteKind.BARE, RemoteKind.PUSH_FOLDER) else ""
            if plan.local is None:
                self._created = path
                self._result.show(path, None)
                self._name.set_text("")
                self._push_folder.set_text("")
            self._local_check.recheck()
            self._push_check.recheck()
            self._host.emit("new-repository-created", str(plan.local or ""), target,
                            plan.kind is RemoteKind.BARE, plan.remote if plan.links else "",
                            plan.initialize, records)

        self._result.set_visible(False)
        self._host.run(init_ops.create_repository(self._host.runner, plan), on_done=finished)

    def _on_clone_it(self) -> None:
        if self._created:
            self._host.prefill_clone(str(self._created))
