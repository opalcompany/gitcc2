"""Tests for milestone 8: discard changes and path history."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from conftest import commit_file, git
from gitcc.git.discard import clean_args, plan_discard, restore_args
from gitcc.git.models import FileChange
from gitcc.git.repo import Repo
from gitcc.git.runner import GitRunner


def run(coro):
    return asyncio.run(coro)


async def open_repo(path: Path) -> Repo:
    repo = await Repo.open(GitRunner(), path)
    await repo.refresh()
    return repo


def test_plan_discard_sorts_files_by_what_happens():
    """The confirmation must name what happens to each file: modified files go
    back to HEAD, files added since HEAD are deleted, untracked files are separate
    (deleted only if ticked). Files outside the folder are never included, even
    with a similar name ("src" vs "src2").
    """
    changes = [
        FileChange("src/a.py", ".", "M", "ordinary"),
        FileChange("src/new.py", "A", ".", "ordinary"),
        FileChange("src/tmp.txt", "?", "?", "untracked"),
        FileChange("src/moved.py", "R", ".", "renamed", "old/moved.py"),
        FileChange("src2/b.py", ".", "M", "ordinary"),
        FileChange("src/build.o", "!", "!", "ignored"),
    ]
    plan = plan_discard(changes, "src", is_folder=True)
    assert plan.restored == ["src/a.py", "src/moved.py"]
    assert plan.deleted_new == ["src/new.py"]
    assert plan.untracked == ["src/tmp.txt"]
    # Exactly the files listed, never the folder (security review 2026-12-14, H2).
    assert plan.restore_paths == ["src/a.py", "src/moved.py", "src/new.py", "old/moved.py"]
    assert restore_args("/tmp/list") == ["restore", "--source=HEAD", "--staged", "--worktree",
                                         "--pathspec-from-file=/tmp/list", "--pathspec-file-nul"]
    assert clean_args(["src/tmp.txt"]) == ["clean", "-f", "--", "src/tmp.txt"]

    only_untracked = plan_discard(changes, "src/tmp.txt", is_folder=False)
    assert only_untracked.restore_paths == [] and only_untracked.untracked == ["src/tmp.txt"]


def test_discard_folder_keeps_untracked_unless_ticked(setup):
    """Discarding a folder restores its tracked files (staged and unstaged
    changes) to HEAD; an untracked file survives unless the user ticked it, and
    files outside the folder are not touched.
    """
    commit_file(setup.alice, "src/a.py", "original\n", "Add a")
    (setup.alice / "src/a.py").write_text("changed\n")
    git(setup.alice, "add", "--", "src/a.py")
    (setup.alice / "src/a.py").write_text("changed again\n")
    (setup.alice / "src/notes.txt").write_text("mine\n")
    (setup.alice / "README.md").write_text("outside\n")

    async def scenario():
        repo = await open_repo(setup.alice)
        plan = plan_discard(repo.state.status.changes, "src", is_folder=True)
        await repo.discard(plan, delete_untracked=False)
        assert (setup.alice / "src/a.py").read_text() == "original\n"
        assert (setup.alice / "src/notes.txt").exists()

        state = await repo.refresh()
        plan = plan_discard(state.status.changes, "src", is_folder=True)
        await repo.discard(plan, delete_untracked=True)
        assert not (setup.alice / "src/notes.txt").exists()

    run(scenario())
    assert (setup.alice / "README.md").read_text() == "outside\n"


def test_discard_restores_only_the_files_listed(setup):
    """Discard of a folder restores exactly the files the confirmation listed, never
    the folder: a file of that folder saved after the list was made (an editor's
    autosave while the dialog was open) keeps its change (security review
    2026-12-14, H2: it was reverted without being shown)."""
    commit_file(setup.alice, "src/a.py", "a\n", "Add a")
    commit_file(setup.alice, "src/b.py", "b\n", "Add b")
    (setup.alice / "src/a.py").write_text("a changed\n")

    async def scenario():
        repo = await open_repo(setup.alice)
        plan = plan_discard(repo.state.status.changes, "src", is_folder=True)
        assert plan.restored == ["src/a.py"]
        (setup.alice / "src/b.py").write_text("b saved later\n")  # after the list was shown
        await repo.discard(plan, delete_untracked=False)

    run(scenario())
    assert (setup.alice / "src/a.py").read_text() == "a\n"
    assert (setup.alice / "src/b.py").read_text() == "b saved later\n"


def test_discard_refused_without_commits(tmp_path):
    """In a repository with no commits there is nothing to go back to: discard
    refuses instead of deleting the staged new files.
    """
    work = tmp_path / "work"
    git(tmp_path, "init", "-q", str(work))
    (work / "a.txt").write_text("a\n")
    git(work, "add", "--", "a.txt")

    async def scenario():
        repo = await open_repo(work)
        plan = plan_discard(repo.state.status.changes, "a.txt", is_folder=False)
        with pytest.raises(ValueError, match="no commit yet"):
            await repo.discard(plan, delete_untracked=False)

    run(scenario())
    assert (work / "a.txt").exists()


def test_commit_path_diff_stays_in_the_path(setup):
    """A commit's change to one path (the Files page's History: one commit chosen)
    shows only that path, never the other files the commit touched."""
    commit_file(setup.alice, "docs/a.md", "one\n", "Docs one")
    (setup.alice / "docs" / "a.md").write_text("two\n")
    (setup.alice / "other.txt").write_text("x\n")
    git(setup.alice, "add", "--", "docs/a.md", "other.txt")
    git(setup.alice, "commit", "-q", "-m", "Docs two and other")
    oid = git(setup.alice, "rev-parse", "HEAD").strip()

    async def scenario():
        repo = await open_repo(setup.alice)
        return await repo.commit_path_diff(oid, "docs/")

    diff = run(scenario())
    assert "-one" in diff and "+two" in diff and "other.txt" not in diff
