"""Ignore rules: the exact line to write and how to append it. See CLAUDE.md §4.4.

Patterns for "this folder" / "this file" are anchored to the repository root with a
leading "/" so they match only the chosen path; "every folder / everything with this
name" (owner, 2026-12-08: ignoring one .venv should be able to ignore them all) has
no slash before the name, so git applies it at any level. Characters with a meaning
in gitignore are escaped. Appending never rewrites or reorders existing lines.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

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
    with file.open("ab") as fh:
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
