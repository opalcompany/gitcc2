"""Files that may hold secrets, checked before staging a whole folder. See CLAUDE.md
§4.4 ("Sensitive files warning") and `safety.sensitive_patterns` in §4.12.

Pure functions (no git call, no GTK). Staging: only untracked files are checked
(tracked ones are already in the history, this is about new files slipping in);
staging a single file is a deliberate choice and not checked. Pushing: every path
inside the outgoing commits is checked (CLAUDE.md §4.5), also files added and
deleted again, because the push sends them all.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from .models import FileChange


def is_folder_pathspec(path: str) -> bool:
    """The change tree passes folders as "src/" and the repository root as "."."""
    return path == "." or path.endswith("/")


def _inside(path: str, folder: str) -> bool:
    return folder == "." or path.startswith(folder)


def matches(path: str, patterns: Iterable[str]) -> bool:
    """`path` (repository-relative) matches a pattern by its file name or as a whole.
    Case-insensitive: "ID_RSA" or "Secrets.json" are just as risky."""
    name = PurePosixPath(path).name.lower()
    whole = path.lower()
    return any(fnmatchcase(name, p.lower()) or fnmatchcase(whole, p.lower()) for p in patterns)


def sensitive_files(changes: Sequence[FileChange], folders: Sequence[str],
                    patterns: Iterable[str]) -> list[str]:
    """Untracked files under `folders` (folder pathspecs) whose name matches."""
    patterns = list(patterns)
    return sorted(
        c.path for c in changes
        if c.is_untracked and any(_inside(c.path, f) for f in folders) and matches(c.path, patterns)
    )


def sensitive_paths(paths: Iterable[str], patterns: Iterable[str]) -> list[str]:
    """`paths` whose name matches, e.g. every path inside the commits of a push
    (tracked or not: once pushed, their content is on the remote)."""
    patterns = list(patterns)
    return sorted(p for p in paths if matches(p, patterns))


def stage_candidates(changes: Sequence[FileChange], folders: Sequence[str],
                     excluded: Iterable[str] = ()) -> list[str]:
    """Every changed or untracked file under `folders` except `excluded`: what
    `git add -- <folder>` would stage, minus the listed files. Never a nested
    repository (an untracked entry ending in "/"): `git add` would record it as a
    submodule, which gitcc does not handle (milestone 24 audit, M6)."""
    skip = set(excluded)
    return sorted(
        c.path for c in changes
        if c.kind != "ignored" and not (c.is_untracked and c.path.endswith("/"))
        and c.path not in skip and any(_inside(c.path, f) for f in folders)
    )


@dataclass(frozen=True)
class FolderStaging:
    """What staging some folders (and files) means, from a fresh status: always an
    explicit list, so a file that appeared after the status was read is never
    staged unseen (`git add -- folder/` would take it)."""

    risky: tuple[str, ...]  # new files matching the patterns (empty: no warning)
    everything: tuple[str, ...]  # every changed file under the folders, plus `paths` files
    without_risky: tuple[str, ...]  # the same without `risky`


def plan_folder_staging(changes: Sequence[FileChange], paths: Sequence[str],
                        patterns: Iterable[str] | None,
                        only: Callable[[FileChange], bool] | None = None) -> FolderStaging:
    """`paths`: folder pathspecs ("src/", ".") and single files; `patterns` None
    when the warning is turned off (`safety.warn_sensitive = false`). `only`: the
    Commit page's filter (M20): a folder stands for the files it shows, nothing else."""
    if only is not None:
        changes = [c for c in changes if only(c)]
    folders = [p for p in paths if is_folder_pathspec(p)]
    singles = [p for p in paths if not is_folder_pathspec(p)]
    risky = sensitive_files(changes, folders, patterns) if patterns is not None else []

    def files(excluded: Sequence[str]) -> tuple[str, ...]:
        return tuple(sorted({*stage_candidates(changes, folders, excluded), *singles}))

    return FolderStaging(tuple(risky), files(()), files(risky))

