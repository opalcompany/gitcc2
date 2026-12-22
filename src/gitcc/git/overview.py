"""The Repository page's table of branches (M35, full spec §9 "Repository page",
owner 2026-12-19). Pure: parsing, pairing, totals, filters; the counts come from
Repo.branch_overview.

One row per branch: a local branch with its remote side on the selected remote
(its upstream there, else the remote branch of the same name), or a remote branch
no local one stands for. Commits never change, so the distances are cached by
commit ids (Repo); the rows say what was known when they were read.
"""

from __future__ import annotations

import enum
from collections.abc import Iterable
from dataclasses import dataclass, replace

# git for-each-ref has no -z: newline records, %00 fields (ref names cannot hold
# either; an author or subject with a newline is impossible in %(subject), and
# %(authorname) never holds one). The subject goes last.
TIP_FORMAT = "%(refname)%00%(symref)%00%(upstream)%00%(objectname)%00%(committerdate:unix)%00%(authorname)%00%(subject)"
SECONDS_PER_DAY = 86_400


@dataclass(frozen=True)
class Tip:
    """One branch's newest commit, from for-each-ref."""

    ref: str  # full ref name: refs/heads/x, refs/remotes/origin/x
    upstream: str  # full ref name of a local branch's upstream, "" when none
    oid: str
    date: int  # committer date, Unix seconds
    author: str
    subject: str


def parse_tips(text: str) -> tuple[Tip, ...]:
    """git for-each-ref --format=TIP_FORMAT refs/heads refs/remotes/<r>. Symbolic
    refs (refs/remotes/origin/HEAD) are skipped: they are not branches."""
    result = []
    for line in text.splitlines():
        fields = line.split("\0")
        if len(fields) < 7 or fields[1]:
            continue
        ref, _symref, upstream, oid, date, author = fields[:6]
        subject = "\0".join(fields[6:])
        result.append(Tip(ref, upstream, oid, int(date) if date.isdigit() else 0, author, subject))
    return tuple(result)


def short(ref: str) -> str:
    """refs/heads/x -> x, refs/remotes/origin/x -> origin/x."""
    for prefix in ("refs/heads/", "refs/remotes/"):
        if ref.startswith(prefix):
            return ref[len(prefix):]
    return ref


@dataclass(frozen=True)
class Distance:
    """Commits one side has that the other has not."""

    ahead: int
    behind: int


@dataclass(frozen=True)
class BranchRow:
    """One row: `local` and/or `remote` (at least one). The counts are None until
    read (or when there is nothing to count against)."""

    local: Tip | None
    remote: Tip | None
    current: bool = False
    # Newest side against each of Overview.measures (the default branch first);
    # None where the measure is one of the row's own sides.
    vs: tuple[Distance | None, ...] = ()
    vs_upstream: Distance | None = None  # local against its upstream (any remote)
    merged_into: tuple[str, ...] = ()  # protected branches holding every side

    @property
    def vs_default(self) -> Distance | None:
        """Against the default branch (the first measure, when there is one)."""
        return self.vs[0] if self.vs else None

    @property
    def name(self) -> str:
        """What the row is called: the local branch's name, else "origin/x"."""
        return short(self.local.ref) if self.local else short(self.remote.ref)

    @property
    def newest(self) -> Tip:
        sides = [t for t in (self.local, self.remote) if t is not None]
        return max(sides, key=lambda t: t.date)

    @property
    def refs(self) -> tuple[str, ...]:
        return tuple(t.ref for t in (self.local, self.remote) if t is not None)

    def idle(self, now: float, idle_days: int) -> bool:
        """No commit on either side for more than `idle_days` days."""
        return now - self.newest.date > idle_days * SECONDS_PER_DAY


@dataclass(frozen=True)
class Overview:
    """What Repo.branch_overview read."""

    rows: tuple[BranchRow, ...]
    remote: str | None  # the selected remote, whose branches are listed
    default: str | None  # full ref the rows are measured against ("vs main")
    protected: tuple[str, ...]  # protected branch names that exist (merged_into, Hide merged)
    measures: tuple[str, ...] = ()  # full refs, one "vs" column each (overview.measures)

    @property
    def default_name(self) -> str | None:
        return short(self.default) if self.default else None


