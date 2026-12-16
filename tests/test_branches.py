"""Branches page (CLAUDE.md §4.6): comparison, cherry-pick rules, chained dry run,
cherry-pick execution, conflicts, Continue and Abort."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from conftest import commit_file, git
from gitcc.git import parsers
from gitcc.git.branches import (
    cherry_pick_args,
    cherry_pick_blocked,
    cherry_verdict,
    not_pickable,
    pick_order,
)
from gitcc.git.merge import Badge, Strategy
from gitcc.git.models import (
    BranchHeader,
    CherryPickPreview,
    CompareCommit,
    ConfigValue,
    FileChange,
    Identity,
    Operation,
    RepoState,
    StatusResult,
)
from gitcc.git.repo import Repo
from gitcc.git.runner import GitError, GitRunner

A1, B1, C1, D1 = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)


def run(coro):
    return asyncio.run(coro)


async def open_repo(path: Path) -> Repo:
    repo = await Repo.open(GitRunner(), path)
    await repo.refresh()
    return repo


def commit(oid: str, parents: tuple[str, ...] = ("p" * 40,), equivalent: bool = False) -> CompareCommit:
    return CompareCommit(oid, oid[:7], f"summary {oid[:1]}", "Alice", 0, parents, equivalent)


def state(changes=(), operation=Operation.NONE, identity=True) -> RepoState:
    who = ConfigValue("Alice", "local", "file:.git/config")
    return RepoState(
        root=Path("/repo"),
        status=StatusResult(BranchHeader("abc", "main"), tuple(changes)),
        local_branches=(), remote_branches=(), remotes=(),
        identity=Identity(who, who) if identity else Identity(None, None),
        operation=operation, last_fetch=None,
        compare_ref=None, compare_ahead=None, compare_behind=None,
    )


def oid_of(repo: Path, summary: str) -> str:
    """Full id of the commit with this summary (on any branch)."""
    return git(repo, "log", "--all", "--format=%H", "--fixed-strings", f"--grep={summary}").split()[0]


def _topic(setup) -> dict[str, str]:
    """On alice: branch "topic" from main with four commits; "Notes y" builds on
    "Notes x" (it cannot apply without it). Back on main afterwards."""
    git(setup.alice, "switch", "-q", "-c", "topic")
    commit_file(setup.alice, "a.txt", "a\n", "Add a")
    commit_file(setup.alice, "notes.txt", "x\n", "Notes x")
    commit_file(setup.alice, "notes.txt", "y\n", "Notes y")
    commit_file(setup.alice, "b.txt", "b\n", "Add b")
    git(setup.alice, "switch", "-q", "main")
    return {s: oid_of(setup.alice, s) for s in ("Add a", "Notes x", "Notes y", "Add b")}


def _snapshot(repo_dir: Path) -> tuple[str, str, str]:
    """Working tree, index and refs, to prove that something changed nothing."""
    return (
        git(repo_dir, "status", "--porcelain=v2", "--untracked-files=all"),
        git(repo_dir, "reflog", "--all"),
        git(repo_dir, "for-each-ref"),
    )


# ---------------------------------------------------------------------------
# Pure rules and parsers
# ---------------------------------------------------------------------------


def test_pick_order_is_history_order():
    """Ticked commits are applied oldest first, in the order of the source branch
    history, whatever the order in which they were ticked (the source list is
    newest first)."""
    newest_first = [commit(D1), commit(C1), commit(B1), commit(A1)]
    assert pick_order(newest_first, {D1, A1}) == [A1, D1]
    assert pick_order(newest_first, {C1, B1, D1}) == [B1, C1, D1]
    assert pick_order(newest_first, set()) == []


def test_not_pickable():
    """Commits already in the current branch ("="), merge commits (would need -m)
    and root commits (no parent for the dry run) cannot be ticked."""
    assert not_pickable(commit(A1)) is None
    assert "Already" in not_pickable(commit(A1, equivalent=True))
    assert "Merge" in not_pickable(commit(A1, parents=(B1, C1)))
    assert "First commit" in not_pickable(commit(A1, parents=()))


def test_cherry_pick_args():
    """-x only with "Record origin"; only full hex ids reach the command line (an
    abbreviated id or anything looking like an option is refused), after
    --end-of-options."""
    assert cherry_pick_args([A1, B1], True) == ["cherry-pick", "-x", "--end-of-options", A1, B1]
    assert cherry_pick_args([A1], False) == ["cherry-pick", "--end-of-options", A1]
    for bad in ("abc1234", "--abort", "A" * 40, "HEAD"):
        with pytest.raises(ValueError):
            cherry_pick_args([bad], True)


def test_cherry_pick_blocked():
    """Like a merge, a cherry-pick needs a clean working tree for tracked files;
    it also needs an identity (it makes commits) and no merge in progress."""
    modified = FileChange("a.txt", ".", "M", "ordinary")
    untracked = FileChange("n.txt", "?", "?", "untracked")
    assert cherry_pick_blocked(state([untracked])) is None
    assert "uncommitted" in cherry_pick_blocked(state([modified]))
    assert "name and email" in cherry_pick_blocked(state(identity=False))
    assert "merge" in cherry_pick_blocked(state(operation=Operation.MERGE))
    assert "cherry-pick" in cherry_pick_blocked(state(operation=Operation.CHERRY_PICK))


def test_cherry_verdicts():
    """Badge: clean (check icon, never success green), a conflict naming the
    commit and the number of files ("… anyway" + confirmation), or a commit that
    would change nothing (blocked: git would stop on it)."""
    shorts = {A1: "aaaaaaa", B1: "bbbbbbb"}
    v = cherry_verdict(CherryPickPreview((A1, B1)), shorts)
    assert v.text == "No conflicts expected" and v.badge is Badge.OK and v.can_run and not v.risky
    v = cherry_verdict(CherryPickPreview((A1, B1), conflict_commit=B1, conflicts=("x", "y")), shorts)
    assert v.text == "Conflict in commit bbbbbbb (2 files)" and v.can_run and v.risky
    v = cherry_verdict(CherryPickPreview((A1,), empty_commit=A1), shorts)
    assert "aaaaaaa would change nothing" in v.text and not v.can_run


def test_parse_commits_with_files_counts_numstat_entries():
    """The revised page shows the number of files per commit (M18): counted from
    --numstat -z entries (a binary file as "-", a rename once although it carries two
    paths), never from git's translated "3 files changed" text; a commit without
    files (a merge with no change against its first parent) counts 0. The commit
    date comes last and orders the lists by time (M25); the author date stays."""
    sep, rs = "\x1f", "\x1e"
    data = (f"{rs}<{sep}{A1}{sep}aaaaaaa{sep}Add{sep}Alice{sep}100{sep}{B1}{sep}150\n\n"
            "12\t3\ta.txt\0-\t-\timg.png\0" "1\t1\t\0old name.txt\0new name.txt\0"
            f"{rs}={sep}{C1}{sep}ccccccc{sep}Empty merge{sep}Bob{sep}200{sep}{A1} {B1}{sep}200\n\0"
            f"{rs}>{sep}{D1}{sep}ddddddd{sep}Tab\tin name{sep}Eve{sep}300{sep}{sep}900\n\n"
            "0\t1\tweird\tname.txt\0").encode()
    a, c, d = parsers.parse_commits_with_files(data)
    assert (a.oid, a.files, a.equivalent, a.parents) == (A1, 3, False, (B1,))
    assert (a.timestamp, a.committed, a.when) == (100, 150, 150)
    assert (c.files, c.equivalent, c.is_merge) == (0, True, True)
    assert (d.summary, d.files, d.parents, d.when) == ("Tab\tin name", 1, (), 900)


def test_patch_key_ignores_what_patch_id_ignores():
    """Two "=" commits are paired when their changes are the same (M25): hunk line
    numbers (the copy sits elsewhere in the file), index lines (other blob ids) and
    whitespace do not matter; a different change, or the same change to another
    file, does."""
    from gitcc.git.branches import patch_key
    original = ("diff --git a/a.txt b/a.txt\nindex 111..222 100644\n--- a/a.txt\n+++ b/a.txt\n"
                "@@ -3 +3 @@\n-old\n+new\n")
    copy = original.replace("index 111..222", "index 333..444").replace("@@ -3 +3 @@", "@@ -9 +9 @@ ctx")
    assert patch_key(original) == patch_key(copy)
    assert patch_key(original) == patch_key(original.replace("+new", "+  new"))
    assert patch_key(original) != patch_key(original.replace("+new", "+newer"))
    assert patch_key(original) != patch_key(original.replace("a.txt", "b.txt"))


def test_pair_equivalents_only_when_unambiguous():
    """A pair is made only where one change is on exactly one commit of each side;
    the same change twice on a side leaves those unpaired (which goes with which
    would be a guess), and a change only on one side has no partner."""
    from gitcc.git.branches import pair_equivalents
    assert pair_equivalents({A1: "k1", B1: "k2"}, {C1: "k1", D1: "k3"}) == ((A1, C1),)
    assert pair_equivalents({A1: "k1", B1: "k1"}, {C1: "k1"}) == ()
    assert pair_equivalents({A1: "k1"}, {C1: "k1", D1: "k1"}) == ()
    assert pair_equivalents({}, {C1: "k1"}) == ()


def test_merge_into_protected_branch_always_asks():
    """Merging into one of safety.protected_branches (main, master, develop) always
    asks first (owner, 2026-12-03); other branches only when conflicts are expected."""
    from gitcc.git.merge import into_protected
    assert into_protected("develop", ["main", "master", "develop"])
    assert not into_protected("feature/login", ["main", "master", "develop"])
    assert not into_protected(None, ["main"]) and not into_protected("main", None)


def test_freshness_row_warns_when_old_or_never():
    """The Branches page keeps the remote branches easy to update without fetching by
    itself: it says how old they are, as a warning (icon too) when never fetched or
    older than fetch.warning_hours."""
    from gitcc.widgets import summaries
    assert summaries.freshness(None, 24, 1000.0) == (
        "Never fetched: the remote branches here may be missing or old", True)
    assert summaries.freshness(1000.0 - 3 * 3600, 24, 1000.0) == (
        "Remote branches as of the last fetch, 3 h ago", False)
    text, warn = summaries.freshness(1000.0 - 3 * 86400, 24, 1000.0)
    assert text.endswith("3 days ago") and warn


def test_parse_parents_todo_and_tree():
    """rev-list --parents lines, the sequencer todo list (pick lines only) and the
    tree id at the start of merge-tree's -z output."""
    assert parsers.parse_parents(f"{A1} {B1}\n{C1}\n{D1} {A1} {B1}\n") == {
        A1: (B1,), C1: (), D1: (A1, B1)}
    todo = "# comment\npick 1234abc Fix it\npick 5678def Add b\n\n"
    assert parsers.parse_sequencer_todo(todo) == ("1234abc", "5678def")
    assert parsers.parse_merge_tree_oid(b"4b825dc6\0a.txt\0\0") == "4b825dc6"


