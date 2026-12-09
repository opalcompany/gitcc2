"""Per-project command history. See CLAUDE.md §4.9.

Stored as JSON lines in gitcc's data folder (datadir.py): `history/<name>-<key>.jsonl`
per repository, `history.jsonl` for commands run with no repository open. Owner's
rule (2026-12-04, milestone 24 audit M3): gitcc writes nothing outside its data
folder — not in the home folder, not inside a repository's .git (where a prepared
repository could point `.git/gitcc` at its work tree or a shared folder). Histories
of older versions in `<git-common-dir>/gitcc/history.jsonl` are read once and copied
(adopt_legacy), never deleted or written again.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path

from gitcc import config, datadir

from .models import Category, CommandRecord

def project_history_path(git_common_dir: Path) -> Path:
    """`<data>/history/<repository name>-<key>.jsonl`; the key is a hash of the
    repository's Git directory, so two repositories with the same name differ."""
    common = Path(os.path.abspath(git_common_dir))
    key = hashlib.sha256(os.fsencode(str(common))).hexdigest()[:12]
    owner = common.parent if common.name == ".git" else common
    name = re.sub(r"[^A-Za-z0-9._-]", "_", owner.name)[:40] or "repository"
    return datadir.path(datadir.HISTORY_FOLDER) / f"{name}-{key}.jsonl"


def legacy_history_path(git_common_dir: Path) -> Path:
    """Where versions before 2026-12-04 kept it (read only, adopt_legacy)."""
    return git_common_dir / "gitcc" / "history.jsonl"


def adopt_legacy(history: CommandHistory, legacy: Path) -> bool:
    """Copy an older version's history once into the data folder, when the new one
    does not exist yet. Only a regular file in a real folder (no symlink anywhere on
    the way from the Git directory): a prepared repository cannot make gitcc read
    another file. The old file is left as it is. True when copied."""
    if history.path.exists():
        return False
    try:
        folder_info = os.lstat(legacy.parent)
        file_info = os.lstat(legacy)
    except OSError:
        return False
    if not stat.S_ISDIR(folder_info.st_mode) or not stat.S_ISREG(file_info.st_mode):
        return False
    try:
        fd = os.open(legacy, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
    except OSError:
        return False
    history.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(history.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.writelines(line if line.endswith("\n") else line + "\n" for line in lines)
    return True


def global_history_path() -> Path:
    return datadir.path("history.jsonl")


def _truncate(lines: list[list[str]]) -> list[list[str]]:
    """Keep the first and last `console.history_keep_lines` lines of output."""
    keep = config.current()["console.history_keep_lines"]
    if len(lines) <= 2 * keep:
        return lines
    omitted = len(lines) - 2 * keep
    marker = ["info", f"… {omitted} lines omitted …"]
    return [*lines[:keep], marker, *lines[-keep:]]


# Their standard output quotes the commit's subject ("[main 1a2b3c4] Fix login"):
# never stored, as commit messages never are (§4.9; milestone 24 audit). The console
# still shows it while gitcc runs.
_NO_STDOUT = frozenset({"commit", "merge", "cherry-pick"})


def _subcommand(argv: list[str]) -> str | None:
    i = 1
    while i < len(argv):
        if argv[i] == "-c":
            i += 2
            continue
        if not argv[i].startswith("-"):
            return argv[i]
        i += 1
    return None


def record_to_dict(record: CommandRecord) -> dict:
    quiet = _subcommand(record.argv) in _NO_STDOUT
    return {
        "started": record.started,
        "finished": record.finished,
        "cwd": record.cwd,
        "argv": record.argv,
        "category": record.category.value,
        "exit_code": record.exit_code,
        "output": _truncate([list(item) for item in record.output if not (quiet and item[0] == "stdout")]),
    }


def dict_to_record(data: dict) -> CommandRecord:
    return CommandRecord(
        argv=list(data["argv"]),
        cwd=data.get("cwd", ""),
        category=Category(data.get("category", "action")),
        started=data["started"],
        finished=data.get("finished"),
        exit_code=data.get("exit_code"),
        output=[tuple(item) for item in data.get("output", [])],
    )


class CommandHistory:
    """Append-only JSONL history with simple rotation (one old file kept)."""

    def __init__(self, path: Path):
        self.path = path

    @property
    def _old_path(self) -> Path:
        return self.path.with_name(self.path.stem + ".1" + self.path.suffix)

    def load(self, limit: int = 500) -> list[CommandRecord]:
        """Last `limit` entries, oldest first. Corrupt lines are skipped."""
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                lines = fh.readlines()[-limit:]
        except FileNotFoundError:
            return []
        records = []
        for line in lines:
            try:
                records.append(dict_to_record(json.loads(line)))
            except (ValueError, KeyError, TypeError):
                continue
        return records

    def append(self, record: CommandRecord) -> None:
        """Only the user can read the history (folder 0700, file 0600): command
        output can name files, and hook output can quote their content."""
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        max_bytes = config.current()["console.history_max_mb"] * 1024 * 1024
        try:
            if self.path.stat().st_size > max_bytes:
                os.replace(self.path, self._old_path)
        except FileNotFoundError:
            pass
        line = json.dumps(record_to_dict(record), ensure_ascii=False)
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.fchmod(fd, 0o600)  # also for files written by older versions
        except OSError:
            pass  # e.g. a network share that does not support permissions
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()

    def clear(self) -> None:
        for path in (self.path, self._old_path):
            path.unlink(missing_ok=True)