"""Plain data classes shared by the git layer and the UI. See CLAUDE.md §6.

Everything here is immutable (frozen) except CommandRecord, which the runner fills in
while a command is running.
"""

from __future__ import annotations

import enum
import itertools
import time
from dataclasses import dataclass, field
from pathlib import Path

from .trust import RepoPrograms


class Category(enum.Enum):
    """Whether a git command only reads (query) or changes something (action)."""

    QUERY = "query"
    ACTION = "action"


class Operation(enum.Enum):
    """A multi-step git operation in progress (CLAUDE.md §4.10)."""

    NONE = "none"
    MERGE = "merge"
    REBASE = "rebase"
    CHERRY_PICK = "cherry-pick"
    REVERT = "revert"
    BISECT = "bisect"


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FileChange:
    """One entry of `git status --porcelain=v2`.

    `index` and `worktree` are the X and Y status letters ('.' = unchanged).
    `kind` is one of: ordinary, renamed, copied, unmerged, untracked, ignored,
    history, unchanged.

    Kinds "ignored" and "unchanged" are only read while the Commit page's filter
    asks for them (full spec §9 "Commit page filters"): an ignored file or folder
    (path ending in "/" for a folder whose files are not listed), a tracked file
    without changes. `note` says more about it (the rule that ignores it, "git does
    not look at it"); `source` is the absolute path of the file holding that rule;
    `unwatched` marks a tracked file git is told not to look at (assume-unchanged,
    skip-worktree): its changes show nowhere else. `ignored_by` says where an
    ignored file's rule is (owner, 2026-12-19): IGNORED_LOCAL `.git/info/exclude`
    (this copy only), IGNORED_SHARED a `.gitignore` (everyone; also when the rule
    is unknown), IGNORED_GLOBAL the user's global excludes file (every repository).

    Also used for changes between two commits (`git diff --name-status`): the
    status letter is then in `index` and `worktree` is '.'. Kind "history" (letter
    H, Push page only): a file that some outgoing commit changes although the
    commits change it in total not at all (e.g. added, then deleted). The push
    still sends it, inside those commits.
    """

    path: str
    index: str
    worktree: str
    kind: str
    orig_path: str | None = None
    note: str | None = None
    source: str | None = None
    unwatched: bool = False
    ignored_by: str = "shared"  # IGNORED_SHARED; see the docstring

    @property
    def is_untracked(self) -> bool:
        return self.kind == "untracked"

    @property
    def is_conflicted(self) -> bool:
        return self.kind == "unmerged"

    @property
    def is_tracked_change(self) -> bool:
        """An uncommitted change to a tracked file (an entry of the status: neither
        untracked nor ignored), the kind a merge, switch or overwrite cares about."""
        return self.kind not in ("untracked", "ignored")

    @property
    def has_staged(self) -> bool:
        return self.kind in ("ordinary", "renamed") and self.index != "."

    @property
    def has_unstaged(self) -> bool:
        return self.is_untracked or (
            self.kind in ("ordinary", "renamed") and self.worktree != "."
        )

    @property
    def letter(self) -> str:
        """Single status letter for display (M, A, D, R, T, U, ?, H; ! ignored,
        S not looked at by git, = unchanged, × deleted in the branch's history;
        owner 2026-12-08: every row ends with the symbol its filter box names)."""
        if self.kind == "untracked":
            return "?"
        if self.kind == "ignored":
            return "!"
        if self.kind == "unchanged":
            return "S" if self.unwatched else "="
        if self.kind == "removed":
            return "×"  # deleted in the branch's history (Files page): its note says when
        if self.kind == "history":
            return "H"
        if self.kind == "unmerged":
            return "U"
        if self.kind == "renamed":
            return "R"
        for code in (self.index, self.worktree):
            if code not in (".", " "):
                return code
        return "M"

    @property
    def code(self) -> str:
        """The three-letter code a file row ends with (owner, 2026-12-19: clearer
        than one letter): CODES of its letter, with "+" when part of the change is
        staged and part not ("mod+": only the staged part goes into the commit)."""
        if self.kind == "ignored":
            return IGNORED_CODES.get(self.ignored_by, CODES["!"])
        code = CODES.get(self.letter, self.letter)
        return f"{code}+" if self.has_staged and self.has_unstaged else code


# Status letter -> the code shown on file rows, filter boxes and folder summaries
# (owner, 2026-12-19). `letter` stays git's letter for the logic.
CODES = {
    "M": "mod", "A": "add", "D": "del", "R": "ren", "T": "typ", "C": "cpy", "U": "cnf",
    "?": "new", "!": "ign", "=": "nch", "S": "skp", "×": "der", "H": "trn",
}

