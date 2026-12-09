"""The Branches page in group mode, step 3a (full spec §9 M19 and "Step 3 split into
sub-steps", approved 2026-12-04): the group's branch, the sources, switching, and the
commits of every project in one list.

Owner's rule: a linked group, when on, behaves as much as possible like one
repository — checks in every project before anything runs, all or nothing.

Pure (no git, no GTK): GroupRepo runs the commands, the view shows the results.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from gitcc import config

from .branches import cherry_verdict
from .merge import Strategy, verdict
from .models import (
    BranchComparison,
    CherryPickPreview,
    CompareCommit,
    DeletePlan,
    MergePreview,
    Operation,
    RepoState,
)

Members = Sequence[tuple[str, RepoState]]  # (project label, its refreshed state)


def group_locals(members: Members) -> tuple[list[str], dict[str, list[str]]]:
    """The local branch names every project has (the right panel's list, sorted), and
    for the others the projects that lack them ("missing in web")."""
    names = sorted({b.name for _label, s in members for b in s.local_branches})
    common, partial = [], {}
    for name in names:
        missing = [label for label, s in members if name not in {b.name for b in s.local_branches}]
        if missing:
            partial[name] = missing
        else:
            common.append(name)
    return common, partial


SWITCH_TRACK, SWITCH_CREATE, SWITCH_HERE = "track", "create", "here"


@dataclass(frozen=True)
class SwitchLine:
    """One line of a group branch's note in the switch dropdowns (owner, 2026-12-09:
    the projects listed by what switching does there, easy to read): `how` is
    SWITCH_TRACK (taken from `remote`), SWITCH_CREATE or SWITCH_HERE (already a
    local branch)."""
    how: str
    projects: tuple[str, ...]
    remote: str = ""

    @property
    def words(self) -> str:
        return {SWITCH_TRACK: f"from {self.remote}", SWITCH_CREATE: "new branch",
                SWITCH_HERE: "already local"}[self.how]

    @property
    def text(self) -> str:
        return f"{self.words}: {', '.join(self.projects)}"


SwitchNote = tuple[SwitchLine, ...]  # () for a branch every project has locally


def note_text(note: SwitchNote) -> str:
    """The note in one line (tooltip, screen reader): "from origin: api; new branch: web"."""
    return "; ".join(line.text for line in note)


def _remote_of(remotes: set[str], preferred: str) -> str:
    # The remote GroupRepo.switch takes it from (repo_set._remote_branch_for): the
    # preferred one first, else the first by name.
    return preferred if preferred in remotes else sorted(remotes)[0]


def switch_targets(members: Members, preferred: str = "origin") -> list[tuple[str, SwitchNote]]:
    """Every branch the group can switch to (owner, 2026-12-08: not only those every
    project has): local branches of any project and remote branches (by name) of
    any project; first those every project has locally (note ()), then the others
    with a note saying what switching does in each project: taken from a remote
    (one line per remote), created, already local (GroupRepo.switch plans it).
    `preferred`: repositories.default_remote."""
    local = {label: {b.name for b in s.local_branches} for label, s in members}
    remote: dict[str, dict[str, set[str]]] = {}  # label -> branch -> remotes having it
    for label, s in members:
        remote[label] = {}
        for b in s.remote_branches:
            if b.branch != "HEAD":
                remote[label].setdefault(b.branch, set()).add(b.remote)
    names = sorted(set().union(*local.values(), *(set(r) for r in remote.values()))) if members else []
    common, others = [], []
    for name in names:
        lacking = [label for label, _s in members if name not in local[label]]
        if not lacking:
            common.append((name, ()))
            continue
        by_remote: dict[str, list[str]] = {}
        created = []
        for label in lacking:
            if name in remote[label]:
                by_remote.setdefault(_remote_of(remote[label][name], preferred), []).append(label)
            else:
                created.append(label)
        here = [label for label, _s in members if label not in lacking]
        lines = [SwitchLine(SWITCH_TRACK, tuple(labels), r)
                 for r, labels in sorted(by_remote.items(), key=lambda kv: (kv[0] != preferred, kv[0]))]
        if created:
            lines.append(SwitchLine(SWITCH_CREATE, tuple(created)))
        if here:
            lines.append(SwitchLine(SWITCH_HERE, tuple(here)))
        others.append((name, tuple(lines)))
    return common + others


def switch_choices(members: Members, branch: str | None,
                   preferred: str | None = None) -> tuple[list[str], dict[str, SwitchNote]]:
    """The names of a dropdown of the group's branch (context band, Branches page)
    and the notes of those not local everywhere; the group's `branch` always listed
    (first when no project has it locally any more). `preferred` defaults to
    repositories.default_remote."""
    targets = switch_targets(members, preferred or config.current()["repositories.default_remote"])
    names = [name for name, _note in targets]
    if branch and branch not in names:
        names.insert(0, branch)
    return names, {name: note for name, note in targets if note}


def group_sources(members: Members, current: str | None) -> list[tuple[str, list[str]]]:
    """Every branch name of any project except the group's current branch, local
    names first then remote ones, each with the projects that have it."""
    def have(name: str, remote: bool) -> list[str]:
        return [label for label, s in members
                if name in {b.name for b in (s.remote_branches if remote else s.local_branches)}]

    local = sorted({b.name for _l, s in members for b in s.local_branches} - {current})
    remote = sorted({b.name for _l, s in members for b in s.remote_branches})
    return [(n, have(n, False)) for n in local] + [(n, have(n, True)) for n in remote]


def in_projects(have: Sequence[str], members: Members) -> str:
    """"" when every project has it, else "in 2 of 3 projects: not in web"."""
    labels = [label for label, _s in members]
    missing = [label for label in labels if label not in have]
    if not missing:
        return ""
    return f"in {len(have)} of {len(labels)} projects: not in {', '.join(missing)}"


def switch_problems(members: Members, branch: str) -> list[str]:
    """Why the group cannot switch to `branch`, per project, before anything runs
    (all or nothing, owner 2026-12-04). Uncommitted changes are not a problem here:
    Git carries them over or refuses, and a refusal switches the others back."""
    problems = []
    for label, s in members:
        if s.operation is not Operation.NONE:
            problems.append(f"{label}: a {s.operation.value} is in progress")
        elif s.head.detached or s.head.head is None:
            problems.append(f"{label}: not on a branch (detached HEAD), so it could not switch back")
        elif branch not in {b.name for b in s.local_branches}:
            problems.append(f"{label}: there is no local branch {branch}")
    return problems


def uncommitted(members: Members) -> list[tuple[str, int]]:
    """Projects with uncommitted changes to tracked files, and how many."""
    result = []
    for label, s in members:
        n = sum(1 for c in s.status.changes if c.is_tracked_change)
        if n:
            result.append((label, n))
    return result


def deletable_names(members: Members, group_branch: str | None, protected) -> list[str]:
    """Step 3c: local branch names of any project that Delete branch… offers: never
    the group's branch, never a protected one."""
    skip = set(protected) | {group_branch}
    return sorted({b.name for _l, s in members for b in s.local_branches} - skip)


