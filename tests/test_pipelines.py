"""Pipelines (M37, full spec §9 "M37 Pipelines", approved 2026-12-21): the pure
model (checks at opening, service steps, suggestions, places, states, the run and
Undo) and its words. No git, no display."""

from __future__ import annotations

import pytest

from gitcc.git.pipelines import (
    Action,
    Block,
    Context,
    Noted,
    Pipeline,
    PipelineLocked,
    Place,
    Run,
    State,
    UndoKind,
    Way,
    abandon,
    arrow,
    check,
    current_at,
    default_push,
    edit,
    is_service,
    next_step,
    places,
    start,
    start_problem,
    state,
    step_done,
    step_waiting,
    suggestions,
    undo_last,
    undo_plan,
)
from gitcc.widgets import pipeline_text
from gitcc.widgets.pipeline_text import Facts, back_message, describe, state_words, title

A, B, C = "a" * 40, "b" * 40, "c" * 40

PACK = Block(Action.MERGE, Way.PACK, source="develop_local", target="develop")
PUSH_ORIGIN = Block(Action.PUSH, source="develop", remote="origin", remote_branch="develop")
PUSH_NAS = Block(Action.PUSH, source="develop", remote="nas", remote_branch="develop")
BACK = Block(Action.MERGE, Way.BACK, source="develop", target="develop_local")
OWNER = (PACK, PUSH_ORIGIN, PUSH_NAS, BACK)  # the owner's flow, on develop_local


def ctx(current: str = "develop_local", **kw) -> Context:
    base = dict(
        current=current,
        locals=frozenset({"develop_local", "develop", "main"}),
        remotes=frozenset({"origin", "nas"}),
        remote_branches=frozenset({("origin", "develop"), ("nas", "develop"), ("nas", "develop_local"),
                                   ("origin", "main")}),
        upstreams={"develop": ("origin", "develop"), "develop_local": ("nas", "develop_local")},
    )
    base.update(kw)
    return Context(**base)


# -- checks at opening ----------------------------------------------------------------

def test_owners_flow_passes_every_check():
    """The owner's own pipeline (pack develop_local into develop, push it to origin
    and nas, merge back) must be startable from develop_local."""
    assert check(OWNER, ctx()) == (None, None, None, None)
    assert start_problem(Pipeline("release", OWNER), ctx()) is None


def test_missing_branch_and_remote_are_caught_before_starting():
    """Owner: "at opening, prevent everything that can be prevented": a branch or a
    remote that does not exist stops the start, naming the step."""
    blocks = (Block(Action.PUSH, source="feature", remote="origin", remote_branch="feature"),
              Block(Action.PUSH, source="develop", remote="backup", remote_branch="develop"))
    problems = check(blocks, ctx())
    assert "no local branch feature" in problems[0]
    assert "no remote backup" in problems[1]
    assert start_problem(Pipeline("p", blocks), ctx()).startswith("Step 1:")


def test_a_step_after_a_deletion_cannot_use_the_deleted_branch():
    """A later step naming a branch an earlier step deletes would fail half-way
    through the run: it is refused at opening, naming the deleting step."""
    blocks = (Block(Action.DELETE_BRANCH, target="develop_local"),
              Block(Action.PUSH, source="develop_local", remote="nas", remote_branch="develop_local"))
    assert "deleted in step 1" in check(blocks, ctx(current="develop"))[1]


def test_commit_and_overwrite_follow_the_switches_before_them():
    """A commit is made on the branch you are on: refused unless a switch earlier in
    the pipeline brings you there. Overwrite likewise; deleting the branch you
    will be on is refused."""
    commit = Block(Action.COMMIT, target="develop")
    assert "Switch to develop" in check((commit,), ctx())[0]
    assert check((Block(Action.SWITCH, target="develop"), commit), ctx()) == (None, None)
    overwrite = Block(Action.MERGE, Way.OVERWRITE, target="develop", remote="origin", remote_branch="develop")
    assert "Only the branch you are on" in check((overwrite,), ctx())[0]
    assert "branch you are on" in check((Block(Action.DELETE_BRANCH, target="develop_local"),), ctx())[0]


