"""Group mode, phase 2: the group push (full spec §9 "Group mode", mockup M17).

A group push is one push per project, all to the same remote name and the group's
branch. One remote choice for the group, offering only the names every project has
(a group always pushes to the same remote name in every project). Each project's push
is planned exactly as on the single Push page (push_plan.plan_push, the outgoing
commits, the push URLs read with get-url), and its own checks of CLAUDE.md §3 run in
Repo.push right before it: a project that fails them is not pushed and is reported,
the others proceed (A, not atomic).

The pure parts (common remotes, the default choice, what is pushed where) are
unit-tested without git.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, replace

from gitcc import config

from .models import Outgoing, RepoState
from .push_plan import PushPlan, outgoing_matches, plan_push
from .runner import GitError, explain


@dataclass(frozen=True)
class RemoteChoice:
    common: tuple[str, ...]  # remote names every project has, in the first project's order
    missing: tuple[tuple[str, tuple[str, ...]], ...]  # (other name, projects without it)


def remote_choice(members: Sequence[tuple[str, RepoState]]) -> RemoteChoice:
    names = [[r.name for r in state.remotes] for _label, state in members]
    if not names:
        return RemoteChoice((), ())
    every = set.intersection(*(set(n) for n in names))
    seen: list[str] = []
    for project_names in names:
        seen += [n for n in project_names if n not in seen]
    common = tuple(n for n in seen if n in every)
    missing = tuple(
        (n, tuple(label for (label, state), project_names in zip(members, names) if n not in project_names))
        for n in seen if n not in every)
    return RemoteChoice(common, missing)


def default_remote(choice: RemoteChoice, preferred: Sequence[str | None] = ()) -> str | None:
    """The first preferred name every project has (the open project's selected
    remote), else `repositories.default_remote` (origin), else the first common one."""
    for name in (*preferred, config.current()["repositories.default_remote"]):
        if name in choice.common:
            return name
    return choice.common[0] if choice.common else None


@dataclass(frozen=True)
class ProjectPush:
    """One project of a group push: its plan (with the tip, the remote refs, the push
    URLs and the paths sent, as listed), its outgoing commits, or why it is not
    pushed."""

    label: str
    plan: PushPlan
    outgoing: Outgoing | None = None
    problem: str | None = None

    @property
    def count(self) -> int:
        return len(self.outgoing.commits) if self.outgoing else 0

    @property
    def will_push(self) -> bool:
        """Something to send (commits, or a new remote branch), listed for exactly
        this target (push_plan.outgoing_matches), and nothing blocks it."""
        return (self.problem is None and outgoing_matches(self.plan, self.outgoing)
                and (self.count > 0 or not self.plan.exists))

    @property
    def status(self) -> str:
        """One line for the project's row and the confirmation."""
        if self.problem:
            return self.problem
        if not self.will_push:
            return "nothing to push"
        what = f"{self.count} commit{'s' if self.count != 1 else ''}" if self.count else "no new commits"
        where = f"new branch {self.plan.target}" if not self.plan.exists else self.plan.target
        return f"{what} → {where}"


def plan_project(label: str, state: RepoState | None, branch: str, remote: str | None) -> ProjectPush:
    """Where the project's push goes: the group's branch to `<remote>/<branch>`, as
    plan_push would push it with that remote chosen. Refused when the project is not on
    the group's branch (rule E), or when its remote branch has commits it lacks (git
    would refuse anyway: never forced)."""
    if state is None:
        return ProjectPush(label, PushPlan(blocked="not read yet"), problem="not read yet: refresh")
    if remote is None:
        return ProjectPush(label, PushPlan(blocked="no remote"), problem="no remote that every project has")
    if state.head.head != branch:
        return ProjectPush(label, PushPlan(blocked="not aligned"),
                           problem=f"on {state.head.head or 'a detached HEAD'}, not on {branch}: align the group")
    plan = plan_push(state, prefer_remote=remote)
    if plan.blocked:
        return ProjectPush(label, plan, problem=plan.blocked)
    if plan.remote != remote:
        return ProjectPush(label, plan, problem=f"has no remote called {remote}")
    if plan.behind:
        return ProjectPush(label, plan, problem=f"{plan.target} has {plan.behind} commit"
                           f"{'s' if plan.behind != 1 else ''} not here: pull first")
    return ProjectPush(label, plan)


async def load_project(label: str, repo, branch: str, remote: str | None) -> ProjectPush:
    """plan_project, then the outgoing commits and the push URLs git really uses (as
    the Push page loads them); the plan gets what the push checks again (tip, remote
    refs, URLs) and the paths it sends (sensitive files check)."""
    item = plan_project(label, repo.state, branch, remote)
    if item.problem is not None:
        return item
    plan = item.plan
    try:
        outgoing, (urls, key) = await asyncio.gather(
            repo.outgoing(plan.local, plan.remote, plan.target if plan.exists else None),
            repo.push_urls_and_key(plan.remote),
        )
    except (GitError, ValueError) as exc:
        return ProjectPush(label, plan, problem=f"cannot list the outgoing commits: {explain(exc)}")
    plan = plan.with_urls(urls, key)
    if plan.blocked:
        return ProjectPush(label, plan, problem=plan.blocked)
    plan = replace(plan, tip=outgoing.tip, sent_paths=outgoing.sent_paths,
                   history_only=outgoing.history_only, remote_refs=outgoing.remote_refs)
    return ProjectPush(label, plan, outgoing)