# ---------------------------------------------------------------------------
# Integration on temporary repositories
# ---------------------------------------------------------------------------


def test_compare_marks_equivalent_commits(setup):
    """Each side lists only its own commits since the branches diverged, newest
    first. A commit already copied to the current branch is marked "=" on both
    sides (so it cannot be ticked again); the common ancestor and the files the
    source changed since then are reported. A dry run of the copied commit says it
    would change nothing. The two "=" commits are paired (M25: the same dot on both
    sides).
    """
    oids = _topic(setup)
    initial = git(setup.alice, "rev-parse", "main").strip()
    # -x changes the message: a plain cherry-pick onto the original's own parent,
    # within the same second, would recreate the very same commit (same hash), and
    # "Add a" would become common history instead of an equivalent copy.
    git(setup.alice, "cherry-pick", "-x", oids["Add a"])
    copied = git(setup.alice, "rev-parse", "HEAD").strip()
    commit_file(setup.alice, "m.txt", "m\n", "Main work")

    async def scenario():
        repo = await open_repo(setup.alice)
        comparison = await repo.compare("topic")
        assert [c.summary for c in comparison.source_commits] == ["Add b", "Notes y", "Notes x", "Add a"]
        assert [c.equivalent for c in comparison.source_commits] == [False, False, False, True]
        assert [c.summary for c in comparison.current_commits] == ["Main work", "Add a"]
        assert [c.equivalent for c in comparison.current_commits] == [False, True]
        assert comparison.base.oid == initial
        assert sorted(f.path for f in comparison.changes.files) == ["a.txt", "b.txt", "notes.txt"]
        assert comparison.pairs == ((oids["Add a"], copied),)

        preview = await repo.cherry_pick_preview([oids["Add a"]])
        assert preview.empty_commit == oids["Add a"] and preview.conflict_commit is None

    run(scenario())


