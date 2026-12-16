"""New branch / Delete branch on the Branches page (step 2 of the revised page, M18;
milestone 20.1) and the toast after a merge (owner, 2026-12-04). See CLAUDE.md §4.6."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from conftest import commit_file, git
from gitcc.git.branches import delete_args, delete_refused, new_branch_args, remote_delete_refused
from gitcc.git.merge import Strategy
from gitcc.git.models import LocalBranch
from gitcc.git.push_plan import delete_remote_args
from gitcc.git.repo import PushChangedError, Repo
from gitcc.git.runner import GitError, GitRunner
from gitcc.widgets import summaries
from test_push_plan import state

PROTECTED = ("main", "master", "develop")


def run(coro):
    return asyncio.run(coro)


async def open_repo(path: Path) -> Repo:
    repo = await Repo.open(GitRunner(), path)
    await repo.refresh()
    return repo


def branch_names(repo: Path) -> set[str]:
    return set(git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").split())


# ---------------------------------------------------------------------------
# Pure rules
# ---------------------------------------------------------------------------


def test_delete_refused_rules():
    """Delete branch… never offers the current branch, a protected one
    (safety.protected_branches) or a branch that is not local (no remote deletion,
    owner 2026-12-03); any other local branch can go."""
    s = replace(state(head="feature"), local_branches=(
        LocalBranch("feature", None, True), LocalBranch("develop", None, False), LocalBranch("old", None, False)))
    assert "switch to another branch" in delete_refused(s, "feature", PROTECTED)
    assert "protected" in delete_refused(s, "develop", PROTECTED)
    assert "not a local branch" in delete_refused(s, "origin/main", PROTECTED)
    assert delete_refused(s, "old", PROTECTED) is None
    assert delete_refused(None, "old", PROTECTED) == "No repository open."


def test_branch_commands():
    """The exact commands: a new branch never tracks anything (--no-track) and starts
    from a full refs/heads/ name (a tag or remote branch of that name never wins);
    deleting uses -d, and -D only when asked; names always after --end-of-options."""
    assert new_branch_args("topic", "main", True) == [
        "switch", "--no-track", "--no-overwrite-ignore", "-c", "topic", "--end-of-options", "refs/heads/main"]
    assert new_branch_args("topic", "main", False) == [
        "branch", "--no-track", "--end-of-options", "topic", "refs/heads/main"]
    assert delete_args("old", False) == ["branch", "-d", "--end-of-options", "old"]
    assert delete_args("old", True) == ["branch", "-D", "--end-of-options", "old"]


def test_merge_done_toast_texts():
    """The toast after a merge says what the branch got and what is left to push:
    own commits are told apart only when the source is the remote branch itself;
    a fast-forward says so; an up-to-date merge claims nothing."""
    assert summaries.merge_done("develop", "origin/develop", 3, True, 2, "origin/develop") == (
        "develop now has 3 commits from origin/develop and 1 merge commit. "
        "To push to origin/develop: the merge commit and 1 of your own.")
    assert summaries.merge_done("develop", "origin/main", 3, True, 5, "origin/develop") == (
        "develop now has 3 commits from origin/main and 1 merge commit. 5 commits to push to origin/develop.")
    assert summaries.merge_done("main", "origin/main", 1, False, 0, "origin/main") == (
        "main now has 1 commit from origin/main (fast-forward). Nothing to push: origin/main has them all.")
    assert summaries.merge_done("main", "topic", 2, False, None, None) == "main now has 2 commits from topic (fast-forward)."
    assert summaries.merge_done("main", "topic", 0, False, 0, "origin/main") == "main was already up to date with topic"


def test_nothing_to_compare_offers_new_branch_without_remote():
    """A repository with one branch and no remote: the Branches page offers New
    branch… (Fetch could not help); with a remote it still offers Fetch."""
    alone = replace(state(remote_branches=(), compare_ref=None), remotes=())
    step = summaries.branches_message(alone, False)
    assert (step.button, step.action) == ("New branch…", "win.new-branch")
    assert summaries.branches_message(state(), False).action == "win.fetch"


# ---------------------------------------------------------------------------
# Against real repositories
# ---------------------------------------------------------------------------


def test_new_branch_problem_while_typing(setup):
    """The New branch dialog's check: empty, option-like, invalid, shorthand
    (@{-1}) and existing names are explained in words; a free valid name passes.
    Nothing is created by checking."""
    async def scenario():
        repo = await open_repo(setup.alice)
        problems = {name: await repo.new_branch_problem(name)
                    for name in ("", "-x", "has space", "a..b", "@{-1}", "main", "feature/login")}
        return problems

    problems = run(scenario())
    assert "Enter a name" in problems[""]
    assert "cannot start with '-'" in problems["-x"]
    for bad in ("has space", "a..b", "@{-1}"):
        assert "Not a valid branch name" in problems[bad]
    assert "exists already" in problems["main"]
    assert problems["feature/login"] is None
    assert branch_names(setup.alice) == {"main"}


def test_delete_merged_branch_uses_d(setup):
    """A branch whose commits are all in the current branch: nothing is listed, the
    plan uses plain -d, and the branch is gone afterwards."""
    git(setup.alice, "switch", "-q", "-c", "done")
    commit_file(setup.alice, "d.txt", "d\n", "Done work")
    git(setup.alice, "switch", "-q", "main")
    git(setup.alice, "merge", "-q", "--ff-only", "done")

    async def scenario():
        repo = await open_repo(setup.alice)
        plan = await repo.delete_plan("done")
        assert plan.unique == () and plan.force is False
        await repo.delete_branch(plan)

    run(scenario())
    assert branch_names(setup.alice) == {"main"}


def test_delete_unmerged_branch_lists_commits_then_D(setup):
    """A branch with commits nowhere else: the plan lists exactly them and needs -D
    (deleting loses them, so the dialog shows them before "Delete anyway")."""
    git(setup.alice, "switch", "-q", "-c", "idea")
    commit_file(setup.alice, "i.txt", "1\n", "Idea one")
    commit_file(setup.alice, "i.txt", "2\n", "Idea two")
    git(setup.alice, "switch", "-q", "main")

    async def scenario():
        repo = await open_repo(setup.alice)
        plan = await repo.delete_plan("idea")
        assert [c.summary for c in plan.unique] == ["Idea two", "Idea one"]
        assert plan.force is True
        await repo.delete_branch(plan)

    run(scenario())
    assert branch_names(setup.alice) == {"main"}


def test_delete_branch_pushed_to_its_upstream(setup):
    """Commits that are on the branch's own upstream are not lost: nothing listed,
    -d (git accepts a branch merged into its upstream)."""
    git(setup.alice, "switch", "-q", "-c", "shared")
    commit_file(setup.alice, "s.txt", "s\n", "Shared work")
    git(setup.alice, "push", "-q", "-u", "origin", "shared")
    git(setup.alice, "switch", "-q", "main")

    async def scenario():
        repo = await open_repo(setup.alice)
        plan = await repo.delete_plan("shared")
        assert plan.unique == () and plan.force is False and plan.upstream == "origin/shared"
        await repo.delete_branch(plan)

    run(scenario())
    assert branch_names(setup.alice) == {"main"}


def test_delete_branch_merged_here_but_upstream_behind(setup):
    """Commits in the current branch but not on the branch's upstream: nothing is
    lost, but git's -d checks only the upstream and would refuse, so the plan uses -D
    (the dialog explains it) and the branch is deleted."""
    git(setup.alice, "switch", "-q", "-c", "feat")
    git(setup.alice, "push", "-q", "-u", "origin", "feat")
    commit_file(setup.alice, "f.txt", "f\n", "Feat work")
    git(setup.alice, "switch", "-q", "main")
    git(setup.alice, "merge", "-q", "--ff-only", "feat")

    async def scenario():
        repo = await open_repo(setup.alice)
        plan = await repo.delete_plan("feat")
        assert plan.unique == () and plan.force is True
        await repo.delete_branch(plan)

    run(scenario())
    assert branch_names(setup.alice) == {"main"}


def test_delete_guards(setup):
    """Refused before git runs: the current branch, a protected branch (develop by
    default), a remote branch, a name that is no branch; nothing is deleted."""
    git(setup.alice, "branch", "develop")

    async def scenario():
        repo = await open_repo(setup.alice)
        for name, words in (("main", "switch to another branch"), ("develop", "protected"),
                            ("origin/main", "not a local branch"), ("nope", "not a local branch")):
            with pytest.raises(ValueError, match=words):
                await repo.delete_plan(name)

    run(scenario())
    assert branch_names(setup.alice) == {"main", "develop"}


def test_delete_refused_when_branch_moved(setup):
    """A commit on the branch after the dialog was shown (e.g. in a terminal): the
    shown list is no longer the truth, so nothing is deleted."""
    git(setup.alice, "switch", "-q", "-c", "moving")
    commit_file(setup.alice, "m.txt", "1\n", "First")
    git(setup.alice, "switch", "-q", "main")

    async def scenario():
        repo = await open_repo(setup.alice)
        plan = await repo.delete_plan("moving")
        git(setup.alice, "switch", "-q", "moving")
        commit_file(setup.alice, "m.txt", "2\n", "Second, after the dialog")
        git(setup.alice, "switch", "-q", "main")
        with pytest.raises(ValueError, match="changed since you were asked"):
            await repo.delete_branch(plan)

    run(scenario())
    assert "moving" in branch_names(setup.alice)


# -- the upstream too, only when in sync (owner, 2026-12-04) ---------------------------


def _shared_branch(setup, name: str = "shared") -> None:
    """On alice: `name` with one commit, pushed with -u (in sync), back on main."""
    git(setup.alice, "switch", "-q", "-c", name)
    commit_file(setup.alice, f"{name}.txt", "s\n", f"{name} work")
    git(setup.alice, "push", "-q", "-u", "origin", name)
    git(setup.alice, "switch", "-q", "main")


def remote_branches(remote: Path) -> set[str]:
    return set(git(remote, "for-each-ref", "--format=%(refname:short)", "refs/heads").split())


def test_delete_remote_args_use_a_lease():
    """Deleting the remote branch names the remote and the full ref after
    --end-of-options, sends no tags or submodules, and is guarded by a lease on the
    exact id shown (the one allowed --force-with-lease: it forces nothing, git
    refuses if the branch moved); never a plain --force, never a short id."""
    oid = "a" * 40
    assert delete_remote_args("origin", "feature", oid) == [
        "push", "--no-recurse-submodules", "--no-follow-tags", f"--force-with-lease=refs/heads/feature:{oid}",
        "--end-of-options", "origin", ":refs/heads/feature"]
    assert "--force" not in delete_remote_args("origin", "feature", oid)
    for bad in ("abc1234", "HEAD", "--all"):
        with pytest.raises(ValueError):
            delete_remote_args("origin", "feature", bad)


def test_remote_delete_refused_rules():
    """The upstream goes with its local branch only if it is a remote branch of a
    known remote, not protected, not the remote's default branch, and not also the
    current branch's upstream."""
    s = state(head="main", upstream="origin/topic")
    assert "no remote branch" in remote_delete_refused(s, None, None, PROTECTED, "main")
    assert "not on a remote" in remote_delete_refused(s, "nas", "x", PROTECTED, "main")
    assert "protected" in remote_delete_refused(s, "origin", "develop", PROTECTED, "main")
    assert "default branch" in remote_delete_refused(s, "origin", "trunk", PROTECTED, "trunk")
    assert "upstream of the current branch" in remote_delete_refused(s, "origin", "topic", PROTECTED, "main")
    assert remote_delete_refused(s, "origin", "feature", PROTECTED, "main") is None


