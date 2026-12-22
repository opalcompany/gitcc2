"""Where a push goes and whether it is allowed. See CLAUDE.md §4.5, §4.10.

Pure logic on a RepoState (no I/O, no GTK), so the rules are unit-tested:
- target = the remote branch selected in the branch bar (default: the upstream);
- with no remote branch selected, the branch goes to <remote>/<same name>, created
  by the push, with `-u` so it becomes the upstream;
- pushing to an existing branch that is not the upstream needs a confirmation;
- so does pushing to a remote with more than one push URL (git pushes to all of
  them), and every confirmation lists all the URLs;
- detached HEAD, no commits, no remote, or an operation in progress block the push,
  and so does a remote whose transport is not allowed (git://, http://, see urls.py);
  the plan still names local, remote and URLs, so the page can say what is blocked.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace

from gitcc import config

from .models import FileChange, Operation, Outgoing, RepoState
from .runner import redact
from .sensitive import matches
from .urls import blocked_message, blocked_protocol


def push_args(local: str, remote: str, remote_branch: str, set_upstream: bool) -> list[str]:
    """Arguments of `git push`. Refs are spelled out in full: a short refspec built
    from a branch called "+x" would read "+x:x", which git treats as a force push.
    --end-of-options: a remote called "--receive-pack=x" is a name, not an option.
    Submodules are never pushed (push.recurseSubmodules could contact other servers),
    nor tags (push.followTags would add them): exactly what the Push page shows goes out.
    """
    args = ["push"]
    if set_upstream:
        args.append("-u")
    return [*args, "--no-recurse-submodules", "--no-follow-tags", "--end-of-options", remote,
            f"refs/heads/{local}:refs/heads/{remote_branch}"]


_FULL_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def delete_remote_args(remote: str, remote_branch: str, expected_oid: str, dry_run: bool = False) -> list[str]:
    """Arguments of the push that deletes `remote_branch` on `remote`, together with
    its local branch (owner, 2026-12-04: only the branch's upstream, only when the
    two are in sync). --force-with-lease with the id the user saw is the one exception
    to "no --force" (owner, 2026-12-04): it forces nothing, it makes git refuse when
    the remote branch is no longer at that commit (someone pushed since the last
    fetch). Explicit remote and full ref after --end-of-options; no file content is
    sent by a deletion."""
    if not _FULL_ID.fullmatch(expected_oid):
        raise ValueError(f"Not a full commit id: {expected_oid}")
    ref = f"refs/heads/{remote_branch}"
    return ["push", *(["--dry-run"] if dry_run else []), "--no-recurse-submodules", "--no-follow-tags",
            f"--force-with-lease={ref}:{expected_oid}", "--end-of-options", remote, f":{ref}"]


@dataclass(frozen=True)
class PushPlan:
    local: str | None = None
    remote: str | None = None
    remote_branch: str | None = None  # branch name on the remote
    exists: bool = False  # the remote branch exists already (it is the compare ref)
    tracked: bool = False  # the target is the upstream of `local`
    set_upstream: bool = False  # push -u
    upstream: str | None = None  # current upstream of `local`, if any
    urls: tuple[str, ...] = ()  # every push URL of the remote, credentials redacted
    # Their fingerprint with the hidden parts (Repo.push_urls_and_key), compared by the
    # push right before it runs: a change in a redacted part is seen too.
    urls_key: str | None = None
    behind: int = 0  # commits on the target that `local` does not have
    blocked: str | None = None  # why pushing is not possible now
    tip: str | None = None  # commit of `local` the Push page listed up to (set by the page)
    # Every path inside the commits shown, and those of them that the overall
    # change does not show (set by the page from Outgoing), for the sensitive
    # files check before pushing.
    sent_paths: tuple[str, ...] = ()
    history_only: tuple[str, ...] = ()
    # The remote-tracking branches the list was computed against (set by the page).
    remote_refs: tuple[tuple[str, str], ...] | None = None

    @property
    def target(self) -> str | None:
        """"origin/main"; None when nothing can be pushed."""
        if self.remote is None or self.remote_branch is None:
            return None
        return f"{self.remote}/{self.remote_branch}"

    @property
    def url(self) -> str | None:
        """The push URL when there is exactly one, else None (see `urls`)."""
        return self.urls[0] if len(self.urls) == 1 else None

    @property
    def other_branch(self) -> bool:
        """Pushing into an existing remote branch that is not the upstream."""
        return self.exists and not self.tracked

    @property
    def many_urls(self) -> bool:
        """The remote has several push URLs: one push goes to all of them."""
        return len(self.urls) > 1

    @property
    def needs_confirmation(self) -> bool:
        return self.other_branch or self.many_urls

    def with_urls(self, urls: tuple[str, ...], key: str | None = None) -> PushPlan:
        """The same plan with the push URLs read by `git remote get-url --push --all`
        (Repo.push_urls_and_key, redacted, and their fingerprint `key`): they are what
        git really uses, after insteadOf / pushInsteadOf rewrites. A blocked transport
        among them blocks the push."""
        if self.blocked and self.blocked != _blocked_by_protocol(self.urls):
            return self  # blocked for another reason: unchanged
        return replace(self, urls=urls, urls_key=key, blocked=_blocked_by_protocol(urls))

    def args(self) -> list[str]:
        assert self.local and self.remote and self.remote_branch
        return push_args(self.local, self.remote, self.remote_branch, self.set_upstream)


def outgoing_matches(plan: PushPlan, outgoing: Outgoing | None) -> bool:
    """The list of outgoing commits was made for exactly this push: same local
    branch, same remote, same remote branch (or "not on the remote yet"). While the
    page is still loading the list for a new target, the old one must not be used
    to push to the new target (CLAUDE.md §3, data-flow guarantee)."""
    if outgoing is None or plan.blocked or plan.target is None:
        return False
    return (outgoing.local == plan.local and outgoing.remote == plan.remote
            and outgoing.target == (plan.target if plan.exists else None))


def new_destinations(known: list[str] | tuple[str, ...] | None, urls: tuple[str, ...]) -> tuple[str, ...]:
    """Push URLs that were not among the ones of the last push from gitcc to this
    remote (`known`, redacted like `urls`), as ssh's known_hosts does for hosts: a
    URL changed outside gitcc (a hand edit of .git/config, another program) is shown
    and confirmed before anything is sent there. Nothing known yet (the first push
    from gitcc to this remote): nothing to compare, the push records them. A URL
    removed is not a new destination."""
    if known is None:
        return ()
    return tuple(url for url in urls if url not in known)


NO_EXTENSION = "without extension"


@dataclass(frozen=True)
class TypeCount:
    label: str  # ".py", ".env", "without extension"
    count: int
    sensitive: bool  # matches safety.sensitive_patterns (shown as a warning)


@dataclass(frozen=True)
class ExtensionSummary:
    """The files a push sends, counted by type (CLAUDE.md §4.5, milestone 20)."""

    total: int  # files sent, deleted ones not included
    types: tuple[TypeCount, ...]  # every type, most frequent first; every one is shown
    # (owner, 2026-12-09: the one .sh that slipped in is the rarest type, so it
    # must never be folded into "n more types"; the pills wrap onto more lines)
    deleted: int

    def tooltip(self) -> str:
        """Every type, one per line."""
        lines = [f"{t.count} {t.label}" + (" (may hold secrets)" if t.sensitive else "") for t in self.types]
        if self.deleted:
            lines.append(f"{self.deleted} deleted")
        return "\n".join(lines)


def file_type(path: str) -> str:
    """The last suffix of the file name, lower case (`archive.tar.gz` -> `.gz`); a
    name starting with a dot and without another one is its own type (`.env`,
    `.gitignore`); no suffix -> "without extension"."""
    name = path.rsplit("/", 1)[-1].lower()
    dot = name.rfind(".")
    if dot == 0:
        return name
    if dot < 0 or dot == len(name) - 1:
        return NO_EXTENSION
    return name[dot:]


def extension_summary(files: Iterable[FileChange], patterns: Iterable[str] | None = None) -> ExtensionSummary:
    """Count `files` (exactly the list the Push page shows: all outgoing changes with
    the H files, or one commit's files) by type. Deleted files are counted apart.
    A type is sensitive when it matches `patterns` as a file name (`*.pem` matches
    `.pem`, `.env` matches `.env`); `patterns` None: none is."""
    patterns = list(patterns or ())
    counts: dict[str, int] = {}
    deleted = 0
    for change in files:
        if change.index == "D":
            deleted += 1
            continue
        kind = file_type(change.path)
        counts[kind] = counts.get(kind, 0) + 1
    types = tuple(
        TypeCount(label, count, label != NO_EXTENSION and matches(label, patterns))
        for label, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    )
    return ExtensionSummary(sum(counts.values()), types, deleted)


DELETED_TYPE = "deleted"  # the pill of the deleted files


def files_of_type(files: Iterable[FileChange], label: str) -> list[str]:
    """The paths a type pill stands for, counted as extension_summary counts them
    (owner, 2026-12-08: a click on a pill shows its files in the tree): the files
    of that type that are not deleted, or with DELETED_TYPE the deleted ones."""
    if label == DELETED_TYPE:
        return [c.path for c in files if c.index == "D"]
    return [c.path for c in files if c.index != "D" and file_type(c.path) == label]


def push_request_key(root, plan: PushPlan) -> tuple | None:
    """What a Ctrl+Shift+P pressed before the Push page had loaded was for: this
    repository, branch, remote and remote branch; None when the plan is blocked
    (milestone 24 audit, H1: such a request is dropped, never kept for later)."""
    if plan.blocked or plan.target is None:
        return None
    return (str(root), plan.local, plan.remote, plan.remote_branch)


def pending_push_ok(wanted: tuple | None, root, plan: PushPlan) -> bool:
    """A pending shortcut push may run now only for exactly the push it was pressed
    for (same repository, branch, remote and remote branch)."""
    return wanted is not None and wanted == push_request_key(root, plan)


def _blocked_by_protocol(urls: tuple[str, ...]) -> str | None:
    """Why pushing to these URLs is not possible (a transport git would refuse)."""
    protocol = next((p for p in map(blocked_protocol, urls) if p), None)
    return blocked_message(protocol) if protocol else None


_BLOCKING = {
    Operation.MERGE: "A merge is in progress: finish or abort it first.",
    Operation.REBASE: "A rebase is in progress: finish or abort it in the terminal.",
    Operation.CHERRY_PICK: "A cherry-pick is in progress: continue or abort it on the Branches page.",
    Operation.REVERT: "A revert is in progress: finish or abort it in the terminal.",
}


def plan_branch_push(state: RepoState | None, local: str, remote: str, remote_branch: str,
                     behind: int = 0) -> PushPlan:
    """A push of any local branch, the current one or not, to `remote_branch` on
    `remote` (a pipeline's Push step, M37: the remote and its branch chosen in the
    block, not the bar's selection). The same rules as plan_push: refused while an
    operation is in progress or for a blocked transport, every push URL listed,
    `-u` only when the branch has no upstream and the names match; `behind`
    (commits of the remote branch the local one lacks) is read by the caller.
    Refused too when the branch or the remote does not exist."""
    if state is None:
        return PushPlan(blocked="No repository open.")
    branch = next((b for b in state.local_branches if b.name == local), None)
    if branch is None:
        return PushPlan(local=local, blocked=f"There is no local branch {local}.")
    if state.operation in _BLOCKING:
        return PushPlan(local=local, blocked=_BLOCKING[state.operation])
    info = state.remote(remote)
    if info is None:
        return PushPlan(local=local, blocked=f"There is no remote {remote}.")
    target = f"{remote}/{remote_branch}"
    exists = any(b.remote == remote and b.branch == remote_branch for b in state.remote_branches)
    urls = info.push_urls or ((info.fetch_url,) if info.fetch_url else ())
    return PushPlan(
        blocked=_blocked_by_protocol(urls),
        local=local,
        remote=remote,
        remote_branch=remote_branch,
        exists=exists,
        tracked=branch.upstream == target,
        set_upstream=branch.upstream is None and remote_branch == local,
        upstream=branch.upstream,
        urls=tuple(redact(u) for u in urls),
        behind=behind if exists else 0,
    )


def plan_push(state: RepoState | None, prefer_remote: str | None = None) -> PushPlan:
    """`prefer_remote`: push to that remote instead of the selected remote branch
    (used right after creating a bare repository and adding it as a remote)."""
    if state is None:
        return PushPlan(blocked="No repository open.")
    head = state.head
    if head.detached:
        return PushPlan(blocked="Not on a branch. Switch to a branch to push.")
    local = head.head
    if head.unborn:
        return PushPlan(local=local, blocked="No commits yet. Commit first, then push.")
    if not state.remotes:
        return PushPlan(local=local, blocked="No remote configured. Add a remote to push.")
    if state.operation in _BLOCKING:
        return PushPlan(local=local, blocked=_BLOCKING[state.operation])

    upstream = head.upstream
    wanted = state.compare_ref
    # The selected remote without the branch yet: the push creates it there (one
    # remote selection for every page, RepoState.selected_remote).
    if (prefer_remote is None and wanted is None and state.selected_remote
            and state.remote(state.selected_remote) is not None):
        prefer_remote = state.selected_remote
    if prefer_remote is not None and state.remote(prefer_remote) is not None:
        wanted = f"{prefer_remote}/{local}"
    selected = next((b for b in state.remote_branches if b.name == wanted), None)
    if prefer_remote is not None and selected is None and state.remote(prefer_remote) is not None:
        remote, remote_branch, exists = prefer_remote, local, False
    elif selected is not None:
        remote, remote_branch, exists = selected.remote, selected.branch, True
    else:
        # New remote branch with the same name, on the upstream's remote (its branch
        # was deleted) or else on `repositories.default_remote` (origin), or else on
        # the first remote.
        names = [r.name for r in state.remotes]
        remote = next((n for n in names if upstream and upstream.startswith(f"{n}/")), None)
        if remote is None:
            default = config.current()["repositories.default_remote"]
            remote = default if default in names else names[0]
        remote_branch, exists = local, False

    target = f"{remote}/{remote_branch}"
    tracked = target == upstream
    info = state.remote(remote)
    urls: tuple[str, ...] = ()
    if info is not None:
        # `git remote -v` lists every push URL: the pushurl entries, or else every
        # url entry (git pushes to all of them); fall back to the fetch URL.
        urls = info.push_urls or ((info.fetch_url,) if info.fetch_url else ())
    return PushPlan(
        blocked=_blocked_by_protocol(urls),
        local=local,
        remote=remote,
        remote_branch=remote_branch,
        exists=exists,
        tracked=tracked,
        # Only when the names match: "-u" while pushing feature into main would make
        # feature track main, which nobody expects.
        set_upstream=upstream is None and remote_branch == local,
        upstream=upstream,
        urls=tuple(redact(u) for u in urls),
        # compare_behind is relative to the compare ref, valid only when that is the target.
        behind=(state.compare_behind or 0) if exists and target == state.compare_ref else 0,
    )
