"""Running a pipeline's steps (M37 S3a): the "Merge…" window's own rules applied
to a merge block, the one confirmation before each step, a step waiting on its
conflicts; and the owner's flow on real repositories through the same Repo calls
the window makes (pack develop_local into develop without switching, then merge
develop back)."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path

from conftest import commit_file, git
from gitcc.git.merge import Strategy
from gitcc.git.models import OverwritePlan
from gitcc.git.pipelines import Action, Block, Noted, Way
from gitcc.git.repo import Repo
from gitcc.git.runner import GitRunner
from gitcc.widgets import pipeline_run
from gitcc.widgets.merge_choice import Choice
from gitcc.widgets.pipeline_run import DryRun, confirm, done_text, makes_commit, merge_dry_run, merge_input, \
    waiting_outcome
from gitcc.widgets.pipeline_text import Facts

PACK = Block(Action.MERGE, Way.PACK, source="develop_local", target="develop")
BACK = Block(Action.MERGE, Way.BACK, source="develop", target="develop_local")
A, B, C = "a" * 40, "b" * 40, "c" * 40


def run(coro):
    return asyncio.run(coro)


def rev(repo: Path, name: str) -> str:
    return git(repo, "rev-parse", name).strip()


# -- pure rules -----------------------------------------------------------------------

def test_ways_map_to_the_merge_windows_choices():
    """A merge block is judged by the window's own rules: Pull moves forward from
    the remote branch, the merge back is a tie (M34)."""
    assert pipeline_run.way_choice(Way.PULL) is Choice.FORWARD
    assert pipeline_run.way_choice(Way.BACK) is Choice.TIE
    pull = Block(Action.MERGE, Way.PULL, target="develop", remote="origin", remote_branch="develop")
    assert pipeline_run.merge_source(pull) == "origin/develop"
    assert pipeline_run.merge_source(PACK) == "develop_local"


def test_which_steps_write_a_commit_message():
    """The message box appears where a commit is made: a commit, a tie, a merge
    back, a pack into another branch (into the branch you are on it only stages;
    its Commit step has the message)."""
    assert makes_commit(PACK, "develop_local") and not makes_commit(PACK, "develop")
    assert makes_commit(BACK, "develop_local") and makes_commit(Block(Action.COMMIT, target="x"), "x")
    assert not makes_commit(Block(Action.MERGE, Way.FORWARD, source="a", target="b"), "a")
    assert not makes_commit(Block(Action.SWITCH, target="x"), "y")


def test_one_confirmation_says_the_step_and_its_warnings():
    """Owner: a pipeline's steps ask once. The heading names the step and its
    place; conflicts and a destructive overwrite are said there (Cancel is then
    the default, the window's rule)."""
    words = confirm(PACK, DryRun(Facts(commits=4, files=12)), 2, 5, "develop_local")
    assert words.heading == "Step 2 of 5: Pack develop_local into develop"
    assert "4 commits, 12 files" in words.body and not words.warnings and words.button == "Merge"
    words = confirm(PACK, DryRun(Facts(conflicts=("a.py",))), 1, 1, "develop")
    assert words.warnings and "Conflicts in 1 file" in words.warnings[0]
    overwrite = Block(Action.MERGE, Way.OVERWRITE, target="develop", remote="origin", remote_branch="develop")
    plan = OverwritePlan("develop", "origin/develop", A, B, (), False, (), ("local.env",))
    words = confirm(overwrite, DryRun(overwrite=plan), 1, 1, "develop")
    assert words.destructive and words.lists[0][1] == ("local.env",)
    plan = OverwritePlan("develop", "origin/develop", A, B, (), False, ("notes.txt",), ())
    words = confirm(overwrite, DryRun(overwrite=plan), 1, 1, "develop")
    assert words.destructive and words.lists == (("Uncommitted changes lost", ("notes.txt",)),)


def test_the_commit_after_a_pack_here_is_not_blocked_by_what_the_pack_staged():
    """A pack into the branch you are on stages its changes; the page must not then
    refuse with "Commit everything first", which hid the Commit step that commits
    them. Only staged files are allowed, and only when the next step is a Commit."""
    from gitcc.git.models import FileChange
    from gitcc.git.pipelines import Noted, Pipeline, Run
    from gitcc.widgets.pipeline_text import blocked
    from test_pipelines_page import state
    staged = state([FileChange("a.py", "M", ".", "ordinary")])
    edited = state([FileChange("a.py", "M", "M", "ordinary")])
    commit = Block(Action.COMMIT, target="develop_local")
    pack_here = Block(Action.MERGE, Way.PACK, source="x", target="develop_local")
    p = Pipeline("p", (pack_here, commit), Run((Noted(),)))
    assert pipeline_run.run_allowances(p) == (False, True)
    assert blocked(staged, *pipeline_run.run_allowances(p)) is None
    assert blocked(edited, *pipeline_run.run_allowances(p)).title == "Commit everything first"
    first = Pipeline("p", (pack_here, commit), Run())
    assert blocked(staged, *pipeline_run.run_allowances(first)).title == "Commit everything first"


def test_a_commit_step_with_nothing_staged_cannot_run():
    """The Commit step commits what the step before staged; nothing staged (it was
    committed by hand already) is said, not an empty commit attempted."""
    from test_pipelines_page import state
    assert "Nothing is staged" in pipeline_run.commit_dry_run(state(), "msg").problem


def test_a_dry_run_git_refused_stops_the_step_in_plain_words():
    """A query git refused leaves the step unable to run, saying why; the wording
    is not the dry-run badge's (one module owns that line)."""
    dry = pipeline_run.not_checked("Another Git process is using this repository.")
    assert dry.problem == "gitcc could not check this step: Another Git process is using this repository."


def test_a_waiting_step_is_done_once_committed_and_reopened_once_aborted():
    """Owner: conflicts are resolved outside gitcc. Done when, with nothing in
    progress, the branch's new commit has the merged source (as the dry run saw
    it) as a parent; for a pack into the branch you are on (no merge state) when
    its changes are staged without conflicts; aborted when nothing changed;
    waiting while anything is in progress."""
    noted = Noted(before=(("develop", A),), on="develop", source_tip=C)
    tie = Block(Action.MERGE, Way.TIE, source="x", target="develop")
    assert waiting_outcome(tie, noted, A, True, 0) == "waiting"
    assert waiting_outcome(tie, noted, B, False, 0, (A, C)) == "done"
    assert waiting_outcome(tie, noted, A, False, 0) == "aborted"
    pack_here = Block(Action.MERGE, Way.PACK, source="x", target="develop")
    assert waiting_outcome(pack_here, noted, A, False, 3) == "done"


def test_a_waiting_step_is_not_done_by_another_commit():
    """Owner, 2026-12-22: aborting the merge and then committing something else by
    hand moved the branch too, and the step counted as done (the toast said so).
    Now any other commit is "moved": not done, the step is the next one again,
    and the toast says the branch changed in another way. A pack committed by hand
    cannot be told from any other commit; a run saved without the source's id (an
    older version) is never taken as done either; a branch gone is "moved"."""
    noted = Noted(before=(("develop", A),), on="develop", source_tip=C)
    tie = Block(Action.MERGE, Way.TIE, source="x", target="develop")
    assert waiting_outcome(tie, noted, B, False, 0, (A,)) == "moved"
    assert waiting_outcome(tie, Noted(before=(("develop", A),), on="develop"), B, False, 0, (A, C)) == "moved"
    assert waiting_outcome(tie, noted, None, False, 0) == "moved"
    pack_here = Block(Action.MERGE, Way.PACK, source="x", target="develop")
    assert waiting_outcome(pack_here, noted, B, False, 0, (A,)) == "moved"
    text = pipeline_run.waiting_text(tie, 2, "moved")
    assert text.startswith("Step 2 was not completed: develop changed in another way") and "is not the merge of x" in text
    assert pipeline_run.waiting_text(tie, 2, "aborted") == "Step 2 was aborted: it is the next step again."
    assert "stage the files (do not commit" in pipeline_run.stopped_text(pack_here)
    assert "commit, then come back" in pipeline_run.stopped_text(tie)


def test_done_text_says_what_is_left_and_what_cannot_be_undone():
    """The toast after a step: what ran, how many steps are left."""
    assert done_text(PACK, 1, 3) == "Step 1 done: Pack develop_local into develop; 2 steps left."
    push = Block(Action.PUSH, source="develop", remote="origin", remote_branch="develop")
    assert done_text(push, 3, 3).endswith("(it cannot be undone); the pipeline is finished.")


# -- on real repositories ---------------------------------------------------------------

def _owner_branches(alice: Path) -> None:
    """develop from main; develop_local from develop with two commits, checked out."""
    git(alice, "branch", "develop", "main")
    git(alice, "switch", "-q", "-c", "develop_local", "develop")
    commit_file(alice, "a.txt", "a\n", "Add a")
    commit_file(alice, "b.txt", "b\n", "Add b")


async def _dry(repo: Repo, block: Block, back_title: str = "") -> DryRun:
    """What win/pipelines._dry_run_step does for a merge block."""
    state = await repo.refresh()
    source = pipeline_run.merge_source(block)
    elsewhere = None if block.target == state.head.head else block.target
    comparison = await repo.compare(source, target=elsewhere)
    preview = await repo.merge_preview(source, elsewhere)
    return merge_dry_run(block, merge_input(state, block, comparison, preview, ["main"]), back_title)


def test_owners_flow_pack_elsewhere_then_merge_back(setup):
    """The owner's flow: pack develop_local into develop while on develop_local (no
    switch: one new commit on develop, its message every title; your branch and
    files untouched), then merge develop back into develop_local with the pack's
    message plus "…and back"."""
    alice = setup.alice
    _owner_branches(alice)
    head, old_develop = rev(alice, "develop_local"), rev(alice, "develop")

    async def flow():
        repo = await Repo.open(GitRunner(), alice)
        dry = await _dry(repo, PACK)
        assert dry.problem is None and dry.option.strategy is Strategy.SQUASH
        assert dry.facts.commits == 2 and dry.message.split("\n")[0] == "Add a; Add b"
        comparison = dry.merge.comparison
        await repo.merge_into("develop_local", "develop", dry.option.strategy, dry.merge.target_oid,
                              comparison.tip, dry.message)
        assert git(alice, "symbolic-ref", "--short", "HEAD").strip() == "develop_local"
        assert rev(alice, "HEAD") == head and rev(alice, "develop^") == old_develop

        back_title = (await repo.commit_info(await repo.branch_tip("develop"))).message
        back = await _dry(repo, BACK, back_title)
        assert back.problem is None and back.option.strategy is Strategy.MERGE_COMMIT
        assert back.message.split("\n")[0] == "Add a; Add b …and back"
        done = await repo.merge("develop", back.option.strategy, "develop_local", back.message,
                                expected=(back.merge.target_oid, back.merge.comparison.tip))
        assert done
        assert git(alice, "log", "-1", "--format=%s").strip() == "Add a; Add b …and back"

    run(flow())


def test_conflicts_elsewhere_cannot_run_but_here_they_can(setup):
    """Owner: a conflict is written big and the step can still run, the owner
    resolving it outside gitcc. Into a branch you are not on it cannot be left
    half-done, so the dry run says to switch first."""
    alice = setup.alice
    git(alice, "branch", "develop", "main")
    git(alice, "switch", "-q", "develop")
    commit_file(alice, "shared.txt", "develop\n", "Develop side")
    git(alice, "switch", "-q", "-c", "develop_local", "main")
    commit_file(alice, "shared.txt", "local\n", "Local side")

    async def flow():
        repo = await Repo.open(GitRunner(), alice)
        elsewhere = await _dry(repo, PACK)
        assert elsewhere.facts.conflicts == ("shared.txt",) and elsewhere.problem
        git(alice, "switch", "-q", "develop")
        tie = Block(Action.MERGE, Way.TIE, source="develop_local", target="develop")
        here = await _dry(repo, tie)
        assert here.problem is None and here.facts.conflicts == ("shared.txt",)
        before = rev(alice, "develop")
        done = await repo.merge("develop_local", here.option.strategy, "develop", here.message,
                                expected=(here.merge.target_oid, here.merge.comparison.tip))
        assert not done  # stopped: the run waits on this step
        noted = Noted(before=(("develop", before),), on="develop")
        assert waiting_outcome(tie, noted, rev(alice, "develop"), True, 0) == "waiting"
        git(alice, "merge", "--abort")
        assert waiting_outcome(tie, noted, rev(alice, "develop"), False, 0) == "aborted"

    run(flow())


def _parents(repo: Path, ref: str) -> tuple[str, ...]:
    return tuple(git(repo, "rev-parse", f"{ref}^@").split())


def test_a_waiting_merge_is_done_only_by_its_own_commit(setup):
    """On a real repository (owner, 2026-12-22): the merge stops on conflicts;
    aborted and then something else committed by hand is "moved", never done;
    merged again, resolved and committed it is done (the commit has the source's
    tip, as the dry run saw it, among its parents)."""
    alice = setup.alice
    git(alice, "branch", "develop", "main")
    git(alice, "switch", "-q", "develop")
    commit_file(alice, "shared.txt", "develop\n", "Develop side")
    git(alice, "switch", "-q", "-c", "develop_local", "main")
    commit_file(alice, "shared.txt", "local\n", "Local side")
    git(alice, "switch", "-q", "develop")
    tie = Block(Action.MERGE, Way.TIE, source="develop_local", target="develop")

    async def flow():
        repo = await Repo.open(GitRunner(), alice)
        dry = await _dry(repo, tie)
        noted = Noted(before=(("develop", rev(alice, "develop")),), on="develop",
                      source_tip=dry.merge.comparison.tip)
        assert not await repo.merge("develop_local", dry.option.strategy, "develop", dry.message,
                                    expected=(dry.merge.target_oid, dry.merge.comparison.tip))
        git(alice, "merge", "--abort")
        commit_file(alice, "other.txt", "x\n", "Something else")
        now = rev(alice, "develop")
        assert waiting_outcome(tie, noted, now, False, 0, _parents(alice, "develop")) == "moved"
        git(alice, "reset", "-q", "--hard", "HEAD~1")
        assert not await repo.merge("develop_local", dry.option.strategy, "develop", dry.message,
                                    expected=(dry.merge.target_oid, dry.merge.comparison.tip))
        (alice / "shared.txt").write_text("both\n")
        git(alice, "add", "shared.txt")
        git(alice, "-c", "core.editor=true", "commit", "-q", "--no-edit")
        assert waiting_outcome(tie, noted, rev(alice, "develop"), False, 0, _parents(alice, "develop")) == "done"

    run(flow())


# -- S3b: Push of any branch, Delete branch ------------------------------------------------

def _state(local_branches, remote_branches=(), remotes=None, operation=None, head="develop_local"):
    """A RepoState with the given branches; one remote "origin" by default, its URL
    with a password (shown redacted)."""
    from gitcc.git.models import (BranchHeader, Identity, LocalBranch, Operation, RemoteBranch, RemoteInfo,
                                  RepoState, StatusResult)
    return RepoState(
        root=Path("/repo"),
        status=StatusResult(BranchHeader(A, head, None), ()),
        local_branches=tuple(LocalBranch(n, u, n == head) for n, u in local_branches),
        remote_branches=tuple(RemoteBranch(n, *n.split("/", 1)) for n in remote_branches),
        remotes=remotes if remotes is not None else (RemoteInfo("origin", "ssh://me:pw@nas/p.git", ()),),
        identity=Identity(None, None), operation=operation or Operation.NONE, last_fetch=None,
        compare_ref=None, compare_ahead=None, compare_behind=None)


def test_a_branch_you_are_not_on_gets_its_own_push_plan():
    """A pipeline pushes any local branch (approved 2026-12-21) to the remote and
    branch its block names, not to the bar's selection: upstream recognized, `-u`
    only without an upstream and with the same name, every push URL redacted,
    refused while an operation is in progress, for a missing branch or remote, and
    for a blocked transport."""
    from gitcc.git.models import Operation, RemoteInfo
    from gitcc.git.push_plan import plan_branch_push
    st = _state((("develop_local", None), ("develop", "origin/develop")), ("origin/develop",))
    plan = plan_branch_push(st, "develop", "origin", "develop", behind=2)
    assert plan.tracked and plan.exists and not plan.set_upstream and plan.behind == 2
    assert plan.urls == ("ssh://me:***@nas/p.git",) and not plan.blocked
    assert plan.args()[-1] == "refs/heads/develop:refs/heads/develop"
    new = plan_branch_push(st, "develop_local", "origin", "develop_local", behind=5)
    assert not new.exists and new.set_upstream and new.behind == 0
    assert not plan_branch_push(st, "develop_local", "origin", "other").set_upstream  # names differ
    assert "merge" in plan_branch_push(_state((("develop", None),), operation=Operation.MERGE),
                                       "develop", "origin", "develop").blocked
    assert plan_branch_push(st, "nope", "origin", "nope").blocked == "There is no local branch nope."
    assert plan_branch_push(st, "develop", "nas", "develop").blocked == "There is no remote nas."
    http = _state((("develop", None),), remotes=(RemoteInfo("origin", "http://example.com/p.git", ()),))
    assert plan_branch_push(http, "develop", "origin", "develop").blocked


def _outgoing(commits: int, files=()):
    from gitcc.git.models import ChangeSet, LogEntry, Outgoing
    entries = tuple(LogEntry(str(i) * 40, str(i) * 7, f"c{i}", "Alice", 0) for i in range(commits))
    return Outgoing("develop", "origin/develop", entries, ChangeSet(A, B, tuple(files)) if commits else None)


def test_a_push_step_that_git_would_refuse_cannot_run():
    """The dry run says before Run… what git would answer: a remote branch with
    commits the local one lacks (pull first), nothing to push, a blocked plan;
    a branch not on the remote yet is fine (the push creates it)."""
    from gitcc.git.models import FileChange
    from gitcc.git.push_plan import PushPlan
    push = Block(Action.PUSH, source="develop", remote="origin", remote_branch="develop")
    plan = PushPlan(local="develop", remote="origin", remote_branch="develop", exists=True, tracked=True)
    files = (FileChange("a.py", "M", ".", "ordinary"),)
    dry = pipeline_run.push_dry_run(push, plan, _outgoing(2, files), "fetched 3 min ago")
    assert dry.problem is None and dry.facts.commits == 2 and dry.facts.files == 1 and dry.push is plan
    behind = pipeline_run.push_dry_run(push, replace(plan, behind=3), _outgoing(2, files), "fetched 3 min ago")
    assert "origin/develop has 3 commits that develop does not have" in behind.problem
    assert "add a Pull step" in behind.problem
    assert "nothing to push" in pipeline_run.push_dry_run(push, plan, _outgoing(0)).problem
    created = pipeline_run.push_dry_run(push, replace(plan, exists=False, tracked=False), _outgoing(0))
    assert created.problem is None and not created.facts.remote_exists
    assert pipeline_run.push_dry_run(push, replace(plan, blocked="No."), _outgoing(1, files)).problem == "No."


def test_a_push_compared_with_an_old_fetch_asks_to_fetch_again():
    """A push's dry run compares with the remote-tracking branch here, never by
    contacting the remote: it says how old that is, and past
    pipelines.fetch_max_minutes (default 15) Run… asks to fetch again first."""
    from gitcc import config
    assert config.DEFAULTS["pipelines.fetch_max_minutes"] == 15
    assert pipeline_run.fetch_age(1000.0, 1000.0 + 10 * 60, 15) == ("fetched 10 min ago", False)
    assert pipeline_run.fetch_age(1000.0, 1000.0 + 20 * 60, 15) == ("fetched 20 min ago", True)
    assert pipeline_run.fetch_age(None, 1000.0, 15) == ("never fetched", True)


def test_a_delete_step_with_its_remote_follows_delete_branch_rules():
    """Delete local and remote only when Delete branch… would offer it (§3): the
    upstream in sync, allowed; otherwise the step cannot run and says why. Local
    only always passes (Repo.delete_plan refuses current and protected branches);
    the description says the commits lost."""
    from gitcc.git.models import DeletePlan
    base = DeletePlan("old", A, "origin/old", (), False, False, remote="origin", remote_branch="old",
                      upstream_oid=A)
    both = Block(Action.DELETE_BRANCH, target="old", with_remote=True)
    assert pipeline_run.delete_dry_run(both, base, "1 h ago").problem is None
    behind = replace(base, upstream_oid=B, upstream_ahead=1)
    assert "not in sync" in pipeline_run.delete_dry_run(both, behind, "1 h ago").problem
    refused = replace(base, remote_refused="it is the remote's default branch.")
    assert "cannot be deleted: it is the remote's default" in pipeline_run.delete_dry_run(both, refused, "x").problem
    alone = replace(base, upstream=None, upstream_oid=None, remote=None, remote_branch=None)
    assert "has no upstream" in pipeline_run.delete_dry_run(both, alone, "x").problem
    local = Block(Action.DELETE_BRANCH, target="old")
    assert pipeline_run.delete_dry_run(local, behind, "x").problem is None
    from gitcc.git.models import LogEntry
    lost = replace(base, unique=(LogEntry(B, "bbbbbbb", "Only here", "A", 0),))
    from gitcc.widgets.pipeline_text import describe
    assert "Lost with it: 1 commit found only on old" in describe(local, "main", pipeline_run.delete_dry_run(local, lost, "x").facts)


def test_a_step_confirmed_by_another_flows_dialog_names_its_place():
    """Delete branch…'s own dialog is the Delete step's confirmation: its heading
    says the step and its place, what is done already, and what cannot be undone;
    Cancel keeps things as they are."""
    both = Block(Action.DELETE_BRANCH, target="old", with_remote=True)
    view = pipeline_run.step_view("release", both, 2, 4)
    assert view.heading == "Step 3 of 4: Delete old and its remote branch"
    assert view.done == "\"release\": 2 steps of 4 done." and "cannot be brought back" in view.why
    assert view.cancel == "Cancel"
    assert pipeline_run.step_view("release", both, 0, 4).done == "\"release\": the first step."


def test_the_push_summary_says_the_branch_is_not_the_one_you_are_on():
    """A pipeline pushes a branch you are not on: the summary's From chip is in
    the local branch color (not the current one's) and a line says so; the Push
    page's own push (the current branch) is unchanged."""
    from gitcc.git.push_plan import PushPlan
    from gitcc.widgets.branch_css import BranchKind
    from gitcc.widgets.confirm_text import push_summary
    plan = PushPlan(local="develop", remote="origin", remote_branch="develop", exists=True, tracked=True,
                    urls=("ssh://nas/p.git",))
    other = push_summary(plan, 1, False, (), (), None, (), on="develop_local")
    assert any("develop is not the branch you are on (develop_local)" in n for n in other.notes)
    from gitcc.widgets.confirm_text import Ref
    assert [p.kind for p in other.lines[0].parts if isinstance(p, Ref)] == [BranchKind.LOCAL]
    same = push_summary(plan, 1, False, (), (), None, (), on="develop")
    assert not any("not the branch you are on" in n for n in same.notes)
    assert [p.kind for p in same.lines[0].parts if isinstance(p, Ref)] == [BranchKind.CURRENT]


async def _push_dry(repo: Repo, block: Block) -> DryRun:
    """What win/pipelines._push_dry_run does (checked by the source scan below)."""
    from gitcc.git.push_plan import plan_branch_push
    st = await repo.refresh()
    distance = await repo.branch_distance(block.source, block.remote, block.remote_branch)
    plan = plan_branch_push(st, block.source, block.remote, block.remote_branch, distance[1] if distance else 0)
    out = await repo.outgoing(block.source, block.remote, plan.target if plan.exists else None)
    urls, key = await repo.push_urls_and_key(block.remote)
    plan = replace(plan.with_urls(urls, key), tip=out.tip, sent_paths=out.sent_paths,
                   history_only=out.history_only, remote_refs=out.remote_refs)
    return pipeline_run.push_dry_run(block, plan, out)


async def _push(repo: Repo, dry: DryRun) -> None:
    """What the step's push does (win/push._push with the plan the dry run made)."""
    plan = dry.push
    await repo.push(plan.local, plan.remote, plan.remote_branch, plan.set_upstream,
                    expected_urls=plan.urls, expected_urls_key=plan.urls_key,
                    expected_tip=plan.tip, expected_remote_refs=plan.remote_refs)


def _branch_setup(alice: Path) -> None:
    """develop on origin; locally develop gets a commit while you stay on main,
    which has a commit of its own that must not go anywhere."""
    git(alice, "push", "-q", "origin", "main:develop")
    git(alice, "branch", "--track", "develop", "origin/develop")
    git(alice, "switch", "-q", "develop")
    commit_file(alice, "d.txt", "d\n", "On develop")
    git(alice, "switch", "-q", "main")
    commit_file(alice, "m.txt", "m\n", "Only on main")


PUSH_DEVELOP = Block(Action.PUSH, source="develop", remote="origin", remote_branch="develop")


def test_push_of_a_branch_you_are_not_on_sends_only_that_branch(setup):
    """M37 S3 (spec: "a push of a branch you are not on"): on main, the step
    pushes develop; the remote gets exactly develop's listed commit, main's
    own commit goes nowhere, your folder stays on main."""
    alice = setup.alice
    _branch_setup(alice)
    remote_main = git(setup.remote, "rev-parse", "main")

    async def flow():
        repo = await Repo.open(GitRunner(), alice)
        dry = await _push_dry(repo, PUSH_DEVELOP)
        assert dry.problem is None and [c.summary for c in dry.outgoing.commits] == ["On develop"]
        assert dry.push.tracked and not dry.push.set_upstream
        await _push(repo, dry)

    run(flow())
    assert rev(setup.remote, "develop") == rev(alice, "develop")
    assert git(setup.remote, "rev-parse", "main") == remote_main
    assert git(setup.remote, "log", "--format=%s", "--all").count("Only on main") == 0
    assert git(alice, "symbolic-ref", "--short", "HEAD").strip() == "main"


def test_push_step_aborts_when_tip_url_or_remote_ref_moved(setup, tmp_path):
    """§3 for a pipeline's push too: the branch got a commit after the dry run,
    the push URL changed, or the remote-tracking branches moved (a fetch): nothing
    is pushed; the remote keeps what it had."""
    import pytest
    from gitcc.git.repo import PushChangedError
    alice = setup.alice
    _branch_setup(alice)
    before = git(setup.remote, "rev-parse", "develop")
    elsewhere = tmp_path / "elsewhere.git"
    git(tmp_path, "init", "-q", "--bare", str(elsewhere))

    async def flow():
        repo = await Repo.open(GitRunner(), alice)
        dry = await _push_dry(repo, PUSH_DEVELOP)
        git(alice, "update-ref", "refs/heads/develop", rev(alice, "main"))  # the tip moved
        with pytest.raises(PushChangedError):
            await _push(repo, dry)
        git(alice, "update-ref", "refs/heads/develop", dry.push.tip)
        git(alice, "remote", "set-url", "--push", "origin", str(elsewhere))
        with pytest.raises(PushChangedError):
            await _push(repo, dry)
        git(alice, "remote", "set-url", "--delete", "--push", "origin", str(elsewhere))
        git(alice, "update-ref", "refs/remotes/origin/develop", rev(alice, "main"))  # a "fetch" moved it
        with pytest.raises(PushChangedError):
            await _push(repo, dry)

    run(flow())
    assert git(setup.remote, "rev-parse", "develop") == before
    assert git(elsewhere, "for-each-ref").strip() == ""


def test_push_step_says_git_would_refuse_when_behind(setup):
    """Someone pushed to develop since: the dry run counts the commits the local
    branch lacks (from the remote-tracking branch, nothing contacted) and the step
    cannot run, before git refuses."""
    alice, bob = setup.alice, setup.bob
    _branch_setup(alice)
    git(bob, "fetch", "-q")
    git(bob, "switch", "-q", "-c", "develop", "origin/develop")
    commit_file(bob, "b.txt", "b\n", "Bob's work")
    git(bob, "push", "-q", "origin", "develop")
    git(alice, "fetch", "-q")

    async def flow():
        repo = await Repo.open(GitRunner(), alice)
        dry = await _push_dry(repo, PUSH_DEVELOP)
        assert dry.push.behind == 1 and "1 commit that develop does not have" in dry.problem

    run(flow())


def test_window_runs_push_and_delete_steps_through_the_usual_flows():
    """The window's Push step uses the Push page's own flow (sensitive files, new
    push URLs, the summary) and its dry run builds the plan as the tests above do;
    the push runs only inside the step, after the list was checked to be for this
    push; the Delete step uses Delete branch…'s own dialog with only the block's
    choice, and Repo.delete_branch re-checks everything."""
    from conftest import method_body
    dry = method_body("_push_dry_run")
    assert "plan_branch_push(st, block.source, block.remote, block.remote_branch," in dry
    assert "repo.outgoing(block.source, block.remote, plan.target if plan.exists else None)" in dry
    assert "replace(plan.with_urls(urls, key), tip=out.tip, sent_paths=out.sent_paths," in dry
    assert "remote_refs=out.remote_refs" in dry
    step = method_body("_pipeline_run_step")
    assert "self._request_push(PushRequest(dry.push, len(dry.outgoing.commits), dry.outgoing, step=step, go=go))" in step
    assert "if dry.stale:" in step and "self._pipeline_ask_fetch(" in step
    assert "self._show_delete_dialog(repo, dry.delete," in step and "only=block.with_remote" in step
    execute = method_body("_pipeline_execute")
    assert "if not outgoing_matches(dry.push, dry.outgoing):" in execute
    assert "await self._push(PushRequest(" in execute
    assert "await repo.delete_branch(dry.delete, block.with_remote)" in execute
    flow = method_body("_request_push")
    assert "sensitive_paths(plan.sent_paths, patterns)" in flow and "self._check_destinations(req)" in flow
    dialog = method_body("_show_delete_dialog")
    assert 'actions = [] if only else [("local", local_label' in dialog


def test_the_merge_block_draws_the_merge_windows_pictures():
    """S3b: a merge block shows the "Merge…" window's own Now → After pair (one
    shared widget, never a copy: CLAUDE.md §6), fed by the step's dry run; a push
    block lists every commit it sends and their files by type, as the Push page."""
    from conftest import SRC
    block = (SRC / "widgets" / "pipeline_block.py").read_text(encoding="utf-8")
    window = (SRC / "widgets" / "merge_window.py").read_text(encoding="utf-8")
    assert "self._pictures = MergePictures(kind, target)" in window and "MergeDrawing(" not in window
    assert "MergePictures(m.source_kind, target" in block and "MergeDrawing(" not in block
    assert "pictures.show_after(after_picture(m, dry.option.choice))" in block
    assert "fill_type_pills(pills, files)" in block and "for c in out.commits" in block


# -- S4: Undo last step -----------------------------------------------------------------------

def test_undo_says_what_changes_back_and_asks_with_cancel_first():
    """Owner: "the best, if possible". The confirmation names the step and every
    operation in words (which branch goes back to which id, only if it is still
    where the step left it); the remote half of a deletion is said to stay."""
    from gitcc.git.pipelines import undo_plan
    noted = Noted(before=(("develop", A),), after=(("develop", B),), on="develop_local")
    words = pipeline_run.undo_confirm(PACK, undo_plan(PACK, noted), 1)
    assert words.heading == "Undo step 1: Pack develop_local into develop?"
    line = words.lists[0][1][0]
    assert line.startswith("develop goes back to aaaaaaa") and "only if it is still at bbbbbbb" in line
    assert "Your folder does not change" in line and not words.destructive
    delete = Block(Action.DELETE_BRANCH, target="old", with_remote=True)
    words = pipeline_run.undo_confirm(delete, undo_plan(delete, Noted(before=(("old", C),))), 2)
    assert "old is created again at ccccccc" in words.lists[0][1][0]
    assert words.warnings and "remote branch cannot be brought back" in words.warnings[0]
    here = Noted(before=(("develop", A),), after=(("develop", A),), on="develop")
    pack_here = Block(Action.MERGE, Way.PACK, source="x", target="develop")
    op = undo_plan(pack_here, here).ops[0]
    assert (op.old, op.new) == (A, A)  # the branch did not move: reset --merge to where it is
    assert "taken out again" in pipeline_run.undo_line(op)


def test_undo_runs_each_operation_with_its_checks():
    """The window's undo (source scan): the pipeline must still be the one
    confirmed; a merge into another branch goes back with update-ref old/new (git
    refuses if it moved); into the branch you are on only when you are still on it
    at the id the step left, with reset --keep / --merge (never --hard); a commit
    as Undo last commit, its message back into the step; a new branch removed only
    where it was created; a deleted one created again at its id."""
    from conftest import method_body
    execute = method_body("_pipeline_undo_execute")
    assert "if repo is not self.repo or pipeline != confirmed:" in execute
    assert "page.step_undone(name, message)" in execute
    body = method_body("_pipeline_apply_ops")  # shared with the restore point
    assert '"reset", "--hard"' not in body and "reset_to(op.old, \"hard\"" not in body
    assert "await repo.undo_merge_into(op.branch, op.new, op.old)" in body
    assert "if here != op.branch or tip != op.new:" in body
    assert 'await repo.reset_to(op.old, "keep" if op.kind is UndoKind.RESET_KEEP else "merge")' in body
    assert "message = await repo.undo_last_commit(op.new)" in body
    assert "await repo.remove_new_branch(op.branch, op.new)" in body
    assert "await repo.restore_branch(op.branch, op.old)" in body
    ask = method_body("_pipeline_undo")
    assert "if undo.refused:" in ask and "self._run(lambda: self._pipeline_undo_execute(" in ask


def test_undo_of_a_pack_elsewhere_on_a_real_repository(setup):
    """The owner's first step undone: develop goes back to where it was, only while
    it is still at the pack's commit (a commit made on it since makes git refuse,
    nothing thrown away)."""
    alice = setup.alice
    _owner_branches(alice)
    old = rev(alice, "develop")

    async def flow():
        repo = await Repo.open(GitRunner(), alice)
        dry = await _dry(repo, PACK)
        await repo.merge_into("develop_local", "develop", dry.option.strategy, dry.merge.target_oid,
                              dry.merge.comparison.tip, dry.message)
        new = rev(alice, "develop")
        await repo.undo_merge_into("develop", new, old)
        assert rev(alice, "develop") == old
        await repo.merge_into("develop_local", "develop", dry.option.strategy, dry.merge.target_oid,
                              dry.merge.comparison.tip, dry.message)
        packed = rev(alice, "develop")
        git(alice, "update-ref", "refs/heads/develop", rev(alice, "develop_local"))  # moved since
        import pytest
        from gitcc.git.runner import GitError
        with pytest.raises((GitError, ValueError)):
            await repo.undo_merge_into("develop", packed, old)
        assert rev(alice, "develop") == rev(alice, "develop_local")

    run(flow())


def test_the_page_offers_undo_for_the_last_step_done():
    """"Undo last step…" is there once a step is done (started or finished), not
    while a merge waits on its conflicts; undone, the step is the next one again
    and an undone commit's message goes back into its step."""
    from conftest import SRC
    page = (SRC / "widgets" / "pipelines_page.py").read_text(encoding="utf-8")
    assert 'self._undo_button = Gtk.Button(label="Undo last step…"' in page
    assert "p.run is not None and bool(p.run.done)\n" in page and "and p.run.waiting is None)" in page
    assert "back = set_message(back, index, message)" in page
    window = (SRC / "window.py").read_text(encoding="utf-8")
    assert '"undo-requested", lambda _p, name: background.start(self._pipeline_undo(name))' in window


# -- S5: the overview ----------------------------------------------------------------------

def _owners_story():
    from gitcc.git.pipelines import Context
    from gitcc.widgets.pipeline_story import story
    flow = (PACK,
            Block(Action.PUSH, source="develop", remote="origin", remote_branch="develop"),
            Block(Action.PUSH, source="develop", remote="nas", remote_branch="develop"),
            BACK)
    ctx = Context("develop_local", frozenset({"develop_local", "develop"}), frozenset({"origin", "nas"}),
                  frozenset({("origin", "develop")}), {"develop": ("origin", "develop")})
    return story(flow, ctx)


def test_the_strip_tells_the_owners_flow_step_by_step():
    """Owner, 2026-12-22: the overview as a comic strip, and under each card "at
    this point develop_local and develop are the same but develop has the
    commits squashed". The owner's flow (pack develop_local into develop, push
    to origin and to nas, merge back): who gives, what moves, who receives, and
    which branches are now the same or have the same files with different
    histories, from what the steps imply."""
    from gitcc.widgets.branch_css import BranchKind
    from gitcc.widgets.pipeline_text import plain
    told = _owners_story()
    pack, origin, nas, back = told.cards
    assert (pack.title, pack.give.name, pack.give.kind, pack.get.name, pack.get.kind) == (
        "Pack", "develop_local", BranchKind.CURRENT, "develop", BranchKind.LOCAL)
    assert (pack.arrow, pack.get_note) == ("pack into one commit", "1 new commit")
    assert plain(pack.now) == ("develop has the work of develop_local packed into one commit; develop_local "
                               "keeps every single commit.")
    assert plain(origin.now) == "origin/develop is now the same as develop."
    assert origin.get.kind is BranchKind.REMOTE
    assert plain(nas.now) == "nas/develop is created, the same as develop. It is the same as origin/develop too."
    assert nas.get_note == "created"
    assert plain(back.now) == (
        "develop_local takes back what develop received, with a merge commit. develop_local now has the same "
        "files as develop, origin/develop and nas/develop, with a different history: develop, origin/develop "
        "and nas/develop have the work packed into one commit, develop_local keeps every single commit.")
    assert plain(told.end) == (
        "At the end, if every step runs as planned: develop_local, develop, origin/develop and nas/develop "
        "have the same files; develop, origin/develop and nas/develop are the same commits.")


def test_the_strip_says_a_staged_pack_a_deletion_and_an_incomplete_step():
    """A pack into the branch you are on only stages (its Commit makes the commit);
    a deletion with its remote branch removes the upstream only; a step not
    chosen yet says so instead of guessing; branches that end up alone or
    untouched are said too."""
    from gitcc.git.pipelines import Context
    from gitcc.widgets.pipeline_story import story
    from gitcc.widgets.pipeline_text import plain
    here = Block(Action.MERGE, Way.PACK, source="develop_local", target="develop")
    ctx = Context("develop", frozenset({"develop_local", "develop"}))
    staged, commit = story((here, Block(Action.COMMIT, target="develop")), ctx).cards
    assert staged.get_note == "staged, not committed yet" and "the next Commit makes it one commit" in plain(staged.now)
    assert plain(commit.now) == "develop has the packed work as one new commit."
    end = plain(story((here, Block(Action.COMMIT, target="develop")), ctx).end)
    assert "develop ends up different from every other branch here." in end
    assert "develop_local does not change." in end

    flow = (Block(Action.PUSH, source="x", remote="origin", remote_branch="x"),
            Block(Action.DELETE_BRANCH, target="x", with_remote=True))
    ctx = Context("main", frozenset({"main", "x"}), frozenset({"origin"}), frozenset({("origin", "x")}),
                  {"x": ("origin", "x")})
    told = story(flow, ctx)
    assert plain(told.cards[1].now) == "x is deleted, and its upstream on the remote with it."
    assert told.cards[1].get is None and told.cards[1].arrow == "deleted"
    assert plain(told.end) == "At the end, if every step runs as planned: x and origin/x are deleted."
    unchosen = story((Block(Action.MERGE),), ctx).cards[0]
    assert plain(unchosen.now) == "Not complete yet: Choose how to merge."


def test_the_strip_never_claims_what_the_steps_do_not_imply():
    """Places start unrelated: develop and origin/develop are not said to be the
    same before a step makes them so (gitcc does not know without git, and a
    wrong "the same" could lead to a wrong action); a tie says the source does
    not change."""
    from gitcc.git.pipelines import Context
    from gitcc.widgets.pipeline_story import story
    from gitcc.widgets.pipeline_text import plain
    tie = Block(Action.MERGE, Way.TIE, source="feature", target="develop")
    ctx = Context("develop", frozenset({"develop", "feature"}), frozenset({"origin"}),
                  frozenset({("origin", "develop")}), {"develop": ("origin", "develop")})
    told = story((tie,), ctx)
    assert plain(told.cards[0].now) == ("develop has the work of feature too, joined by a merge commit; feature "
                                        "does not change.")
    assert "same" not in plain(told.end)


# -- the restore point (owner, 2026-12-22) ------------------------------------------------

def _owners_run(done: int):
    """The owner's flow started on develop_local (develop at A, develop_local at
    C), `done` steps run: the pack moves develop to B, the pushes move nothing
    local, the merge back moves develop_local to D."""
    from gitcc.git.pipelines import Pipeline, Run, named_locals
    flow = (PACK, Block(Action.PUSH, source="develop", remote="origin", remote_branch="develop"), BACK)
    at = Noted(tuple((b, {"develop": A, "develop_local": C}[b]) for b in named_locals(flow)), (), "develop_local")
    steps = (Noted((("develop", A),), (("develop", B),), "develop_local"), Noted((), (), "develop_local"),
             Noted((("develop_local", C),), (("develop_local", D),), "develop_local"))
    return Pipeline("release", flow, Run(steps[:done], start=at))


D = "d" * 40


def test_back_to_before_the_run_goes_past_a_push():
    """Undo stops at a push; the restore point puts every branch back where Start…
    found it, all at once: the branch you are on with reset --keep, the others
    with update-ref old/new; what was pushed is said to stay on the remote."""
    from gitcc.git.pipelines import UndoKind, restore_plan
    p = _owners_run(3)
    plan = restore_plan(p, {"develop": B, "develop_local": D}, "develop_local")
    assert [(op.kind, op.branch, op.old, op.new) for op in plan.ops] == [
        (UndoKind.RESET_KEEP, "develop_local", C, D), (UndoKind.UPDATE_REF, "develop", A, B)]
    assert "origin/develop" in plan.note and "force push" in plan.note
    words = pipeline_run.restore_confirm(p, plan, {"develop": ("bbbbbbb Pack",), "develop_local": ()})
    assert words.heading == "Back to before the run of \"release\"?" and words.destructive
    assert ("Commits that leave develop", ("bbbbbbb Pack",)) in words.lists and words.warnings


def test_the_restore_point_never_throws_away_a_commit_made_since():
    """A branch not where the run left it (a commit by hand, a change in a
    terminal) refuses the whole restore: nothing is put back, so nothing is lost;
    a run started by an older gitcc, a waiting merge, no step done: refused too."""
    from gitcc.git.pipelines import Pipeline, Run, restore_plan
    p = _owners_run(3)
    refused = restore_plan(p, {"develop": B, "develop_local": "e" * 40}, "develop_local").refused
    assert refused.startswith("develop_local changed since the run's last step")
    assert restore_plan(Pipeline("p", p.blocks, Run(p.run.done)), {}, "x").refused  # no restore point
    assert restore_plan(_owners_run(0), {"develop": A, "develop_local": C}, "develop_local").refused
    waiting = Pipeline("p", p.blocks, Run(p.run.done[:1], Noted(), p.run.start))
    assert "waiting" in restore_plan(waiting, {"develop": B, "develop_local": C}, "develop_local").refused


def test_the_restore_point_puts_back_created_and_deleted_branches_and_the_switch():
    """Branches the run deleted are created again first, then you switch back to
    the branch you were on, then the moved branches go back, then the branches
    the run created are deleted (only where they were made); a run stopped after
    a pack into the branch you are on takes the staged changes out first."""
    from gitcc.git.pipelines import Pipeline, Run, UndoKind, restore_plan
    flow = (Block(Action.NEW_BRANCH, target="n", source="main", switch=True),
            Block(Action.DELETE_BRANCH, target="old"))
    at = Noted((("n", None), ("main", A), ("old", C)), (), "main")
    run_ = Run((Noted((("n", None),), (("n", A),), "main"), Noted((("old", C),), (("old", None),), "n")), start=at)
    plan = restore_plan(Pipeline("p", flow, run_), {"n": A, "main": A, "old": None}, "n")
    assert [(op.kind, op.branch) for op in plan.ops] == [
        (UndoKind.RECREATE, "old"), (UndoKind.SWITCH, "main"), (UndoKind.DELETE, "n")]
    pack_here = Block(Action.MERGE, Way.PACK, source="x", target="main")
    staged = Pipeline("p", (pack_here,), Run((Noted((("main", A),), (("main", A),), "main"),),
                                             start=Noted((("x", B), ("main", A)), (), "main")))
    plan = restore_plan(staged, {"x": B, "main": A}, "main")
    assert [(op.kind, op.old) for op in plan.ops] == [(UndoKind.RESET_MERGE, A)]


def test_the_restore_point_is_noted_at_start_and_saved(tmp_path):
    """Start… notes where every branch the pipeline names is (after the fetch,
    before locking) and the branch you are on; the steps keep it; it is saved
    with the run and survives closing gitcc."""
    from conftest import method_body
    from gitcc.git.pipeline_store import PipelineStore
    from gitcc.git.pipelines import Pipeline, start, step_done
    p = _owners_run(1)
    store = PipelineStore(tmp_path / "p.json")
    store.save([p])
    assert store.load() == [p] and store.load()[0].run.start == p.run.start
    at = p.run.start
    assert step_done(start(Pipeline("q", p.blocks), at), Noted()).run.start == at
    body = method_body("_start_pipeline")
    assert body.index("await repo.fetch(remote)") < body.index("named_locals(pipeline.blocks)")
    assert "self._pipelines_page.started(name, at)" in body
    restore = method_body("_pipeline_restore_execute")
    assert "if again != plan:" in restore and 'await self._pipeline_apply_ops(repo, plan.ops, "the run")' in restore
