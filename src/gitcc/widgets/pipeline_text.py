"""The words of the Pipelines page (M37; pure, no GTK): the actions and the
merge's ways as the "Merge…" window names them (owner: "they were clear and I
liked them"), each block's short title and its second line, a generous
description in plain words for someone who never used git (owner, 2026-12-21),
and the merge back's default message.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from gitcc.git.models import Operation, RepoState
from gitcc.git.pipelines import Action, Block, Way, never_undone, unsaved_work
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.confirm_text import Ref
from gitcc.widgets.summaries import plural

ACTION_LABELS = {
    Action.MERGE: "Merge",
    Action.SWITCH: "Switch",
    Action.COMMIT: "Commit",
    Action.PUSH: "Push",
    Action.NEW_BRANCH: "New branch",
    Action.DELETE_BRANCH: "Delete branch",
}

# (label, technical name): the "Merge…" window's words (merge_choice), extended.
WAY_LABELS = {
    Way.FORWARD: ("Move forward", "fast-forward"),
    Way.TIE: ("Keep both histories, tie them together", "merge commit"),
    Way.PACK: ("Pack into one commit", "squash"),
    Way.OVERWRITE: ("Throw away own work, take the remote branch", "overwrite, reset --hard"),
    Way.BACK: ("Merge back", "merge commit"),
    Way.PULL: ("Pull", "fast-forward from the remote branch"),
}

BACK_SUFFIX = " …and back"


@dataclass(frozen=True)
class Facts:
    """What the dry run found, for the description; None where not known yet."""
    commits: int | None = None  # commits that move
    files: int | None = None
    conflicts: tuple[str, ...] = ()
    remote_exists: bool = True  # the remote branch is there (as of the last fetch)
    upstream: bool = True  # the remote branch is the branch's upstream


def tint_kind(block: Block, current: str) -> BranchKind | None:
    """The block's tint, by direction like the pages (§4.11): toward the remote for
    a push, the changed branch's kind for a merge or a commit (the current branch
    teal, another local blue); none for switch, new and delete."""
    if block.action is Action.PUSH:
        return BranchKind.REMOTE
    if block.action in (Action.MERGE, Action.COMMIT) and block.target:
        return BranchKind.CURRENT if block.target == current else BranchKind.LOCAL
    return None


def title(block: Block) -> str:
    """One short sentence: the toast, the summary's step line, the overview's tooltip."""
    a, s, t = block.action, block.source, block.target
    remote_branch = f"{block.remote}/{block.remote_branch}"
    if a is Action.MERGE:
        if block.way is Way.FORWARD:
            return f"Move {t} forward to {s}"
        if block.way is Way.TIE:
            return f"Merge {s} into {t}"
        if block.way is Way.PACK:
            return f"Pack {s} into {t}"
        if block.way is Way.OVERWRITE:
            return f"Overwrite {t} with {remote_branch}"
        if block.way is Way.BACK:
            return f"Merge {s} back into {t}"
        if block.way is Way.PULL:
            return f"Pull {remote_branch} into {t}"
        return "Merge"
    if a is Action.SWITCH:
        return f"Switch to {t}"
    if a is Action.COMMIT:
        return f"Commit on {t}"
    if a is Action.PUSH:
        return f"Push {s} to {remote_branch}"
    if a is Action.NEW_BRANCH:
        return f"New branch {t} from {s}" + (", switch to it" if block.switch else "")
    return f"Delete {t}" + (" and its remote branch" if block.with_remote else "")


# -- sentences with chips (owner, 2026-12-22: "every remote and branch as its chip") --

@dataclass(frozen=True)
class Strong:
    """Words in bold inside a sentence: the counts ("4 commits, 12 files")."""
    text: str


Part = str | Ref | Strong


def plain(parts: Sequence[Part]) -> str:
    """The sentence as text (screen readers, the confirmation, tests)."""
    return "".join(p if isinstance(p, str) else p.name if isinstance(p, Ref) else p.text for p in parts)


def atoms(parts: Sequence[Part]) -> list[tuple[Part, ...]]:
    """The sentence cut where it may wrap: at every space. A chip and the
    punctuation written against it stay together ("[develop]:" never leaves the
    colon alone at the start of a line). Each atom is drawn as one piece."""
    result: list[list[Part]] = [[]]
    for part in parts:
        if not isinstance(part, str):
            result[-1].append(part)
            continue
        for token in re.findall(r"\s+|\S+", part):
            if token.isspace():
                if result[-1]:
                    result.append([])
            else:
                result[-1].append(token)
    return [tuple(atom) for atom in result if atom]


def _ref(name: str, current: str) -> Ref:
    """A local branch's chip: teal when it is the branch you are on at that step."""
    return Ref(name, BranchKind.CURRENT if name == current else BranchKind.LOCAL)


def remote_ref(remote: str, branch: str) -> Ref:
    return Ref(f"{remote}/{branch}", BranchKind.REMOTE)


def _commits(facts: Facts | None, fallback: Sequence[Part] = ("its commits",)) -> list[Part]:
    if facts is None or facts.commits is None:
        return list(fallback)
    return [Strong(plural(facts.commits, "commit"))]