def test_a_new_branch_exists_for_the_steps_after_it():
    """A branch created by an earlier step is not "missing" for the later ones; one
    that exists already cannot be created."""
    blocks = (Block(Action.NEW_BRANCH, target="develop_local2", source="develop", switch=True),
              Block(Action.COMMIT, target="develop_local2"))
    assert check(blocks, ctx()) == (None, None)
    assert "exists already" in check((Block(Action.NEW_BRANCH, target="main", source="develop"),), ctx())[0]
    assert current_at(blocks, 1, "develop_local") == "develop_local2"


def test_incomplete_or_odd_blocks_are_refused():
    """A block without its names, a merge into itself, a name that git would take
    as an option: refused with words, before git is ever asked."""
    assert check((Block(Action.MERGE),), ctx())[0] == "Choose how to merge."
    assert "into itself" in check((Block(Action.MERGE, Way.TIE, source="develop", target="develop"),), ctx())[0]
    assert "not a valid name" in check((Block(Action.SWITCH, target="-f"),), ctx())[0]
    pull = Block(Action.MERGE, Way.PULL, target="develop", remote="origin", remote_branch="gone")
    assert "origin/gone is not there" in check((pull,), ctx())[0]


# -- service steps and suggestions ----------------------------------------------------

def test_service_steps_are_the_ones_that_realign_after_the_pipelines_own_work():
    """Owner: the commit / push that realign a branch after a pack are "service"
    ones (they confuse people who don't know git well) and are marked as such."""
    assert not is_service(OWNER, 0, "develop_local")
    assert is_service(OWNER, 1, "develop_local") and is_service(OWNER, 2, "develop_local")
    assert is_service(OWNER, 3, "develop_local")
    assert not is_service((PUSH_ORIGIN,), 0, "develop_local")  # a push of work done before


def test_pack_into_the_current_branch_suggests_only_its_commit():
    """A pack into the branch you are on only stages: its Commit comes first, and
    nothing else is suggested before it."""
    pack_here = Block(Action.MERGE, Way.PACK, source="develop_local", target="develop")
    assert suggestions((pack_here,), ctx(current="develop")) == (Block(Action.COMMIT, target="develop"),)


def test_after_a_pack_elsewhere_pushes_to_every_remote_then_the_merge_back():
    """The owner's flow is suggested step by step: a pack into another branch is
    the commit already, so its pushes (upstream first, then every remote with the
    branch) and then the merge back."""
    assert suggestions((PACK,), ctx()) == (PUSH_ORIGIN, PUSH_NAS, BACK)
    assert suggestions((PACK, PUSH_ORIGIN, PUSH_NAS), ctx()) == (BACK,)
    after_back = suggestions(OWNER, ctx())
    assert after_back == (Block(Action.PUSH, source="develop_local", remote="nas", remote_branch="develop_local"),)


def test_no_merge_back_once_the_source_is_deleted():
    """A deleted source has nothing to merge back into (from main: the pack into
    develop is the commit already, so the pushes are still suggested)."""
    blocks = (PACK, Block(Action.DELETE_BRANCH, target="develop_local", with_remote=False))
    suggested = suggestions(blocks, ctx(current="main"))
    assert PUSH_ORIGIN in suggested and BACK not in suggested


def test_default_push_is_the_upstream_else_the_only_match():
    """The remote ▾ of a push defaults like the band: the upstream, else the only
    remote with the same name, else nothing chosen for the user."""
    assert default_push("develop", ctx()) == ("origin", "develop")
    assert default_push("main", ctx()) == ("origin", "main")
    assert default_push("feature", ctx()) is None  # two remotes: the user chooses
    assert default_push("feature", ctx(remotes=frozenset({"origin"}))) == ("origin", "feature")


# -- the overview's places ------------------------------------------------------------