def test_delete_dialog_texts():
    """The dialog says in sync or not (with ↑↓, always "as of the last fetch") and
    how far the branch is from each protected branch, "fully merged" when it has
    nothing they lack."""
    assert summaries.sync_sentence("f", "origin/f", 0, 0, "3 h ago") == (
        "f and origin/f are in sync (as of the last fetch, 3 h ago).")
    assert summaries.sync_sentence("f", "origin/f", 2, 1, "3 h ago") == (
        "f is not in sync with origin/f: ↑2 ↓1 (as of the last fetch, 3 h ago).")
    assert summaries.protected_distance([("develop", 2, 5), ("origin/main", 0, 3)]) == [
        ("develop", "↑2 only here · ↓5 only there"),
        ("origin/main", "↑0 only here · ↓3 only there · fully merged")]


def test_delete_local_and_remote_when_in_sync(setup):
    """In sync: the plan offers the remote branch too, with its push URLs and the
    distance to the protected branches; deleting both removes the branch on the
    remote, its remote-tracking branch and the local branch."""
    _shared_branch(setup)

    async def scenario():
        repo = await open_repo(setup.alice)
        plan = await repo.delete_plan("shared")
        assert plan.in_sync and plan.remote_refused is None
        assert (plan.remote, plan.remote_branch) == ("origin", "shared")
        assert plan.push_urls == (str(setup.remote),)
        assert ("main", 1, 0) in plan.protected and ("origin/main", 1, 0) in plan.protected
        assert [c.summary for c in plan.lost_if_both] == ["shared work"]
        await repo.delete_branch(plan, with_remote=True)

    run(scenario())
    assert remote_branches(setup.remote) == {"main"}
    assert branch_names(setup.alice) == {"main"}
    assert "origin/shared" not in git(setup.alice, "branch", "-r")


