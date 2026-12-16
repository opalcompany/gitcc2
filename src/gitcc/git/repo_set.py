"""Group mode: the projects of a linked group work as one repository (full spec §9
"Group mode", approved 2026-12-01).

Under the group there are separate repositories, so nothing here is atomic. Every
group action is planned from each project's current state (pure, unit-tested), then
checked in every project — if one fails the check, nothing runs anywhere — then run
project by project through the same `Repo` methods as for a single repository (so
every rule of CLAUDE.md §3 applies per project), with a result per project and no
automatic rollback.

Phase 0: aligning the projects on the group's branch when linking. A missing branch
is created **from the project's current branch** (no file changes) unless another
local branch is chosen for that project.
"""

from __future__ import annotations

import enum
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from gitcc import config

from .models import Operation, RepoState
from .runner import GitError, explain


class AlignAction(enum.Enum):
    NOTHING = "nothing"  # already on the group's branch
    SWITCH = "switch"  # the local branch exists: switch to it
    TRACK = "track"  # only <remote>/<branch> exists: create it locally, tracking it
    CREATE = "create"  # nowhere: create it from a local branch (default: the current one)


@dataclass(frozen=True)
class Project:
    """What a project is now (from its refreshed RepoState)."""
    path: Path
    head: str | None  # current branch; None when detached
    unborn: bool
    operation: Operation
    local_branches: tuple[str, ...]
    remote_branches: tuple[str, ...]  # "origin/main", …
    remotes: tuple[str, ...]
    changes: int  # tracked files with uncommitted changes

    @property
    def name(self) -> str:
        return self.path.name


def project_of(state: RepoState) -> Project:
    return Project(
        path=state.root,
        head=state.head.head,
        unborn=state.head.unborn,
        operation=state.operation,
        local_branches=tuple(b.name for b in state.local_branches),
        remote_branches=tuple(b.name for b in state.remote_branches),
        remotes=tuple(r.name for r in state.remotes),
        changes=sum(1 for c in state.status.changes if c.is_tracked_change),
    )


@dataclass(frozen=True)
class AlignStep:
    project: Project
    action: AlignAction
    start: str | None = None  # CREATE: the local branch it starts from
    remote_branch: str | None = None  # TRACK: the remote branch it follows
    problem: str | None = None  # refuses the whole alignment
    warning: str | None = None  # shown; Git decides (e.g. may refuse a switch)

    def args(self, branch: str) -> list[str] | None:
        """The git command shown in "Will run" (what Repo runs); None: nothing."""
        if self.problem or self.action is AlignAction.NOTHING:
            return None
        if self.action is AlignAction.SWITCH:
            return ["switch", "--no-overwrite-ignore", branch]
        if self.action is AlignAction.TRACK:
            return ["switch", "--no-overwrite-ignore", "--track", "-c", branch, "--end-of-options",
                    f"refs/remotes/{self.remote_branch}"]
        return ["switch", "--no-track", "--no-overwrite-ignore", "-c", branch, "--end-of-options",
                f"refs/heads/{self.start}"]

    def describe(self, branch: str) -> str:
        """The row's text in the Link dialog (M14)."""
        if self.problem:
            return self.problem
        if self.action is AlignAction.NOTHING:
            return f"on {branch}: nothing to do"
        if self.action is AlignAction.SWITCH:
            return f"on {self.project.head}: switch to {branch}"
        if self.action is AlignAction.TRACK:
            return f"take {self.remote_branch} as {branch} and switch to it"
        if self.start == self.project.head:
            return f"create {branch} from {self.start} (current): files stay as they are"
        return f"create {branch} from {self.start} and switch to it"


def branch_choices(projects: Iterable[Project]) -> list[str]:
    """Every local branch name of any project, sorted."""
    return sorted({b for p in projects for b in p.local_branches})


def default_group_branch(projects: list[Project]) -> str | None:
    """The branch most projects are on (ties: the first project's)."""
    heads = [p.head for p in projects if p.head]
    if not heads:
        return None
    counts = Counter(heads)
    best = max(counts.values())
    return next(h for h in heads if counts[h] == best)


def _remote_branch_for(project: Project, branch: str) -> str | None:
    """<remote>/<branch> to take up, origin (repositories.default_remote) first."""
    preferred = config.current()["repositories.default_remote"]
    for remote in sorted(project.remotes, key=lambda r: r != preferred):
        if f"{remote}/{branch}" in project.remote_branches:
            return f"{remote}/{branch}"
    return None


