"""Hardening after the security audit of 2026-11-25 (milestone 19b; CLAUDE.md §3).

Small gaps in promises gitcc already makes: the files a push sends (root commit,
names that git resolves to a tag or a local branch), Fetch never touching local
branches, checkout protections, configuration files of the work tree, the work
tree changing after opening, and the remote's branches moving between the Push
page's list and the push.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from conftest import commit_file, git
from gitcc import config
from gitcc.git.repo import PushChangedError, Repo, WorktreeMovedError
from gitcc.git.runner import FIXED_CONFIG, GitRunner
from gitcc.git.sensitive import sensitive_paths
from gitcc.git.trust import fetch_refspec_harmless, unknown_settings


def run(coro):
    return asyncio.run(coro)


async def open_repo(path: Path) -> Repo:
    repo = await Repo.open(GitRunner(), path)
    await repo.refresh()
    return repo


def patterns() -> list[str]:
    return config.current()["safety.sensitive_patterns"]


# -- fixed settings on every call ------------------------------------------------------


def test_fixed_settings_on_every_call(setup):
    """Every git call gets the fixed settings (root commit listed, no signature or
    color output, checkout protections, no https redirects), and they win over the
    repository's own configuration.
    """
    for option in ("log.showRoot=true", "log.showSignature=false", "core.protectHFS=true",
                   "core.protectNTFS=true", "http.followRedirects=false", "color.ui=never"):
        assert option in FIXED_CONFIG
    git(setup.alice, "config", "core.protectNTFS", "false")
    git(setup.alice, "config", "log.showRoot", "false")

    async def scenario():
        repo = await open_repo(setup.alice)
        for key in ("core.protectNTFS", "core.protectHFS", "log.showRoot"):
            result = await repo.git("config", "--type=bool", "--get", key)
            assert result.text.strip() == "true", key
        result = await repo.git("config", "--type=bool", "--get", "http.followRedirects")
        assert result.text.strip() == "false"
        assert FIXED_CONFIG[1] in result.argv  # internal: in argv, not in the console

    run(scenario())


def test_no_automatic_maintenance(setup):
    """Commit, merge and fetch start `git gc --auto` / `git maintenance run --auto`,
    which run the shell command a repository's gc.recentObjectsHook names, outside
    every check (security review 2026-12-14, C1). gitcc turns both off on every
    call, and that wins over the repository's own configuration."""
    for option in ("gc.auto=0", "maintenance.auto=false"):
        assert option in FIXED_CONFIG
    git(setup.alice, "config", "gc.auto", "1")
    git(setup.alice, "config", "maintenance.auto", "true")

    async def scenario():
        repo = await open_repo(setup.alice)
        assert (await repo.git("config", "--type=int", "--get", "gc.auto")).text.strip() == "0"
        assert (await repo.git("config", "--type=bool", "--get", "maintenance.auto")).text.strip() == "false"

    run(scenario())


def test_root_commit_files_are_sent_paths_whatever_log_showroot(setup, tmp_path):
    """A .env added in the first commit of a repository and never touched again is
    sent by a push to a new remote. With log.showRoot=false (in the repository's or
    the user's own configuration) `git log --name-only` leaves the root commit out:
    gitcc must still list it, so the sensitive files check finds it.
    """
    work = tmp_path / "fresh"
    git(tmp_path, "init", "-q", "-b", "main", str(work))
    git(work, "config", "user.name", "T")
    git(work, "config", "user.email", "t@example.com")
    (work / ".env").write_text("TOKEN=s3cr3t\n")
    (work / "a.txt").write_text("1\n")
    git(work, "add", "--", ".env", "a.txt")
    git(work, "commit", "-q", "-m", "root")
    commit_file(work, "a.txt", "2\n", "two")
    empty = tmp_path / "empty.git"
    git(tmp_path, "init", "-q", "--bare", str(empty))
    git(work, "remote", "add", "origin", str(empty))
    git(work, "config", "log.showRoot", "false")
    plain = git(work, "log", "-z", "--format=", "--name-only", "HEAD", "--")
    assert ".env" not in plain.split("\0")  # git itself hides it with this setting

    async def scenario():
        repo = await open_repo(work)
        out = await repo.outgoing("main", "origin", None)
        assert ".env" in out.sent_paths
        assert sensitive_paths(out.sent_paths, patterns()) == [".env"]

    run(scenario())


