"""Running a pipeline's step (M37 S3; pure, no GTK, no git): what a dry run found,
the "Merge…" window's own rules applied to a merge block (merge_choice.options:
which ways are possible and why not, the git strategy, the pack's message), the
one confirmation before each step (owner, 2026-12-21: commits and pushes of a
pipeline show only the last popup), and when a step waiting for its conflicts
is done.

The window (win/pipelines.py) reads git and runs the step through Repo, with the
ids the dry run saw: Repo refuses when anything moved meanwhile (§3).
"""

from __future__ import annotations

from dataclasses import dataclass

from gitcc.git.merge import into_protected
from gitcc.git.models import (
    BranchComparison,
    DeletePlan,
    MergePreview,
    Operation,
    Outgoing,
    OverwritePlan,
    RepoState,
)
from gitcc.git.pipelines import (
    FROM_REMOTE,
    Action,
    Block,
    Noted,
    Pipeline,
    Undo,
    UndoKind,
    UndoOp,
    Way,
    never_undone,
    next_step,
)
from gitcc.git.push_plan import PushPlan
from gitcc.widgets import pipeline_text as words
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.merge_choice import Choice, MergeInput, Option, options, pack_message, packed
from gitcc.widgets.merge_steps import StepView
from gitcc.widgets.summaries import plural, relative_time, sync_sentence

_CHOICES = {
    Way.FORWARD: Choice.FORWARD,
    Way.PULL: Choice.FORWARD,  # from the remote branch, moving forward only
    Way.TIE: Choice.TIE,
    Way.BACK: Choice.TIE,  # the merge back is a merge commit (M34)
    Way.PACK: Choice.PACK,
    Way.OVERWRITE: Choice.OVERWRITE,
}


def way_choice(way: Way) -> Choice:
    return _CHOICES[way]


def merge_source(block: Block) -> str:
    """What is merged: a local branch, or for Pull and Overwrite "<remote>/<branch>"."""
    return f"{block.remote}/{block.remote_branch}" if block.way in FROM_REMOTE else block.source


@dataclass(frozen=True)
class DryRun:
    """What the dry run of a step found (the next one, or step 1 of a draft as a
    preview). `problem`: it cannot run, and why.
    `merge` / `option`: a merge's input and chosen way (the drawing, S3b; the git
    strategy). `message`: the default message of a commit the step makes."""
    facts: words.Facts = words.Facts()
    problem: str | None = None
    merge: MergeInput | None = None
    option: Option | None = None
    message: str = ""
    overwrite: OverwritePlan | None = None
    staged: int = 0  # Commit: files staged
    # Push (S3b): the plan and the outgoing commits it was made with (the list
    # shown is the list sent, §3), the fetch's age said, and whether it is older
    # than pipelines.fetch_max_minutes (Run… then asks to fetch again first).
    push: PushPlan | None = None
    outgoing: Outgoing | None = None
    fetched: str = ""
    stale: bool = False
    # Delete branch (S3b): Delete branch…'s own plan (its dialog is the step's
    # confirmation).
    delete: DeletePlan | None = None


def run_allowances(p: Pipeline | None) -> tuple[bool, bool]:
    """(waiting, commit_next) for the page's refusal (pipeline_text.blocked): the
    run waits on a step's conflicts; the run's next step is a Commit (after a pack
    into the branch you are on, its staged files are not unsaved work)."""
    if p is None or p.run is None:
        return False, False
    if p.run.waiting is not None:
        return True, False
    index = next_step(p)
    return False, index is not None and p.blocks[index].action is Action.COMMIT


def not_checked(reason: str) -> DryRun:
    """A dry run that could not be made (git refused a query): the step cannot run,
    with git's plain words. Not the dry-run badge's line (widgets/dry_run_line.py)."""
    return DryRun(problem=f"gitcc could not check this step: {reason}")


def merge_input(state: RepoState, block: Block, comparison: BranchComparison | None,
                preview: MergePreview | None, protected: list[str]) -> MergeInput:
    """The "Merge…" window's input for a merge block, as the Branches page builds
    it (BranchesPage.merge_input): into the branch you are on, or elsewhere (M32,
    `on`: your files stay)."""
    current = state.head.head or ""
    elsewhere = block.target != current
    blocked = None
    if state.operation is not Operation.NONE:
        blocked = f"A {state.operation.value} is in progress: finish or abort it first."
    return MergeInput(
        block.target, merge_source(block),
        BranchKind.REMOTE if block.way in FROM_REMOTE else BranchKind.LOCAL,
        comparison, preview,
        blocked=blocked,
        overwrite_refused=None if block.way is Way.OVERWRITE else "Not an overwrite.",
        compare_ref=state.compare_ref,
        protected=into_protected(block.target, protected),
        on=current if elsewhere else None,
        target_oid=(comparison.target_tip or None) if comparison is not None else None,
    )