def pair_rows(tips: Iterable[Tip], remote: str | None, current: str | None) -> list[BranchRow]:
    """The rows: each local branch with its side on `remote` (its upstream when that
    is on `remote`, else `<remote>/<same name>` not taken already), then the remote
    branches no local one took. `current`: the current branch's name."""
    tips = list(tips)
    locals_ = [t for t in tips if t.ref.startswith("refs/heads/")]
    prefix = f"refs/remotes/{remote}/" if remote else None
    remotes = {t.ref: t for t in tips if prefix and t.ref.startswith(prefix)}
    taken: set[str] = set()
    partner: dict[str, str] = {}
    for tip in locals_:  # upstreams first: they are what git itself pairs
        if tip.upstream in remotes and tip.upstream not in taken:
            partner[tip.ref] = tip.upstream
            taken.add(tip.upstream)
    for tip in locals_:
        same = f"{prefix}{short(tip.ref)}" if prefix else None
        if tip.ref not in partner and same in remotes and same not in taken:
            partner[tip.ref] = same
            taken.add(same)
    rows = [BranchRow(tip, remotes.get(partner.get(tip.ref, "")), short(tip.ref) == current) for tip in locals_]
    rows += [BranchRow(None, tip) for ref, tip in remotes.items() if ref not in taken]
    return rows


def default_ref(tips: Iterable[Tip], remote: str | None, remote_head: str | None,
                protected: Iterable[str]) -> str | None:
    """The branch the rows are measured against: the remote's default branch
    (`remote_head`, the full ref refs/remotes/<r>/HEAD points to), else the first
    protected branch that exists, on the remote first, else local; None when none."""
    refs = {t.ref for t in tips}
    if remote_head and remote_head in refs:
        return remote_head
    for name in protected:
        for ref in ([f"refs/remotes/{remote}/{name}"] if remote else []) + [f"refs/heads/{name}"]:
            if ref in refs:
                return ref
    return None


def protected_refs(tips: Iterable[Tip], remote: str | None, protected: Iterable[str]) -> dict[str, str]:
    """Protected branch name -> the ref that stands for it in "Merged": the remote's
    (what everyone shares), else the local one; names that exist nowhere are left
    out."""
    refs = {t.ref for t in tips}
    result = {}
    for name in protected:
        for ref in ([f"refs/remotes/{remote}/{name}"] if remote else []) + [f"refs/heads/{name}"]:
            if ref in refs:
                result[name] = ref
                break
    return result


def measures(tips: Iterable[Tip], remote: str | None, default: str | None,
             protected: Iterable[str]) -> tuple[str, ...]:
    """What every row is measured against, one column each (owner, 2026-12-19: "for
    every protected branch"; 2026-12-22: the remote branches too): the default
    branch first, then the default's and each protected branch's every side that
    exists, on the remote first, then the local one (`origin/main`, `main`), never
    twice."""
    refs = {t.ref for t in tips}
    prefix = f"refs/remotes/{remote}/" if remote else None
    names = []
    if default:
        names.append(default.removeprefix(prefix) if prefix and default.startswith(prefix) else short(default))
    names += [name for name in protected if name not in names]
    result = [default] if default else []
    for name in names:
        for ref in ([f"{prefix}{name}"] if prefix else []) + [f"refs/heads/{name}"]:
            if ref in refs and ref not in result:
                result.append(ref)
    return tuple(result)


def merged_names(row: BranchRow, merged: dict[str, set[str]], stands_for: dict[str, str]) -> tuple[str, ...]:
    """The protected branches that hold every side of `row` (`merged`: protected
    name -> refs `for-each-ref --merged` listed), never the row's own branch."""
    own = set(row.refs)
    return tuple(name for name, refs in merged.items()
                 if stands_for.get(name) not in own and short(stands_for.get(name, "")) != row.name
                 and all(ref in refs for ref in row.refs))


@dataclass(frozen=True)
class Totals:
    branches: int
    local: int
    on_remote: int
    only_local: int
    only_remote: int
    merged: int  # into at least one protected branch
    idle: int


def totals(rows: Iterable[BranchRow], now: float, idle_days: int) -> Totals:
    rows = list(rows)
    return Totals(
        branches=len(rows),
        local=sum(r.local is not None for r in rows),
        on_remote=sum(r.remote is not None for r in rows),
        only_local=sum(r.local is not None and r.remote is None for r in rows),
        only_remote=sum(r.local is None for r in rows),
        merged=sum(bool(r.merged_into) for r in rows),
        idle=sum(r.idle(now, idle_days) for r in rows),
    )


def totals_line(t: Totals, remote: str | None, idle_days: int) -> str:
    """"14 branches: 6 local · 11 on origin · 3 only local · 5 merged · 4 idle > 90
    days"; parts with 0 left out (but the count of branches)."""
    parts = [(t.local, "local"), (t.on_remote, f"on {remote}" if remote else "on the remote"),
             (t.only_local, "only local"), (t.only_remote, f"only on {remote}" if remote else "only remote"),
             (t.merged, "merged"), (t.idle, f"idle > {idle_days} days")]
    words = " · ".join(f"{n} {what}" for n, what in parts if n)
    head = f"{t.branches} branch{'es' if t.branches != 1 else ''}"
    return f"{head}: {words}" if words else head


class Where(enum.Enum):
    ALL = "all"
    LOCAL_ONLY = "local-only"
    REMOTE_ONLY = "remote-only"
    BOTH = "both"