# Where an ignored file's rule is (FileChange.ignored_by), in the owner's order:
# this copy only, everyone, every repository of the user.
IGNORED_LOCAL, IGNORED_SHARED, IGNORED_GLOBAL = "local", "shared", "global"
IGNORED_CODES = {IGNORED_LOCAL: "exl", IGNORED_SHARED: "ign", IGNORED_GLOBAL: "exg"}


@dataclass(frozen=True)
class BranchHeader:
    """The `# branch.*` header lines of porcelain v2 status."""

    oid: str | None  # None for an unborn branch
    head: str | None  # None when detached
    upstream: str | None = None
    ahead: int | None = None  # relative to upstream, None if no upstream
    behind: int | None = None

    @property
    def detached(self) -> bool:
        return self.head is None

    @property
    def unborn(self) -> bool:
        return self.oid is None


@dataclass(frozen=True)
class StatusResult:
    header: BranchHeader
    changes: tuple[FileChange, ...]


# ---------------------------------------------------------------------------
# Branches, remotes, identity
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LocalBranch:
    name: str
    upstream: str | None
    is_head: bool


@dataclass(frozen=True)
class RemoteBranch:
    name: str  # e.g. "origin/main"
    remote: str  # "origin"
    branch: str  # "main"


@dataclass(frozen=True)
class RemoteInfo:
    name: str
    fetch_url: str | None
    push_urls: tuple[str, ...]


@dataclass(frozen=True)
class ConfigValue:
    value: str
    scope: str  # local, global, system, worktree, command
    origin: str  # e.g. "file:.git/config"


@dataclass(frozen=True)
class Identity:
    name: ConfigValue | None
    email: ConfigValue | None

    @property
    def complete(self) -> bool:
        return self.name is not None and self.email is not None


@dataclass(frozen=True)
class LogEntry:
    oid: str
    short: str
    summary: str
    author: str
    timestamp: int


@dataclass(frozen=True)
class ChangeSet:
    """Files changed between two commits, e.g. by all outgoing commits or by one.

    `base` and `target` are object ids (`base` can be the empty tree), so the diff
    pane can show any file of the set with `git diff <base> <target> -- <path>`.
    """

    base: str
    target: str
    files: tuple[FileChange, ...]


@dataclass(frozen=True)
class Outgoing:
    """What a push of `local` would send (CLAUDE.md §4.5).

    `target` is the remote branch compared with ("origin/main"), or None when the
    branch is not on the remote yet: then the commits are those not on any branch
    of that remote. `changes` is None when there is nothing to push.
    """

    local: str
    target: str | None
    commits: tuple[LogEntry, ...]  # newest first
    changes: ChangeSet | None
    truncated: bool = False  # more commits exist than are listed
    # Full id `local` pointed at when the list was made: the push checks that it
    # still does, so only the commits shown go out (CLAUDE.md §3).
    tip: str | None = None
    remote: str | None = None  # the remote the list was made for
    # The revision range of the outgoing commits (for `git log`), and every path
    # that any of them touches: the push sends all of them, also those that the
    # commits add and delete again (kind "history" in `changes`).
    revs: tuple[str, ...] = ()
    sent_paths: tuple[str, ...] = ()
    # (object id, full ref name) of the remote's remote-tracking branches the list
    # was computed against: the push checks that they did not move meanwhile.
    remote_refs: tuple[tuple[str, str], ...] = ()

    @property
    def history_only(self) -> tuple[str, ...]:
        """Paths sent inside the commits but absent from the overall change."""
        if self.changes is None:
            return ()
        return tuple(f.path for f in self.changes.files if f.kind == "history")


@dataclass(frozen=True)
class MergePreview:
    """Dry run of merging `source` into the current branch (CLAUDE.md §4.6).
    Computed without touching the working tree, the index or any ref."""

    source: str
    commits: tuple[LogEntry, ...]  # incoming, newest first
    files: tuple[FileChange, ...]  # changed on `source` since the merge base
    up_to_date: bool  # source is already contained in the current branch
    fast_forward: bool  # the current branch is an ancestor of source
    conflicts: tuple[str, ...]  # paths predicted to conflict
    truncated: bool = False


@dataclass(frozen=True)
class CompareCommit(LogEntry):
    """A commit of one side of the Branches page (CLAUDE.md §4.6)."""

    parents: tuple[str, ...] = ()
    equivalent: bool = False  # the same change is on the other side ("=" of --cherry-mark)
    files: int | None = None  # files it changes (merges: against the first parent)
    committed: int = 0  # commit date (%ct): orders the lists by time (M25); `timestamp` is the author's

    @property
    def is_merge(self) -> bool:
        return len(self.parents) > 1

    @property
    def when(self) -> int:
        """The date the lists show and sort by: the commit date, if read."""
        return self.committed or self.timestamp


