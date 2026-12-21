"""The Repository page's table of branches (M35, full spec §9 "Repository page",
owner 2026-12-19): parsing, pairing, totals and filters (pure), and
Repo.branch_overview against real repositories."""

from __future__ import annotations

import asyncio
from pathlib import Path

from conftest import commit_file, git
from gitcc.git import overview
from gitcc.git.overview import BranchRow, Distance, Sort, Tip, Where
from gitcc.git.repo import Repo
from gitcc.git.runner import GitRunner

DAY = overview.SECONDS_PER_DAY
NOW = 1_800_000_000


def tip(ref: str, date: int = NOW, upstream: str = "", oid: str = "a" * 40) -> Tip:
    return Tip(ref, upstream, oid, date, "Anna", f"work on {ref}")


def test_parse_tips_skips_symbolic_refs_and_keeps_odd_subjects():
    """for-each-ref has no -z: records by line, fields by NUL. origin/HEAD (a
    symbolic ref) is not a branch; a subject is kept whole; a missing date reads 0
    instead of failing the page."""
    text = ("refs/heads/main\0\0refs/remotes/origin/main\0" + "a" * 40 + "\0" + str(NOW) + "\0Anna\0Fix: a, b\n"
            "refs/remotes/origin/HEAD\0refs/remotes/origin/main\0\0" + "a" * 40 + "\0" + str(NOW) + "\0Anna\0x\n"
            "refs/remotes/origin/old\0\0\0" + "b" * 40 + "\0\0Bob\0\n")
    tips = overview.parse_tips(text)
    assert [t.ref for t in tips] == ["refs/heads/main", "refs/remotes/origin/old"]
    assert tips[0].upstream == "refs/remotes/origin/main" and tips[0].subject == "Fix: a, b"
    assert tips[1].date == 0 and tips[1].author == "Bob"


def test_pairing_follows_upstreams_then_names():
    """A local branch is paired with its upstream on the selected remote, else with
    the remote branch of the same name; a remote branch is taken once (upstreams
    first, as git pairs them); one no local branch took is a row of its own; a
    local branch whose upstream is on another remote is not paired with it."""
    tips = [tip("refs/heads/main", upstream="refs/remotes/origin/main"),
            tip("refs/heads/work", upstream="refs/remotes/origin/feature"),
            tip("refs/heads/feature"),
            tip("refs/heads/nasonly", upstream="refs/remotes/nas/nasonly"),
            tip("refs/remotes/origin/main"), tip("refs/remotes/origin/feature"),
            tip("refs/remotes/origin/release"), tip("refs/remotes/nas/nasonly")]
    rows = overview.pair_rows(tips, "origin", "main")
    pairs = {r.name: (r.remote.ref if r.remote else None) for r in rows}
    assert pairs == {"main": "refs/remotes/origin/main", "work": "refs/remotes/origin/feature",
                     "feature": None, "nasonly": None, "origin/release": "refs/remotes/origin/release"}
    assert [r.name for r in rows if r.current] == ["main"]
    assert [r.name for r in overview.pair_rows(tips, None, None)] == ["main", "work", "feature", "nasonly"]


def test_default_branch_and_protected_refs():
    """The rows are measured against the remote's default branch (origin/HEAD),
    else the first protected branch that exists, the remote's before the local
    one; "Merged" stands for each protected branch by its remote side when there
    is one."""
    tips = [tip("refs/heads/main"), tip("refs/heads/develop"), tip("refs/remotes/origin/develop")]
    assert overview.default_ref(tips, "origin", "refs/remotes/origin/develop", ["main"]) == "refs/remotes/origin/develop"
    assert overview.default_ref(tips, "origin", None, ["main", "develop"]) == "refs/heads/main"
    assert overview.default_ref(tips, "origin", None, ["develop", "main"]) == "refs/remotes/origin/develop"
    assert overview.default_ref(tips, "origin", None, ["master"]) is None
    assert overview.protected_refs(tips, "origin", ["main", "develop", "master"]) == {
        "main": "refs/heads/main", "develop": "refs/remotes/origin/develop"}


def test_merged_needs_every_side_and_never_names_itself():
    """A row is merged into a protected branch only when that branch holds every
    side (a local branch ahead of its merged remote side is not merged); the
    protected branch's own row never says it is merged into itself."""
    stands_for = {"main": "refs/remotes/origin/main"}
    merged = {"main": {"refs/heads/old", "refs/remotes/origin/old", "refs/heads/main",
                       "refs/remotes/origin/main", "refs/remotes/origin/half"}}
    old = BranchRow(tip("refs/heads/old"), tip("refs/remotes/origin/old"))
    half = BranchRow(tip("refs/heads/half"), tip("refs/remotes/origin/half"))
    main = BranchRow(tip("refs/heads/main"), tip("refs/remotes/origin/main"))
    assert overview.merged_names(old, merged, stands_for) == ("main",)
    assert overview.merged_names(half, merged, stands_for) == ()
    assert overview.merged_names(main, merged, stands_for) == ()


def test_totals_line_and_idle():
    """The totals line comes first on the page (milestone 22 rule 3): counts by
    place, merged, idle (no commit on either side for longer than
    repositories.idle_days); empty parts left out; one branch is singular."""
    rows = [BranchRow(tip("refs/heads/a", NOW), tip("refs/remotes/origin/a", NOW - 200 * DAY)),
            BranchRow(tip("refs/heads/b", NOW - 100 * DAY), None, merged_into=("main",)),
            BranchRow(None, tip("refs/remotes/origin/c", NOW - 91 * DAY))]
    assert [r.idle(NOW, 90) for r in rows] == [False, True, True]
    t = overview.totals(rows, NOW, 90)
    assert overview.totals_line(t, "origin", 90) == (
        "3 branches: 2 local · 2 on origin · 1 only local · 1 only on origin · 1 merged · 2 idle > 90 days")
    assert overview.totals_line(overview.totals(rows[:1], NOW, 90), "origin", 90) == (
        "1 branch: 1 local · 1 on origin")