def remote_deletion(plans: Sequence[tuple[str, DeletePlan]]) -> tuple[bool, str | None]:
    """Delete local and remote in the group (owner, 2026-12-04: all or nothing):
    offered only when every project that has a remote branch as upstream is in sync
    with it and may delete it. (offered, why not)."""
    with_upstream = [(label, p) for label, p in plans if p.upstream_oid is not None]
    if not with_upstream:
        return False, "No project has a remote branch as its upstream."
    off = [f"{label} (↑{p.upstream_ahead} ↓{p.upstream_behind})" for label, p in with_upstream if not p.in_sync]
    if off:
        return False, "Not in sync with its remote branch in " + ", ".join(off) + ", so the remote branches stay."
    refused = [f"{label}: {p.remote_refused}" for label, p in with_upstream if p.remote_refused]
    if refused:
        return False, "The remote branches stay: " + "; ".join(refused)
    return True, None


def oldest_fetch(members: Members) -> tuple[float | None, str | None]:
    """The oldest last fetch among the projects and which project it is; (None,
    label) when a project was never fetched (that is the oldest)."""
    oldest: tuple[float | None, str | None] = (None, None)
    for label, s in members:
        if s.last_fetch is None:
            return None, label
        if oldest[0] is None or s.last_fetch < oldest[0]:
            oldest = (s.last_fetch, label)
    return oldest


