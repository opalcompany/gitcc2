"""Fixtures: temporary bare 'remote' repository plus two clones (alice, bob) with
their own repo-level identities. See CLAUDE.md §6.

Everything runs offline in a temp dir, with the user's real git config isolated
(HOME and the global config point into the temp dir).
"""

from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

import gitcc
from gitcc import datadir
from gitcc.git import urls

_STARTED: list[float] = []  # when the run started (pytest_sessionstart)


def pytest_sessionstart(session) -> None:
    _STARTED[:] = [time.time()]


def pytest_terminal_summary(terminalreporter, exitstatus, config) -> None:
    """At the end of every run, when it started and ended (owner, 2026-12-16: to
    tell which run a pasted result comes from); just above pytest's own last line
    ("n passed in …"), so `| tail -40` keeps it."""
    terminalreporter.write_sep("-", run_times(_STARTED[0] if _STARTED else time.time(), time.time()))


def run_times(started: float, ended: float) -> str:
    """"run started 2026-12-16 15:40:02, ended 15:44:31" (local time)."""
    return (f"run started {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(started))}, "
            f"ended {time.strftime('%H:%M:%S', time.localtime(ended))}")


def git(cwd: Path, *args: str) -> str:
    """Run git synchronously for test setup; returns stdout, raises on failure."""
    result = subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    )
    return result.stdout


def commit_file(repo: Path, path: str, content: str, message: str) -> None:
    file = repo / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(content)
    git(repo, "add", "--", path)
    git(repo, "commit", "-q", "-m", message)


SRC = Path(gitcc.__file__).parent  # the package the tests import, as the other scans
# Widgets split from window.py (refactoring R4): self-contained classes, scanned with it.
WINDOW_WIDGETS = ("layout_report.py", "console_status.py", "context_band.py")


def window_mixin_files() -> list[Path]:
    """window.py and the mixins split from it (refactoring R4, `gitcc/win/`): the
    files whose methods make up MainWindow."""
    return [SRC / "window.py", *sorted((SRC / "win").glob("*.py"))]


def window_files() -> list[Path]:
    """Every file holding code of the main window: the mixin files and the widgets
    split from window.py. Source scans that read "window.py" read all of them."""
    widgets = [SRC / "widgets" / name for name in WINDOW_WIDGETS]
    return window_mixin_files() + [path for path in widgets if path.exists()]


def window_source() -> str:
    return "\n".join(path.read_text(encoding="utf-8") for path in window_files())


def method_body(name: str) -> str:
    """The source of the main window's method `name`, in whichever file of
    window_files() it lives: from its `def` to the next method at the same level.
    Exactly one definition, else the test fails (a scan must never read the wrong one)."""
    import re
    found = []
    for path in window_files():
        source = path.read_text(encoding="utf-8")
        for match in re.finditer(rf"\n    (async )?def {name}\(", source):
            following = re.search(r"\n    (@|(async )?def )", source[match.start() + 1:])
            end = following.start() + match.start() + 1 if following else len(source)
            found.append(source[match.start():end])
    assert len(found) == 1, f"{name}: {len(found)} definitions"
    return found[0]


@dataclass
class Setup:
    remote: Path  # bare repository acting as the server (or the NAS)
    alice: Path
    bob: Path


@pytest.fixture(autouse=True)
def isolated_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / ".local/share"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / ".gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    (home / ".gitconfig").write_text("[init]\n\tdefaultBranch = main\n")


@pytest.fixture(autouse=True)
def isolated_gitcc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """gitcc's own data folder in the temp dir: no test ever writes into the real
    `data/` next to src/. https is allowed in the suite, where https URLs are just
    examples of a remote; the default (off) has its own tests, which turn it off."""
    monkeypatch.setenv(datadir.ENV, str(tmp_path / "gitcc-data"))
    monkeypatch.setattr(datadir, "_folder", None)
    urls.set_https_allowed(True)
    yield
    urls.set_https_allowed(False)


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))

    alice = tmp_path / "alice"
    git(tmp_path, "clone", "-q", str(remote), str(alice))
    git(alice, "config", "user.name", "Alice")
    git(alice, "config", "user.email", "alice@example.com")
    commit_file(alice, "README.md", "hello\n", "Initial commit")
    git(alice, "push", "-q", "-u", "origin", "main")

    bob = tmp_path / "bob"
    git(tmp_path, "clone", "-q", str(remote), str(bob))
    git(bob, "config", "user.name", "Bob")
    git(bob, "config", "user.email", "bob@example.com")
    return Setup(remote, alice, bob)