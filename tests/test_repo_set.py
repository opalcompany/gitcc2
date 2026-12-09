"""Group mode, phase 0: linking a group aligns its projects on one branch (full spec
§9 "Group mode"), and the single-project branch creation it uses (milestone 20.1).
Three projects, each with its own bare remote and clones; no network, no display."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from conftest import commit_file, git
from gitcc.git import repo_set
from gitcc.git.models import Operation
from gitcc.git.repo import Repo
from gitcc.git.repo_set import AlignAction, Project, Status
from gitcc.git.runner import GitError, GitRunner
from gitcc.groups import RepoGroups
from gitcc.settings import Settings


def run(coro):
    return asyncio.run(coro)


def make_project(tmp_path: Path, name: str) -> Path:
    """A bare remote and a clone with one commit on main, pushed."""
    remote = tmp_path / f"{name}.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    clone = tmp_path / name
    git(tmp_path, "clone", "-q", str(remote), str(clone))
    git(clone, "config", "user.name", "Alice")
    git(clone, "config", "user.email", "alice@example.com")
    commit_file(clone, "README.md", f"{name}\n", "Initial commit")
    git(clone, "push", "-q", "-u", "origin", "main")
    return clone


async def open_all(paths: list[Path]) -> dict[Path, Repo]:
    repos = {}
    for path in paths:
        repo = await Repo.open(GitRunner(), path)
        await repo.refresh()
        repos[repo.root] = repo
    return repos


def projects_of(repos: dict[Path, Repo]) -> list[Project]:
    return [repo_set.project_of(r.state) for r in repos.values()]


def project(name: str, head: str | None = "main", local=("main",), remote=("origin/main",),
            changes: int = 0, operation: Operation = Operation.NONE, unborn: bool = False) -> Project:
    return Project(Path(f"/p/{name}"), head, unborn, operation, tuple(local), tuple(remote), ("origin",), changes)


# -- pure planning ----------------------------------------------------------------


def test_plan_alignment_per_project():
    """Each project gets what it needs to be on the group's branch: nothing, a switch,
    the colleague's remote branch taken up, or a new branch from its current branch
    (default: no file changes) or from a chosen local branch."""
    projects = [
        project("on", head="feature", local=("main", "feature")),
        project("local", local=("main", "feature")),
        project("remote", remote=("origin/main", "origin/feature")),
        project("none"),
        project("chosen", local=("main", "develop")),
    ]
    steps = repo_set.plan_alignment("feature", projects, {Path("/p/chosen"): "develop"})
    assert [(s.project.name, s.action) for s in steps] == [
        ("on", AlignAction.NOTHING), ("local", AlignAction.SWITCH), ("remote", AlignAction.TRACK),
        ("none", AlignAction.CREATE), ("chosen", AlignAction.CREATE)]
    assert steps[2].remote_branch == "origin/feature"
    assert steps[3].start == "main" and "files stay as they are" in steps[3].describe("feature")
    assert steps[4].start == "develop"
    assert steps[1].args("feature") == ["switch", "feature"]
    assert steps[3].args("feature") == ["switch", "--no-track", "-c", "feature", "--end-of-options",
                                        "refs/heads/main"]
    assert steps[0].args("feature") is None
    assert repo_set.problems(steps) == []


def test_plan_refuses_projects_that_cannot_be_aligned():
    """Detached HEAD, an operation in progress, no commits, or a start that is not a
    local branch: each is a problem, and a problem refuses the whole alignment."""
    steps = repo_set.plan_alignment("feature", [
        project("detached", head=None),
        project("merging", operation=Operation.MERGE),
        project("empty", unborn=True),
        project("bad-start"),
    ], {Path("/p/bad-start"): "origin/main"})
    assert all(s.problem for s in steps)
    assert len(repo_set.problems(steps)) == 4


def test_uncommitted_changes_warn_only_when_files_change():
    """Uncommitted changes are a warning (Git decides) when a switch changes files;
    creating the branch from the current one changes nothing, so no warning."""
    dirty = dict(changes=2)
    switch, create = repo_set.plan_alignment("feature", [
        project("a", local=("main", "feature"), **dirty), project("b", **dirty)])
    assert "Git may refuse" in switch.warning and switch.problem is None
    assert create.warning is None


def test_default_branch_and_out_of_line():
    """The default group branch is the one most projects are on; a linked group whose
    projects are not all on its branch says who is where."""
    assert repo_set.default_group_branch([project("a", head="dev"), project("b", head="main"),
                                          project("c", head="dev")]) == "dev"
    assert repo_set.default_group_branch([project("a", head=None)]) is None
    assert repo_set.out_of_line({"a": "feature", "b": "feature"}, "feature") is None
    text = repo_set.out_of_line({"a": "feature", "b": "main", "c": None}, "feature")
    assert "b on main" in text and "c on a detached HEAD" in text and "a on" not in text


# -- alignment on real repositories ------------------------------------------------


def test_current_branches_of_a_linked_group(tmp_path):
    """The ⚠ of a linked group reads each project's current branch in the git layer
    (§6: the window never runs git itself): the open repository's known branch is
    used as is, a detached HEAD and a missing folder count as off the branch, and
    nothing but `symbolic-ref` runs (refactoring R1d, 2026-12-07)."""
    a, b, c = (make_project(tmp_path, n) for n in ("a", "b", "c"))
    git(c, "switch", "-q", "--detach")
    missing = str(tmp_path / "gone")
    runner = GitRunner()
    seen = []
    runner.connect("command-finished", lambda _r, rec: seen.append(rec.argv))

    heads = asyncio.run(repo_set.current_branches(
        runner, [str(a), str(b), str(c), missing], {str(a): "feature"}))
    assert heads == {"a": "feature", "b": "main", "c": None, "gone": None}
    assert repo_set.out_of_line(heads, "main") == (
        "Needs alignment on main: a on feature, c on a detached HEAD, gone on a detached HEAD")
    assert all("symbolic-ref" in argv for argv in seen) and len(seen) == 2
    src = Path(repo_set.__file__).parents[1]
    assert "runner.run(" not in (src / "window.py").read_text(encoding="utf-8")


def test_align_three_projects(tmp_path):
    """The owner's case: one project has the branch, one only on its remote (a
    colleague pushed it), one has none. After aligning all three are on it; the new
    one was branched from its current branch without touching its files; the taken-up
    one tracks the remote branch."""
    a, b, c = (make_project(tmp_path, n) for n in ("a", "b", "c"))
    git(a, "branch", "feature")
    other = tmp_path / "b-colleague"
    git(tmp_path, "clone", "-q", str(tmp_path / "b.git"), str(other))
    git(other, "config", "user.name", "Bob")  # the suite's global config has no identity
    git(other, "config", "user.email", "bob@example.com")
    git(other, "switch", "-q", "-c", "feature")
    commit_file(other, "f.txt", "f\n", "Colleague's work")
    git(other, "push", "-q", "origin", "feature")
    git(b, "fetch", "-q", "origin")
    (c / "notes.txt").write_text("my work in progress\n")
    c_head = git(c, "rev-parse", "HEAD")

    async def scenario():
        repos = await open_all([a, b, c])
        steps = repo_set.plan_alignment("feature", projects_of(repos))
        assert [s.action for s in steps] == [AlignAction.SWITCH, AlignAction.TRACK, AlignAction.CREATE]
        results = await repo_set.align(repos, steps, "feature")
        assert [r.status for r in results] == [Status.DONE] * 3
        for repo in repos.values():
            await repo.refresh()
        assert repo_set.aligned(projects_of(repos), "feature")

    run(scenario())
    assert git(b, "rev-parse", "--abbrev-ref", "feature@{u}").strip() == "origin/feature"
    assert git(c, "rev-parse", "HEAD") == c_head  # from the current branch: same commit
    assert (c / "notes.txt").read_text() == "my work in progress\n"
    assert git(c, "for-each-ref", "--format=%(upstream)", "refs/heads/feature").strip() == ""


def test_a_problem_changes_nothing_anywhere(tmp_path):
    """One project in detached HEAD refuses the alignment before anything runs: no
    project is switched, no branch is created."""
    a, b = make_project(tmp_path, "a"), make_project(tmp_path, "b")
    git(b, "switch", "-q", "--detach")
    before = git(a, "for-each-ref"), git(a, "rev-parse", "--abbrev-ref", "HEAD")

    async def scenario():
        repos = await open_all([a, b])
        steps = repo_set.plan_alignment("feature", projects_of(repos))
        with pytest.raises(ValueError, match="detached"):
            await repo_set.align(repos, steps, "feature")

    run(scenario())
    assert (git(a, "for-each-ref"), git(a, "rev-parse", "--abbrev-ref", "HEAD")) == before


def test_a_refused_switch_is_reported_and_the_others_proceed(tmp_path):
    """Git refuses one switch (uncommitted change to a file the branch changes): that
    project is reported as failed with Git's reason, the other is aligned, nothing is
    rolled back (the caller then does not save the link)."""
    a, b = make_project(tmp_path, "a"), make_project(tmp_path, "b")
    for clone in (a, b):
        git(clone, "switch", "-q", "-c", "feature")
        commit_file(clone, "README.md", "changed on feature\n", "Feature edit")
        git(clone, "switch", "-q", "main")
    (b / "README.md").write_text("conflicting local edit\n")

    async def scenario():
        repos = await open_all([a, b])
        steps = repo_set.plan_alignment("feature", projects_of(repos))
        assert steps[1].warning  # announced before running
        return await repo_set.align(repos, steps, "feature")

    results = run(scenario())
    assert [r.status for r in results] == [Status.DONE, Status.FAILED]
    assert results[1].message
    assert git(a, "rev-parse", "--abbrev-ref", "HEAD").strip() == "feature"
    assert git(b, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"


# -- new branch in one repository (milestone 20.1) ---------------------------------


def test_create_branch_rules(tmp_path):
    """A new branch starts from a local branch only (a remote-tracking branch is
    refused before git runs), has no upstream even with branch.autoSetupMerge=always,
    and refuses names that are invalid, look like options, are shorthands, or exist."""
    a = make_project(tmp_path, "a")
    git(a, "config", "branch.autoSetupMerge", "always")

    async def scenario():
        repo = await Repo.open(GitRunner(), a)
        await repo.refresh()
        for bad in ("-x", "@{-1}", "has space", "main"):
            with pytest.raises((ValueError, GitError)):  # refused by gitcc or by check-ref-format
                await repo.create_branch(bad, "main")
        with pytest.raises(ValueError, match="not a local branch"):
            await repo.create_branch("x", "origin/main")
        await repo.create_branch("kept", "main", switch=False)
        await repo.create_branch("topic", "main", switch=True)

    run(scenario())
    assert git(a, "rev-parse", "--abbrev-ref", "HEAD").strip() == "topic"
    assert "kept" in git(a, "branch", "--format=%(refname:short)")
    for name in ("topic", "kept"):
        result = git(a, "for-each-ref", "--format=%(upstream)", f"refs/heads/{name}")
        assert result.strip() == ""


# -- link settings -----------------------------------------------------------------


def test_link_settings_round_trip_and_safety(tmp_path):
    """Linking stores the branch and the identity with the group; renaming keeps it,
    locating a moved project keeps it; adding a project unlinks the group (the new
    one was never aligned); removing one keeps it linked while two or more are left
    (owner, 2026-12-08: no linking again), and unlinks it below two. The changes
    name the groups no longer linked, for the message. A malformed entry is never
    linked."""
    settings = Settings(tmp_path / "settings.json")
    groups = RepoGroups(settings)
    work = groups.new_group("Work")
    for path in ("/r/a", "/r/b"):
        groups.move_repo(path, work.id)
    groups.link(work.id, "feature", ("Mario", "m@x.it"))
    loaded = RepoGroups(Settings(tmp_path / "settings.json")).group(work.id)
    assert (loaded.linked, loaded.branch, loaded.identity) == (True, "feature", ("Mario", "m@x.it"))

    groups.rename(work.id, "Job")
    groups.locate("/r/a", "/r/a2")
    assert groups.group(work.id).linked
    assert groups.move_repo("/r/c", work.id) == ["Job"]
    assert not groups.group(work.id).linked and groups.group(work.id).branch == "feature"

    groups.link(work.id, "feature", None)
    assert groups.forget("/r/b") == []
    assert groups.group(work.id).linked and groups.group(work.id).repos == ("/r/a2", "/r/c")
    other = groups.new_group("Other")
    assert groups.move_repo("/r/c", other.id) == ["Job"]  # one left: not a group to link
    assert not groups.group(work.id).linked

    settings.update(repo_groups=[{"id": "g", "name": "G", "color": "blue", "repos": [],
                                  "linked": "yes", "branch": "feature"},
                                 {"id": "h", "name": "H", "color": "blue", "repos": [], "linked": True}])
    assert not groups.group("g").linked and not groups.group("h").linked


def test_group_identity_is_stored_and_kept_linked(tmp_path):
    """✎ in group mode changes the group's identity (rule F): stored with the group,
    trimmed, the group stays linked on its branch; an empty name or email is refused
    (the group would commit without an author)."""
    settings = Settings(tmp_path / "settings.json")
    groups = RepoGroups(settings)
    work = groups.new_group("Work")
    for path in ("/r/a", "/r/b"):
        groups.move_repo(path, work.id)
    groups.link(work.id, "feature", ("Mario", "m@x.it"))
    groups.set_identity(work.id, (" Anna ", "anna@x.it "))
    loaded = RepoGroups(Settings(tmp_path / "settings.json")).group(work.id)
    assert (loaded.linked, loaded.branch, loaded.identity) == (True, "feature", ("Anna", "anna@x.it"))
    with pytest.raises(ValueError):
        groups.set_identity(work.id, ("Anna", " "))
