"""The Branches page in group mode, step 3a (full spec §9 M19, approved 2026-12-04):
the group's branch list, the sources, the all-or-nothing switch, and the commits of
every project in one list. Owner's rule: a linked group behaves as much as possible
like one repository. No display."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from conftest import commit_file, git
from gitcc.git.group_branches import (
    GroupComparison,
    GroupMergePreview,
    GroupPickPreview,
    deletable_names,
    group_locals,
    group_merge_verdict,
    group_pick_verdict,
    remote_deletion,
    group_sources,
    in_projects,
    oldest_fetch,
    switch_problems,
    uncommitted,
)
from gitcc.git.group_repo import GroupDivergedError, GroupRepo, GroupSwitchError, GroupUndoneError
from gitcc.git.merge import Strategy
from gitcc.git.models import (
    BranchComparison,
    BranchHeader,
    CherryPickPreview,
    CompareCommit,
    DeletePlan,
    FileChange,
    Identity,
    LocalBranch,
    MergePreview,
    Operation,
    RemoteBranch,
    RepoState,
    StatusResult,
)
from gitcc.git.repo import Repo
from gitcc.git.runner import GitRunner
from gitcc.widgets import summaries
from test_repo_set import make_project


def run(coro):
    return asyncio.run(coro)


def state(head: str | None = "main", local=("main",), remote=("origin/main",), operation=Operation.NONE,
          changes=(), last_fetch: float | None = 100.0) -> RepoState:
    return RepoState(
        root=Path("/p"),
        status=StatusResult(BranchHeader("a" * 40, head), tuple(changes)),
        local_branches=tuple(LocalBranch(n, None, n == head) for n in local),
        remote_branches=tuple(RemoteBranch(n, *n.split("/", 1)) for n in remote),
        remotes=(), identity=Identity(None, None), operation=operation, last_fetch=last_fetch,
        compare_ref=None, compare_ahead=None, compare_behind=None,
    )


def commit(oid: str, when: int) -> CompareCommit:
    return CompareCommit(oid * 40, oid * 7, f"c{oid}", "Anna", when)


# ---------------------------------------------------------------------------
# Pure rules
# ---------------------------------------------------------------------------


def test_group_branch_list_only_names_every_project_has():
    """The right panel offers only local branches every project has; the others are
    named with the projects that lack them."""
    members = [("app", state(local=("main", "develop", "feat"))), ("api", state(local=("main", "develop"))),
               ("web", state(local=("main", "feat")))]
    common, partial = group_locals(members)
    assert common == ["main"]
    assert partial == {"develop": ["web"], "feat": ["api"]}


def test_sources_say_where_they_exist():
    """The left panel lists every branch name of any project (local first, then
    remote), without the group's own branch, and says "in 2 of 3 projects: not in
    web" for one some projects lack."""
    members = [("app", state(local=("main", "feat"), remote=("origin/main", "origin/feat"))),
               ("api", state(local=("main",), remote=("origin/main",))),
               ("web", state(local=("main", "feat"), remote=("origin/main",)))]
    sources = group_sources(members, "main")
    assert sources == [("feat", ["app", "web"]), ("origin/feat", ["app"]), ("origin/main", ["app", "api", "web"])]
    assert in_projects(["app", "web"], members) == "in 2 of 3 projects: not in api"
    assert in_projects(["app", "api", "web"], members) == ""


def test_switch_checked_everywhere_first():
    """Nothing switches unless every project has the branch locally, is on a branch
    and has nothing in progress; uncommitted changes are named, not refused (Git
    decides, and a refusal switches the others back)."""
    members = [("app", state(local=("main", "feat"))), ("api", state(local=("main",))),
               ("web", state(local=("main", "feat"), operation=Operation.MERGE)),
               ("doc", state(head=None, local=("main", "feat")))]
    assert switch_problems(members, "feat") == [
        "api: there is no local branch feat", "web: a merge is in progress",
        "doc: not on a branch (detached HEAD), so it could not switch back"]
    dirty = [("app", state(changes=(FileChange("a", ".", "M", "ordinary"),
                                    FileChange("n", "?", "?", "untracked"))))]
    assert uncommitted(dirty) == [("app", 1)]


def test_oldest_fetch_of_the_group():
    """The freshness row shows the oldest fetch among the projects, and a project
    never fetched is the oldest of all."""
    assert oldest_fetch([("app", state(last_fetch=50.0)), ("api", state(last_fetch=10.0))]) == (10.0, "api")
    assert oldest_fetch([("app", state(last_fetch=50.0)), ("api", state(last_fetch=None))]) == (None, "api")


def test_commits_of_every_project_in_one_list():
    """Each side lists every project's commits newest first, each with its project;
    the project chips narrow the list."""
    def comparison(*commits):
        return BranchComparison("feat", "t" * 40, tuple(commits), (), None, None)

    group = GroupComparison("feat", (("app", comparison(commit("a", 10), commit("b", 30))),
                                     ("api", comparison(commit("c", 20)))), ("web",))
    assert [(label, c.timestamp) for label, c in group.merged("source")] == [("app", 30), ("api", 20), ("app", 10)]
    assert [label for label, _c in group.merged("source", {"api"})] == ["api"]