def merge_dry_run(block: Block, m: MergeInput, back_title: str = "") -> DryRun:
    """The merge block's dry run from the window's own rules. Conflicts into the
    branch you are on: shown big, the step can still run (owner, 2026-12-21: "I
    resolve them on my own and come back"); into another branch they cannot be
    left half-done (merge_into), so the step cannot run as it is."""
    option = next(o for o in options(m) if o.choice is way_choice(block.way))
    preview, comparison = m.preview, m.comparison
    conflicts = tuple(preview.conflicts) if preview is not None else ()
    commits = None
    if comparison is not None:
        commits = len(packed(comparison)) if block.way is Way.PACK else len(comparison.source_commits)
    facts = words.Facts(commits=commits, files=len(preview.files) if preview is not None else None,
                        conflicts=conflicts)
    problem = None if option.possible else option.why_not
    if problem is None and conflicts and m.on is not None:
        problem = (f"Conflicts expected in {', '.join(conflicts)}: without switching to {block.target} they "
                   "cannot be resolved. Abandon the run and add a Switch to it before this step, or merge "
                   "by hand and come back.")
    if problem is None and preview is not None and preview.up_to_date:
        problem = f"{block.target} has every commit of {m.source} already: nothing to merge."
    message = ""
    if block.way is Way.PACK:
        message = pack_message(m)
    elif block.way is Way.BACK:
        message = words.back_message(back_title) if back_title else f"Merge {m.source} back into {block.target}"
    elif block.way is Way.TIE:
        message = f"Merge branch '{m.source}' into {block.target}"
    return DryRun(facts, problem, m, option, message)


def touched(block: Block) -> tuple[str, ...]:
    """The local branches whose ids are noted around the step, for Undo."""
    if block.action in (Action.MERGE, Action.COMMIT, Action.NEW_BRANCH, Action.DELETE_BRANCH):
        return (block.target,)
    return ()


def makes_commit(block: Block, current: str) -> bool:
    """The step writes a commit message: a commit, a tie or a merge back, a pack
    into another branch (it is the commit there; into the branch you are on it only
    stages, the Commit step after it has the message)."""
    if block.action is Action.COMMIT:
        return True
    if block.action is not Action.MERGE:
        return False
    return block.way in (Way.TIE, Way.BACK) or (block.way is Way.PACK and block.target != current)


@dataclass(frozen=True)
class StepConfirm:
    """The one confirmation before a step (the commit has the usual commit summary)."""
    heading: str
    body: str
    button: str
    warnings: tuple[str, ...] = ()
    lists: tuple[tuple[str, tuple[str, ...]], ...] = ()
    destructive: bool = False


def confirm(block: Block, dry: DryRun, number: int, total: int, current: str) -> StepConfirm:
    """Heading "Step 2 of 5: Pack develop_local into develop", the block's own
    description, what it cannot undo, and the warnings: conflicts, a protected
    destination, commits thrown away. Any warning: Cancel is the default."""
    heading = f"Step {number} of {total}: {words.title(block)}"
    body = words.describe(block, current, dry.facts)
    warnings: list[str] = []
    lists: list[tuple[str, tuple[str, ...]]] = []
    if dry.facts.conflicts:
        warnings.append(words.conflicts_text(dry.facts))
    if dry.merge is not None and dry.merge.protected:
        warnings.append(f"{block.target} is a protected branch.")
    destructive = False
    if block.action is Action.MERGE and block.way is Way.OVERWRITE and dry.overwrite is not None:
        lost = tuple(f"{c.short} {c.summary}" for c in dry.overwrite.lost_commits)
        if lost:
            destructive = True
            lists.append((f"Commits only on {block.target}, no longer on it", lost))
        if dry.overwrite.dirty:
            # Edited after the page checked the folder: lost for good, so listed (§3).
            destructive = True
            lists.append(("Uncommitted changes lost", tuple(dry.overwrite.dirty)))
        if dry.overwrite.replaced:
            destructive = True
            lists.append((f"Untracked or ignored files replaced by {merge_source(block)}'s version",
                          tuple(dry.overwrite.replaced)))
    button = {Action.SWITCH: "Switch", Action.NEW_BRANCH: "Create", Action.COMMIT: "Commit"}.get(block.action, "Run")
    if block.action is Action.MERGE:
        button = "Overwrite" if block.way is Way.OVERWRITE else "Merge"
    return StepConfirm(heading, body, button, tuple(warnings), tuple(lists), destructive)


def _short(oid: str | None) -> str:
    return (oid or "")[:7]


