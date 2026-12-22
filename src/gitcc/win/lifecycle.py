"""Opening and closing repositories: open, created by the Init page, not found, its
work tree moved; each one's command history; the sidebar snapshot of its badges
(CLAUDE.md §4.8–§4.10, §4.13). Moved verbatim from window.py (refactoring R4)."""

from __future__ import annotations

import time
from pathlib import Path

from gi.repository import Adw

from gitcc import snapshots, system
from gitcc.git.history import CommandHistory, adopt_legacy, legacy_history_path, project_history_path
from gitcc.git.models import CommandRecord, RepoState
from gitcc.git.repo import NotARepositoryError, Repo
from gitcc.widgets import dialogs, summaries


class LifecycleMixin:
    """Uses: repo, runner, settings, toast, _run, _groups, _groups_ui, _history,
    _global_history, _console, _stack, _init_page, _workspace_page,
    _push_page, _branches_page, _repository_page, _pipelines_page, _page_workspace, _page_push,
    _page_branches, _page_pipelines, _page_repository,
    _fetch_button, _open_alone, _apply_saved_trust, _drop_group, _on_state_changed,
    _close_sidebar_overlay, _choose_folder, _update_recent_menu,
    _update_repo_indicator, _update_repo_title_text, _update_bars, _toast_error."""

    def open_repository(self, path: str | Path) -> None:
        self._close_sidebar_overlay()
        self._run(self._open_repository(Path(path)))

    async def _open_repository(self, path: Path, extra_records: list[CommandRecord] | None = None) -> bool:
        """Open `path`; `extra_records` (the commands that created it) are added to
        its history first."""
        try:
            repo = await Repo.open(self.runner, path)
        except NotARepositoryError as exc:
            # The next step, one click away (audit, usability).
            self.toast(str(exc), "Make it a repository…",
                       on_click=lambda: (self._init_page.prefill_new(str(path)),
                                         self._stack.set_visible_child_name("init")))
            return False
        if repo.worktree_elsewhere is not None and not await self._confirm_worktree_elsewhere(repo):
            return False
        if self.repo is not None:
            self.repo.disconnect_by_func(self._on_state_changed)
            self.repo.disconnect_by_func(self._on_refresh_failed)
            self.repo.disconnect_by_func(self._on_notice)
        self._drop_group()  # rebuilt for the new repository (_sync_group_mode)
        if str(repo.root) != self._open_alone:
            self._open_alone = None  # another open ends "Open alone" (M28)
        self.repo = repo
        self._apply_saved_trust(repo)
        repo.connect("state-changed", self._on_state_changed)
        repo.connect("refresh-failed", self._on_refresh_failed)
        repo.connect("notice", self._on_notice)

        self._history = CommandHistory(project_history_path(repo.git_common_dir))
        try:  # an older version's history inside .git: copied once (audit M3)
            adopt_legacy(self._history, legacy_history_path(repo.git_common_dir))
        except OSError:
            pass
        self._append_history(self._history, extra_records or [])
        self._console.set_project(repo.name, str(repo.root))
        self._console.load_history(self._history.load())
        self._workspace_page.set_repo(repo)
        self._push_page.set_repo(repo)
        self._branches_page.set_repo(repo)
        self._repository_page.set_repo(repo)
        self._pipelines_page.set_repo(repo)
        self._init_page.set_context(self.runner, repo.root)
        self.settings.add_recent(repo.root)
        self._groups.remember(repo.root)
        self._update_recent_menu()
        self._show_repository(repo)
        await repo.refresh()
        self._stack.set_visible_child_name(summaries.page_after_open(self._stack.get_visible_child_name()))
        if system.on_windows_drive(repo.root):  # WSL: slow there (owner, 2026-12-19)
            self.toast(system.WINDOWS_DRIVE_REPOSITORY)
        return True

    async def _confirm_worktree_elsewhere(self, repo: Repo) -> bool:
        """The repository's configuration (core.worktree) points its work tree to
        another folder than the one opened: its files there would be listed, staged
        and pushed. Ask first (CLAUDE.md §4.10)."""
        return await dialogs.ask(
            self, "Files from another folder",
            (f"You opened {repo.worktree_elsewhere}, but this repository's configuration "
             f"(core.worktree) makes Git work on the files of {repo.root}. Everything "
             "shown, staged, committed and pushed would come from there.\n\n"
             "Open it only if you set this up yourself."),
            ("open", "Open anyway"))

    @staticmethod
    def _append_history(history: CommandHistory, records: list[CommandRecord]) -> None:
        for record in records:
            try:
                history.append(record)
            except OSError as exc:
                print(f"gitcc: cannot write history: {exc}")

    async def _open_created(self, path: Path, records: list[CommandRecord]) -> None:
        """A clone or new working repository: open it, with its creation commands
        copied into its history (CLAUDE.md §4.9)."""
        if await self._open_repository(path, records):
            self.toast(f"{path.name} is ready")

    async def _new_repository_created(self, local: str, target: str, bare: bool, remote: str,
                                      initialized: bool, records: list[CommandRecord]) -> None:
        """"New repository" ran (mockup M7b). Its commands also go to the history of
        a new folder that accepts pushes. The local repository is opened with them in
        its history; when it existed already and got a remote, its Push page shows
        what goes there. Without a local folder, the new push target is not opened."""
        if target and not bare:
            await self._copy_to_history(Path(target), records)
        if not local:
            self.toast(f"{'Bare repository' if bare else 'Repository'} created: {Path(target).name}")
            return
        path = Path(local)
        if self.repo is not None and self.repo.root == path:
            # Already open: the commands run in it are in its history already.
            records = [r for r in records if not Path(r.cwd).is_relative_to(path)]
        if not await self._open_repository(path, records):
            return
        if remote and not initialized:
            self.repo.select_remote(remote)  # the new remote, on every page
            self._stack.set_visible_child_name("push")
            self.toast(f"{path.name}: remote {remote} added")
        else:
            # The next step, said (audit, usability): its files are not committed yet.
            self.toast(f"{path.name} is ready: commit your files" + (f", then push to {remote}." if remote else "."))

    async def _copy_to_history(self, path: Path, records: list[CommandRecord]) -> None:
        try:
            target = await Repo.open(self.runner, path)
        except NotARepositoryError:
            return
        if self.repo is not None and self.repo.root == target.root:
            # Commands run inside the open repository are already in its history.
            records = [r for r in records if not Path(r.cwd).is_relative_to(target.root)]
        self._append_history(CommandHistory(project_history_path(target.git_common_dir)), records)

    def _show_repository(self, repo: Repo | None) -> None:
        has_repo = repo is not None
        for page in (self._page_workspace, self._page_push, self._page_branches, self._page_pipelines,
                     self._page_repository):
            page.set_visible(has_repo)
        self._fetch_button.set_sensitive(has_repo)
        self._update_repo_indicator()
        self._update_repo_title_text()
        if not has_repo:
            self._console.set_project(None)
            self._stack.set_visible_child_name("init")
            self._on_state_changed(None, None)
        self._update_bars()

    def _on_refresh_failed(self, _repo, message: str) -> None:
        if self.repo and not self.repo.root.exists():
            self._confirm_forget(self.repo.root)
            self._close_repository()
        elif self.repo and self.repo.worktree_moved is not None:
            # The work tree is now another folder (CLAUDE.md §4.10): every command
            # is refused; close the repository and say why.
            self._close_repository()
            dialogs.inform(self, "Files from another folder", message)
        else:
            self._toast_error("Refresh failed", None, message or "No message from Git.")

    def _close_repository(self) -> None:
        self._drop_group()
        self.repo = None
        self._workspace_page.set_repo(None)
        self._push_page.set_repo(None)
        self._branches_page.set_repo(None)
        self._repository_page.set_repo(None)
        self._pipelines_page.set_repo(None)
        self._init_page.set_context(self.runner, None)
        self._history = self._global_history
        self._console.load_history(self._history.load())
        self._show_repository(None)

    def _confirm_forget(self, root: Path) -> None:
        """The open repository's folder was deleted or moved (CLAUDE.md §4.10)."""
        def chosen(response: str) -> None:
            if response == "remove":
                self._groups.forget(root)  # also out of its group; the folder is gone anyway
                self._update_recent_menu()
            else:
                self._choose_folder()

        dialogs.choose(
            self, "Repository not found",
            (f"{root} no longer exists: it was deleted or moved. "
             "Open another repository, or remove this one from the list."),
            [("remove", "Remove from list", Adw.ResponseAppearance.DEFAULT),
             ("open", "Open another…", Adw.ResponseAppearance.SUGGESTED)],
            chosen, default="open", cancel_label="Keep in list")

    def _on_notice(self, _repo, message: str) -> None:
        self.toast(message)

    def _remember_snapshot(self, state: RepoState) -> None:
        """The sidebar badges of the open repository follow every refresh; they are
        stored (counts and time only) for when it is no longer open (D2)."""
        key = str(state.root)
        stored = snapshots.load_all(self.settings.get(snapshots.KEY))
        snapshot = snapshots.from_state(state, time.time())
        changed = not snapshot.same_counts(stored.get(key))
        all_stored = {path: snapshots.to_dict(s) for path, s in stored.items()}
        all_stored[key] = snapshots.to_dict(snapshot)
        # Written when the counts change; the time alone waits for the next save.
        self.settings.update(save=changed, **{snapshots.KEY: all_stored})
        if changed:
            self._groups_ui.changed()