def test_group_pairs_stay_in_their_project():
    """The tabs of the group lists and the explorer in group mode (M25, step B): an
    "=" pair carries its project in both keys, so it never links commits of two
    projects, and the chips narrow the pairs like the lists; "Show more" adds to the
    project that read the most shared commits."""
    a, b, c, d = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)
    app = BranchComparison("feat", "t" * 40, (), (), None, None, common=(commit("x", 1),) * 3, pairs=((a, b),))
    api = BranchComparison("feat", "t" * 40, (), (), None, None, common=(commit("y", 1),), pairs=((c, d),))
    group = GroupComparison("feat", (("app", app), ("api", api)), ())
    assert group.pairs() == [(("app", a), ("app", b)), (("api", c), ("api", d))]
    assert group.pairs({"api"}) == [(("api", c), ("api", d))]
    assert group.common_count == 3


# ---------------------------------------------------------------------------
# Against real repositories
# ---------------------------------------------------------------------------


async def _group(paths: list[Path], branch: str = "main") -> GroupRepo:
    repos = []
    for path in paths:
        repo = await Repo.open(GitRunner(), path)
        await repo.refresh()
        repos.append(repo)
    group = GroupRepo("Work", branch, ("Alice", "alice@example.com"), repos)
    await group.refresh()
    return group


def _heads(paths: list[Path]) -> list[str]:
    return [git(p, "rev-parse", "--abbrev-ref", "HEAD").strip() for p in paths]


def test_group_switch_all_projects(tmp_path):
    """Every project switches to the group's new branch."""
    paths = [make_project(tmp_path, n) for n in ("app", "api", "web")]
    for p in paths:
        git(p, "branch", "feat")

    async def scenario():
        group = await _group(paths)
        await group.switch("feat")

    run(scenario())
    assert _heads(paths) == ["feat", "feat", "feat"]


def test_group_switch_refused_anywhere_switches_nothing(tmp_path):
    """Git refuses the switch in the second project (an uncommitted change the other
    branch would overwrite): the first project, already switched, goes back by
    itself, the third is never touched, and the error says where and why."""
    paths = [make_project(tmp_path, n) for n in ("app", "api", "web")]
    for p in paths:
        git(p, "switch", "-q", "-c", "feat")
        commit_file(p, "README.md", "feat version\n", "Feat")
        git(p, "switch", "-q", "main")
    (paths[1] / "README.md").write_text("local edit\n")

    async def scenario():
        group = await _group(paths)
        with pytest.raises(GroupSwitchError) as info:
            await group.switch("feat")
        return info.value

    error = run(scenario())
    assert _heads(paths) == ["main", "main", "main"]
    assert error.project == "api" and error.switched_back == ["app"] and error.not_back == []
    assert (paths[1] / "README.md").read_text() == "local edit\n"


def test_group_switch_creates_or_tracks_the_branch_where_missing(tmp_path):
    """Any branch, not only those every project has (owner, 2026-12-08): where the
    local branch exists the project switches, where only origin/<branch> exists it
    is created tracking it, elsewhere it is created from the branch chosen for that
    project (default: its current one); the plan says so per project first."""
    paths = [make_project(tmp_path, n) for n in ("app", "api", "web")]
    app, api, web = paths
    git(app, "branch", "feat")
    git(api, "branch", "feat")
    git(api, "push", "-q", "origin", "feat")
    git(api, "branch", "-q", "-D", "feat")  # origin/feat only
    git(web, "switch", "-q", "-c", "base")
    commit_file(web, "b.txt", "b\n", "Base work")
    git(web, "switch", "-q", "main")

    async def scenario():
        group = await _group(paths)
        plan = [(label, step.action, step.describe("feat")) for label, step in group.switch_plan("feat")]
        await group.switch("feat", {"web": "base"})
        return plan

    plan = run(scenario())
    assert [(label, action.value) for label, action, _ in plan] == [
        ("app", "switch"), ("api", "track"), ("web", "create")]
    assert plan[1][2] == "take origin/feat as feat and switch to it"
    assert _heads(paths) == ["feat", "feat", "feat"]
    assert git(api, "rev-parse", "--abbrev-ref", "feat@{upstream}").strip() == "origin/feat"
    assert git(web, "rev-parse", "feat").strip() == git(web, "rev-parse", "base").strip()


def test_group_switch_refused_later_removes_the_branches_it_created(tmp_path):
    """All or nothing also when branches were created: Git refuses in the last
    project, so the others go back to their branch and the branch created in one of
    them is removed again (it was still where it was created)."""
    paths = [make_project(tmp_path, n) for n in ("app", "api", "web")]
    app, api, web = paths
    git(app, "branch", "feat")
    git(web, "switch", "-q", "-c", "feat")
    commit_file(web, "README.md", "feat version\n", "Feat")
    git(web, "switch", "-q", "main")
    (web / "README.md").write_text("local edit\n")  # the switch would overwrite it

    async def scenario():
        group = await _group(paths)
        with pytest.raises(GroupSwitchError) as info:
            await group.switch("feat")
        return info.value

    error = run(scenario())
    assert _heads(paths) == ["main", "main", "main"]
    assert error.project == "web" and error.switched_back == ["app", "api"] and error.not_back == []
    assert git(api, "branch", "--list", "feat").strip() == ""  # created, then removed
    assert git(app, "branch", "--list", "feat").strip() != ""  # it was there before: kept


