"""Pipelines (M37, full spec §9 "M37 Pipelines", approved 2026-12-21): a saved
sequence of single actions, run one step at a time, in order. Pure: no git, no
GTK; the page (widgets/pipelines_page.py) and the running (S3) use it.

A pipeline is **Draft** (no run: edited freely, nothing runs), **Started** (a run
with steps still to do: the blocks are locked) or **Finished** (every step done:
editable again, which forgets the run). A started run is changed only by running
its next step, undoing its last one, or abandoning it (owner, 2026-12-21: "no
changing idea after step 1 of 5").

The places of the overview are the local branches the blocks name, each followed
by its remote branches (owner: the remote is a variable of the block; two remotes
are two blocks). Words live in widgets/pipeline_text.py.
"""

from __future__ import annotations

import enum
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import RepoState


class Action(enum.Enum):
    MERGE = "merge"
    SWITCH = "switch"
    COMMIT = "commit"
    PUSH = "push"
    NEW_BRANCH = "new-branch"
    DELETE_BRANCH = "delete-branch"


class Way(enum.Enum):
    """The merge's forms: the "Merge…" window's four (owner: keep their names),
    plus the merge back after a pack (M34) and Pull."""
    FORWARD = "forward"  # git merge --ff-only
    TIE = "tie"  # git merge --no-ff
    PACK = "pack"  # squash
    OVERWRITE = "overwrite"  # reset to the remote branch (current branch only)
    BACK = "back"  # merge <to> back into <from> after a pack, a merge commit
    PULL = "pull"  # <remote>/<branch> into a local branch, fast-forward only


# Ways that take a remote branch (remote + remote_branch) instead of a local source.
FROM_REMOTE = frozenset({Way.PULL, Way.OVERWRITE})


@dataclass(frozen=True)
class Block:
    """One atomic action. Fields by action:
    - MERGE: `way`; `source` (local) → `target` (local), or `remote`/`remote_branch`
      → `target` for PULL and OVERWRITE;
    - SWITCH, COMMIT: `target` (COMMIT: the branch it commits on, the current one);
    - PUSH: `source` (local) → `remote`/`remote_branch`;
    - NEW_BRANCH: `target` (new name) from `source`, `switch` to it or not;
    - DELETE_BRANCH: `target`, `with_remote` (its upstream too, §3 rules).
    `message`: the commit message the user wrote for a step that makes a commit
    (owner, 2026-12-22: saved with the pipeline); "" = gitcc's default, made by
    the step's dry run. Changed with set_message, also while a run is started.
    """
    action: Action
    way: Way | None = None
    source: str = ""
    target: str = ""
    remote: str = ""
    remote_branch: str = ""
    switch: bool = False
    with_remote: bool = False
    message: str = ""


@dataclass(frozen=True)
class Context:
    """The repository as the page last read it (opening checks, suggestions)."""
    current: str
    locals: frozenset[str] = frozenset()
    remotes: frozenset[str] = frozenset()
    remote_branches: frozenset[tuple[str, str]] = frozenset()  # (remote, branch)
    upstreams: Mapping[str, tuple[str, str]] = field(default_factory=dict)  # local → (remote, branch)


def split_remote_ref(short: str, remotes: Sequence[str]) -> tuple[str, str] | None:
    """"origin/develop" → ("origin", "develop"), by the longest remote name that
    prefixes it (a remote may be called "team/nas"); None when none does."""
    for remote in sorted(remotes, key=len, reverse=True):
        if short.startswith(remote + "/") and len(short) > len(remote) + 1:
            return remote, short[len(remote) + 1:]
    return None


def context_of(state: RepoState) -> Context:
    """The Context of the repository as the last refresh read it."""
    remotes = tuple(r.name for r in state.remotes)
    upstreams = {}
    for branch in state.local_branches:
        split = split_remote_ref(branch.upstream, remotes) if branch.upstream else None
        if split:
            upstreams[branch.name] = split
    return Context(
        current=state.head.head or "",
        locals=frozenset(b.name for b in state.local_branches),
        remotes=frozenset(remotes),
        remote_branches=frozenset((b.remote, b.branch) for b in state.remote_branches),
        upstreams=upstreams,
    )


