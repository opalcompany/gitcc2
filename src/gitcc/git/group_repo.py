"""Group mode, phase 1: the Commit page of a linked group (full spec §9 "Group mode",
mockup M16).

`GroupRepo` stands where the Commit page expects a `Repo`: its paths start with the
project's label ("my-project/src/login.py"), and every action is split per project
and handed to that project's own `Repo` (so every rule of CLAUDE.md §3 applies per
project). A group commit is one commit per project with staged files, each with the
same message plus the line `Group-Commit: <id>` (a random id, nothing else: no group
or project name goes into the shared history). Not atomic: everything is checked in
every project first, then committed project by project, with a result per project.

The pure parts (labels, splitting paths, the combined state, the trailer, the check
before committing) are module functions, unit-tested.
"""

from __future__ import annotations

import asyncio
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from gi.repository import GObject

from .branches import cherry_pick_blocked
from .discard import DiscardPlan
from .group_branches import (
    GroupComparison,
    GroupMergePreview,
    GroupPickPreview,
    group_merge_verdict,
    group_pick_verdict,
    remote_deletion,
    switch_problems,
)
from .merge import Strategy, merge_blocked
from .group_push import ProjectPush, default_remote, load_project, remote_choice
from .models import (
    BranchHeader,
    ConfigValue,
    DeletePlan,
    FileChange,
    Identity,
    MergeOutcome,
    Operation,
    OverwritePlan,
    RepoState,
    StatusResult,
)
from .repo_set import AlignAction, AlignStep, Result, Status, plan_alignment, project_of
from .runner import GitError, explain

TRAILER = "Group-Commit"
_TRAILER_LINE = re.compile(rf"^{TRAILER}: ([0-9a-f]{{8,32}})$", re.MULTILINE)


# -- pure helpers ---------------------------------------------------------------------


def _label(root: Path, depth: int) -> str:
    if depth == 0:
        return root.name
    chain = [p.name for p in list(root.parents)[:depth] if p.name]
    return f"{root.name} ({' › '.join(reversed(chain))})"


def labels_for(roots: Sequence[Path]) -> list[str]:
    """One label per project, as shown in the tree: the folder name, or with as
    many parent folders as it takes to tell it apart ("site (work)", "site (home ›
    backup)"). Milestone 24 audit, H2: a label never contains "/" and is unique, so
    a group path ("site (work)/src/a.py") can never be read as a path of another
    project (with "/" in labels, "x/site" could be project "x/site" or the file
    "site" of project "x")."""
    labels = []
    for root in roots:
        depth = 0
        while depth < len(root.parents) and any(
                other != root and _label(other, depth) == _label(root, depth) for other in roots):
            depth += 1
        labels.append(_label(root, depth))
    return [f"{label} #{labels[:i].count(label) + 1}" if labels.count(label) > 1 else label
            for i, label in enumerate(labels)]


def check_labels(labels: Sequence[str]) -> None:
    """Refuse labels that could route a path to the wrong project (H2)."""
    if len(set(labels)) != len(labels) or any("/" in label or not label for label in labels):
        raise ValueError("Two projects of this group cannot be told apart: " + ", ".join(labels))


def split_paths(paths: Sequence[str], labels: Sequence[str]) -> dict[str, list[str]]:
    """Group paths -> {label: paths inside that project}. "." is every project; a
    project's own folder ("my-project/") is "." in it; folders keep their "/".
    Labels never contain "/" (labels_for, check_labels), so the first path segment
    names exactly one project."""
    result: dict[str, list[str]] = {}
    # Longest labels first: "a/b" must win over "a" for "a/b/x".
    ordered = sorted(labels, key=len, reverse=True)
    for path in paths:
        above = [lab for lab in labels if path == "." or lab.startswith(f"{path.rstrip('/')}/")]
        if above:
            for label in above:
                result.setdefault(label, []).append(".")
            continue
        label = next((lab for lab in ordered if path == lab or path.startswith(f"{lab}/")), None)
        if label is None:
            raise ValueError(f"Not a path of this group: {path}")
        rest = path[len(label):].lstrip("/")
        result.setdefault(label, []).append(rest or ".")
    return result


def per_project(changes: Sequence[FileChange], labels: Sequence[str]) -> dict[str, list[FileChange]]:
    """Group changes -> {label: its changes}, every label present, in group order
    (the Commit page's totals per project: counts are never summed across projects)."""
    result: dict[str, list[FileChange]] = {label: [] for label in labels}
    ordered = sorted(labels, key=len, reverse=True)
    for change in changes:
        label = next((lab for lab in ordered if change.path.startswith(f"{lab}/")), None)
        if label is not None:
            result[label].append(change)
    return result


def prefixed(change: FileChange, label: str) -> FileChange:
    """A project's change as a group path ("my-project/src/a.py")."""
    return replace(change, path=f"{label}/{change.path}",
                   orig_path=f"{label}/{change.orig_path}" if change.orig_path else None)


def combine(branch: str, identity: tuple[str, str] | None,
            members: Sequence[tuple[str, RepoState]]) -> RepoState:
    """One RepoState for the Commit page: every project's changes under its label,
    the group's branch (None when a project is elsewhere: the page then shows the
    group as not on one branch), the group's identity, the first operation in
    progress. Amend is not offered in group mode (head_pushed None)."""
    changes = tuple(prefixed(c, label) for label, state in members for c in state.status.changes)
    heads = {state.head.head for _label, state in members}
    head = branch if heads == {branch} else None
    first = members[0][1] if members else None
    operation = next((s.operation for _l, s in members if s.operation is not Operation.NONE), Operation.NONE)
    who = (Identity(ConfigValue(identity[0], "group", "gitcc group"), ConfigValue(identity[1], "group", "gitcc group"))
           if identity else Identity(None, None))
    ahead = sum(s.compare_ahead or 0 for _l, s in members)
    return RepoState(
        root=first.root if first else Path("/"),
        status=StatusResult(BranchHeader(first.head.oid if first else None, head), changes),
        local_branches=(), remote_branches=(), remotes=(),
        identity=who, operation=operation, last_fetch=None,
        compare_ref=None, compare_ahead=ahead or None, compare_behind=None,
        staged_hidden=tuple(prefixed(c, label) for label, state in members for c in state.staged_hidden),
    )