def test_compare_counts_files_and_lists_common_history(setup):
    """Each side's own commits carry their number of files; below them the page shows
    the history both share, newest first from the common ancestor, a few at a time
    ("Show more" asks for more and says when older ones exist)."""
    initial = git(setup.alice, "rev-parse", "main").strip()
    for i in range(3):
        commit_file(setup.alice, f"shared{i}.txt", f"{i}\n", f"Shared {i}")
    git(setup.alice, "switch", "-q", "-c", "topic")
    commit_file(setup.alice, "t1.txt", "1\n", "Topic one file")
    (setup.alice / "t2.txt").write_text("2\n")
    (setup.alice / "t3.txt").write_text("3\n")
    git(setup.alice, "add", "--", "t2.txt", "t3.txt")
    git(setup.alice, "commit", "-q", "-m", "Topic two files")
    git(setup.alice, "switch", "-q", "main")

    async def scenario():
        repo = await open_repo(setup.alice)
        comparison = await repo.compare("topic", common=2)
        assert [(c.summary, c.files) for c in comparison.source_commits] == [
            ("Topic two files", 2), ("Topic one file", 1)]
        assert comparison.current_commits == ()
        assert [c.summary for c in comparison.common] == ["Shared 2", "Shared 1"]
        assert comparison.common[0].oid == comparison.base.oid and comparison.common_more
        more = await repo.compare("topic", common=20)
        assert more.common[-1].oid == initial and not more.common_more
        assert not any(c.equivalent for c in more.common)

    run(scenario())


