"""The versions of one file on every branch (Files page, Versions tab; full spec §9
M26, approved 2026-12-07): the file on disk, the current branch's last commit, every
other local branch, every remote branch. Compared by object id (`ls-tree`,
`hash-object --no-filters`): nothing is read but the ids, nothing is written. Also
the file's history (History tab): the commits that changed it, with their branches.

Pure (no git): Repo.file_versions runs the commands, the page shows the rows.
"""

from __future__ import annotations

from dataclasses import dataclass

from .models import CompareCommit

DISK, HEAD, LOCAL, REMOTE = "disk", "head", "local", "remote"


@dataclass(frozen=True)
class FileVersion:
    name: str  # "develop", "origin/develop"; the current branch's name for disk and head
    kind: str  # DISK, HEAD, LOCAL, REMOTE
    ref: str | None  # full refname ("refs/heads/x", "refs/remotes/o/x"), "HEAD"; None on disk
    blob: str | None  # object id of the file there; None: not there
    remote: str | None = None  # REMOTE: its remote, for grouping
    commits_there: int = 0  # commits of that branch changing the file that HEAD lacks
    link: bool = False  # DISK: a symbolic link (not hashed: git would follow it)


@dataclass(frozen=True)
class FileVersions:
    path: str
    disk: FileVersion
    head: FileVersion
    branches: tuple[FileVersion, ...]  # local ones first, then remote ones by remote

    @property
    def rows(self) -> tuple[FileVersion, ...]:
        """The Versions list: on disk, the last commit when it differs, then the
        branches (owner, 2026-12-07: telling the two apart matters)."""
        head = (self.head,) if self.head.blob != self.disk.blob or self.disk.link else ()
        return (self.disk, *head, *self.branches)


@dataclass(frozen=True)
class HistoryEntry:
    """A commit that changed the file (Files page, History; M26)."""

    commit: CompareCommit
    path: str  # the file's name in that commit (--follow: an older name before a rename)
    branches: tuple[str, ...] = ()  # All branches: the branches that contain it
    on_current: bool = True  # in the current branch's history


@dataclass(frozen=True)
class FileHistory:
    path: str
    all_branches: bool
    entries: tuple[HistoryEntry, ...]
    truncated: bool = False  # more than MAX_HISTORY commits


# What "Use this version…" throws away (security review 2026-12-14, (c)).
CHANGED, UNTRACKED, IGNORED = "changed", "untracked", "ignored"


@dataclass(frozen=True)
class UseVersionPlan:
    """"Use this version…" read before asking (Repo.use_version_plan): the commit
    the version comes from, what the file on disk is now and what replacing it
    loses. Repo.use_version reads it again and refuses if anything differs."""

    source_oid: str
    path: str
    blob: str  # the file's object id in the source
    disk: str | None  # the file on disk now: object id, "link:<target>", None when absent
    loss: str | None  # CHANGED, UNTRACKED, IGNORED, or None: nothing that is not in a commit

    @property
    def same(self) -> bool:
        """The file on disk is already exactly this version."""
        return self.disk == self.blob


def use_version_loss(tracked: bool, on_disk: bool, changed: bool, untracked: bool) -> str | None:
    """What replacing the file loses for good. A tracked file loses its uncommitted
    changes (staged ones too); a file Git does not track was never committed: its
    content exists nowhere else (untracked when the status lists it, else ignored)."""
    if tracked:
        return CHANGED if changed else None
    if not on_disk:
        return None
    return UNTRACKED if untracked else IGNORED


def use_version_sentence(plan: UseVersionPlan) -> str:
    """The dialog's sentence for what is lost (said in words, never only by the
    button's color)."""
    if plan.same:
        return "The file on disk is already this version: nothing of yours is lost."
    if plan.loss == CHANGED:
        return "Your uncommitted changes to this file are lost for good."
    if plan.loss == UNTRACKED:
        return ("The file on disk is untracked: it was never committed, so its content "
                "cannot be recovered once replaced.")
    if plan.loss == IGNORED:
        return ("The file on disk is ignored by Git: it was never committed, so its content "
                "cannot be recovered once replaced.")
    return "The file on disk has no uncommitted changes: its last version stays in the history."


def parse_ls_tree_blob(data: bytes) -> str | None:
    """git ls-tree -z <ref> -- <path>: "<mode> <type> <id>\\t<path>\\0", or nothing
    when the file is not there; the object id. Only a file (blob): where the path is
    a folder (tree) or a submodule (commit) in that commit there is no version of
    the file, and "Use this version…" would bring back the whole folder in its place
    (security audit 2026-12-21)."""
    record = data.split(b"\0", 1)[0]
    if b"\t" not in record:
        return None
    fields = record.split(b"\t", 1)[0].split()
    return fields[2].decode() if len(fields) == 3 and fields[1] == b"blob" else None


def version_words(version: FileVersion, versions: FileVersions) -> str:
    """What a row says about the file there."""
    disk, head = versions.disk, versions.head
    if version.kind == DISK:
        if version.link:
            return "on disk, a symbolic link"
        return "on disk, your version" if version.blob else "deleted on disk, not committed yet"
    if version.blob is None:
        return "file not there" if version.kind != HEAD else "last commit · not in it yet"
    if version.kind == HEAD:
        return "last commit · differs from disk"
    if version.blob == disk.blob:
        return "same as on disk"
    if version.blob == head.blob:
        return "same as your last commit"
    n = version.commits_there
    return f"different · {n} commit{'s' if n != 1 else ''} there" if n else "different"