# Status kinds that are not work waiting in the folder (read only while the
# Workspace's filters ask for them).
_NOT_WORK = frozenset({"ignored", "unchanged", "history"})


def unsaved_work(state: RepoState, staged_ok: bool = False) -> int:
    """Files changed, staged or new (untracked) in the folder: owner, 2026-12-21,
    "new files count too, absolutely: you don't know how many I lost". Ignored
    files do not count. `staged_ok`: the next step is a Commit (after a pack into
    the branch you are on, which stages): files only staged are what it commits."""
    def counts(change) -> bool:
        if change.kind in _NOT_WORK:
            return False
        return not (staged_ok and change.has_staged and not change.has_unstaged)
    hidden = 0 if staged_ok else len(state.staged_hidden)
    return sum(1 for change in state.status.changes if counts(change)) + hidden


# -- checks ------------------------------------------------------------------------

def _name_problem(name: str, what: str) -> str | None:
    """Only what can be said without git (the running checks with check-ref-format)."""
    if not name:
        return f"Choose {what}."
    if name.startswith("-") or any(c.isspace() or ord(c) < 32 or c == "\x7f" for c in name):
        return f"\"{name}\" is not a valid name for {what}."
    return None


def block_problem(block: Block) -> str | None:
    """What makes the block incomplete on its own, or None."""
    a = block.action
    if a is Action.MERGE:
        if block.way is None:
            return "Choose how to merge."
        if block.way in FROM_REMOTE:
            return (_name_problem(block.remote, "a remote")
                    or _name_problem(block.remote_branch, "the remote branch")
                    or _name_problem(block.target, "the branch that receives"))
        problem = (_name_problem(block.source, "the branch to merge")
                   or _name_problem(block.target, "the branch that receives"))
        if problem is None and block.source == block.target:
            return f"{block.source} cannot be merged into itself."
        return problem
    if a is Action.SWITCH:
        return _name_problem(block.target, "the branch to switch to")
    if a is Action.COMMIT:
        return _name_problem(block.target, "the branch to commit on")
    if a is Action.PUSH:
        return (_name_problem(block.source, "the branch to push")
                or _name_problem(block.remote, "a remote")
                or _name_problem(block.remote_branch, "the remote branch"))
    if a is Action.NEW_BRANCH:
        problem = (_name_problem(block.target, "the new branch's name")
                   or _name_problem(block.source, "where the new branch starts"))
        if problem is None and block.source == block.target:
            return f"{block.target} already exists: it is where the new branch would start."
        return problem
    return _name_problem(block.target, "the branch to delete")


def _locals_named(block: Block) -> tuple[str, ...]:
    """Local branches the block needs to exist when it runs."""
    a = block.action
    if a is Action.MERGE:
        return (block.target,) if block.way in FROM_REMOTE else (block.source, block.target)
    if a in (Action.SWITCH, Action.COMMIT, Action.DELETE_BRANCH):
        return (block.target,)
    return (block.source,)  # PUSH, NEW_BRANCH


