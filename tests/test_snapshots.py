"""Sidebar badges (milestone 22, decision D2): snapshots of what gitcc saw in a
repository when it was last open, their sums per group, and what settings.json keeps
of them. No display needed."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from conftest import commit_file, git
from gitcc import snapshots
from gitcc.git.repo import Repo
from gitcc.git.runner import GitRunner
from gitcc.groups import RepoGroups
from gitcc.settings import Settings
from gitcc.snapshots import Snapshot


def state_of(path: Path):
    async def scenario():
        repo = await Repo.open(GitRunner(), path)
        return await repo.refresh()
    return asyncio.run(scenario())


def test_snapshot_counts_from_a_real_repository(setup):
    """Changes (staged, unstaged and untracked) and commits ahead of the upstream are
    counted as the refresh saw them; trusted programs mean nothing to review."""
    commit_file(setup.alice, "one.txt", "1\n", "Local commit")
    (setup.alice / "README.md").write_text("changed\n")
    (setup.alice / "new.txt").write_text("new\n")
    snapshot = snapshots.from_state(state_of(setup.alice), now=1000.0)
    assert snapshot == Snapshot(changes=2, ahead=1, behind=0, review=False, time=1000.0)


def test_no_upstream_means_no_sync_counts(setup):
    """A branch without an upstream has nothing to compare with: no ↑↓ badge, rather
    than a misleading "0"."""
    git(setup.alice, "switch", "-q", "-c", "topic")
    snapshot = snapshots.from_state(state_of(setup.alice), now=0.0)
    assert snapshot.ahead is None and snapshot.behind is None
    badges, _note = snapshots.repo_badges(snapshot, now=0.0, live=True)
    assert badges == []


def test_untrusted_programs_are_a_review_badge(setup):
    """A repository whose own configuration names programs (here a filter) waits for
    review: the sidebar shows ⚠ for it, also when it is not open."""
    git(setup.alice, "config", "filter.x.clean", "cat")
    snapshot = snapshots.from_state(state_of(setup.alice), now=0.0)
    assert snapshot.review is True
    badges, _note = snapshots.repo_badges(snapshot, now=0.0, live=False)
    assert [b.warning for b in badges] == [True]


def test_stored_snapshot_holds_counts_and_time_only(setup, tmp_path):
    """Privacy: settings.json gets numbers and a time, never a file name, branch name,
    remote name or URL from inside the repository."""
    git(setup.alice, "switch", "-q", "-c", "secret-branch-name")
    (setup.alice / "secret-file-name.txt").write_text("x\n")
    stored = snapshots.to_dict(snapshots.from_state(state_of(setup.alice), now=5.0))
    assert set(stored) == {"changes", "ahead", "behind", "review", "time"}
    assert all(v is None or isinstance(v, (int, float, bool)) for v in stored.values())
    text = json.dumps(stored)
    for name in ("secret", "origin", "remote.git", "txt"):
        assert name not in text


def test_malformed_stored_snapshots_are_skipped():
    """A hand-edited settings.json must not crash the sidebar: wrong types and
    negative counts are dropped, valid entries stay."""
    good = {"changes": 1, "ahead": None, "behind": 2, "review": False, "time": 3}
    loaded = snapshots.load_all({
        "/a": good,
        "/b": {"changes": -1, "review": False, "time": 1},
        "/c": {"changes": "3", "review": False, "time": 1},
        "/d": {"changes": 1, "review": "no", "time": 1},
        "/e": {"changes": 1, "review": False, "time": True},
        "/f": "nonsense",
    })
    assert list(loaded) == ["/a"]
    assert loaded["/a"] == Snapshot(1, None, 2, False, 3.0)
    assert snapshots.load_all(["not", "a", "dict"]) == {}


def test_group_totals_and_badges():
    """A group header sums its repositories' badges (totals first, F28); repositories
    never seen add nothing; zero counts show no badge."""
    a = Snapshot(changes=6, ahead=3, behind=2, review=False, time=0)
    b = Snapshot(changes=2, ahead=None, behind=None, review=True, time=0)
    c = Snapshot(changes=0, ahead=0, behind=1, review=True, time=0)
    totals = snapshots.totals([a, b, None, c])
    assert totals == snapshots.Totals(changes=8, ahead=3, behind=3, review=2, known=3)
    badges = snapshots.group_badges(totals)
    assert [b.text for b in badges] == ["±8", "↑3 ↓3", "⚠"]
    assert "2 repositories" in badges[-1].tooltip
    assert snapshots.group_badges(snapshots.totals([None])) == []


def test_badge_tooltips_say_what_the_numbers_mean():
    """Every badge explains itself; a repository that is not open says how old its
    numbers are, the open one (live) says nothing extra."""
    snapshot = Snapshot(changes=1, ahead=2, behind=0, review=False, time=0)
    badges, note = snapshots.repo_badges(snapshot, now=2 * 3600 + 5, live=False)
    assert [(b.text, b.tooltip) for b in badges] == [
        ("±1", "1 uncommitted change"), ("↑2", "2 commits to push (upstream)")]
    assert note == "As of 2 h ago, when it was last open"
    assert snapshots.repo_badges(snapshot, now=10, live=True)[1] == ""
    assert snapshots.repo_badges(None, now=10, live=False) == ([], "")


def test_age_text():
    """The age reads naturally at every scale, and a clock going backwards does not
    produce negative ages. One wording everywhere (owner, 2026-12-07): the sidebar,
    the branch bar, the commit rows and the freshness row say the same."""
    from gitcc.widgets import summaries
    assert snapshots.age_text is summaries.age_text
    assert snapshots.age_text(-5) == "just now"
    assert snapshots.age_text(59) == "just now"
    assert snapshots.age_text(5 * 60) == "5 min ago"
    assert snapshots.age_text(3 * 3600) == "3 h ago"
    assert snapshots.age_text(30 * 3600) == "1 day ago"
    assert snapshots.age_text(5 * 86400) == "5 days ago"
    assert summaries.relative_time(1000.0 - 2 * 86400, now=1000.0) == "2 days ago"
    assert summaries.relative_time(1000.0, now=1000.0) == "just now"
    assert summaries.freshness(1000.0 - 86400, 24, 1000.0)[0].endswith("1 day ago")


def test_forget_and_locate_carry_the_snapshot(tmp_path):
    """Removing a repository from the list also removes its snapshot (nothing left
    behind about it); locating a moved repository moves its snapshot along."""
    settings = Settings(tmp_path / "settings.json")
    entry = {"changes": 1, "ahead": None, "behind": None, "review": False, "time": 1}
    settings.update(**{snapshots.KEY: {"/a": entry, "/b": entry}})
    groups = RepoGroups(settings)
    groups.remember("/a")
    groups.remember("/b")
    groups.forget("/a")
    groups.locate("/b", "/c")
    assert set(Settings(tmp_path / "settings.json").get(snapshots.KEY)) == {"/c"}