def test_group_switch_with_a_project_that_cannot_runs_nothing(tmp_path):
    """A project on a detached HEAD (it could not go back): refused before anything
    runs anywhere, the project and the reason named."""
    paths = [make_project(tmp_path, n) for n in ("app", "api")]
    git(paths[0], "branch", "feat")
    git(paths[1], "switch", "-q", "--detach")

    async def scenario():
        group = await _group(paths)
        with pytest.raises(ValueError, match="api: Not on a branch"):
            await group.switch("feat")

    run(scenario())
    assert _heads(paths)[0] == "main" and git(paths[0], "branch", "--list", "feat").strip() != ""


def test_switch_targets_list_every_branch():
    """The group's branch dropdowns offer every branch (owner, 2026-12-08): first
    those every project has locally, then the others, saying what happens where
    the branch is not local (taken from the remote, or created)."""
    from gitcc.git.group_branches import note_text, switch_targets
    members = [("app", state(local=("main", "feat", "x"), remote=("origin/main",))),
               ("api", state(local=("main",), remote=("origin/main", "origin/feat"))),
               ("web", state(local=("main", "x"), remote=("origin/main", "origin/HEAD")))]
    targets = switch_targets(members)
    assert [(name, note_text(note)) for name, note in targets] == [
        ("main", ""),
        ("feat", "from origin: api; new branch: web; already local: app"),
        ("x", "new branch: api; already local: app, web")]
    from gitcc.git.group_branches import switch_choices
    names, notes = switch_choices(members, "main", "origin")
    assert names == ["main", "feat", "x"] and set(notes) == {"feat", "x"}
    assert switch_choices(members, "gone", "origin")[0][0] == "gone"  # the group's branch always listed


def test_switch_notes_list_projects_by_state_and_remote():
    """The group branch dropdowns show each project's state on its own line (owner,
    2026-12-09: the projects "from remote" were hard to find in one dim sentence):
    one line per remote the branch is taken from (the preferred remote first, the
    one GroupRepo.switch takes when a project has both), then created, then already
    local; every project of the group on exactly one line."""
    from gitcc.git.group_branches import SWITCH_CREATE, SWITCH_HERE, SWITCH_TRACK, switch_targets
    members = [("app", state(local=("main", "feat"), remote=())),
               ("api", state(local=("main",), remote=("nas/feat", "origin/feat"))),
               ("db", state(local=("main",), remote=("nas/feat",))),
               ("web", state(local=("main",), remote=()))]
    note = dict(switch_targets(members, "origin"))["feat"]
    assert [(line.how, line.remote, line.projects) for line in note] == [
        (SWITCH_TRACK, "origin", ("api",)),
        (SWITCH_TRACK, "nas", ("db",)),
        (SWITCH_CREATE, "", ("web",)),
        (SWITCH_HERE, "", ("app",))]
    assert [line.words for line in note] == ["from origin", "from nas", "new branch", "already local"]
    assert sorted(p for line in note for p in line.projects) == ["api", "app", "db", "web"]


def test_switch_note_tags_carry_color_and_icon():
    """Each state line in the dropdown has a tag in the §4.11 color language with
    its icon (never color alone): a remote's purple and cloud for "from origin",
    a local branch's blue for "new branch", neutral for "already local"."""
    from gitcc.git.group_branches import SWITCH_CREATE, SWITCH_HERE, SWITCH_TRACK
    from gitcc.widgets.branch_css import SWITCH_TAGS, BranchKind
    assert SWITCH_TAGS[SWITCH_TRACK] == (("branch-chip", BranchKind.REMOTE.css_class), BranchKind.REMOTE.icon)
    assert SWITCH_TAGS[SWITCH_CREATE] == (("branch-chip", BranchKind.LOCAL.css_class), BranchKind.LOCAL.icon)
    assert "branch-chip" not in SWITCH_TAGS[SWITCH_HERE][0] and SWITCH_TAGS[SWITCH_HERE][1]


def preview(source="feat", commits=1, up_to_date=False, ff=True, conflicts=()) -> MergePreview:
    return MergePreview(source, tuple(commit(str(i), i) for i in range(commits)), (), up_to_date, ff, conflicts)


def test_group_merge_verdict_all_or_nothing():
    """The group merge runs only if every project with something to bring can merge
    it cleanly; up-to-date and missing projects are skipped and said so; expected
    conflicts or a project that cannot merge now keep the whole merge off."""
    clean = GroupMergePreview("feat", (("app", preview(commits=2)), ("api", preview(up_to_date=True))), ("web",))
    v = group_merge_verdict(clean, Strategy.FAST_FORWARD)
    assert v.can_run and v.projects == ("app",) and v.incoming == 2
    assert v.lines == ("app: 2 incoming commits · fast-forward: no merge commit, no conflicts",
                       "api: already up to date, skipped", "web: no branch feat, skipped")
    conflict = GroupMergePreview("feat", (("app", preview()), ("api", preview(ff=False, conflicts=("a.py",)))))
    v = group_merge_verdict(conflict, Strategy.FAST_FORWARD)
    assert not v.can_run and "api: conflicts expected in a.py" in v.reason
    v = group_merge_verdict(clean, Strategy.FAST_FORWARD, {"app": "uncommitted changes"})
    assert not v.can_run and "app: uncommitted changes" in v.reason
    nothing = GroupMergePreview("feat", (("app", preview(up_to_date=True)),))
    assert group_merge_verdict(nothing, Strategy.FAST_FORWARD).reason == "Already up to date in every project."


