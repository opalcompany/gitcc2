"""Texts of the page headers, empty states and the dry-run card (milestone 22, plan
step 3: "totals first", "empty states with a next step"). Pure: no GTK, so the
choices are unit-tested; the pages only show them.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from gitcc.git.models import FileChange, Operation, RemoteInfo, RepoState
from gitcc.git.push_plan import plan_push
from gitcc.git.runner import redact
from gitcc.git.urls import AMBIGUOUS, CREDENTIALS_ADVICE, blocked_message, blocked_protocol, has_credentials
from gitcc.widgets.branch_css import distance_css_class

# Status letter -> word, in the order the totals line lists them.
_STATUS_WORDS = (
    ("U", "conflicted"),
    ("M", "modified"),
    ("A", "added"),
    ("D", "deleted"),
    ("R", "renamed"),
    ("T", "type changed"),
    ("C", "copied"),
    ("?", "untracked"),
    ("H", "only in the commits"),
)


def plural(n: int, word: str, words: str | None = None) -> str:
    return f"{n} {word if n == 1 else (words or word + 's')}"


def age_text(seconds: float) -> str:
    """"just now", "5 min ago", "2 h ago", "1 day ago", "3 days ago": one wording
    everywhere (owner, 2026-12-07)."""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    if seconds < 86400:
        return f"{seconds // 3600} h ago"
    return plural(seconds // 86400, "day") + " ago"


def relative_time(timestamp: float, now: float | None = None) -> str:
    """How long ago `timestamp` (seconds since the epoch) was."""
    return age_text((now if now is not None else time.time()) - timestamp)


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def time_gap(newer: float, older: float, now: float) -> str | None:
    """The separator between two neighbors of a commit list by time (M25): None on
    the same calendar day (local time), else "1 day earlier · 6 Dec", "3 weeks
    earlier · 2 Nov" from 14 days, "4 months earlier · 3 Aug" from 60 days, "2 years
    earlier · 9 Mar 2023" from 730 days; the year only when it is not this year.
    Month names fixed in English like the rest of the interface."""
    newer_day, older_day = date.fromtimestamp(newer), date.fromtimestamp(older)
    days = (newer_day - older_day).days
    if days <= 0:
        return None
    if days < 14:
        span = plural(days, "day")
    elif days < 60:
        span = plural(days // 7, "week")
    elif days < 730:
        span = plural(days // 30, "month")
    else:
        span = plural(days // 365, "year")
    shown = f"{older_day.day} {_MONTHS[older_day.month - 1]}"
    if older_day.year != date.fromtimestamp(now).year:
        shown += f" {older_day.year}"
    return f"{span} earlier · {shown}"


def status_totals(changes: Iterable[FileChange]) -> str:
    """"3 modified · 1 added · 2 untracked" (M1, F28); "" without changes. Conflicts
    come first: they block the commit."""
    counts = Counter(c.letter for c in changes)
    known = {letter for letter, _ in _STATUS_WORDS}
    parts = [f"{counts[letter]} {word}" for letter, word in _STATUS_WORDS if counts[letter]]
    other = sum(n for letter, n in counts.items() if letter not in known)
    if other:
        parts.append(f"{other} other")
    return " · ".join(parts)


_SCOPE_LABELS = {
    "local": "repo config",
    "worktree": "worktree config",
    "global": "global",
    "system": "system",
    "command": "command line",
}


def identity_scope(name, email) -> str:
    """Where the identity comes from, in words: "repo config", "global",
    "repo config/global" when the two differ (ConfigValue's scope). The band's
    identity and the commit summary (2026-12-15)."""
    scope = name.scope if name.scope == email.scope else f"{name.scope}/{email.scope}"
    return "/".join(_SCOPE_LABELS.get(part, part) for part in scope.split("/"))


def join_names(names: Sequence[str]) -> str:
    """"a", "a and b", "a, b and c"."""
    if len(names) < 2:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


def link_note(left: str | None, left_was_linked: bool, unlinked: Sequence[str]) -> str:
    """What a membership change did to linked groups (owner, 2026-12-08: the toasts
    never said it): the linked group left stays linked, or not with fewer than two
    projects; a linked group joined is no longer linked until linked again (the new
    project was never aligned). "" when no linked group is involved."""
    parts = []
    if left is not None and left_was_linked:
        parts.append(f"{left} is no longer linked: fewer than two projects are left" if left in unlinked
                     else f"{left} stays linked")
    others = [name for name in unlinked if name != left]
    if others:
        verb = "is" if len(others) == 1 else "are"
        parts.append(f"{join_names(others)} {verb} no longer linked: Link… aligns the new project first")
    return "".join(f"; {part}" for part in parts)


def moved_text(name: str, joined: str | None, left: str | None, left_was_linked: bool,
               unlinked: Sequence[str]) -> str:
    """The toast after Move to group / Remove from group."""
    if joined is not None:
        text = f"Moved {name} to {joined}"
    else:
        text = f"{name} is no longer in {left}" if left else f"{name} is no longer in a group"
    return text + link_note(left, left_was_linked, unlinked)


def next_shown(shown: set[str] | None, label: str, labels: Sequence[str], add: bool) -> set[str] | None:
    """The project filter after a click on a project's row in the sidebar (owner,
    2026-12-08 for the band's pills, M28 for the rows). None = every project. A
    click shows only that project (with 20 a click beats 19), a click on the only one shown shows all again; `add`
    (Ctrl+click) adds or removes it. Never nothing: removing the last shows all."""
    if not add:
        return None if shown == {label} else {label}
    chosen = set(labels) if shown is None else set(shown)
    chosen ^= {label}
    return None if not chosen or chosen >= set(labels) else chosen


def project_filter_text(shown: set[str] | None, labels: Sequence[str]) -> str:
    """"Showing 3 of 20 projects" while the filter narrows the pages; "" without."""
    if shown is None:
        return ""
    return f"Showing {len(shown & set(labels))} of {plural(len(labels), 'project')}"


def context_note(source: str, missing: Sequence[str], total: int) -> str:
    """Above the group Branches lists (owner, 2026-12-08): the projects without the
    left branch, shown on the right as context. "" when every project has it."""
    if not missing:
        return ""
    n = len(missing)
    return (f"{source} is not in {n} of {plural(total, 'project')} ({join_names(list(missing))}): "
            f"{'its' if n == 1 else 'their'} newest commits are on the right as context, on a neutral "
            "background without a colored tab; nothing there is compared, merged or picked.")


PUSH_NOT_FILTERED ="The project filter does not apply here: a push sends every project's commits."


def group_ignore_text(line: str, where: str, result) -> str:
    """After Ignore… in every project (`git.ignore.GroupIgnore`): where the line was
    added, where it was already, where writing failed."""
    parts = []
    if result.written:
        parts.append(f"Added {line} to {where} in {plural(len(result.written), 'project')}")
    if result.already:
        if result.written or result.failed:
            parts.append(f"{plural(len(result.already), 'project')} had it already")
        else:
            parts.append(f"Every project's {where} had {line} already")
    if result.failed:
        parts.append(f"not written in {join_names([label for label, _reason in result.failed])}")
    return "; ".join(parts)


def added_text(name: str, group: str | None, unlinked: Sequence[str]) -> str:
    """The toast after Add repository… (the linked group joined, if any, named in
    `unlinked`; the group left is told by link_note)."""
    if group is None:
        return f"Added {name}"
    text = f"Added {name} to {group}"
    if group in unlinked:
        text += f"; {group} is no longer linked: Link… aligns the new project first"
    return text


# -- group mode (full spec §9, mockup M16) ----------------------------------------------


def staged_projects(by_project: Mapping[str, Sequence[FileChange]]) -> list[str]:
    """The projects a group commit would commit in (those with staged files)."""
    return [label for label, changes in by_project.items() if any(c.has_staged for c in changes)]


def group_commit_line(staged_in: Sequence[str], trailer: str) -> str:
    """Where a group commit goes, said before it happens ("" with nothing staged)."""
    if not staged_in:
        return ""
    if len(staged_in) == 1:
        return f"Commits in {staged_in[0]} only, ending with a line {trailer}: <id>"
    return f"Commits in {join_names(staged_in)}, each ending with the same line {trailer}: <id>"


def group_commit_button(files: int, projects: int) -> str:
    return f"Commit {plural(files, 'file')} in {plural(projects, 'project')}"


def freshness(last_fetch: float | None, warning_hours: float, now: float) -> tuple[str, bool]:
    """The Branches page's freshness row (M18): its text, and whether it is a warning
    (never fetched, or older than `fetch.warning_hours`). No automatic fetch: the row
    and its Fetch button keep the branches easy to update (owner, 2026-12-03)."""
    if last_fetch is None:
        return "Never fetched: the remote branches here may be missing or old", True
    seconds = max(0, now - last_fetch)
    return f"Remote branches as of the last fetch, {age_text(seconds)}", seconds > warning_hours * 3600


@dataclass(frozen=True)
class GroupRemote:
    """The remote box in group mode: one line, the URLs for the popover, a warning."""
    line: str  # "10 projects" / "10 projects · 1 without origin"
    urls: tuple[str, ...]  # "app  git@host:acme/app.git", push URLs too; redacted
    warning: str | None = None  # names the projects
    advice: str | None = None


def group_remote_summary(projects: Sequence[tuple[str, RemoteInfo | None]], remote: str | None) -> GroupRemote:
    """The group's remote on one line, whatever the number of projects (owner,
    2026-12-03); every URL redacted (CLAUDE.md §3); a blocked protocol or credentials in
    any URL is a warning that names the projects."""
    urls, missing, blocked, secrets = [], [], [], []
    for label, info in projects:
        if info is None:
            missing.append(label)
            urls.append(f"{label}  (no {remote or 'remote'})")
            continue
        every = [u for u in (info.fetch_url, *info.push_urls) if u]
        if any(blocked_protocol(u) for u in every):
            blocked.append(label)
        elif any(has_credentials(u) for u in every):
            secrets.append(label)
        urls.append(f"{label}  {redact(info.fetch_url) if info.fetch_url else '(no URL)'}")
        urls += [f"{label}  push: {redact(u)}" for u in info.push_urls if u != info.fetch_url]
    line = plural(len(projects), "project")
    if missing:
        line += f" · {len(missing)} without {remote or 'a common remote'}"
    warning = advice = None
    if blocked:
        protocol = next(p for label, info in projects if label in blocked
                        for p in map(blocked_protocol, (info.fetch_url, *info.push_urls)) if p)
        warning = (f"Misleading URL in {join_names(blocked)}" if protocol == AMBIGUOUS
                   else f"Protocol not allowed in {join_names(blocked)}")
        advice = blocked_message(protocol)
    elif secrets:
        warning = f"Credentials in the URL of {join_names(secrets)}"
        advice = CREDENTIALS_ADVICE
    return GroupRemote(line, tuple(urls), warning, advice)


@dataclass(frozen=True)
class ProjectSync:
    """One project's counts in group mode (M15; on its sidebar row since M28):
    "api-server ↑1 ↓0"."""
    label: str
    text: str
    warning: bool = False
    tooltip: str = ""
    ahead: int = 0  # commits to push: the pill's color (owner, 2026-12-08)
    behind: int = 0  # commits to pull

    @property
    def sync(self) -> str | None:
        """"ahead", "behind", "both" or None: the pill's color (branch_css.SYNC)."""
        if self.warning:
            return None  # the warning's color wins
        return sync_kind(self.ahead, self.behind)


