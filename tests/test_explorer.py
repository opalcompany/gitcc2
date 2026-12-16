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
        await repo.use_version(await repo.use_version_plan(oid, "src/token.py"))
        await repo.use_version(await repo.use_version_plan("refs/heads/feature", "src/token.py"))
        with pytest.raises(ValueError):
            await repo.use_version_plan(oid, "src/")
        with pytest.raises(ValueError):
            await repo.use_version_plan("feature", "src/token.py")

    run(scenario())
    assert (setup.alice / "src" / "token.py").read_text() == "expired = now >= exp\n"
    assert "src/token.py" in git(setup.alice, "diff", "--cached", "--name-only").split()
    assert (setup.alice / "README.md").read_text() == "an uncommitted edit\n"  # other files untouched
    assert git(setup.alice, "rev-parse", "feature").strip() == oid


def test_use_this_version_says_what_is_lost(setup):
    """"Use this version…" on a file never committed (security review 2026-12-14,
    (c)): an untracked file and an ignored one (not in the status) are reported as
    such, so the dialog says their content cannot be recovered and the button is
    destructive; a tracked file with an edit is "changed", one without none; a file
    already equal to the version loses nothing."""
    from gitcc.git.file_versions import CHANGED, IGNORED, UNTRACKED
    oid = _feature(setup)
    git(setup.alice, "switch", "-q", "feature")
    commit_file(setup.alice, ".env", "FEATURE=1\n", "A .env on feature")
    feature = git(setup.alice, "rev-parse", "HEAD").strip()
    git(setup.alice, "switch", "-q", "main")
    (setup.alice / ".git" / "info" / "exclude").write_text(".env\n")
    (setup.alice / ".env").write_text("MINE=secret\n")  # ignored, never committed here
    (setup.alice / "src").mkdir(exist_ok=True)
    (setup.alice / "src" / "token.py").write_text("my own untracked draft\n")

    async def scenario():
        repo = await open_repo(setup.alice)
        untracked = await repo.use_version_plan(oid, "src/token.py")
        ignored = await repo.use_version_plan(feature, ".env")
        clean = await repo.use_version_plan(feature, "README.md")
        (setup.alice / "README.md").write_text("an edit\n")
        changed = await repo.use_version_plan(feature, "README.md")
        return untracked, ignored, clean, changed

    untracked, ignored, clean, changed = run(scenario())
    assert untracked.loss == UNTRACKED and not untracked.same
    assert ignored.loss == IGNORED and not ignored.same
    assert clean.loss is None and clean.same
    assert changed.loss == CHANGED and not changed.same


def test_use_this_version_refused_when_the_file_changed_or_is_not_there(setup):
    """The plan is read again right before replacing: a file saved after the dialog
    was shown is never replaced unseen (security review 2026-12-14, (c)). A commit
    that deleted the file (History) has no version to use: refused, instead of git
    deleting the file unasked ((f))."""
    oid = _feature(setup)
    git(setup.alice, "switch", "-q", "feature")
    git(setup.alice, "rm", "-q", "--", "src/token.py")
    git(setup.alice, "commit", "-q", "-m", "Remove token")
    deleting = git(setup.alice, "rev-parse", "HEAD").strip()
    git(setup.alice, "switch", "-q", "main")
    (setup.alice / "src").mkdir(exist_ok=True)
    (setup.alice / "src" / "token.py").write_text("draft one\n")

    async def scenario():
        repo = await open_repo(setup.alice)
        plan = await repo.use_version_plan(oid, "src/token.py")
        (setup.alice / "src" / "token.py").write_text("draft two, saved meanwhile\n")
        with pytest.raises(ValueError, match="changed since"):
            await repo.use_version(plan)
        with pytest.raises(ValueError, match="not in commit"):
            await repo.use_version_plan(deleting, "src/token.py")

    run(scenario())
    assert (setup.alice / "src" / "token.py").read_text() == "draft two, saved meanwhile\n"


def test_use_version_sentence_says_never_committed():
    """The dialog's words: a file never committed says it cannot be recovered; an
    uncommitted edit says it is lost; nothing lost says so."""
    from gitcc.git.file_versions import CHANGED, IGNORED, UNTRACKED, UseVersionPlan, use_version_sentence
    plan = UseVersionPlan("a" * 40, "x", "b" * 40, "c" * 40, None)
    assert "cannot be recovered" in use_version_sentence(UseVersionPlan("a" * 40, "x", "b" * 40, "c" * 40, IGNORED))
    assert "cannot be recovered" in use_version_sentence(UseVersionPlan("a" * 40, "x", "b" * 40, "c" * 40, UNTRACKED))
    assert "lost" in use_version_sentence(UseVersionPlan("a" * 40, "x", "b" * 40, "c" * 40, CHANGED))
    assert "lost" not in use_version_sentence(plan)
    same = UseVersionPlan("a" * 40, "x", "b" * 40, "b" * 40, IGNORED)
    assert "already this version" in use_version_sentence(same)