def new_group_commit_id() -> str:
    return secrets.token_hex(4)


def with_trailer(message: str, commit_id: str) -> str:
    """The message with `Group-Commit: <id>` as its last line (after a blank line)."""
    return f"{message.rstrip()}\n\n{TRAILER}: {commit_id}\n"


def without_trailer(message: str) -> str:
    """The message without its `Group-Commit:` line (a pack's suggested message
    must not carry one: Undo would take the pack for that group commit)."""
    return _TRAILER_LINE.sub("", message).rstrip()


def trailer_id(message: str) -> str | None:
    match = _TRAILER_LINE.search(message)
    return match.group(1) if match else None


def commit_problems(branch: str, members: Sequence[tuple[str, RepoState]]) -> list[str]:
    """Why the group commit cannot run (nothing runs anywhere), per project that has
    staged files: not on the group's branch (rule E), an operation in progress,
    unresolved conflicts. No project with staged files is a problem too."""
    staged = [(label, s) for label, s in members if any(c.has_staged for c in s.status.changes)]
    if not staged:
        return ["Tick the files you want to commit."]
    problems = []
    for label, state in staged:
        if state.head.head != branch:
            problems.append(f"{label} is on {state.head.head or 'a detached HEAD'}, not on {branch}: align the group.")
        elif state.operation is not Operation.NONE:
            problems.append(f"{label}: a {state.operation.value} is in progress.")
        elif any(c.is_conflicted for c in state.status.changes):
            problems.append(f"{label}: resolve the conflicts first.")
    return problems


def identity_mismatches(identity: tuple[str, str], members: Sequence[tuple[str, RepoState]]) -> list[str]:
    """Projects with staged files whose identity is not the group's (rule F)."""
    result = []
    for label, state in members:
        if not any(c.has_staged for c in state.status.changes):
            continue
        who = state.identity
        if not who.complete or (who.name.value, who.email.value) != identity:
            result.append(label)
    return result


# -- the facade -----------------------------------------------------------------------


class GroupUndoneError(ValueError):
    """A group merge or overwrite that failed in one project; every project went
    back where it was (`not_back`: those that could not)."""

    def __init__(self, action: str, project: str, reason: str, undone: list[str], not_back: list[str],
                 lost: list[str] | None = None):
        """`lost` (audit M9): projects that went back to their commit, but whose
        uncommitted changes (listed as lost in the confirmation) are gone."""
        self.action, self.project, self.reason = action, project, reason
        self.undone, self.not_back, self.lost = undone, not_back, list(lost or [])
        if not_back:
            text = (f"The {action} failed in {project} ({reason}); not everything could be undone: "
                    + "; ".join(not_back) + ".")
        elif self.lost:
            text = (f"The {action} failed in {project} ({reason}); every project went back to its commit, but "
                    f"the uncommitted changes listed before are lost in {', '.join(self.lost)}.")
        else:
            text = f"Nothing was changed: the {action} failed in {project} ({reason}), so every project went back."
        super().__init__(text)


class GroupDivergedError(ValueError):
    """A group pull where some projects' branch and the remote branch have diverged:
    nothing was merged; the group merge on the Branches page does it."""

    def __init__(self, target: str, projects: list[str], branch: str | None = None):
        self.target, self.projects = target, projects
        local = branch or "the branch"
        super().__init__(f"Cannot fast-forward in {', '.join(projects)}: {local} and {target} have diverged "
                         f"there. Nothing was pulled; merge {target} on the Branches page.")


class GroupSwitchError(ValueError):
    """A group switch that Git refused in one project; the others went back."""

    def __init__(self, project: str, branch: str, reason: str, switched_back: list[str], not_back: list[str]):
        self.project, self.branch, self.reason = project, branch, reason
        self.switched_back, self.not_back = switched_back, not_back
        if not_back:
            text = (f"Switching to {branch} failed in {project} ({reason}); could not switch back: "
                    + "; ".join(not_back) + ".")
        else:
            text = f"Nothing was switched to {branch}: Git refused in {project}. {reason}"
        super().__init__(text)


@dataclass(frozen=True)
class Member:
    label: str
    repo: object  # Repo


