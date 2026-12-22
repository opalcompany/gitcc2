"""The Repository page's words (M35, full spec §9 "Repository page", owner
2026-12-19). Pure: what each cell of the table says, its tooltip and its tone;
the page (repository_page.py) only lays them out. Never color alone: every tone
comes with the numbers or the words that say the same.
"""

from __future__ import annotations

from dataclasses import dataclass

from gitcc.git.overview import SECONDS_PER_DAY, BranchRow, GroupBranchRow, Overview, Sort, Where, short
from gitcc.widgets.summaries import age_text, distance_tone, plural, sync_kind


@dataclass(frozen=True)
class Cell:
    """One cell: its text, the tooltip in words, and its tone: a sync kind
    ("ahead" / "behind" / "both", the band's pill colors) or "distance-<tone>"
    (summaries.distance_tone, the Delete branch… row colors); None = neutral."""

    text: str
    tooltip: str
    tone: str | None = None
    # The pill drawn in parts (owner, 2026-12-22: "more expressive"): (text, tone)
    # each, "↑3" in the ahead color and "↓5" in the behind one, a tone None for a
    # side that counts nothing (left plain); () = one plain pill of `text`.
    segments: tuple[tuple[str, str | None], ...] = ()


NONE = "–"
DISTANCE = "distance-"
SYNC = "sync-"


def _counts(ahead: int, behind: int, ahead_tone: str, behind_tone: str) -> tuple[tuple[str, str | None], ...]:
    """↑ and ↓ as two parts of one pill, each in its color only when it counts."""
    return ((f"↑{ahead}", ahead_tone if ahead else None), (f"↓{behind}", behind_tone if behind else None))


def measure_title(measure: str) -> str:
    """A "vs" column's title: "vs origin/main" for a remote branch, "vs main" for a
    local one (owner, 2026-12-22: both are measured against). A column title is
    text in GTK 4.14 (no chip there): the header sentence above shows them as
    chips, in the same order."""
    return f"vs {short(measure)}"


def measure_cell(row: BranchRow, index: int, measure: str) -> Cell:
    """↑ commits of the row's newer side not in `measure` (full ref, the index-th of
    Overview.measures), ↓ commits of `measure` not in it; colored as the Delete
    branch… rows (owner, 2026-12-19): orange with commits only here, light blue
    when fully merged but the other has more, green when the same commit."""
    name = short(measure)
    if measure in row.refs:
        return Cell("itself", f"This is {name}: the other branches are measured against it")
    d = row.vs[index] if index < len(row.vs) else None
    if d is None:
        return Cell(NONE, f"Not compared with {name}")
    side = short(row.newest.ref)
    if not d.ahead and not d.behind:
        return Cell("same", f"{side} is the same commit as {name}", DISTANCE + "merged",
                    (("= same", DISTANCE + "merged"),))
    words = [f"{plural(d.ahead, 'commit')} not in {name}" if d.ahead else f"fully merged into {name}",
             f"{name} has {plural(d.behind, 'commit')} that {side} has not" if d.behind else
             f"{name} has nothing new"]
    return Cell(f"↑{d.ahead} ↓{d.behind}", f"{side}: " + "; ".join(words),
                DISTANCE + distance_tone(d.ahead, d.behind),
                _counts(d.ahead, d.behind, DISTANCE + "ahead", DISTANCE + "behind"))


def upstream_cell(row: BranchRow) -> Cell:
    """The local branch against its upstream (on any remote): ↑ to push, ↓ to pull."""
    if row.local is None:
        return Cell(NONE, "Only on the remote: no local branch here")
    if not row.local.upstream:
        return Cell("no upstream", "Not tied to a remote branch: its first push from gitcc ties it")
    upstream = short(row.local.upstream)
    d = row.vs_upstream
    if d is None:
        return Cell("gone", f"Its upstream {upstream} is not here: deleted on the remote, or not fetched yet")
    if not d.ahead and not d.behind:
        return Cell("in step", f"In step with {upstream}", segments=(("= in step", DISTANCE + "merged"),))
    parts = [f"{plural(d.ahead, 'commit')} to push" if d.ahead else "",
             f"{plural(d.behind, 'commit')} to pull" if d.behind else ""]
    return Cell(f"↑{d.ahead} ↓{d.behind}", f"{', '.join(p for p in parts if p)}, compared with {upstream}",
                sync_kind(d.ahead, d.behind), _counts(d.ahead, d.behind, SYNC + "ahead", SYNC + "behind"))