def test_default_merge_of_the_remote_branch_just_moves_forward(setup):
    """The owner's case (2026-12-03): merging origin/main into a main that has nothing
    of its own must not create a merge commit (which then waits to be pushed): the
    default mode fast-forwards, so nothing is left to push."""
    commit_file(setup.bob, "b.txt", "b\n", "Bob's work")
    git(setup.bob, "push", "-q", "origin", "main")
    git(setup.alice, "fetch", "-q", "origin")

    async def scenario():
        repo = await open_repo(setup.alice)
        from gitcc.git.merge import Strategy
        assert await repo.merge("origin/main", Strategy.FAST_FORWARD) is True
        state = await repo.refresh()
        assert state.compare_ahead == 0 and state.compare_behind == 0

    run(scenario())
    assert git(setup.alice, "rev-parse", "main") == git(setup.alice, "rev-parse", "origin/main")


def test_overwrite_with_the_remote_branch(setup):
    """"Overwrite main with origin/main": the plan lists what is thrown away (the
    commit only main has, the uncommitted change, the untracked file that the remote
    branch replaces); then main is exactly origin/main, other untracked files stay.
    A commit made after the plan refuses it with nothing changed."""
    commit_file(setup.bob, "b.txt", "b\n", "Bob's work")
    git(setup.bob, "push", "-q", "origin", "main")
    git(setup.alice, "fetch", "-q", "origin")
    commit_file(setup.alice, "mine.txt", "m\n", "Alice's local work")
    (setup.alice / "README.md").write_text("edited\n")
    (setup.alice / "b.txt").write_text("untracked copy\n")
    (setup.alice / "keep.txt").write_text("keep\n")

    async def scenario():
        repo = await open_repo(setup.alice)
        plan = await repo.overwrite_plan("origin/main")
        assert [c.summary for c in plan.lost_commits] == ["Alice's local work"]
        assert plan.dirty == ("README.md",) and plan.replaced == ("b.txt",)
        commit_file(setup.alice, "later.txt", "l\n", "Made after the plan")
        with pytest.raises(ValueError, match="changed since"):
            await repo.overwrite(plan)
        plan = await repo.overwrite_plan("origin/main")
        await repo.overwrite(plan)
        with pytest.raises(ValueError):
            await repo.overwrite_plan("main")  # a local branch never overwrites

    run(scenario())
    assert git(setup.alice, "rev-parse", "main") == git(setup.alice, "rev-parse", "origin/main")
    assert (setup.alice / "README.md").read_text() == "hello\n"
    assert (setup.alice / "keep.txt").read_text() == "keep\n"