def undo_line(op: UndoOp) -> str:
    """What one undo operation changes back, in plain words."""
    b = op.branch
    if op.kind is UndoKind.UPDATE_REF:
        return (f"{b} goes back to {_short(op.old)}, where it was before this step; only if it is still at "
                f"{_short(op.new)}: a commit made on it since is never thrown away. Your folder does not change.")
    if op.kind is UndoKind.RESET_KEEP:
        return (f"{b}, the branch you are on, goes back to {_short(op.old)}, and your files with it; only if "
                f"it is still at {_short(op.new)}. Uncommitted changes are kept (git refuses rather than "
                "overwrite one).")
    if op.kind is UndoKind.RESET_MERGE:
        return (f"The changes the pack staged on {b} are taken out again: your folder goes back to {b}'s "
                "last commit (git refuses rather than touch any other change).")
    if op.kind is UndoKind.SOFT_RESET:
        return (f"The commit {_short(op.new)} on {b} is taken back, as Undo last commit: its changes are "
                "staged again and its message goes back into the step.")
    if op.kind is UndoKind.SWITCH:
        return f"Your folder switches back to {b}."
    if op.kind is UndoKind.DELETE:
        return f"The new branch {b} is deleted, only if it is still where it was created ({_short(op.new)})."
    return f"{b} is created again at {_short(op.old)} (its upstream setting does not come back)."


def undo_confirm(block: Block, undo: Undo, number: int) -> StepConfirm:
    """"Undo step 3: Pack develop_local into develop?", what changes back, what
    stays (the remote half of a deletion). Cancel is the default: it moves
    branches back."""
    lists = (("What changes back", tuple(undo_line(op) for op in undo.ops)),)
    body = "The step becomes the next one again; the steps before it stay done."
    warnings = (undo.note,) if undo.note else ()
    return StepConfirm(f"Undo step {number}: {words.title(block)}?", body, "Undo", warnings, lists)


def restore_confirm(p: Pipeline, undo: Undo, leaving: dict[str, tuple[str, ...]]) -> StepConfirm:
    """"Back to before the run of "release"?": every operation in words, then for
    each branch moved back the commits that leave it (every one, §4.16); what
    was pushed stays on the remote (a warning). Destructive: commits leave
    branches (still in git's reflog for a while)."""
    done = len(p.run.done) if p.run is not None else 0
    lists: list[tuple[str, tuple[str, ...]]] = [("What changes back", tuple(undo_line(op) for op in undo.ops))]
    lists += [(f"Commits that leave {branch}", commits) for branch, commits in leaving.items() if commits]
    body = (f"Every branch \"{p.name}\" names goes back to where it was when the run started "
            f"({plural(done, 'step')} done are taken back). The pipeline becomes a draft again.")
    return StepConfirm(f"Back to before the run of \"{p.name}\"?", body, "Put back",
                       (undo.note,) if undo.note else (), tuple(lists), destructive=True)


def undo_done_text(block: Block, number: int) -> str:
    return f"Step {number} undone: {words.title(block)}. It is the next step again."


def step_view(name: str, block: Block, index: int, total: int) -> StepView:
    """For a step whose confirmation is another flow's own dialog (Delete branch…):
    "Step n of m: …" as heading, how far the pipeline is, Cancel keeps it as it is."""
    done = f"\"{name}\": {plural(index, 'step')} of {total} done." if index else f"\"{name}\": the first step."
    return StepView(f"Step {index + 1} of {total}: {words.title(block)}", done, never_undone(block),
                    "Cancel", "")


def staged_count(state: RepoState) -> int:
    return sum(1 for c in state.status.changes if c.has_staged)


def pack_before(blocks: tuple[Block, ...], index: int) -> Block | None:
    """The pack whose staged work the Commit at `index` commits: the last pack into
    the same branch before it, with no Commit on that branch in between."""
    target = blocks[index].target
    for block in reversed(blocks[:index]):
        if block.target != target:
            continue
        if block.action is Action.COMMIT:
            return None
        if block.action is Action.MERGE and block.way is Way.PACK:
            return block
    return None


def commit_dry_run(state: RepoState, message: str) -> DryRun:
    staged = staged_count(state)
    problem = None if staged else ("Nothing is staged to commit. The step before (a pack into the branch you "
                                   "are on) stages it; if it was committed already, abandon the run.")
    return DryRun(words.Facts(files=staged), problem, message=message, staged=staged)


def fetch_age(last_fetch: float | None, now: float, max_minutes: int) -> tuple[str, bool]:
    """("fetched 3 min ago", stale): a push's dry run compares with the
    remote-tracking branch here (no `git push --dry-run`: it would contact the
    remote), so it says how old that is; older than `max_minutes`
    (pipelines.fetch_max_minutes) Run… asks to fetch again first."""
    if last_fetch is None:
        return "never fetched", True
    return f"fetched {relative_time(last_fetch, now)}", now - last_fetch > max_minutes * 60


