"""Per-repository badges in the sidebar (milestone 22, decision D2 option (a)).

What gitcc saw in a repository the last time it was open: the number of uncommitted
changes, commits ahead of / behind its upstream, and whether its programs wait for
the user's review (git/trust.py). The open repository's snapshot follows every
refresh; the others are shown "as of" their time. No git command runs for a
repository that is not open.

Stored in settings.json (`repo_snapshots`: path -> {changes, ahead, behind, review,
time}): counts and a time only, never a file name, branch name or remote (privacy:
the file already lists the repositories, nothing inside them).

Pure logic (no GTK, no git), so it is unit-tested.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from typing import Any

from gitcc.git.models import RepoState
from gitcc.widgets.summaries import age_text, plural  # pure text helpers, no GTK

KEY = "repo_snapshots"


@dataclass(frozen=True)
class Snapshot:
    changes: int  # uncommitted changes (staged, unstaged and untracked files)
    ahead: int | None  # commits to push to the upstream; None without an upstream
    behind: int | None  # commits to pull from the upstream
    review: bool  # the repository's programs wait for review, or its config is unreadable
    time: float  # when gitcc saw this (seconds since the epoch)

    def same_counts(self, other: Snapshot | None) -> bool:
        return other is not None and (self.changes, self.ahead, self.behind, self.review) == \
            (other.changes, other.ahead, other.behind, other.review)


def from_state(state: RepoState, now: float) -> Snapshot:
    head = state.head
    return Snapshot(
        changes=len(state.status.changes),
        ahead=head.ahead if head.upstream else None,
        behind=head.behind if head.upstream else None,
        review=not state.programs_trusted,
        time=now,
    )


def to_dict(snapshot: Snapshot) -> dict[str, Any]:
    return asdict(snapshot)


def _count(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def from_dict(value: Any) -> Snapshot | None:
    """A stored snapshot, or None when it is missing or malformed (hand-edited file)."""
    if not isinstance(value, dict):
        return None
    changes = _count(value.get("changes"))
    time = value.get("time")
    review = value.get("review")
    if changes is None or not isinstance(time, (int, float)) or isinstance(time, bool) \
            or not isinstance(review, bool):
        return None
    return Snapshot(changes, _count(value.get("ahead")), _count(value.get("behind")), review, float(time))


def load_all(stored: Any) -> dict[str, Snapshot]:
    """path -> Snapshot from the settings value; malformed entries are skipped."""
    if not isinstance(stored, dict):
        return {}
    result = {}
    for path, value in stored.items():
        snapshot = from_dict(value)
        if isinstance(path, str) and snapshot is not None:
            result[path] = snapshot
    return result


@dataclass(frozen=True)
class Totals:
    """Sums for a group header: what its repositories hold, as last seen."""
    changes: int
    ahead: int
    behind: int
    review: int  # repositories whose programs wait for review
    known: int  # repositories with a snapshot (the others were never seen)


def totals(snapshots: Iterable[Snapshot | None]) -> Totals:
    changes = ahead = behind = review = known = 0
    for s in snapshots:
        if s is None:
            continue
        known += 1
        changes += s.changes
        ahead += s.ahead or 0
        behind += s.behind or 0
        review += s.review
    return Totals(changes, ahead, behind, review, known)


@dataclass(frozen=True)
class Badge:
    text: str
    tooltip: str
    warning: bool = False


def _counts(changes: int, ahead: int | None, behind: int | None) -> list[Badge]:
    """±changes and ↑ahead ↓behind; nothing for zero."""
    result = []
    if changes:
        result.append(Badge(f"±{changes}", plural(changes, "uncommitted change")))
    sync = []
    if ahead:
        sync.append((f"↑{ahead}", f"{plural(ahead, 'commit')} to push"))
    if behind:
        sync.append((f"↓{behind}", f"{plural(behind, 'commit')} to pull"))
    if sync:
        result.append(Badge(" ".join(t for t, _ in sync), ", ".join(t for _, t in sync) + " (upstream)"))
    return result


def repo_badges(snapshot: Snapshot | None, now: float, live: bool) -> tuple[list[Badge], str]:
    """Badges of one repository and the note for its tooltip: nothing for the open
    repository (live), else "As of 2 h ago, when it was last open"."""
    if snapshot is None:
        return [], ""
    result = _counts(snapshot.changes, snapshot.ahead, snapshot.behind)
    if snapshot.review:
        result.append(Badge("⚠", "Programs of this repository wait for your review", warning=True))
    note = "" if live else f"As of {age_text(now - snapshot.time)}, when it was last open"
    return result, note


def group_badges(t: Totals) -> list[Badge]:
    """Sums of a group's repositories, shown in its header (also when collapsed)."""
    result = _counts(t.changes, t.ahead, t.behind)
    if t.review:
        text = ("1 repository waits for a review of its programs" if t.review == 1
                else f"{t.review} repositories wait for a review of their programs")
        result.append(Badge("⚠", text, warning=True))
    return result