def test_places_are_the_two_locals_each_with_its_remotes():
    """Owner: the rows are the local branches, each followed by the remote branches
    the blocks name for it (develop_local's own copy on nas foreseen too)."""
    blocks = OWNER + (Block(Action.PUSH, source="develop_local", remote="nas", remote_branch="develop_local"),)
    assert places(blocks) == (
        Place("develop_local"), Place("develop_local", "nas", "develop_local"),
        Place("develop"), Place("develop", "origin", "develop"), Place("develop", "nas", "develop"),
    )
    assert arrow(PUSH_NAS) == (Place("develop"), Place("develop", "nas", "develop"))
    assert arrow(Block(Action.COMMIT, target="develop")) == (None, Place("develop"))


# -- states and the run ---------------------------------------------------------------

def test_a_started_pipeline_cannot_be_changed():
    """Owner: "no changing idea after step 1 of 5": while started the blocks are
    locked; only abandoning the run (nothing undone) makes it a draft again."""
    p = step_done(start(Pipeline("release", OWNER)), Noted())
    assert state(p) is State.STARTED and next_step(p) == 1
    with pytest.raises(PipelineLocked):
        edit(p, OWNER[:2])
    with pytest.raises(PipelineLocked):
        start(p)
    draft = abandon(p)
    assert state(draft) is State.DRAFT and draft.blocks == OWNER
    assert edit(draft, OWNER[:2]).blocks == OWNER[:2]


def test_a_finished_pipeline_is_editable_and_starts_again_from_step_one():
    """Finished: every step done; editing forgets the run, the next time is from 1."""
    p = start(Pipeline("p", (PUSH_ORIGIN,)))
    p = step_done(p, Noted())
    assert state(p) is State.FINISHED and next_step(p) is None
    assert edit(p, (PUSH_ORIGIN, PUSH_NAS)).run is None
    with pytest.raises(ValueError):
        step_done(p, Noted())


def test_an_empty_pipeline_cannot_start():
    """Nothing to run: said, not started."""
    assert start_problem(Pipeline("p"), ctx()) == "Add a step first."
    with pytest.raises(ValueError):
        start(Pipeline("p"))


def test_a_merge_stopped_on_conflicts_waits_until_committed():
    """Owner: conflicts are resolved outside gitcc. The run keeps what was noted
    while it waits (when the step is done: pipeline_run.waiting_outcome, tested in
    test_pipeline_run); Undo waits too."""
    noted = Noted(before=(("develop", A),), on="develop", source_tip=B)
    p = step_waiting(start(Pipeline("p", (Block(Action.MERGE, Way.TIE, source="x", target="develop"),))), noted)
    assert p.run.waiting == noted
    with pytest.raises(ValueError):
        undo_last(Pipeline("p", p.blocks, Run((noted,), noted)))


# -- undo -----------------------------------------------------------------------------

def test_undo_of_a_merge_moves_back_exactly_the_ids_noted():
    """Into another branch: update-ref with old and new (git refuses if it moved
    meanwhile); into the current branch: reset --keep, never --hard; a pack into
    the current branch only puts the staged changes back."""
    noted = Noted(before=(("develop", A),), after=(("develop", B),), on="develop_local")
    plan = undo_plan(PACK, noted)
    assert plan.ops[0].kind is UndoKind.UPDATE_REF and (plan.ops[0].old, plan.ops[0].new) == (A, B)
    here = Noted(before=(("develop", A),), after=(("develop", B),), on="develop")
    tie = Block(Action.MERGE, Way.TIE, source="develop_local", target="develop")
    assert undo_plan(tie, here).ops[0].kind is UndoKind.RESET_KEEP
    assert undo_plan(PACK, here).ops[0].kind is UndoKind.RESET_MERGE


def test_a_push_is_never_undone_and_says_so_before():
    """Undoing a push would need a force push, which gitcc never does (§3): refused,
    and the block's description says it before the step runs."""
    assert "force push" in undo_plan(PUSH_ORIGIN, Noted()).refused
    assert "cannot be undone" in describe(PUSH_ORIGIN, "develop_local")
    delete = Block(Action.DELETE_BRANCH, target="old", with_remote=True)
    plan = undo_plan(delete, Noted(before=(("old", C),)))
    assert plan.ops[0].kind is UndoKind.RECREATE and "remote branch cannot" in plan.note