def age_of(row: BranchRow, now: float) -> str:
    """How old the row's newest commit is: "2 h ago"."""
    return age_text(now - row.newest.date)


def idle_text(row: BranchRow, now: float, idle_days: int) -> str | None:
    """The "idle" mark's tooltip, None when the row is not idle (glossary: a branch
    without commits for longer than repositories.idle_days)."""
    if not row.idle(now, idle_days):
        return None
    days = int((now - row.newest.date) // SECONDS_PER_DAY)
    return f"Idle: no commit for {plural(days, 'day')} (more than {idle_days})"


def also_on(row: BranchRow) -> str | None:
    """The tooltip of the cloud mark after a local branch that is on the remote
    too: "Also on origin as origin/develop"."""
    if row.local is None or row.remote is None:
        return None
    remote = short(row.remote.ref)
    upstream = " (its upstream)" if row.local.upstream == row.remote.ref else ""
    return f"Also on the remote as {remote}{upstream}"


def tip_source(row: BranchRow) -> str | None:
    """The branch whose newest commit "Open last commit…" opens in the commit window
    (M38, owner 2026-12-22; was Explore…): the local side, else the remote one."""
    if row.local is not None:
        return short(row.local.ref)
    if row.remote is not None:
        return short(row.remote.ref)
    return None


def deletable(row: BranchRow) -> str | None:
    """The local branch the row's menu offers to delete (Delete branch…, its own
    rules and dialog); never the current one, never a remote-only row."""
    return short(row.local.ref) if row.local is not None and not row.current else None


def deletable_names(rows, protected, group: bool = False) -> tuple[str, ...]:
    """The page's "Delete a branch… ▾" (owner, 2026-12-22: deleting moved here from
    the Branches page): every local branch that can go, by name, from every row
    (never only those the filters show); never the current branch (the group's in
    group mode), never a protected one. Delete branch… still asks with its own
    rules."""
    names = {group_deletable(row) if group else deletable(row) for row in rows}
    return tuple(sorted(n for n in names if n is not None and n not in set(protected)))


def where_choices(remote: str | None) -> tuple[tuple[Where, str], ...]:
    """The "where" dropdown, in its order."""
    on = remote or "the remote"
    return ((Where.ALL, "All branches"), (Where.LOCAL_ONLY, "Only local"),
            (Where.REMOTE_ONLY, f"Only on {on}"), (Where.BOTH, f"Local and on {on}"))


SORT_CHOICES = ((Sort.DATE, "Newest first"), (Sort.NAME, "By name"))


def header(ov: Overview) -> tuple[tuple[str, str], ...]:
    """The header sentence: ("words", text), ("remote", name) for the remote's chip,
    ("remote-branch" / "local-branch", name) for a chip of each branch measured
    against (Overview.measures: the default one, then the protected ones)."""
    parts: list[tuple[str, str]] = []
    if ov.remote:
        parts += [("words", "Every branch here and on"), ("remote", ov.remote)]
        if not ov.measures:
            parts.append(("words", "(no default or protected branch to measure against)"))
    else:
        parts.append(("words", "Every local branch (no remote)"))
    if ov.measures:
        parts.append(("words", "measured against"))
        for measure in ov.measures:
            kind = "remote-branch" if measure.startswith("refs/remotes/") else "local-branch"
            parts.append((kind, short(measure)))
    return tuple(parts)


def module_cell(row: BranchRow, module: str, found: dict[str, frozenset[str]] | None) -> Cell:
    """Is `module` in the row's branch (its newer side)? ✓ or – (owner, 2026-12-19:
    yes / no for now; how its version differs, later); "…" while being read."""
    side = short(row.newest.ref)
    if found is None or row.newest.oid not in found:
        return Cell("…", f"Looking for {module} in {side}…")
    if module in found[row.newest.oid]:
        return Cell("✓", f"{module} is in {side}")
    return Cell(NONE, f"{module} is not in {side}")


def modules_line(columns: tuple[str, ...] | None, depth: int, markers: tuple[str, ...]) -> str:
    """Under the filters: which modules were found and how."""
    files = f"a project file ({', '.join(markers[:4])}, …)"
    if columns is None:
        return f"Looking for modules: the root and the folders up to {depth} levels deep holding {files}"
    if not columns:
        return (f"No module found in any branch: neither the root nor a folder up to {depth} levels deep "
                f"holds {files}")
    return (f"{plural(len(columns), 'module')} found in the branches: the root and the folders up to "
            f"{depth} levels deep holding {files}")


# -- group mode (owner, 2026-12-19: the projects in the modules' place) --------------


def group_header(projects: int, branch: str | None) -> tuple[tuple[str, str], ...]:
    """The header sentence in group mode (kinds as in header(), plus the group's
    branch as "current-branch")."""
    parts = [("words", f"Every branch of the group's {plural(projects, 'project')}")]
    if branch:
        parts += [("words", "· the group is on"), ("current-branch", branch)]
    return tuple(parts)


def where_text(row: BranchRow) -> str:
    """Where a project's branch is: "local and on origin/develop", "only local",
    "only on origin/develop"."""
    if row.local is not None and row.remote is not None:
        return f"local and on {short(row.remote.ref)}"
    return "only local" if row.remote is None else f"only on {short(row.remote.ref)}"


def presence_cell(row: GroupBranchRow, labels: tuple[str, ...]) -> Cell:
    """In how many of the projects shown the branch is: "all 5" or "2 of 5", the
    missing ones named in the tooltip."""
    have = [label for label in labels if row.row_of(label) is not None]
    missing = [label for label in labels if row.row_of(label) is None]
    if not missing:
        return Cell(f"all {len(labels)}", f"{row.name} is in every project shown")
    return Cell(f"{len(have)} of {len(labels)}",
                f"{row.name} is in {', '.join(have) or 'none of them'}; not in {', '.join(missing)}")


def project_cell(row: GroupBranchRow, label: str) -> Cell:
    """✓ when the project has the branch (where, and how far from its default
    branch, in the tooltip), – when not."""
    own = row.row_of(label)
    if own is None:
        return Cell(NONE, f"{label} has no {row.name}")
    words = [f"{label}: {row.name} {where_text(own)}"]
    d = own.vs_default
    if d is not None:
        words.append(f"↑{d.ahead} ↓{d.behind} against its default branch")
    return Cell("✓", "; ".join(words))


def group_deletable(row: GroupBranchRow) -> str | None:
    """Delete <branch>… in group mode (the group's own Delete branch…, every
    project): a local branch somewhere, never the group's branch."""
    return row.name if row.has_local and not row.current else None


def showing_text(shown: int, total: int) -> str:
    """"Showing 5 of 14" while a filter hides rows, else ""."""
    return f"Showing {shown} of {total}" if shown != total else ""


def row_label(row: BranchRow, measures: tuple[str, ...], now: float, idle_days: int) -> str:
    """The row in words, for the screen reader."""
    parts = [row.name + (" (current branch)" if row.current else ""),
             also_on(row) or ("only on the remote" if row.local is None else "only local"),
             f"last commit {age_of(row, now)} by {row.newest.author}: {row.newest.subject}",
             *(measure_cell(row, i, m).tooltip for i, m in enumerate(measures)), upstream_cell(row).tooltip]
    idle = idle_text(row, now, idle_days)
    return ". ".join(parts + ([idle] if idle else []))
