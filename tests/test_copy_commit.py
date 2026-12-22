"""M38 S1, the commit window's git layer (full spec §9 "M38", approved 2026-12-22):
copying one commit onto any local branch (the one you are on: a cherry-pick; another
one: without switching), its dry run, and what Compare with… reads (a branch or a
commit, the commits between). Real repositories through the Repo calls the window
will make."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from conftest import SRC, commit_file, git
from gitcc.git.branches import author_env, copy_message, parse_copy_source
from gitcc.git.repo import Repo
from gitcc.git.runner import GitRunner


def run(coro):
    return asyncio.run(coro)


def rev(repo: Path, name: str) -> str:
    return git(repo, "rev-parse", name).strip()


def _branches(alice: Path) -> str:
    """main · feature (from main, "Fix login" by Carol, a.txt) · develop (from main,
    its own b.txt). You stay on main. Returns the id of "Fix login"."""
    git(alice, "switch", "-q", "-c", "feature")
    (alice / "a.txt").write_text("login fixed\n")
    git(alice, "add", "a.txt")
    git(alice, "-c", "user.name=Carol", "-c", "user.email=carol@example.com", "commit", "-q",
        "--date=2001-02-03T04:05:06+0100", "-m", "Fix login\n\nThe whole story.")
    fix = rev(alice, "HEAD")
    git(alice, "switch", "-q", "-c", "develop", "main")
    commit_file(alice, "b.txt", "b\n", "On develop")
    git(alice, "switch", "-q", "main")
    return fix


# -- pure parts ------------------------------------------------------------------------


def test_a_copy_says_where_it_came_from_and_keeps_its_author():
    """The copy's message ends as `git cherry-pick -x` writes it (gitcc always
    records the origin, §4.6); the author and date are the commit's, the raw date
    read with "@" so git never takes the number for something else; anything but
    a raw date or a full id is refused."""
    oid = "a" * 40
    assert copy_message("Fix login\n\nWhy.\n\n", oid) == f"Fix login\n\nWhy.\n\n(cherry picked from commit {oid})\n"
    assert author_env("Carol", "c@x", "981169506 +0100") == {
        "GIT_AUTHOR_NAME": "Carol", "GIT_AUTHOR_EMAIL": "c@x", "GIT_AUTHOR_DATE": "@981169506 +0100"}
    for bad in ("yesterday", "981169506", "1 +01"):
        with pytest.raises(ValueError):
            author_env("Carol", "c@x", bad)
    with pytest.raises(ValueError):
        copy_message("x", "abc")
    assert parse_copy_source(b"Carol\0c@x\0981169506 +0100\0Fix\n\nBody\n\0") == (
        "Carol", "c@x", "981169506 +0100", "Fix\n\nBody\n")


def test_only_the_author_can_be_added_to_a_commands_environment():
    """Repo.git(author=) adds GIT_AUTHOR_NAME / _EMAIL / _DATE and nothing else (a
    GIT_DIR or GIT_SSH_COMMAND would change what git does), and gitcc's own
    neutral values always win over them (§3)."""
    source = (SRC / "git" / "repo.py").read_text(encoding="utf-8")
    assert 'AUTHOR_KEYS = frozenset({"GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_AUTHOR_DATE"})' in source
    assert "env = {**author, **(env or {})}  # the neutral values always win" in source


def test_repo_git_refuses_any_other_variable(setup):
    """The refusal itself, on a real repository: nothing runs."""
    async def flow():
        repo = await Repo.open(GitRunner(), setup.alice)
        with pytest.raises(ValueError, match="Not an author setting"):
            await repo.git("version", author={"GIT_DIR": "/tmp"})
    run(flow())


# -- copying onto a branch you are not on ---------------------------------------------


def test_copy_onto_a_branch_you_are_not_on_touches_nothing_else(setup):
    """On main, "Fix login" is copied onto develop: develop gets one new commit on
    top of its own, with the same change, Carol as author and her date, the
    message ending "(cherry picked from commit …)", you as committer; main, your
    files and the index stay exactly as they were."""
    alice = setup.alice
    fix = _branches(alice)
    develop_before, main_before = rev(alice, "develop"), rev(alice, "main")

    async def flow():
        repo = await Repo.open(GitRunner(), alice)
        preview = await repo.copy_preview(fix, "develop")
        assert (preview.onto_oid, preview.on_current, preview.files) == (develop_before, False, ("a.txt",))
        assert not (preview.already or preview.empty or preview.conflicts)
        return await repo.copy_commit(fix, "develop", preview.onto_oid)

    new = run(flow())
    assert new == rev(alice, "develop") and rev(alice, "develop^") == develop_before
    assert git(alice, "show", "develop:a.txt") == "login fixed\n"
    assert git(alice, "log", "-1", "--format=%an <%ae>|%ad|%cn", "--date=raw", "develop") == \
        git(alice, "log", "-1", "--format=%an <%ae>|%ad", "--date=raw", fix).strip() + "|Alice\n"
    message = git(alice, "log", "-1", "--format=%B", "develop")
    assert message.startswith("Fix login\n\nThe whole story.") and f"(cherry picked from commit {fix})" in message
    assert rev(alice, "main") == main_before and git(alice, "symbolic-ref", "--short", "HEAD").strip() == "main"
    assert git(alice, "status", "--porcelain") == "" and not (alice / "a.txt").exists()


def test_copy_refuses_what_it_would_get_wrong(setup):
    """Nothing is copied, and the branch does not move, when: the branch moved since
    the dry run; it already has the commit; it has the same change already; the
    copy would conflict (only on the branch itself can they be resolved); the
    commit is a merge or the first one. Each says why."""
    alice = setup.alice
    fix = _branches(alice)
    git(alice, "branch", "same", "develop")
    git(alice, "switch", "-q", "same")
    (alice / "a.txt").write_text("login fixed\n")
    git(alice, "add", "a.txt")
    git(alice, "commit", "-q", "-m", "The same fix, by hand")
    git(alice, "branch", "clash", "develop")
    git(alice, "switch", "-q", "clash")
    commit_file(alice, "a.txt", "another fix\n", "Another fix")
    git(alice, "switch", "-q", "main")
    root = rev(alice, "main~0")  # "Initial commit": the first one

    async def flow():
        repo = await Repo.open(GitRunner(), alice)
        old = rev(alice, "develop")
        with pytest.raises(ValueError, match="changed since the dry run"):
            await repo.copy_commit(fix, "develop", rev(alice, "main"))
        assert rev(alice, "develop") == old
        assert (await repo.copy_preview(fix, "feature")).already
        with pytest.raises(ValueError, match="already has this commit"):
            await repo.copy_commit(fix, "feature", rev(alice, "feature"))
        assert (await repo.copy_preview(fix, "same")).empty
        with pytest.raises(ValueError, match="already has the same change"):
            await repo.copy_commit(fix, "same", rev(alice, "same"))
        clash = await repo.copy_preview(fix, "clash")
        assert clash.conflicts == ("a.txt",)
        with pytest.raises(ValueError, match="conflicts expected in a.txt"):
            await repo.copy_commit(fix, "clash", clash.onto_oid)
        with pytest.raises(ValueError, match="first commit"):
            await repo.copy_preview(root, "develop")
        with pytest.raises(ValueError):
            await repo.copy_preview(fix, "no-such-branch")

    run(flow())
    assert rev(alice, "same^") == rev(alice, "develop")  # untouched
    assert git(alice, "log", "-1", "--format=%s", "clash").strip() == "Another fix"


def test_copy_onto_the_branch_you_are_on_is_a_cherry_pick(setup):
    """On develop, the copy is `git cherry-pick -x`: the files change on disk, the
    message records the origin; the id returned is the new commit."""
    alice = setup.alice
    fix = _branches(alice)
    git(alice, "switch", "-q", "develop")

    async def flow():
        repo = await Repo.open(GitRunner(), alice)
        preview = await repo.copy_preview(fix, "develop")
        assert preview.on_current
        return await repo.copy_commit(fix, "develop", preview.onto_oid)

    assert run(flow()) == rev(alice, "HEAD")
    assert (alice / "a.txt").read_text() == "login fixed\n"
    assert f"(cherry picked from commit {fix})" in git(alice, "log", "-1", "--format=%B")


# -- Compare with… ----------------------------------------------------------------------


def test_compare_with_takes_a_branch_or_a_commit_id_and_nothing_else(setup):
    """A local branch, a remote branch (by its full ref name: never a tag of that
    name) or a commit id; never revision syntax (HEAD~1, a:path, ranges), which
    could name something the user did not choose. A local and a remote branch of
    the same name are said, never guessed."""
    alice = setup.alice
    fix = _branches(alice)
    git(alice, "tag", "develop-tag", "main")

    async def flow():
        repo = await Repo.open(GitRunner(), alice)
        assert await repo.resolve_commit("develop") == (rev(alice, "develop"), "develop")
        assert await repo.resolve_commit("origin/main") == (rev(alice, "origin/main"), "origin/main")
        assert await repo.resolve_commit(fix[:9]) == (fix, f"commit {fix[:7]}")
        for bad in ("HEAD~1", "main^{tree}", "main..develop", "main:README.md", "develop-tag", "-p", ""):
            with pytest.raises(ValueError):
                await repo.resolve_commit(bad)
        git(alice, "branch", "origin/main", "main")  # a local branch with a remote's name
        with pytest.raises(ValueError, match="are both called origin/main"):
            await repo.resolve_commit("origin/main")

    run(flow())


def test_find_commits_by_message_or_id_and_count_what_is_between(setup):
    """The search finds a commit by words of its message (any case, never a
    pattern) or by its id, first; the commits between two sides are counted both
    ways."""
    alice = setup.alice
    fix = _branches(alice)

    async def flow():
        repo = await Repo.open(GitRunner(), alice)
        assert [e.oid for e in await repo.find_commits("fix LOGIN")] == [fix]
        assert (await repo.find_commits(fix[:8]))[0].oid == fix
        assert await repo.find_commits("[") == ()  # no pattern, no error
        assert await repo.find_commits("  ") == ()
        between = await repo.compare_commits(fix, rev(alice, "develop"))
        assert [e.summary for e in between.only_here] == ["Fix login"]
        assert [e.summary for e in between.only_there] == ["On develop"] and not between.truncated
        holders = await repo.branches_containing(fix)
        assert "refs/heads/feature" in holders and "refs/heads/develop" not in holders

    run(flow())


def test_the_restore_points_commits_between_is_not_shadowed():
    """M38 once defined a second `Repo.commits_between`, which replaced the
    pipelines' one (M37's restore point unpacks `commits, more`): each name is
    defined once in the class."""
    import ast
    import inspect
    from gitcc.git import repo as repo_module
    tree = ast.parse(inspect.getsource(repo_module))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Repo")
    names = [n.name for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    assert len(names) == len(set(names)), sorted({n for n in names if names.count(n) > 1})
