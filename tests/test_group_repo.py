"""Group mode, phase 1 (logic): the group facade of the Commit page — group paths
split per project, the combined state, the `Group-Commit:` trailer, the check before
committing, the group commit and its undo (full spec §9 "Group mode"). No display."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from conftest import commit_file, git
from gitcc.git import group_repo
from gitcc.git.group_repo import GroupRepo
from gitcc.git.repo import Repo
from gitcc.git.repo_set import Status
from gitcc.git.runner import GitRunner
from test_repo_set import make_project


def run(coro):
    return asyncio.run(coro)


def test_labels_and_split_paths():
    """Each project is a top-level folder of the group tree, labelled by its folder
    name, with its parent folders in brackets when two have the same name; group
    paths go to the right project, "." to every project, a project's own folder is
    "." in it."""
    labels = group_repo.labels_for([Path("/w/api"), Path("/x/site"), Path("/y/site")])
    assert labels == ["api", "site (x)", "site (y)"]
    split = group_repo.split_paths([".", "api/", "api/src/a.py", "site (x)/b.md", "site (y)/"], labels)
    assert split == {"api": [".", ".", "src/a.py"], "site (x)": [".", "b.md"], "site (y)": [".", "."]}
    with pytest.raises(ValueError):
        group_repo.split_paths(["other/file"], labels)


def test_labels_never_collide_or_nest():
    """Milestone 24 audit, H2: two projects /home/u/work/site and /mnt/backup/work/site
    got the same label "work/site" (every action went to the first), and projects
    /p/x and /a/x/site gave labels "x" and "x/site", so a file "site" of project x
    was routed to the other project. Labels are now unique, without "/", and a
    path's first segment names exactly one project."""
    labels = group_repo.labels_for([Path("/home/u/work/site"), Path("/mnt/backup/work/site"), Path("/p/x"),
                                    Path("/a/x/site")])
    assert len(set(labels)) == 4 and not any("/" in label for label in labels)
    assert labels[2] == "x"
    assert group_repo.split_paths(["x/site"], labels) == {"x": ["site"]}
    group_repo.check_labels(labels)
    with pytest.raises(ValueError):
        group_repo.check_labels(["x", "x/site"])
    with pytest.raises(ValueError):
        group_repo.check_labels(["site", "site"])


def test_per_project_totals_keep_every_project():
    """The Commit page's totals are per project, never summed, and a project without
    changes is listed too (it shows "–")."""
    from gitcc.git.models import FileChange
    changes = [FileChange("api/a.py", "M", ".", "ordinary"),
               FileChange("x/site/b.md", ".", "M", "ordinary")]
    split = group_repo.per_project(changes, ["api", "x/site", "web"])
    assert list(split) == ["api", "x/site", "web"]
    assert [c.path for c in split["x/site"]] == ["x/site/b.md"] and split["web"] == []


def test_trailer_round_trip():
    """The trailer is the last line, after a blank line, with only a random id (no
    group or project name goes into the shared history)."""
    text = group_repo.with_trailer("Fix login\n\nDetails.\n", "7f3a9c2e")
    assert text == "Fix login\n\nDetails.\n\nGroup-Commit: 7f3a9c2e\n"
    assert group_repo.trailer_id(text) == "7f3a9c2e"
    assert group_repo.trailer_id("Fix login") is None
    assert len(group_repo.new_group_commit_id()) == 8


async def _group(paths: list[Path], branch: str, identity) -> GroupRepo:
    repos = []
    for path in paths:
        repo = await Repo.open(GitRunner(), path)
        await repo.refresh()
        repos.append(repo)
    group = GroupRepo("Work", branch, identity, repos)
    await group.refresh()
    return group