@dataclass(frozen=True)
class BranchComparison:
    """The current branch compared with `source` (CLAUDE.md §4.6).

    Each side lists only the commits it has and the other has not, newest first.
    `changes` is everything `source` changed since the common ancestor (None when
    the histories have nothing in common).
    """

    source: str
    tip: str  # commit id `source` pointed to
    source_commits: tuple[CompareCommit, ...]
    current_commits: tuple[CompareCommit, ...]
    base: LogEntry | None  # common ancestor, None = no common history
    changes: ChangeSet | None
    truncated: bool = False
    # The newest commits both branches share, from the common ancestor back (shown
    # dimmed below each side's own commits), and whether older ones exist.
    common: tuple[CompareCommit, ...] = ()
    common_more: bool = False
    # "=" commits paired across the sides, (source side id, current side id): the
    # same change, shown with the same dot (M25).
    pairs: tuple[tuple[str, str], ...] = ()
    # The commit the other side (the current branch or the merge destination, M32)
    # pointed to: the id Repo.merge_into checks before moving the destination.
    target_tip: str = ""
    # M34 (owner, 2026-12-16, "squash again"): the other side was merged into
    # `source` after they parted (`brought_in`: that merge commit on source's
    # first-parent line; in group mode one per project); `earlier`: the ids of
    # source's own commits from before it, which a pack does not count (their
    # changes came with it or earlier).
    brought_in: frozenset[str] = frozenset()
    earlier: frozenset[str] = frozenset()
    # (id, whole message) of source's own commits (owner, 2026-12-21: a pack's
    # suggested message is the sum of the messages it packs, not just "Squash…").
    messages: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class OverwritePlan:
    """What "Overwrite <branch> with <remote branch>" would do (Branches page, owner
    2026-12-03), read right before asking: the commits only the current branch has
    (no longer on it afterwards), its uncommitted changes to tracked files (lost),
    and the untracked files with the name of a file of the remote branch (replaced).
    The two ids are checked again right before running."""

    branch: str
    source: str
    source_oid: str
    head_oid: str
    lost_commits: tuple[LogEntry, ...]
    lost_truncated: bool
    dirty: tuple[str, ...]
    replaced: tuple[str, ...]


@dataclass(frozen=True)
class DeletePlan:
    """What "Delete branch…" would throw away (revised Branches page, M18), read
    right before asking: the commits only `branch` has, in neither the current branch
    nor its own upstream (`git log <branch> --not HEAD <upstream>`). `force`: `-D` is
    needed, because of those commits, or because git's `-d` would refuse although
    nothing is lost (git checks only against the upstream when there is one). The tip
    is checked again right before running.

    The upstream too (owner, 2026-12-04): offered only when it is a remote branch in
    sync with the local one (`in_sync`) and `remote_refused` is None; `protected`
    tells how far the branch is from each protected branch, local and remote
    (name, ahead, behind); `lost_if_both` are the commits no other branch, remote
    branch or tag has, lost when both go."""

    branch: str
    tip_oid: str
    upstream: str | None  # e.g. "origin/feature"; None: none, or no longer there
    unique: tuple[LogEntry, ...]
    unique_truncated: bool
    force: bool
    remote: str | None = None
    remote_branch: str | None = None  # its name on the remote
    upstream_oid: str | None = None
    upstream_ahead: int = 0  # commits of the branch not on the upstream
    upstream_behind: int = 0  # commits of the upstream not on the branch
    protected: tuple[tuple[str, int, int], ...] = ()
    lost_if_both: tuple[LogEntry, ...] = ()
    remote_refused: str | None = None  # why the upstream cannot be deleted with it
    push_urls: tuple[str, ...] = ()  # redacted, as shown
    push_urls_key: str | None = None  # their fingerprint with the hidden parts (repo.push_urls_key)

    @property
    def in_sync(self) -> bool:
        return self.upstream_oid is not None and self.upstream_oid == self.tip_oid


@dataclass(frozen=True)
class MergeOutcome:
    """What a finished merge brought into the current branch, for its toast:
    `brought` commits from the source, plus a merge commit or not."""

    brought: int
    merge_commit: bool