def check(blocks: Sequence[Block], ctx: Context) -> tuple[str | None, ...]:
    """Every block's problem, from the start of the pipeline, as far as it can be
    told before running (owner: "at opening, prevent everything that can be
    prevented"): names, branches and remotes that exist (or are created or deleted
    by an earlier step), the branch you will be on at that step (switches followed)
    for Commit, Overwrite and Delete. The running checks the rest again."""
    existing = set(ctx.locals)
    deleted: dict[str, int] = {}
    current = ctx.current
    result: list[str | None] = []
    for n, block in enumerate(blocks, 1):
        problem = block_problem(block)
        if problem is None:
            for name in _locals_named(block):
                if name in deleted:
                    problem = f"{name} is deleted in step {deleted[name]}."
                elif name not in existing:
                    problem = f"There is no local branch {name}."
                if problem:
                    break
        if problem is None and block.remote and block.remote not in ctx.remotes:
            problem = f"There is no remote {block.remote}."
        if problem is None and block.action is Action.MERGE and block.way in FROM_REMOTE \
                and (block.remote, block.remote_branch) not in ctx.remote_branches:
            problem = f"{block.remote}/{block.remote_branch} is not there (as of the last fetch)."
        a = block.action
        if problem is None and a is Action.COMMIT and block.target != current:
            problem = (f"A commit is made on the branch you are on: at this step that is {current}. "
                       f"Add a Switch to {block.target} before it.")
        if problem is None and a is Action.MERGE and block.way is Way.OVERWRITE and block.target != current:
            problem = (f"Only the branch you are on can be overwritten: at this step that is {current}. "
                       f"Add a Switch to {block.target} before it.")
        if problem is None and a is Action.DELETE_BRANCH and block.target == current:
            problem = f"{block.target} is the branch you are on at this step: switch to another one before."
        if problem is None and a is Action.NEW_BRANCH and block.target in existing:
            problem = f"{block.target} exists already."
        result.append(problem)
        # What the step changes for the steps after it (even when it has a problem:
        # each later block is judged as if the earlier ones ran).
        if a is Action.NEW_BRANCH and block.target:
            existing.add(block.target)
            deleted.pop(block.target, None)
            if block.switch:
                current = block.target
        elif a is Action.SWITCH and block.target:
            current = block.target
        elif a is Action.DELETE_BRANCH and block.target:
            existing.discard(block.target)
            deleted[block.target] = n
    return tuple(result)


def locals_at(blocks: Sequence[Block], index: int, ctx: Context) -> tuple[str, ...]:
    """The local branches a block at `index` can name: those of the repository
    plus the ones earlier steps create, without the ones they delete; sorted."""
    names = set(ctx.locals)
    for block in blocks[:index]:
        if block.action is Action.NEW_BRANCH and block.target:
            names.add(block.target)
        elif block.action is Action.DELETE_BRANCH:
            names.discard(block.target)
    return tuple(sorted(names))


def remote_branch_choices(ctx: Context, remote: str, local: str = "") -> tuple[str, ...]:
    """The branches of `remote` (as of the last fetch), with `local`'s own name
    first when the remote does not have it yet (a push creates it)."""
    names = sorted(b for r, b in ctx.remote_branches if r == remote)
    if local and local not in names:
        names.insert(0, local)
    return tuple(names)


def with_action(action: Action, ctx: Context, current: str) -> Block:
    """A new block of `action`, its names filled where the choice is obvious: a
    commit on the branch you are on, a push of it where it goes by default, a new
    branch from it. The rest is chosen in the block."""
    if action is Action.COMMIT:
        return Block(action, target=current)
    if action is Action.PUSH:
        remote, branch = default_push(current, ctx) or ("", "")
        return Block(action, source=current, remote=remote, remote_branch=branch)
    if action is Action.NEW_BRANCH:
        return Block(action, source=current)
    return Block(action)


def with_way(block: Block, way: Way, ctx: Context, current: str) -> Block:
    """The merge block with another way: names kept where they still make sense;
    Pull and Overwrite take the receiving branch's upstream (Overwrite: the
    branch you are on)."""
    if way not in FROM_REMOTE:
        return replace(block, way=way, remote="", remote_branch="")
    target = current if way is Way.OVERWRITE else (block.target or current)
    remote, branch = ctx.upstreams.get(target, (block.remote, block.remote_branch or target))
    return replace(block, way=way, source="", target=target, remote=remote, remote_branch=branch)


def current_at(blocks: Sequence[Block], index: int, current: str) -> str:
    """The branch you are on when step `index` (0-based) runs, if the steps before
    it ran as planned."""
    for block in blocks[:index]:
        if block.action is Action.SWITCH or (block.action is Action.NEW_BRANCH and block.switch):
            current = block.target
    return current


def started_on(p: Pipeline, current: str) -> str:
    """The branch you were on when the run started (its restore point's; for a run
    of an older gitcc, its first step's), else `current`: where the steps' branches
    are counted from (L4, review 2026-12-22: the comic strip colored a done step's
    chips by the branch you are on now, not by the one you were on then)."""
    run = p.run
    if run is not None and run.start is not None and run.start.on:
        return run.start.on
    if run is not None and run.done and run.done[0].on:
        return run.done[0].on
    return current


