"""A cherry-pick never replaces a file Git does not track (security review
2026-12-14, the low left open after H1; done 2026-12-16): `git cherry-pick` has no
--no-overwrite-ignore and replaces an ignored file (a local .env) without a word,
so gitcc compares the paths the commits write with the index and the disk first
(Repo.refuse_untracked_in_the_way), at the start and before Continue. Since M38
the cherry-pick is the commit window's Copy onto the branch you are on (a copy
onto another branch touches no file); the group cherry-pick went."""

from __future__ import annotations

import subprocess

import pytest

from conftest import commit_file, git
from gitcc.git.models import Operation
from test_branches import _topic, oid_of, open_repo, run


def _env_commit(repo) -> str:
    """On branch "topic": a commit that adds a committed .env; back on main, where
    .env is ignored (info/exclude) and a local one exists."""
    exists = bool(git(repo, "branch", "--list", "topic").strip())
    git(repo, "switch", "-q", *(() if exists else ("-c",)), "topic")
    commit_file(repo, ".env", "SECRET=committed\n", "Add env")
    git(repo, "switch", "-q", "main")
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "exclude").write_text(".env\n")
    return oid_of(repo, "Add env")


def test_pick_refused_when_it_would_replace_an_ignored_file(setup):
    """A commit that writes .env, with a local ignored .env on disk: nothing runs,
    the refusal names the file, and the local .env keeps its content. Plain git
    then shows why: it replaces the file without asking (skipped if a future git
    refuses by itself)."""
    oid = _env_commit(setup.alice)
    (setup.alice / ".env").write_text("SECRET=mine\n")
    head = git(setup.alice, "rev-parse", "HEAD")

    async def scenario():
        repo = await open_repo(setup.alice)
        with pytest.raises(ValueError, match=r"not tracked by Git .* \.env\.$"):
            await repo.cherry_pick([oid], True)

    run(scenario())
    assert (setup.alice / ".env").read_text() == "SECRET=mine\n"
    assert git(setup.alice, "rev-parse", "HEAD") == head
    assert not (setup.alice / ".git" / "CHERRY_PICK_HEAD").exists()
    try:
        subprocess.run(["git", "cherry-pick", oid], cwd=setup.alice, check=True, capture_output=True)
    except subprocess.CalledProcessError:
        pytest.skip("this git refuses by itself")
    assert (setup.alice / ".env").read_text() == "SECRET=committed\n"  # what gitcc prevents


def test_pick_without_a_file_in_the_way_still_runs(setup):
    """No local .env: the same commit is copied as before (the check refuses only
    what would be replaced)."""
    oid = _env_commit(setup.alice)

    async def scenario():
        repo = await open_repo(setup.alice)
        assert await repo.cherry_pick([oid], True) is True

    run(scenario())
    assert (setup.alice / ".env").read_text() == "SECRET=committed\n"


def test_continue_refused_when_a_waiting_commit_would_replace_an_ignored_file(setup):
    """A cherry-pick stopped on a conflict; meanwhile a local ignored .env appears
    where a commit still waiting writes. Continue refuses before git runs, the
    local file is kept, and the cherry-pick is still in progress (Abort or
    Continue after moving the file)."""
    oids = _topic(setup)
    env = _env_commit(setup.alice)

    async def scenario():
        repo = await open_repo(setup.alice)
        assert await repo.cherry_pick([oids["Notes y"], env], False) is False
        (setup.alice / "notes.txt").write_text("y\n")
        git(setup.alice, "add", "--", "notes.txt")
        (setup.alice / ".env").write_text("SECRET=mine\n")
        with pytest.raises(ValueError, match=r"\.env"):
            await repo.continue_cherry_pick()
        assert (await repo.refresh()).operation is Operation.CHERRY_PICK

    run(scenario())
    assert (setup.alice / ".env").read_text() == "SECRET=mine\n"