def sync_kind(ahead: int | None, behind: int | None) -> str | None:
    """A sync pill's color (owner, 2026-12-08; branch_css.sync_css_class): "ahead"
    with commits to push, "behind" with commits to pull, "both", None in step. The
    group's project rows and the band's pill (2026-12-15)."""
    if ahead and behind:
        return "both"
    return "ahead" if ahead else "behind" if behind else None


def group_sync(members: Sequence[tuple[str, RepoState | None]], branch: str, remote: str | None) -> list[ProjectSync]:
    """Counts per project against `<remote>/<branch>` (never summed, M15); a project
    off the group's branch or without the remote is a warning, with its words."""
    result = []
    for label, state in members:
        target = f"{remote}/{branch}" if remote else None
        if state is None:
            result.append(ProjectSync(label, "not read yet"))
        elif state.head.head != branch:
            where = state.head.head or "a detached HEAD"
            result.append(ProjectSync(label, f"on {where}", True,
                                      f"{label} is on {where}, not on {branch}: align the group."))
        elif remote is None or state.remote(remote) is None:
            result.append(ProjectSync(label, f"no {remote or 'common remote'}", True,
                                      f"{label} has no remote called {remote}." if remote
                                      else "The projects have no remote name in common."))
        elif target not in {b.name for b in state.remote_branches}:
            result.append(ProjectSync(label, f"not on {remote} yet",
                                      tooltip=f"{target} does not exist yet: a push creates it."))
        elif state.compare_ref == target and state.compare_ahead is not None:
            result.append(ProjectSync(label, f"↑{state.compare_ahead} ↓{state.compare_behind or 0}",
                                      tooltip=f"Commits ahead of (↑) and behind (↓) {target}",
                                      ahead=state.compare_ahead, behind=state.compare_behind or 0))
        else:
            result.append(ProjectSync(label, "–", tooltip=f"Not compared with {target} yet: refresh."))
    return result