def _topic_everywhere(paths: list[Path]) -> dict[Path, str]:
    """A branch "topic" with one commit in every project; back on main. Returns
    each project's main commit."""
    heads = {}
    for p in paths:
        git(p, "switch", "-q", "-c", "topic")
        commit_file(p, "new.txt", f"{p.name}\n", f"Topic in {p.name}")
        git(p, "switch", "-q", "main")
        heads[p] = git(p, "rev-parse", "HEAD").strip()
    return heads


def test_group_merge_in_every_project(tmp_path):
    """A clean group merge brings the source into every project, and says what each
    got."""
    paths = [make_project(tmp_path, n) for n in ("app", "api", "web")]
    _topic_everywhere(paths)

    async def scenario():
        group = await _group(paths)
        return await group.merge("topic", Strategy.FAST_FORWARD)

    outcomes = run(scenario())
    assert [(label, o.brought, o.merge_commit) for label, o in outcomes] == [
        ("app", 1, False), ("api", 1, False), ("web", 1, False)]
    assert all((p / "new.txt").exists() for p in paths)


def test_group_merge_refused_when_a_project_moved_since_the_window(tmp_path):
    """The window showed each project's ids; a commit made on the source in one
    project afterwards (a terminal) would bring commits nobody saw: the group merge
    refuses before touching any project (security audit 2026-12-21, M2). A project
    missing from the ids shown refuses too; the same ids let it run."""
    paths = [make_project(tmp_path, n) for n in ("app", "api")]
    before = _topic_everywhere(paths)
    shown = {p.name: (before[p], git(p, "rev-parse", "topic").strip()) for p in paths}
    git(paths[1], "switch", "-q", "topic")
    commit_file(paths[1], "later.txt", "l\n", "Made after the window opened")
    git(paths[1], "switch", "-q", "main")

    async def scenario():
        group = await _group(paths)
        with pytest.raises(ValueError, match="changed since the dry run in api"):
            await group.merge("topic", Strategy.FAST_FORWARD, ids=shown)
        with pytest.raises(ValueError, match="changed since the dry run in api"):
            await group.merge("topic", Strategy.FAST_FORWARD, ids={"app": shown["app"]})
        assert [git(p, "rev-parse", "HEAD").strip() for p in paths] == [before[p] for p in paths]
        now = {p.name: (before[p], git(p, "rev-parse", "topic").strip()) for p in paths}
        return await group.merge("topic", Strategy.FAST_FORWARD, ids=now)

    outcomes = run(scenario())
    assert [label for label, _o in outcomes] == ["app", "api"]


def test_group_merge_refused_when_conflicts_expected_anywhere(tmp_path):
    """Conflicts predicted in one project: nothing is merged anywhere."""
    paths = [make_project(tmp_path, n) for n in ("app", "api")]
    before = _topic_everywhere(paths)
    commit_file(paths[1], "new.txt", "main's own version\n", "Clash")
    before[paths[1]] = git(paths[1], "rev-parse", "HEAD").strip()

    async def scenario():
        group = await _group(paths)
        with pytest.raises(ValueError, match="api: conflicts expected"):
            await group.merge("topic", Strategy.FAST_FORWARD)

    run(scenario())
    assert [git(p, "rev-parse", "HEAD").strip() for p in paths] == [before[p] for p in paths]


def test_group_merge_failing_in_one_project_puts_every_project_back(tmp_path):
    """The dry run is clean, but Git refuses in the second project (an untracked
    file the merge would overwrite): the first project, already merged, goes back to
    its previous commit by itself, the third is never touched, and the error says
    where and why. The untracked file is kept."""
    paths = [make_project(tmp_path, n) for n in ("app", "api", "web")]
    before = _topic_everywhere(paths)
    (paths[1] / "new.txt").write_text("my untracked file\n")

    async def scenario():
        group = await _group(paths)
        with pytest.raises(GroupUndoneError) as info:
            await group.merge("topic", Strategy.MERGE_COMMIT)
        return info.value

    error = run(scenario())
    assert [git(p, "rev-parse", "HEAD").strip() for p in paths] == [before[p] for p in paths]
    assert error.project == "api" and error.undone == ["app"] and error.not_back == []
    assert (paths[1] / "new.txt").read_text() == "my untracked file\n"
    assert not (paths[0] / "new.txt").exists()


def pick_preview(oids, conflict=None, empty=None) -> CherryPickPreview:
    return CherryPickPreview(tuple(oids), conflict_commit=conflict, conflicts=("a.py",) if conflict else (),
                             empty_commit=empty)


