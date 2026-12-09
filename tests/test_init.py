"""Tests for gitcc.git.init_ops: clone, new working and bare repositories."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from conftest import git
from gitcc.git import init_ops
from gitcc.git.init_ops import (
    NEUTRAL_CWD,
    FolderKind,
    NewRepository,
    RemoteKind,
    Step,
    add_remote_args,
    bare_dir_name,
    check_remote_url,
    clone_args,
    folder_name_from_url,
    new_repository_problem,
    new_repository_steps,
    parse_progress,
    suggest_remote_name,
)
from gitcc.git.runner import GitError, GitRunner


def run(coro):
    return asyncio.run(coro)


# -- pure helpers ---------------------------------------------------------------


def test_remote_url_validation():
    """Only https://, ssh://, scp-style user@host:path and absolute local paths are
    accepted (CLAUDE.md §3). Transport helpers such as ext:: can run arbitrary
    commands and must be refused, as must plain http and option-like values.
    """
    for ok in ("https://github.com/acme/x.git", "ssh://git@host:22/x.git",
               "git@github.com:acme/x.git", "/mnt/nas/git/x.git", "~/repos/x.git"):
        assert check_remote_url(ok) is None, ok
    for bad in ("ext::sh -c touch% /tmp/pwned", "fd::0", "http://host/x.git",
                "file:///tmp/x", "-uhack", "relative/path", "", "host:x.git"):
        assert check_remote_url(bad) is not None, bad


def test_names_and_progress():
    """Folder name from the URL, the .git suffix for bare repositories, a free
    remote name, and the clone progress lines turned into phase and fraction.
    """
    assert folder_name_from_url("git@github.com:acme/website.git") == "website"
    assert folder_name_from_url("https://host/a/app/") == "app"
    assert folder_name_from_url("/mnt/nas/notes.git") == "notes"
    assert bare_dir_name("notes") == "notes.git" and bare_dir_name("x.git") == "x.git"
    assert suggest_remote_name([]) == "origin"
    assert suggest_remote_name(["origin", "nas"]) == "nas2"
    assert parse_progress("Receiving objects:  45% (450/1000), 1.20 MiB | 2 MiB/s") == ("Receiving objects", 0.45)
    assert parse_progress("remote: Compressing objects: 100% (3/3), done.") == ("Compressing objects", 1.0)
    assert parse_progress("Cloning into 'x'...") is None


def test_command_lists():
    """The previewed commands are the ones that run: identity first (clone sets it
    with --config before fetching), `--` before URLs and paths, never into
    submodules.
    """
    args = clone_args("git@h:a/b.git", Path("/p/b"), "dev", ("Mario", "m@x.it"))
    assert args == ["clone", "--progress", "--no-recurse-submodules", "--config", "user.name=Mario", "--config",
                    "user.email=m@x.it", "--branch", "dev", "--", "git@h:a/b.git", "/p/b"]
    assert add_remote_args("nas", Path("/mnt/nas/p")) == ["remote", "add", "nas", "--", "/mnt/nas/p"]
    assert add_remote_args("nas", Path("/mnt/nas/p"), True) == ["remote", "set-url", "nas", "--", "/mnt/nas/p"]


def plan(**values) -> NewRepository:
    base = dict(local=Path("/home/m/site"), initialize=True, local_branch="main",
                kind=RemoteKind.NONE, remote="origin")
    base.update(values)
    return NewRepository(**base)


def test_new_repository_steps_in_order():
    """M7b: the "Will run" list is the list that runs. The new remote repository
    comes first (a failure leaves the local folder as it was), then the local
    `git init`, its identity, and last the link; bare repositories are created from
    / with an absolute path; `--` before every path or URL."""
    local, nas = Path("/home/m/site"), Path("/mnt/nas/site.git")
    steps = new_repository_steps(plan(kind=RemoteKind.BARE, target=nas, target_branch="main",
                                      identity=("M", "m@x")))
    assert steps == [
        Step(NEUTRAL_CWD, ["init", "--bare", "-b", "main", "--", str(nas)]),
        Step(local, ["init", "-b", "main"]),
        Step(local, ["config", "--local", "--end-of-options", "user.name", "M"]),
        Step(local, ["config", "--local", "--end-of-options", "user.email", "m@x"]),
        Step(local, ["remote", "add", "origin", "--", str(nas)]),
    ]
    push = Path("/mnt/nas/site")
    assert new_repository_steps(plan(kind=RemoteKind.PUSH_FOLDER, target=push, target_branch="dev",
                                     initialize=False, change_url=True)) == [
        Step(push, ["init", "-b", "dev"]),
        Step(push, ["config", "receive.denyCurrentBranch", "updateInstead"]),
        Step(local, ["remote", "set-url", "origin", "--", str(push)]),
    ]
    assert new_repository_steps(plan(kind=RemoteKind.URL, url="git@h:a/b.git", initialize=False)) == [
        Step(local, ["remote", "add", "origin", "--", "git@h:a/b.git"])]
    # Only a push target, as the former Bare form: no local step at all.
    assert new_repository_steps(plan(local=None, kind=RemoteKind.BARE, target=nas, target_branch="main")) == [
        Step(NEUTRAL_CWD, ["init", "--bare", "-b", "main", "--", str(nas)])]
    # No remote: a plain init, and no link.
    assert new_repository_steps(plan()) == [Step(local, ["init", "-b", "main"])]


@pytest.mark.parametrize("values, expected", [
    (dict(local=None), "Choose a local folder"),
    (dict(local=None, kind=RemoteKind.URL, url="git@h:a/b.git"), "Choose a local folder"),
    (dict(local=Path("relative")), "absolute"),
    (dict(initialize=False), "already"),
    (dict(kind=RemoteKind.URL, url="ext::sh -c x"), "Transport helpers"),
    (dict(kind=RemoteKind.URL, url="git@h:a/b.git", remote="-x"), "remote name"),
    (dict(kind=RemoteKind.BARE, target=None, target_branch="main"), "Choose where"),
    (dict(kind=RemoteKind.BARE, target=Path("/home/m/site/nas.git"), target_branch="main"), "inside each other"),
    (dict(kind=RemoteKind.PUSH_FOLDER, target=Path("/home/m"), target_branch="main"), "inside each other"),
    (dict(kind=RemoteKind.PUSH_FOLDER, target=Path("/home/m/site"), target_branch="main"), "inside each other"),
])
def test_new_repository_problems(values, expected):
    """Refused before anything runs: nothing to create, relative paths, an
    already-initialized folder with nothing to add, a URL or remote name gitcc does
    not accept, and a remote repository inside the local folder or around it (its
    files would be committed and pushed as part of the local repository)."""
    problem = new_repository_problem(plan(**values))
    assert problem is not None and expected in problem, problem


def test_new_repository_problems_accept_valid_plans():
    """The usual combinations pass the pure checks."""
    assert new_repository_problem(plan()) is None
    assert new_repository_problem(plan(kind=RemoteKind.URL, url="git@h:a/b.git", initialize=False)) is None
    assert new_repository_problem(plan(kind=RemoteKind.BARE, target=Path("/mnt/nas/s.git"),
                                       target_branch="main")) is None
    assert new_repository_problem(plan(local=None, kind=RemoteKind.PUSH_FOLDER,
                                       target=Path("/mnt/nas/s"), target_branch="main")) is None


# -- operations ------------------------------------------------------------------


def test_clone_with_repo_identity(setup, tmp_path):
    """Acceptance check (CLAUDE.md §8): a clone with "Set name and email for this
    repository only" reports the email with `local` scope. Cloning into a folder
    that is not empty is refused.
    """
    target = tmp_path / "clones" / "copy"

    async def scenario():
        runner = GitRunner()
        heads = await init_ops.ls_remote(runner, str(setup.remote))
        assert heads.default_branch == "main" and heads.branches == ("main",)
        await init_ops.clone(runner, str(setup.remote), target, "main", ("Carol", "carol@example.com"))
        with pytest.raises(ValueError, match="not empty"):
            await init_ops.clone(runner, str(setup.remote), target, None, None)

    run(scenario())
    assert (target / "README.md").read_text() == "hello\n"
    assert git(target, "config", "--show-scope", "user.email").split() == ["local", "carol@example.com"]


def test_failed_clone_removes_only_its_own_folder(setup, tmp_path):
    """A clone that fails (here: unknown branch) removes the folder it created;
    a folder that existed before (empty) is left in place.
    """
    created = tmp_path / "new"
    existing = tmp_path / "existing"
    existing.mkdir()

    async def scenario():
        runner = GitRunner()
        for target in (created, existing):
            with pytest.raises(GitError):
                await init_ops.clone(runner, str(setup.remote), target, "no-such-branch", None)

    run(scenario())
    assert not created.exists()
    assert existing.is_dir()


def test_clone_never_removes_a_folder_filled_meanwhile(setup, tmp_path, monkeypatch):
    """Race: the target did not exist when checked, but another program creates it
    with its own files before the clone starts. The clone is refused and those
    files are never removed (before, the cleanup would have deleted them).
    """
    target = tmp_path / "raced"
    real_check = init_ops.check_branch_name

    async def check_and_race(runner, name):
        await real_check(runner, name)
        target.mkdir()
        (target / "precious.txt").write_text("not gitcc's\n")

    monkeypatch.setattr(init_ops, "check_branch_name", check_and_race)
    with pytest.raises(ValueError, match="not empty"):
        run(init_ops.clone(GitRunner(), str(setup.remote), target, "main", None))
    assert (target / "precious.txt").read_text() == "not gitcc's\n"


def test_inspect_folder(setup, tmp_path):
    """What a folder is decides what "New repository" does with it: a plain or
    missing folder can be initialized; the top of a work tree is used as it is (with
    its branch and remotes); a subfolder of a work tree, a .git folder and a bare
    repository are never initialized."""
    plain = tmp_path / "plain"
    plain.mkdir()

    async def scenario():
        runner = GitRunner()
        assert (await init_ops.inspect_folder(runner, plain)).kind is FolderKind.NEW
        assert (await init_ops.inspect_folder(runner, tmp_path / "missing" / "x")).kind is FolderKind.NEW
        repo = await init_ops.inspect_folder(runner, setup.alice)
        assert (repo.kind, repo.branch, repo.remotes) == (FolderKind.REPOSITORY, "main", ("origin",))
        inside = await init_ops.inspect_folder(runner, setup.alice / "sub")
        assert inside.kind is FolderKind.INSIDE and inside.root == setup.alice.resolve()
        assert (await init_ops.inspect_folder(runner, setup.alice / ".git")).kind is FolderKind.INSIDE
        assert (await init_ops.inspect_folder(runner, setup.remote)).kind is FolderKind.BARE

    run(scenario())


def test_new_folder_initialized_and_linked_to_new_bare(setup, tmp_path):
    """The owner's case (2026-12-01): a local folder that is not a Git repository yet
    gets a new bare repository on the "NAS" as its remote, in one step. Its files
    stay untouched, the identity is repository-level, and after a first commit
    `push -u` to the new remote works."""
    folder = tmp_path / "site"
    folder.mkdir()
    (folder / "notes.txt").write_text("keep me\n")
    nas = tmp_path / "nas" / "site.git"

    run(init_ops.create_repository(GitRunner(), NewRepository(
        local=folder, initialize=True, local_branch="main", kind=RemoteKind.BARE,
        target=nas, target_branch="main", remote="origin", identity=("Dave", "dave@example.com"))))
    assert (folder / "notes.txt").read_text() == "keep me\n"
    assert git(folder, "status", "--porcelain") == "?? notes.txt\n"
    assert git(nas, "rev-parse", "--is-bare-repository").strip() == "true"
    assert git(folder, "remote", "get-url", "origin").strip() == str(nas)
    assert git(folder, "config", "--show-scope", "user.name").split() == ["local", "Dave"]
    git(folder, "add", "--", "notes.txt")
    git(folder, "commit", "-q", "-m", "First")
    git(folder, "push", "-q", "-u", "origin", "main")
    assert git(nas, "rev-parse", "main") == git(folder, "rev-parse", "HEAD")


def test_existing_repository_gets_a_push_folder(setup, tmp_path):
    """An existing repository (nothing initialized in it) gets a new folder that
    accepts pushes as remote "nas". The first `push -u` into its unborn branch
    updates its files (receive.denyCurrentBranch=updateInstead) and leaves it clean.
    An existing remote name is refused by git unless change_url re-points it."""
    nas = tmp_path / "nas" / "project"

    def push_folder(target: Path, change_url: bool = False) -> NewRepository:
        return NewRepository(local=setup.alice, initialize=False, local_branch="", kind=RemoteKind.PUSH_FOLDER,
                             target=target, target_branch="main", remote="nas", change_url=change_url)

    async def scenario():
        runner = GitRunner()
        await init_ops.create_repository(runner, push_folder(nas))
        assert await init_ops.remote_names(runner, setup.alice) == ["nas", "origin"]
        with pytest.raises(GitError):  # "nas" exists: plain add fails
            await init_ops.create_repository(runner, push_folder(tmp_path / "other"))
        await init_ops.create_repository(runner, push_folder(tmp_path / "third", change_url=True))

    run(scenario())
    assert git(setup.alice, "remote", "get-url", "nas").strip() == str(tmp_path / "third")
    git(setup.alice, "remote", "set-url", "nas", "--", str(nas))
    git(setup.alice, "push", "-q", "-u", "nas", "main")
    assert git(nas, "rev-parse", "main") == git(setup.alice, "rev-parse", "HEAD")
    assert (nas / "README.md").read_text() == "hello\n"
    assert git(nas, "status", "--porcelain") == ""
    assert git(setup.alice, "rev-parse", "--abbrev-ref", "main@{u}").strip() == "nas/main"


def test_create_repository_rechecks_the_folders(setup, tmp_path):
    """The checks run again when creating, whatever the form saw: a folder inside a
    work tree or a bare repository is never initialized; "use as it is" needs the top
    of a work tree; a push folder cannot be an existing repository; a bare target
    must be empty. Nothing is created when a check fails."""
    def new(**values) -> NewRepository:
        base = dict(local=None, initialize=True, local_branch="main", kind=RemoteKind.NONE)
        base.update(values)
        return NewRepository(**base)

    nas = tmp_path / "nas.git"

    async def scenario():
        runner = GitRunner()
        for bad, match in (
            (new(local=setup.alice / "sub"), "inside the Git repository"),
            (new(local=setup.alice), "inside the Git repository"),
            (new(local=setup.remote), "already inside"),
            (new(local=tmp_path / "plain", initialize=False, kind=RemoteKind.URL, url=str(setup.remote),
                 remote="origin"), "not the top folder"),
            (new(local=tmp_path / "x", kind=RemoteKind.PUSH_FOLDER, target=setup.bob,
                 target_branch="main", remote="nas"), "already a Git repository"),
            (new(local=tmp_path / "y", kind=RemoteKind.BARE, target=setup.alice,
                 target_branch="main", remote="nas"), "not empty"),
        ):
            with pytest.raises(ValueError, match=match):
                await init_ops.create_repository(runner, bad)
        # Only a push target: a bare repository, nothing else.
        assert await init_ops.create_repository(runner, new(kind=RemoteKind.BARE, target=nas,
                                                            target_branch="main")) == nas

    run(scenario())
    assert not (setup.alice / "sub").exists()
    for name in ("plain", "x", "y"):
        assert not (tmp_path / name).exists()
    assert git(nas, "rev-parse", "--is-bare-repository").strip() == "true"