def push_dry_run(block: Block, plan: PushPlan, out: Outgoing, fetched: str = "", stale: bool = False) -> DryRun:
    """A Push step's dry run, from the plan (push_plan.plan_branch_push) and the
    outgoing commits listed for exactly that push (Repo.outgoing; the list shown is
    the list sent, §3). It cannot run when blocked, when the remote branch has
    commits the local one lacks (git would refuse: pull first), or when there is
    nothing to push to an existing remote branch."""
    target = f"{block.remote}/{block.remote_branch}"
    files = len(out.changes.files) if out.changes is not None else 0
    facts = words.Facts(commits=len(out.commits), files=files, remote_exists=plan.exists, upstream=plan.tracked)
    problem = plan.blocked
    if problem is None and plan.behind:
        problem = (f"{target} has {plural(plan.behind, 'commit')} that {block.source} does not have (as of the "
                   f"last fetch, {fetched or 'never fetched'}): Git would refuse the push. Abandon the run and "
                   f"add a Pull step before this one, or pull by hand and come back.")
    if problem is None and not out.commits and plan.exists:
        problem = f"{target} has every commit of {block.source} already: nothing to push."
    return DryRun(facts, problem, push=plan, outgoing=out, fetched=fetched, stale=stale)


def delete_dry_run(block: Block, plan: DeletePlan, fetched: str) -> DryRun:
    """A Delete branch step's dry run, from Delete branch…'s own plan
    (Repo.delete_plan, which refuses the current and protected branches). With its
    remote branch: only when Delete branch… would offer it (the upstream in sync,
    not protected, not the remote's default, network allowed; §3)."""
    facts = words.Facts(commits=len(plan.unique))
    problem = None
    if block.with_remote:
        if plan.upstream is None or plan.upstream_oid is None or plan.remote is None:
            problem = (f"{block.target} has no upstream on a remote (any more): only the local branch can be "
                       "deleted. Abandon the run and untick \"and its remote branch\", or delete by hand.")
        elif not plan.in_sync:
            problem = (sync_sentence(block.target, plan.upstream, plan.upstream_ahead, plan.upstream_behind, fetched)
                       + " Both are deleted only when in sync: push or pull first, then come back.")
        elif plan.remote_refused is not None:
            problem = f"{plan.upstream} cannot be deleted: {plan.remote_refused}"
    return DryRun(facts, problem, delete=plan, fetched=fetched)


def waiting_outcome(block: Block, noted: Noted, now: str | None, in_progress: bool, staged: int,
                    parents: tuple[str, ...] = ()) -> str:
    """A step waiting for its conflicts (owner: resolved outside gitcc), with
    `parents` the parents of the branch's commit `now`:
    - "waiting" while anything is in progress;
    - "done" once the branch's new commit has what was merged (the source's tip
      the dry run saw, `noted.source_tip`) as a parent: the merge committed; for a
      pack into the branch you are on (no merge state: it only stages; its Commit
      is the next step) once its changes are staged without conflicts;
    - "aborted" when nothing changed;
    - "moved" when the branch moved otherwise (owner, 2026-12-22: aborted, then
      something else committed by hand; a pack committed by hand cannot be told
      from any other commit): not done, the step is the next one again."""
    if in_progress:
        return "waiting"
    before = noted.id_before(block.target)
    if now is None:
        return "moved"
    if now == before:
        return "done" if block.way is Way.PACK and staged else "aborted"
    if block.way is not Way.PACK and noted.source_tip and noted.source_tip in parents:
        return "done"
    return "moved"


def waiting_text(block: Block, number: int, outcome: str) -> str:
    """The toast when a waiting step is no longer waiting (not "done": done_text)."""
    if outcome == "aborted":
        return f"Step {number} was aborted: it is the next step again."
    return (f"Step {number} was not completed: {block.target} changed in another way (its newest commit "
            f"is not the merge of {merge_source(block)}). It is the next step again: check it, then run it "
            "or abandon the run.")


def stopped_text(block: Block) -> str:
    """The toast when a step's merge stopped on conflicts: what to do outside gitcc.
    A pack only stages (its Commit is the next step): stage, do not commit."""
    if block.way is Way.PACK:
        return ("The pack stopped with conflicts: resolve them outside gitcc and stage the files (do not "
                "commit: the next step does), then come back.")
    return "The merge stopped with conflicts: resolve them outside gitcc, commit, then come back."


def done_text(block: Block, number: int, total: int) -> str:
    """The toast after a step."""
    rest = total - number
    after = f"; {plural(rest, 'step')} left" if rest else "; the pipeline is finished"
    note = " (it cannot be undone)" if never_undone(block) else ""
    return f"Step {number} done: {words.title(block)}{note}{after}."