# -- short names never resolve to a tag or a local branch -------------------------------


@pytest.mark.parametrize("kind", ["branch", "tag"])
def test_push_list_uses_the_remote_tracking_branch(setup, kind):
    """A local branch or a tag called "origin/main" (`git checkout -b origin/main`
    by mistake, or a tag fetched from another remote) wins over the remote-tracking
    branch when git resolves "origin/main": the Push page listed fewer commits than
    the push sends. gitcc uses full ref names.
    """
    alice = setup.alice
    commit_file(alice, "a.txt", "1\n", "First")
    git(alice, kind, "origin/main")  # at HEAD: shadows refs/remotes/origin/main
    commit_file(alice, "b.txt", "2\n", "Second")
    shadowed = git(alice, "rev-list", "--count", "origin/main..main").strip()
    assert shadowed == "1"  # plain git sees only one outgoing commit

    async def scenario():
        repo = await open_repo(alice)
        out = await repo.outgoing("main", "origin", "origin/main")
        assert [c.summary for c in out.commits] == ["Second", "First"]
        assert {"a.txt", "b.txt"} <= set(out.sent_paths)
        assert repo.state.compare_ahead == 2

    run(scenario())


def test_pull_ignores_a_tag_named_like_the_remote_branch(setup):
    """Pull fast-forwards to the remote-tracking branch, never to a tag called
    "origin/main" that would make it report "up to date" or merge another commit.
    """
    commit_file(setup.bob, "b.txt", "from bob\n", "Bob's change")
    git(setup.bob, "push", "-q", "origin", "main")
    git(setup.alice, "tag", "origin/main")

    async def scenario():
        repo = await open_repo(setup.alice)
        assert await repo.pull("origin", "main") == 1
        assert (setup.alice / "b.txt").exists()

    run(scenario())


def test_branches_page_refuses_an_ambiguous_source(setup):
    """When a local and a remote branch share a name, the Branches page cannot
    tell which one the user means: compare and merge refuse before git runs.
    """
    git(setup.alice, "branch", "origin/main")

    async def scenario():
        repo = await open_repo(setup.alice)
        with pytest.raises(ValueError, match="both called origin/main"):
            await repo.compare("origin/main")
        with pytest.raises(ValueError, match="both called"):
            await repo.merge_preview("origin/main")

    run(scenario())


# -- Fetch never touches local branches ---------------------------------------------------


def test_fetch_refspecs_outside_the_remote_namespace_are_reported():
    """A fetch refspec that writes outside refs/remotes/<remote>/ (a mirror's
    +refs/*:refs/*, or another remote's branches) would let Fetch with --prune
    delete or overwrite local branches, or fake what origin/main is: it must be
    reviewed. So must mirror and pruneTags.
    """
    assert fetch_refspec_harmless("origin", "+refs/heads/*:refs/remotes/origin/*")
    assert fetch_refspec_harmless("origin", "refs/heads/main")  # FETCH_HEAD only
    assert fetch_refspec_harmless("origin", "^refs/heads/tmp/*")
    assert not fetch_refspec_harmless("origin", "+refs/*:refs/*")
    assert not fetch_refspec_harmless("nas", "+refs/heads/*:refs/remotes/origin/*")
    assert not fetch_refspec_harmless("origin", "+refs/heads/*:refs/heads/*")
    reported = [
        ("local", "remote.origin.fetch", "+refs/*:refs/*"), ("local", "remote.origin.mirror", "true"),
        ("local", "remote.origin.prunetags", "true"), ("local", "fetch.prunetags", "true"),
        ("local", "http.followredirects", "true"),
    ]
    assert [s.key for s in unknown_settings(reported)] == [key for _s, key, _v in reported]
    assert unknown_settings([("global", "remote.origin.fetch", "+refs/*:refs/*")]) == ()


