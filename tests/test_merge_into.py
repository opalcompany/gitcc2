"""Merging into a branch without switching to it (M32 S1, Repo.merge_into, approved
2026-12-16): the destination moves, the work tree, the index and the current branch
never do, and anything unexpected refuses with nothing changed."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from conftest import commit_file, git
from gitcc.git import parsers
from gitcc.git.merge import Strategy, default_merge_message
from gitcc.git.repo import Repo
from gitcc.git.runner import GitRunner


def run(coro):
    return asyncio.run(coro)


async def open_repo(path: Path) -> Repo:
    repo = await Repo.open(GitRunner(), path)
    await repo.refresh()
    return repo


def rev(repo: Path, name: str) -> str:
    return git(repo, "rev-parse", name).strip()


def branches(alice: Path, develop_own: bool = False, conflict: bool = False) -> None:
    """develop and topic from main; topic has its own commit and is checked out,
    with an uncommitted edit; develop may have a commit of its own (touching the
    same file as topic when `conflict`)."""
    git(alice, "branch", "develop", "main")
    if develop_own:
        git(alice, "switch", "-q", "develop")
        commit_file(alice, "shared.txt" if conflict else "develop.txt", "develop\n", "Develop work")
    git(alice, "switch", "-q", "-c", "topic", "main")
    commit_file(alice, "shared.txt" if conflict else "topic.txt", "topic\n", "Topic work")
    (alice / "README.md").write_text("not committed\n")


def untouched(alice: Path, head: str) -> None:
    """The current branch, its commit and the uncommitted edit are as they were."""
    assert git(alice, "symbolic-ref", "--short", "HEAD").strip() == "topic"
    assert rev(alice, "HEAD") == head
    assert (alice / "README.md").read_text() == "not committed\n"
    assert git(alice, "status", "--porcelain").strip() == "M README.md"


def test_move_forward_without_switching(setup):
    """develop has nothing of its own: it moves up to topic; you stay on topic, your
    uncommitted edit stays (merge_blocked does not apply: no file is touched)."""
    alice = setup.alice
    branches(alice)
    head, old = rev(alice, "topic"), rev(alice, "develop")

    async def scenario():
        repo = await open_repo(alice)
        preview = await repo.merge_preview("topic", target="develop")
        assert preview.fast_forward and not preview.up_to_date and len(preview.commits) == 1
        return await repo.merge_into("topic", "develop", Strategy.FF_ONLY, old, head)

    outcome = run(scenario())
    assert rev(alice, "develop") == head
    assert outcome.brought == 1 and not outcome.merge_commit
    untouched(alice, head)


def test_merge_commit_without_switching(setup):
    """Both have commits: a merge commit with develop's old tip and topic as parents,
    git's own default message, both files in its tree; nothing else changes."""
    alice = setup.alice
    branches(alice, develop_own=True)
    head, old = rev(alice, "topic"), rev(alice, "develop")

    async def scenario():
        repo = await open_repo(alice)
        comparison = await repo.compare("topic", target="develop")
        assert len(comparison.source_commits) == 1 and len(comparison.current_commits) == 1
        return await repo.merge_into("topic", "develop", Strategy.MERGE_COMMIT, old, head)

    outcome = run(scenario())
    assert git(alice, "rev-parse", "develop^1", "develop^2").split() == [old, head]
    assert git(alice, "log", "-1", "--format=%s", "develop").strip() == "Merge branch 'topic' into develop"
    files = git(alice, "ls-tree", "--name-only", "develop").split()
    assert "topic.txt" in files and "develop.txt" in files
    assert outcome.brought == 1 and outcome.merge_commit
    untouched(alice, head)


def test_squash_without_switching(setup):
    """Pack: one new commit on develop with topic's changes and the message written
    in the window; only develop as parent; topic's commits stay only on topic."""
    alice = setup.alice
    branches(alice, develop_own=True)
    head, old = rev(alice, "topic"), rev(alice, "develop")

    async def scenario():
        repo = await open_repo(alice)
        with pytest.raises(ValueError, match="write a message"):
            await repo.merge_into("topic", "develop", Strategy.SQUASH, old, head, "  ")
        return await repo.merge_into("topic", "develop", Strategy.SQUASH, old, head, "Topic, packed")

    run(scenario())
    assert git(alice, "rev-parse", "develop^@").split() == [old]
    assert git(alice, "log", "-1", "--format=%s", "develop").strip() == "Topic, packed"
    assert "topic.txt" in git(alice, "ls-tree", "--name-only", "develop").split()
    assert head not in git(alice, "rev-list", "develop").split()  # topic's commit is not on develop
    untouched(alice, head)


