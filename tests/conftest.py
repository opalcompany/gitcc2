"""Fixtures: temporary bare 'remote' repository plus two clones (alice, bob) with
their own repo-level identities. See CLAUDE.md §6.

Everything runs offline in a temp dir, with the user's real git config isolated
(HOME and the global config point into the temp dir).
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from gitcc import datadir
from gitcc.git import urls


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