class Sort(enum.Enum):
    DATE = "date"  # newest first
    NAME = "name"


def shown_rows(rows: Iterable[BranchRow], text: str = "", where: Where = Where.ALL,
               hide_merged: bool = False, sort: Sort = Sort.DATE) -> list[BranchRow]:
    """The table's rows after the filters: name (any part, case-insensitive, of the
    row's name or its remote side's), where the branch is, merged hidden; sorted
    newest first or by name. The current branch is never hidden by "Hide merged"."""
    needle = text.strip().lower()
    result = []
    for row in rows:
        names = " ".join(short(ref) for ref in row.refs).lower()
        if needle and needle not in names:
            continue
        if where is Where.LOCAL_ONLY and not (row.local and not row.remote):
            continue
        if where is Where.REMOTE_ONLY and row.local is not None:
            continue
        if where is Where.BOTH and not (row.local and row.remote):
            continue
        if hide_merged and row.merged_into and not row.current:
            continue
        result.append(row)
    if sort is Sort.NAME:
        return sorted(result, key=lambda r: (r.name.lower(), r.name))
    return sorted(result, key=lambda r: (-r.newest.date, r.name.lower()))


def with_counts(row: BranchRow, vs: tuple[Distance | None, ...], vs_upstream: Distance | None,
                merged_into: tuple[str, ...]) -> BranchRow:
    return replace(row, vs=vs, vs_upstream=vs_upstream, merged_into=merged_into)


# -- group mode (owner, 2026-12-19: the projects in the modules' place) --------------


def branch_key(row: BranchRow, remote: str | None) -> str:
    """The branch's name without its remote: a local `develop` and a remote-only
    `origin/develop` of another project are the same branch of the group."""
    if row.local is not None:
        return short(row.local.ref)
    name = short(row.remote.ref)
    return name.removeprefix(f"{remote}/") if remote else name


@dataclass(frozen=True)
class GroupBranchRow:
    """One branch name of a linked group: the projects that have it, each with its
    own row (Repo.branch_overview of that project)."""

    name: str
    projects: tuple[tuple[str, BranchRow], ...]  # (project label, its row), by label order
    current: bool = False  # the group's branch

    def row_of(self, label: str) -> BranchRow | None:
        return next((row for project, row in self.projects if project == label), None)

    @property
    def newest(self) -> tuple[str, Tip]:
        """The newest commit of the branch in any project, with its project."""
        label, row = max(self.projects, key=lambda p: p[1].newest.date)
        return label, row.newest

    @property
    def has_local(self) -> bool:
        return any(row.local is not None for _label, row in self.projects)

    def idle(self, now: float, idle_days: int) -> bool:
        return now - self.newest[1].date > idle_days * SECONDS_PER_DAY


def group_rows(overviews: Iterable[tuple[str, Overview]], branch: str | None) -> tuple[GroupBranchRow, ...]:
    """Every branch name of any project (`overviews`: project label and its
    reading, in the group's order), each with the projects that have it."""
    by_name: dict[str, list[tuple[str, BranchRow]]] = {}
    for label, ov in overviews:
        for row in ov.rows:
            by_name.setdefault(branch_key(row, ov.remote), []).append((label, row))
    return tuple(GroupBranchRow(name, tuple(projects), name == branch) for name, projects in by_name.items())


def group_shown_rows(rows: Iterable[GroupBranchRow], text: str = "", sort: Sort = Sort.DATE,
                     projects: set[str] | None = None) -> list[GroupBranchRow]:
    """The rows after the name filter and the sidebar's project filter (`projects`:
    the labels shown, None = all): a branch none of the shown projects has is
    left out; sorted newest first or by name."""
    needle = text.strip().lower()
    result = [row for row in rows
              if (not needle or needle in row.name.lower())
              and (projects is None or any(label in projects for label, _r in row.projects))]
    if sort is Sort.NAME:
        return sorted(result, key=lambda r: (r.name.lower(), r.name))
    return sorted(result, key=lambda r: (-r.newest[1].date, r.name.lower()))


def group_totals_line(rows: Iterable[GroupBranchRow], projects: int, now: float, idle_days: int) -> str:
    """"14 branches in 5 projects: 3 in every project · 11 in some · 2 idle > 90 days"."""
    rows = list(rows)
    everywhere = sum(len(r.projects) == projects for r in rows)
    parts = [(everywhere, "in every project"), (len(rows) - everywhere, "in some"),
             (sum(r.idle(now, idle_days) for r in rows), f"idle > {idle_days} days")]
    words = " · ".join(f"{n} {what}" for n, what in parts if n)
    head = f"{len(rows)} branch{'es' if len(rows) != 1 else ''} in {projects} project{'s' if projects != 1 else ''}"
    return f"{head}: {words}" if words else head
