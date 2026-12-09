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


def parse_ls_tree_blob(data: bytes) -> str | None:
    """git ls-tree -z <ref> -- <path>: "<mode> <type> <id>\\t<path>\\0", or nothing
    when the file is not there; the object id."""
    record = data.split(b"\0", 1)[0]
    if b"\t" not in record:
        return None
    fields = record.split(b"\t", 1)[0].split()
    return fields[2].decode() if len(fields) == 3 else None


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