def test_undo_of_a_new_branch_switches_back_first():
    """A branch created and switched to: back to the branch you were on, then the
    new branch deleted; without the noted branch, refused rather than guessed."""
    block = Block(Action.NEW_BRANCH, target="n", source="develop", switch=True)
    plan = undo_plan(block, Noted(after=(("n", A),), on="develop_local"))
    assert [op.kind for op in plan.ops] == [UndoKind.SWITCH, UndoKind.DELETE]
    assert undo_plan(block, Noted()).refused
    assert undo_plan(PACK, Noted(on="x")).refused  # ids not noted


def test_undo_last_returns_the_step_and_reopens_it():
    """Undo concerns only the last step done; afterwards it is the next step again."""
    noted = Noted(before=(("develop", A),), after=(("develop", B),), on="develop_local")
    p = step_done(start(Pipeline("p", OWNER)), noted)
    back, block, got = undo_last(p)
    assert (block, got) == (PACK, noted) and next_step(back) == 0
    with pytest.raises(ValueError):
        undo_last(start(Pipeline("p", OWNER)))


# -- words ----------------------------------------------------------------------------

def test_the_merge_ways_keep_the_merge_windows_names():
    """Owner: keep the "Merge…" window's names, they were clear; a rename here
    must be a decision, not an accident."""
    assert [label for label, _ in pipeline_text.WAY_LABELS.values()] == [
        "Move forward", "Keep both histories, tie them together", "Pack into one commit",
        "Throw away own work, take the remote branch", "Merge back", "Pull"]


def test_push_description_says_what_is_new_or_unusual():
    """The second line is generous: counts, a remote branch not there yet, a branch
    you are not on, and that it cannot be undone."""
    text = describe(PUSH_NAS, "develop_local", Facts(commits=1, files=12, remote_exists=False))
    assert "1 commit, 12 files" in text and "not there yet" in text
    assert "not the branch you are on" in text and "cannot be undone" in text
    assert "not the branch you are on" not in describe(PUSH_NAS, "develop")


def test_conflicts_come_first_and_do_not_block():
    """Owner: a conflict is written big and the step can still run; the text starts
    with it and names the files."""
    text = describe(PACK, "develop_local", Facts(commits=4, conflicts=("a.py", "b.py")))
    assert text.startswith("Conflicts in 2 files: a.py, b.py.") and "can still run" in text


def test_titles_and_back_message():
    """Short titles for toasts and summaries; the merge back's message is the
    pack's with "…and back" on its title (owner, 2026-12-21)."""
    assert title(PACK) == "Pack develop_local into develop"
    assert title(BACK) == "Merge develop back into develop_local"
    assert title(PUSH_NAS) == "Push develop to nas/develop"
    assert back_message("zoom in; filters\n\nbody") == "zoom in; filters …and back\n\nbody"
    assert state_words(0, 5, False) == "Draft · 5 steps"
    assert state_words(2, 5, True) == "Step 3 of 5"
    assert state_words(5, 5, True) == "Finished · 5 steps"


# -- messages written in the steps, the draft's preview (owner, 2026-12-22) ---------------

def test_a_message_can_be_written_in_any_state_and_is_used_once():
    """Owner, 2026-12-22: the message is written in a draft too and kept with the
    pipeline; a started run is locked but its messages are not (the next step's
    box). Once its step is done the step goes back to gitcc's default, so a later
    run never commits an old pack's list of work."""
    from gitcc.git.pipelines import set_message, without_messages
    draft = set_message(Pipeline("p", OWNER), 0, "Zoom in")
    assert draft.blocks[0].message == "Zoom in" and state(draft) is State.DRAFT
    running = set_message(start(Pipeline("p", OWNER)), 3, "…and back")
    assert running.blocks[3].message == "…and back" and state(running) is State.STARTED
    done = step_done(start(draft), Noted())
    assert done.blocks[0].message == ""
    assert without_messages(draft) == Pipeline("p", OWNER)
    assert set_message(draft, 9, "x") == draft  # no such step: nothing changes


