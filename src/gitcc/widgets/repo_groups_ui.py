"""Window actions and dialogs for repository groups. See CLAUDE.md §4.13.

The RepoList widgets (sidebar and Init page) only offer menus; their items are the
`win.repo-*` and `win.group-*` actions installed here. Every change goes through
gitcc.groups.RepoGroups (settings.json) and never touches a folder on disk.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk

from gitcc import config, snapshots
from gitcc.git.repo import NotARepositoryError, Repo
from gitcc.git.runner import GitError, explain
from gitcc.groups import RepoGroups, repository_candidates
from gitcc.widgets import dialogs, summaries
from gitcc.widgets.repo_list import GroupDot, RepoList, RepoListModel


class RepoGroupsController:
    def __init__(self, window, groups: RepoGroups, on_changed: Callable[[], None],
                 before_dialog: Callable[[], None]):
        """`window`: MainWindow (toast, _run, runner, settings, repo).
        `on_changed`: after every change (header indicator, recent menu).
        `before_dialog`: closes the sidebar overlay (narrow window) before a dialog opens."""
        self._window = window
        self.groups = groups
        self._on_changed = on_changed
        self._before_dialog = before_dialog
        self._lists: list[RepoList] = []
        self._install_actions()

    # -- lists --------------------------------------------------------------------

    def make_list(self) -> RepoList:
        repo_list = RepoList(self.model)
        repo_list.connect("collapse-toggled", lambda _l, sid, collapsed: self._collapse(sid, collapsed))
        repo_list.connect("group-activated", lambda _l, gid: self._window.open_group_mode(gid))
        repo_list.connect("project-clicked", lambda _l, path, add: self._window.project_row_clicked(path, add))
        repo_list.connect("projects-show-all", lambda _l: self._window.show_all_projects())
        self._lists.append(repo_list)
        return repo_list

    def model(self, query: str) -> RepoListModel:
        repo = self._window.repo
        return RepoListModel(
            sections=self.groups.sections(query),
            groups=self.groups.groups(),
            open_path=str(repo.root) if repo else None,
            snapshots=snapshots.load_all(self._window.settings.get(snapshots.KEY)),
            now=time.time(),
            group_alerts=dict(self._window.group_alerts),
            group_mode_id=self._window.group_mode_id,
            project_rows=self._window.project_rows(),
        )

    def changed(self) -> None:
        self.reload()
        self._on_changed()

    def reload(self) -> None:
        """Draw the lists again without anything else (group mode: a project's counts
        or the project filter changed, M28)."""
        for repo_list in self._lists:
            if repo_list.get_mapped():
                repo_list.reload()  # hidden lists reload when they are shown

    def _collapse(self, section_id: str, collapsed: bool) -> None:
        self.groups.set_collapsed(section_id, collapsed)
        self.changed()

    # -- actions ------------------------------------------------------------------

    def _install_actions(self) -> None:
        s, ss = GLib.VariantType.new("s"), GLib.VariantType.new("(ss)")
        for name, param, callback in (
            ("repo-move", ss, lambda v: self._move(*v.unpack())),
            ("repo-open-alone", s, lambda v: self._window.open_alone(v.get_string())),
            ("repo-new-group", s, lambda v: self._new_group(v.get_string())),
            ("repo-locate", s, lambda v: self._pick_folder("Locate repository", v.get_string(), None)),
            ("repo-forget", s, lambda v: self._forget(v.get_string())),
            ("group-new", None, lambda _v: self._new_group(None)),
            ("open-group", None, lambda _v: self._open_group()),
            ("group-add-repo", s, lambda v: self._pick_folder("Add repository", None, v.get_string())),
            ("group-rename", s, lambda v: self._rename(v.get_string())),
            ("group-color", s, lambda v: self._recolor(v.get_string())),
            ("group-up", s, lambda v: self._reorder(v.get_string(), -1)),
            ("group-down", s, lambda v: self._reorder(v.get_string(), +1)),
            ("group-delete", s, lambda v: self._delete(v.get_string())),
            ("group-link", s, lambda v: self._window.link_group(v.get_string())),
            ("group-unlink", s, lambda v: self._unlink(v.get_string())),
        ):
            action = Gio.SimpleAction.new(name, param)
            action.connect("activate", lambda _a, value, cb=callback: self._guarded(cb, value))
            self._window.add_action(action)

    def _guarded(self, callback, value) -> None:
        """Validation messages (ValueError) are written for the user: show them."""
        try:
            callback(value)
        except ValueError as exc:
            self._window.toast(str(exc))

    def _move(self, path: str, group_id: str) -> None:
        left = self.groups.group_of(path)
        unlinked = self.groups.move_repo(path, group_id or None)
        self.changed()
        joined = self.groups.group(group_id) if group_id else None
        self._report_membership(summaries.moved_text(
            Path(path).name, joined.name if joined else None, left.name if left else None,
            left is not None and left.linked, unlinked), joined, unlinked)

    def _forget(self, path: str) -> None:
        left = self.groups.group_of(path)
        unlinked = self.groups.forget(path)
        self.changed()
        text = f"Removed {Path(path).name} from the list; the folder is untouched"
        self._report_membership(text + summaries.link_note(
            left.name if left else None, left is not None and left.linked, unlinked), None, unlinked)

    def _report_membership(self, text: str, joined, unlinked: list[str]) -> None:
        """The toast after a membership change; a linked group just joined (no longer
        linked: the new repository was never checked) gets "Link…" to align again."""
        if joined is not None and joined.name in unlinked:
            self._window.toast(text, "Link…", on_click=lambda: self._window.link_group(joined.id))
        else:
            self._window.toast(text)

    def _unlink(self, group_id: str) -> None:
        """Back to a plain group: a gitcc setting, nothing in the repositories changes."""
        group = self.groups.group(group_id)
        if group is None:
            return
        self.groups.unlink(group_id)
        self.changed()
        self._window.toast(f"{group.name} is no longer linked; its repositories are unchanged")

    def _reorder(self, group_id: str, delta: int) -> None:
        self.groups.move_group(group_id, delta)
        self.changed()

    def _new_group(self, path: str | None) -> None:
        """New group; with `path`, the repository is moved into it right away."""
        def create(name: str) -> None:
            group = self.groups.new_group(name)
            if path is not None:
                self.groups.move_repo(path, group.id)
            self.changed()
            self._window.toast(f"Moved {Path(path).name} to {group.name}" if path else f"Group {group.name} created")

        body = (f"{Path(path).name} will be moved into it. " if path else "") + \
            "A group is only a label in gitcc: nothing on disk changes."
        self._ask_name("New group", body, "", "Create", create)

    # -- Open group (owner, 2026-12-08) ------------------------------------------------

    def _open_group(self) -> None:
        """A folder → its direct subfolders that are repositories → one group, then
        the usual Link dialog so it works as one repository. One scan: later
        repositories are added with Add repository… (owner)."""
        self._before_dialog()
        dialogs.choose_folder(self._window, "Open group", config.current().projects_folder(),
                              lambda folder: self._window._run(self._scan_group_folder(folder)))

    async def _scan_group_folder(self, folder: Path) -> None:
        try:
            candidates = repository_candidates(folder)
        except OSError as exc:
            self._window.toast(f"Cannot read {folder.name}: {exc.strerror or 'not readable'}")
            return
        found: list[str] = []
        refused: list[dialogs.Item] = []
        for path in candidates:
            try:
                repo = await Repo.open(self._window.runner, path)
            except NotARepositoryError:
                refused.append((path.name, "not a Git work tree"))
                continue
            except (GitError, ValueError) as exc:
                refused.append((path.name, explain(exc)))
                continue
            if repo.root.resolve() != path.resolve():
                refused.append((path.name, f"part of {repo.root.name}"))
            elif repo.worktree_elsewhere is not None:
                refused.append((path.name, "its configuration makes Git work on another folder"))
            else:
                found.append(str(repo.root))
        if not found:
            dialogs.inform(self._window, f"No repositories in {folder.name}",
                           "Open group takes the folders directly inside the chosen one that are Git "
                           "repositories; none was found.",
                           dialogs.titled_list("Not taken", refused, monospace=False) if refused else None)
            return
        self._ask_group(folder, found, refused)

    def _ask_group(self, folder: Path, found: list[str], refused: list[dialogs.Item]) -> None:
        """Name (the folder's) and the repositories to take, every one listed; one
        already in a linked group starts unticked (it leaves that group, which stays
        linked only while two or more are left)."""
        rows: list[tuple[dialogs.Item, bool]] = []
        for path in found:
            current = self.groups.group_of(path)
            if current is None:
                rows.append((Path(path).name, True))
            elif current.linked:
                rows.append(((Path(path).name, f"in {current.name}, linked: leaves it (stays linked "
                                               f"while two or more are left)"), False))
            else:
                rows.append(((Path(path).name, f"moves from {current.name}"), True))
        ticks_list, ticks = dialogs.check_list(rows)

        def chosen() -> list[str]:
            return [path for path, tick in zip(found, ticks) if tick.get_active()]

        def check(texts: list[str]) -> str | None:
            return self.groups.name_problem(texts[0]) or (None if chosen() else "Tick at least one repository.")

        def create(_response: str, texts: list[str]) -> None:
            self._guarded(lambda _v: self._create_group(texts[0], chosen()), None)

        dialogs.form(
            self._window, f"Open {folder.name} as a group",
            f"{len(found)} of the folders in {folder} are Git repositories. The group is a label in gitcc: "
            "nothing on disk changes. With two or more, linking them comes next.",
            [("Name", self.groups.free_name(folder.name))], check,
            [("create", "Create group", Adw.ResponseAppearance.SUGGESTED)], create,
            dialogs.titled("Repositories", ticks_list),
            dialogs.titled_list("Not taken", refused, monospace=False) if refused else None,
            checked="create", default="create", toggles=ticks)

    def _create_group(self, name: str, paths: list[str]) -> None:
        group = self.groups.new_group_with(name, paths)
        self.changed()
        if len(paths) < 2:
            self._window.toast(f"Group {group.name} created with {Path(paths[0]).name}")
            return
        self._window.toast(f"Group {group.name} created with {len(paths)} repositories")

        def open_one() -> None:
            # Group mode shows once one of its projects is open.
            repo = self._window.repo
            if repo is None or str(repo.root) not in group.repos:
                self._window.open_repository(group.repos[0])

        self._window.link_group(group.id, then=open_one)

    def _rename(self, group_id: str) -> None:
        group = self.groups.group(group_id)
        if group is None:
            return

        def rename(name: str) -> None:
            self.groups.rename(group_id, name)
            self.changed()

        self._ask_name(f"Rename group {group.name}", "", group.name, "Rename", rename)

    def _delete(self, group_id: str) -> None:
        group = self.groups.group(group_id)
        if group is None:
            return
        self._before_dialog()
        n = len(group.repos)
        repos = f"Its {n} repositor{'ies' if n != 1 else 'y'} become ungrouped. " if n else ""
        def delete() -> None:
            self.groups.delete_group(group_id)
            self.changed()
            self._window.toast(f"Group {group.name} deleted")

        dialogs.confirm(self._window, f"Delete group {group.name}?",
                        f"{repos}Nothing on disk changes: no folder is moved or deleted.",
                        ("delete", "Delete group"), delete)

    def _recolor(self, group_id: str) -> None:
        """Palette from [colors.groups], shown as dots with their names."""
        group = self.groups.group(group_id)
        if group is None:
            return
        self._before_dialog()
        palette = config.current().group_palette()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        first: Gtk.CheckButton | None = None
        choices: dict[str, Gtk.CheckButton] = {}
        for name, color in palette.items():
            content = Gtk.Box(spacing=8)
            content.append(GroupDot(color, size=12))
            content.append(Gtk.Label(label=name))
            check = Gtk.CheckButton(group=first, active=name == group.color)
            check.set_child(content)
            first = first or check
            choices[name] = check
            box.append(check)
        def apply() -> None:
            chosen = next((n for n, c in choices.items() if c.get_active()), None)
            if chosen is not None:
                self._guarded(lambda _v: self.groups.recolor(group_id, chosen), None)
                self.changed()

        dialogs.confirm(self._window, f"Color of {group.name}",
                        "Colors come from [colors.groups] in the configuration file.",
                        ("apply", "Apply"), apply, box,
                        appearance=Adw.ResponseAppearance.SUGGESTED, default_action=True)

    def _ask_name(self, heading: str, body: str, initial: str, label: str,
                  on_ok: Callable[[str], None]) -> None:
        self._before_dialog()
        dialogs.form(self._window, heading, body, [("Name", initial)],
                     lambda texts: None if texts[0].strip() else "Enter a name.",
                     [("ok", label, Adw.ResponseAppearance.SUGGESTED)],
                     lambda _response, texts: self._guarded(lambda _v: on_ok(texts[0]), None),
                     checked="ok", default="ok")

    def _pick_folder(self, title: str, locate: str | None, group_id: str | None) -> None:
        """Add a work tree to a group, or locate a moved repository. Checked with git
        (rev-parse --show-toplevel through Repo.open): bare repositories and plain
        folders are refused with an explanation."""
        self._before_dialog()
        start = Path(locate).parent if locate else config.current().projects_folder()
        dialogs.choose_folder(self._window, title, start,
                              lambda folder: self._window._run(self._add_folder(folder, locate, group_id)))

    async def _add_folder(self, folder: Path, locate: str | None, group_id: str | None) -> None:
        try:
            repo = await Repo.open(self._window.runner, folder)
        except NotARepositoryError as exc:
            self._window.toast(str(exc))
            return
        root = str(repo.root)
        if locate is not None:
            self.groups.locate(locate, root)
            message = f"{Path(locate).name} is now at {root}"
        else:
            left = self.groups.group_of(root)
            unlinked = self.groups.move_repo(root, group_id)
            group = self.groups.group(group_id) if group_id else None
            message = summaries.added_text(repo.name, group.name if group else None, unlinked)
            message += summaries.link_note(left.name if left else None, left is not None and left.linked,
                                           [n for n in unlinked if group is None or n != group.name])
            self.changed()
            self._report_membership(message, group, unlinked)
            return
        self.changed()
        self._window.toast(message)
