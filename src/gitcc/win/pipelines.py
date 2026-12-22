"""The Pipelines page's git work (M37): the page never runs git, the window does.

- Start… fetches every remote the pipeline names, then locks it (S2).
- The next step's dry run, read when it becomes the next one (S3a).
- Run…: the dry run again on the state as it is now, the one confirmation
  (owner, 2026-12-21: a pipeline's commits and pushes show only the last popup;
  a commit gets the usual commit summary, with its sensitive files check), then
  the step through Repo with the ids the dry run saw (Repo refuses when anything
  moved meanwhile, §3), the ids noted before and after for Undo (S4), the run
  saved by the page.
- A merge stopped on conflicts: the run waits (owner: resolved outside gitcc);
  every refresh checks whether it was committed or aborted.
- Push (S3b) of any branch: the Push page's flow (win/push.py, _request_push:
  sensitive files, new push URLs, the summary), the plan and outgoing list made
  by the dry run for exactly that branch and remote branch; a fetch older than
  pipelines.fetch_max_minutes asks to fetch again first.
- Delete branch (S3b): Delete branch…'s own dialog (_show_delete_dialog) with
  only the block's choice offered.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace

from gi.repository import Adw

from gitcc import config
from gitcc.git.models import Operation
from gitcc.git.pipelines import (
    Action,
    Block,
    Noted,
    State,
    UndoKind,
    Way,
    check,
    context_of,
    named_locals,
    next_step,
    preview_step,
    restore_plan,
    state,
    undo_last,
    undo_plan,
)
from gitcc.git.push_plan import outgoing_matches, plan_branch_push
from gitcc.git.runner import GitError
from gitcc.widgets import dialogs, pipeline_run
from gitcc.widgets.confirm_dialog import show_summary
from gitcc.widgets.confirm_text import commit_summary
from gitcc.widgets.merge_choice import pack_message
from gitcc.widgets.pipeline_run import DryRun, merge_source
from gitcc.widgets.pipeline_text import Facts
from gitcc.widgets.summaries import reflog_note, relative_time
from gitcc.win.push import PushRequest


def _words(exc: Exception) -> str:
    """Git's plain-words explanation when there is one (§4.16), else the message."""
    return getattr(exc, "explanation", None) or str(exc)