def test_refresh_requests_run_one_refresh_and_keep_the_task(tmp_path):
    """Requests before the refresh starts are covered by it; requests while it runs
    queue exactly one more; never a second task at the same time. The running
    refresh is held by the group: asyncio keeps only a weak reference to a task, so
    an unheld one could vanish before it ends and the pages would show an old state
    (code review, 2026-12-07)."""
    a, b = make_project(tmp_path, "a"), make_project(tmp_path, "b")

    async def scenario():
        group = await _group([a, b], "main", None)
        calls = []
        real = group.refresh

        async def counting():
            calls.append(1)
            if len(calls) == 1:  # changes made while the first refresh runs
                group.request_refresh()
                group.request_refresh()
                assert group._refresh_task is task  # no second task meanwhile
            return await real()

        group.refresh = counting
        group.request_refresh()
        task = group._refresh_task
        group.request_refresh()  # before it started: covered by the first refresh
        assert group._refresh_task is task
        await task
        assert len(calls) == 2  # the first, then one for the requests made during it
        assert not group._refreshing

    run(scenario())


def test_combined_state_and_checks(tmp_path):
    """The Commit page sees every project's changes under its label and the group's
    identity; the group commit is refused, before anything runs, when nothing is
    staged or a project with staged files is not on the group's branch (rule E)."""
    a, b = make_project(tmp_path, "a"), make_project(tmp_path, "b")
    (a / "README.md").write_text("changed\n")
    (b / "new.txt").write_text("new\n")

    async def scenario():
        group = await _group([a, b], "main", ("Mario", "m@x.it"))
        paths = sorted(c.path for c in group.state.status.changes)
        assert paths == ["a/README.md", "b/new.txt"]
        assert group.state.identity.name.value == "Mario" and group.state.head.head == "main"
        assert group.problems() == ["Tick the files you want to commit."]
        with pytest.raises(ValueError, match="Tick the files"):
            await group.commit("Fix")
        git(b, "switch", "-q", "-c", "elsewhere")
        await group.stage(["b/new.txt"])
        await group.refresh()
        assert group.state.head.head is None  # not all on the group's branch
        assert any("b is on elsewhere" in p for p in group.problems())
        with pytest.raises(ValueError, match="align the group"):
            await group.commit("Fix")

    run(scenario())
    assert git(b, "log", "--format=%s") == "Initial commit\n"  # nothing was committed


def test_group_commit_and_undo(tmp_path):
    """One message, one commit per project with staged files, the same trailer in
    each; a project whose identity differs gets the group's first (rule F); a project
    with nothing staged is skipped. Undo removes the commit in every project, all or
    none, and gives back the message without the trailer."""
    a, b, c = (make_project(tmp_path, n) for n in ("a", "b", "c"))
    git(b, "config", "user.name", "Somebody Else")
    (a / "README.md").write_text("changed\n")
    (b / "README.md").write_text("changed too\n")

    async def scenario():
        group = await _group([a, b, c], "main", ("Mario", "m@x.it"))
        assert group.identity_mismatches() == []  # nothing staged yet
        await group.stage(["a/README.md", "b/README.md"])
        await group.refresh()
        assert sorted(group.identity_mismatches()) == ["a", "b"]  # Alice / Somebody Else
        commit_id, results = await group.commit("Fix login")
        assert [(r.project, r.status) for r in results] == [
            ("a", Status.DONE), ("b", Status.DONE), ("c", Status.SKIPPED)]
        for clone in (a, b):
            body = git(clone, "log", "-1", "--format=%B")
            assert group_repo.trailer_id(body) == commit_id and body.startswith("Fix login")
            assert git(clone, "log", "-1", "--format=%an <%ae>").strip() == "Mario <m@x.it>"
        assert git(c, "log", "--format=%s") == "Initial commit\n"
        message = await group.undo(commit_id)
        assert message == "Fix login"
        return commit_id

    run(scenario())
    for clone in (a, b):
        assert git(clone, "log", "--format=%s") == "Initial commit\n"
        assert git(clone, "diff", "--cached", "--name-only").strip() == "README.md"  # still staged


