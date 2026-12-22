"""Where gitcc keeps its own files: config.toml, settings.json and the history of the
commands run with no repository open. See CLAUDE.md §4.12.

Never the home folder's ~/.config or ~/.local/share: by default the folder `data`
next to `src/` of the gitcc copy being run (the folder it was downloaded to; for an
installed copy, the current folder). The user can choose another folder (console bar):
the choice is a one-line file `data-folder.txt` in the default folder, read at start.
`GITCC_DATA_DIR` in the environment wins over both (the tests use it).

The folder is private (0700 when gitcc creates it, files 0600) and holds a
`.gitignore` with `*`: it sits inside the gitcc checkout, and its files (the list of
the user's repositories, command output) must never end up in a commit.

Owner's rule (2026-12-04, milestone 24 audit M3): gitcc writes nothing outside this
folder. The per-repository histories are in `history/` (git/history.py), temporary
files (commit messages, lists of files to stage) in `tmp/`, deleted right after use.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from pathlib import Path

ENV = "GITCC_DATA_DIR"
POINTER = "data-folder.txt"
# The files gitcc keeps here; copied when the user moves to another folder.
FILES = ("config.toml", "settings.json", "history.jsonl", "history.1.jsonl")
HISTORY_FOLDER = "history"  # one file per repository (git/history.py), copied too
PIPELINES_FOLDER = "pipelines"  # one file per repository (git/pipeline_store.py, M37), copied too
FOLDERS = (HISTORY_FOLDER, PIPELINES_FOLDER)
TEMP_FOLDER = "tmp"

_PACKAGE = Path(__file__).resolve().parent  # src/gitcc
_folder: Path | None = None


def program_folder() -> Path:
    """The folder gitcc was downloaded to: the parent of `src/` when run from a
    checkout (uv installs the project in editable mode, so the code runs from
    there); otherwise the current folder."""
    src = _PACKAGE.parent
    if src.name == "src" and (src.parent / "pyproject.toml").is_file():
        return src.parent
    return Path.cwd()


def default_folder() -> Path:
    return program_folder() / "data"


def chosen_folder() -> Path | None:
    """The folder named in the default folder's `data-folder.txt`, if any."""
    try:
        text = (default_folder() / POINTER).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    path = Path(text).expanduser() if text else None
    return path if path is not None and path.is_absolute() else None


def folder() -> Path:
    """The folder in use, decided once per run (a new choice applies at the next
    start, see choose())."""
    global _folder
    if _folder is None:
        env = os.environ.get(ENV)
        _folder = Path(env).expanduser() if env else (chosen_folder() or default_folder())
    return _folder


def path(name: str) -> Path:
    """A file in the folder in use (created at start by main, see ensure())."""
    return folder() / name


def repository_file(folder_name: str, git_common_dir: Path, suffix: str) -> Path:
    """`<data>/<folder_name>/<repository name>-<key><suffix>`: one file per
    repository (command history, pipelines). The key is a hash of the repository's
    Git directory, so two repositories with the same name differ; the name only
    helps the user find the file."""
    common = Path(os.path.abspath(git_common_dir))
    key = hashlib.sha256(os.fsencode(str(common))).hexdigest()[:12]
    owner = common.parent if common.name == ".git" else common
    name = re.sub(r"[^A-Za-z0-9._-]", "_", owner.name)[:40] or "repository"
    return path(folder_name) / f"{name}-{key}{suffix}"


def temp_folder() -> Path:
    """`tmp/` in the folder in use, private: where gitcc writes the temporary files
    git reads (`git commit -F`, `--pathspec-from-file`), never the system's /tmp."""
    tmp = folder() / TEMP_FOLDER
    tmp.mkdir(mode=0o700, parents=True, exist_ok=True)
    return tmp


def ensure(target: Path) -> None:
    """Create `target` if needed: 0700 when gitcc creates it (the default folder is
    gitcc's own and is tightened if it exists; a folder the user chose keeps its
    permissions), with a `.gitignore` that ignores everything in it."""
    created = not target.exists()
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    if created or target == default_folder():
        os.chmod(target, 0o700)
    ignore = target / ".gitignore"
    if not ignore.exists():
        ignore.write_text("# gitcc's own files (settings, command history): never commit them.\n*\n",
                          encoding="utf-8")


def private_file(file: Path) -> None:
    """Only the user may read `file` (settings, history, configuration)."""
    try:
        os.chmod(file, 0o600)
    except OSError:
        pass


def choose(target: Path | None) -> list[str]:
    """Use `target` from the next start (None: the default folder again). The files
    of the folder in use are copied there when it has none of its own (never
    overwritten, never deleted here). Returns the names of the copied files."""
    default = default_folder()
    new = default if target is None else target.expanduser().absolute()
    ensure(new)
    copied = []
    for name in FILES:
        source, dest = folder() / name, new / name
        if source.is_file() and not dest.exists() and source != dest:
            shutil.copy2(source, dest)
            private_file(dest)
            copied.append(name)
    for name in FOLDERS:
        source, dest = folder() / name, new / name
        if source.is_dir() and not dest.exists() and source != dest:
            shutil.copytree(source, dest, symlinks=False)
            os.chmod(dest, 0o700)
            for file in dest.iterdir():
                private_file(file)
            copied.append(name)
    ensure(default)
    pointer = default / POINTER
    if new == default:
        pointer.unlink(missing_ok=True)
    else:
        pointer.write_text(f"{new}\n", encoding="utf-8")
        private_file(pointer)
    return copied


def shown(target: Path) -> str:
    """`target` with the home folder written as ~, for the console bar."""
    home = Path.home()
    try:
        return "~/" + str(target.relative_to(home))
    except ValueError:
        return str(target)