def branch_at(p: Pipeline, index: int, current: str) -> str:
    """The branch you are on at step `index`: a step done says it (Noted.on); from
    the next step on the steps still to run are counted from `current` (the real
    one: the steps done changed the repository); a draft from `current`."""
    done = p.run.done if p.run is not None else ()
    if index < len(done) and done[index].on:
        return done[index].on
    if p.run is None:
        return current_at(p.blocks, index, current)
    return current_at(p.blocks[len(done):], index - len(done), current)


# -- what the steps do to the branches: service steps, suggestions ------------------

def _changes(block: Block, current: str) -> str | None:
    """The local branch that gets new commits from the step, or None (a pack into
    the current branch only stages: its Commit gives the branch the work)."""
    if block.action is Action.COMMIT:
        return block.target
    if block.action is Action.MERGE and block.way is not Way.OVERWRITE:
        if block.way is Way.PACK and block.target == current:
            return None
        return block.target
    return None


def _changed_before(blocks: Sequence[Block], index: int, current: str) -> set[str]:
    changed = set()
    for i, block in enumerate(blocks[:index]):
        branch = _changes(block, current_at(blocks, i, current))
        if branch:
            changed.add(branch)
    return changed


def is_service(blocks: Sequence[Block], index: int, current: str = "") -> bool:
    """A "service" step (owner, 2026-12-21): one that realigns branches after the
    pipeline's own work, not new work of the user's: the commit of a pack, the
    merge back, the push of a branch an earlier step changed."""
    block = blocks[index]
    if block.action is Action.MERGE:
        return block.way is Way.BACK
    if block.action is Action.COMMIT:
        return any(b.action is Action.MERGE and b.way is Way.PACK and b.target == block.target
                   for b in blocks[:index])
    if block.action is Action.PUSH:
        return block.source in _changed_before(blocks, index, current)
    return False


def default_push(branch: str, ctx: Context) -> tuple[str, str] | None:
    """Where a push of `branch` goes by default: its upstream, else the only remote
    with a branch of the same name, else the only remote (the branch not there
    yet); None when it cannot be told."""
    if branch in ctx.upstreams:
        return ctx.upstreams[branch]
    having = sorted(r for r, b in ctx.remote_branches if b == branch)
    if len(having) == 1:
        return having[0], branch
    if not having and len(ctx.remotes) == 1:
        return next(iter(ctx.remotes)), branch
    return None


def _push_targets(branch: str, ctx: Context) -> list[tuple[str, str]]:
    """Every remote a changed branch could be pushed to: its upstream first, then
    each other remote that has a branch of the same name (agent's suggestion,
    accepted 2026-12-21)."""
    targets = []
    if branch in ctx.upstreams:
        targets.append(ctx.upstreams[branch])
    for remote, name in sorted(ctx.remote_branches):
        if name == branch and remote not in (r for r, _ in targets):
            targets.append((remote, name))
    if not targets:
        default = default_push(branch, ctx)
        if default:
            targets.append(default)
    return targets


def suggestions(blocks: Sequence[Block], ctx: Context) -> tuple[Block, ...]:
    """Blocks suggested after the last one (owner: a help; any block can always be
    added): the Commit of a pack into the current branch (first and alone: nothing
    else makes sense before it); else the push of every branch the pipeline changed
    to each of its remotes not pushed since; then the merge back after a pack of a
    local branch."""
    pending: str | None = None
    changed: dict[str, int] = {}  # branch → step index of its last change
    pushed: dict[tuple[str, str], int] = {}  # (branch, remote) → step index
    packs: list[tuple[str, str, int]] = []  # (source, target, index)
    backs: list[tuple[str, str, int]] = []
    for i, block in enumerate(blocks):
        cur = current_at(blocks, i, ctx.current)
        if block.action is Action.MERGE and block.way is Way.PACK:
            packs.append((block.source, block.target, i))
            if block.target == cur:
                pending = block.target
        elif block.action is Action.COMMIT and block.target == pending:
            pending = None
        if block.action is Action.MERGE and block.way is Way.BACK:
            backs.append((block.source, block.target, i))
        if block.action is Action.PUSH:
            pushed[(block.source, block.remote)] = i
        branch = _changes(block, cur)
        if branch:
            changed[branch] = i
        if block.action is Action.DELETE_BRANCH:
            changed.pop(block.target, None)
    if pending:
        return (Block(Action.COMMIT, target=pending),)
    result: list[Block] = []
    for branch, at in changed.items():
        for remote, remote_branch in _push_targets(branch, ctx):
            if pushed.get((branch, remote), -1) < at:
                result.append(Block(Action.PUSH, source=branch, remote=remote, remote_branch=remote_branch))
    deleted = {b.target for b in blocks if b.action is Action.DELETE_BRANCH}
    for source, target, at in packs:
        if source in deleted or any(s == target and t == source and i > at for s, t, i in backs):
            continue
        result.append(Block(Action.MERGE, Way.BACK, source=target, target=source))
    return tuple(result)