class GroupRepo(GObject.Object):
    """The linked group as the Commit page's repository."""

    __gtype_name__ = "GitccGroupRepo"
    __gsignals__ = {
        "state-changed": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "refresh-failed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self, name: str, branch: str, identity: tuple[str, str] | None, repos: Sequence[object]):
        super().__init__()
        self.name = name
        self.branch = branch
        self.identity = identity
        labels = labels_for([r.root for r in repos])
        check_labels(labels)
        self.members = [Member(label, repo) for label, repo in zip(labels, repos)]
        # The group's one remote choice (phase 2): a name every project has.
        self.remote: str | None = default_remote(
            remote_choice(self._states()), [getattr(r, "selected_remote", None) for r in repos])
        self.state: RepoState | None = None
        self._refreshing = False
        self._queued = False
        # asyncio keeps only a weak reference to a task: kept here, a running
        # refresh cannot be collected before it ends (code review, 2026-12-07).
        self._refresh_task: asyncio.Task | None = None

    @property
    def labels(self) -> list[str]:
        return [m.label for m in self.members]

    def member(self, label: str):
        return self._member_obj(label).repo

    def _member_obj(self, label: str) -> Member:
        return next(m for m in self.members if m.label == label)

    def member_of(self, path: str) -> tuple[object, str]:
        """(project Repo, path inside it) for a group path."""
        (label, paths), = split_paths([path], self.labels).items()
        return self.member(label), paths[0]

    def resolve(self, path: str) -> Path:
        repo, rest = self.member_of(path)
        return repo.root if rest == "." else repo.root / rest

    def _states(self) -> list[tuple[str, RepoState]]:
        return [(m.label, m.repo.state) for m in self.members if m.repo.state is not None]

    # -- refresh --------------------------------------------------------------------

    async def refresh(self) -> RepoState:
        for m in self.members:
            await m.repo.refresh()
        return self.recombine()

    def recombine(self) -> RepoState:
        """The combined state from each project's last refresh, without running git:
        one project refreshed by itself (the open one, after an action of another
        page), or the group's identity changed. A remote choice that is no longer
        common (removed in one project) falls back to the default."""
        choice = remote_choice(self._states())
        if self.remote not in choice.common:
            self.remote = default_remote(choice, [getattr(m.repo, "selected_remote", None) for m in self.members])
        self.state = combine(self.branch, self.identity, self._states())
        self.emit("state-changed", self.state)
        return self.state

    def request_refresh(self) -> None:
        """At most one refresh running and one queued, like Repo."""
        if self._refreshing:
            self._queued = True
            return
        # Set before the task starts: two requests in a row start one refresh.
        self._refreshing = True
        self._refresh_task = asyncio.ensure_future(self._refresh_loop())

    async def settled(self) -> None:
        """Wait until no refresh of the group runs or waits, like Repo.settled."""
        while self._refreshing and self._refresh_task is not None and not self._refresh_task.done():
            await asyncio.wait({self._refresh_task})

    async def _refresh_loop(self) -> None:
        try:
            while True:
                self._queued = False
                try:
                    await self.refresh()
                except (GitError, OSError, ValueError) as exc:
                    self.emit("refresh-failed", str(exc))
                if not self._queued:
                    break
        finally:
            self._refreshing = False

    # -- actions, split per project ---------------------------------------------------

    async def _each(self, paths: Sequence[str], call) -> None:
        try:
            for label, inside in split_paths(paths, self.labels).items():
                await call(self.member(label), inside)
        finally:
            self.request_refresh()

    async def stage(self, paths: list[str]) -> None:
        await self._each(paths, lambda repo, inside: repo.stage(inside))

    async def stage_listed(self, files: list[str]) -> None:
        await self._each(files, lambda repo, inside: repo.stage_listed(inside))

    async def unstage(self, paths: list[str]) -> None:
        await self._each(paths, lambda repo, inside: repo.unstage(inside))

    async def discard(self, plan: DiscardPlan, delete_untracked: bool) -> None:
        """A confirmed DiscardPlan of group paths, run per project."""
        parts: dict[str, DiscardPlan] = {}
        for attr in ("restore_paths", "restored", "deleted_new", "untracked"):
            values = getattr(plan, attr)
            if not values:
                continue
            for label, inside in split_paths(values, self.labels).items():
                getattr(parts.setdefault(label, DiscardPlan()), attr).extend(inside)
        try:
            for label, part in parts.items():
                await self.member(label).discard(part, delete_untracked)
        finally:
            self.request_refresh()

    # -- the Branches page in group mode (step 3a) -------------------------------------

    async def compare(self, source: str, common: int, target: str | None = None) -> GroupComparison:
        """`source` against the group's branch (or the local branch `target`, the
        merge destination, M32) in every project that has a branch of that name
        (local or remote); the others are listed as missing, with their newest
        `common` commits of that branch as context (owner, 2026-12-08: the right
        list always holds every project)."""
        have, missing = self._with_source(source)
        per_project, problems, context, context_more = [], [], [], False
        for m in have:
            try:
                per_project.append((m.label, await m.repo.compare(source, common, target=target)))
            except (GitError, ValueError) as exc:
                problems.append((m.label, explain(exc)))
        for label in missing:
            try:
                commits, more = await self.member(label).recent_history(common, target)
            except (GitError, ValueError) as exc:
                problems.append((label, explain(exc)))
                continue
            context.append((label, commits))
            context_more = context_more or more
        return GroupComparison(source, tuple(per_project), tuple(missing), tuple(problems),
                               tuple(context), context_more)

    def _plan(self, states: Sequence[RepoState], branch: str,
              starts: Mapping[str, str] | None) -> list[tuple[str, AlignStep]]:
        by_path = {m.repo.root: m.label for m in self.members}
        chosen = {m.repo.root: starts[m.label] for m in self.members if starts and m.label in starts}
        steps = plan_alignment(branch, [project_of(s) for s in states], chosen)
        return [(by_path[step.project.path], step) for step in steps]

    def switch_plan(self, branch: str, starts: Mapping[str, str] | None = None) -> list[tuple[str, AlignStep]]:
        """What switching the group to `branch` does in each project, from the last
        refresh (owner, 2026-12-08: any branch, not only those every project has):
        switch where the local branch exists, create it tracking the remote branch
        where only that exists, else create it from a local branch (`starts`: label
        -> the branch chosen; default the project's current branch). Problems
        (detached HEAD, an operation in progress, no commits) refuse it all."""
        states = [m.repo.state for m in self.members]
        if any(s is None for s in states):
            raise ValueError("Not every project has been read yet: refresh first.")
        return self._plan(states, branch, starts)

    async def switch(self, branch: str, starts: Mapping[str, str] | None = None) -> None:
        """Every project to `branch`, all or nothing (owner, 2026-12-04), planned as
        `switch_plan` on freshly read states (2026-12-08: also a branch some projects
        lack): checked in every project first (nothing runs if one fails); if Git
        refuses in one project, the projects already done go back to their branch and
        a branch created there is removed again (only if still where it was
        created), and GroupSwitchError says where and why."""
        states = [await m.repo.refresh() for m in self.members]
        plan = self._plan(states, branch, starts)
        blocked = [f"{label}: {step.problem}" for label, step in plan if step.problem]
        if blocked:
            raise ValueError(f"Nothing was switched to {branch}: " + "; ".join(blocked) + ".")
        done: list[tuple[Member, str | None, str | None]] = []  # member, branch before, created at
        try:
            for m, (label, step), state in zip(self.members, plan, states):
                if step.action is AlignAction.NOTHING:
                    continue
                try:
                    if step.action is AlignAction.SWITCH:
                        await m.repo.switch(branch)
                    elif step.action is AlignAction.TRACK:
                        await m.repo.track_remote_branch(step.remote_branch)
                    else:
                        await m.repo.create_branch(branch, step.start, switch=True)
                except (GitError, ValueError) as exc:
                    not_back = []
                    for back, before, created in reversed(done):
                        try:
                            if before is not None:
                                await back.repo.switch(before)
                            if created is not None:
                                await back.repo.remove_new_branch(branch, created)
                        except (GitError, ValueError) as again:
                            not_back.append(f"{back.label} stays on {branch} ({explain(again)})")
                    raise GroupSwitchError(label, branch, explain(exc), [b.label for b, _, _ in done],
                                           not_back) from None
                created = await m.repo.branch_tip(branch) if step.action is not AlignAction.SWITCH else None
                done.append((m, state.head.head, created))
        finally:
            self.request_refresh()

    # -- step 3b: merge and overwrite, all or nothing ---------------------------------

    def _with_source(self, source: str) -> tuple[list[Member], list[str]]:
        have, missing = [], []
        for m in self.members:
            state = m.repo.state
            names = ({b.name for b in state.local_branches} | {b.name for b in state.remote_branches}) \
                if state else set()
            (have if source in names else missing).append(m if source in names else m.label)
        return have, missing

    async def merge_preview(self, source: str, target: str | None = None) -> GroupMergePreview:
        """The dry run in every project that has `source` (read-only), into the
        group's branch or the local branch `target` (M32)."""
        have, missing = self._with_source(source)
        previews, problems = [], []
        for m in have:
            try:
                previews.append((m.label, await m.repo.merge_preview(source, target)))
            except (GitError, ValueError) as exc:
                problems.append((m.label, explain(exc)))
        return GroupMergePreview(source, tuple(previews), tuple(missing), tuple(problems))

    async def merge(self, source: str, strategy: Strategy, message: str | None = None,
                    ids: Mapping[str, tuple[str, str]] | None = None) -> list[tuple[str, MergeOutcome]]:
        """Merge `source` in every project that has something to bring, all or
        nothing (owner, 2026-12-04): every project checked and dry-run again first
        (no conflicts anywhere, nothing in the way, each on the group's branch); then
        project by project; if one fails, every project merged so far goes back by
        itself (`git reset --merge <id before>`: never --hard, milestone 24 audit
        H3), the failing one too when the merge stopped on conflicts (if git refused,
        it changed nothing there), and GroupUndoneError says so. `message`: the
        merge commit's message in every project (M33), None for git's default.
        `ids`: per project (group branch's id, source's id) the "Merge…" window
        showed (security audit 2026-12-21, M2): every project that would merge is
        compared before any runs; one that moved, or was not in the window, refuses
        the whole merge with nothing changed.
        Returns what each merged project got."""
        for m in self.members:
            await m.repo.refresh()
        elsewhere = [f"{m.label} is on {m.repo.state.head.head or 'a detached HEAD'}" for m in self.members
                     if m.repo.state is not None and m.repo.state.head.head != self.branch]
        if elsewhere:  # audit M1: never merge into another branch than the one shown
            raise ValueError(f"Nothing was merged: not every project is on {self.branch} ("
                             + "; ".join(elsewhere) + "). Switch the group first.")
        preview = await self.merge_preview(source)
        blocked = {m.label: reason for m in self.members
                   if (reason := merge_blocked(m.repo.state)) is not None}
        verdict_now = group_merge_verdict(preview, strategy, blocked)
        if not verdict_now.can_run:
            raise ValueError(f"Nothing was merged: {verdict_now.reason}")
        if ids is not None:
            moved = [label for label in verdict_now.projects
                     if label not in ids or await self._member_obj(label).repo.merge_ids(source) != tuple(ids[label])]
            if moved:
                raise ValueError(f"Nothing was merged: {source} or {self.branch} changed since the dry run in "
                                 + ", ".join(moved) + " (a commit or a fetch, for example in a terminal). "
                                 "Check, then merge again.")
        steps: list[tuple[Member, str]] = []
        outcomes = []
        try:
            for label in verdict_now.projects:
                m = self._member_obj(label)
                before = (await m.repo.head_commit())[0]
                expected = tuple(ids[label]) if ids is not None else None
                try:
                    done = await m.repo.merge(source, strategy, self.branch, message, expected=expected)
                except (GitError, ValueError) as exc:
                    await self._undo(steps, "merge", label, explain(exc))  # git changed nothing here
                if not done:
                    await self._undo([*steps, (m, before)], "merge", label, "the merge stopped with conflicts")
                steps.append((m, before))
                outcomes.append((label, await m.repo.merge_outcome(before)))
        finally:
            self.request_refresh()
        return outcomes

    async def merge_into(self, source: str, target: str, strategy: Strategy,
                         ids: Mapping[str, tuple[str, str]], message: str | None = None
                         ) -> list[tuple[str, MergeOutcome]]:
        """Merge `source` into the local branch `target` of every project, without
        switching (M32 S4): the group as one repository, all or nothing. `ids`:
        project → (target's id, source's id) as the window showed them.

        Checked first, nothing runs if one fails: no operation in progress, the dry
        run again (no conflicts anywhere, every project compared, each able to move
        forward for FF_ONLY), the ids known. Then Repo.merge_into project by project
        (each checks its ids again); if one fails, the projects done so far go back
        (`update-ref <old> <new>`: only if still at the new commit) and
        GroupUndoneError says so. Your files and branches are never touched."""
        for m in self.members:
            await m.repo.refresh()
        busy = [f"{m.label}: a {m.repo.state.operation.value} is in progress" for m in self.members
                if m.repo.state is not None and m.repo.state.operation is not Operation.NONE]
        if busy:
            raise ValueError("Nothing was merged: " + "; ".join(busy) + ".")
        preview = await self.merge_preview(source, target)
        if preview.problems:
            raise ValueError("Nothing was merged: the dry run did not finish in "
                             + "; ".join(f"{label} ({why})" for label, why in preview.problems) + ".")
        conflicts = [label for label, p in preview.previews if p.conflicts]
        if conflicts:
            raise ValueError(f"Nothing was merged: conflicts expected in {', '.join(conflicts)}. Merge that "
                             "project alone first, on its branch.")
        todo = [label for label, p in preview.previews if not p.up_to_date]
        if not todo:
            raise ValueError(f"Nothing was merged: {target} already has every commit of {source} in every project.")
        if strategy is Strategy.FF_ONLY:
            behind = [label for label, p in preview.previews if label in todo and not p.fast_forward]
            if behind:
                raise ValueError(f"Nothing was merged: {target} has commits of its own in {', '.join(behind)}, "
                                 "so it cannot just move forward there.")
        unknown = [label for label in todo if label not in ids]
        if unknown:
            raise ValueError(f"Nothing was merged: {', '.join(unknown)} changed since the window opened. "
                             "Open Merge… again.")
        steps: list[tuple[Member, str, str]] = []  # member, id before, id after
        outcomes = []
        try:
            for label in todo:
                m = self._member_obj(label)
                old, source_oid = ids[label]
                try:
                    outcome = await m.repo.merge_into(source, target, strategy, old, source_oid, message)
                    steps.append((m, old, await m.repo.branch_tip(target)))
                except (GitError, ValueError) as exc:
                    await self._undo_into(steps, target, label, explain(exc))
                outcomes.append((label, outcome))
        finally:
            self.request_refresh()
        return outcomes

    async def _undo_into(self, steps: list[tuple[Member, str, str]], target: str, project: str,
                         reason: str) -> None:
        """Every project of `steps` back to its id before, newest first (only where
        `target` is still at the new id), then GroupUndoneError."""
        undone, not_back = [], []
        for m, old, new in reversed(steps):
            try:
                await m.repo.undo_merge_into(target, new, old)
                undone.append(m.label)
            except (GitError, ValueError) as exc:
                not_back.append(f"{m.label} could not go back ({explain(exc)})")
        raise GroupUndoneError("merge", project, reason, undone, not_back)

    # -- explorer step B2: cherry-pick in every project ---------------------------------

    async def cherry_pick_preview(self, orders: Mapping[str, Sequence[str]]) -> GroupPickPreview:
        """The chained dry run of each project's commits (`orders`: project → full
        ids, oldest first), read-only: nothing is written but unreachable objects."""
        previews, problems = [], []
        for label, oids in orders.items():
            try:
                previews.append((label, await self.member(label).cherry_pick_preview(list(oids))))
            except (GitError, ValueError) as exc:
                problems.append((label, explain(exc)))
        return GroupPickPreview(tuple((label, tuple(oids)) for label, oids in orders.items()),
                                tuple(previews), tuple(problems))

    async def cherry_pick(self, orders: Mapping[str, Sequence[str]],
                          shorts: Mapping[str, str]) -> list[tuple[str, int]]:
        """Copy each project's commits onto the group's branch there (always `-x`), all
        or nothing (owner, 2026-12-07, like the group merge): every project checked
        and dry-run again first (on the group's branch, nothing in the way, no
        conflict anywhere); then project by project; if one fails, that one is put
        back (its cherry-pick aborted, else `reset --merge`) and so is every project
        done so far (`reset --merge`, never --hard), and GroupUndoneError says so.
        Returns how many commits each project got."""
        for m in self.members:
            await m.repo.refresh()
        elsewhere = [f"{label} is on {state.head.head or 'a detached HEAD'}" for label in orders
                     if (state := self.member(label).state) is not None and state.head.head != self.branch]
        if elsewhere:  # never into another branch than the one shown
            raise ValueError(f"Nothing was copied: not every project is on {self.branch} ("
                             + "; ".join(elsewhere) + "). Switch the group first.")
        blocked = {label: reason for label in orders
                   if (reason := cherry_pick_blocked(self.member(label).state)) is not None}
        verdict_now = group_pick_verdict(await self.cherry_pick_preview(orders), shorts, blocked)
        if not verdict_now.can_run:
            raise ValueError(f"Nothing was copied: {verdict_now.reason}")
        # Files on disk Git does not track where the commits write (an ignored .env):
        # every project checked before the first one runs (Repo.refuse_untracked_in_the_way).
        for label in verdict_now.projects:
            try:
                await self.member(label).refuse_untracked_in_the_way(list(orders[label]))
            except ValueError as exc:
                raise ValueError(f"{label}: {exc}") from exc
        steps: list[tuple[Member, str]] = []
        copied = []
        try:
            for label in verdict_now.projects:
                m = self._member_obj(label)
                oids = list(orders[label])
                before = (await m.repo.head_commit())[0]
                try:
                    applied, reason = await m.repo.cherry_pick(oids, True), "the cherry-pick stopped with conflicts"
                except (GitError, ValueError) as exc:
                    applied, reason = False, explain(exc)
                if not applied:
                    await self._back_out_pick(m, before, steps)
                    await self._undo(steps, "cherry-pick", label, reason)
                steps.append((m, before))
                copied.append((label, len(oids)))
        finally:
            self.request_refresh()
        return copied

    @staticmethod
    async def _back_out_pick(m: Member, before: str, steps: list[tuple[Member, str]]) -> None:
        """The project where a cherry-pick failed: abort it if it stopped halfway
        (back to `before`); if it is still elsewhere (the abort failed, or git stopped
        after some commits without a cherry-pick in progress), it joins `steps`, so
        `reset --merge` brings it back with the others."""
        state = await m.repo.refresh()
        if state.operation is Operation.CHERRY_PICK:
            try:
                await m.repo.abort_cherry_pick()
            except (GitError, ValueError):
                pass  # reset --merge below
        if (await m.repo.head_commit())[0] != before:
            steps.append((m, before))

    async def overwrite_plans(self, source: str) -> tuple[list[tuple[str, OverwritePlan]], list[str]]:
        """Overwrite every project's branch with `source` (the group's remote branch),
        in every project that has it: each project's plan (what it loses), and the
        projects skipped (no such remote branch)."""
        have, missing = self._with_source(source)
        plans = []
        for m in have:
            plans.append((m.label, await m.repo.overwrite_plan(source)))
        return plans, missing

    async def overwrite(self, plans: list[tuple[str, OverwritePlan]]) -> None:
        """Every plan, all or nothing (owner, 2026-12-04): if one project fails, the
        projects overwritten so far go back to their previous commit (their
        uncommitted changes, listed as lost, do not come back)."""
        steps: list[tuple[Member, str]] = []
        try:
            for label, plan in plans:
                m = self._member_obj(label)
                if plan.source_oid == plan.head_oid and not plan.dirty and not plan.replaced:
                    continue  # already exactly that
                try:
                    await m.repo.overwrite(plan)
                except (GitError, ValueError) as exc:
                    by_label = dict(plans)
                    lost = [s.label for s, _oid in steps if by_label[s.label].dirty or by_label[s.label].replaced]
                    await self._undo(steps, "overwrite", label, explain(exc), mode="keep", lost=lost)
                steps.append((m, plan.head_oid))
        finally:
            self.request_refresh()

    # -- step 3c: New / Delete branch in every project ------------------------------------

    async def new_branch_problem(self, name: str) -> str | None:
        """The New branch dialog's check, in every project: the name must be free
        everywhere."""
        for m in self.members:
            problem = await m.repo.new_branch_problem(name)
            if problem is not None:
                return problem if "exists already" not in problem else f"{m.label}: {problem}"
        return None

    async def create_branch(self, name: str, start: str, switch: bool = True) -> None:
        """`name` from the local branch `start` in every project, all or nothing:
        checked everywhere first; if Git refuses in one project, the branches already
        created are removed again (they are still at `start`) and the projects
        already switched go back."""
        members = [(m.label, await m.repo.refresh()) for m in self.members]
        if switch:  # every project must be able to switch back
            problems = switch_problems(members, start)
        else:
            problems = [f"{label}: there is no local branch {start}" for label, s in members
                        if start not in {b.name for b in s.local_branches}]
        problem = "; ".join(problems) if problems else await self.new_branch_problem(name)
        if problem:
            raise ValueError(f"Nothing was created: {problem.rstrip('.')}.")
        steps: list[tuple[Member, str | None, str]] = []  # member, branch before, where it starts
        try:
            for m, (_label, state) in zip(self.members, members):
                tip = await m.repo.branch_tip(start)
                try:
                    await m.repo.create_branch(name, start, switch)
                except (GitError, ValueError) as exc:
                    undone, not_back = [], []
                    for back, before, oid in reversed(steps):
                        try:
                            if switch and before:
                                await back.repo.switch(before)
                            await back.repo.remove_new_branch(name, oid)
                            undone.append(back.label)
                        except (GitError, ValueError) as again:
                            not_back.append(f"{back.label} keeps {name} ({explain(again)})")
                    raise GroupUndoneError("branch creation", m.label, explain(exc), undone, not_back) from None
                steps.append((m, state.head.head, tip))
        finally:
            self.request_refresh()

    async def delete_plans(self, name: str) -> tuple[list[tuple[str, DeletePlan]], list[str]]:
        """What deleting `name` means in every project that has it (each project's
        rules: not its current branch, not protected), and the projects without it."""
        plans, missing = [], []
        for m in self.members:
            state = m.repo.state
            if state is None or name not in {b.name for b in state.local_branches}:
                missing.append(m.label)
                continue
            plans.append((m.label, await m.repo.delete_plan(name)))
        return plans, missing

    async def delete_branch(self, plans: list[tuple[str, DeletePlan]], with_remote: bool) -> None:
        """Delete the branch in every project of `plans`.

        `with_remote` (only when group_branches.remote_deletion offers it): every
        project's remote branch first, each guarded by its lease; a remote deletion
        cannot be undone (that would be a push), so if one fails, no local branch is
        touched and GroupUndoneError names the remote branches already gone. Then the
        local branches, all or nothing: one that fails brings the ones deleted before
        back, at the same commit."""
        if with_remote:
            offered, why = remote_deletion(plans)
            if not offered:
                raise ValueError(why)
        try:
            gone_remote: list[str] = []
            if with_remote:
                # Audit M8: every remote branch tried first (push --dry-run, same lease);
                # nothing is deleted anywhere unless all would go. Git has no lock
                # across repositories: this leaves only seconds for someone to push.
                refused = []
                for label, plan in plans:
                    if plan.upstream_oid is None:
                        continue
                    try:
                        await self.member(label).delete_upstream(plan, dry_run=True)
                    except (GitError, ValueError) as exc:
                        refused.append(f"{label}: {explain(exc)}")
                if refused:
                    raise ValueError("Nothing was deleted: " + "; ".join(refused))
                for label, plan in plans:
                    if plan.upstream_oid is None:
                        continue
                    try:
                        await self.member(label).delete_upstream(plan)
                    except (GitError, ValueError) as exc:
                        raise GroupUndoneError(
                            "remote deletion", label, explain(exc), [],
                            [f"{p} is already deleted on its remote (only a push brings it back)"
                             for p in gone_remote]) from None
                    gone_remote.append(f"{label}: {plan.upstream}")
            deleted: list[tuple[str, DeletePlan]] = []
            for label, plan in plans:
                try:
                    await self.member(label).delete_branch(
                        plan, upstream_deleted=with_remote and plan.upstream_oid is not None)
                except (GitError, ValueError) as exc:
                    undone, not_back = [], []
                    for back, back_plan in reversed(deleted):
                        try:
                            await self.member(back).restore_branch(back_plan.branch, back_plan.tip_oid)
                            undone.append(back)
                        except (GitError, ValueError) as again:
                            not_back.append(f"{back}: {back_plan.branch} not restored ({explain(again)})")
                    not_back += [f"{p} is already deleted on its remote" for p in gone_remote]
                    raise GroupUndoneError("branch deletion", label, explain(exc), undone, not_back) from None
                deleted.append((label, plan))
        finally:
            self.request_refresh()

    # -- Fetch / Pull for the group (after step 3, owner 2026-12-04) -----------------

    async def _network_problems(self, remotes_of) -> list[str]:
        """Every project's network checks for the remotes it would contact, before
        any of them is contacted (§3 per project)."""
        problems = []
        for m in self.members:
            for remote in remotes_of(m):
                problem = await m.repo.network_problem(remote)
                if problem:
                    problems.append(f"{m.label}: {problem.rstrip('.')}")
        return problems

    def _common_remote(self) -> str:
        if self.remote is None:
            raise ValueError("The projects have no remote name in common: nothing to fetch for the whole group.")
        return self.remote

    async def fetch(self, all_remotes: bool = False) -> list[Result]:
        """The group's remote (or every remote) in every project. Checked everywhere
        first: one project that may not fetch, nothing is fetched. A fetch only
        updates remote-tracking branches, so one that fails is reported per project
        (Result) without undoing the others."""
        remote = None if all_remotes else self._common_remote()

        def remotes_of(m: Member) -> list[str]:
            if remote is not None:
                return [remote]
            return [r.name for r in m.repo.state.remotes] if m.repo.state else []

        problems = await self._network_problems(remotes_of)
        if problems:
            raise ValueError("Nothing was fetched: " + "; ".join(problems) + ".")
        results = []
        try:
            for m in self.members:
                try:
                    await (m.repo.fetch_all() if all_remotes else m.repo.fetch(remote))
                    results.append(Result(m.label, Status.DONE))
                except (GitError, ValueError) as exc:
                    results.append(Result(m.label, Status.FAILED, explain(exc)))
        finally:
            self.request_refresh()
        return results

    async def pull(self) -> list[tuple[str, int, str]]:
        """Pull the group's remote branch (`<remote>/<group branch>`) in every
        project, all or nothing: checked everywhere first (on the group's branch,
        nothing in progress, may fetch); fetched everywhere; if any project has
        diverged, nothing is fast-forwarded (GroupDivergedError: merge on the Branches
        page); otherwise every project is fast-forwarded to the commit checked, and if
        one fails, those done go back (`reset --keep`: uncommitted changes stay).
        Returns (project, commits brought, "fast-forward" / "up to date" / "missing")."""
        remote, branch = self._common_remote(), self.branch
        members = [(m.label, await m.repo.refresh()) for m in self.members]
        problems = [f"{label}: on {s.head.head or 'a detached HEAD'}, not on {branch}"
                    for label, s in members if s.head.head != branch]
        problems += [f"{label}: a {s.operation.value} is in progress" for label, s in members
                     if s.operation is not Operation.NONE]
        problems += await self._network_problems(lambda _m: [remote])
        if problems:
            raise ValueError("Nothing was pulled: " + "; ".join(problems) + ".")
        try:
            failed = []
            for m in self.members:
                try:
                    await m.repo.fetch(remote, prune=False)
                except (GitError, ValueError) as exc:
                    failed.append(f"{m.label}: {explain(exc)}")
            if failed:
                raise ValueError("Nothing was merged: the fetch failed in " + "; ".join(failed))
            statuses = [(m, *await m.repo.pull_status(remote, branch)) for m in self.members]
            diverged = [m.label for m, kind, _n, _oid in statuses if kind == "diverged"]
            if diverged:
                raise GroupDivergedError(f"{remote}/{branch}", diverged, branch)
            steps: list[tuple[Member, str]] = []
            outcomes = []
            for m, kind, count, oid in statuses:
                if kind != "fast-forward":
                    outcomes.append((m.label, 0, kind))
                    continue
                before = (await m.repo.head_commit())[0]
                try:
                    await m.repo.fast_forward(oid, branch, before)
                except (GitError, ValueError) as exc:
                    await self._undo(steps, "pull", m.label, explain(exc), mode="keep")
                steps.append((m, before))
                outcomes.append((m.label, count, kind))
            return outcomes
        finally:
            self.request_refresh()

    async def _undo(self, steps: list[tuple[Member, str]], action: str, project: str, reason: str,
                    mode: str = "merge", lost: list[str] | None = None) -> None:
        """Put every project of `steps` back where it was, newest first, then raise.
        `mode`: `reset --merge` or `--keep` (Repo.reset_to): never --hard, so a change
        made meanwhile is kept, and a project that cannot go back is named."""
        undone, not_back = [], []
        for m, before in reversed(steps):
            try:
                await m.repo.reset_to(before, mode=mode)
                undone.append(m.label)
            except (GitError, ValueError) as exc:
                not_back.append(f"{m.label} could not go back ({explain(exc)})")
        raise GroupUndoneError(action, project, reason, [p for p in undone if p != project], not_back,
                               [p for p in (lost or []) if p in undone])

    async def _prefixed_all(self, method: str) -> tuple[FileChange, ...]:
        """Every project's answer to Repo.<method>(), as group paths."""
        result: list[FileChange] = []
        for m in self.members:
            result += [prefixed(c, m.label) for c in await getattr(m.repo, method)()]
        return tuple(result)

    async def ignored_files(self) -> tuple[FileChange, ...]:
        """Commit page filters (M20): every project's ignored files, as group paths."""
        return await self._prefixed_all("ignored_files")

    async def unchanged_files(self) -> tuple[FileChange, ...]:
        """Commit page filters (M20): every project's tracked files without changes."""
        return await self._prefixed_all("unchanged_files")

    async def deleted_files(self) -> tuple[FileChange, ...]:
        """Files page, Deleted filter (M26): each project's files its own branch's
        history deleted, as group paths."""
        return await self._prefixed_all("deleted_files")

    async def stage_ignored(self, path: str) -> None:
        repo, inside = self.member_of(path)
        try:
            await repo.stage_ignored(inside)
        finally:
            self.request_refresh()

    async def diff(self, paths: list[str], untracked: list[str]) -> tuple[str, str]:
        """Each project's diff; with several projects, each part under its label."""
        by_paths = split_paths(paths, self.labels) if paths else {}
        by_new = split_paths(untracked, self.labels) if untracked else {}
        staged_parts, unstaged_parts = [], []
        several = len(set(by_paths) | set(by_new)) > 1
        for label in self.labels:
            if label not in by_paths and label not in by_new:
                continue
            staged, unstaged = await self.member(label).diff(by_paths.get(label, []), by_new.get(label, []))
            head = f"### {label}\n" if several else ""
            if staged:
                staged_parts.append(head + staged)
            if unstaged:
                unstaged_parts.append(head + unstaged)
        return "\n".join(staged_parts), "\n".join(unstaged_parts)

    # -- the group push (phase 2, M17) ---------------------------------------------------

    def remote_choice(self):
        return remote_choice(self._states())

    def select_remote(self, name: str) -> None:
        """The group's one remote choice: only a name every project has; each project
        selects it too, so every page follows (one remote selection everywhere)."""
        choice = self.remote_choice()
        if name not in choice.common:
            lacking = dict(choice.missing).get(name, ())
            raise ValueError(f"Not every project has a remote called {name}"
                             + (f" (missing in {', '.join(lacking)})." if lacking else "."))
        self.remote = name
        for m in self.members:
            m.repo.select_remote(name)

    async def push_items(self) -> list[ProjectPush]:
        """What a group push would do in each project, listed now (read again on every
        load of the page; the push checks it again project by project)."""
        return [await load_project(m.label, m.repo, self.branch, self.remote) for m in self.members]

    async def push(self, items: Sequence[ProjectPush]) -> list[Result]:
        """Push each project that has something to push, exactly as listed: Repo.push
        reads its push URLs, branch tip and remote-tracking branches again right before
        running and refuses if any changed. A refusal or failure stops that project
        only; the others proceed (A). Results per project, in group order."""
        results = []
        try:
            for item in items:
                if not item.will_push:
                    results.append(Result(item.label, Status.SKIPPED, item.status))
                    continue
                plan = item.plan
                try:
                    await self.member(item.label).push(
                        plan.local, plan.remote, plan.remote_branch, plan.set_upstream,
                        expected_urls=plan.urls, expected_urls_key=plan.urls_key, expected_tip=plan.tip,
                        expected_remote_refs=plan.remote_refs)
                except (GitError, ValueError) as exc:  # also PushChangedError: nothing was sent there
                    results.append(Result(item.label, Status.FAILED, explain(exc)))
                else:
                    results.append(Result(item.label, Status.DONE, item.status))
        finally:
            self.request_refresh()
        return results

    # -- the group commit ---------------------------------------------------------------

    def problems(self) -> list[str]:
        return commit_problems(self.branch, self._states())

    def identity_mismatches(self) -> list[str]:
        return identity_mismatches(self.identity, self._states()) if self.identity else []

    async def commit(self, message: str, commit_id: str | None = None) -> tuple[str, list[Result]]:
        """Check every project (fresh states), write the group's identity where it
        differs (the caller warned first, rule F), then commit per project with staged
        files, the same message and the same `Group-Commit:` id. Returns (id, results).
        `commit_id`: Retry failed after a partial group commit reuses its id, so the
        projects committed later still belong to the same group commit."""
        await self.refresh()
        problems = self.problems()
        if problems:
            raise ValueError(" ".join(problems))
        if self.identity is None:
            raise ValueError("The group has no identity: set it with ✎ in the identity box.")
        if commit_id is not None and not re.fullmatch(r"[0-9a-f]{8,32}", commit_id):
            raise ValueError(f"Not a group commit id: {commit_id}")
        commit_id = commit_id or new_group_commit_id()
        text = with_trailer(message, commit_id)
        mismatched = set(self.identity_mismatches())  # from the states checked above
        results = []
        try:
            for label, state in self._states():
                repo = self.member(label)
                if not any(c.has_staged for c in state.status.changes):
                    results.append(Result(label, Status.SKIPPED, "nothing staged"))
                    continue
                try:
                    if label in mismatched:
                        await repo.set_identity(*self.identity)
                    await repo.commit(text)
                except (GitError, ValueError) as exc:
                    results.append(Result(label, Status.FAILED, explain(exc)))
                else:
                    results.append(Result(label, Status.DONE, "committed"))
        finally:
            self.request_refresh()
        return commit_id, results

    async def undo_targets(self, commit_id: str) -> list[tuple[str, str]]:
        """(label, commit id) of every project whose newest commit carries `commit_id`;
        refuses if any of them cannot be undone (pushed, merge, first commit): all or
        none, checked before anything changes."""
        targets, refused = [], []
        for m in self.members:
            state = await m.repo.refresh()
            if state.head.unborn:
                continue
            if trailer_id(await m.repo.last_commit_message()) != commit_id:
                continue
            if not state.can_undo_last_commit:
                refused.append(m.label)
            oid, _short, _summary = await m.repo.head_commit()
            targets.append((m.label, oid))
        if refused:
            raise ValueError("The group commit cannot be undone: it is pushed (or a merge) in "
                             + ", ".join(refused) + ". Nothing was undone.")
        return targets

    async def undo(self, commit_id: str) -> str:
        """Undo the group commit `commit_id` in every project where it is the newest
        commit; returns its message without the trailer (for the commit box)."""
        targets = await self.undo_targets(commit_id)
        if not targets:
            raise ValueError("That group commit is no longer the newest one anywhere; nothing was undone.")
        message = ""
        try:
            for label, oid in targets:
                message = await self.member(label).undo_last_commit(oid)
        finally:
            self.request_refresh()
        return without_trailer(message)
