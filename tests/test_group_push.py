"""Group mode, phase 2: the group push (full spec §9 "Group mode", mockup M17). One push
per project to the same remote name; each project's checks of CLAUDE.md §3 run right
before its push, and a project that fails them stops alone. No display."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from conftest import commit_file, git
from gitcc.git import group_push
from gitcc.git.group_repo import GroupRepo
from gitcc.git.repo import Repo
from gitcc.git.repo_set import Status
from gitcc.git.runner import GitRunner
from test_repo_set import make_project


def run(coro):
    return asyncio.run(coro)


async def _group(paths: list[Path], branch: str = "main") -> GroupRepo:
    repos = []
    for path in paths:
        repo = await Repo.open(GitRunner(), path)
        await repo.refresh()
        repos.append(repo)
    group = GroupRepo("Work", branch, ("Mario", "m@x.it"), repos)
    await group.refresh()
    return group


def heads(bare: Path) -> str:
    return git(bare, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads")


def test_only_common_remotes_are_offered(tmp_path):
    """A group always pushes to the same remote name in every project: a remote that
    one project lacks is not offered (and says which project lacks it), and choosing
    it anyway is refused."""
    a, b = make_project(tmp_path, "a"), make_project(tmp_path, "b")
    git(tmp_path, "init", "-q", "--bare", str(tmp_path / "nas.git"))
    git(b, "remote", "add", "nas", str(tmp_path / "nas.git"))

    async def scenario():
        group = await _group([a, b])
        choice = group.remote_choice()
        assert choice.common == ("origin",) and choice.missing == (("nas", ("a",)),)
        assert group.remote == "origin"
        with pytest.raises(ValueError, match="missing in a"):
            group.select_remote("nas")
        assert group.remote == "origin"

    run(scenario())


def test_group_push_sends_only_the_listed_branch(tmp_path):
    """Each project pushes exactly the group's branch to the chosen remote: another
    local branch with commits never arrives; a project with nothing to push is
    skipped and its remote is untouched."""
    a, b, c = (make_project(tmp_path, n) for n in ("a", "b", "c"))
    commit_file(a, "a.txt", "a\n", "Work in a")
    commit_file(b, "b.txt", "b\n", "Work in b")
    git(b, "switch", "-q", "-c", "secret")
    commit_file(b, "secret.txt", "s\n", "Private")
    git(b, "switch", "-q", "main")
    before_c = heads(tmp_path / "c.git")

    async def scenario():
        group = await _group([a, b, c])
        items = await group.push_items()
        assert [(i.label, i.will_push, i.count) for i in items] == [("a", True, 1), ("b", True, 1), ("c", False, 0)]
        assert "b.txt" in items[1].plan.sent_paths and "secret.txt" not in items[1].plan.sent_paths
        results = await group.push(items)
        assert [(r.project, r.status) for r in results] == [
            ("a", Status.DONE), ("b", Status.DONE), ("c", Status.SKIPPED)]

    run(scenario())
    for name in ("a", "b"):
        bare = tmp_path / f"{name}.git"
        assert git(bare, "for-each-ref", "--format=%(refname)", "refs/heads") == "refs/heads/main\n"
        assert heads(bare).split()[1] == git(tmp_path / name, "rev-parse", "main").strip()
    assert heads(tmp_path / "c.git") == before_c


def test_a_changed_tip_or_url_stops_that_project_only(tmp_path):
    """After the list was shown: a new commit in one project, a changed push URL in
    another. Those two are not pushed (their remotes are untouched); the third
    project, unchanged, is pushed (not atomic, said per project)."""
    a, b, c = (make_project(tmp_path, n) for n in ("a", "b", "c"))
    for clone in (a, b, c):
        commit_file(clone, "work.txt", f"{clone.name}\n", "Work")
    git(tmp_path, "init", "-q", "--bare", str(tmp_path / "elsewhere.git"))
    before = {n: heads(tmp_path / f"{n}.git") for n in ("a", "b")}

    async def scenario():
        group = await _group([a, b, c])
        items = await group.push_items()
        assert all(i.will_push for i in items)
        commit_file(a, "later.txt", "x\n", "Made after the list")
        git(b, "remote", "set-url", "--push", "origin", str(tmp_path / "elsewhere.git"))
        return await group.push(items)

    results = run(scenario())
    assert [(r.project, r.status) for r in results] == [
        ("a", Status.FAILED), ("b", Status.FAILED), ("c", Status.DONE)]
    assert "changed" in results[0].message and "push URLs" in results[1].message
    for name in ("a", "b"):
        assert heads(tmp_path / f"{name}.git") == before[name]
    assert heads(tmp_path / "elsewhere.git") == ""
    assert heads(tmp_path / "c.git").split()[1] == git(c, "rev-parse", "main").strip()


def test_a_project_off_the_group_branch_is_not_pushed(tmp_path):
    """Rule E: a project switched elsewhere (a terminal) is listed with the reason and
    not pushed; the planning is pure and needs no git for that."""
    a, b = make_project(tmp_path, "a"), make_project(tmp_path, "b")
    git(b, "switch", "-q", "-c", "other")
    commit_file(b, "o.txt", "o\n", "On another branch")
    before = heads(tmp_path / "b.git")

    async def scenario():
        group = await _group([a, b])
        items = await group.push_items()
        assert items[1].problem.startswith("on other, not on main")
        results = await group.push(items)
        assert results[1].status is Status.SKIPPED

    run(scenario())
    assert heads(tmp_path / "b.git") == before
    assert group_push.plan_project("x", None, "main", "origin").problem == "not read yet: refresh"