# -- places of the overview ---------------------------------------------------------

@dataclass(frozen=True)
class Place:
    """A row of the overview: a local branch (`remote` empty) or a remote branch,
    attached to the local branch `local` it belongs to."""
    local: str
    remote: str = ""
    branch: str = ""  # the remote branch's name (remote places only)

    @property
    def is_remote(self) -> bool:
        return bool(self.remote)


def _remote_place(block: Block) -> Place | None:
    if block.action is Action.PUSH:
        return Place(block.source, block.remote, block.remote_branch)
    if block.action is Action.MERGE and block.way in FROM_REMOTE:
        return Place(block.target, block.remote, block.remote_branch)
    return None


def places(blocks: Sequence[Block]) -> tuple[Place, ...]:
    """The overview's rows: every local branch the blocks name, in the order they
    are first named (a merge names its source first), each followed by its remote
    branches in the same order."""
    order: list[str] = []
    remotes: dict[str, list[Place]] = {}
    for block in blocks:
        names = [block.source, block.target] if block.action in (Action.MERGE, Action.NEW_BRANCH) \
            else [block.source or block.target]
        for name in names:
            if name and name not in order:
                order.append(name)
        place = _remote_place(block)
        if place and place.local:
            if place.local not in order:
                order.append(place.local)
            if place not in remotes.setdefault(place.local, []):
                remotes[place.local].append(place)
    rows: list[Place] = []
    for name in order:
        rows.append(Place(name))
        rows.extend(remotes.get(name, ()))
    return tuple(rows)


def arrow(block: Block) -> tuple[Place | None, Place | None]:
    """(the place that gives, the place that receives) of the block's column; a
    commit, a switch or a deletion has only one of them."""
    a = block.action
    if a is Action.PUSH:
        return Place(block.source), _remote_place(block)
    if a is Action.MERGE:
        if block.way in FROM_REMOTE:
            return _remote_place(block), Place(block.target)
        return Place(block.source), Place(block.target)
    if a is Action.NEW_BRANCH:
        return Place(block.source), Place(block.target)
    if a is Action.DELETE_BRANCH:
        return Place(block.target), None
    return None, Place(block.target)  # COMMIT, SWITCH


# -- states and the run -------------------------------------------------------------

class State(enum.Enum):
    DRAFT = "draft"
    STARTED = "started"
    FINISHED = "finished"


@dataclass(frozen=True)
class Noted:
    """What gitcc noted around one step, for Undo: each touched local branch's id
    before and after the step (None: it did not exist), the branch you were on.
    `source_tip`: for a merge, the id of what was merged as the dry run saw it; a
    step waiting on its conflicts is done only by a commit having it as a parent
    (owner, 2026-12-22: not by any commit made after an abort)."""
    before: tuple[tuple[str, str | None], ...] = ()
    after: tuple[tuple[str, str | None], ...] = ()
    on: str = ""
    source_tip: str = ""

    def id_before(self, branch: str) -> str | None:
        return dict(self.before).get(branch)

    def id_after(self, branch: str) -> str | None:
        return dict(self.after).get(branch)


@dataclass(frozen=True)
class Run:
    """A started run: the steps done, in order. `waiting` is set while a merge of
    the next step stopped on conflicts (the owner resolves them outside gitcc,
    commits, comes back): what was noted before it. `start`: the restore point
    (owner, 2026-12-22), where every local branch the pipeline names was at
    Start… (`before`; None: not there yet) and the branch you were on (`on`);
    None for a run started by an older gitcc."""
    done: tuple[Noted, ...] = ()
    waiting: Noted | None = None
    start: Noted | None = None


