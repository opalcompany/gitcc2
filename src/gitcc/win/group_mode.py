"""Group mode (CLAUDE.md §4.15, full spec §9 "Group mode"): linking a group, entering
and leaving group mode, the context band and the header in group mode, the project
filter, what the Commit page acts on. Moved verbatim from window.py (refactoring R4).

The project filter (M28): the group's rows in the sidebar (`project_rows`,
`project_row_clicked`, `show_all_projects`); the band only says how many are shown.
A linked group is always opened in group mode (M28: no Group | Project switch);
"Open alone" (`open_alone`) opens one project as a single repository, still in its
group, until a click on the group's title (`open_group_mode`) or another open.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from gi.repository import GLib

from gitcc import APP_NAME, config
from gitcc.git import repo_set
from gitcc.git.group_repo import GroupRepo
from gitcc.git.models import RepoState
from gitcc.git.repo import NotARepositoryError, Repo
from gitcc.widgets import branch_style, summaries
from gitcc.widgets.action_gate import ActionKind
from gitcc.widgets.link_dialog import LinkDialog


class GroupModeMixin:
    """Uses: repo, runner, toast, open_repository, group_alerts, _run, _groups,
    _groups_ui, _group, _group_key, _group_token, _group_repos, _open_alone,
    _projects_shown, _project_rows_seen, _workspace_page,
    _push_page, _branches_page, _repository_page, _pipelines_page, _group_push_page, _push_holder,
    _branch_bar, _group_bar, _context_band, _strip, _repo_dot, _repo_label,
    _repo_link, _apply_saved_trust, _close_sidebar_overlay, _toast_error,
    _update_group_sync, _measure_pages."""

    def _update_repo_indicator(self) -> None:
        """Group dot next to the repository name in the header bar, and the group's
        color on each page's statement panel (the same as its sidebar section)."""
        repo = self.repo
        group = self._groups.group_of(repo.root) if repo else None
        color = config.current().group_color(group.color) if group else None
        self._repo_dot.set_color(color)
        self._repo_dot.set_tooltip_text(f"Group: {group.name}" if group else None)
        palette_name = self._palette_name(group.color) if group else None
        # The Workspace page has no statement panel since 2026-12-15 (the band says it).
        for page in (self._push_page, self._branches_page, self._repository_page, self._pipelines_page):
            page.set_group(palette_name)
        self._group_push_page.set_group_tint(palette_name)
        self._sync_group_mode()
        self._update_repo_title_text()  # a recolored group recolors the strip in group mode

    @staticmethod
    def _palette_name(name: str) -> str | None:
        """The palette entry whose tint class exists: the group's own, else the
        fallback (shown in slate, as its dot), else none."""
        palette = config.current().group_palette()
        if name in palette:
            return name
        return config.FALLBACK_GROUP_COLOR if config.FALLBACK_GROUP_COLOR in palette else None

    # -- group mode (full spec §9 "Group mode") -----------------------------------------

    def link_group(self, group_id: str, then: Callable[[], None] | None = None) -> None:
        """Group menu → Link…: open every project of the group, then the Link dialog.
        `then`: once linked (Open group opens one of its projects)."""
        self._close_sidebar_overlay()
        self._run(self._link_group(group_id, then))

    async def _link_group(self, group_id: str, then: Callable[[], None] | None = None) -> None:
        group = self._groups.group(group_id)
        if group is None:
            return
        if len(group.repos) < 2:
            self.toast("A linked group needs at least two repositories")
            return
        repos = await self._open_group_repos(group)  # ValueError: shown as a toast
        identity = group.identity
        if identity is None:
            # Default: the open project's identity, else the first complete one (F).
            states = [self.repo.state] if self.repo and self.repo.root in repos else []
            states += [r.state for r in repos.values()]
            identity = next(((s.identity.name.value, s.identity.email.value)
                             for s in states if s and s.identity.complete), None)

        def linked(branch: str, chosen: tuple[str, str]) -> None:
            self._open_alone = None  # a linked group opens in group mode (M28)
            self._groups.link(group_id, branch, chosen)
            self._groups_ui.changed()
            self.toast(f"{group.name} is linked: its projects work as one, on {branch}")
            if self.repo:
                self.repo.request_refresh()
            if then is not None:
                then()

        LinkDialog(self, group, repos, identity, linked).present(self)

    async def _open_group_repos(self, group) -> dict:
        """path -> refreshed Repo for every project of `group`, in group order, each
        with its own trust and hooks settings (§3 applies per project). The open
        repository is reused."""
        repos = {}
        for path in group.repos:
            name = Path(path).name
            if self.repo is not None and str(self.repo.root) == path:
                repo = self.repo
            else:
                try:
                    repo = await Repo.open(self.runner, Path(path))
                except NotARepositoryError:
                    raise ValueError(f"{name} was not found: locate it or remove it from the group first.") from None
                if repo.worktree_elsewhere is not None:
                    raise ValueError(f"{name}'s configuration makes Git work on another folder "
                                     "(core.worktree): open it alone first.")
                self._apply_saved_trust(repo)
            await repo.refresh()
            repos[repo.root] = repo
            self._group_repos[repo.root] = repo
        return repos

    async def _check_group_alignment(self, state: RepoState) -> None:
        """⚠ on a linked group whose projects are not all on its branch (rule E). Reads
        only each project's current branch (`git symbolic-ref`, which runs nothing of
        the repository's configuration)."""
        group = self._groups.group_of(state.root)
        if group is None or not group.linked:
            return
        heads = await repo_set.current_branches(self.runner, group.repos, {str(state.root): state.head.head})
        alert = repo_set.out_of_line(heads, group.branch)
        if self.group_alerts.get(group.id) != alert:
            if alert:
                self.group_alerts[group.id] = alert
            else:
                self.group_alerts.pop(group.id, None)
            self._groups_ui.changed()
            self._update_context_band()  # ⚠ in the group's bar too

    def _linked_group(self):
        """The open repository's group when it is linked, else None."""
        group = self._groups.group_of(self.repo.root) if self.repo else None
        return group if group is not None and group.linked else None

    def _sync_group_mode(self) -> None:
        """Group mode on when the open repository is in a linked group and was not
        opened alone (M28); rebuilt only when the group, its branch, its projects or
        the open repository change (this runs after every sidebar change)."""
        group = self._linked_group()
        wanted = group is not None and str(self.repo.root) != self._open_alone
        key = (group.id, group.branch, group.repos, str(self.repo.root)) if wanted else None
        if key == self._group_key:
            if self._group is not None and group.identity != self._group.identity:
                self._group.identity = group.identity  # ✎ in group mode (F)
                self._group.recombine()
            return
        self._group_key = key
        self._group_token += 1
        self._leave_group_mode()
        if wanted:
            self._run(self._enter_group_mode(group, self._group_token), ActionKind.INTERNAL)

    async def _enter_group_mode(self, group, token: int) -> None:
        try:
            repos = await self._open_group_repos(group)
        except ValueError as exc:
            if token != self._group_token:
                return
            if self.repo is not None:  # a click on the group's title tries again
                self._open_alone = str(self.repo.root)
            self._sync_group_mode()
            raise ValueError(f"{group.name}: group mode is off, this repository is open alone. {exc}") from None
        if token != self._group_token or self.repo is None:
            return  # another repository or mode was chosen meanwhile
        facade = GroupRepo(group.name, group.branch, group.identity, list(repos.values()))
        facade.connect("state-changed", self._on_group_state_changed)
        facade.connect("refresh-failed",
                       lambda g, message: g is self._group and self._toast_error("Refresh failed", None, message))
        self._group = facade
        self._workspace_page.set_repo(facade)
        self._group_push_page.set_group(facade)
        self._branches_page.set_group_repo(facade)
        self._repository_page.set_group_repo(facade)  # the projects in the modules' place
        self._pipelines_page.set_in_group(True)  # one repository at a time for now (M37)
        self._projects_shown = None  # the pages start with every project too
        self._group_bar.set_filter_text("")
        self._push_holder.set_visible_child_name("group")
        facade.recombine()  # every project was refreshed by _open_group_repos
        self._update_repo_title_text()
        self._groups_ui.changed()  # the sidebar selects the whole group

    def _leave_group_mode(self) -> None:
        """Back to the open project on the Workspace page."""
        if self._group is None:
            return
        self._drop_group(keep_key=True)
        if self.repo is not None:
            self._workspace_page.set_repo(self.repo)
            self._workspace_page.update(self.repo.state)
        self._update_context_band()
        self._update_repo_title_text()
        self._groups_ui.changed()  # the sidebar selects the open project again

    def _drop_group(self, keep_key: bool = False) -> None:
        """Forget the group facade (another repository is opened or it is closed)."""
        if self._group is not None:
            self._group.disconnect_by_func(self._on_group_state_changed)
            self._group = None
            self._group_push_page.set_group(None)
            self._branches_page.set_group_repo(None)
            self._repository_page.set_group_repo(None)
            self._pipelines_page.set_in_group(False)
            self._push_holder.set_visible_child_name("project")
            self._group_bar.set_visible(False)
            self._branch_bar.set_visible(True)
            # The branch bar is not updated in group mode (M29): fill it now.
            self._context_band.update(self.repo.state if self.repo else None)
        if not keep_key:
            self._group_key = None
            self._group_token += 1

    def _on_group_state_changed(self, facade: GroupRepo, state: RepoState) -> None:
        if facade is not self._group:
            return
        self._workspace_page.update(state)
        self._group_push_page.update()
        self._branches_page.update_group()
        self._repository_page.update(state)  # every project's branches read again (cached)
        self._update_context_band()
        self._update_group_sync()
        rows = self.project_rows()
        if rows != self._project_rows_seen:  # the sidebar's counts, live (M28)
            self._project_rows_seen = rows
            self._groups_ui.reload()
        GLib.idle_add(self._measure_pages)  # a project's rows can widen a page too

    def project_rows(self) -> dict:
        """path -> summaries.ProjectRow for the sidebar's rows of the group open in
        group mode (live counts, shown by the filter); empty otherwise."""
        facade = self._group
        if facade is None:
            return {}
        members = [(m.label, str(m.repo.root), m.repo.state) for m in facade.members]
        return summaries.project_rows(members, facade.branch, facade.remote, self._projects_shown)

    def project_row_clicked(self, path: str, add: bool) -> None:
        """A project's row in the sidebar (M28; owner, 2026-12-08 for the rules): a
        click shows only that project, Ctrl+click adds or removes it, a click on the
        only one shown shows all (`summaries.next_shown`)."""
        facade = self._group
        if facade is None:
            return
        labels = [m.label for m in facade.members]
        label = next((m.label for m in facade.members if str(m.repo.root) == path), None)
        if label is not None:
            self._set_projects_shown(summaries.next_shown(self._projects_shown, label, labels, add))

    def show_all_projects(self) -> None:
        """"Show all" on the group's header in the sidebar, or in the band."""
        self._set_projects_shown(None)

    def _set_projects_shown(self, shown: set[str] | None) -> None:
        if self._group is None or shown == self._projects_shown:
            return
        self._projects_shown = shown
        labels = [m.label for m in self._group.members]
        self._group_bar.set_filter_text(summaries.project_filter_text(shown, labels))
        self._on_projects_shown(shown)
        self._project_rows_seen = self.project_rows()
        self._groups_ui.reload()  # the rows shown are the selected ones

    def _on_projects_shown(self, shown: set[str] | None) -> None:
        """The project filter of the whole window (owner, 2026-12-08; the sidebar's
        rows since M28). It narrows what the Workspace and Branches pages show,
        never what an action does; the Push page stays whole (the commits shown are
        the commits sent) and says so."""
        if self._group is None:
            return
        self._workspace_page.set_projects_shown(shown)
        self._branches_page.set_projects_shown(shown)
        self._repository_page.set_projects_shown(shown)
        self._group_push_page.set_project_filter_on(shown is not None)

    def _update_context_band(self) -> None:
        """Group mode (M15): the group's bar instead of the branch bar, with the
        group's identity (F) and the group's remote chip holding each project's URL
        (M29). Otherwise the open project's identity and branch bar."""
        facade = self._group
        state = self.repo.state if self.repo else None
        in_group = facade is not None and facade.state is not None and state is not None
        self._branch_bar.set_visible(not in_group)
        self._group_bar.set_visible(in_group)
        if not in_group:
            self._context_band.update(state)
            return
        group = self._linked_group()
        remote = facade.remote
        projects = [(m.label, m.repo.state.remote(remote) if m.repo.state and remote else None)
                    for m in facade.members]
        self._context_band.update_group(replace(state, identity=facade.state.identity), facade,
                                        self.group_alerts.get(group.id) if group else None,
                                        summaries.group_remote_summary(projects, remote))

    def open_alone(self, path: str) -> None:
        """"Open alone" in a linked project's row menu (M28; owner, 2026-12-13): the
        project opens as a single repository and every action works on it alone; it
        stays in its group (nothing in settings.json changes). Ends with a click on
        the group's title or when another repository is opened."""
        group = self._groups.group_of(Path(path))
        self._open_alone = path
        self.open_repository(path)
        if group is not None:
            self.toast(f"{Path(path).name} is open alone: actions work on it only. "
                       f"Click {group.name} in the sidebar to work on the whole group again")

    def open_group_mode(self, group_id: str) -> None:
        """A click on a linked group's title in the sidebar: group mode, from a
        project opened alone (the same one stays open) or from another repository
        (the group's first project found opens)."""
        group = self._groups.group(group_id)
        if group is None or not group.linked:
            return
        if self.repo is not None and str(self.repo.root) in group.repos:
            if self._open_alone is not None:
                self._open_alone = None
                self._sync_group_mode()
            return
        path = next((p for p in group.repos if Path(p).is_dir()), None)
        if path is not None:
            self.open_repository(path)

    def _update_repo_title_text(self) -> None:
        repo, facade = self.repo, self._group
        group = self._linked_group() if facade is not None else None
        projects = summaries.plural(len(facade.members), "project") if facade is not None else ""
        branch_style.set_strip_group(self._strip, self._palette_name(group.color) if group else None,
                                     f"Group mode: {facade.name}, {projects} work as one" if facade else None)
        if facade is not None:
            self._repo_label.set_label(f"{facade.name} · {facade.branch} · {projects}")
            self._repo_label.set_tooltip_text(
                "Linked group: " + ", ".join(str(m.repo.root) for m in facade.members))
            self.set_title(f"{facade.name} – {APP_NAME}")
        else:
            self._repo_label.set_label(repo.name if repo else "No repository")
            self._repo_label.set_tooltip_text(str(repo.root) if repo else None)
            self.set_title(f"{repo.name} – {APP_NAME}" if repo else APP_NAME)
        self._repo_link.set_visible(facade is not None)

    @property
    def group_mode_id(self) -> str | None:
        """The linked group open in group mode (the sidebar selects all its projects)."""
        return self._group_key[0] if self._group is not None and self._group_key else None

    def _commit_target(self) -> Repo | GroupRepo | None:
        """What the Commit page acts on: the group in group mode, else the open repository."""
        return self._group or self.repo

    def _refresh(self) -> None:
        """Refresh on focus and from the menu: in group mode every project (the open
        one included), else the open repository."""
        if self._group is not None:
            self._group.request_refresh()
        elif self.repo is not None:
            self.repo.request_refresh()

    def _project_path(self, path: str) -> tuple[Repo, str] | None:
        """(project Repo, path inside it) for a path of the Commit page. In group mode a
        project's own folder has no single path to ignore or show: said in a toast."""
        if self._group is None:
            return (self.repo, path) if self.repo else None
        try:
            repo, inside = self._group.member_of(path)
        except ValueError:
            inside = "."
        if inside == ".":
            self.toast("Choose a file or folder inside a project")
            return None
        return repo, inside

    def group_branch_changed(self, branch: str) -> None:
        """Every project of the linked group is on `branch` now (a group switch, or a
        new branch made with "Switch to it"): it becomes the group's branch, and group
        mode is rebuilt for it."""
        linked = self._linked_group()
        if linked is not None:
            self._groups.link(linked.id, branch, linked.identity)
            self._groups_ui.changed()
            self._sync_group_mode()