def test_filters_and_sorting():
    """Name filter on any side's name, case-insensitive; where the branch is; hide
    merged (never the current branch); newest first, or by name."""
    rows = [BranchRow(tip("refs/heads/Alpha", NOW - 5), tip("refs/remotes/origin/Alpha", NOW - 5)),
            BranchRow(tip("refs/heads/beta", NOW), None, merged_into=("main",)),
            BranchRow(tip("refs/heads/main", NOW - 9), None, current=True, merged_into=("develop",)),
            BranchRow(None, tip("refs/remotes/origin/gamma", NOW - 1))]
    names = lambda rs: [r.name for r in rs]  # noqa: E731
    assert names(overview.shown_rows(rows)) == ["beta", "origin/gamma", "Alpha", "main"]
    assert names(overview.shown_rows(rows, sort=Sort.NAME)) == ["Alpha", "beta", "main", "origin/gamma"]
    assert names(overview.shown_rows(rows, text="ORIGIN/al")) == ["Alpha"]
    assert names(overview.shown_rows(rows, where=Where.LOCAL_ONLY)) == ["beta", "main"]
    assert names(overview.shown_rows(rows, where=Where.REMOTE_ONLY)) == ["origin/gamma"]
    assert names(overview.shown_rows(rows, where=Where.BOTH)) == ["Alpha"]
    assert names(overview.shown_rows(rows, hide_merged=True)) == ["origin/gamma", "Alpha", "main"]


# -- against real repositories ----------------------------------------------------------


def run(coro):
    return asyncio.run(coro)


def _branches(setup) -> None:
    """alice: main (pushed, current); feature (pushed, then one more commit);
    spike (two local commits); old (no own commits: merged into main); bob pushes
    release, alice fetches it."""
    a = setup.alice
    git(a, "branch", "old")
    git(a, "switch", "-q", "-c", "feature")
    commit_file(a, "f.txt", "1\n", "Feature 1")
    git(a, "push", "-q", "-u", "origin", "feature")
    commit_file(a, "f.txt", "2\n", "Feature 2")
    git(a, "switch", "-q", "-c", "spike", "main")
    commit_file(a, "s.txt", "1\n", "Spike 1")
    commit_file(a, "s.txt", "2\n", "Spike 2")
    git(a, "switch", "-q", "main")
    b = setup.bob
    git(b, "switch", "-q", "-c", "release")
    commit_file(b, "r.txt", "1\n", "Release 1")
    git(b, "push", "-q", "origin", "release")
    git(a, "fetch", "-q", "origin")


def test_branch_overview_on_a_real_repository(setup, monkeypatch):
    """Every local branch and every branch of origin, paired; against the default
    branch (main: origin/HEAD is not set in this clone) and the upstream; "old"
    merged into main, nothing else; the distances are read once per pair of commits
    (a second reading asks git for none of them)."""
    _branches(setup)

    async def scenario():
        repo = await Repo.open(GitRunner(), setup.alice)
        await repo.refresh()
        first = await repo.branch_overview()
        calls = []
        original = repo._ahead_behind

        async def counted(a, b):
            calls.append((a, b))
            return await original(a, b)

        monkeypatch.setattr(repo, "_ahead_behind", counted)
        second = await repo.branch_overview()
        return first, second, calls

    first, second, calls = run(scenario())
    rows = {r.name: r for r in first.rows}
    assert set(rows) == {"main", "feature", "spike", "old", "origin/release"}
    assert first.remote == "origin" and first.default_name == "origin/main" and first.protected == ("main",)
    assert rows["main"].current and rows["main"].remote is not None
    assert rows["feature"].vs_upstream == Distance(1, 0) and rows["feature"].vs_default == Distance(2, 0)
    assert rows["spike"].vs_default == Distance(2, 0) and rows["spike"].vs_upstream is None
    assert rows["origin/release"].local is None and rows["origin/release"].vs_default == Distance(1, 0)
    assert rows["old"].merged_into == ("main",)
    assert [n for n, r in rows.items() if r.merged_into] == ["old"]
    assert calls == [] and second == first


def test_branch_overview_without_a_remote(tmp_path: Path):
    """A repository without a remote still lists its branches, measured against a
    local protected branch; no remote rows, no upstream counts."""
    repo_path = tmp_path / "solo"
    git(tmp_path, "init", "-q", "-b", "main", str(repo_path))
    git(repo_path, "config", "user.name", "Solo")
    git(repo_path, "config", "user.email", "solo@example.com")
    commit_file(repo_path, "a.txt", "a\n", "First")
    git(repo_path, "switch", "-q", "-c", "topic")
    commit_file(repo_path, "b.txt", "b\n", "Topic")

    async def scenario():
        repo = await Repo.open(GitRunner(), repo_path)
        await repo.refresh()
        return await repo.branch_overview()

    result = run(scenario())
    rows = {r.name: r for r in result.rows}
    assert set(rows) == {"main", "topic"} and result.remote is None and result.default == "refs/heads/main"
    assert rows["topic"].vs_default == Distance(1, 0) and rows["topic"].current
    assert all(r.remote is None and r.vs_upstream is None for r in rows.values())