@dataclass(frozen=True)
class Pipeline:
    name: str
    blocks: tuple[Block, ...] = ()
    run: Run | None = None


class PipelineLocked(ValueError):
    """The pipeline is started: its blocks cannot change."""


def state(p: Pipeline) -> State:
    if p.run is None:
        return State.DRAFT
    return State.FINISHED if len(p.run.done) >= len(p.blocks) else State.STARTED


def edit(p: Pipeline, blocks: Sequence[Block]) -> Pipeline:
    """New blocks for a draft or finished pipeline (a finished run is forgotten:
    the next time starts from step 1). Refused while started (owner, 2026-12-21)."""
    if state(p) is State.STARTED:
        raise PipelineLocked(f"\"{p.name}\" is running: abandon the run to change it.")
    return replace(p, blocks=tuple(blocks), run=None)


def set_message(p: Pipeline, index: int, text: str) -> Pipeline:
    """The message of step `index`, in any state (owner, 2026-12-22: written in a
    draft too): a message is not part of what the run locks."""
    if not 0 <= index < len(p.blocks):
        return p
    blocks = list(p.blocks)
    blocks[index] = replace(blocks[index], message=text)
    return replace(p, blocks=tuple(blocks))


def without_messages(p: Pipeline) -> Pipeline:
    """The pipeline as the page draws it: typing a message must not redraw the
    blocks (the box being typed in would be destroyed)."""
    return replace(p, blocks=tuple(replace(b, message="") for b in p.blocks))


def preview_step(p: Pipeline) -> int | None:
    """The step whose dry run means something on the repository as it is now: the
    next one of a started run; step 1 of a draft or a finished pipeline (owner,
    2026-12-22: its drawing and message seen before Start…). Later steps depend
    on the ones before them."""
    if state(p) is State.STARTED:
        return next_step(p)
    return 0 if p.blocks else None


def start_problem(p: Pipeline, ctx: Context) -> str | None:
    """Why the pipeline cannot start, or None."""
    if state(p) is State.STARTED:
        return f"\"{p.name}\" is running already."
    if not p.blocks:
        return "Add a step first."
    for n, problem in enumerate(check(p.blocks, ctx), 1):
        if problem:
            return f"Step {n}: {problem}"
    return None


def start(p: Pipeline, at: Noted | None = None) -> Pipeline:
    """Lock the pipeline: steps from 1 (start_problem said None, the fetch ran).
    `at`: the restore point, the branches' ids as Start… read them."""
    if state(p) is State.STARTED:
        raise PipelineLocked(f"\"{p.name}\" is running already.")
    if not p.blocks:
        raise ValueError("Add a step first.")
    return replace(p, run=Run(start=at))


def named_locals(blocks: Sequence[Block]) -> tuple[str, ...]:
    """Every local branch the blocks name (sources, targets, new branches), in
    order, each once: the restore point notes where each one is at Start…."""
    names: list[str] = []
    for block in blocks:
        for name in (block.source, block.target):
            if name and name not in names:
                names.append(name)
    return tuple(names)


def next_step(p: Pipeline) -> int | None:
    """The index of the step to run next (always the first not done), or None."""
    if state(p) is not State.STARTED:
        return None
    return len(p.run.done)


def step_done(p: Pipeline, noted: Noted) -> Pipeline:
    """The next step done. Its message is used once: the step goes back to
    gitcc's default, so a later run never commits an old pack's list of work
    (an undone Commit gets its message back, step_undone)."""
    index = next_step(p)
    if index is None:
        raise ValueError(f"\"{p.name}\" has no step to run.")
    p = set_message(p, index, "")
    return replace(p, run=Run(p.run.done + (noted,), start=p.run.start))


def step_waiting(p: Pipeline, noted: Noted) -> Pipeline:
    """The next step's merge stopped on conflicts: the run waits on it."""
    if next_step(p) is None:
        raise ValueError(f"\"{p.name}\" has no step to run.")
    return replace(p, run=Run(p.run.done, noted, p.run.start))