@dataclass(frozen=True)
class ProjectRow:
    """A project's row in the sidebar in group mode (M28): what the band's pill said
    (live counts against `<remote>/<group branch>`, sync tint, ⚠) and whether the
    project filter shows it (the row is then selected)."""
    sync: ProjectSync
    shown: bool


def project_rows(members: Sequence[tuple[str, str, RepoState | None]], branch: str, remote: str | None,
                 shown: set[str] | None) -> dict[str, ProjectRow]:
    """path -> ProjectRow for each project (`members`: label, path, state). `shown`:
    the labels the filter shows, None = every project."""
    syncs = group_sync([(label, state) for label, _path, state in members], branch, remote)
    return {path: ProjectRow(sync, shown is None or label in shown)
            for (label, path, _state), sync in zip(members, syncs, strict=True)}


@dataclass(frozen=True)
class GroupSyncTotals:
    """The Push and Pull badges in group mode (owner, 2026-12-08: the badge followed
    the open project only): commits ahead and behind `<remote>/<branch>` added over
    the projects (the sidebar's rows keep them per project), where, and the
    projects whose branch is not on the remote yet (a push creates it)."""
    ahead: int = 0
    behind: int = 0
    ahead_in: tuple[str, ...] = ()
    behind_in: tuple[str, ...] = ()
    not_there: tuple[str, ...] = ()

    @property
    def push_badge(self) -> str:
        return str(self.ahead) if self.ahead else ("new" if self.not_there else "")

    @property
    def push_words(self) -> str:
        parts = []
        if self.ahead:
            parts.append(f"{plural(self.ahead, 'commit')} to push in {join_names(list(self.ahead_in))}")
        if self.not_there:
            parts.append(f"{join_names(list(self.not_there))}: the branch is not on the remote yet")
        return "; ".join(parts)

    @property
    def pull_words(self) -> str:
        return f"{plural(self.behind, 'commit')} to pull in {join_names(list(self.behind_in))}" if self.behind else ""