def test_ignored_files_are_never_replaced_unseen(setup):
    """An ignored file is not in the status, but `reset --hard`, `switch` and `merge`
    replace it when the other side tracks a file of that name: a local .env, never
    committed, lost for good (security review 2026-12-14, H1). Overwrite lists it as
    replaced before asking; switch and merge refuse (--no-overwrite-ignore), with
    plain words, and the file keeps its content."""
    commit_file(setup.bob, ".env", "THEIRS=1\n", "Bob commits a .env")
    git(setup.bob, "push", "-q", "origin", "main")
    git(setup.alice, "fetch", "-q", "origin")
    git(setup.alice, "switch", "-q", "-c", "with-env", "origin/main")
    git(setup.alice, "switch", "-q", "main")
    (setup.alice / ".git/info/exclude").write_text(".env\n")
    (setup.alice / ".env").write_text("MINE=secret\n")

    async def scenario():
        repo = await open_repo(setup.alice)
        assert not any(c.path == ".env" for c in repo.state.status.changes)  # ignored: not in the status
        plan = await repo.overwrite_plan("origin/main")
        assert ".env" in plan.replaced
        with pytest.raises(GitError) as switched:
            await repo.switch("with-env")
        assert "cannot be recovered" in (switched.value.explanation or "")
        with pytest.raises(GitError):
            await repo.merge("origin/main", Strategy.FF_ONLY)

    run(scenario())
    assert (setup.alice / ".env").read_text() == "MINE=secret\n"
    assert git(setup.alice, "branch", "--show-current").strip() == "main"
    assert not (setup.alice / "mine.txt").exists()


def test_push_after_merging_the_remote_lists_only_local_files(setup):
    """After merging origin/main into a main with its own commit, the push sends the
    local commit and the merge commit: the files sent are the local ones, not every
    file that came from origin/main (they are on the remote already). A file brought
    by merging a local-only branch is still listed (it does leave the machine)."""
    commit_file(setup.bob, "remote.txt", "r\n", "Bob's work")
    git(setup.bob, "push", "-q", "origin", "main")
    git(setup.alice, "fetch", "-q", "origin")
    commit_file(setup.alice, "mine.txt", "m\n", "Alice's work")
    git(setup.alice, "switch", "-q", "-c", "side")
    commit_file(setup.alice, ".env", "SECRET=1\n", "Side work")
    git(setup.alice, "switch", "-q", "main")
    git(setup.alice, "merge", "-q", "--no-edit", "origin/main")
    git(setup.alice, "merge", "-q", "--no-ff", "--no-edit", "side")

    async def scenario():
        repo = await open_repo(setup.alice)
        outgoing = await repo.outgoing("main", "origin", "origin/main")
        assert "remote.txt" not in outgoing.sent_paths
        assert {"mine.txt", ".env"} <= set(outgoing.sent_paths)

    run(scenario())


