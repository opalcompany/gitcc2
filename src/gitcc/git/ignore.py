"""Ignore rules: the exact line to write and how to append it. See CLAUDE.md §4.4.

Patterns for "this folder" / "this file" are anchored to the repository root with a
leading "/" so they match only the chosen path; "every folder / everything with this
name" (owner, 2026-12-08: ignoring one .venv should be able to ignore them all) has
no slash before the name, so git applies it at any level. Characters with a meaning
in gitignore are escaped. Appending never rewrites or reorders existing lines.
"""

from __future__ import annotations

import enum
import os
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .models import IGNORED_GLOBAL, IGNORED_LOCAL, IGNORED_SHARED

_SPECIAL = set("\\#!*?[")


class IgnoreWhat(enum.Enum):
    FOLDER = "folder"
    FILE = "file"
    ANY_FOLDER = "any-folder"  # every folder with this name, anywhere: "name/"
    ANY_NAME = "any-name"  # every file or folder with this name, anywhere: "name"
    EXTENSION = "extension"


def ignore_choices(path: str, is_folder: bool) -> list[IgnoreWhat]:
    """What the Ignore… dialog offers, the narrowest first (the default): a folder,
    or every folder of its name; a file, everything of its name, or its extension."""
    if is_folder:
        return [IgnoreWhat.FOLDER, IgnoreWhat.ANY_FOLDER]
    choices = [IgnoreWhat.FILE, IgnoreWhat.ANY_NAME]
    if extension(path):
        choices.append(IgnoreWhat.EXTENSION)
    return choices


def escape_pattern(text: str) -> str:
    """Escape gitignore specials so the text matches literally. Trailing spaces
    would be stripped by git, leading ones are kept but escaped for clarity."""
    escaped = "".join(f"\\{ch}" if ch in _SPECIAL else ch for ch in text)
    stripped = escaped.rstrip(" ")
    trailing = len(escaped) - len(stripped)
    escaped = stripped + "\\ " * trailing
    leading = len(escaped) - len(escaped.lstrip(" "))
    return "\\ " * leading + escaped[leading:]


def extension(path: str) -> str | None:
    """"src/app.min.js" -> ".js"; None for names without one (or dotfiles)."""
    suffix = PurePosixPath(path).suffix
    return suffix or None


def ignore_line(what: IgnoreWhat, path: str) -> str:
    path = path.rstrip("/")
    if what is IgnoreWhat.FOLDER:
        return f"/{escape_pattern(path)}/"
    if what is IgnoreWhat.FILE:
        return f"/{escape_pattern(path)}"
    name = PurePosixPath(path).name
    if what is IgnoreWhat.ANY_FOLDER:
        return f"{escape_pattern(name)}/"  # a trailing slash alone does not anchor
    if what is IgnoreWhat.ANY_NAME:
        return escape_pattern(name)
    ext = extension(path)
    if ext is None:
        raise ValueError(f"{path} has no extension")
    return f"*{escape_pattern(ext)}"


def write_problem(file: Path) -> str | None:
    """Why gitcc will not append to `file`, or None. A symbolic link is refused: a
    cloned repository's .gitignore could point anywhere (~/.bashrc), and "Ignore…"
    would write there (found 2026-12-08 with Ignore in every project of a group)."""
    if file.is_symlink():
        return f"{file.name} is a symbolic link: gitcc does not write through it"
    if file.exists() and not file.is_file():
        return f"{file.name} is not a file"
    return None


def append_line(file: Path, line: str) -> bool:
    """Append `line` to `file` (created if missing). Returns False, writing
    nothing, if an identical line is already there. ValueError for a file gitcc
    does not write to (write_problem)."""
    if (problem := write_problem(file)) is not None:
        raise ValueError(problem)
    try:
        data = file.read_bytes()
    except FileNotFoundError:
        data = b""
    encoded = line.encode("utf-8")
    if encoded in data.splitlines():
        return False
    file.parent.mkdir(parents=True, exist_ok=True)
    # O_NOFOLLOW: a link put in its place after write_problem looked (a pull, a
    # switch, another program) is refused by the system itself, not followed
    # (security audit 2026-12-21; check-then-open race of the 2026-12-14 review).
    # O_NONBLOCK: a pipe put there fails at once instead of hanging the window.
    try:
        fd = os.open(file, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o666)
    except OSError as exc:
        if file.is_symlink():
            raise ValueError(f"{file.name} is a symbolic link: gitcc does not write through it") from exc
        raise
    with os.fdopen(fd, "ab") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise ValueError(f"{file.name} is not a file")
        if data and not data.endswith(b"\n"):
            fh.write(b"\n")
        fh.write(encoded + b"\n")
    return True


@dataclass(frozen=True)
class GroupIgnore:
    """What "Ignore…, in every project" did, by project label."""
    written: tuple[str, ...]
    already: tuple[str, ...]  # the line was there: nothing written
    failed: tuple[tuple[str, str], ...]  # (label, reason): writing failed after the checks


def append_everywhere(targets: dict[str, Path], line: str) -> GroupIgnore:
    """Ignore… in every project of a linked group (owner, 2026-12-08): the same line
    into each project's file. Every file is checked first and nothing is written if
    one is refused (ValueError naming the projects); a write that fails afterwards
    (disk full, permissions) is reported per project, the others keep the line."""
    refused = [f"{label}: {problem}" for label, file in targets.items()
               if (problem := write_problem(file)) is not None]
    if refused:
        raise ValueError("Nothing was written. " + "; ".join(refused))
    written, already, failed = [], [], []
    for label, file in targets.items():
        try:
            (written if append_line(file, line) else already).append(label)
        except (OSError, ValueError) as exc:
            failed.append((label, getattr(exc, "strerror", None) or str(exc)))
    return GroupIgnore(tuple(written), tuple(already), tuple(failed))


def _same(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except (OSError, RuntimeError):
        return a == b


def ignore_scope(rule_file: Path, root: Path, exclude: Path) -> str:
    """Where the rule that ignores a file is (owner, 2026-12-19; the Workspace's
    exl · ign · exg boxes): the repository's `info/exclude` (this copy only), a
    `.gitignore` of the work tree outside `.git` (everyone), else the user's global
    excludes file (`core.excludesFile`, every repository; also when it is called
    `.gitignore` but lives elsewhere, e.g. `~/.gitignore`). `rule_file` absolute."""
    if _same(rule_file, exclude):
        return IGNORED_LOCAL
    try:
        inside = rule_file.resolve().relative_to(root.resolve())
    except (OSError, RuntimeError, ValueError):
        return IGNORED_GLOBAL
    if rule_file.name == ".gitignore" and inside.parts[:1] != (".git",):
        return IGNORED_SHARED
    return IGNORED_GLOBAL