def group_sync_totals(members: Sequence[tuple[str, RepoState | None]], branch: str,
                      remote: str | None) -> GroupSyncTotals:
    """Totals over the projects that are on the group's branch and have the remote,
    with the same rules as the pills (group_sync)."""
    if remote is None:
        return GroupSyncTotals()
    target = f"{remote}/{branch}"
    ahead = behind = 0
    ahead_in, behind_in, not_there = [], [], []
    for label, state in members:
        if state is None or state.head.head != branch or state.remote(remote) is None:
            continue
        if target not in {b.name for b in state.remote_branches}:
            not_there.append(label)
        elif state.compare_ref == target and state.compare_ahead is not None:
            if state.compare_ahead:
                ahead += state.compare_ahead
                ahead_in.append(label)
            if state.compare_behind:
                behind += state.compare_behind
                behind_in.append(label)
    return GroupSyncTotals(ahead, behind, tuple(ahead_in), tuple(behind_in), tuple(not_there))


@dataclass(frozen=True)
class NextStep:
    """An empty state: what it means, and the one action that helps (or none)."""
    title: str
    description: str
    button: str | None = None
    action: str | None = None  # window action of the button, e.g. "win.show-push"


def commit_empty_state(state: RepoState | None, now: float | None = None) -> NextStep:
    """The Commit page's tree without changes (M4, F8; owner, 2026-12-09: the page
    seen first says the next step): commits to push → the Push page (also when there
    are commits to pull: the Push page says so, with Pull); only commits to pull →
    Pull; no remote → Add remote…; in step with the remote branch → when it was
    fetched, with Fetch. Nothing but words while an operation is in progress, on a
    detached HEAD or without commits. (Changes hidden by the filters have their own
    state on the page: "No file matches the filter", with Clear filter.)"""
    done = "Everything is committed"
    if state is None:
        return NextStep(done, "The files match the last commit.")
    if state.head.unborn:
        return NextStep("No files yet", "Add files to the repository's folder: they show up here, "
                                        "ready for the first commit.")
    if state.operation is Operation.MERGE:  # owner, 2026-12-21: never "Everything is committed"
        return NextStep("Merge in progress", "No conflicts are left. Check the message below and press "
                                             "Commit merge to complete it.")
    if state.operation is not Operation.NONE or state.head.detached:
        return NextStep(done, "The files match the last commit.")
    ahead, behind, ref = state.compare_ahead, state.compare_behind, state.compare_ref
    if ahead:
        also = f" {ref} has {plural(behind, 'commit')} to pull too." if behind and ref else ""
        return NextStep(done, f"{plural(ahead, 'commit is', 'commits are')} not pushed yet.{also}",
                        "Review and push", "win.show-push")
    if not state.remotes:
        return NextStep(done, "The repository has no remote yet: add one to push your commits.",
                        "Add remote…", "win.add-remote")
    if ref is None:  # the branch is not on the selected remote yet: a push creates it
        remote = state.selected_remote or "the remote"
        return NextStep(done, f"{state.head.head} is not on {remote} yet.", "Review and push", "win.show-push")
    if behind:
        return NextStep(done, f"{ref} has {plural(behind, 'commit')} you do not have yet.", "Pull", "win.pull")
    fetched = (f"fetched {relative_time(state.last_fetch, now)}" if state.last_fetch is not None
               else "never fetched")
    return NextStep(done, f"In step with {ref} ({fetched}).", "Fetch", "win.fetch")