def test_compare_reads_shared_history_down_to_the_oldest_own_commit(setup, monkeypatch):
    """One list by time (M25): a branch with an old commit of its own that merged main
    later shares main's newer commits; all shared commits newer than its old commit
    are read, past the usual 20, so the old commit never sits below a gap of unread
    shared history. Older shared history still comes a few at a time."""
    start = int(time.time())

    def at(seconds: int) -> None:
        stamp = f"@{start + seconds} +0000"  # git's internal date format
        monkeypatch.setenv("GIT_AUTHOR_DATE", stamp)
        monkeypatch.setenv("GIT_COMMITTER_DATE", stamp)

    git(setup.alice, "switch", "-q", "-c", "topic")
    at(1000)
    commit_file(setup.alice, "old.txt", "old\n", "Old topic work")
    git(setup.alice, "switch", "-q", "main")
    for i in range(25):
        at(2000 + i)
        commit_file(setup.alice, f"main{i}.txt", f"{i}\n", f"Main {i}")
    git(setup.alice, "switch", "-q", "topic")
    at(5000)
    git(setup.alice, "merge", "-q", "--no-ff", "-m", "Merge main", "main")
    git(setup.alice, "switch", "-q", "main")

    async def scenario():
        repo = await open_repo(setup.alice)
        comparison = await repo.compare("topic")
        assert [c.summary for c in comparison.source_commits] == ["Merge main", "Old topic work"]
        assert [c.summary for c in comparison.common] == [f"Main {i}" for i in range(24, -1, -1)]
        assert comparison.common_more  # the clone's first commits, older than "Old topic work"
        assert comparison.source_commits[1].when == start + 1000

    run(scenario())


def test_compare_unrelated_histories(setup):
    """A branch with no common history: both sides list all their commits, and
    there is no common ancestor (the page says "No common history")."""
    git(setup.alice, "switch", "-q", "--orphan", "other")
    commit_file(setup.alice, "o.txt", "o\n", "Other root")
    git(setup.alice, "switch", "-q", "main")

    async def scenario():
        repo = await open_repo(setup.alice)
        comparison = await repo.compare("other")
        assert [c.summary for c in comparison.source_commits] == ["Other root"]
        assert [c.summary for c in comparison.current_commits] == ["Initial commit"]
        assert comparison.base is None and comparison.changes is None

    run(scenario())


def test_cherry_pick_preview_chains_and_changes_nothing(setup):
    """Acceptance check (CLAUDE.md §8): the chained dry run never modifies the
    working tree, index or refs. "Notes y" alone conflicts (it builds on "Notes x"),
    but after "Notes x" it applies: the dry run replays each commit on the result
    of the previous one. The real cherry-pick then stops on the same commit with
    the same conflicted file as predicted.
    """
    oids = _topic(setup)
    (setup.alice / "untracked.txt").write_text("u\n")
    before = _snapshot(setup.alice)

    async def scenario():
        repo = await open_repo(setup.alice)
        clean = await repo.cherry_pick_preview([oids["Notes x"], oids["Notes y"], oids["Add b"]])
        assert clean.conflict_commit is None and clean.empty_commit is None

        alone = await repo.cherry_pick_preview([oids["Add a"], oids["Notes y"], oids["Add b"]])
        assert alone.conflict_commit == oids["Notes y"]
        assert alone.conflicts == ("notes.txt",)
        return alone

    predicted = run(scenario())
    assert _snapshot(setup.alice) == before

    async def real():
        repo = await open_repo(setup.alice)
        assert await repo.cherry_pick([oids["Add a"], oids["Notes y"], oids["Add b"]], True) is False
        state = await repo.refresh()
        assert state.operation is Operation.CHERRY_PICK
        assert tuple(c.path for c in state.status.changes if c.is_conflicted) == predicted.conflicts
        progress = await repo.cherry_pick_progress()
        assert progress.current.oid == predicted.conflict_commit
        assert progress.remaining == 1  # "Add b" is still waiting

    run(real())