def test_group_pick_verdict_all_or_nothing():
    """Explorer step B2 (owner, 2026-12-07): the group cherry-pick runs only if every
    project with ticked commits copies them cleanly; one expected conflict, a commit
    that would change nothing, a project that cannot start one now, or a failed dry
    run keeps the whole cherry-pick off, naming the project."""
    a, b, c = ("a" * 40, "b" * 40, "c" * 40)
    shorts = {oid: oid[:7] for oid in (a, b, c)}
    orders = (("app", (a, b)), ("api", (c,)))
    clean = GroupPickPreview(orders, (("app", pick_preview((a, b))), ("api", pick_preview((c,)))))
    v = group_pick_verdict(clean, shorts)
    assert v.can_run and v.projects == ("app", "api") and v.incoming == 3
    assert v.lines == ("app: 2 commits · no conflicts expected", "api: 1 commit · no conflicts expected")
    conflict = GroupPickPreview(orders, (("app", pick_preview((a, b))), ("api", pick_preview((c,), conflict=c))))
    v = group_pick_verdict(conflict, shorts)
    assert not v.can_run and "api: conflict in commit ccccccc (1 file)" in v.reason
    empty = GroupPickPreview(orders, (("app", pick_preview((a, b), empty=a)), ("api", pick_preview((c,)))))
    assert "app: Commit aaaaaaa would change nothing" in group_pick_verdict(empty, shorts).reason
    assert "app: uncommitted" in group_pick_verdict(clean, shorts, {"app": "uncommitted changes"}).reason
    failed = GroupPickPreview(orders, (("app", pick_preview((a, b))),), (("api", "bad id"),))
    v = group_pick_verdict(failed, shorts)
    assert not v.can_run and "api: dry run failed" in v.reason and "api: dry run failed: bad id" in v.lines
    assert group_pick_verdict(GroupPickPreview((), ()), shorts).reason == "No commit ticked."


def _picks_everywhere(paths: list[Path]) -> tuple[dict[str, list[str]], dict[Path, str]]:
    """A branch "topic" with one commit in every project; back on main. Returns the
    commits to pick per project and each project's main commit."""
    orders, heads = {}, {}
    for p in paths:
        git(p, "switch", "-q", "-c", "topic")
        commit_file(p, "picked.txt", f"{p.name}\n", f"Pick in {p.name}")
        orders[p.name] = [git(p, "rev-parse", "HEAD").strip()]
        git(p, "switch", "-q", "main")
        heads[p] = git(p, "rev-parse", "HEAD").strip()
    return orders, heads


def _shorts(orders: dict[str, list[str]]) -> dict[str, str]:
    return {oid: oid[:7] for oids in orders.values() for oid in oids}


def test_group_cherry_pick_in_every_project(tmp_path):
    """A clean group cherry-pick copies each project's commits onto the group's
    branch there, recording the origin (-x), and says how many each got."""
    paths = [make_project(tmp_path, n) for n in ("app", "api", "web")]
    orders, _heads_before = _picks_everywhere(paths)

    async def scenario():
        group = await _group(paths)
        return await group.cherry_pick(orders, _shorts(orders))

    assert run(scenario()) == [("app", 1), ("api", 1), ("web", 1)]
    for p in paths:
        assert (p / "picked.txt").read_text() == f"{p.name}\n"
        assert "cherry picked from commit" in git(p, "log", "-1", "--format=%B")


def test_group_cherry_pick_refused_when_a_conflict_is_expected_anywhere(tmp_path):
    """A conflict predicted in one project: nothing is copied anywhere (a stop halfway
    could not be undone cleanly in the others), and the refusal names the project."""
    paths = [make_project(tmp_path, n) for n in ("app", "api")]
    orders, heads = _picks_everywhere(paths)
    commit_file(paths[1], "picked.txt", "main's own version\n", "Clash")
    heads[paths[1]] = git(paths[1], "rev-parse", "HEAD").strip()

    async def scenario():
        group = await _group(paths)
        with pytest.raises(ValueError, match="api: conflict in commit"):
            await group.cherry_pick(orders, _shorts(orders))

    run(scenario())
    assert [git(p, "rev-parse", "HEAD").strip() for p in paths] == [heads[p] for p in paths]


def test_group_cherry_pick_failing_in_one_project_puts_every_project_back(tmp_path):
    """The dry run is clean, but Git refuses in the second project (another Git
    process holds its index lock; an untracked file in the way is refused before
    anything runs since 2026-12-16, test_pick_untracked): the first project, already
    done, goes back to its previous commit by itself (reset --merge), the third is
    never touched, nothing is left in progress, and the error says where and why."""
    paths = [make_project(tmp_path, n) for n in ("app", "api", "web")]
    orders, heads = _picks_everywhere(paths)
    (paths[1] / ".git" / "index.lock").write_text("")

    async def scenario():
        group = await _group(paths)
        with pytest.raises(GroupUndoneError) as info:
            await group.cherry_pick(orders, _shorts(orders))
        return info.value

    error = run(scenario())
    assert [git(p, "rev-parse", "HEAD").strip() for p in paths] == [heads[p] for p in paths]
    assert error.project == "api" and error.undone == ["app"] and error.not_back == []
    assert not (paths[1] / "picked.txt").exists()
    assert not (paths[0] / "picked.txt").exists()
    assert not any((p / ".git" / "CHERRY_PICK_HEAD").exists() for p in paths)


