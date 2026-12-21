"""Unit tests for gitcc.git.merge (rules) and the merge-tree parser."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from gitcc.git import parsers
from gitcc.git.merge import Badge, Strategy, merge_args, merge_blocked, verdict
from gitcc.git.models import (
    BranchHeader,
    FileChange,
    Identity,
    MergePreview,
    Operation,
    RepoState,
    StatusResult,
)


def state(changes=(), head="feature", oid="abc", operation=Operation.NONE) -> RepoState:
    return RepoState(
        root=Path("/repo"),
        status=StatusResult(BranchHeader(oid, head), tuple(changes)),
        local_branches=(), remote_branches=(), remotes=(),
        identity=Identity(None, None), operation=operation, last_fetch=None,
        compare_ref=None, compare_ahead=None, compare_behind=None,
    )


def preview(up_to_date=False, fast_forward=False, conflicts=()) -> MergePreview:
    return MergePreview("main", (), (), up_to_date, fast_forward, tuple(conflicts))


def test_merge_args_per_strategy():
    """The command shown on the page and the one that runs come from here: each
    strategy maps to exactly the git option the spec names, and a merge commit
    never waits for an editor (--no-edit). --end-of-options right before the ref,
    so a ref name can never be read as an option. --no-overwrite-ignore on every
    strategy: an ignored file (a local .env) is never replaced unlisted (security
    review 2026-12-14, H1); --no-autostash on every strategy: merge.autoStash never
    moves uncommitted work into a hidden stash (security audit 2026-12-21, M1).
    """
    assert merge_args("main", Strategy.FF_ONLY) == [
        "merge", "--ff-only", "--no-autostash", "--no-overwrite-ignore", "--end-of-options", "main"]
    assert merge_args("main", Strategy.MERGE_COMMIT) == [
        "merge", "--no-ff", "--no-edit", "--no-autostash", "--no-overwrite-ignore", "--end-of-options", "main"]
    assert merge_args("origin/main", Strategy.SQUASH) == [
        "merge", "--squash", "--no-autostash", "--no-overwrite-ignore", "--end-of-options", "origin/main"]
    # M33: the merge commit's message from a file (never on the command line).
    assert merge_args("main", Strategy.MERGE_COMMIT, "/tmp/m") == [
        "merge", "--no-ff", "--no-edit", "-F", "/tmp/m", "--no-autostash", "--no-overwrite-ignore",
        "--end-of-options", "main"]
    assert "-F" not in merge_args("main", Strategy.FF_ONLY, "/tmp/m")


def test_merge_blocked():
    """A merge needs a clean working tree for tracked files (untracked files are
    fine), a branch with commits, no conflicts left and no other operation running.
    """
    untracked = FileChange("new.txt", "?", "?", "untracked")
    modified = FileChange("a.txt", ".", "M", "ordinary")
    conflict = FileChange("c.txt", "U", "U", "unmerged")
    assert merge_blocked(state([untracked])) is None
    assert "uncommitted changes" in merge_blocked(state([modified]))
    assert "conflicts" in merge_blocked(state([conflict]))
    assert "Not on a branch" in merge_blocked(state(head=None))
    assert "No commits yet" in merge_blocked(state(oid=None))
    assert "rebase" in merge_blocked(state(operation=Operation.REBASE))
    assert merge_blocked(None) is not None


def test_verdicts():
    """The result badge: up to date (nothing to merge), fast-forward impossible
    for diverged histories with --ff-only, conflicts expected (merge allowed, but
    as "Merge anyway" with confirmation), or clean. A clean result is shown with
    a check icon, never with a success color (CLAUDE.md §4.6).
    """
    v = verdict(preview(up_to_date=True), Strategy.MERGE_COMMIT)
    assert v.text == "Already up to date" and not v.can_run

    v = verdict(preview(fast_forward=False), Strategy.FF_ONLY)
    assert "not possible" in v.text and not v.can_run and v.badge is Badge.ERROR

    v = verdict(preview(conflicts=["a.txt", "b.txt"]), Strategy.MERGE_COMMIT)
    assert v.text == "2 conflicts expected" and v.can_run and v.risky and v.badge is Badge.WARNING

    v = verdict(preview(fast_forward=True), Strategy.FF_ONLY)
    assert v.can_run and not v.risky and v.badge is Badge.OK

    v = verdict(preview(), Strategy.SQUASH)
    assert v.text == "No conflicts expected" and v.can_run


def test_fast_forward_when_possible_is_the_default_and_simplest():
    """The default mode (owner, 2026-12-03: always the simplest thing) is plain
    `git merge --ff` spelled out (merge.ff in the user's config cannot change it): it
    only moves the branch when it can, and says so; with both sides moved it makes a
    merge commit and says that too. (The extra commit of a merge commit where a
    fast-forward would do is said by the "Merge…" window: test_merge_choice.)"""
    assert merge_args("origin/main", Strategy.FAST_FORWARD) == [
        "merge", "--ff", "--no-edit", "--no-autostash", "--no-overwrite-ignore", "--end-of-options",
        "origin/main"]
    v = verdict(preview(fast_forward=True), Strategy.FAST_FORWARD)
    assert v.text.startswith("Fast-forward") and v.can_run and not v.risky
    v = verdict(preview(), Strategy.FAST_FORWARD)
    assert "merge commit is made" in v.text and v.can_run
    assert "2 conflicts" in verdict(preview(conflicts=["a", "b"]), Strategy.FAST_FORWARD).text


def test_overwrite_only_with_the_branch_own_remote_branch():
    """"Overwrite with …" exists only for the current branch's own remote branch (its
    upstream, or <remote>/<same name>): never with another branch, a local branch, on
    a detached HEAD, an unborn branch or during an operation."""
    from gitcc.git.merge import overwrite_refused
    tracked = replace(state(head="main"), status=StatusResult(BranchHeader("abc", "main", "origin/main"), ()))
    assert overwrite_refused(tracked, "origin/main", ["origin"]) is None
    assert overwrite_refused(state(head="main"), "nas/main", ["origin", "nas"]) is None  # same name
    assert overwrite_refused(tracked, "origin/develop", ["origin"]) is not None
    assert overwrite_refused(tracked, "develop", ["origin"]) is not None  # a local branch
    assert overwrite_refused(tracked, "feature/x", ["origin"]) is not None  # "feature" is no remote
    assert overwrite_refused(state(head=None), "origin/main", ["origin"]) is not None
    assert overwrite_refused(state(head="main", oid=None), "origin/main", ["origin"]) is not None
    busy = state(head="main", operation=Operation.MERGE)
    assert overwrite_refused(busy, "origin/main", ["origin"]) is not None


def test_parse_merge_tree_conflicts():
    """merge-tree -z --name-only output: tree id, conflicted paths, an empty
    field, then messages. Only the paths are read; message text (localized, may
    contain file names) must never be taken for a conflicted path.
    """
    data = (b"4b825dc\0src/a b.py\0README.md\0\0"
            b"1\0README.md\0Auto-merging\0Auto-merging README.md\n\0")
    assert parsers.parse_merge_tree_conflicts(data) == ("src/a b.py", "README.md")
    assert parsers.parse_merge_tree_conflicts(b"4b825dc\0\0") == ()
