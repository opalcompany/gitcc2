"""The Commit page's actions (CLAUDE.md §4.4, §4.15) and the Files page's "Use this
version": commit and group commit, undo, discard, staging (folders as explicit lists,
after the sensitive files check, §3), stage anyway, ignore, show in Files. Moved
verbatim from window.py (refactoring R4); milestone 27 (Workspace) works here.
"""

from __future__ import annotations

from pathlib import Path

from gi.repository import Adw, Gtk

from gitcc import config
from gitcc.git import repo_set
from gitcc.git.discard import DiscardPlan, plan_discard
from gitcc.git.file_versions import UseVersionPlan, use_version_sentence
from gitcc.git.group_repo import GroupRepo, split_paths, trailer_id
from gitcc.git.ignore import IgnoreWhat, append_everywhere, append_line, ignore_choices, ignore_line, write_problem
from gitcc.git.models import Operation
from gitcc.git.repo import Repo
from gitcc.git.runner import GitError, display_command
from gitcc.git.sensitive import is_folder_pathspec, plan_folder_staging, sensitive_paths
from gitcc.widgets import background, dialogs, summaries
from gitcc.widgets.action_gate import ActionKind
from gitcc.widgets.confirm_dialog import show_summary
from gitcc.widgets.confirm_text import commit_summary, group_commit_summary
from gitcc.widgets.merge_steps import StepView
from gitcc.widgets.ignore_dialog import (
    show_ignore_dialog,
    show_ignore_files_dialog,
    show_ignore_group_files_dialog,
)