def test_group_overwrite_with_the_remote_branch(tmp_path):
    """Overwrite in the group: each project's plan lists what it loses, then every
    project's branch is exactly its origin/main."""
    paths = [make_project(tmp_path, n) for n in ("app", "api")]
    for p in paths:
        commit_file(p, "local.txt", "l\n", f"Local only in {p.name}")

    async def scenario():
        group = await _group(paths)
        plans, missing = await group.overwrite_plans("origin/main")
        assert missing == []
        assert [[c.summary for c in plan.lost_commits] for _label, plan in plans] == [
            ["Local only in app"], ["Local only in api"]]
        await group.overwrite(plans)

    run(scenario())
    for p in paths:
        assert git(p, "rev-parse", "HEAD").strip() == git(p, "rev-parse", "origin/main").strip()


# -- step 3c: New / Delete branch in every project -----------------------------------


def _plan(upstream_oid=None, tip="a" * 40, ahead=0, behind=0, refused=None) -> DeletePlan:
    return DeletePlan("feat", tip, "origin/feat" if upstream_oid else None, (), False, False,
                      remote="origin" if upstream_oid else None, remote_branch="feat" if upstream_oid else None,
                      upstream_oid=upstream_oid, upstream_ahead=ahead, upstream_behind=behind,
                      remote_refused=refused)


def test_remote_deletion_all_or_nothing():
    """The remote branches go with the local ones only if every project that has one
    is in sync with it and may delete it; projects without a remote branch do not
    stop it."""
    assert remote_deletion([("app", _plan("a" * 40)), ("api", _plan())]) == (True, None)
    offered, why = remote_deletion([("app", _plan("a" * 40)), ("api", _plan("b" * 40, ahead=1))])
    assert not offered and "api (↑1 ↓0)" in why
    offered, why = remote_deletion([("app", _plan("a" * 40, refused="protected"))])
    assert not offered and "app: protected" in why
    assert remote_deletion([("app", _plan())])[0] is False


def test_deletable_names_in_the_group():
    """Delete branch… offers any project's local branches except the group's branch
    and protected ones."""
    members = [("app", state(local=("main", "develop", "feat"))), ("api", state(local=("main", "old")))]
    assert deletable_names(members, "feat", ("main", "develop")) == ["old"]


def test_group_new_branch_everywhere(tmp_path):
    """A new branch is made in every project, from the same local branch, and with
    "Switch to it" every project is on it."""
    paths = [make_project(tmp_path, n) for n in ("app", "api", "web")]

    async def scenario():
        group = await _group(paths)
        assert await group.new_branch_problem("feat") is None
        await group.create_branch("feat", "main", switch=True)

    run(scenario())
    assert _heads(paths) == ["feat", "feat", "feat"]


def test_group_new_branch_name_taken_in_one_project(tmp_path):
    """The name must be free in every project: taken in one, nothing is created."""
    paths = [make_project(tmp_path, n) for n in ("app", "api")]
    git(paths[1], "branch", "feat")

    async def scenario():
        group = await _group(paths)
        assert "api: A branch called feat exists already" in await group.new_branch_problem("feat")
        with pytest.raises(ValueError, match="Nothing was created"):
            await group.create_branch("feat", "main")

    run(scenario())
    assert "feat" not in git(paths[0], "branch", "--format=%(refname:short)").split()


def test_group_new_branch_refused_in_one_project_is_undone(tmp_path):
    """Git refuses the switch in the second project (an uncommitted change the start
    branch would overwrite): the branch made in the first project is removed again
    and it is back on main; nothing is made in the third."""
    paths = [make_project(tmp_path, n) for n in ("app", "api", "web")]
    for p in paths:
        git(p, "switch", "-q", "-c", "base")
        commit_file(p, "README.md", "base version\n", "Base")
        git(p, "switch", "-q", "main")
    (paths[1] / "README.md").write_text("local edit\n")

    async def scenario():
        group = await _group(paths)
        with pytest.raises(GroupUndoneError) as info:
            await group.create_branch("feat", "base", switch=True)
        return info.value

    error = run(scenario())
    assert error.project == "api" and error.undone == ["app"]
    assert _heads(paths) == ["main", "main", "main"]
    for p in paths:
        assert "feat" not in git(p, "branch", "--format=%(refname:short)").split()


def test_group_delete_local_everywhere(tmp_path):
    """Delete branch in the group: gone in every project that has it."""
    paths = [make_project(tmp_path, n) for n in ("app", "api", "web")]
    for p in paths[:2]:
        git(p, "branch", "old")

    async def scenario():
        group = await _group(paths)
        plans, missing = await group.delete_plans("old")
        assert [label for label, _p in plans] == ["app", "api"] and missing == ["web"]
        await group.delete_branch(plans, with_remote=False)

    run(scenario())
    for p in paths:
        assert git(p, "branch", "--format=%(refname:short)").split() == ["main"]


def test_group_delete_failing_in_one_project_restores_the_others(tmp_path):
    """The branch moved in the second project after the dialog: nothing is deleted
    there, and the first project gets its branch back at the same commit."""
    paths = [make_project(tmp_path, n) for n in ("app", "api")]
    for p in paths:
        git(p, "branch", "old")
    app_tip = git(paths[0], "rev-parse", "old").strip()

    async def scenario():
        group = await _group(paths)
        plans, _missing = await group.delete_plans("old")
        git(paths[1], "switch", "-q", "old")
        commit_file(paths[1], "x.txt", "x\n", "Moved after the dialog")
        git(paths[1], "switch", "-q", "main")
        with pytest.raises(GroupUndoneError) as info:
            await group.delete_branch(plans, with_remote=False)
        return info.value

    error = run(scenario())
    assert error.project == "api" and error.undone == ["app"]
    assert git(paths[0], "rev-parse", "old").strip() == app_tip
    assert "old" in git(paths[1], "branch", "--format=%(refname:short)").split()