def test_conflicts_are_never_left_half_done(setup):
    """With conflicts nothing can be resolved without the files on disk: refused,
    naming the files and saying to switch to develop; develop does not move."""
    alice = setup.alice
    branches(alice, develop_own=True, conflict=True)
    head, old = rev(alice, "topic"), rev(alice, "develop")

    async def scenario():
        repo = await open_repo(alice)
        preview = await repo.merge_preview("topic", target="develop")
        assert preview.conflicts == ("shared.txt",)
        with pytest.raises(ValueError, match="shared.txt. Switch to develop"):
            await repo.merge_into("topic", "develop", Strategy.MERGE_COMMIT, old, head)

    run(scenario())
    assert rev(alice, "develop") == old
    untouched(alice, head)


def test_refusals_change_nothing(setup, tmp_path):
    """Refused with nothing changed: the destination is the current branch now, an
    id changed since the dry run, develop is open in another worktree (its files
    there would stay behind), a fast-forward that is not one, source = destination."""
    alice = setup.alice
    branches(alice, develop_own=True)
    head, old = rev(alice, "topic"), rev(alice, "develop")

    async def scenario():
        repo = await open_repo(alice)
        with pytest.raises(ValueError, match="cannot just move forward"):
            await repo.merge_into("topic", "develop", Strategy.FF_ONLY, old, head)
        with pytest.raises(ValueError, match="changed since the dry run"):
            await repo.merge_into("topic", "develop", Strategy.MERGE_COMMIT, rev(alice, "main"), head)
        with pytest.raises(ValueError, match="into itself"):
            await repo.merge_into("topic", "topic", Strategy.MERGE_COMMIT, head, head)
        with pytest.raises(ValueError, match="current branch now"):
            await repo.merge_into("develop", "topic", Strategy.MERGE_COMMIT, head, old)
        git(alice, "worktree", "add", "-q", str(tmp_path / "other"), "develop")
        with pytest.raises(ValueError, match="another worktree"):
            await repo.merge_into("topic", "develop", Strategy.MERGE_COMMIT, old, head)

    run(scenario())
    assert rev(alice, "develop") == old
    untouched(alice, head)


def test_comparison_names_the_destination_commit(setup):
    """The comparison against a destination you are not on carries that branch's
    own commit (target_tip), the id merge_into checks; against the current branch,
    the current commit. Without it the window could move a branch from an id it
    never showed."""
    alice = setup.alice
    branches(alice, develop_own=True)

    async def scenario():
        repo = await open_repo(alice)
        into_develop = await repo.compare("topic", target="develop")
        into_current = await repo.compare("develop")
        return into_develop, into_current

    into_develop, into_current = run(scenario())
    assert into_develop.target_tip == rev(alice, "develop") and into_develop.tip == rev(alice, "topic")
    assert [c.summary for c in into_develop.current_commits] == ["Develop work"]
    assert into_current.target_tip == rev(alice, "topic")


def test_merge_commit_message_written_in_the_window(setup):
    """M33: the merge commit's message written in the window is the one git
    records, through a private file (never on the command line), both for a merge
    into the current branch and for one without switching."""
    alice = setup.alice
    git(alice, "switch", "-q", "-c", "side")
    commit_file(alice, "side.txt", "side\n", "Side work")
    git(alice, "switch", "-q", "main")
    commit_file(alice, "main.txt", "main\n", "Main work")

    async def into_current():
        repo = await open_repo(alice)
        return await repo.merge("side", Strategy.MERGE_COMMIT, "main", "Join side\n\nWhy it was needed.")

    assert run(into_current())
    assert git(alice, "log", "-1", "--format=%B").strip() == "Join side\n\nWhy it was needed."
    assert git(alice, "log", "-1", "--format=%P").count(" ") == 1  # two parents

    branches(alice, develop_own=True)
    head, old = rev(alice, "topic"), rev(alice, "develop")

    async def elsewhere():
        repo = await open_repo(alice)
        return await repo.merge_into("topic", "develop", Strategy.MERGE_COMMIT, old, head, "Topic into develop")

    run(elsewhere())
    assert git(alice, "log", "-1", "--format=%B", "develop").strip() == "Topic into develop"
    untouched(alice, head)