def test_delete_local_only_keeps_the_remote(setup):
    """"Delete local only" on a branch in sync: the remote branch stays."""
    _shared_branch(setup)

    async def scenario():
        repo = await open_repo(setup.alice)
        await repo.delete_branch(await repo.delete_plan("shared"))

    run(scenario())
    assert remote_branches(setup.remote) == {"main", "shared"}
    assert branch_names(setup.alice) == {"main"}


def test_remote_not_offered_when_not_in_sync(setup):
    """Local commits not on the upstream: the plan says not in sync (↑1) and the
    remote branch cannot be deleted with it, even if asked; nothing is deleted."""
    _shared_branch(setup)
    git(setup.alice, "switch", "-q", "shared")
    commit_file(setup.alice, "more.txt", "m\n", "Not pushed")
    git(setup.alice, "switch", "-q", "main")

    async def scenario():
        repo = await open_repo(setup.alice)
        plan = await repo.delete_plan("shared")
        assert not plan.in_sync and (plan.upstream_ahead, plan.upstream_behind) == (1, 0)
        with pytest.raises(ValueError, match="cannot be deleted"):
            await repo.delete_branch(plan, with_remote=True)

    run(scenario())
    assert remote_branches(setup.remote) == {"main", "shared"}
    assert "shared" in branch_names(setup.alice)