def test_cherry_pick_applies_oldest_first(setup):
    """Ticking "Add b" before "Add a" still applies "Add a" first; with "Record
    origin" each message names the commit it was copied from (-x)."""
    oids = _topic(setup)

    async def scenario():
        repo = await open_repo(setup.alice)
        comparison = await repo.compare("topic")
        order = pick_order(comparison.source_commits, {oids["Add b"], oids["Add a"]})
        assert order == [oids["Add a"], oids["Add b"]]
        assert await repo.cherry_pick(order, record_origin=True) is True
        state = await repo.refresh()
        assert state.operation is Operation.NONE

    run(scenario())
    assert git(setup.alice, "log", "-2", "--format=%s").split("\n")[:2] == ["Add b", "Add a"]
    assert f"(cherry picked from commit {oids['Add b']})" in git(setup.alice, "log", "-1", "--format=%B")


def test_cherry_pick_conflict_continue(setup):
    """After a conflict the user resolves and stages the file; Continue commits it
    without opening an editor and applies the remaining commits."""
    oids = _topic(setup)

    async def scenario():
        repo = await open_repo(setup.alice)
        assert await repo.cherry_pick([oids["Notes y"], oids["Add b"]], False) is False
        (setup.alice / "notes.txt").write_text("y\n")
        git(setup.alice, "add", "--", "notes.txt")
        assert await repo.continue_cherry_pick() is True
        state = await repo.refresh()
        assert state.operation is Operation.NONE

    run(scenario())
    assert git(setup.alice, "log", "-2", "--format=%s").split("\n")[:2] == ["Add b", "Notes y"]


def test_cherry_pick_single_commit_abort(setup):
    """A single-commit cherry-pick that stops has no todo list: the page shows the
    commit and nothing waiting. Abort restores the branch exactly as before."""
    oids = _topic(setup)
    head = git(setup.alice, "rev-parse", "HEAD")

    async def scenario():
        repo = await open_repo(setup.alice)
        assert await repo.cherry_pick([oids["Notes y"]], True) is False
        progress = await repo.cherry_pick_progress()
        assert progress.current.summary == "Notes y" and progress.remaining == 0
        await repo.abort_cherry_pick()
        assert (await repo.refresh()).operation is Operation.NONE

    run(scenario())
    assert git(setup.alice, "rev-parse", "HEAD") == head
    assert git(setup.alice, "status", "--porcelain") == ""


def test_cherry_pick_refuses_bad_commits(setup):
    """Only full ids of commits with exactly one parent are accepted: abbreviated
    ids and merge commits are refused before anything runs."""
    git(setup.alice, "switch", "-q", "-c", "side")
    commit_file(setup.alice, "s.txt", "s\n", "Side")
    git(setup.alice, "switch", "-q", "main")
    commit_file(setup.alice, "m.txt", "m\n", "Main")
    git(setup.alice, "merge", "-q", "--no-ff", "--no-edit", "side")
    merge = git(setup.alice, "rev-parse", "HEAD").strip()
    git(setup.alice, "reset", "-q", "--hard", "HEAD~1")

    async def scenario():
        repo = await open_repo(setup.alice)
        with pytest.raises(ValueError):
            await repo.cherry_pick_preview([merge])
        with pytest.raises(ValueError):
            await repo.cherry_pick([merge[:7]], True)
        with pytest.raises(ValueError):
            await repo.cherry_pick_preview([])

    run(scenario())