@dataclass(frozen=True)
class CommitInfo:
    """One commit as the explorer window shows it (M24): everything but the files."""

    oid: str
    short: str
    author: str
    email: str
    timestamp: int
    parents: tuple[str, ...]
    message: str  # the full message: summary, blank line, body

    @property
    def summary(self) -> str:
        return self.message.split("\n", 1)[0]

    @property
    def body(self) -> str:
        return self.message.partition("\n")[2].strip("\n")


@dataclass(frozen=True)
class FileContent:
    """A file as stored in a commit (explorer, Browse): its text, or why it is not
    shown (binary, larger than `diff.max_chars`)."""

    path: str
    size: int
    text: str | None  # None: binary or too large
    binary: bool = False


@dataclass(frozen=True)
class CopyPreview:
    """M38: dry run of copying one commit onto a local branch (Repo.copy_preview).
    Only unreachable objects were written; nothing else changed."""

    oid: str  # the commit copied, full id
    onto: str  # the local branch
    onto_oid: str  # its commit when read (the copy is refused if it moved)
    on_current: bool  # onto is the branch you are on: a real cherry-pick
    files: tuple[str, ...]  # what the commit changes
    already: bool = False  # onto has the commit itself
    empty: bool = False  # onto has the same change already: nothing would change
    conflicts: tuple[str, ...] = ()  # files that would conflict


@dataclass(frozen=True)
class CommitsBetween:
    """M38 Compare with…: the commits one side has and the other has not (newest
    first, at most `limit` each; `truncated` when there were more)."""

    only_here: tuple[LogEntry, ...]
    only_there: tuple[LogEntry, ...]
    truncated: bool = False


@dataclass(frozen=True)
class CherryPickProgress:
    """A cherry-pick that stopped (conflicts): the commit it stopped at and how
    many commits are still waiting after it."""

    current: LogEntry | None
    remaining: int


@dataclass(frozen=True)
class RemoteHeads:
    """Result of `git ls-remote --symref <url>`."""

    default_branch: str | None
    branches: tuple[str, ...]


# ---------------------------------------------------------------------------
# Whole repository state (refreshed atomically, CLAUDE.md §6)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RepoState:
    root: Path
    status: StatusResult
    local_branches: tuple[LocalBranch, ...]
    remote_branches: tuple[RemoteBranch, ...]
    remotes: tuple[RemoteInfo, ...]
    identity: Identity
    operation: Operation
    last_fetch: float | None  # mtime of FETCH_HEAD, None = never fetched
    compare_ref: str | None  # remote branch selected in the branch bar
    compare_ahead: int | None
    compare_behind: int | None
    head_pushed: bool | None = None  # HEAD is on a remote-tracking branch; None = no HEAD
    head_parents: int | None = None  # parents of the HEAD commit; None = no HEAD
    # Programs the repository's own configuration names, and its hooks (trust.py);
    # turned off while not trusted.
    programs: RepoPrograms = field(default_factory=RepoPrograms)
    programs_trusted: bool = True
    # The remote chosen for this branch (one selection, changeable from every page:
    # branch bar, remote box, Push page). `compare_ref` is its branch when it has one;
    # without one, a push creates `<selected_remote>/<branch>`.
    selected_remote: str | None = None
    # Staged entries the status does not show (it runs with --ignore-submodules=all):
    # submodule references staged outside gitcc. "Will be committed" lists them, so
    # nothing goes into a commit unseen (milestone 24 audit, M6).
    staged_hidden: tuple[FileChange, ...] = ()

    @property
    def head(self) -> BranchHeader:
        return self.status.header

    @property
    def can_undo_last_commit(self) -> bool:
        """CLAUDE.md §4.4: not pushed, not a merge or root commit, nothing in progress."""
        return (
            not self.head.detached
            and not self.head.unborn
            and self.head_pushed is False
            and self.head_parents == 1
            and self.operation is Operation.NONE
        )

    @property
    def upstream(self) -> str | None:
        return self.status.header.upstream

    def remote(self, name: str | None) -> RemoteInfo | None:
        return next((r for r in self.remotes if r.name == name), None)


# ---------------------------------------------------------------------------
# Command records (console and history, CLAUDE.md §4.9)
# ---------------------------------------------------------------------------

_record_ids = itertools.count(1)


@dataclass
class CommandRecord:
    """A git command as shown in the console. `argv` is already redacted."""

    argv: list[str]
    cwd: str
    category: Category
    started: float = field(default_factory=time.time)
    finished: float | None = None
    exit_code: int | None = None
    output: list[tuple[str, str]] = field(default_factory=list)  # (stream, text)
    id: int = field(default_factory=lambda: next(_record_ids))

    @property
    def running(self) -> bool:
        return self.exit_code is None

    @property
    def duration(self) -> float | None:
        return None if self.finished is None else self.finished - self.started