def _group_projects(tmp_path: Path, conflict_in: str | None = None) -> list[Path]:
    """Projects a and b on main, each with develop (from main) and topic (one commit
    of its own); in `conflict_in`, develop has a commit touching topic's file."""
    from test_repo_set import make_project

    paths = []
    for name in ("a", "b"):
        path = make_project(tmp_path, name)
        git(path, "branch", "develop", "main")
        if name == conflict_in:
            git(path, "switch", "-q", "develop")
            commit_file(path, "topic.txt", "develop\n", "Develop work")
        git(path, "switch", "-q", "-c", "topic", "main")
        commit_file(path, "topic.txt", "topic\n", "Topic work")
        git(path, "switch", "-q", "main")
        paths.append(path)
    return paths


def _ids(paths: list[Path]) -> dict[str, tuple[str, str]]:
    return {path.name: (rev(path, "develop"), rev(path, "topic")) for path in paths}


def test_group_merges_into_every_project_without_switching(tmp_path):
    """The group's destination moves in every project, the group stays on its
    branch (M32 S4); the comparison against the destination gives each project's
    ids, the ones the window passes on."""
    from test_group_repo import _group

    paths = _group_projects(tmp_path)
    ids = _ids(paths)

    async def scenario():
        group = await _group(paths, "main", ("Alice", "alice@example.com"))
        comparison = await group.compare("topic", 5, target="develop")
        assert {label: (c.target_tip, c.tip) for label, c in comparison.per_project} == ids
        return await group.merge_into("topic", "develop", Strategy.FF_ONLY, ids)

    outcomes = run(scenario())
    assert [label for label, _o in outcomes] == ["a", "b"]
    for path in paths:
        assert rev(path, "develop") == rev(path, "topic")
        assert git(path, "symbolic-ref", "--short", "HEAD").strip() == "main"


def test_group_merge_into_is_refused_before_anything_on_conflicts(tmp_path):
    """Conflicts expected in one project refuse the group's merge before any
    project moves (all or nothing; never half the group merged)."""
    from test_group_repo import _group

    paths = _group_projects(tmp_path, conflict_in="b")
    ids = _ids(paths)

    async def scenario():
        group = await _group(paths, "main", ("Alice", "alice@example.com"))
        with pytest.raises(ValueError, match="conflicts expected in b"):
            await group.merge_into("topic", "develop", Strategy.MERGE_COMMIT, ids)

    run(scenario())
    assert {path.name: (rev(path, "develop"), rev(path, "topic")) for path in paths} == ids


def test_group_merge_into_puts_every_project_back_when_one_fails(tmp_path):
    """If Git refuses in a later project (here its source moved since the window
    showed it), the projects already merged go back to their commit before, and
    GroupUndoneError says so: the group is never left half merged."""
    from gitcc.git.group_repo import GroupUndoneError
    from test_group_repo import _group

    paths = _group_projects(tmp_path)
    ids = _ids(paths)
    git(paths[1], "switch", "-q", "topic")
    commit_file(paths[1], "later.txt", "later\n", "Later work")
    git(paths[1], "switch", "-q", "main")

    async def scenario():
        group = await _group(paths, "main", ("Alice", "alice@example.com"))
        with pytest.raises(GroupUndoneError) as caught:
            await group.merge_into("topic", "develop", Strategy.FF_ONLY, ids)
        return caught.value

    error = run(scenario())
    assert error.project == "b" and error.undone == ["a"] and not error.not_back
    for path in paths:
        assert rev(path, "develop") == ids[path.name][0]


def test_group_merged_into_toast_names_each_project():
    """The group's toast says what each project's destination got and that the
    group stayed on its branch."""
    from gitcc.git.models import MergeOutcome
    from gitcc.widgets.summaries import group_merged_into

    text = group_merged_into("develop", "topic", [("a", MergeOutcome(1, False)), ("b", MergeOutcome(2, True))],
                             False, "main")
    assert "a 1 commit, b 2 commits + merge commit" in text and "still on main" in text


def test_remote_source_gets_gits_message(setup):
    """A remote branch merged into develop reads as git would write it."""
    assert default_merge_message("origin/x", "develop", True) == "Merge remote-tracking branch 'origin/x' into develop"
    assert default_merge_message("topic", "develop", False) == "Merge branch 'topic' into develop"


def test_worktree_branches_parsed_by_line_kind():
    """Only "branch " lines name a branch; a worktree path that looks like one is
    never read as a branch (it is on a "worktree " line)."""
    data = (b"worktree /home/a/branch refs/heads/x\0HEAD " + b"1" * 40 + b"\0branch refs/heads/main\0\0"
            b"worktree /tmp/o\0HEAD " + b"2" * 40 + b"\0detached\0\0")
    assert parsers.parse_worktree_branches(data) == ("refs/heads/main",)
