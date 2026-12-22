"""Branch rules for the Branches page: creating and deleting local branches (revised
page, M18); when a cherry-pick may start, and what a copied commit keeps (the commit
window's Copy onto…, M38). See CLAUDE.md §4.6.

Pure logic (no I/O, no GTK), so it is unit-tested; Repo runs the commands and the
Branches page shows the results. The merge rules are in merge.py.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Iterable, Mapping

from .merge import merge_blocked
from .models import Operation, RepoState

# Commit ids passed to cherry-pick must be full object names (SHA-1 or SHA-256).
FULL_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def patch_key(patch: str) -> str:
    """What makes two commits the same change, to pair the "=" commits of the two
    sides (M25): their patch without index lines, hunk line numbers and whitespace
    (what `git patch-id` ignores; it reads stdin, which gitcc never gives), as a
    SHA-256."""
    lines = []
    for line in patch.splitlines():
        if line.startswith("index "):
            continue
        line = "@@" if line.startswith("@@") else "".join(line.split())
        if line:
            lines.append(line)
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def pair_equivalents(left: Mapping[str, str], right: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    """`left` / `right`: id → patch_key of each side's "=" commits. A pair where a key
    belongs to exactly one commit on each side; several identical changes stay
    unpaired (which goes with which would be a guess)."""
    left_count, right_count = Counter(left.values()), Counter(right.values())
    by_key = {key: oid for oid, key in right.items()}
    return tuple((oid, by_key[key]) for oid, key in left.items()
                 if left_count[key] == 1 and right_count.get(key) == 1)


def cherry_pick_args(oids: list[str], record_origin: bool) -> list[str]:
    """Arguments of `git cherry-pick`; `oids` oldest first, full ids only (so they can
    never look like options; --end-of-options keeps that true by construction)."""
    for oid in oids:
        if not FULL_ID.fullmatch(oid):
            raise ValueError(f"Not a full commit id: {oid}")
    return ["cherry-pick", *(["-x"] if record_origin else []), "--end-of-options", *oids]


COPY_FORMAT = "%an%x00%ae%x00%ad%x00%B"  # with --date=raw: what a copy keeps of the commit


def parse_copy_source(raw: bytes) -> tuple[str, str, str, str]:
    """`git log -1 -z --date=raw --format=COPY_FORMAT`: (author name, email, raw
    date "1700000000 +0100", whole message)."""
    fields = raw.decode("utf-8", "replace").rstrip("\0").split("\0", 3)
    if len(fields) != 4:
        raise ValueError("Could not read the commit to copy.")
    return fields[0], fields[1], fields[2], fields[3]


def author_env(name: str, email: str, raw_date: str) -> dict[str, str]:
    """The copied commit keeps its author and date, as `git cherry-pick` does (M38:
    a copy onto a branch you are not on is made with commit-tree). "@" makes git
    read the raw date as seconds since 1970, whatever their number."""
    if not re.fullmatch(r"\d+ [+-]\d{4}", raw_date):
        raise ValueError(f"Not a raw date: {raw_date!r}")
    return {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_AUTHOR_DATE": f"@{raw_date}"}


def copy_message(message: str, oid: str) -> str:
    """The copy's message: the commit's own, then "(cherry picked from commit <id>)"
    as `git cherry-pick -x` writes it (gitcc always records where a copy came from,
    CLAUDE.md §4.6)."""
    if not FULL_ID.fullmatch(oid):
        raise ValueError(f"Not a full commit id: {oid}")
    return f"{message.rstrip()}\n\n(cherry picked from commit {oid})\n"


def cherry_pick_blocked(state: RepoState | None) -> str | None:
    """Why no cherry-pick can start now, or None (also before the dry run: the
    chained dry run writes temporary commits, which need an identity)."""
    if state is not None and state.operation is Operation.MERGE:
        return "A merge is in progress: finish or abort it first."
    reason = merge_blocked(state, "cherry-pick")
    if reason is None and not state.identity.complete:
        return ("Your name and email are not set, so Git cannot record who made the "
                "copied commits. Set them with git config user.name / user.email.")
    return reason


# -- new and delete branch (revised Branches page, M18; milestone 20.1) ----------------


def new_branch_args(name: str, start: str, switch: bool) -> list[str]:
    """`git switch -c` (switch on) or `git branch`, from the local branch `start`.
    --no-track: no upstream whatever branch.autoSetupMerge says; it gets one at its
    first push with the same name (-u, CLAUDE.md §4.5). The start is a full
    `refs/heads/` name, so a tag or a remote branch with that name never wins.
    --no-overwrite-ignore: a switch refuses rather than replace an ignored file
    (security review 2026-12-14, H1)."""
    if switch:
        return ["switch", "--no-track", "--no-overwrite-ignore", "-c", name, "--end-of-options",
                f"refs/heads/{start}"]
    return ["branch", "--no-track", "--end-of-options", name, f"refs/heads/{start}"]


def delete_args(name: str, force: bool) -> list[str]:
    """`git branch -d` (git refuses an unmerged branch) or `-D` (only after the
    commits it would lose were shown)."""
    return ["branch", "-D" if force else "-d", "--end-of-options", name]


def delete_refused(state: RepoState | None, name: str, protected: Iterable[str]) -> str | None:
    """Why the local branch `name` cannot be deleted, or None: never the current
    branch, never one of `safety.protected_branches`, only local branches (deleting
    remote branches stays out, owner 2026-12-03)."""
    if state is None:
        return "No repository open."
    if not state.head.detached and name == state.head.head:
        return f"You are on {name}: switch to another branch first."
    if name in set(protected):
        return f"{name} is a protected branch (safety.protected_branches): gitcc does not delete it."
    if name not in {b.name for b in state.local_branches}:
        return f"{name} is not a local branch: only local branches can be deleted here."
    return None


def remote_delete_refused(state: RepoState, remote: str | None, remote_branch: str | None,
                          protected: Iterable[str], remote_default: str | None) -> str | None:
    """Why the upstream `remote`/`remote_branch` of a branch being deleted cannot go
    with it, or None (owner, 2026-12-04: only the upstream, only when in sync; the
    sync and the network checks are made by Repo). Never a protected name, never the
    remote's default branch (`remote_default`, from refs/remotes/<remote>/HEAD), never
    the upstream of the current branch."""
    if remote is None or remote_branch is None:
        return "It has no remote branch as upstream."
    if remote not in {r.name for r in state.remotes}:
        return f"Its upstream is not on a remote of this repository ({remote})."
    if remote_branch in set(protected):
        return f"{remote}/{remote_branch} is a protected branch (safety.protected_branches)."
    if remote_branch == remote_default:
        return f"{remote_branch} is the default branch of {remote}."
    if state.head.upstream == f"{remote}/{remote_branch}":
        return f"{remote}/{remote_branch} is also the upstream of the current branch."
    return None