def test_group_delete_local_and_remote_when_all_in_sync(tmp_path):
    """Every project's branch in sync with its remote branch: both go, in every
    project; when one is not in sync, the remote branches cannot be deleted at all."""
    paths = [make_project(tmp_path, n) for n in ("app", "api")]
    for p in paths:
        git(p, "switch", "-q", "-c", "feat")
        commit_file(p, "f.txt", "f\n", "Feat")
        git(p, "push", "-q", "-u", "origin", "feat")
        git(p, "switch", "-q", "main")
    commit_file(paths[1], "g.txt", "g\n", "Main moves on")  # unrelated: feat stays in sync

    async def scenario():
        group = await _group(paths)
        plans, _missing = await group.delete_plans("feat")
        assert remote_deletion(plans) == (True, None)
        await group.delete_branch(plans, with_remote=True)

    run(scenario())
    for p in paths:
        remote = tmp_path / f"{p.name}.git"
        assert git(remote, "for-each-ref", "--format=%(refname:short)", "refs/heads").split() == ["main"]
        assert git(p, "branch", "--format=%(refname:short)").split() == ["main"]


def test_group_remote_deletion_refused_when_one_is_not_in_sync(tmp_path):
    """One project has a commit on the branch that is not pushed: asking for the
    remote branches too is refused before anything runs."""
    paths = [make_project(tmp_path, n) for n in ("app", "api")]
    for p in paths:
        git(p, "switch", "-q", "-c", "feat")
        git(p, "push", "-q", "-u", "origin", "feat")
    commit_file(paths[1], "u.txt", "u\n", "Not pushed")
    for p in paths:
        git(p, "switch", "-q", "main")

    async def scenario():
        group = await _group(paths)
        plans, _missing = await group.delete_plans("feat")
        with pytest.raises(ValueError, match="Not in sync"):
            await group.delete_branch(plans, with_remote=True)

    run(scenario())
    for p in paths:
        assert "feat" in git(p, "branch", "--format=%(refname:short)").split()


# -- Fetch / Pull for the group --------------------------------------------------------


def _push_from_elsewhere(tmp_path: Path, name: str, path: str, content: str) -> str:
    """A colleague's clone of project `name` pushes a commit to main; returns its id."""
    other = tmp_path / f"{name}-colleague"
    if not other.exists():
        git(tmp_path, "clone", "-q", str(tmp_path / f"{name}.git"), str(other))
        git(other, "config", "user.name", "Bob")
        git(other, "config", "user.email", "bob@example.com")
    git(other, "pull", "-q")
    commit_file(other, path, content, f"Colleague: {path}")
    git(other, "push", "-q", "origin", "main")
    return git(other, "rev-parse", "HEAD").strip()


def test_group_fetch_every_project(tmp_path):
    """Fetch in group mode updates the group's remote branches in every project and
    changes nothing else."""
    paths = [make_project(tmp_path, n) for n in ("app", "api")]
    pushed = {p: _push_from_elsewhere(tmp_path, p.name, "c.txt", "c\n") for p in paths}
    heads = [git(p, "rev-parse", "HEAD").strip() for p in paths]

    async def scenario():
        group = await _group(paths)
        return await group.fetch()

    results = run(scenario())
    assert [r.status.value for r in results] == ["done", "done"]
    for p in paths:
        assert git(p, "rev-parse", "origin/main").strip() == pushed[p]
    assert [git(p, "rev-parse", "HEAD").strip() for p in paths] == heads


def test_group_fetch_checked_everywhere_first(tmp_path):
    """One project's remote uses a transport that is not allowed: nothing is
    fetched in any project."""
    paths = [make_project(tmp_path, n) for n in ("app", "api")]
    before = git(paths[0], "rev-parse", "origin/main").strip()
    _push_from_elsewhere(tmp_path, "app", "c.txt", "c\n")
    git(paths[1], "remote", "set-url", "origin", "http://example.invalid/api.git")

    async def scenario():
        group = await _group(paths)
        with pytest.raises(ValueError, match="Nothing was fetched: api"):
            await group.fetch()

    run(scenario())
    assert git(paths[0], "rev-parse", "origin/main").strip() == before


def test_group_pull_fast_forwards_every_project(tmp_path):
    """Pull in group mode: fetched everywhere, then every project fast-forwarded;
    a project with nothing new is said up to date."""
    paths = [make_project(tmp_path, n) for n in ("app", "api")]
    pushed = _push_from_elsewhere(tmp_path, "app", "c.txt", "c\n")

    async def scenario():
        group = await _group(paths)
        return await group.pull()

    outcomes = run(scenario())
    assert outcomes == [("app", 1, "fast-forward"), ("api", 0, "up to date")]
    assert git(paths[0], "rev-parse", "HEAD").strip() == pushed