def push_blocked_step(blocked: str, urls: tuple[str, ...]) -> NextStep:
    """The Push page when nothing can be pushed (M5, F2): said once, in the status
    page, with the button that solves it when there is one."""
    protocols = {blocked_protocol(u) for u in urls} - {None}
    if "https" in protocols:
        return NextStep("Push not possible", blocked, "Turn on https…", "win.https")
    if blocked.startswith("No commits yet"):
        return NextStep("No commits yet", blocked, "Go to Workspace", "win.show-commit")
    if blocked.startswith("No remote"):
        return NextStep("No remote", blocked, "Add remote…", "win.add-remote")
    return NextStep("Push not possible", blocked)


MAX_NAMED = 3  # conflicted files named in a dry-run summary


def _named(paths: tuple[str, ...]) -> str:
    more = f" and {len(paths) - MAX_NAMED} more" if len(paths) > MAX_NAMED else ""
    return ", ".join(paths[:MAX_NAMED]) + more


def merge_summary(commits: int, truncated: bool, files: int, conflicts: tuple[str, ...]) -> list[str]:
    """Lines of the Merge dry-run card (M6): what comes in, and where it conflicts."""
    count = f"more than {commits}" if truncated else str(commits)
    lines = [f"{count} incoming commit{'s' if commits != 1 or truncated else ''} · {plural(files, 'file')}"]
    if conflicts:
        lines.append(f"⚠ {_named(conflicts)}")
    return lines