def stop_waiting(p: Pipeline) -> Pipeline:
    """The waiting merge was aborted (git's own abort): the step is the next one
    again, not done."""
    if p.run is None or p.run.waiting is None:
        return p
    return replace(p, run=Run(p.run.done, start=p.run.start))


def abandon(p: Pipeline) -> Pipeline:
    """Back to a draft: the steps done stay done in the repository, nothing is undone."""
    return replace(p, run=None)


# -- undo ---------------------------------------------------------------------------

class UndoKind(enum.Enum):
    UPDATE_REF = "update-ref"  # git update-ref refs/heads/<b> <old> <new>: refused if it moved
    RESET_KEEP = "reset-keep"  # the current branch back to <old>, files kept if changed meanwhile
    RESET_MERGE = "reset-merge"  # the staged pack put back (never --hard, §4.15)
    SOFT_RESET = "soft-reset"  # as Undo last commit: the commit's changes staged again
    SWITCH = "switch"  # back to the branch you were on
    DELETE = "delete"  # the branch created by the step, if it has no commits of its own
    RECREATE = "recreate"  # the deleted local branch, at its id


@dataclass(frozen=True)
class UndoOp:
    kind: UndoKind
    branch: str = ""
    old: str | None = None
    new: str | None = None


@dataclass(frozen=True)
class Undo:
    """How the last step is undone: the operations in order, and what stays
    (`note`: the remote half of a deletion), or why it cannot be (`refused`)."""
    ops: tuple[UndoOp, ...] = ()
    note: str = ""
    refused: str = ""


def never_undone(block: Block) -> str:
    """Why the step can never be undone, said in its block before it runs; "" when
    it can."""
    if block.action is Action.PUSH:
        return "A push cannot be undone: it would need a force push, which gitcc never does."
    if block.action is Action.DELETE_BRANCH and block.with_remote:
        return ("The remote branch cannot be brought back (that would be a push); "
                "undo creates the local branch again only.")
    return ""


def undo_plan(block: Block, noted: Noted) -> Undo:
    """The undo of a step done with `noted`. Every id is the one noted, never read
    again here: the running checks each branch is still where the step left it."""
    a = block.action
    if a is Action.PUSH:
        return Undo(refused=never_undone(block))
    if a is Action.MERGE:
        old, new = noted.id_before(block.target), noted.id_after(block.target)
        if block.way is Way.PACK and block.target == noted.on:
            # Only staged: the branch did not move; `git reset --merge <old>` takes
            # the staged changes out (never --hard, §4.15).
            if old is None:
                return Undo(refused=f"gitcc did not note where {block.target} was before this step.")
            return Undo((UndoOp(UndoKind.RESET_MERGE, block.target, old, old),))
        if old is None or new is None:
            return Undo(refused=f"gitcc did not note where {block.target} was before this step.")
        if block.target == noted.on:
            return Undo((UndoOp(UndoKind.RESET_KEEP, block.target, old, new),))
        return Undo((UndoOp(UndoKind.UPDATE_REF, block.target, old, new),))
    if a is Action.COMMIT:
        return Undo((UndoOp(UndoKind.SOFT_RESET, block.target, noted.id_before(block.target),
                            noted.id_after(block.target)),))
    if a is Action.SWITCH:
        if not noted.on:
            return Undo(refused="gitcc did not note the branch you were on before this step.")
        return Undo((UndoOp(UndoKind.SWITCH, noted.on),))
    if a is Action.NEW_BRANCH:
        ops = []
        if block.switch:
            if not noted.on:
                return Undo(refused="gitcc did not note the branch you were on before this step.")
            ops.append(UndoOp(UndoKind.SWITCH, noted.on))
        ops.append(UndoOp(UndoKind.DELETE, block.target, None, noted.id_after(block.target)))
        return Undo(tuple(ops))
    old = noted.id_before(block.target)  # DELETE_BRANCH
    if old is None:
        return Undo(refused=f"gitcc did not note where {block.target} was before this step.")
    return Undo((UndoOp(UndoKind.RECREATE, block.target, old),), note=never_undone(block))