@dataclass(frozen=True)
class GroupMergePreview:
    """Step 3b: the dry run of merging `source` in every project that has it."""

    source: str
    previews: tuple[tuple[str, MergePreview], ...]
    missing: tuple[str, ...] = ()
    problems: tuple[tuple[str, str], ...] = ()  # projects where the dry run failed


@dataclass(frozen=True)
class GroupMergeVerdict:
    """The verdict of a group merge, and of a group cherry-pick (group_pick_verdict)."""

    can_run: bool
    lines: tuple[str, ...]  # one per project: "app: 2 incoming commits, no conflicts"
    reason: str | None  # why it cannot run, or None
    projects: tuple[str, ...]  # the projects that would merge
    incoming: int  # commits brought, all projects together


def group_merge_verdict(preview: GroupMergePreview, strategy: Strategy,
                        blocked: Mapping[str, str] | None = None) -> GroupMergeVerdict:
    """All or nothing (owner, 2026-12-04): the group merge runs only if every project
    that has something to bring can merge it without conflicts; projects without the
    source or already up to date are skipped and said so. `blocked`: projects where
    no merge can start now (merge.merge_blocked), by label."""
    blocked = dict(blocked or {})
    lines, projects, incoming, reasons = [], [], 0, []
    for label, p in preview.previews:
        v = verdict(p, strategy)
        if p.up_to_date:
            lines.append(f"{label}: already up to date, skipped")
            continue
        n = len(p.commits)
        lines.append(f"{label}: {n}{'+' if p.truncated else ''} incoming commit{'s' if n != 1 else ''} · "
                     f"{v.text[0].lower()}{v.text[1:]}")
        if label in blocked:
            reasons.append(f"{label}: {blocked[label]}")
        elif v.risky:
            reasons.append(f"{label}: conflicts expected in {', '.join(p.conflicts)} — merge it alone in "
                           "Project mode first, resolve, then merge the group")
        elif not v.can_run:
            reasons.append(f"{label}: {v.text}")
        projects.append(label)
        incoming += n
    lines += [f"{label}: no branch {preview.source}, skipped" for label in preview.missing]
    lines += [f"{label}: dry run failed: {problem}" for label, problem in preview.problems]
    reasons += [f"{label}: dry run failed" for label, _problem in preview.problems]
    if not projects and not reasons:
        reasons.append("Already up to date in every project.")
    reason = "; ".join(reasons) if reasons else None
    return GroupMergeVerdict(reason is None, tuple(lines), reason, tuple(projects), incoming)


@dataclass(frozen=True)
class GroupPickPreview:
    """Explorer step B2: the chained dry run of each project's ticked commits."""

    orders: tuple[tuple[str, tuple[str, ...]], ...]  # project → full ids, oldest first
    previews: tuple[tuple[str, CherryPickPreview], ...]
    problems: tuple[tuple[str, str], ...] = ()  # projects where the dry run failed


