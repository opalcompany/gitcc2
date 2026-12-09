"""The files of the Ignored and Unchanged kinds (full spec §9 "Commit page filters",
M20), and on the Files page the Deleted ones (M26): read only while their toggle is
on, again after every refresh, and mixed with the status so that every file of the
work tree is in exactly one kind. Used by the Commit page and the Files page.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence

from gitcc.git.models import FileChange
from gitcc.git.runner import GitError, explain
from gitcc.widgets import background
from gitcc.widgets.commit_filter import Kind

EXTRA_KINDS = (Kind.IGNORED, Kind.UNCHANGED, Kind.DELETED)  # DELETED: the Files page only (M26)
_READERS = {Kind.IGNORED: "ignored_files", Kind.UNCHANGED: "unchanged_files", Kind.DELETED: "deleted_files"}


class KindFiles:
    def __init__(self, on_read: Callable[[], None], on_error: Callable[[str], None]):
        """`on_read`: a kind's files arrived and differ from before (draw again).
        `on_error`: why a kind could not be listed (a toast)."""
        self._on_read, self._on_error = on_read, on_error
        self._repo = None
        self._files: dict[Kind, tuple[FileChange, ...]] = {}
        self._wanted: set[Kind] = set()
        self._token = {kind: 0 for kind in EXTRA_KINDS}

    def set_repo(self, repo) -> None:
        """Another repository (or group, or none): its files are read again."""
        self._repo = repo
        self._files = {}

    @property
    def read(self) -> set[Kind]:
        """The kinds whose files have arrived (their toggles show a count)."""
        return set(self._files)

    def load(self, kinds: Iterable[Kind]) -> None:
        """Read the files of `kinds` (the extra ones among them) now."""
        for kind in set(kinds) & set(EXTRA_KINDS):
            self._wanted.add(kind)
            if self._repo is not None:
                self._token[kind] += 1
                background.start(self._read(self._repo, kind, self._token[kind]))

    def forget(self, kinds: Iterable[Kind]) -> None:
        """Toggles turned off: their files are read again next time they are on (they
        may have changed meanwhile)."""
        for kind in kinds:
            self._wanted.discard(kind)
            self._files.pop(kind, None)

    def everything(self, status_changes: Sequence[FileChange], kinds: Iterable[Kind]) -> list[FileChange]:
        """The status plus the extra kinds of `kinds` read so far. They were read before
        this status: a path the status has now (edited, just staged) is shown as the
        status says (audit, low)."""
        result = list(status_changes)
        in_status = {c.path for c in result} | {c.orig_path for c in result if c.orig_path}
        for kind in EXTRA_KINDS:
            if kind in kinds:
                result += [c for c in self._files.get(kind, ()) if c.path not in in_status]
        return result

    async def _read(self, repo, kind: Kind, token: int) -> None:
        try:
            files = await getattr(repo, _READERS[kind])()
        except (GitError, ValueError) as exc:
            if token == self._token[kind] and repo is self._repo:
                self._on_error(f"Cannot list the {kind.value} files: {explain(exc)}")
            return
        if token != self._token[kind] or repo is not self._repo or kind not in self._wanted:
            return
        if self._files.get(kind) != files:
            self._files[kind] = files
            self._on_read()