def test_remote_deletion_refused_when_someone_pushed(setup):
    """Bob pushed to the branch after Alice's last fetch: her view says in sync, but
    the lease makes git refuse, so the remote branch keeps Bob's commit and Alice's
    local branch stays too."""
    _shared_branch(setup)
    git(setup.bob, "fetch", "-q")
    git(setup.bob, "switch", "-q", "shared")
    commit_file(setup.bob, "bob.txt", "b\n", "Bob's work")
    git(setup.bob, "push", "-q", "origin", "shared")
    bob_tip = git(setup.bob, "rev-parse", "HEAD").strip()

    async def scenario():
        repo = await open_repo(setup.alice)
        plan = await repo.delete_plan("shared")
        assert plan.in_sync  # as of Alice's last fetch
        with pytest.raises(GitError):
            await repo.delete_branch(plan, with_remote=True)

    run(scenario())
    assert git(setup.remote, "rev-parse", "refs/heads/shared").strip() == bob_tip
    assert "shared" in branch_names(setup.alice)


def test_remote_deletion_refused_when_push_urls_changed(setup, tmp_path):
    """The push URL changed after the dialog was shown: nothing is deleted, on the
    remote or here."""
    _shared_branch(setup)
    other = tmp_path / "other.git"
    git(tmp_path, "init", "-q", "--bare", str(other))

    async def scenario():
        repo = await open_repo(setup.alice)
        plan = await repo.delete_plan("shared")
        git(setup.alice, "remote", "set-url", "--push", "origin", str(other))
        with pytest.raises(PushChangedError):
            await repo.delete_branch(plan, with_remote=True)

    run(scenario())
    assert remote_branches(setup.remote) == {"main", "shared"}
    assert "shared" in branch_names(setup.alice)


def test_merge_outcome_counts(setup):
    """What the merge toast reports: a fast-forward brings the commits and no merge
    commit; a merge commit is counted apart from the commits it brought."""
    git(setup.alice, "switch", "-q", "-c", "topic")
    commit_file(setup.alice, "t1.txt", "1\n", "Topic one")
    commit_file(setup.alice, "t2.txt", "2\n", "Topic two")
    git(setup.alice, "switch", "-q", "main")

    async def scenario():
        repo = await open_repo(setup.alice)
        before = (await repo.head_commit())[0]
        assert await repo.merge("topic", Strategy.FAST_FORWARD) is True
        ff = await repo.merge_outcome(before)
        git(setup.alice, "switch", "-q", "topic")
        commit_file(setup.alice, "t3.txt", "3\n", "Topic three")
        git(setup.alice, "switch", "-q", "main")
        commit_file(setup.alice, "m.txt", "m\n", "Main own")
        await repo.refresh()
        before = (await repo.head_commit())[0]
        assert await repo.merge("topic", Strategy.MERGE_COMMIT) is True
        return ff, await repo.merge_outcome(before)

    ff, merged = run(scenario())
    assert (ff.brought, ff.merge_commit) == (2, False)
    assert (merged.brought, merged.merge_commit) == (1, True)
