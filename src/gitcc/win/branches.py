"""The Branches page's actions (CLAUDE.md §4.6, §4.15): switch, new branch, delete
branch, merge, overwrite with the remote branch, the explorer, continue / abort, each
for one repository and for a linked group (all or nothing). Moved verbatim from
window.py (refactoring R4)."""

from __future__ import annotations

from gi.repository import Adw, Gtk

from gitcc.git import group_branches
from gitcc.git.branches import delete_args
from gitcc.git.group_repo import GroupRepo, GroupSwitchError, GroupUndoneError
from gitcc.git.merge import Strategy
from gitcc.git.models import Operation
from gitcc.git.push_plan import delete_remote_args, new_destinations
from gitcc.git.repo import Repo
from gitcc.git.repo_set import AlignAction
from gitcc.git.runner import display_command
from gitcc.widgets import dialogs, summaries
from gitcc.widgets.explorer_window import ExplorerWindow
from gitcc.widgets.group_switch_dialog import ask_group_switch
from gitcc.widgets import merge_steps
from gitcc.widgets.merge_choice import Then
from gitcc.widgets.merge_steps import Steps, StepView
from gitcc.widgets.merge_window import MergeWindow
from gitcc.widgets.new_branch_dialog import NewBranchDialog


class BranchesMixin:
    """Uses: repo, settings, toast, group_branch_changed, _run, _group, _stack,
    _branches_page, _projects_shown, _update_context_band, _merge_window."""

    # -- switch and new branch ----------------------------------------------------------

    async def _switch(self, branch: str) -> None:
        if self.repo:
            await self.repo.switch(branch)
            self.toast(f"Switched to {branch}")

    def _new_branch(self, start: str | None) -> None:
        """New branch… (milestone 20.1): from a local branch, `start` or the current
        one. In group mode a branch belongs in every project (Branches page step 3);
        until then it is made in Project mode, so the group stays aligned."""
        if self.repo is None or self.repo.state is None:
            return
        if self._group is not None:
            NewBranchDialog(self, self._group, start, group=self._group).present(self)  # 3c: every project
            return
        NewBranchDialog(self, self.repo, start).present(self)

    def _group_dropdowns_back(self) -> None:
        """Both dropdowns of the group's branch (Branches page, context band) back on
        the branch every project is on, after a Cancel or a refusal."""
        self._branches_page.update_group()
        self._update_context_band()

    def _on_group_switch_requested(self, _source, branch: str) -> None:
        """The group's branch changed in the context band (owner, 2026-12-08; since M32
        the Branches page never switches): every project switches, all or nothing (owner,
        2026-12-04). Uncommitted changes are named first: Git carries them over or
        refuses, and a refusal anywhere switches the others back."""
        group = self._group
        if group is None:
            return
        try:
            plan = group.switch_plan(branch)
        except ValueError as exc:
            self._group_dropdowns_back()
            self.toast(str(exc))
            return
        blocked = [(label, step.problem) for label, step in plan if step.problem]
        if blocked:
            self._group_dropdowns_back()
            dialogs.inform(self, f"Cannot switch every project to {branch}", "Nothing was switched.",
                           dialogs.item_list(blocked, monospace=False))
            return
        members = [(m.label, m.repo.state) for m in group.members if m.repo.state is not None]
        dirty = group_branches.uncommitted(members)
        # A branch every project has and nothing uncommitted: as before, no question.
        if not dirty and all(step.action in (AlignAction.NOTHING, AlignAction.SWITCH) for _l, step in plan):
            self._run(lambda: self._group_switch(group, branch))
            return

        def switch(starts: dict[str, str]) -> None:
            if self._group is group:
                self._run(lambda: self._group_switch(group, branch, starts))
            else:
                self._group_dropdowns_back()

        locals_of = {label: [b.name for b in state.local_branches] for label, state in members}
        ask_group_switch(self, branch, plan, locals_of, dirty, switch, self._group_dropdowns_back)

    async def _group_switch(self, group: GroupRepo, branch: str, starts: dict[str, str] | None = None) -> bool:
        """True when every project switched (for a step after it, `_run(then=)`)."""
        try:
            await group.switch(branch, starts)
        except GroupSwitchError as exc:
            self._group_dropdowns_back()
            # Audit M10: never "nothing was switched" when a project stayed switched.
            heading = (f"Switching to {branch} failed in {exc.project}; some projects could not go back"
                       if exc.not_back else f"Nothing was switched to {branch}")
            items = [(label, "switched back") for label in exc.switched_back] + \
                [(line, "not switched back") for line in exc.not_back]
            dialogs.inform(self, heading, f"Git refused in {exc.project}: {exc.reason}",
                           dialogs.item_list(items, monospace=False) if items else None)
            return False
        except ValueError:
            self._group_dropdowns_back()
            raise
        self.group_branch_changed(branch)
        self.toast(f"{group.name}: every project is on {branch}")
        return True

    # -- delete branch ------------------------------------------------------------------

    async def _confirm_delete_branch(self, name: str, step: StepView | None = None, after=None) -> None:
        """Delete branch… (M18): local only, not the current one, not protected
        (Repo.delete_plan refuses those). Destructive, default Cancel; Repo checks
        everything again before running. Owner, 2026-12-04:
        - its upstream (a remote branch) not in sync: said first; "Delete local
          only" is all that is offered;
        - in sync: "Delete local only" or "Delete local and remote" (unless the
          remote branch cannot go: protected, the remote's default, network refused);
        - always: how far it is from each protected branch, local and remote;
        - the commits that would be lost are listed ("Delete anyway" with -D).
        `step`: a later step of a merge (merge_steps); `after`: the next step, once
        the branch is deleted."""
        if self._group is not None:
            await self._confirm_group_delete(self._group, name, step, after)
            return
        repo = self.repo
        if repo is None:
            return
        plan = await repo.delete_plan(name)
        state = repo.state
        fetched = (summaries.relative_time(state.last_fetch) if state and state.last_fetch else "never fetched")
        local_cmd = display_command(["git", *delete_args(name, plan.force)])
        commits = [f"{c.short} {c.summary}" for c in plan.unique]
        if plan.unique_truncated:
            commits.append(f"(and older ones: more than {len(plan.unique)})")
        reflog = dialogs.note(summaries.reflog_note())
        distance = dialogs.titled_list("Compared with the protected branches",
                                       summaries.distance_rows(plan.protected)) if plan.protected else None
        both = plan.in_sync and plan.remote_refused is None
        parts: list[Gtk.Widget | None] = []
        if plan.upstream_oid is not None and not plan.in_sync:
            # The decision as heading; "anyway" when commits would be lost (audit, usability).
            heading = f"Delete {name} only here?"
            body = (summaries.sync_sentence(name, plan.upstream, plan.upstream_ahead, plan.upstream_behind, fetched)
                    + f" Delete only the local branch {name} anyway? {plan.upstream} stays.")
            local_label = "Delete anyway" if commits else "Delete local only"
        elif plan.in_sync:
            heading = f"Delete {name}?"
            body = summaries.sync_sentence(name, plan.upstream, 0, 0, fetched) + (
                " Delete only the local branch, or the remote branch too?" if both
                else f" {plan.upstream} stays: {plan.remote_refused}")
            local_label = "Delete local only"
        else:
            where = f"the current branch or {plan.upstream}" if plan.upstream else "the current branch"
            heading = f"Delete {name} and its commits?" if commits else f"Delete {name}?"
            body = (f"{summaries.plural(len(plan.unique), 'commit')} exist only on {name}, not in {where}. "
                    "Deleting the branch loses them." if commits
                    else f"Every commit of {name} is also in {where}: nothing is lost.")
            local_label = "Delete anyway" if commits else f"Delete {name}"
        if commits:
            parts += [dialogs.titled_list(f"Commits only on {name} · {len(plan.unique)}", commits), reflog]
        elif plan.force and plan.upstream:
            parts.append(dialogs.note("Git checks this against the branch's upstream and would refuse a plain "
                                      "delete (-d); the commits are in the current branch, so -D is used."))
        parts.append(distance)
        new: tuple[str, ...] = ()
        if both:
            if plan.lost_if_both:
                parts.append(dialogs.titled_list(
                    f"Commits in no other branch or tag, lost if both go · {len(plan.lost_if_both)}",
                    [f"{c.short} {c.summary}" for c in plan.lost_if_both]))
                parts.append(reflog)
            known = self.settings.known_push_urls(repo.root, plan.remote)
            new = new_destinations(known, plan.push_urls)
            if new:
                parts.append(dialogs.note(f"{plan.remote} points somewhere new since your last push from gitcc: "
                                          "check before deleting anything there.", warning=True))
            parts.append(dialogs.titled_list(f"Deleting {plan.upstream} at these push URLs",
                                             [(u, "new") if u in new else u for u in plan.push_urls]))
            remote_cmd = display_command(["git", *delete_remote_args(plan.remote, plan.remote_branch, plan.tip_oid)])
            parts.append(dialogs.note(f"Local and remote: {remote_cmd}, then "
                                      f"{display_command(['git', *delete_args(name, True)])}"))
            parts.append(dialogs.note("The remote branch is deleted only if it is still at "
                                      f"{plan.tip_oid[:7]}: if someone pushed to it since your last fetch, Git "
                                      "refuses and nothing is deleted. Others keep their copy until they fetch."))
        parts.append(dialogs.note(f"Local only: {local_cmd}" if both else local_cmd))
        actions = [("local", local_label, Adw.ResponseAppearance.DESTRUCTIVE)]
        if both:
            actions.append(("both", "Delete local and remote", Adw.ResponseAppearance.DESTRUCTIVE))

        def delete(response: str) -> None:
            if self.repo is repo:
                self._run(lambda: self._delete_branch(repo, plan, response == "both"), then=after)

        dialogs.choose(self, heading, body, actions, delete, dialogs.stack(*parts), wide=True, step=step,
                       on_cancel=self._delete_skipped(name, step))

    def _delete_skipped(self, name: str, step: StepView | None):
        """The Delete dialog of a merge's step closed without deleting: said, with
        "Delete…" to open it again (merge_steps). None for a Delete on its own."""
        if step is None:
            return None
        return lambda: self.toast(step.skipped, "Delete…",
                                  on_click=lambda: self._run(self._confirm_delete_branch(name)))

    async def _delete_branch(self, repo: Repo, plan, with_remote: bool) -> bool:
        """True when deleted (for the step after it, `_run(then=)`)."""
        await repo.delete_branch(plan, with_remote)
        # The push URLs are not recorded as known (audit M2): agreeing to delete a
        # branch there is not agreeing to send file contents there.
        if with_remote:
            self.toast(f"Deleted {plan.branch} and {plan.upstream}")
        else:
            self.toast(f"Deleted {plan.branch}")
        return True

    async def _confirm_group_delete(self, group: GroupRepo, name: str, step: StepView | None = None,
                                    after=None) -> None:
        """Delete branch… in group mode (3c): in every project that has it, the rules
        of a single repository per project, one confirmation. Per project: in sync or
        not with its remote branch, the commits that would be lost, the distance to
        the protected branches. "Delete local and remote" only when every project's
        remote branch is in sync (owner, 2026-12-04: all or nothing)."""
        plans, missing = await group.delete_plans(name)
        if not plans:
            self.toast(f"No project has a local branch {name}.")
            return
        offered, why = group_branches.remote_deletion(plans)
        lost_any = any(plan.unique for _label, plan in plans)
        parts: list[Gtk.Widget | None] = []
        for label, plan in plans:
            items: list = []
            if plan.upstream_oid is not None:
                items.append(summaries.upstream_row(plan))
            items += [(f"{c.short} {c.summary}", "only here, lost") for c in plan.unique]
            items += summaries.distance_rows(plan.protected, "protected branch")
            new: tuple[str, ...] = ()
            if offered:
                known = self.settings.known_push_urls(group.member(label).root, plan.remote) if plan.remote else None
                new = new_destinations(known, plan.push_urls)
                items += [(u, "new push URL" if u in new else "push URL") for u in plan.push_urls]
            # Folded per project (owner, 2026-12-09); open from the start where commits
            # are lost or a push URL is new: those are never hidden behind a click.
            summary, attention = summaries.delete_project_summary(plan, len(new), offered)
            parts.append(dialogs.folded_list(label, summary, items or [("nothing lost", "")],
                                             expanded=attention, warning=attention, monospace=False))
        if missing:
            parts.append(dialogs.note(f"Not in {', '.join(missing)}: nothing to delete there."))
        if not offered and any(p.upstream_oid is not None for _l, p in plans):
            parts.append(dialogs.note(why, warning=True))
        if offered:
            parts.append(dialogs.note("The remote branches go first, each only if it is still at the commit "
                                      "shown (if someone pushed since your last fetch, Git refuses); a deleted "
                                      "remote branch comes back only with a push. Then the local branches, all "
                                      "or nothing."))
        if lost_any:
            parts.append(dialogs.note(summaries.reflog_note(group=True)))
        actions = [("local", "Delete anyway" if lost_any and not offered else "Delete local only",
                    Adw.ResponseAppearance.DESTRUCTIVE)]
        if offered:
            actions.append(("both", "Delete local and remote", Adw.ResponseAppearance.DESTRUCTIVE))

        def delete(response: str) -> None:
            if self._group is group:
                self._run(lambda: self._group_delete(group, name, plans, response == "both"), then=after)

        dialogs.choose(
            self, f"Delete {name} in {summaries.plural(len(plans), 'project')}?",
            ("Some commits exist only on this branch: they are listed. " if lost_any else "")
            + ("Its remote branches are in sync: delete only the local branches, or the remote ones too?"
               if offered else "Only the local branches are deleted; if one fails, the others come back."),
            actions, delete, dialogs.stack(*parts), wide=True, step=step,
            on_cancel=self._delete_skipped(name, step))

    async def _group_delete(self, group: GroupRepo, name: str, plans, with_remote: bool) -> bool:
        """True when deleted everywhere (for the step after it, `_run(then=)`)."""
        try:
            await group.delete_branch(plans, with_remote)
        except GroupUndoneError as exc:
            self._show_group_undone(exc)
            return False
        where = summaries.plural(len(plans), "project")  # push URLs not recorded (audit M2)
        self.toast(f"Deleted {name} and its remote branches in {where}" if with_remote
                   else f"Deleted {name} in {where}")
        return True

    # -- merge --------------------------------------------------------------------------

    def _open_merge_window(self, step: StepView | None = None, on_skip=None) -> bool:
        """"Merge…" on the Branches page, or a pull that cannot fast-forward (M31,
        approved 2026-12-16): the one window with the four ways, each drawn before
        anything happens. It is the merge's summary (what comes from where, files by
        type, conflicts and a protected branch as warnings: then Cancel is the
        default) and runs nothing; a way chosen comes back to _on_merge_chosen. The
        page feeds it while it is open (the dry run may still be running). False:
        not opened (no current branch, or one is open already).
        `step`: opened as a later step of a merge ("Then merge back", merge_steps);
        `on_skip` runs when it closes without a way chosen."""
        facts = self._branches_page.merge_input()
        if facts is None or self._merge_window is not None:
            return False
        window = MergeWindow(self, facts, step)
        window.connect("chosen", lambda w, option: self._on_merge_chosen(w.facts, option, w.message, w.then))
        window.connect("close-request", lambda w: self._on_merge_window_closed(w, on_skip))
        self._merge_window = window
        window.present()
        return True

    def _on_merge_window_closed(self, window, on_skip=None) -> bool:
        self._merge_window = None
        if on_skip is not None and not window.chosen:
            on_skip()
        return False  # let it close

    def _feed_merge_window(self) -> None:
        """The page's comparison, dry run or state changed: the open window shows
        the new facts. If the branches it was opened for are no longer the page's
        (switched in a terminal, a refresh), it closes rather than show one thing
        and run another."""
        window = self._merge_window
        if window is None:
            return
        facts = self._branches_page.merge_input()
        opened = (window.facts.source, window.facts.current, window.facts.group is not None)
        if facts is None or (facts.source, facts.current, facts.group is not None) != opened:
            window.close()
            self.toast("The branches changed meanwhile: nothing was done. Open Merge… again.")
            return
        window.update(facts)

    def _on_merge_chosen(self, facts, option, message: str = "", then: frozenset = frozenset()) -> None:
        """A way chosen in the "Merge…" window. A merge runs with the branch and the
        two commit ids the window showed (Repo.merge refuses if any changed, review
        (d), audit 2026-12-21 M2); the overwrite keeps its
        own confirmation, which lists every commit and file thrown away, read right
        before (Repo.overwrite_plan).

        Group mode (owner, 2026-12-16: the same window): the window was opened for
        this group; the merge is all or nothing and GroupRepo.merge checks every
        project and dry-runs again first (each on the group's branch, no conflicts
        anywhere); the overwrite keeps its own confirmation per project.

        M32: a destination you are not on (`facts.on`) goes through Repo.merge_into
        with the ids the window showed (git refuses if either moved); nothing is
        switched, your files stay.

        M33: `message` is the merge commit's (or the pack's) message as written in
        the window; `then` the "Afterwards" ticks, run by _after_merge only when
        the merge fully succeeded, each through its own page or dialog."""
        group = self._group
        if (facts.group is not None) != (group is not None):
            self.toast("Group mode changed meanwhile: nothing was done. Open Merge… again.")
            return
        self._branches_page.begin_action()
        after = (lambda: self._after_merge(facts, option, then, message)) if then else None
        if facts.on is not None and group is None:
            self._run(lambda: self._merge_into(facts, option.strategy, message), then=after)
        elif facts.on is not None:
            self._run(lambda: self._group_merge_into(group, facts, option.strategy, message), then=after)
        elif group is not None:
            if option.strategy is None:
                self._run(self._confirm_group_overwrite(facts.source))
            else:
                self._run(lambda: self._group_merge(group, facts.source, option.strategy, message,
                                                    facts.group.ids), then=after)
        elif option.strategy is None:
            self._run(lambda: self._confirm_overwrite(facts.source))
        else:
            shown = (facts.target_oid, facts.comparison.tip) if facts.comparison and facts.target_oid else None
            self._run(lambda: self._merge(facts.source, option.strategy, facts.current, message, shown),
                      then=after)

    def _after_merge(self, facts, option, then: frozenset, message: str) -> None:
        """The ticks of the "Merge…" window, after a merge that succeeded (M33), as
        numbered steps (merge_steps, owner 2026-12-16: "the second window looked like
        the first one coming back"), one after the other, each only once the one
        before it went through: the Push page is only opened (its own checks and
        summary push); the source is deleted only through the usual Delete branch…
        dialog, which lists what is lost and checks everything again; "Then commit"
        goes through the usual commit summary (owner, 2026-12-16); "Then switch"
        switches first; "Then merge back" (M34) opens the "Merge…" window again, over
        the Branches page. A dialog of a step closed without going on stops the rest,
        said in a toast with a button that opens that step again."""
        steps = merge_steps.plan(option.choice, facts.source, facts.current, then, facts.group is not None)
        if steps is not None:
            self._merge_step(facts, steps, 0, message)

    def _merge_step(self, facts, steps: Steps, index: int, message: str) -> None:
        """Step `index` + 2 of `steps` (step 1 is the merge), then the next one."""
        if index >= len(steps.rest):
            return
        then = steps.rest[index].then
        view = steps.view(then)
        next_step = lambda: self._merge_step(facts, steps, index + 1, message)  # noqa: E731
        if then is Then.COMMIT:
            self._confirm_commit(message, False, then=next_step, fresh=True, step=view)
        elif then is Then.SWITCH:
            self._run(self._switch_after_merge(facts), then=next_step)
        elif then in (Then.DELETE_SOURCE, Then.SWITCH_AND_DELETE):
            self._run(self._confirm_delete_branch(facts.source, view, after=next_step))
        elif then is Then.BRING_BACK:
            self._bring_back(facts.current, facts.source, view)
        elif then is Then.PUSH_PAGE:
            self._stack.set_visible_child_name("push")
            self.toast(view.heading)
            next_step()

    def _bring_back(self, packed_into: str, source: str, step: StepView | None = None) -> None:
        """M34 (owner, 2026-12-16): after packing `source` into `packed_into`, the
        Branches page with `packed_into` on the left and `source` as the destination,
        and its "Merge…" window: the user sees the dry run and chooses there (nothing
        runs from here). Merged back, `source` keeps its own commits and its next pack
        brings only what is new. `step`: the window says it is a later step of the
        pack, and closing it says what was skipped, with "Merge back…". Group mode
        too (owner, 2026-12-16: the group gaps): the group's view and its window."""
        if self.repo is None and self._group is None:
            return
        self._branches_page.show_merge(packed_into, source)
        self._stack.set_visible_child_name("branches")
        facts = self._branches_page.merge_input()
        on_skip = None
        if step is not None:
            on_skip = lambda: self.toast(step.skipped, "Merge back…",  # noqa: E731
                                         on_click=lambda: self._bring_back(packed_into, source))
        if facts is not None and (facts.source, facts.current) == (packed_into, source) and \
                self._open_merge_window(step, on_skip):
            if step is None:
                self.toast(f"Now merge {packed_into} back into {source}: choose how below.")
        else:
            self.toast(f"Merge {packed_into} into {source} from here: choose {source} on the right.")

    async def _switch_after_merge(self, facts) -> bool:
        """"Then switch to <destination>" (owner, 2026-12-16); what was ticked with
        it follows as its own steps (_merge_step): the Delete branch… dialog for the
        source (it was the branch you were on, which git cannot delete, or another
        one), the merge back, the Push page. The state is read again right before:
        with uncommitted changes (a switch would carry them to the other branch) or
        on another branch than the window saw, nothing happens (and nothing after it).
        True when switched. Group mode (owner, 2026-12-16: the group gaps): the same
        checks over every project, then the group switch (all or nothing)."""
        if self._group is not None:
            return await self._group_switch_after_merge(self._group, facts)
        repo = self.repo
        if repo is None:
            return False
        state = await repo.refresh()
        dirty = sum(1 for c in state.status.changes if c.is_tracked_change)
        if (state.head.head or "a detached HEAD") != facts.on or dirty:
            self.toast(f"Not switched: {facts.on} has uncommitted changes now" if dirty else
                       f"Not switched: you are no longer on {facts.on}")
            return False
        await self._switch(facts.current)
        return True

    async def _group_switch_after_merge(self, group: GroupRepo, facts) -> bool:
        """"Then switch" in group mode: every project read again; the group still on
        the branch the window saw and nothing uncommitted anywhere (a switch would
        carry it), and the destination a branch every project has (it merged into it
        there); else nothing is switched and the toast names why."""
        await group.refresh()
        members = [(m.label, m.repo.state) for m in group.members if m.repo.state is not None]
        dirty = group_branches.uncommitted(members)
        if group.branch != facts.on or dirty:
            self.toast(f"Not switched: uncommitted changes in {summaries.join_names([label for label, _n in dirty])}"
                       if dirty else f"Not switched: the group is no longer on {facts.on}")
            return False
        plan = group.switch_plan(facts.current)
        blocked = [f"{label}: {step.problem}" for label, step in plan if step.problem]
        if blocked or any(step.action not in (AlignAction.NOTHING, AlignAction.SWITCH) for _l, step in plan):
            self.toast(f"Not switched to {facts.current}: " + ("; ".join(blocked) or "not a branch of every project"))
            return False
        return await self._group_switch(group, facts.current)

    async def _merge(self, source: str, strategy: Strategy, branch: str | None, message: str = "",
                     shown: tuple[str, str] | None = None) -> bool:
        """True when the merge went through (for the ticks that follow). `shown`:
        (current branch's id, source's id) the window showed (Repo.merge `expected`)."""
        if not self.repo:
            self._branches_page.set_busy(False)
            return False
        if shown is None:  # the window always has them once its dry run is done
            self._branches_page.set_busy(False)
            self.toast("Nothing was merged: the comparison is not ready yet. Open Merge… again.")
            return False
        repo = self.repo
        current = branch or "your branch"
        try:
            before = (await repo.head_commit())[0]  # for the toast: what the merge brought
            done = await repo.merge(source, strategy, branch, message or None, expected=shown)
        finally:
            self._branches_page.set_busy(False)
        if not done:
            self.toast("The merge stopped with conflicts. Resolve them in your editor.")
            if strategy is Strategy.SQUASH:
                self._stack.set_visible_child_name("workspace")  # no merge state for squash
            return False
        if strategy is Strategy.SQUASH:
            self.toast(f"Changes from {source} are staged. Write the commit message and commit.")
            self._stack.set_visible_child_name("workspace")
            if message:  # the window's message, never over the user's own text
                self._workspace_page.restore_message(message)
        else:
            # What the branch got, and what is left to push (owner, 2026-12-04).
            outcome = await repo.merge_outcome(before)
            state = await repo.refresh()
            text = summaries.merge_done(current, source, outcome.brought, outcome.merge_commit,
                                        state.compare_ahead, state.compare_ref)
            if state.compare_ref and state.compare_ahead:
                self.toast(text, "Review and push", "win.show-push")
            else:
                self.toast(text)
        return True

    async def _merge_into(self, facts, strategy: Strategy, message: str) -> bool:
        """Merge into the page's destination without switching (M32)."""
        repo = self.repo
        try:
            if repo is None or facts.comparison is None or not facts.target_oid:
                return False
            outcome = await repo.merge_into(facts.source, facts.current, strategy, facts.target_oid,
                                            facts.comparison.tip, message or None)
        finally:
            self._branches_page.set_busy(False)
        self.toast(summaries.merged_into(facts.current, facts.source, outcome.brought, outcome.merge_commit,
                                         strategy is Strategy.SQUASH, facts.on))
        return True

    async def _group_merge_into(self, group: GroupRepo, facts, strategy: Strategy, message: str) -> bool:
        """Merge into the destination of every project without switching (M32 S4),
        all or nothing, with each project's ids the window showed."""
        try:
            ids = {label: (target_oid, source_oid) for label, target_oid, source_oid in facts.group.ids}
            outcomes = await group.merge_into(facts.source, facts.current, strategy, ids, message or None)
        except GroupUndoneError as exc:
            self._show_group_undone(exc)
            return False
        finally:
            self._branches_page.set_group_busy(False)
        self.toast(summaries.group_merged_into(facts.current, facts.source, outcomes,
                                               strategy is Strategy.SQUASH, facts.on))
        return True

    async def _group_merge(self, group: GroupRepo, source: str, strategy: Strategy, message: str = "",
                           ids: tuple[tuple[str, str, str], ...] = ()) -> bool:
        """`ids`: each project's (label, group branch's id, source's id) the window
        showed; GroupRepo.merge refuses if any moved (audit 2026-12-21, M2)."""
        try:
            shown = {label: (target_oid, source_oid) for label, target_oid, source_oid in ids}
            outcomes = await group.merge(source, strategy, message or None, ids=shown)
        except GroupUndoneError as exc:
            self._show_group_undone(exc)
            return False
        finally:
            self._branches_page.set_group_busy(False)
        if strategy is Strategy.SQUASH:
            self.toast(f"Changes from {source} are staged in {summaries.join_names([label for label, _o in outcomes])}. "
                       "Write the commit message and commit the group.")
            self._stack.set_visible_child_name("workspace")
            if message:  # the window's message, never over the user's own text
                self._workspace_page.restore_message(message)
            return True
        parts = [f"{label} {summaries.plural(o.brought, 'commit')}" + (" + merge commit" if o.merge_commit else "")
                 for label, o in outcomes]
        self.toast(f"Merged {source} into {group.branch}: " + ", ".join(parts), "Review and push", "win.show-push")
        return True

    # -- overwrite with the remote branch -----------------------------------------------

    async def _confirm_overwrite(self, source: str) -> None:
        """"Overwrite <branch> with <its remote branch>" (owner, 2026-12-03: the remote
        decides). Everything thrown away is listed first: the commits only the branch
        has, its uncommitted changes, the untracked files replaced; always confirmed,
        destructive, default Cancel. Repo.overwrite checks the ids again."""
        repo = self.repo
        if repo is None:
            self._branches_page.set_busy(False)
            return
        try:
            plan = await repo.overwrite_plan(source)
        except BaseException:
            self._branches_page.set_busy(False)
            raise
        commits = [f"{c.short} {c.summary}" for c in plan.lost_commits]
        if plan.lost_truncated:
            commits.append(f"(and older ones: more than {len(plan.lost_commits)})")

        def overwrite() -> None:
            if self.repo is repo:
                self._run(lambda: self._overwrite(repo, plan))
            else:
                self._branches_page.set_busy(False)

        dialogs.confirm(
            self, f"Overwrite {plan.branch} with {source}?",
            (f"{plan.branch} will be exactly {source} (commit {plan.source_oid[:7]}): its files "
             f"too (git reset --hard). Nothing is merged and nothing is pushed. Other untracked "
             "and ignored files stay."),
            ("overwrite", f"Overwrite {plan.branch}"), overwrite,
            dialogs.titled_list(f"Commits only on {plan.branch}, no longer on it · {len(plan.lost_commits)}",
                                commits) if commits else None,
            dialogs.note(summaries.reflog_note()) if commits else None,
            dialogs.titled_list(f"Uncommitted changes, lost for good · {len(plan.dirty)}", list(plan.dirty))
            if plan.dirty else None,
            dialogs.titled_list(f"Untracked or ignored files replaced by {source}'s version, "
                                f"lost for good · {len(plan.replaced)}",
                                list(plan.replaced)) if plan.replaced else None,
            dialogs.note(f"{plan.branch} only moves forward: nothing of yours is thrown away.")
            if not (commits or plan.dirty or plan.replaced) else None,
            on_cancel=lambda: self._branches_page.set_busy(False))

    async def _overwrite(self, repo: Repo, plan) -> None:
        try:
            await repo.overwrite(plan)
        finally:
            self._branches_page.set_busy(False)
        self.toast(f"{plan.branch} is now exactly {plan.source}")

    async def _confirm_group_overwrite(self, source: str) -> None:
        """Overwrite the group's branch with its remote branch in every project (owner,
        2026-12-04, 3b): what each project loses listed first; destructive, default
        Cancel; all or nothing (projects already overwritten go back if one fails)."""
        group = self._group
        if group is None:
            self._branches_page.set_group_busy(False)
            return
        try:
            plans, missing = await group.overwrite_plans(source)
        except BaseException:
            self._branches_page.set_group_busy(False)
            raise
        parts: list[Gtk.Widget | None] = []
        for label, plan in plans:
            lost = [f"{c.short} {c.summary}" for c in plan.lost_commits]
            items = [(line, "commit lost") for line in lost] + [(p, "uncommitted change lost") for p in plan.dirty] \
                + [(p, "untracked or ignored file replaced") for p in plan.replaced]
            parts.append(dialogs.titled_list(f"{label} · {len(items)} thrown away" if items
                                             else f"{label} · only moves forward, nothing lost",
                                             items or ["(nothing)"], monospace=False))
        if missing:
            parts.append(dialogs.note(f"Skipped (no {source} there): {', '.join(missing)}"))
        parts.append(dialogs.note(summaries.reflog_note(group=True)))
        def overwrite() -> None:
            if self._group is group:
                self._run(lambda: self._group_overwrite(group, plans, source))
            else:
                self._branches_page.set_group_busy(False)

        dialogs.confirm(
            self, f"Overwrite {group.branch} with {source} in {summaries.plural(len(plans), 'project')}?",
            (f"{group.branch} becomes exactly {source} in each project, files too (git reset --hard). Nothing "
             "is merged or pushed. All or nothing: if it fails in one project, the others go back."),
            ("overwrite", f"Overwrite in {summaries.plural(len(plans), 'project')}"), overwrite,
            dialogs.stack(*parts), on_cancel=lambda: self._branches_page.set_group_busy(False))

    async def _group_overwrite(self, group: GroupRepo, plans, source: str) -> None:
        try:
            await group.overwrite(plans)
        except GroupUndoneError as exc:
            self._show_group_undone(exc)
            return
        finally:
            self._branches_page.set_group_busy(False)
        self.toast(f"{group.branch} is now exactly {source} in every project")

    def _show_group_undone(self, exc: GroupUndoneError) -> None:
        heading, body, items = summaries.group_undone(exc)
        dialogs.inform(self, heading, body, dialogs.item_list(items, monospace=False) if items else None)

    # -- explorer -----------------------------------------------------------------------

    def _on_explore_requested(self, _page, side: str, oid: str) -> None:
        """The explorer window (M24): modal over this window, on the page's two
        branches, the clicked commit open on its side. The right half is the page's
        destination (M32), also when it is not the current branch (`on`)."""
        repo, target = self.repo, self._branches_page.explore_source()
        state = repo.state if repo else None
        destination = self._branches_page.destination
        if repo is None or state is None or target is None or destination is None:
            return
        source, kind = target
        ExplorerWindow(self, repo, source, destination, kind, side or None, oid or None,
                       on=state.head.head or "a detached HEAD").present()

    def _on_repository_explore(self, _page, source: str) -> None:
        """Explore… on a row of the Repository page (M35): the explorer (modal) on
        that branch and the current one. The Branches page holds the explorer's two
        branches, so it gets that branch as its left side; the window stays on the
        Repository page (owner, 2026-12-19: no jump to Branches)."""
        if self.repo is None or not source:
            return
        self._branches_page.show_merge(source)
        target = self._branches_page.explore_source()
        if target is not None and target[0] == source:
            self._on_explore_requested(self._branches_page, "", "")

    def _on_group_explore_requested(self, _page, side: str, project: str, oid: str) -> None:
        """The explorer in group mode (step B): every project's commits, each commit
        in its project; the clicked commit open on its side. Its project chips start
        as the window's project filter (the sidebar is behind the modal window)."""
        group, target = self._group, self._branches_page.group_explore_source()
        destination = self._branches_page.group_destination
        if group is None or target is None or not group.branch or destination is None:
            return
        source, kind = target
        ExplorerWindow(self, group, source, destination, kind, side or None, oid or None, project or None,
                       shown=self._projects_shown, on=group.branch).present()

    # -- operation in progress ----------------------------------------------------------

    # Cherry-pick has no UI until its own view (revised Branches page, 2026-12-03); a
    # cherry-pick started in a terminal still shows its in-progress view, with Continue.

    async def _continue_cherry_pick(self) -> None:
        if not self.repo:
            return
        if await self.repo.continue_cherry_pick():
            self.toast("Cherry-pick completed")
        else:
            self.toast("The cherry-pick stopped again with conflicts, at a later commit.")

    def _confirm_abort(self, operation: Operation) -> None:
        """Abort a merge or cherry-pick that stopped on conflicts, after saying
        exactly what is thrown away."""
        current = self.repo.state.head.head if self.repo and self.repo.state else "the branch"
        if operation is Operation.CHERRY_PICK:
            name, command = "cherry-pick", "git cherry-pick --abort"
            what = ("The commits copied so far by this cherry-pick and your conflict resolutions "
                    "are thrown away")
        else:
            name, command = "merge", "git merge --abort"
            what = "All changes made by the merge are thrown away, including conflict resolutions"
        dialogs.confirm(self, f"Abort the {name}?",
                        f"{what}, and {current} goes back to how it was before the {name} ({command}).",
                        ("abort", f"Abort {name}"),
                        lambda: self.repo and self._run(lambda: self._abort(operation)))

    async def _abort(self, operation: Operation) -> None:
        if operation is Operation.CHERRY_PICK:
            await self.repo.abort_cherry_pick()
            self.toast("Cherry-pick aborted")
        else:
            await self.repo.abort_merge()
            self.toast("Merge aborted")