def branches_message(state: RepoState | None, has_sources: bool) -> NextStep | None:
    """Why the Branches page cannot compare, with the step that helps (M6, F8), or
    None when it can. Merge and cherry-pick in progress have their own view."""
    if state is None:
        return NextStep("No repository open", "")
    if state.head.unborn:
        return NextStep("No commits yet", "Commit first; then branches can be compared.",
                        "Go to Workspace", "win.show-commit")
    if state.head.detached:
        return NextStep("Not on a branch",
                        "Switch to a branch in the branch bar to compare it with others.")
    if state.operation in (Operation.REBASE, Operation.REVERT, Operation.BISECT):
        return NextStep(f"A {state.operation.value} is in progress",
                        "Finish or abort it in the terminal first.")
    if not has_sources:
        if not state.remotes:
            return NextStep("Nothing to compare",
                            "There is no other branch yet. Create one to work on a change apart.",
                            "New branch…", "win.new-branch")
        return NextStep("Nothing to compare",
                        "There is no other branch, local or remote. Fetch to see the remote's branches.",
                        "Fetch", "win.fetch")
    return None


def group_pull_done(target: str, outcomes) -> str:
    """The toast after a group pull: what each project got, and where the remote
    branch does not exist (audit M10: never "up to date in every project" then).
    `outcomes`: (project, commits, "fast-forward" / "up to date" / "missing")."""
    brought = [(label, n) for label, n, kind in outcomes if kind == "fast-forward"]
    missing = [label for label, _n, kind in outcomes if kind == "missing"]
    if brought:
        text = f"Pulled {target}: " + ", ".join(f"{label} {plural(n, 'commit')}" for label, n in brought)
    elif missing:
        text = f"Nothing new from {target}"
    else:
        return f"Already up to date with {target} in every project"
    if missing:
        text += f" (no {target} in {join_names(missing)})"
    return text


TOAST_MAX_CHARS = 140  # longer refusals are cut in a toast: a dialog instead


def refusal_dialog(text: str) -> tuple[str, str, list[str]] | None:
    """A refusal the user must read whole (milestone 24 audit, M10): (heading, body,
    items) for a dialog when it names several projects ("Nothing was pulled: a: …;
    b: …") or is long; None when a toast is enough."""
    head, sep, rest = text.partition(": ")
    items = [p.strip().rstrip(".") for p in rest.split("; ")] if sep else []
    if len(items) >= 2:
        return (head if len(head) <= 80 else "Not possible"), "", items
    if len(text) > TOAST_MAX_CHARS:
        return "Not possible", text, []
    return None


def protected_distance(items: Iterable[tuple[str, int, int]]) -> list[tuple[str, str]]:
    """Rows of the Delete branch dialog (owner, 2026-12-04): how far the branch is
    from each protected branch, local and remote: ("develop", "↑2 only here · ↓5
    only there"), the arrows with the words that say which way they count (audit,
    usability); "fully merged" when it has nothing the other lacks."""
    return [(name, f"↑{ahead} only here · ↓{behind} only there" + (" · fully merged" if not ahead else ""))
            for name, ahead, behind in items]


def distance_tone(ahead: int, behind: int) -> str:
    """The color of a Delete branch… row comparing the branch with another (owner,
    2026-12-09): "ahead" with commits only here (also when behind too: that is the
    case to look at), "merged" when both are the same commit, "behind" when it is
    merged but the other has more ([colors.distance], branch_css.distance_css_class)."""
    if ahead:
        return "ahead"
    return "behind" if behind else "merged"


def distance_rows(protected: Sequence[tuple[str, int, int]], note: str = "") -> list[tuple[str, str, str]]:
    """The rows of protected_distance with their color (dialogs.item_list): "name"
    and its words, or "name: words" with `note` on the right (group mode)."""
    rows = []
    for (name, ahead, behind), (_name, words) in zip(protected, protected_distance(protected)):
        css = distance_css_class(distance_tone(ahead, behind))
        rows.append((f"{name}: {words}", note, css) if note else (name, words, css))
    return rows


def upstream_row(plan) -> tuple[str, str, str]:
    """A project's remote branch row in the group Delete branch dialog, colored as
    distance_tone (in sync = merged)."""
    sync = "in sync" if plan.in_sync else f"not in sync (↑{plan.upstream_ahead} ↓{plan.upstream_behind})"
    tone = "merged" if plan.in_sync else distance_tone(plan.upstream_ahead, plan.upstream_behind)
    return f"{plan.upstream}: {sync}", "remote branch", distance_css_class(tone)