def test_group_undo_refused_when_pushed_somewhere(tmp_path):
    """If the group commit is already pushed in one project, Undo changes nothing in
    any project (all or none)."""
    a, b = make_project(tmp_path, "a"), make_project(tmp_path, "b")
    (a / "README.md").write_text("x\n")
    (b / "README.md").write_text("y\n")

    async def scenario():
        group = await _group([a, b], "main", ("Mario", "m@x.it"))
        await group.stage(["a/README.md", "b/README.md"])
        commit_id, _results = await group.commit("Fix")
        git(b, "push", "-q", "origin", "main")
        with pytest.raises(ValueError, match="pushed"):
            await group.undo(commit_id)

    run(scenario())
    for clone in (a, b):
        assert group_repo.trailer_id(git(clone, "log", "-1", "--format=%B")) is not None


def test_retry_failed_keeps_the_same_group_commit_id(tmp_path):
    """A group commit that failed in one project (here: another Git process holds its
    index) is not rolled back; Retry failed commits the rest with the same
    `Group-Commit:` id, so Undo still finds both halves together. A made-up id is
    refused."""
    a, b = make_project(tmp_path, "a"), make_project(tmp_path, "b")
    (a / "README.md").write_text("x\n")
    (b / "README.md").write_text("y\n")
    lock = b / ".git" / "index.lock"

    async def scenario():
        group = await _group([a, b], "main", ("Mario", "m@x.it"))
        await group.stage(["a/README.md", "b/README.md"])
        lock.write_text("")
        commit_id, results = await group.commit("Fix")
        assert [(r.project, r.status) for r in results] == [("a", Status.DONE), ("b", Status.FAILED)]
        lock.unlink()
        with pytest.raises(ValueError, match="Not a group commit id"):
            await group.commit("Fix", "--all")
        again, results = await group.commit("Fix", commit_id)
        assert again == commit_id
        assert [(r.project, r.status) for r in results] == [("a", Status.SKIPPED), ("b", Status.DONE)]
        return commit_id

    commit_id = run(scenario())
    for clone in (a, b):
        assert group_repo.trailer_id(git(clone, "log", "-1", "--format=%B")) == commit_id


def test_recombine_follows_a_project_refreshed_alone(tmp_path):
    """When only one project refreshed (the open one, after an action of another page),
    the group's state follows it without running git in the others."""
    a, b = make_project(tmp_path, "a"), make_project(tmp_path, "b")

    async def scenario():
        group = await _group([a, b], "main", ("Mario", "m@x.it"))
        assert group.state.status.changes == ()
        (a / "README.md").write_text("changed\n")
        await group.member("a").refresh()
        seen = []
        group.connect("state-changed", lambda _g, state: seen.append(state))
        state = group.recombine()
        assert [c.path for c in state.status.changes] == ["a/README.md"] and seen == [state]

    run(scenario())


def test_discard_and_diff_are_split_per_project(tmp_path):
    """Discard and diff of group paths act in the right project only."""
    a, b = make_project(tmp_path, "a"), make_project(tmp_path, "b")
    (a / "README.md").write_text("changed a\n")
    (b / "README.md").write_text("changed b\n")
    commit_file(b, "other.txt", "o\n", "Other")

    async def scenario():
        group = await _group([a, b], "main", ("Mario", "m@x.it"))
        _staged, unstaged = await group.diff(["a/README.md"], [])
        assert "changed a" in unstaged and "changed b" not in unstaged
        _staged, both = await group.diff(["a/README.md", "b/README.md"], [])
        assert "### a" in both and "### b" in both
        from gitcc.git.discard import plan_discard
        plan = plan_discard(group.state.status.changes, "a/README.md", False)
        await group.discard(plan, delete_untracked=False)

    run(scenario())
    assert (a / "README.md").read_text() == "a\n"
    assert (b / "README.md").read_text() == "changed b\n"
