"""Fetch and pull (CLAUDE.md §4.7), the Push and Pull badges, the one remote
selection (§4.2), single repository and group. Moved verbatim from window.py
(refactoring R4); milestone 30's "Make default" (`_make_default`)."""

from __future__ import annotations

from gi.repository import Adw

from gitcc.git import repo_set
from gitcc.git.group_repo import GroupDivergedError, GroupRepo
from gitcc.git.models import Operation, RepoState
from gitcc.git.repo import NotFastForwardError
from gitcc.git.sync import fetch_remote
from gitcc.widgets import branch_style, dialogs, summaries, upstream_text


class SyncMixin:
    """Uses: repo, toast, _run, _group, _stack, _branches_page, _group_push_page,
    _push_content, _pull_content, _push_button, _pull_button, _fetch_button,
    _page_push, _fetch_action, _pull_action, _update_context_band, _open_merge_window."""

    @staticmethod
    def _pull_target(state: RepoState | None):
        """The selected remote branch, if pulling makes sense now (else None)."""
        if state is None or state.head.detached or state.operation is not Operation.NONE:
            return None
        return next((b for b in state.remote_branches if b.name == state.compare_ref), None)

    def _fetch(self) -> None:
        """Header button: fetch only the remote of the selected remote branch; in
        group mode the group's remote in every project."""
        if self._group is not None:
            self._run(self._group_fetch(self._group, all_remotes=False))
            return
        remote = fetch_remote(self.repo.state if self.repo else None)
        if remote is not None:
            self._run_on_repo("fetch", remote)

    def _fetch_all(self) -> None:
        if self._group is not None:
            self._run(self._group_fetch(self._group, all_remotes=True))
        else:
            self._run_on_repo("fetch_all")

    async def _group_fetch(self, group: GroupRepo, all_remotes: bool) -> None:
        """Group fetch: checked in every project first (GroupRepo.fetch); a fetch
        that fails in one project is shown per project (nothing to undo: a fetch
        only updates the remote branches here)."""
        results = await group.fetch(all_remotes)
        failed = [r for r in results if r.status is repo_set.Status.FAILED]
        what = "every remote" if all_remotes else group.remote
        if not failed:
            self.toast(f"Fetched {what} in {summaries.plural(len(results), 'project')}")
            return
        dialogs.inform(self, f"Fetch failed in {summaries.join_names([r.project for r in failed])}",
                       "The other projects were fetched. Nothing else changed.",
                       dialogs.item_list([(f"{r.project}: {r.message}" if r.message else r.project, r.status.value)
                                          for r in results], monospace=False))

    async def _group_pull(self, group: GroupRepo) -> None:
        """Group pull, all or nothing (GroupRepo.pull): diverged anywhere → nothing is
        merged and the Branches page shows the group merge of the remote branch."""
        try:
            outcomes = await group.pull()
        except GroupDivergedError as exc:
            # The same as one repository (M31 in group mode, 2026-12-16): the
            # Branches page with the remote branch and its "Merge…" window.
            self._branches_page.show_group_merge(exc.target)
            self._stack.set_visible_child_name("branches")
            facts = self._branches_page.merge_input()
            if facts is not None and facts.source == exc.target:
                self._open_merge_window()
            self.toast(str(exc))
            return
        self.toast(summaries.group_pull_done(f"{group.remote}/{group.branch}", outcomes))

    def _set_sync_badges(self, push: str, push_number: int, push_words: str, pull: str, pull_words: str) -> None:
        """The numbers on the Push and Pull buttons and on the Push page's switcher
        entry; the badge numbers alone say nothing to a screen reader (F19)."""
        self._push_content.set_label(push)
        self._pull_content.set_label(pull)
        branch_style.accessible_label(self._push_button, push_words)
        branch_style.accessible_label(self._pull_button, pull_words)
        self._page_push.set_badge_number(push_number)
        self._page_push.set_needs_attention(bool(push) and not push_number)  # "new": a branch to create

    def _update_group_sync(self) -> None:
        """Group mode: Fetch and Pull act on the group's remote in every project; their
        badges count every project (owner, 2026-12-08: they followed the open project
        only, so a group with commits to push showed none)."""
        group = self._group
        if group is None:
            return
        totals = summaries.group_sync_totals([(m.label, m.repo.state) for m in group.members],
                                             group.branch, group.remote)
        self._set_sync_badges(totals.push_badge, totals.ahead,
                              f"Push: {totals.push_words}" if totals.push_words else "Push",
                              str(totals.behind) if totals.behind else "",
                              f"Pull: {totals.pull_words}" if totals.pull_words else "Pull")
        remote = group.remote
        self._fetch_action.set_enabled(remote is not None)
        self._pull_action.set_enabled(remote is not None)
        if remote is not None:
            self._fetch_button.set_tooltip_text(f"Fetch {remote} in every project of {group.name}")
            self._pull_button.set_tooltip_text(
                f"Pull {remote}/{group.branch} in every project: fetch, then fast-forward only, all or nothing")
        else:
            self._fetch_button.set_tooltip_text("The projects have no remote name in common")

    async def _pull(self) -> None:
        if self._group is not None:
            await self._group_pull(self._group)
            return
        target = self._pull_target(self.repo.state if self.repo else None)
        if target is None:
            return
        await self._pull_branch(target.remote, target.branch, target.name)

    async def _pull_branch(self, remote: str, branch: str, name: str) -> None:
        """Pull `remote`/`branch` (`name`) into the current branch: the header's Pull
        (the selected remote branch) and the "Merge…" window's Pull way (its source,
        owner 2026-12-22). Fetch, then fast-forward only (Repo.pull)."""
        try:
            incoming = await self.repo.pull(remote, branch)
        except NotFastForwardError as exc:
            # Never merge silently (CLAUDE.md §4.7): hand over to the Branches page and
            # its "Merge…" window with the remote branch as source (M31, owner
            # 2026-12-15); the window waits for the dry run, and runs nothing by itself.
            self._branches_page.show_merge(exc.target)
            self._stack.set_visible_child_name("branches")
            facts = self._branches_page.merge_input()
            if facts is not None and facts.source == exc.target and self._open_merge_window():
                self.toast(f"Cannot fast-forward: your branch and {exc.target} have diverged. "
                           "Choose how to bring them together.")
            else:
                self.toast(f"Cannot fast-forward: your branch and {exc.target} have diverged. Merge them here.")
            return
        if incoming:
            self.toast(f"Pulled {summaries.plural(incoming, 'commit')} from {name}")
        else:
            self.toast(f"Already up to date with {name}")

    def _select_remote(self, name: str) -> None:
        """One remote selection everywhere; in group mode one choice for the whole
        group, only among the names every project has (M17)."""
        if self._group is not None:
            try:
                self._group.select_remote(name)
            except ValueError as exc:
                self.toast(str(exc))
                return
            self._group_push_page.update()
            self._update_context_band()
        elif self.repo is not None:
            self.repo.select_remote(name)

    def _make_default(self, ref: str) -> None:
        """"Make default" (milestone 30; band, remote chip, Push page): the default
        remote branch is git's upstream, so this sets it (`Repo.set_upstream`), after
        saying in words what changes; nothing is kept by gitcc (it would differ from
        git in a terminal). Single repository only."""
        repo = self.repo
        if self._group is not None or repo is None:
            return
        state = repo.state
        if not upstream_text.can_make_default(state, ref):
            self.toast(f"{ref} cannot become the default now")
            return
        texts = upstream_text.make_default_texts(state, ref)

        async def make() -> None:
            await repo.set_upstream(ref)
            self.toast(texts.toast)

        dialogs.confirm(self, texts.heading, texts.body, ("make-default", "Make default"),
                        lambda: self._run(make()), appearance=Adw.ResponseAppearance.SUGGESTED)

    def _run_on_repo(self, method: str, *args) -> None:
        """Run a Repo action from a page signal (ignored when no repository is open)."""
        if self.repo:
            repo = self.repo
            self._run(lambda: getattr(repo, method)(*args))

    def _on_compare_changed(self, _bar, ref: str) -> None:
        if self.repo:
            self.repo.set_compare_ref(ref or None)
