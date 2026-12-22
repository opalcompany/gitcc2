"""Pushing (CLAUDE.md §3 "Pushing", §4.5, §4.15): the sensitive files check on every
path inside the commits, new push URLs confirmed, pushes to another branch or to
several URLs confirmed, then Repo.push / GroupRepo.push, which check the URLs, the
tip and the remote branches again right before git runs. Moved verbatim from
window.py (refactoring R4): the data-flow guarantee depends on this file. Since
M37 S3b (2026-12-22) the single-repository flow takes a PushRequest, so a
pipeline's Push step goes through exactly the same checks as the Push page.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from gitcc import config
from gitcc.git import repo_set
from gitcc.git.group_repo import GroupRepo
from gitcc.git.models import Outgoing
from gitcc.git.push_plan import PushPlan, new_destinations
from gitcc.git.repo import PushChangedError
from gitcc.git.runner import GitError
from gitcc.git.sensitive import sensitive_paths
from gitcc.widgets import background, dialogs, summaries
from gitcc.widgets.confirm_dialog import show_summary
from gitcc.widgets.confirm_text import ProjectOut, group_push_summary, push_summary
from gitcc.widgets.upstream_text import also_on


def _nothing(*_args) -> None:
    pass


@dataclass(frozen=True)
class PushRequest:
    """One push of one repository and who asked for it (the Push page, or a
    pipeline's Push step, M37). `plan` carries the tip, the remote refs and the
    sent paths of `out`, the outgoing list it was made from (the commits shown are
    the commits sent, §3); `release` gives the asking page back its buttons when
    the flow ends, whatever the end; `changed_urls(remote, urls, key)` shows new
    push URLs after a refused push; `step` ("Step 3 of 5") opens the summary's
    heading; `go`, if set, runs the push after the summary instead of `_push`
    (a pipeline runs it inside its step)."""
    plan: PushPlan
    count: int
    out: Outgoing | None
    release: Callable[[], None] = _nothing
    changed_urls: Callable[[str, tuple[str, ...], str | None], None] | None = None
    step: str = ""
    go: Callable[[], None] | None = None


class PushMixin:
    """Uses: repo, settings, toast, _run, _group, _stack, _push_page,
    _group_push_page, _mark_outcome."""

    def _push_shortcut(self) -> None:
        """Ctrl+Shift+P: open the Push page and push from there, so the same
        confirmation rules apply as for the button."""
        self._stack.set_visible_child_name("push")
        if self._group is not None:
            self._group_push_page.request_push()
        else:
            self._push_page.request_push()

    # -- one repository -----------------------------------------------------------------

    def _on_push_requested(self, _page, plan: PushPlan, count: int) -> None:
        """Push from the Push page. First the sensitive files check on every path
        inside the commits (CLAUDE.md §4.5), then the push confirmation if needed."""
        page = self._push_page
        self._request_push(PushRequest(plan, count, page.outgoing, release=lambda: page.set_busy(False),
                                       changed_urls=page.show_changed_urls))

    def _request_push(self, req: PushRequest) -> None:
        """One push of one repository, from the Push page or a pipeline's Push step
        (M37): the same checks in the same order, whoever asks."""
        plan, count = req.plan, req.count
        patterns = config.current().sensitive_patterns()
        risky = sensitive_paths(plan.sent_paths, patterns) if patterns is not None else []
        if not risky:
            self._check_destinations(req)
            return
        later = set(plan.history_only)
        # Every file, H files marked (M9): deleted again, but inside the commits.
        shown = [(p, "H · inside the commits") if p in later else p for p in risky]
        dialogs.confirm(
            self, "The commits contain files that may hold secrets",
            (f"{summaries.plural(len(risky), 'file')} inside the commits to push "
             f"{'has' if len(risky) == 1 else 'have'} a name often used for passwords or keys. "
             f"The push sends {'its' if len(risky) == 1 else 'their'} content to {plan.remote}, "
             "also for files that a later commit deletes."),
            ("push", "Push anyway"), lambda: self._check_destinations(req),
            dialogs.item_list(shown), dialogs.explanation(
                "Names are checked against safety.sensitive_patterns in the configuration file "
                "(.env, SSH keys, *.pem, *.key, …).", "Details"),
            on_cancel=req.release)

    def _check_destinations(self, req: PushRequest) -> None:
        """A push URL that the last push from gitcc to this remote did not have
        (changed outside gitcc: a hand edit, another program) is confirmed first,
        naming the old and the new places (push_plan.new_destinations)."""
        plan = req.plan
        known = self.settings.known_push_urls(self.repo.root, plan.remote) if self.repo else None
        new = new_destinations(known, plan.urls)
        if not new:
            self._confirm_push(req)
            return
        dialogs.confirm(
            self, f"{plan.remote} points somewhere new",
            (f"Since your last push from gitcc, the push URLs of {plan.remote} changed. If "
             "you did not change them yourself, someone or something else did: check "
             "before sending anything there."),
            ("push", "Push to the new URLs"), lambda: self._confirm_push(req),
            dialogs.titled_list("This push would go to", [(u, "new") if u in new else u for u in plan.urls]),
            dialogs.titled_list("Your last push went to", list(known or ()) or ["(none)"]),
            on_cancel=req.release)

    def _confirm_push(self, req: PushRequest) -> None:
        """The push summary, every time (owner, 2026-12-15; confirm_text.push_summary):
        from which branch to which remote branch at every push URL (CLAUDE.md §3),
        files by type, who the commits name. A push into a branch that is not the
        upstream, or to several push URLs, is a warning in it (it was a dialog of its
        own): then Cancel is the default."""
        background.start(self._summarize_push(req))

    async def _summarize_push(self, req: PushRequest) -> None:
        repo, plan, count, out = self.repo, req.plan, req.count, req.out
        people: tuple[tuple[str, str], ...] | None = ()
        if repo is not None and out is not None:
            try:
                people = await repo.commit_people(out.revs)
            except GitError:
                people = None  # said as a warning: the names were not checked
        if repo is None or repo is not self.repo or out is None:
            req.release()
            return
        state = repo.state
        email = state.identity.email.value if state is not None and state.identity.email else None
        files = out.changes.files if out.changes is not None else ()
        on = (state.head.head or "") if state is not None else None
        summary = push_summary(plan, count, out.truncated, files, people, email,
                               also_on(state, plan.local, plan.remote), on)
        if req.step:
            summary = replace(summary, heading=f"{req.step}: {summary.heading}")
        go = req.go or (lambda: self._run(lambda: self._push(req)))
        show_summary(self, summary, go, on_cancel=req.release)

    async def _push(self, req: PushRequest) -> bool:
        """True when pushed (a pipeline's step is done then)."""
        plan, count = req.plan, req.count
        if not self.repo:
            req.release()
            return False
        try:
            # The URLs and the commit shown are checked again right before pushing
            # (CLAUDE.md §3, data-flow guarantee).
            await self.repo.push(plan.local, plan.remote, plan.remote_branch, plan.set_upstream,
                                 expected_urls=plan.urls, expected_urls_key=plan.urls_key,
                                 expected_tip=plan.tip, expected_remote_refs=plan.remote_refs)
        except PushChangedError as exc:
            self.repo.request_refresh()  # the page lists the commits and URLs as they are now
            body = str(exc)
            if exc.urls:
                if req.changed_urls is not None:
                    req.changed_urls(plan.remote, exc.urls, exc.urls_key)
                body += f"\n\nPush URLs of {plan.remote} now:\n" + "\n".join(f"• {u}" for u in exc.urls)
            self._mark_outcome("failed")
            dialogs.inform(self, "Nothing was pushed", body)
            return False
        except GitError as exc:
            if not plan.many_urls:
                raise
            # Audit M10: with several push URLs git sends to each in turn; the ones
            # before the failure already have the commits. Said, not hidden.
            self.repo.request_refresh()
            self._mark_outcome("failed")
            dialogs.inform(self, f"Push to {plan.remote} failed part way",
                           (f"Git sends to the push URLs of {plan.remote} one after the other. The URLs before "
                            "the one that failed already have the commits; Git's message below names the one "
                            "that failed."),
                           dialogs.item_list(list(plan.urls)), dialogs.monospace_text(str(exc)))
            return False
        finally:
            req.release()
        # The places this push went to: a new one is confirmed next time.
        if self.repo:
            self.settings.set_known_push_urls(self.repo.root, plan.remote, plan.urls)
        self._mark_outcome("pushed")
        if req.step:
            return True  # the pipeline's toast says it (with the steps left)
        if count == 0:
            self.toast(f"Created {plan.target}")
        else:
            self.toast(f"Pushed {summaries.plural(count, 'commit')} to {plan.target}")
        return True

    # -- linked group -------------------------------------------------------------------

    def _on_group_push_requested(self, _page, items: list) -> None:
        """Group push (M17), in the order of a single push (owner, 2026-12-16: the
        group gaps; §4.15, like one repository): first the sensitive files check on
        every path any project's commits send ("project/path", H files marked), then
        the new push URLs of any project, then the summary of the whole push
        (_confirm_group_push). Then GroupRepo.push, where each project's checks run
        again right before its push."""
        group = self._group
        pushing = [i for i in items if i.will_push]
        if group is None or not pushing:
            self._group_push_page.set_busy(False)
            return
        patterns = config.current().sensitive_patterns()
        shown: list = []
        for item in pushing:
            risky = sensitive_paths(item.plan.sent_paths, patterns) if patterns is not None else []
            later = set(item.plan.history_only)
            shown += [(f"{item.label}/{p}", "H · inside the commits") if p in later else f"{item.label}/{p}"
                      for p in risky]
        if not shown:
            self._check_group_destinations(group, items)
            return
        dialogs.confirm(
            self, "The commits contain files that may hold secrets",
            (f"{summaries.plural(len(shown), 'file')} inside the commits to push "
             f"{'has' if len(shown) == 1 else 'have'} a name often used for passwords or keys. "
             f"The push sends {'its' if len(shown) == 1 else 'their'} content, also for files that a "
             "later commit deletes."),
            ("push", "Push anyway"), lambda: self._check_group_destinations(group, items),
            dialogs.item_list(shown), dialogs.explanation(
                "Names are checked against safety.sensitive_patterns in the configuration file "
                "(.env, SSH keys, *.pem, *.key, …).", "Details"),
            on_cancel=lambda: self._group_push_page.set_busy(False))

    def _check_group_destinations(self, group: GroupRepo, items: list) -> None:
        """Push URLs that the last push from gitcc to that remote did not have, in any
        project, confirmed first (push_plan.new_destinations), as for one repository."""
        new: list = []
        known_all: list = []
        for item in (i for i in items if i.will_push):
            plan = item.plan
            known = self.settings.known_push_urls(group.member(item.label).root, plan.remote)
            fresh = new_destinations(known, plan.urls)
            if fresh:
                new += [(f"{item.label}: {u}", "new") if u in fresh else f"{item.label}: {u}" for u in plan.urls]
                known_all += [f"{item.label}: {u}" for u in known or ()] or [f"{item.label}: (none)"]
        if not new:
            self._confirm_group_push(group, items)
            return
        dialogs.confirm(
            self, "Some projects point somewhere new",
            ("Since your last push from gitcc, push URLs changed in these projects. If you did not "
             "change them yourself, someone or something else did: check before sending anything there."),
            ("push", "Push to the new URLs"), lambda: self._confirm_group_push(group, items),
            dialogs.titled_list("This push would go to", new),
            dialogs.titled_list("Your last push went to", known_all),
            on_cancel=lambda: self._group_push_page.set_busy(False))

    def _confirm_group_push(self, group: GroupRepo, items: list) -> None:
        """The group push summary, every time (confirm_text.group_push_summary)."""
        background.start(self._summarize_group_push(group, items))

    async def _summarize_group_push(self, group: GroupRepo, items: list) -> None:
        projects: list[ProjectOut] = []
        for item in (i for i in items if i.will_push):
            out = item.outgoing
            people: tuple[tuple[str, str], ...] | None = ()
            try:
                people = await group.member(item.label).commit_people(out.revs) if out is not None else ()
            except GitError:
                people = None  # said as a warning: the names were not checked
            files = out.changes.files if out is not None and out.changes is not None else ()
            projects.append(ProjectOut(item.label, item.plan, item.count, bool(out and out.truncated), files,
                                       people))
        if self._group is not group:
            self._group_push_page.set_busy(False)
            return
        skipped = [(i.label, i.status) for i in items if not i.will_push]
        summary = group_push_summary(projects, skipped, group.identity[1] if group.identity else None)

        def push() -> None:
            if self._group is group:
                self._run(lambda: self._group_push(group, items))
            else:
                self._group_push_page.set_busy(False)

        show_summary(self, summary, push, on_cancel=lambda: self._group_push_page.set_busy(False))

    async def _group_push(self, group: GroupRepo, items: list) -> None:
        try:
            results = await group.push(items)
        finally:
            self._group_push_page.set_busy(False)
        by_label = {i.label: i for i in items}
        done = [r for r in results if r.status is repo_set.Status.DONE]
        failed = [r for r in results if r.status is repo_set.Status.FAILED]
        for result in done:
            # The places this push went to: a new one is confirmed next time.
            plan = by_label[result.project].plan
            self.settings.set_known_push_urls(group.member(result.project).root, plan.remote, plan.urls)
        if not failed:
            self._mark_outcome("pushed")
            self.toast(f"Pushed {summaries.join_names([r.project for r in done])}")
            return
        self._mark_outcome("failed")
        # Retry lists every project again and asks again before pushing anything.
        dialogs.project_results(
            self, "The group push did not finish",
            (f"Pushed: {summaries.join_names([r.project for r in done]) or 'no project'}. Not pushed: "
             f"{summaries.join_names([r.project for r in failed])}. Nothing was undone. Retry "
             "lists every project again and asks before pushing what is left."),
            [(f"{r.project}: {r.message}", r.status.value) for r in results],
            lambda: self._group is group and self._group_push_page.request_push())