def test_mirror_fetch_refspec_blocks_fetch(setup):
    """With a mirror refspec in the repository's own configuration, Fetch is
    refused until reviewed, and the local branch with unpushed work survives.
    """
    alice = setup.alice
    git(alice, "branch", "work")
    commit_file(alice, "w.txt", "unpushed\n", "Unpushed work")
    git(alice, "config", "--add", "remote.origin.fetch", "+refs/*:refs/*")

    async def scenario():
        repo = await open_repo(alice)
        assert not repo.programs_trusted
        with pytest.raises(ValueError, match="remote.origin.fetch"):
            await repo.fetch("origin")

    run(scenario())
    assert git(alice, "for-each-ref", "--format=%(refname)", "refs/heads").split() == [
        "refs/heads/main", "refs/heads/work"]


# -- configuration files of the work tree ---------------------------------------------------


def test_include_from_the_work_tree_is_reviewed_with_its_content(setup):
    """An included configuration file inside the work tree belongs to the branch: a
    pull can put any setting into it. It shows the banner, blocks the network until
    trusted, and any change of its content asks again.
    """
    alice = setup.alice
    (alice / "team.gitconfig").write_text("[core]\n\tabbrev = 12\n")
    git(alice, "config", "include.path", "../team.gitconfig")

    async def scenario():
        repo = await open_repo(alice)
        assert [s.key for s in repo.programs.includes] == ["include.path"]
        assert not repo.programs.empty and not repo.programs_trusted
        with pytest.raises(ValueError, match="include.path"):
            await repo.fetch("origin")
        repo.trusted_fingerprint = repo.programs.fingerprint
        await repo.refresh()
        assert repo.programs_trusted
        (alice / "team.gitconfig").write_text("[core]\n\tabbrev = 10\n")
        await repo.refresh()
        assert not repo.programs_trusted

    run(scenario())


def test_work_tree_moved_after_opening_stops_every_command(setup, tmp_path):
    """core.worktree set after opening (e.g. through an included file that a pull
    changed) would make git list and stage the files of another folder: the next
    check notices it, and every later command is refused.
    """
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "id_ed25519").write_text("key\n")

    async def scenario():
        repo = await open_repo(setup.alice)
        git(setup.alice, "config", "core.worktree", str(elsewhere))
        with pytest.raises(WorktreeMovedError):
            await repo.refresh()
        with pytest.raises(WorktreeMovedError):
            await repo.git("status", "--porcelain=v2")
        with pytest.raises(WorktreeMovedError):
            await repo.stage_listed(["id_ed25519"])

    run(scenario())


# -- the remote's branches must not move between list and push ---------------------------


def test_push_refused_when_the_remote_branches_moved(setup):
    """The Push page's list is relative to origin/main as it was then. If it moved
    before the push (a fetch rewound it), the push could send other commits than
    the ones listed: nothing is pushed.
    """
    alice = setup.alice
    commit_file(alice, "a.txt", "1\n", "First")
    git(alice, "push", "-q", "origin", "main")
    commit_file(alice, "b.txt", "2\n", "Second")
    before = git(setup.remote, "rev-parse", "main").strip()

    async def scenario():
        repo = await open_repo(alice)
        out = await repo.outgoing("main", "origin", "origin/main")
        assert len(out.commits) == 1
        git(alice, "update-ref", "refs/remotes/origin/main", "HEAD~2")  # as a forced fetch would
        with pytest.raises(PushChangedError, match="branches of origin"):
            await repo.push("main", "origin", "main", expected_tip=out.tip,
                            expected_remote_refs=out.remote_refs)

    run(scenario())
    assert git(setup.remote, "rev-parse", "main").strip() == before