def delete_project_summary(plan, new_urls: int, offered: bool) -> tuple[str, bool]:
    """The one line of a project's row in the group Delete branch dialog, folded
    (owner, 2026-12-09: with many protected branches the lists were hard to read),
    and whether the row needs attention: commits lost, or a push URL not seen
    before (the remote deletion goes there). `plan`: its DeletePlan; `new_urls`: how
    many of its push URLs are new; `offered`: the remote deletion is offered."""
    parts = []
    if plan.upstream_oid is not None:
        parts.append(f"{plan.upstream} in sync" if plan.in_sync
                     else f"{plan.upstream} not in sync (↑{plan.upstream_ahead} ↓{plan.upstream_behind})")
    else:
        parts.append("no remote branch")
    parts.append(f"{plural(len(plan.unique), 'commit')} only here, lost" if plan.unique else "nothing lost")
    if plan.protected:
        merged = sum(1 for _name, ahead, _behind in plan.protected if not ahead)
        parts.append(f"merged into {merged} of {plural(len(plan.protected), 'protected branch', 'protected branches')}")
    if offered and plan.push_urls:
        parts.append(plural(len(plan.push_urls), "push URL") + (f" ({new_urls} new)" if new_urls else ""))
    return " · ".join(parts), bool(plan.unique) or (offered and new_urls > 0)


def group_undone(exc) -> tuple[str, str, list[tuple[str, str]]]:
    """Heading, body and per-project items of the dialog after a group action that
    failed in one project and was undone in the others (GroupUndoneError: `action`,
    `project`, `reason`, `undone`, `not_back`, `lost`); the main window and the
    explorer show it the same way."""
    if exc.not_back:
        heading = f"The {exc.action} failed in {exc.project}: not everything could be undone"
        tail = "Check the projects listed below."
    elif exc.lost:  # audit M9: back to their commits, but listed changes are gone
        heading = f"The {exc.action} failed in {exc.project}"
        tail = ("Every project went back to its commit; the uncommitted changes listed before are lost in "
                f"{join_names(exc.lost)}.")
    else:
        heading = f"Nothing was changed: the {exc.action} failed in {exc.project}"
        tail = "Every project went back to where it was."
    items = [(label, "went back") for label in exc.undone] + [(line, "check it") for line in exc.not_back]
    return heading, f"{exc.reason.rstrip('.')}. {tail}", items


def protected_note(branch: str) -> str:
    """The warning line of a merge or cherry-pick into a protected branch."""
    return f"{branch} is a protected branch (safety.protected_branches)."


def reflog_note(group: bool = False) -> str:
    """The line under commits that a delete or overwrite takes off a branch: they are
    not gone at once (one wording everywhere, refactoring R1d step 3)."""
    where = "each project's reflog" if group else "Git's reflog"
    return f"Removed commits can still be found for a while in {where} (git reflog), from a terminal."


def sync_sentence(branch: str, upstream: str, ahead: int, behind: int, fetched: str) -> str:
    """"feature and origin/feature are in sync" or "… is not in sync with … (↑2 ↓0)",
    always "as of the last fetch": the remote branch here is what the last fetch saw."""
    if not ahead and not behind:
        return f"{branch} and {upstream} are in sync (as of the last fetch, {fetched})."
    return f"{branch} is not in sync with {upstream}: ↑{ahead} ↓{behind} (as of the last fetch, {fetched})."


def merge_done(current: str, source: str, brought: int, merge_commit: bool,
               ahead: int | None, compare_ref: str | None) -> str:
    """The toast after a merge (owner, 2026-12-04): what the branch got, and what is
    left to push. "develop now has 3 commits from origin/main and 1 merge commit. To
    push to origin/develop: the merge commit and 1 of your own." Your own commits
    are told apart only when the source is the remote branch itself (its commits are
    there already); otherwise the total to push."""
    if not brought and not merge_commit:
        return f"{current} was already up to date with {source}"
    text = f"{current} now has {plural(brought, 'commit')} from {source}"
    text += " and 1 merge commit." if merge_commit else " (fast-forward)."
    if compare_ref is None or ahead is None:
        return text
    if not ahead:
        return f"{text} Nothing to push: {compare_ref} has them all."
    if source == compare_ref:
        own = ahead - (1 if merge_commit else 0)
        items = (["the merge commit"] if merge_commit else []) + ([f"{own} of your own"] if own > 0 else [])
        return f"{text} To push to {compare_ref}: {join_names(items)}."
    return f"{text} {plural(ahead, 'commit')} to push to {compare_ref}."