def _counts(facts: Facts | None) -> str:
    """"4 commits, 12 files" when known, else ""."""
    if facts is None or facts.commits is None:
        return ""
    parts = [plural(facts.commits, "commit")]
    if facts.files is not None:
        parts.append(plural(facts.files, "file"))
    return ", ".join(parts)


def _size(facts: Facts | None) -> list[Part]:
    """" (4 commits, 12 files)" when known."""
    counts = _counts(facts)
    return [" (", Strong(counts), ")"] if counts else []


def _folder(target: str, current: str) -> list[Part]:
    if target == current:
        return ["You are on ", _ref(target, current), ": the files in your folder change with it."]
    return ["You are on ", _ref(current, current), ": no file in your folder changes."]


@dataclass(frozen=True)
class Description:
    """A block's description in three parts (owner, 2026-12-22: better formatted):
    what happens; where you are and what your folder does (dim); whether it can be
    undone (`undoable` False: said in the warning color). `conflicts` is shown big
    above it, apart."""
    what: tuple[Part, ...]
    where: tuple[Part, ...] = ()
    undo: str = ""
    undoable: bool = True
    conflicts: str = ""

    @property
    def text(self) -> str:
        pieces = [self.conflicts, plain(self.what).strip(), plain(self.where).strip(), self.undo]
        return " ".join(p for p in pieces if p)


def conflicts_text(facts: Facts | None) -> str:
    """The conflicts' sentence, shown big in the block (owner: "write it big, I
    resolve it on my own and come back")."""
    if facts is None or not facts.conflicts:
        return ""
    return (f"Conflicts in {plural(len(facts.conflicts), 'file')}: {', '.join(facts.conflicts)}. "
            "The step can still run: git stops half-way, you resolve the conflicts outside gitcc, "
            "commit, and come back here.")


def describe(block: Block, current: str, facts: Facts | None = None) -> str:
    """The block's description as text: what happens, what does not change, whether
    it can be undone. `current` is the branch you will be on at that step."""
    return describe_parts(block, current, facts).text


def describe_parts(block: Block, current: str, facts: Facts | None = None) -> Description:
    """The same with every branch and remote branch as its chip (§4.11)."""
    what, where = _describe(block, current, facts)
    never = never_undone(block)
    return Description(tuple(what), tuple(where), never or "This step can be undone.", not never,
                       conflicts_text(facts))


def _describe(block: Block, current: str, facts: Facts | None) -> tuple[list[Part], list[Part]]:
    """(what happens, where you are)."""
    a = block.action
    s, t = _ref(block.source, current), _ref(block.target, current)
    rb = remote_ref(block.remote, block.remote_branch)
    if a is Action.MERGE:
        here = _folder(block.target, current)
        if block.way is Way.FORWARD:
            return ([t, " simply moves up to ", s, ": it gets ", *_commits(facts, ["the commits of ", s]),
                     " exactly as they are, no new commit. If ", t, " has commits of its own this cannot be "
                     "done: choose Tie or Pack."], here)
        if block.way is Way.TIE:
            return (["A new commit on ", t, " joins its work and the work of ", s, *_size(facts),
                     "; both histories stay visible."], here)
        if block.way is Way.PACK:
            then = (" The changes are staged on it; the next step, a Commit, makes them one commit."
                    if block.target == current else " The new commit gets the message below.")
            return (["All the work of ", s, *_size(facts), " becomes one new commit on ", t, ". ", s,
                     " keeps its commits as they are; ", t, " gets only the one.", then], here)
        if block.way is Way.BACK:
            return ([t, " takes back what ", s, " received, with one merge commit: from now on the two "
                     "agree, and the next pack of ", t, " counts only the work done after this."], here)
        if block.way is Way.PULL:
            return ([t, " takes the commits of ", rb, " as of the last fetch", *_size(facts),
                     ", moving forward only, with no commit of its own. If ", t, " has commits of its own "
                     "this cannot be done: merge it on the Branches page."], here)
        if block.way is Way.OVERWRITE:
            return ([t, " becomes exactly ", rb, ", without merging: \"the remote decides\". Its own ",
                     *_commits(facts, ["commits"]), " are thrown away from it; the files in your folder "
                     "become those of the remote branch."], [])
        return ["Choose how to merge."], []
    if a is Action.SWITCH:
        return (["Your folder switches to ", t, ": its files become those of ", t, ". Nothing is lost: "
                 "everything is committed before a pipeline runs."], [])
    if a is Action.COMMIT:
        return (["Commits on ", t, " what the step before staged, with the message below; nothing else "
                 "goes in (your folder was clean when the pipeline started)."], [])
    if a is Action.PUSH:
        counts = _counts(facts)
        what: list[Part] = ["The work of ", s, " goes to ", rb, *([": ", Strong(counts), "."] if counts else ["."])]
        if facts is not None and not facts.remote_exists:
            what += [" ", rb, " is not there yet: this push creates it."]
        elif facts is not None and not facts.upstream:
            what += [" ", rb, " is not the default for ", s, " (not its upstream)."]
        where: list[Part] = []
        if block.source != current:
            where = [s, " is not the branch you are on; no file in your folder changes."]
        return what, where
    if a is Action.NEW_BRANCH:
        return (["A new branch ", t, " starts where ", s, " is now, with no commit of its own",
                 "; your folder switches to it." if block.switch else "; you stay where you are."], [])
    what = ["The local branch ", t, " is deleted",
            " together with its upstream on the remote, with every rule of Delete branch… (in sync, not "
            "protected)." if block.with_remote else "."]
    if facts is not None and facts.commits:
        what += [" Lost with it: ", Strong(plural(facts.commits, "commit")), " found only on ", t,
                 " (listed before it runs)."]
    elif facts is not None and facts.commits == 0:
        what += [" Every commit of ", t, " is on another branch too: nothing is lost."]
    return what, []