class PipelinesMixin:
    """Uses: repo, toast, _run, _pipelines_page; the Push flow (_request_push,
    _push, win/push.py) and Delete branch…'s dialog (_show_delete_dialog)."""

    async def _start_pipeline(self, name: str) -> None:
        """Owner, 2026-12-21: a fetch is forced before the first action, so every
        step compares with what the remotes have now. One fetch per remote the
        pipeline names, in the console; if one fails, nothing is started (the error
        is shown by _run)."""
        pipeline = self._pipelines_page.pipeline(name)
        if self.repo is None or pipeline is None or state(pipeline) is State.STARTED:
            return
        repo = self.repo
        for remote in sorted({b.remote for b in pipeline.blocks if b.remote}):
            await repo.fetch(remote)
        # The restore point (owner, 2026-12-22): where every branch the pipeline
        # names is now, and the branch you are on; "Back to before the run…".
        st = await repo.refresh()
        at = Noted(await self._pipeline_tips(repo, named_locals(pipeline.blocks)), (), st.head.head or "")
        if repo is self.repo:
            self._pipelines_page.started(name, at)

    async def _pipeline_tips(self, repo, branches) -> tuple[tuple[str, str | None], ...]:
        """Each local branch's id now (None: it does not exist)."""
        tips = []
        for branch in branches:
            try:
                tips.append((branch, await repo.branch_tip(branch)))
            except (GitError, ValueError):
                tips.append((branch, None))
        return tuple(tips)

    # -- dry run -----------------------------------------------------------------------

    async def _pipeline_dry_run(self, name: str, index: int) -> None:
        """The dry run of step `index` (queries only), for the page to show: the next
        step of a run, or step 1 of a draft as a preview (preview_step)."""
        repo, page = self.repo, self._pipelines_page
        pipeline = page.pipeline(name)
        if repo is None or repo.state is None or pipeline is None or preview_step(pipeline) != index:
            return
        try:
            result = await self._dry_run_step(repo, pipeline.blocks, index)
        except (GitError, ValueError) as exc:
            result = pipeline_run.not_checked(_words(exc))
        if repo is self.repo:
            page.set_dry_run(name, index, result)

    async def _dry_run_step(self, repo, blocks: tuple[Block, ...], index: int) -> DryRun:
        st = repo.state
        block = blocks[index]
        problem = check((block,), context_of(st))[0]  # the names, as the repository is now
        if problem is not None:
            return DryRun(problem=problem)
        current = st.head.head or ""
        if block.action is Action.MERGE and block.way is Way.OVERWRITE:
            plan = await repo.overwrite_plan(merge_source(block))
            return DryRun(Facts(commits=len(plan.lost_commits)), overwrite=plan)
        if block.action is Action.MERGE:
            source = merge_source(block)
            elsewhere = None if block.target == current else block.target
            comparison = await repo.compare(source, target=elsewhere)
            preview = await repo.merge_preview(source, elsewhere)
            m = pipeline_run.merge_input(st, block, comparison, preview,
                                         config.current()["safety.protected_branches"])
            back_title = ""
            if block.way is Way.BACK:
                # The pack's message is the tip of the branch merged back (owner: "…and back").
                back_title = (await repo.commit_info(await repo.branch_tip(block.source))).message
            return pipeline_run.merge_dry_run(block, m, back_title)
        if block.action is Action.SWITCH:
            if block.target == current:
                return DryRun(problem=f"You are on {block.target} already.")
            return DryRun()
        if block.action is Action.NEW_BRANCH:
            return DryRun(problem=await repo.new_branch_problem(block.target))
        if block.action is Action.COMMIT:
            return pipeline_run.commit_dry_run(st, await self._pack_message_before(repo, blocks, index))
        if block.action is Action.PUSH:
            return await self._push_dry_run(repo, block)
        try:  # DELETE_BRANCH: Delete branch…'s own plan (it refuses the current and protected branches)
            plan = await repo.delete_plan(block.target)
        except ValueError as exc:
            return DryRun(problem=str(exc))
        fetched = relative_time(st.last_fetch) if st.last_fetch else "never fetched"
        return pipeline_run.delete_dry_run(block, plan, fetched)

    async def _pack_message_before(self, repo, blocks: tuple[Block, ...], index: int) -> str:
        """A Commit step's proposed message (full spec §9 M37: the pack's default):
        the message of the pack into the same branch before it (it only staged),
        read as the "Merge…" window reads it; "" when there is none or git cannot
        tell (the user then writes one)."""
        pack = pipeline_run.pack_before(blocks, index)
        if pack is None:
            return ""
        try:
            comparison = await repo.compare(pack.source)
            preview = await repo.merge_preview(pack.source, None)
        except (GitError, ValueError):
            return ""
        m = pipeline_run.merge_input(repo.state, pack, comparison, preview,
                                     config.current()["safety.protected_branches"])
        return pack_message(m)

    async def _push_dry_run(self, repo, block: Block) -> DryRun:
        """A Push step's dry run as the Push page reads it (§3): the plan for exactly
        this branch, remote and remote branch, the push URLs as git uses them, the
        outgoing commits and their paths; the plan carries the tip and remote refs
        the list was made from, so the push refuses if either moves."""
        st = repo.state
        distance = await repo.branch_distance(block.source, block.remote, block.remote_branch)
        plan = plan_branch_push(st, block.source, block.remote, block.remote_branch,
                                distance[1] if distance else 0)
        if plan.blocked:
            return DryRun(problem=plan.blocked)
        out, (urls, key) = await asyncio.gather(
            repo.outgoing(block.source, block.remote, plan.target if plan.exists else None),
            repo.push_urls_and_key(block.remote))
        plan = replace(plan.with_urls(urls, key), tip=out.tip, sent_paths=out.sent_paths,
                       history_only=out.history_only, remote_refs=out.remote_refs)
        fetched, stale = pipeline_run.fetch_age(st.last_fetch, time.time(),
                                                config.current()["pipelines.fetch_max_minutes"])
        return pipeline_run.push_dry_run(block, plan, out, fetched, stale)

    # -- running -----------------------------------------------------------------------

    async def _pipeline_run_step(self, name: str, index: int, message: str) -> None:
        """Run…: the dry run again on the state as it is now, then the one
        confirmation; the step itself runs only from it."""
        repo, page = self.repo, self._pipelines_page
        pipeline = page.pipeline(name)
        if repo is None or pipeline is None or next_step(pipeline) != index:
            return
        try:
            await repo.refresh()
            dry = await self._dry_run_step(repo, pipeline.blocks, index)
        except (GitError, ValueError) as exc:
            dry = pipeline_run.not_checked(_words(exc))
        page.set_dry_run(name, index, dry)
        if dry.problem:
            dialogs.inform(self, f"Step {index + 1} cannot run now", dry.problem)
            return
        block, total, current = pipeline.blocks[index], len(pipeline.blocks), repo.state.head.head or ""
        if pipeline_run.makes_commit(block, current) and not message.strip():
            dialogs.inform(self, f"Step {index + 1} needs a message", "Write the new commit's message in the step.")
            return

        def go() -> None:
            self._run(lambda: self._pipeline_execute(repo, name, index, block, dry, message.strip()))

        step = f"Step {index + 1} of {total}"
        if block.action is Action.PUSH:
            if dry.stale:
                self._pipeline_ask_fetch(name, index, block, dry)
                return
            # The Push page's own order (§3): sensitive files, new push URLs, then
            # the push summary; the push runs inside the step (go).
            self._request_push(PushRequest(dry.push, len(dry.outgoing.commits), dry.outgoing, step=step, go=go))
            return
        if block.action is Action.DELETE_BRANCH:
            # Delete branch…'s own dialog, with every list and rule, offering only what
            # the block chose (local only, or local and remote).
            self._show_delete_dialog(repo, dry.delete, lambda _with_remote: go(),
                                     step=pipeline_run.step_view(name, block, index, total),
                                     only=block.with_remote)
            return
        if block.action is Action.COMMIT:
            summary = commit_summary(repo.state, message.strip(), False, None, config.current().sensitive_patterns())
            show_summary(self, replace(summary, heading=f"Step {index + 1} of {total}: {summary.heading}"), go)
            return
        words = pipeline_run.confirm(block, dry, index + 1, total, current)
        parts = [dialogs.note(text, warning=True) for text in words.warnings]
        parts += [dialogs.titled_list(f"{title} · {len(items)}", list(items)) for title, items in words.lists]
        dialogs.choose(self, words.heading, words.body,
                       [("go", words.button, Adw.ResponseAppearance.DESTRUCTIVE if words.destructive
                         else Adw.ResponseAppearance.SUGGESTED)],
                       lambda _id: go(), *parts, default="cancel" if words.warnings or words.destructive else "go",
                       wide=bool(words.lists))

    # -- undo (S4) ----------------------------------------------------------------------

    async def _pipeline_undo(self, name: str) -> None:
        """Undo last step…: the plan from the ids noted around the step
        (pipelines.undo_plan, never read again), said in words, confirmed; then
        _pipeline_undo_execute, which checks each branch is still where the step
        left it. A push cannot be undone (it would need a force push, §3)."""
        page = self._pipelines_page
        pipeline = page.pipeline(name)
        if self.repo is None or pipeline is None:
            return
        try:
            _back, block, noted = undo_last(pipeline)
        except ValueError as exc:
            dialogs.inform(self, "Nothing to undo", str(exc))
            return
        number = len(pipeline.run.done)
        undo = undo_plan(block, noted)
        if undo.refused:
            dialogs.inform(self, f"Step {number} cannot be undone", undo.refused)
            return
        words = pipeline_run.undo_confirm(block, undo, number)
        parts = [dialogs.note(text, warning=True) for text in words.warnings]
        parts += [dialogs.titled_list(title, list(items)) for title, items in words.lists]
        repo = self.repo
        dialogs.choose(self, words.heading, words.body, [("undo", words.button, Adw.ResponseAppearance.SUGGESTED)],
                       lambda _id: self._run(lambda: self._pipeline_undo_execute(repo, name, pipeline)),
                       *parts, wide=True)

    async def _pipeline_undo_execute(self, repo, name: str, confirmed) -> bool:
        """The undo, inside the one-action gate: the pipeline must still be the one
        confirmed; each operation refuses when its branch is not where the step left
        it (a commit made since is never thrown away). On success the step is the
        next one again (a Commit step gets its message back)."""
        page = self._pipelines_page
        pipeline = page.pipeline(name)
        if repo is not self.repo or pipeline != confirmed:
            self.toast("The pipeline changed meanwhile: nothing was undone.")
            return False
        _back, block, noted = undo_last(pipeline)
        number = len(pipeline.run.done)
        message = await self._pipeline_apply_ops(repo, undo_plan(block, noted).ops, f"step {number}")
        await repo.refresh()
        page.step_undone(name, message)
        self.toast(pipeline_run.undo_done_text(block, number))
        return True

    async def _pipeline_apply_ops(self, repo, ops, what: str) -> str:
        """Undo's and the restore point's operations, in order, each with its own
        check; returns an undone commit's message. A branch not where `what` (the
        step, or the run) left it is never moved: a commit made since is never
        thrown away; never --hard (§4.15)."""
        message = ""
        for op in ops:
            st = await repo.refresh()
            here = st.head.head or ""
            if op.kind is UndoKind.UPDATE_REF:
                await repo.undo_merge_into(op.branch, op.new, op.old)
            elif op.kind in (UndoKind.RESET_KEEP, UndoKind.RESET_MERGE):
                tip = await repo.branch_tip(op.branch)
                if here != op.branch or tip != op.new:
                    raise ValueError(f"{op.branch} is not where {what} left it (or you are not on it "
                                     "any more): it was not moved.")
                await repo.reset_to(op.old, "keep" if op.kind is UndoKind.RESET_KEEP else "merge")
            elif op.kind is UndoKind.SOFT_RESET:
                if here != op.branch or op.new is None:
                    raise ValueError(f"You are not on {op.branch} any more: nothing was undone.")
                message = await repo.undo_last_commit(op.new)
            elif op.kind is UndoKind.SWITCH:
                if here != op.branch:
                    await repo.switch(op.branch)
            elif op.kind is UndoKind.DELETE:
                if op.new is None:
                    raise ValueError(f"gitcc did not note where {op.branch} was created: it stays.")
                await repo.remove_new_branch(op.branch, op.new)
            else:  # RECREATE
                await repo.restore_branch(op.branch, op.old)
        return message

    # -- the restore point (owner, 2026-12-22) ------------------------------------------

    async def _pipeline_restore(self, name: str) -> None:
        """Back to before the run…: every branch the pipeline names put back where
        Start… found it (pipelines.restore_plan), past pushes too. The
        confirmation lists, per branch, the commits that leave it, and what stays
        on the remotes; Cancel is the default."""
        repo, page = self.repo, self._pipelines_page
        pipeline = page.pipeline(name)
        if repo is None or pipeline is None:
            return
        try:
            plan, lists = await self._pipeline_restore_read(repo, pipeline)
        except (GitError, ValueError) as exc:
            dialogs.inform(self, "The branches could not be read", _words(exc))
            return
        if plan.refused:
            dialogs.inform(self, "Nothing was put back", plan.refused)
            return
        words = pipeline_run.restore_confirm(pipeline, plan, lists)
        parts = [dialogs.note(text, warning=True) for text in words.warnings]
        parts += [dialogs.titled_list(f"{title} · {len(items)}", list(items)) for title, items in words.lists]
        parts.append(dialogs.note(reflog_note()))
        dialogs.choose(self, words.heading, words.body,
                       [("restore", words.button, Adw.ResponseAppearance.DESTRUCTIVE)],
                       lambda _id: self._run(lambda: self._pipeline_restore_execute(repo, name, pipeline, plan)),
                       *parts, wide=True)

    async def _pipeline_restore_read(self, repo, pipeline):
        """The plan on the repository as it is now, and per branch moved back the
        commits that leave it ("<short> <summary>")."""
        st = await repo.refresh()
        start = pipeline.run.start.before if pipeline.run is not None and pipeline.run.start is not None else ()
        now = dict(await self._pipeline_tips(repo, [b for b, _ in start]))
        plan = restore_plan(pipeline, now, st.head.head or "")
        lists: dict[str, tuple[str, ...]] = {}
        for op in plan.ops:
            if op.kind in (UndoKind.UPDATE_REF, UndoKind.RESET_KEEP) and op.old and op.new:
                commits, more = await repo.commits_between(op.old, op.new)
                lists[op.branch] = tuple(f"{c.short} {c.summary}" for c in commits) + (
                    ("(and older ones)",) if more else ())
        return plan, lists

    async def _pipeline_restore_execute(self, repo, name: str, confirmed, plan) -> bool:
        """Inside the one-action gate: the pipeline and the plan must still be the
        ones confirmed (read again now), then the operations with their checks;
        the run is over and the pipeline a draft again."""
        page = self._pipelines_page
        pipeline = page.pipeline(name)
        if repo is not self.repo or pipeline != confirmed:
            self.toast("The pipeline changed meanwhile: nothing was put back.")
            return False
        again, _lists = await self._pipeline_restore_read(repo, pipeline)
        if again != plan:
            dialogs.inform(self, "Nothing was put back",
                           again.refused or "The branches changed since you were asked: check, then try again.")
            return False
        await self._pipeline_apply_ops(repo, plan.ops, "the run")
        await repo.refresh()
        page.restored(name)
        self.toast(f"Back to before the run of \"{name}\": it is a draft again.")
        return True

    def _pipeline_ask_fetch(self, name: str, index: int, block: Block, dry: DryRun) -> None:
        """A push compared with an old fetch (pipelines.fetch_max_minutes): fetch
        that remote again first, then look at the step once more before Run…."""
        target = f"{block.remote}/{block.remote_branch}"
        dialogs.choose(
            self, f"Fetch {block.remote} first?",
            (f"Step {index + 1} compares {block.source} with {target} as of the last fetch ({dry.fetched}). "
             f"Someone may have pushed since: fetch {block.remote} again, then check the step and run it."),
            [("fetch", f"Fetch {block.remote}", Adw.ResponseAppearance.SUGGESTED)],
            lambda _id: self._run(lambda: self._pipeline_fetch_again(name, index, block.remote)),
            default="fetch")

    async def _pipeline_fetch_again(self, name: str, index: int, remote: str) -> bool:
        repo = self.repo
        if repo is None:
            return False
        await repo.fetch(remote)
        await repo.refresh()
        if repo is self.repo:
            await self._pipeline_dry_run(name, index)
            self.toast(f"Fetched {remote}: check step {index + 1}, then Run… it.")
        return True

    async def _pipeline_ids(self, repo, block: Block) -> tuple[tuple[str, str | None], ...]:
        """Each touched local branch's id now (None: it does not exist)."""
        return await self._pipeline_tips(repo, pipeline_run.touched(block))

    async def _pipeline_execute(self, repo, name: str, index: int, block: Block, dry: DryRun, message: str) -> bool:
        """The step itself, inside the one-action gate. The pipeline must still be
        the one confirmed (same step next, same block)."""
        page = self._pipelines_page
        pipeline = page.pipeline(name)
        if repo is not self.repo or pipeline is None or next_step(pipeline) != index or pipeline.blocks[index] != block:
            self.toast("The pipeline changed meanwhile: nothing was done.")
            return False
        on = (repo.state.head.head or "") if repo.state else ""
        before = await self._pipeline_ids(repo, block)
        finished = True
        if block.action is Action.MERGE and block.way is Way.OVERWRITE:
            await repo.overwrite(dry.overwrite)
        elif block.action is Action.MERGE:
            strategy = dry.option.strategy
            comparison = dry.merge.comparison
            if block.target == on:
                finished = await repo.merge(merge_source(block), strategy, block.target, message or None,
                                            expected=(dry.merge.target_oid, comparison.tip))
            else:
                await repo.merge_into(merge_source(block), block.target, strategy, dry.merge.target_oid,
                                      comparison.tip, message or None)
        elif block.action is Action.SWITCH:
            await repo.switch(block.target)
        elif block.action is Action.NEW_BRANCH:
            await repo.create_branch(block.target, block.source, block.switch)
        elif block.action is Action.COMMIT:
            await repo.commit(message)
        elif block.action is Action.PUSH:
            # The list shown must be for exactly this push; Repo.push then checks the
            # URLs, the tip and the remote refs again right before git runs (§3).
            if not outgoing_matches(dry.push, dry.outgoing):
                self.toast("The step's list of commits is not for this push: nothing was pushed.")
                return False
            if not await self._push(PushRequest(dry.push, len(dry.outgoing.commits), dry.outgoing,
                                                step=f"Step {index + 1}")):
                return False
        elif block.action is Action.DELETE_BRANCH:
            # Repo reads the branch, its upstream, the URLs and the rules again (§3).
            await repo.delete_branch(dry.delete, block.with_remote)
        else:
            return False
        await repo.refresh()
        if not finished:
            # What was merged, as the dry run saw it: only a commit having it as a
            # parent completes the step (pipeline_run.waiting_outcome).
            page.step_waiting(name, Noted(before, (), on, dry.merge.comparison.tip))
            self.toast(pipeline_run.stopped_text(block))
            return False
        page.step_done(name, Noted(before, await self._pipeline_ids(repo, block), on))
        self.toast(pipeline_run.done_text(block, index + 1, len(pipeline.blocks)))
        return True

    async def _pipeline_check_waiting(self, name: str) -> None:
        """A step waiting for its conflicts: done once committed, back to "next"
        once aborted (pipeline_run.waiting_outcome)."""
        repo, page = self.repo, self._pipelines_page
        pipeline = page.pipeline(name)
        if repo is None or repo.state is None or pipeline is None or pipeline.run is None \
                or pipeline.run.waiting is None:
            return
        index = next_step(pipeline)
        block, noted = pipeline.blocks[index], pipeline.run.waiting
        st = repo.state
        in_progress = st.operation is not Operation.NONE or any(c.kind == "unmerged" for c in st.status.changes)
        try:
            now = await repo.branch_tip(block.target)
            parents = (await repo.commit_info(now)).parents
        except (GitError, ValueError):
            return  # git could not tell now: still waiting, looked at again on the next refresh
        outcome = pipeline_run.waiting_outcome(block, noted, now, in_progress, pipeline_run.staged_count(st),
                                               parents)
        if outcome == "done":
            page.step_done(name, Noted(noted.before, await self._pipeline_ids(repo, block), noted.on,
                                       noted.source_tip))
            self.toast(pipeline_run.done_text(block, index + 1, len(pipeline.blocks)))
        elif outcome != "waiting":
            page.stop_waiting(name)
            self.toast(pipeline_run.waiting_text(block, index + 1, outcome))