def plan_alignment(branch: str, projects: list[Project],
                   starts: Mapping[Path, str] | None = None) -> list[AlignStep]:
    """What aligning every project on `branch` does, per project. `starts`: the
    local branch chosen for a project that gets `branch` created (default: its
    current branch, which changes no file)."""
    starts = starts or {}
    steps = []
    for p in projects:
        if p.head is None:
            steps.append(AlignStep(p, AlignAction.NOTHING,
                                   problem="Not on a branch (detached HEAD): switch to a branch first."))
            continue
        if p.operation is not Operation.NONE:
            steps.append(AlignStep(p, AlignAction.NOTHING,
                                   problem=f"A {p.operation.value} is in progress: finish or abort it first."))
            continue
        if p.unborn:
            steps.append(AlignStep(p, AlignAction.NOTHING, problem="No commits yet: commit first."))
            continue
        if p.head == branch:
            steps.append(AlignStep(p, AlignAction.NOTHING))
            continue
        dirty = (f"{p.changes} uncommitted change{'s' if p.changes != 1 else ''}: Git may refuse the switch"
                 if p.changes else None)
        if branch in p.local_branches:
            steps.append(AlignStep(p, AlignAction.SWITCH, warning=dirty))
            continue
        remote_branch = _remote_branch_for(p, branch)
        if remote_branch is not None:
            steps.append(AlignStep(p, AlignAction.TRACK, remote_branch=remote_branch, warning=dirty))
            continue
        start = starts.get(p.path, p.head)
        if start not in p.local_branches:
            steps.append(AlignStep(p, AlignAction.CREATE, start=start,
                                   problem=f"{start} is not a local branch here: choose where to start."))
            continue
        # From the current branch nothing changes in the files; from another one Git
        # checks the files out, and may refuse over uncommitted changes.
        steps.append(AlignStep(p, AlignAction.CREATE, start=start,
                               warning=dirty if start != p.head else None))
    return steps


def problems(steps: Iterable[AlignStep]) -> list[AlignStep]:
    return [s for s in steps if s.problem]


def aligned(projects: Iterable[Project], branch: str) -> bool:
    """Every project is on the group's branch."""
    return all(p.head == branch for p in projects)


async def current_branches(runner, paths: Iterable[str], known: Mapping[str, str | None]) -> dict[str, str | None]:
    """Folder name -> current branch (None: detached, or the folder is missing) of
    each project of a linked group, for its ⚠ (rule E). `known`: path -> branch
    already read (the open repository). Reads only `git symbolic-ref`, which runs
    nothing of the repository's configuration; the projects are not opened."""
    heads: dict[str, str | None] = {}
    for path in paths:
        name = Path(path).name
        if path in known:
            heads[name] = known[path]
        elif not Path(path).is_dir():
            heads[name] = None
        else:
            result = await runner.run(["symbolic-ref", "--quiet", "--short", "HEAD"], cwd=path, check=False)
            heads[name] = result.text.strip() if result.returncode == 0 else None
    return heads


def out_of_line(heads: Mapping[str, str | None], branch: str) -> str | None:
    """The ⚠ text of a linked group whose projects are not all on its branch (name ->
    current branch, None when detached), or None when aligned."""
    off = [f"{name} on {head or 'a detached HEAD'}" for name, head in heads.items() if head != branch]
    if not off:
        return None
    return f"Needs alignment on {branch}: " + ", ".join(off)


class Status(enum.Enum):
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass(frozen=True)
class Result:
    project: str
    status: Status
    message: str = ""


async def align(repos: Mapping[Path, object], steps: list[AlignStep], branch: str) -> list[Result]:
    """Run the alignment, project by project (`repos`: path -> Repo). Refuses to
    start if any step has a problem (nothing runs anywhere). A failure in one project
    does not stop the others; there is no rollback (the result says what happened)."""
    blocked = problems(steps)
    if blocked:
        raise ValueError("Not aligned: " + "; ".join(f"{s.project.name}: {s.problem}" for s in blocked))
    results = []
    for step in steps:
        repo = repos[step.project.path]
        if step.action is AlignAction.NOTHING:
            results.append(Result(step.project.name, Status.SKIPPED, f"already on {branch}"))
            continue
        try:
            if step.action is AlignAction.SWITCH:
                await repo.switch(branch)
            elif step.action is AlignAction.TRACK:
                await repo.track_remote_branch(step.remote_branch)
            else:
                await repo.create_branch(branch, step.start, switch=True)
        except (GitError, ValueError) as exc:
            results.append(Result(step.project.name, Status.FAILED, explain(exc)))
        else:
            results.append(Result(step.project.name, Status.DONE, step.describe(branch)))
    return results