# -- the overview's card titles (the cards themselves: pipeline_story) ----------------------

SHORT_ACTIONS = {Way.FORWARD: "Forward", Way.TIE: "Tie", Way.PACK: "Pack", Way.OVERWRITE: "Overwrite",
                 Way.BACK: "Merge back", Way.PULL: "Pull"}


def short_action(block: Block) -> str:
    """A step's short name, the overview card's title: "Pack", "Push", "Merge back"."""
    if block.action is Action.MERGE and block.way is not None:
        return SHORT_ACTIONS[block.way]
    return ACTION_LABELS[block.action]


# -- folded blocks (owner, 2026-12-22: "the blocks must fold") -------------------------
# What the user folded or unfolded, per step index; not remembered between runs.

def folded_by_default(status: str) -> bool:
    """A step done is folded until the user opens it; every other step open."""
    return status == "done"


def moved_folds(folds: dict[int, bool], index: int, other: int) -> dict[int, bool]:
    """Two steps swapped (Move up / down): their fold choices go with them."""
    result = {i: v for i, v in folds.items() if i not in (index, other)}
    if index in folds:
        result[other] = folds[index]
    if other in folds:
        result[index] = folds[other]
    return result


def removed_folds(folds: dict[int, bool], index: int) -> dict[int, bool]:
    """A step removed: the steps after it move up one, with their choices."""
    return {(i - 1 if i > index else i): v for i, v in folds.items() if i != index}


def back_message(pack_message: str) -> str:
    """The merge back's default message (owner, 2026-12-21): the pack's message with
    "…and back" added to its title."""
    first, _, rest = pack_message.strip().partition("\n")
    if not first:
        return BACK_SUFFIX.strip()
    return first + BACK_SUFFIX + (f"\n{rest}" if rest else "")


@dataclass(frozen=True)
class Blocked:
    """Why the page shows a message instead of the pipelines, and the step that
    solves it (a window action), if there is one."""
    title: str
    description: str
    button: str | None = None
    action: str | None = None


def blocked(state: RepoState | None, waiting: bool = False, commit_next: bool = False) -> Blocked | None:
    """Everything that can be prevented is prevented (owner, 2026-12-21): no
    pipeline works on a detached HEAD, a branch without commits, an operation in
    progress or a folder that is not clean, new files included. A run waiting for
    its conflicts is the one exception: the folder holds the merge being resolved.
    `commit_next`: the run's next step is a Commit, so staged files (a pack into
    the branch you are on stages them) are what it commits, not unsaved work."""
    if state is None:
        return None
    if state.head.detached:
        return Blocked("Not on a branch (detached HEAD)",
                       "Pipelines move branches: switch to a branch first, from the bar at the top.")
    if state.head.unborn:
        return Blocked("No commits yet", "Make the first commit; then pipelines can move it around.",
                       "Go to Workspace", "win.show-commit")
    if waiting:
        return None
    if state.operation is not Operation.NONE:
        return Blocked(f"A {state.operation.value} is in progress",
                       "Finish it or abort it first (Branches page); then come back.")
    n = unsaved_work(state, staged_ok=commit_next)
    if n:
        return Blocked("Commit everything first",
                       f"{plural(n, 'file')} in your folder {'is' if n == 1 else 'are'} changed, staged "
                       "or new. A pipeline moves branches and the files with them: commit everything "
                       "(and push it, if it must be shared) before working with pipelines. Ignored "
                       "files don't count.",
                       "Go to Workspace", "win.show-commit")
    return None


def unpushed_note(state: RepoState | None) -> str:
    """Commits not pushed yet: a warning only (they are often what a pack takes)."""
    if state is None or not state.head.head or not state.head.ahead:
        return ""
    return (f"{state.head.head} has {plural(state.head.ahead, 'commit')} not pushed to "
            f"{state.head.upstream} yet: fine if this pipeline is meant to take them.")


def state_words(done: int, total: int, started: bool, waiting: bool = False) -> str:
    """The page header's state: "Draft · 5 steps", "Step 3 of 5", "Finished"."""
    if not started:
        return f"Draft · {plural(total, 'step')}"
    if done >= total:
        return f"Finished · {plural(total, 'step')}"
    if waiting:
        return f"Step {done + 1} of {total}: waiting for its conflicts"
    return f"Step {done + 1} of {total}"