def group_pick_verdict(preview: GroupPickPreview, shorts: Mapping[str, str],
                       blocked: Mapping[str, str] | None = None) -> GroupMergeVerdict:
    """All or nothing (owner, 2026-12-07): the group cherry-pick runs only if every
    project with ticked commits copies them without conflicts; a conflict stopping
    halfway could not be undone cleanly in the other projects, so that project is
    copied alone first. `shorts`: full id → short id; `blocked`: projects where no
    cherry-pick can start now (branches.cherry_pick_blocked), by label. The verdict's
    `incoming` counts the commits copied, all projects together."""
    blocked = dict(blocked or {})
    orders = dict(preview.orders)
    lines, projects, copied, reasons = [], [], 0, []
    for label, p in preview.previews:
        v = cherry_verdict(p, shorts)
        n = len(orders.get(label, ()))
        lines.append(f"{label}: {n} commit{'s' if n != 1 else ''} · {v.text[0].lower()}{v.text[1:]}")
        if label in blocked:
            reasons.append(f"{label}: {blocked[label]}")
        elif v.risky:
            reasons.append(f"{label}: {v.text[0].lower()}{v.text[1:]} — cherry-pick it alone in Project mode "
                           "first, resolve, then the group")
        elif not v.can_run:
            reasons.append(f"{label}: {v.text}")
        projects.append(label)
        copied += n
    lines += [f"{label}: dry run failed: {problem}" for label, problem in preview.problems]
    reasons += [f"{label}: dry run failed" for label, _problem in preview.problems]
    if not projects and not reasons:
        reasons.append("No commit ticked.")
    reason = "; ".join(reasons) if reasons else None
    return GroupMergeVerdict(reason is None, tuple(lines), reason, tuple(projects), copied)


@dataclass(frozen=True)
class GroupComparison:
    """`source` compared with the group's branch in every project that has it."""

    source: str
    per_project: tuple[tuple[str, BranchComparison], ...]
    missing: tuple[str, ...]  # projects without the source
    problems: tuple[tuple[str, str], ...] = ()  # projects where the comparison failed
    # The projects without the source: their newest commits of the group's branch,
    # shown on the right as context, never compared (owner, 2026-12-08: the right
    # list always holds every project), and whether they have more.
    context: tuple[tuple[str, tuple[CompareCommit, ...]], ...] = ()
    context_more: bool = False

    def merged(self, side: str, labels: set[str] | None = None) -> list[tuple[str, CompareCommit]]:
        """One list of every project's commits of `side` ("source", "current" or
        "common"), newest first, each with its project, for the projects in `labels`
        (None: all)."""
        items = [(label, c) for label, comparison in self.per_project
                 if labels is None or label in labels
                 for c in getattr(comparison, f"{side}_commits" if side != "common" else "common")]
        return sorted(items, key=lambda item: item[1].when, reverse=True)

    def pairs(self, labels: set[str] | None = None) -> list[tuple[tuple[str, str], tuple[str, str]]]:
        """The "=" pairs of every project in `labels` (None: all), as (project, id)
        keys: a pair never crosses projects (M25)."""
        return [((label, a), (label, b)) for label, comparison in self.per_project
                if labels is None or label in labels for a, b in comparison.pairs]

    def context_commits(self, labels: set[str] | None = None) -> list[tuple[str, CompareCommit]]:
        """The context commits of the projects in `labels` (None: all), newest first,
        none older than the oldest commit read in the compared projects shown: the
        right list stays one span of time (M25). With no compared project shown,
        all that was read."""
        compared = [c.when for label, comparison in self.per_project if labels is None or label in labels
                    for c in (*comparison.source_commits, *comparison.current_commits, *comparison.common)]
        oldest = min(compared) if compared else None
        items = [(label, c) for label, commits in self.context if labels is None or label in labels
                 for c in commits if oldest is None or c.when >= oldest]
        return sorted(items, key=lambda item: item[1].when, reverse=True)

    @property
    def common_count(self) -> int:
        """The most shared (or context) commits read in one project (what "Show
        more" adds to)."""
        return max((*(len(comparison.common) for _label, comparison in self.per_project),
                    *(len(commits) for _label, commits in self.context)), default=0)

    @property
    def common_more(self) -> bool:
        return any(c.common_more for _l, c in self.per_project) or self.context_more

    @property
    def truncated(self) -> bool:
        return any(c.truncated for _l, c in self.per_project)