def test_group_pull_diverged_anywhere_merges_nothing(tmp_path):
    """One project has its own commit and the remote has another: nothing is
    fast-forwarded anywhere, and the error names the project and the remote branch
    to merge on the Branches page."""
    paths = [make_project(tmp_path, n) for n in ("app", "api")]
    _push_from_elsewhere(tmp_path, "app", "c.txt", "c\n")
    _push_from_elsewhere(tmp_path, "api", "c.txt", "c\n")
    commit_file(paths[1], "mine.txt", "m\n", "My own")
    heads = [git(p, "rev-parse", "HEAD").strip() for p in paths]

    async def scenario():
        group = await _group(paths)
        with pytest.raises(GroupDivergedError) as info:
            await group.pull()
        return info.value

    error = run(scenario())
    assert error.projects == ["api"] and error.target == "origin/main"
    assert [git(p, "rev-parse", "HEAD").strip() for p in paths] == heads


def test_group_pull_failing_in_one_project_goes_back_keeping_changes(tmp_path):
    """The fast-forward fails in the second project (an uncommitted change to a file
    the pull changes): the first project goes back to where it was, and its own
    uncommitted change to another file is kept (reset --keep, never --hard)."""
    paths = [make_project(tmp_path, n) for n in ("app", "api")]
    _push_from_elsewhere(tmp_path, "app", "c.txt", "c\n")  # app: a new file, no clash
    _push_from_elsewhere(tmp_path, "api", "README.md", "from the colleague\n")  # api: clashes
    heads = [git(p, "rev-parse", "HEAD").strip() for p in paths]
    (paths[0] / "README.md").write_text("my uncommitted edit\n")
    (paths[1] / "README.md").write_text("my uncommitted edit\n")

    async def scenario():
        group = await _group(paths)
        with pytest.raises(GroupUndoneError) as info:
            await group.pull()
        return info.value

    error = run(scenario())
    assert error.project == "api" and error.undone == ["app"]
    assert [git(p, "rev-parse", "HEAD").strip() for p in paths] == heads
    assert not (paths[0] / "c.txt").exists()
    for p in paths:
        assert (p / "README.md").read_text() == "my uncommitted edit\n"


def test_group_compare_keeps_every_project_on_the_right(tmp_path):
    """The comparison runs in every project that has the source and names the
    others as missing; those still show on the right (owner, 2026-12-08: a branch
    only in one project left the right list with that project alone): their newest
    commits of the group's branch, read as context, never compared."""
    paths = [make_project(tmp_path, n) for n in ("app", "api")]
    git(paths[0], "switch", "-q", "-c", "feat")
    commit_file(paths[0], "f.txt", "f\n", "Feat work")
    git(paths[0], "switch", "-q", "main")
    commit_file(paths[1], "g.txt", "g\n", "Api work on main")

    async def scenario():
        group = await _group(paths)
        return await group.compare("feat", 20)

    comparison = run(scenario())
    assert comparison.missing == ("api",)
    assert [(label, c.summary) for label, c in comparison.merged("source")] == [("app", "Feat work")]
    assert [label for label, _commits in comparison.context] == ["api"]
    context = comparison.context_commits()
    assert context and {label for label, _c in context} == {"api"}
    assert context[0][1].summary == "Api work on main"
    assert comparison.context_commits({"app"}) == []  # the pills narrow the context too


def test_context_keeps_the_right_list_in_one_span_of_time():
    """Context commits of the projects without the source sit by time among the
    others and stop at the oldest commit read in the compared projects (the lists
    stay one span of time); with none compared, everything read is shown; "Show
    more" counts and offers them too."""
    app = BranchComparison("feat", "t" * 40, (commit("a", 50),), (commit("b", 40),), None, None,
                           common=(commit("c", 30),))
    group = GroupComparison("feat", (("app", app),), ("web",),
                            context=(("web", (commit("w", 45), commit("x", 31), commit("y", 10))),),
                            context_more=True)
    assert [(label, c.when) for label, c in group.context_commits()] == [("web", 45), ("web", 31)]
    assert [c.when for _label, c in group.context_commits({"web"})] == [45, 31, 10]
    assert group.common_more and group.common_count == 3
    assert summaries.context_note("feat", ["web"], 2) == (
        "feat is not in 1 of 2 projects (web): its newest commits are on the right as context, on a "
        "neutral background without a colored tab; nothing there is compared, merged or picked.")
    assert summaries.context_note("feat", [], 2) == ""


def test_explorer_shows_context_and_never_compares_it():
    """The group explorer's right list holds the context commits too (a click on one
    in the Branches view opens it there); its commit view has ⇄ Other side off with
    the reason, and Browse does not speak of differences: in a project without the
    source there is nothing to compare with (a "0 files differ" would mislead)."""
    widgets = Path(summaries.__file__).parent
    explorer = (widgets / "explorer_window.py").read_text(encoding="utf-8")
    assert "right_context=self._context()" in explorer and "no_other=no_other" in explorer
    assert "[*lists[1], *self._context()]" in explorer  # found when opened from the Branches view
    view = (widgets / "explorer_commit.py").read_text(encoding="utf-8")
    assert 'self._tab_buttons["other"].set_sensitive(no_other is None)' in view
    assert "self._other_oid = (lambda: None) if no_other else other_oid" in view