class CommitMixin:
    """Uses: repo, toast, _run, _group, _stack, _workspace_page,
    _last_group_commit, _pending_group_commit, _commit_target, _project_path."""

    # -- commit and undo ----------------------------------------------------------------

    def _confirm_commit(self, message: str, amend: bool, then=None, fresh: bool = False,
                        step: StepView | None = None) -> None:
        """"Commit n files": the summary first (owner, 2026-12-15; confirm_text.
        commit_summary): files by type, identity, message, what an amend replaces,
        sensitive files among every staged file. Group mode the same (owner,
        2026-12-16: the group gaps; confirm_text.group_commit_summary), every project
        at once. `then`: runs after a commit that succeeded ("Merge…" window, "Then
        commit" with "Then delete"); `fresh`: the status is read first (right after
        a pack, the state may not show its staged files yet). `step`: "Then commit"
        as a later step of a merge (merge_steps): skipped, the message goes to the
        Workspace page's box and a toast says it, with a button to go there."""
        if self._group is not None:
            background.start(self._summarize_group_commit(self._group, message, then, fresh, step))
            return
        if self.repo is not None and self.repo.state is not None:
            background.start(self._summarize_commit(self.repo, message, amend, then, fresh, step))

    def _commit_step_skipped(self, message: str, step: StepView) -> None:
        self._workspace_page.restore_message(message)
        self.toast(step.skipped, "Workspace", "win.page::workspace")

    async def _summarize_group_commit(self, group: GroupRepo, message: str, then=None, fresh: bool = False,
                                      step: StepView | None = None) -> None:
        """The group commit's summary (§4.15: like one repository): files by type of
        every project, the group's branch and identity, each project's count, the
        sensitive files check on every staged file, the projects whose identity
        gitcc writes first (rule F, a warning here)."""
        state = await group.refresh() if fresh else group.state
        if self._group is not group or state is None:
            return  # group mode changed meanwhile
        mismatched = tuple(group.identity_mismatches())
        summary = group_commit_summary(state, group.labels, message, config.current().sensitive_patterns(),
                                       list(mismatched), group.identity)
        skipped = (lambda: self._commit_step_skipped(message, step)) if step is not None else None
        show_summary(self, summary,
                     lambda: self._run(lambda: self._group_commit(group, message, confirmed=mismatched), then=then),
                     on_cancel=skipped, step=step)

    async def _summarize_commit(self, repo: Repo, message: str, amend: bool, then=None,
                                fresh: bool = False, step: StepView | None = None) -> None:
        if fresh:
            await repo.refresh()
        last = None
        if amend:
            try:
                _oid, short, subject = await repo.head_commit()
                last = (short, subject)
            except GitError:
                last = None  # the summary says it without the commit's id
        if repo is not self.repo or repo.state is None:
            return  # another repository was opened meanwhile
        summary = commit_summary(repo.state, message, amend, last, config.current().sensitive_patterns())
        skipped = (lambda: self._commit_step_skipped(message, step)) if step is not None else None
        show_summary(self, summary, lambda: self._run(lambda: self._commit(message, amend), then=then),
                     on_cancel=skipped, step=step)

    async def _commit(self, message: str, amend: bool) -> bool:
        """True when the commit was made (for what follows it, `_run(then=)`)."""
        if self._group is not None:
            return await self._group_commit(self._group, message)
        if not self.repo:
            return False
        state = self.repo.state
        staged = sum(1 for c in state.status.changes if c.has_staged) if state else 0
        self._workspace_page.set_busy(True)
        try:
            await self.repo.commit(message, amend)  # on failure the message stays in the box
        finally:
            self._workspace_page.set_busy(False)
        self._workspace_page.commit_done()
        if amend:
            self.toast("Amended the last commit")
            return True
        text = f"Committed {summaries.plural(staged, 'file')}"
        state = await self.repo.refresh()
        # Something to push: on to the Push page (summaries.push_after_commit).
        if summaries.push_after_commit(state):
            self._stack.set_visible_child_name("push")
        if state.can_undo_last_commit:
            self.toast(text, "Undo", "win.undo-commit")
        else:
            self.toast(text)
        return True

    async def _group_commit(self, group: GroupRepo, message: str, confirmed: tuple[str, ...] = ()) -> bool:
        """Group commit (M16): one warning for projects whose identity is not the
        group's (F), then GroupRepo.commit (it checks every project first: nothing
        runs anywhere if one fails the check). A failure half way is shown per project
        with Retry failed, which reuses the same Group-Commit id; nothing is undone.
        `confirmed`: the projects the summary named for it (group_commit_summary
        warns of the identity); any other one, or a retry, asks here."""
        mismatched = group.identity_mismatches()
        if set(mismatched) - set(confirmed) and not await self._confirm_group_identity(group, mismatched):
            return False
        pending = self._pending_group_commit
        retry_id = pending[1] if pending is not None and pending[0] == message else None
        state = group.state
        files = sum(1 for c in state.status.changes if c.has_staged) if state else 0
        self._workspace_page.set_busy(True)
        try:
            commit_id, results = await group.commit(message, retry_id)
        finally:
            self._workspace_page.set_busy(False)
        done = [r.project for r in results if r.status is repo_set.Status.DONE]
        failed = [r for r in results if r.status is repo_set.Status.FAILED]
        if done:
            before = self._last_group_commit
            earlier = before[1] if before is not None and before[0] == commit_id else []
            self._last_group_commit = (commit_id, earlier + done)
        if failed:
            self._pending_group_commit = (message, commit_id)  # the message stays in the box
            self._show_group_commit_results(group, message, results)
            return False
        self._pending_group_commit = None
        self._workspace_page.commit_done()
        # On to the group's Push page (M17), as after a single commit with something to
        # push (summaries.push_after_commit): the new commits are there.
        if not any(m.repo.state and m.repo.state.operation is not Operation.NONE for m in group.members):
            self._stack.set_visible_child_name("push")
        projects = self._last_group_commit[1] if self._last_group_commit else done
        self.toast(f"Committed {summaries.plural(files, 'file')} in {summaries.join_names(projects)}",
                   "Undo", "win.undo-commit")
        return True

    async def _confirm_group_identity(self, group: GroupRepo, projects: list[str]) -> bool:
        """Rule F: one warning listing the projects that get the group's identity."""
        name, email = group.identity
        return await dialogs.ask(
            self, f"Commit as {name} <{email}>?",
            ("These projects have another identity. gitcc writes the group's into each "
             "of them (git config --local user.name and user.email; your global "
             "configuration does not change), then commits."),
            ("write", "Write and commit"), dialogs.item_list(projects),
            appearance=Adw.ResponseAppearance.SUGGESTED, default_action=True)

    def _show_group_commit_results(self, group: GroupRepo, message: str, results: list) -> None:
        done = [r.project for r in results if r.status is repo_set.Status.DONE]
        failed = [r.project for r in results if r.status is repo_set.Status.FAILED]
        dialogs.project_results(
            self, "The group commit did not finish",
            (f"Committed in {summaries.join_names(done) or 'no project'}; failed in "
             f"{summaries.join_names(failed)}. Nothing was undone. Fix the problem, then "
             "retry: projects already committed are skipped, and the same Group-Commit "
             "id is used, so the commits stay together."),
            [(f"{r.project}: {r.message}", r.status.value) for r in results],
            lambda: self._group is group and self._run(lambda: self._group_commit(group, message)))

    async def _group_undo_id(self) -> str | None:
        """The group commit Undo is about: the open project's newest commit when it
        carries a Group-Commit line; else the last group commit made here, if the open
        project was skipped by it. None: undo the open project's commit alone."""
        state = self.repo.state if self.repo else None
        if self._group is None or state is None or state.head.unborn:
            return None
        own = trailer_id(await self.repo.last_commit_message())
        if own is not None:
            return own
        last = self._last_group_commit
        label = next((m.label for m in self._group.members if m.repo is self.repo), None)
        return last[0] if last is not None and label not in last[1] else None

    async def _confirm_group_undo(self, group: GroupRepo, commit_id: str) -> None:
        targets = await group.undo_targets(commit_id)  # ValueError (pushed somewhere): a toast
        if not targets:
            raise ValueError("That group commit is no longer the newest one anywhere; nothing was undone.")
        dialogs.confirm(
            self, "Undo the group commit?",
            (f"Its commit is removed from {group.branch} in each project below. The changes "
             "stay staged and the message goes back to the commit box (git reset --soft "
             "HEAD~1 in each). Nothing is lost."),
            ("undo", "Undo group commit"),
            lambda: self._group is group and self._run(lambda: self._group_undo(group, commit_id, len(targets))),
            dialogs.item_list([f"{label}  {oid[:7]}" for label, oid in targets]),
            appearance=Adw.ResponseAppearance.DEFAULT, default_action=True)

    async def _group_undo(self, group: GroupRepo, commit_id: str, count: int) -> None:
        message = await group.undo(commit_id)
        self._last_group_commit = None
        self._pending_group_commit = None
        self._stack.set_visible_child_name("workspace")
        where = summaries.plural(count, "project")
        if self._workspace_page.restore_message(message):
            self.toast(f"Undid the group commit in {where}; its changes are staged again")
        else:
            self.toast(f"Undid the group commit in {where}. Your text in the message box was kept, "
                       "so the old message was not restored.")

    async def _confirm_undo(self) -> None:
        """Undo last commit (CLAUDE.md §4.4), from the commit toast or the Push page.
        The confirmation names the commit; Repo checks the rules again on execution.
        In group mode, a group commit is undone in every project, all or none."""
        commit_id = await self._group_undo_id()
        if commit_id is not None:
            await self._confirm_group_undo(self._group, commit_id)
            return
        if not self.repo or not self.repo.state or not self.repo.state.can_undo_last_commit:
            self.toast("The last commit cannot be undone (pushed, a merge, or the first commit).")
            return
        oid, short, summary = await self.repo.head_commit()
        dialogs.confirm(
            self, "Undo the last commit?",
            (f"Commit {short} “{summary}” is removed from {self.repo.state.head.head}. "
             "Its changes stay staged and its message goes back to the commit box "
             "(git reset --soft HEAD~1). Nothing is lost."),
            ("undo", "Undo commit"), lambda: self._run(lambda: self._undo(oid, short)),
            appearance=Adw.ResponseAppearance.DEFAULT, default_action=True)

    async def _undo(self, oid: str, short: str) -> None:
        message = await self.repo.undo_last_commit(oid)
        self._stack.set_visible_child_name("workspace")
        if self._workspace_page.restore_message(message):
            self.toast(f"Undid commit {short}; its changes are staged again")
        else:
            self.toast(f"Undid commit {short}. Your text in the message box was kept, "
                       "so the old message was not restored.")

    # -- discard and staging ------------------------------------------------------------

    def _on_discard_requested(self, _page, path: str, is_folder: bool) -> None:
        """Discard changes… (CLAUDE.md §3, §4.4): the confirmation names every file
        that changes; untracked files are deleted only if the user ticks that."""
        target = self._commit_target()  # group mode: GroupRepo.discard splits it per project
        if target is None or target.state is None:
            return
        plan = plan_discard(target.state.status.changes, path, is_folder)
        shown = f"{path}/" if is_folder and path else (path or "the whole repository")
        if plan.empty:
            self.toast(f"Nothing to discard in {shown}")
            return

        # Every file that changes, in sections (F23, M9).
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        for title, paths in (("Go back to the last commit", plan.restored),
                             ("Deleted (added since the last commit)", plan.deleted_new)):
            if paths:
                box.append(dialogs.titled_list(f"{title} · {len(paths)}", list(paths)))
        untracked = Gtk.CheckButton()
        if plan.untracked:
            n = len(plan.untracked)
            untracked.set_label(f"Also delete {summaries.plural(n, 'untracked file')} "
                                "(never committed, cannot be recovered)")
            box.append(untracked)
            box.append(dialogs.item_list(list(plan.untracked)))

        def discard() -> None:
            if self._commit_target() is target:
                delete = untracked.get_active()
                self._run(lambda: self._discard(target, plan, delete, shown))

        dialog = dialogs.confirm(
            self, f"Discard changes in {shown}?",
            "Your uncommitted changes to these files are lost. This cannot be undone.",
            ("discard", "Discard"), discard, box)
        if not (plan.restored or plan.deleted_new):
            # Only untracked files: the dialog is pointless unless they are ticked.
            dialog.set_response_enabled("discard", False)
            untracked.connect("toggled", lambda b: dialog.set_response_enabled("discard", b.get_active()))

    async def _discard(self, repo: Repo | GroupRepo, plan: DiscardPlan, delete_untracked: bool, shown: str) -> None:
        await repo.discard(plan, delete_untracked)
        self.toast(f"Discarded changes in {shown}")

    def _run_on_target(self, method: str, *args) -> None:
        """Stage or unstage on the Commit page, on the group (group mode) or the open
        repository: ticks, queued one after the other (ActionKind.STAGING)."""
        target = self._commit_target()
        if target is not None:
            self._run(lambda: getattr(target, method)(*args), ActionKind.STAGING)

    def _on_stage_requested(self, paths: list[str]) -> None:
        """Single files are staged as asked. Folders: see _stage_folders."""
        repo = self._commit_target()
        if repo is None:
            return
        if not any(is_folder_pathspec(p) for p in paths):
            self._run_on_target("stage", paths)
            return
        self._run(lambda: self._stage_folders(repo, paths), ActionKind.STAGING)

    async def _stage_folders(self, repo: Repo | GroupRepo, paths: list[str]) -> None:
        """A folder is staged as the explicit list of its changed files, read again
        right now, after looking for new files that may hold secrets
        (`safety.sensitive_patterns`, CLAUDE.md §4.4). `git add -- folder/` would
        also take a file created after the check (e.g. a .env written in a
        terminal a moment ago) without anyone seeing it. In group mode a project
        node is such a folder; "Ignore these…" writes each file's line into its
        own project's file (owner, 2026-12-08)."""
        folders = [p for p in paths if is_folder_pathspec(p)]
        only = self._workspace_page.stage_filter()  # with a filter: the files shown (M20)
        changes = (await repo.refresh()).status.changes
        plan = plan_folder_staging(changes, paths, config.current().sensitive_patterns(), only)
        if not plan.everything:
            return  # nothing of it is shown any more
        risky = list(plan.risky)
        if not risky:
            await repo.stage_listed(list(plan.everything))
            return

        others = len(plan.without_risky)
        actions = [("ignore", "Ignore these…", Adw.ResponseAppearance.DEFAULT),
                   ("all", "Stage everything", Adw.ResponseAppearance.DESTRUCTIVE),
                   ("without", "Stage without these", Adw.ResponseAppearance.SUGGESTED)]

        def ignored(lines: list[str], file: Path) -> None:
            try:
                written = sum(append_line(file, line) for line in lines)
            except (OSError, ValueError) as exc:
                self.toast(f"Nothing was staged: {getattr(exc, 'strerror', None) or exc}")
                repo.request_refresh()
                return
            where = file.name if file.name == ".gitignore" else "info/exclude"
            # A new .gitignore at the root belongs to a staged root folder.
            extra = [".gitignore"] if file == repo.root / ".gitignore" and "." in folders else []
            self._run(repo.stage_listed(sorted({*plan.without_risky, *extra})), ActionKind.STAGING)
            self.toast(f"Added {summaries.plural(written, 'line')} to {where}; staged the rest")

        def ignored_in_projects(shared: bool) -> None:
            """Group mode (owner, 2026-12-08): each file in its own project's file;
            every target checked before any is written."""
            group = repo
            by_project = split_paths(risky, group.labels)
            targets = {label: (group.member(label).root / ".gitignore" if shared
                               else group.member(label).exclude_path) for label in by_project}
            refused = [f"{label}: {p}" for label, file in targets.items() if (p := write_problem(file))]
            if refused:
                dialogs.inform(self, "Nothing was ignored or staged", "; ".join(refused))
                repo.request_refresh()
                return
            written = 0
            try:
                for label, paths in by_project.items():
                    written += sum(append_line(targets[label], ignore_line(IgnoreWhat.FILE, p)) for p in paths)
            except (OSError, ValueError) as exc:
                self.toast(f"Not every line was written, nothing was staged: {getattr(exc, 'strerror', None) or exc}")
                repo.request_refresh()
                return
            # A new .gitignore belongs to a staged project folder (or every project, ".").
            extra = [f"{label}/.gitignore" for label in by_project
                     if shared and ("." in folders or f"{label}/" in folders)]
            self._run(repo.stage_listed(sorted({*plan.without_risky, *extra})), ActionKind.STAGING)
            where = ".gitignore" if shared else "info/exclude"
            self.toast(f"Added {summaries.plural(written, 'line')} to {where} in "
                       f"{summaries.plural(len(by_project), 'project')}; staged the rest")

        def chosen(response: str) -> None:
            if response == "without":
                self._run(repo.stage_listed(list(plan.without_risky)), ActionKind.STAGING)
            elif response == "all":
                self._run(repo.stage_listed(list(plan.everything)), ActionKind.STAGING)
            elif isinstance(repo, GroupRepo):
                entries = [f"{label}: {ignore_line(IgnoreWhat.FILE, p)}"
                           for label, paths in split_paths(risky, repo.labels).items() for p in paths]
                show_ignore_group_files_dialog(self, entries, ignored_in_projects, repo.request_refresh)
            else:
                show_ignore_files_dialog(self, repo.root, risky, repo.exclude_path, ignored,
                                         repo.request_refresh)

        dialogs.choose(
            self, "This folder contains files that may hold secrets",
            (f"{summaries.plural(len(risky), 'new file has', 'new files have')} a name often used "
             "for passwords or keys. Once committed and pushed, the content leaves this computer. "
             f"The other {summaries.plural(others, 'file')} of the folder "
             f"{'is' if others == 1 else 'are'} staged either way."),
            actions, chosen,
            dialogs.item_list(risky), dialogs.explanation(
                "Names are checked against safety.sensitive_patterns in the configuration file "
                "(.env, SSH keys, *.pem, *.key, …). Turn the check off with safety.warn_sensitive.",
                "Details"),
            on_cancel=repo.request_refresh)  # the checkbox goes back to git's state

    def _on_stage_ignored_requested(self, _page, path: str, rule: str) -> None:
        """"Stage anyway" on an ignored file (M20): always asked, naming the rule;
        a name matching safety.sensitive_patterns is said first (ignored files are
        often ignored for a reason). `git add -f` for that one file."""
        repo = self._commit_target()
        if repo is None:
            return
        cfg = config.current()
        risky = bool(sensitive_paths([path], cfg["safety.sensitive_patterns"]))
        def stage() -> None:
            if self._commit_target() is repo:
                self._run(lambda: self._stage_ignored(repo, path), ActionKind.STAGING)

        dialogs.confirm(
            self, f"Stage {path.rsplit('/', 1)[-1]} anyway?",
            (f"{path} is {rule}. Staging it tracks it from now on (git add -f); the rule stays, "
             "so the other files it matches stay ignored."),
            ("stage", "Stage anyway"), stage,
            dialogs.note("Its name matches safety.sensitive_patterns: it may hold secrets. Once committed "
                         "and pushed, its content leaves this computer.", warning=True) if risky else None,
            dialogs.note(display_command(["git", "add", "-f", "--", path])),
            appearance=Adw.ResponseAppearance.DESTRUCTIVE if risky else Adw.ResponseAppearance.SUGGESTED)

    async def _stage_ignored(self, repo, path: str) -> None:
        await repo.stage_ignored(path)
        self.toast(f"Staged {path} (it is tracked from now on)")

    # -- ignore -------------------------------------------------------------------------

    def _on_ignore_requested(self, _page, path: str, is_folder: bool) -> None:
        target = self._project_path(path)  # group mode: the project's own ignore files
        if target is not None:
            self._run(self._ignore(target[0], target[1], is_folder))

    async def _ignore(self, repo: Repo, path: str, is_folder: bool) -> None:
        # Per choice, the tracked files its line covers: "every .venv folder" reaches
        # beyond the folder clicked (owner, 2026-12-08).
        lines = {what: ignore_line(what, path) for what in ignore_choices(path, is_folder)}
        tracked = {what: await repo.tracked_matching(line) for what, line in lines.items()}
        # Group mode: the same line in every project (owner, 2026-12-08); what it
        # covers there, as group paths.
        group = self._group
        everywhere = None
        if group is not None:
            everywhere = {what: [] for what in lines}
            for member in group.members:
                for what, line in lines.items():
                    everywhere[what] += [f"{member.label}/{p}" for p in await member.repo.tracked_matching(line)]

        def confirmed(line: str, file: Path, untrack: list[str], in_every_project: bool) -> None:
            if in_every_project and group is not None:
                shared = file == repo.root / ".gitignore"
                self._run(self._write_ignore_everywhere(group, line, shared, untrack))
            else:
                self._run(self._write_ignore(repo, path, line, file, untrack))

        show_ignore_dialog(self, repo.root, path, is_folder, tracked, repo.exclude_path, confirmed,
                           everywhere, len(group.members) if group is not None else 0)

    async def _write_ignore_everywhere(self, group: GroupRepo, line: str, shared: bool,
                                       untrack: list[str]) -> None:
        """The line into every project's .gitignore (or info/exclude): every file is
        checked before any is written; the files to untrack (group paths, the list
        the dialog showed) leave the index of their own project, whose programs are
        read again first (stop_tracking_files)."""
        if group is not self._group:
            return  # group mode changed while the dialog was open
        targets = {m.label: (m.repo.root / ".gitignore" if shared else m.repo.exclude_path) for m in group.members}
        result = append_everywhere(targets, line)
        for label, files in split_paths(untrack, group.labels).items():
            await group.member(label).stop_tracking_files(files)
        group.request_refresh()
        text = summaries.group_ignore_text(line, ".gitignore" if shared else "info/exclude", result)
        if result.failed:
            dialogs.inform(self, "Ignore… did not reach every project", text,
                           dialogs.item_list([f"{label}: {reason}" for label, reason in result.failed]))
        else:
            self.toast(text)

    async def _write_ignore(self, repo: Repo, path: str, line: str, file: Path, untrack: list[str]) -> None:
        written = append_line(file, line)
        await repo.stop_tracking_files(untrack)  # exactly the files the dialog listed
        rule = await repo.check_ignore(path)
        repo.request_refresh()
        where = file.name if file.name == ".gitignore" else "info/exclude"
        done = f"Added {line} to {where}" if written else f"{where} already had {line}"
        if rule:
            self.toast(f"{done}. Matching rule: {rule}")
        else:
            self.toast(f"{done}, but Git does not report {path} as ignored. "
                       "A later rule may override it.")

    # -- the file panel of the Workspace page (M26 Files page, joined in M27) -----------

    def _show_in_files(self, path: str) -> None:
        """"Show in Workspace" (Push pages): the Workspace page with the file selected
        and its History, the filters widened if they hide it (WorkspacePage.reveal).
        In group mode the path is a group path, as the page's tree."""
        self._stack.set_visible_child_name("workspace")
        self._workspace_page.reveal(path)

    def _on_use_version_requested(self, _page, path: str, source: str, where: str) -> None:
        """"Use this version…" (file panel, F4; the explorer's Copy file moved here):
        the plan is read first (Repo.use_version_plan: refused when the commit has no
        such file), then always asked, naming the file, where the version comes from
        and what is lost for good, in words: uncommitted changes, or a file never
        committed (untracked or ignored; security review 2026-12-14, (c)). Destructive
        button whenever something is lost. Repo.use_version reads the plan again. In
        group mode `path` is a group path: the file's project runs it, with the path
        inside it (`source` is that project's commit or branch)."""
        group = self._group
        target = self._project_path(path)
        if target is None:
            return
        repo, inside = target
        self._run(lambda: self._confirm_use_version(repo, inside, source, where, path, group))

    async def _confirm_use_version(self, repo: Repo, inside: str, source: str, where: str, path: str,
                                   group: GroupRepo | None) -> None:
        plan = await repo.use_version_plan(source, inside)
        lost = plan.loss is not None and not plan.same
        name = path.rsplit("/", 1)[-1]
        command = display_command(["git", "restore", f"--source={plan.source_oid[:7]}", "--staged",
                                   "--worktree", "--", inside])

        def use() -> None:
            if repo is self.repo or (group is not None and group is self._group):
                self._run(lambda: self._use_version(repo, plan, where, path, group))

        dialogs.confirm(
            self, f"Use the version of {name} from {where}?",
            (f"The version of {path} from {where} replaces the file on disk and is staged, ready to commit. "
             f"{where[0].upper()}{where[1:]} does not change. {use_version_sentence(plan)}"),
            ("use", "Replace the file" if lost else "Use this version"), use,
            dialogs.note(f"In {path.split('/', 1)[0]}: {command}" if group is not None else command),
            appearance=Adw.ResponseAppearance.DESTRUCTIVE if lost else Adw.ResponseAppearance.SUGGESTED)

    async def _use_version(self, repo: Repo, plan: UseVersionPlan, where: str, shown: str,
                           group: GroupRepo | None) -> None:
        try:
            await repo.use_version(plan)
        finally:
            if group is not None:
                group.request_refresh()  # the project refreshed itself; the group's tree follows
        self.toast(f"{shown} is now the version from {where}: it is among your changes and staged")