def test_step_one_of_a_draft_is_previewed():
    """Owner, 2026-12-22: the drawing and the message of a merge were not seen
    before Start…. Step 1 of a draft (or of a finished pipeline) gets its dry run
    on the repository as it is now; the later steps depend on the ones before and
    wait; a started run previews its next step."""
    from gitcc.git.pipelines import preview_step
    assert preview_step(Pipeline("p", OWNER)) == 0
    assert preview_step(Pipeline("p")) is None
    assert preview_step(step_done(start(Pipeline("p", OWNER)), Noted())) == 1
    finished = Pipeline("p", (PACK,), Run((Noted(),)))
    assert state(finished) is State.FINISHED and preview_step(finished) == 0


def test_descriptions_show_branches_as_chips_and_say_undo_apart():
    """Owner, 2026-12-22: every branch and remote branch as its chip in its color
    (the branch you are on teal, another local blue, a remote branch purple),
    counts in bold, the folder sentence and whether it can be undone apart; the
    text as a whole stays the same for the confirmation and screen readers."""
    from gitcc.widgets.branch_css import BranchKind
    from gitcc.widgets.confirm_text import Ref
    from gitcc.widgets.pipeline_text import Strong, atoms, describe_parts, plain
    told = describe_parts(PUSH_NAS, "develop_local", Facts(commits=1, files=12, remote_exists=False))
    assert Ref("develop", BranchKind.LOCAL) in told.what and Ref("nas/develop", BranchKind.REMOTE) in told.what
    assert Strong("1 commit, 12 files") in told.what
    assert plain(told.where) == "develop is not the branch you are on; no file in your folder changes."
    assert not told.undoable and "cannot be undone" in told.undo
    assert told.text == describe(PUSH_NAS, "develop_local", Facts(commits=1, files=12, remote_exists=False))
    pack = describe_parts(PACK, "develop_local")
    assert Ref("develop_local", BranchKind.CURRENT) in pack.what and pack.undoable
    # A chip keeps the punctuation written against it; words wrap at spaces.
    dev = Ref("dev", BranchKind.CURRENT)
    assert atoms(["You are on ", dev, ": no file."]) == [("You",), ("are",), ("on",), (dev, ":"), ("no",),
                                                          ("file.",)]


def test_a_commit_after_a_pack_proposes_the_packs_message():
    """Full spec §9 M37: the Commit after a pack into the branch you are on has
    the pack's message as its default (it started empty); found only when no
    other Commit on that branch comes between them."""
    from gitcc.widgets.pipeline_run import pack_before
    commit = Block(Action.COMMIT, target="develop")
    assert pack_before((PACK, commit), 1) == PACK
    assert pack_before((PACK, commit, commit), 2) is None
    assert pack_before((PUSH_ORIGIN, commit), 1) is None


def test_a_run_counts_the_branches_from_where_it_started():
    """L4 (review 2026-12-22): the comic strip colored a done step's chips by the
    branch you are on now, not by the one you were on then. A run counts from its
    restore point's branch (an older run's: its first step's), a step done says
    its own (Noted.on), the steps still to run count from the branch you are on
    now (the steps done changed it); a draft counts from now."""
    from gitcc.git.pipelines import branch_at, started_on
    switch = Block(Action.SWITCH, target="develop")
    blocks = (Block(Action.COMMIT, target="develop_local"), switch, PACK, Block(Action.COMMIT, target="develop"))
    draft = Pipeline("flow", blocks)
    assert started_on(draft, "main") == "main"
    assert branch_at(draft, 2, "develop_local") == "develop"
    run = Pipeline("flow", blocks, Run(done=(Noted(on="develop_local"), Noted(on="develop_local")),
                                       start=Noted(on="develop_local")))
    assert started_on(run, "develop") == "develop_local"
    assert branch_at(run, 0, "develop") == "develop_local" and branch_at(run, 1, "develop") == "develop_local"
    assert branch_at(run, 2, "develop") == "develop" and branch_at(run, 3, "develop") == "develop"
    older = Pipeline("flow", blocks, Run(done=(Noted(on="develop_local"),)))
    assert started_on(older, "develop") == "develop_local"