def undo_last(p: Pipeline) -> tuple[Pipeline, Block, Noted]:
    """The pipeline without its last step done (once the undo ran), with that
    step's block and what was noted. A waiting step is not "done": abort the merge
    with git's own abort instead."""
    if p.run is None or not p.run.done:
        raise ValueError("No step has run yet.")
    if p.run.waiting is not None:
        raise ValueError("A merge is waiting for its conflicts: finish or abort it first.")
    index = len(p.run.done) - 1
    return replace(p, run=Run(p.run.done[:-1], start=p.run.start)), p.blocks[index], p.run.done[index]


# -- the restore point (owner, 2026-12-22) -------------------------------------------

def expected_now(p: Pipeline) -> dict[str, str | None]:
    """Where each branch of the restore point should be if nothing but the run's
    steps moved it: its id at Start…, then each step's noted id after it."""
    if p.run is None or p.run.start is None:
        return {}
    expected = dict(p.run.start.before)
    for noted in p.run.done:
        for branch, oid in noted.after:
            if branch in expected:
                expected[branch] = oid
    return expected


def restore_plan(p: Pipeline, now: Mapping[str, str | None], current: str) -> Undo:
    """"Back to before the run…": every branch of the restore point put back where
    it was at Start…, all at once, past pushes too (Undo stops at a push). Never
    --hard; refused as a whole when any branch moved other than by the run (a
    commit made since is never thrown away). The order: branches deleted by the
    run created again, a switch back to the branch you were on, the branches
    moved back (the one you are on with reset --keep, the others with update-ref
    old/new), then the branches the run created deleted. Pushes are not undone:
    what was pushed stays on the remote (said by the confirmation)."""
    if p.run is None or p.run.start is None:
        return Undo(refused="gitcc did not note where the branches were when this run started (it was started "
                            "by an older version): use Undo last step… instead.")
    if p.run.waiting is not None:
        return Undo(refused="A merge is waiting for its conflicts: finish or abort it first.")
    if not p.run.done:
        return Undo(refused="No step has run yet: nothing to put back.")
    moved = [b for b, oid in expected_now(p).items() if now.get(b) != oid]
    if moved:
        return Undo(refused=(f"{', '.join(moved)} changed since the run's last step (a commit or another change "
                             "made outside the pipeline): nothing is put back, so that change is not lost. "
                             "Undo it by hand first, or go back one step at a time with Undo last step…."))
    start_ids, on = p.run.start.before, p.run.start.on
    ops: list[UndoOp] = []
    last, last_noted = p.blocks[len(p.run.done) - 1], p.run.done[-1]
    if last.action is Action.MERGE and last.way is Way.PACK and last.target == last_noted.on \
            and now.get(last.target):
        # The run stopped after a pack into the branch you are on: its changes are
        # staged, taken out first (reset --merge, never --hard).
        ops.append(UndoOp(UndoKind.RESET_MERGE, last.target, now[last.target], now[last.target]))
    ops += [UndoOp(UndoKind.RECREATE, b, old) for b, old in start_ids if old and now.get(b) is None]
    if on and current != on:
        ops.append(UndoOp(UndoKind.SWITCH, on))
    for b, old in start_ids:
        new = now.get(b)
        if old and new and new != old:
            ops.append(UndoOp(UndoKind.RESET_KEEP if b == on else UndoKind.UPDATE_REF, b, old, new))
    ops += [UndoOp(UndoKind.DELETE, b, None, now[b]) for b, old in start_ids if old is None and now.get(b)]
    if not ops:
        return Undo(refused="Every branch is where it was when the run started: nothing to put back.")
    return Undo(tuple(ops), note=pushed_note(p))


def pushed_note(p: Pipeline) -> str:
    """What a restore cannot take back: the pushes done (never a force push, §3)."""
    if p.run is None:
        return ""
    pushes = []
    for block in p.blocks[:len(p.run.done)]:
        if block.action is Action.PUSH:
            target = f"{block.remote}/{block.remote_branch}"
            if target not in pushes:
                pushes.append(target)
    if not pushes:
        return ""
    return (f"Pushed during the run: {', '.join(pushes)}. Those commits stay on the remote (taking them "
            "back would need a force push, which gitcc never does); the local branches are then behind it.")