def merged_into(target: str, source: str, brought: int, merge_commit: bool, squash: bool, on: str) -> str:
    """The toast after a merge into a branch you are not on (M32): what it got,
    that nothing of yours moved, and how to share it (only the branch you are on
    is pushed)."""
    if squash:
        got = f"{target} now has 1 new commit with the changes of {source}"
    elif merge_commit:
        got = f"{target} now has {plural(brought, 'commit')} from {source} and 1 merge commit"
    else:
        got = f"{target} now has {plural(brought, 'commit')} from {source} (moved forward)"
    return f"{got}. You are still on {on}, your files untouched. To push {target}, switch to it first."


def group_merged_into(target: str, source: str, outcomes, squash: bool, on: str) -> str:
    """The same in group mode (M32 S4): what each project's destination got
    (`outcomes`: (label, MergeOutcome)), and that the group stayed on its branch."""
    parts = [f"{label} 1 new commit" if squash else
             f"{label} {plural(o.brought, 'commit')}" + (" + merge commit" if o.merge_commit else "")
             for label, o in outcomes]
    return (f"Merged {source} into {target}: {', '.join(parts)}. The group is still on {on}, your files "
            f"untouched. To push {target}, switch the group to it first.")


_FAILED = {
    "pull": "Pull failed", "merge": "Merge failed", "cherry-pick": "Cherry-pick failed",
    "commit": "Commit failed", "add": "Staging failed", "restore": "Restoring files failed",
    "rm": "Stop tracking failed", "clean": "Deleting files failed", "reset": "Undo failed",
    "clone": "Clone failed", "ls-remote": "Connection test failed", "init": "Creating the repository failed",
    "remote": "Changing the remotes failed", "config": "Saving the setting failed",
    "branch": "Changing the branch failed",
}


def failure_title(argv: list[str]) -> str:
    """The heading of a git error, naming the action (F11): "Fetch from origin
    failed", "Push to nas failed", "Switch to main failed". `argv` is the command as
    run: internal `-c` options are skipped."""
    words, i = [], 1
    while i < len(argv):
        token = argv[i]
        if token == "-c":
            i += 2
            continue
        words.append(token)
        i += 1
    sub = next((w for w in words if not w.startswith("-")), None)
    if sub is None:
        return "The Git command failed"
    after = words[words.index("--end-of-options") + 1:] if "--end-of-options" in words else []
    target = after[0] if after else None
    if sub == "fetch":
        return "Fetch all remotes failed" if "--all" in words else (
            f"Fetch from {target} failed" if target else "Fetch failed")
    if sub == "push":
        return f"Push to {target} failed" if target else "Push failed"
    if sub == "switch":
        rest = words[words.index(sub) + 1:]
        branch = target or next((w for w in rest if not w.startswith("-")), None)
        return f"Switch to {branch} failed" if branch else "Switching branches failed"
    return _FAILED.get(sub, f"git {sub} failed")


REPOSITORY_PAGES = ("workspace", "push", "branches", "pipelines", "repository")


def page_after_open(current: str | None) -> str:
    """The page shown once another repository is open (owner, 2026-12-19): the one
    the user was on, so switching repositories from the sidebar keeps the view;
    from Init (nothing open, or a repository just created) the Workspace."""
    return current if current in REPOSITORY_PAGES else "workspace"


def push_after_commit(state: RepoState | None) -> bool:
    """After a commit, go on to the Push page (owner, 2026-12-01) when nothing is in
    progress and the Push page has something to push (commits ahead, or a branch the
    remote does not have yet). Changes left uncommitted do not matter: they can be
    committed later (owner's choice, same day)."""
    if state is None or state.head.detached or state.operation is not Operation.NONE:
        return False
    plan = plan_push(state)
    if plan.blocked or plan.target is None:
        return False
    return bool(state.compare_ahead) or not plan.exists


def identity_reason() -> str:
    """Commit box line when Git does not know who commits (F12)."""
    return "Git needs your name and email to record who made the commit."
