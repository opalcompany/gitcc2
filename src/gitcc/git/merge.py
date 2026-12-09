"""Merge rules: strategies, when merging is allowed, what the preview means.
See CLAUDE.md §4.6.

Pure logic (no I/O, no GTK), so it is unit-tested; Repo runs the commands and the
Branches page shows the results.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

from .models import MergePreview, Operation, RepoState


class Strategy(enum.Enum):
    # Default (owner, 2026-12-03: always the simplest thing): fast-forward when
    # possible, a merge commit only when both branches have new commits.
    FAST_FORWARD = "ff"
    FF_ONLY = "ff-only"
    MERGE_COMMIT = "no-ff"
    SQUASH = "squash"


# The Merge ▾ menu (single repository and group): mode, title, what it does.
STRATEGIES = (
    (Strategy.FAST_FORWARD, "Fast-forward when possible",
     "The simplest: just move your branch forward when it has nothing of its own; "
     "a merge commit only when both branches have new commits."),
    (Strategy.MERGE_COMMIT, "Merge commit",
     "Always record a merge commit, so the history shows where the branch was merged."),
    (Strategy.FF_ONLY, "Fast-forward only",
     "Only move your branch forward; refuse if both branches have new commits."),
    (Strategy.SQUASH, "Squash",
     "Stage all incoming changes as one change; you write the commit on the Commit page."),
)


def merge_args(source: str, strategy: Strategy) -> list[str]:
    """Arguments of `git merge`. --no-edit: the default message ("Merge branch
    'x'") is used; git would not open an editor anyway (no terminal).
    --end-of-options: `source` is always read as a ref, never as an option.
    --ff is spelled out: merge.ff in the user's configuration must not turn the
    default into something else than the page says."""
    if strategy is Strategy.FF_ONLY:
        return ["merge", "--ff-only", "--end-of-options", source]
    if strategy is Strategy.SQUASH:
        return ["merge", "--squash", "--end-of-options", source]
    if strategy is Strategy.FAST_FORWARD:
        return ["merge", "--ff", "--no-edit", "--end-of-options", source]
    return ["merge", "--no-ff", "--no-edit", "--end-of-options", source]


def ff_hint(preview: MergePreview | None, strategy: Strategy) -> str | None:
    """"Merge commit" chosen although a fast-forward would do: say what it costs."""
    if (strategy is Strategy.MERGE_COMMIT and preview is not None and preview.fast_forward
            and not preview.up_to_date):
        return ("A fast-forward is possible: “Merge commit” adds one more commit, which you "
                "will then have to push. “Fast-forward when possible” just moves the branch.")
    return None


def overwrite_refused(state: RepoState | None, source: str | None, remote_names) -> str | None:
    """Why "Overwrite with <source>" is not offered, or None. Only for the current
    branch's own remote branch (its upstream, or <remote>/<same name>): "the remote
    decides" (owner, 2026-12-03). Never on a detached HEAD, an unborn branch or during
    an operation."""
    if state is None or source is None:
        return "No branch selected."
    head = state.head
    if head.detached or head.unborn or head.head is None:
        return "Not on a branch with commits."
    if state.operation is not Operation.NONE:
        return f"A {state.operation.value} is in progress."
    remote, _, branch = source.partition("/")
    if remote not in set(remote_names) or not branch:
        return "Only a remote branch can overwrite the current branch."
    if source != head.upstream and branch != head.head:
        return f"Only {head.head}'s own remote branch can overwrite it."
    return None


def merge_blocked(state: RepoState | None, verb: str = "merge") -> str | None:
    """Why no merge (or cherry-pick: `verb`) can start now, or None. A merge
    already in progress is not a reason here: the page shows its own view for it."""
    if state is None:
        return "No repository open."
    if state.head.detached:
        return "Not on a branch. Switch to the branch that should receive the changes."
    if state.head.unborn:
        return f"No commits yet. Commit first, then {verb}."
    if state.operation not in (Operation.NONE, Operation.MERGE):
        return f"A {state.operation.value} is in progress: finish or abort it first."
    if any(c.is_conflicted for c in state.status.changes):
        return "There are unresolved conflicts. Resolve them and commit first."
    if any(c.is_tracked_change for c in state.status.changes):
        return ("Your working tree has uncommitted changes. Commit or discard them first "
                "(new untracked files are fine).")
    return None


def into_protected(current: str | None, protected) -> bool:
    """Merging into one of `safety.protected_branches` (main, master, develop, …)
    always asks first, naming the branch (owner, 2026-12-03)."""
    return current is not None and current in set(protected or ())


class Badge(enum.Enum):
    """Icon of a dry-run result. The badge text stays neutral: never the success
    green, which could be confused with a branch color (CLAUDE.md §4.6, §4.11)."""

    OK = "object-select-symbolic"
    INFO = "dialog-information-symbolic"
    WARNING = "dialog-warning-symbolic"
    ERROR = "dialog-error-symbolic"


@dataclass(frozen=True)
class Verdict:
    text: str
    badge: Badge
    can_run: bool
    risky: bool  # conflicts expected: "… anyway" + confirmation


def verdict(preview: MergePreview, strategy: Strategy) -> Verdict:
    if preview.up_to_date:
        return Verdict("Already up to date", Badge.INFO, False, False)
    if strategy is Strategy.FF_ONLY and not preview.fast_forward:
        return Verdict("Fast-forward only is not possible: histories diverged", Badge.ERROR, False, False)
    if strategy is not Strategy.FF_ONLY and preview.conflicts:
        n = len(preview.conflicts)
        return Verdict(f"{n} conflict{'s' if n != 1 else ''} expected", Badge.WARNING, True, True)
    if strategy in (Strategy.FF_ONLY, Strategy.FAST_FORWARD) and preview.fast_forward:
        return Verdict("Fast-forward: no merge commit, no conflicts", Badge.OK, True, False)
    if strategy is Strategy.FAST_FORWARD:
        return Verdict("No conflicts expected; both branches have new commits, so a merge commit "
                       "is made", Badge.OK, True, False)
    return Verdict("No conflicts expected", Badge.OK, True, False)
