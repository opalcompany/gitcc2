"""The explorer window's git layer (full spec §9 M24, approved by the owner
2026-12-04): one commit's details, the files of a commit, a file's stored content,
what differs between two commits, and "Copy file from <source> to <current>". All
read-only except the copy. No display."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from conftest import commit_file, git
from gitcc import config
from gitcc.git import parsers
from gitcc.git.repo import Repo
from gitcc.git.runner import GitRunner


def run(coro):
    return asyncio.run(coro)


async def open_repo(path: Path) -> Repo:
    repo = await Repo.open(GitRunner(), path)
    await repo.refresh()
    return repo


def _feature(setup) -> str:
    """On alice: branch "feature" with one commit (a two-line message), back on
    main. Returns its id."""
    git(setup.alice, "switch", "-q", "-c", "feature")
    (setup.alice / "src").mkdir()
    (setup.alice / "src" / "token.py").write_text("expired = now >= exp\n")
    git(setup.alice, "add", "--", "src/token.py")
    git(setup.alice, "commit", "-q", "-m", "Fix token check", "-m", "It expired one second early.")
    oid = git(setup.alice, "rev-parse", "HEAD").strip()
    git(setup.alice, "switch", "-q", "main")
    return oid


def test_commit_info_parsed():
    """The full message keeps its body (several lines); summary and body split."""
    data = b"a" * 40 + b"\x1faaaaaaa\x1fAnna\x1fanna@x\x1f100\x1f" + b"b" * 40 + b"\x1fFix\n\nLine 1\nLine 2\n\x00"
    info = parsers.parse_commit_info(data)
    assert (info.author, info.email, info.timestamp, info.parents) == ("Anna", "anna@x", 100, ("b" * 40,))
    assert (info.summary, info.body) == ("Fix", "Line 1\nLine 2")


def test_commit_details_files_and_content(setup):
    """A commit's details, every file at that commit (Browse), and a file's content
    as stored; ids must be full."""
    oid = _feature(setup)

    async def scenario():
        repo = await open_repo(setup.alice)
        info = await repo.commit_info(oid)
        files = await repo.tree_files(oid)
        content = await repo.file_content(oid, "src/token.py")
        with pytest.raises(ValueError):
            await repo.tree_files("HEAD")
        return info, files, content

    info, files, content = run(scenario())
    assert info.summary == "Fix token check" and info.body == "It expired one second early."
    assert set(files) == {"README.md", "src/token.py"}
    assert content.text == "expired = now >= exp\n" and not content.binary


def test_file_content_binary_and_large(setup):
    """A binary file and one above diff.max_chars are not shown as text: only their
    size is given."""
    (setup.alice / "logo.bin").write_bytes(b"PNG\x00\x01\x02")
    (setup.alice / "big.txt").write_text("x" * 50)
    git(setup.alice, "add", "--", "logo.bin", "big.txt")
    git(setup.alice, "commit", "-q", "-m", "Assets")
    oid = git(setup.alice, "rev-parse", "HEAD").strip()
    saved = config.current()
    config.set_current(config.Config({"diff.max_chars": 10}))
    try:
        async def scenario():
            repo = await open_repo(setup.alice)
            return await repo.file_content(oid, "logo.bin"), await repo.file_content(oid, "big.txt")

        binary, large = run(scenario())
    finally:
        config.set_current(saved)
    assert binary.text is None and binary.binary
    assert large.text is None and not large.binary and large.size == 50


def test_changes_between_two_commits(setup):
    """⇄ Other side: the files that differ between two commits."""
    oid = _feature(setup)
    main = git(setup.alice, "rev-parse", "main").strip()

    async def scenario():
        repo = await open_repo(setup.alice)
        return await repo.changes_between(main, oid)

    changes = run(scenario())
    assert [(c.path, c.letter) for c in changes.files] == [("src/token.py", "A")]


def test_use_this_version_from_another_branch(setup):
    """"Use this version…" (Files page, M26; the explorer's Copy file moved there):
    the version of that file at a commit, or on a branch given by its full ref,
    replaces the one in the work tree and is staged; the branch does not change; only
    one file at a time; a short name (which a tag of the same name could take) is
    refused."""
    oid = _feature(setup)
    (setup.alice / "README.md").write_text("an uncommitted edit\n")

    async def scenario():
        repo = await open_repo(setup.alice)
        await repo.use_version(oid, "src/token.py")
        await repo.use_version("refs/heads/feature", "src/token.py")
        with pytest.raises(ValueError):
            await repo.use_version(oid, "src/")
        with pytest.raises(ValueError):
            await repo.use_version("feature", "src/token.py")

    run(scenario())
    assert (setup.alice / "src" / "token.py").read_text() == "expired = now >= exp\n"
    assert "src/token.py" in git(setup.alice, "diff", "--cached", "--name-only").split()
    assert (setup.alice / "README.md").read_text() == "an uncommitted edit\n"  # other files untouched
    assert git(setup.alice, "rev-parse", "feature").strip() == oid
