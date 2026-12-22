"""The overview at the bottom of the Pipelines page as a comic strip (M37; owner,
2026-12-22: the table "not pretty and not very clear", the strip chosen among
two mockups). Pure: no GTK, no git.

One card per step: who gives (a chip), what moves (the arrow's words), who
receives (a chip), then "at this point" in words: what the step did and which
branches are now the same, or have the same files with different histories
("develop_local and develop now have the same files: develop has the work
packed into one commit, develop_local keeps every single commit"). A last line
says how everything ends.

The sentences come from a symbolic run of the blocks, never from git: each place
(a local or remote branch, pipelines.places) holds a commit identity, the set of
work it has, and whether some of it came packed. Only what the steps themselves
imply is said ("the same" after a push or a move forward, "the same files" when
two places got the same work); places start unrelated, so nothing is claimed
about how they are before the pipeline. Everything is "if every step runs as
planned": the dry run and the steps check the real repository.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from gitcc.git.pipelines import (
    Action,
    Block,
    Context,
    Place,
    Way,
    arrow,
    block_problem,
    current_at,
    places,
)
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.confirm_text import Ref
from gitcc.widgets.pipeline_text import Part, remote_ref, short_action

_ARROWS = {
    Way.FORWARD: "moves forward to it",
    Way.PULL: "pull, forward only",
    Way.OVERWRITE: "overwrite: take it as it is",
    Way.TIE: "tie: a merge commit",
    Way.BACK: "merge back",
}


@dataclass(frozen=True)
class Card:
    """One step of the strip. `give` / `get`: the places as chips (None: the
    step has no such side, or it is not chosen yet); `arrow`: what moves;
    `get_note`: the receiving place's state after it; `now`: "at this point"."""
    number: int
    title: str
    give: Ref | None
    arrow: str
    get: Ref | None
    get_note: str
    now: tuple[Part, ...]


@dataclass(frozen=True)
class Story:
    cards: tuple[Card, ...]
    end: tuple[Part, ...]  # how everything ends


@dataclass(frozen=True)
class _Slot:
    commits: object  # the commit the place points to (an identity, not an id)
    work: frozenset  # the work it holds
    packed: bool = False  # some of it came packed into one commit
    exists: bool = True
    changed: bool = False  # a step changed it (the end line)
    staged: frozenset = field(default_factory=frozenset)  # a pack into it waiting for its Commit


def _label(place: Place) -> str:
    return f"{place.remote}/{place.branch}" if place.is_remote else place.local


def _chip(place: Place, current: str) -> Ref:
    if place.is_remote:
        return remote_ref(place.remote, place.branch)
    return Ref(place.local, BranchKind.CURRENT if place.local == current else BranchKind.LOCAL)


def _names(refs: Sequence[Ref]) -> list[Part]:
    """[a] · [a] and [b] · [a], [b] and [c]."""
    parts: list[Part] = []
    for n, ref in enumerate(refs):
        if n:
            parts.append(" and " if n == len(refs) - 1 else ", ")
        parts.append(ref)
    return parts


def _verb(refs: Sequence[Ref], one: str, many: str) -> str:
    return one if len(refs) == 1 else many


def story(blocks: Sequence[Block], ctx: Context) -> Story:
    rows = places(blocks)
    slots: dict[Place, _Slot] = {}
    for place in rows:
        there = ((place.remote, place.branch) in ctx.remote_branches if place.is_remote
                 else place.local in ctx.locals)
        slots[place] = _Slot(("start", place), frozenset({("start", place)}), exists=there)
    cards = []
    for i, block in enumerate(blocks):
        before, after = current_at(blocks, i, ctx.current), current_at(blocks, i + 1, ctx.current)
        cards.append(_step(i, block, slots, before, after, ctx.upstreams))
    return Story(tuple(cards), tuple(_end(rows, slots, current_at(blocks, len(blocks), ctx.current))))


def _step(i: int, block: Block, slots: dict[Place, _Slot], before: str, after: str,
          upstreams: Mapping[str, tuple[str, str]]) -> Card:
    """One card, and the slots changed as the step would change them."""
    number, title = i + 1, short_action(block)
    problem = block_problem(block)
    give, get = arrow(block)
    give = give if give in slots and _label(give) else None
    get = get if get in slots and _label(get) else None
    chip_give = _chip(give, before) if give else None
    chip_get = _chip(get, before) if get else None
    if problem is not None:
        return Card(number, title, chip_give, "", chip_get, "", ("Not complete yet: ", problem))
    a, way = block.action, block.way
    new = ("step", i)
    g, r = chip_give, chip_get
    if a is Action.SWITCH:
        return Card(number, title, None, "", r, "you are here",
                    ("You are on ", _chip(get, after), ": your folder holds its files. No branch changes."))
    if a is Action.DELETE_BRANCH:
        slots[give] = replace(slots[give], exists=False, changed=True)
        gone = [g, " is deleted"]
        if block.with_remote:
            upstream = upstreams.get(give.local)
            for place in slots:
                if place.is_remote and place.local == give.local and (place.remote, place.branch) == upstream:
                    slots[place] = replace(slots[place], exists=False, changed=True)
            gone += [", and its upstream on the remote with it"]
        return Card(number, title, g, "deleted", None, "", (*gone, "."))
    src = slots[give] if give else None
    dst = slots[get]
    exact = False  # the receiver becomes exactly the giver (said by the step's own sentence)
    if a is Action.MERGE and way in (Way.FORWARD, Way.PULL, Way.OVERWRITE) or a in (Action.PUSH, Action.NEW_BRANCH):
        slots[get] = replace(src, exists=True, changed=True, staged=frozenset())
        exact = True
    elif a is Action.MERGE and way is Way.PACK and block.target == before:
        slots[get] = replace(dst, staged=dst.staged | src.work)
    elif a is Action.MERGE:  # TIE, BACK, PACK into another branch
        slots[get] = replace(dst, commits=new, work=dst.work | src.work, changed=True,
                             packed=dst.packed or way is Way.PACK or (way is Way.TIE and src.packed))
    elif a is Action.COMMIT:
        if dst.staged:
            slots[get] = replace(dst, commits=new, work=dst.work | dst.staged, packed=True, changed=True,
                                 staged=frozenset())
        else:
            slots[get] = replace(dst, commits=new, work=dst.work | {new}, changed=True)

    r_after = _chip(get, after)
    if a is Action.PUSH:
        verb = " is created" if not dst.exists else " is now"
        now = [r_after, verb, " the same as " if verb == " is now" else ", the same as ", g, "."]
        note, moves = ("created" if not dst.exists else "the same as it"), "push"
    elif a is Action.NEW_BRANCH:
        now = [r_after, " starts as exactly ", g, "." + (" You are on it now." if block.switch else "")]
        note, moves = "new", "new branch"
    elif a is Action.COMMIT and dst.staged:
        now = [r_after, " has the packed work as one new commit."]
        note, moves = "1 new commit", ""
    elif a is Action.COMMIT:
        now = [r_after, " has one more commit."]
        note, moves = "1 new commit", ""
    elif way is Way.PACK and block.target == before:
        now = ["The work of ", g, " waits on ", r_after, ", packed and staged: the next Commit makes it one "
               "commit. ", g, " keeps every single commit."]
        return Card(number, title, g, "pack (staged)", r, "staged, not committed yet", tuple(now))
    elif way is Way.PACK:
        now = [r_after, " has the work of ", g, " packed into one commit; ", g, " keeps every single commit."]
        note, moves = "1 new commit", "pack into one commit"
    elif way is Way.TIE:
        now = [r_after, " has the work of ", g, " too, joined by a merge commit; ", g, " does not change."]
        note, moves = "merge commit", _ARROWS[way]
    elif way is Way.BACK:
        now = [r_after, " takes back what ", g, " received, with a merge commit."]
        note, moves = "merge commit", _ARROWS[way]
    elif way is Way.OVERWRITE:
        now = [r_after, " is now exactly ", g, ": its own commits are gone from it."]
        note, moves = "overwritten", _ARROWS[way]
    else:  # FORWARD, PULL
        now = [r_after, " now has exactly the commits of ", g, "."]
        note, moves = "moved forward", _ARROWS[way]
    named = {get} | ({give} if exact and give else set())
    now += _relations(get, named, slots, after)
    return Card(number, title, g, moves, r, note, tuple(now))


def _relations(get: Place, named: set[Place], slots: dict[Place, _Slot], current: str) -> list[Part]:
    """What the receiving place now shares with the others: the same commits (not
    with a place the step's sentence names already), or the same files with
    different histories, and why they differ when a pack explains it."""
    me = slots[get]
    others = [p for p, s in slots.items() if p != get and s.exists]
    same = [_chip(p, current) for p in others if p not in named and slots[p].commits == me.commits]
    files = [p for p in others if slots[p].commits != me.commits and slots[p].work == me.work]
    parts: list[Part] = []
    if same:
        parts += [" It is the same as ", *_names(same), " too."]
    if files:
        refs, mine = [_chip(p, current) for p in files], _chip(get, current)
        parts += [" ", mine, " now has the same files as ", *_names(refs), ", with a different history"]
        if all(slots[p].packed for p in files) and not me.packed:
            parts += [": ", *_names(refs), _verb(refs, " has", " have"), " the work packed into one commit, ",
                      mine, " keeps every single commit."]
        elif me.packed and not any(slots[p].packed for p in files):
            parts += [": ", mine, " has the work packed into one commit, ", *_names(refs),
                      _verb(refs, " keeps", " keep"), " every single commit."]
        else:
            parts.append(".")
    return parts


def _end(rows: Sequence[Place], slots: dict[Place, _Slot], current: str) -> list[Part]:
    """"At the end": the places with the same files, those with the same commits
    among them, the ones deleted; the rest does not change."""
    if not rows:
        return []
    parts: list[Part] = ["At the end, if every step runs as planned:"]
    alive = [p for p in rows if slots[p].exists]
    groups: list[list[Place]] = []
    for place in alive:
        group = next((g for g in groups if slots[g[0]].work == slots[place].work), None)
        if group is None:
            groups.append([place])
        else:
            group.append(place)
    told = set()
    for group in groups:
        if len(group) < 2:
            continue
        refs = [_chip(p, current) for p in group]
        parts += [" ", *_names(refs), " have the same files"]
        same: list[list[Place]] = []
        for place in group:
            commits = next((s for s in same if slots[s[0]].commits == slots[place].commits), None)
            if commits is None:
                same.append([place])
            else:
                commits.append(place)
        tied = [s for s in same if len(s) > 1 and len(s) < len(group)]
        if all(len(s) == 1 for s in same):
            parts.append(", each with its own history")
        for s in tied:
            parts += ["; ", *_names([_chip(p, current) for p in s]), " are the same commits"]
        if len(same) == 1:
            parts.append(", and the same commits")
        parts.append(".")
        told.update(group)
    deleted = [_chip(p, current) for p in rows if not slots[p].exists and slots[p].changed]
    if deleted:
        parts += [" ", *_names(deleted), _verb(deleted, " is", " are"), " deleted."]
    alone = [_chip(p, current) for p in alive if p not in told and slots[p].changed]
    if alone:
        parts += [" ", *_names(alone), _verb(alone, " ends", " end"), " up different from every other branch "
                  "here."]
    still = [_chip(p, current) for p in alive if p not in told and not slots[p].changed]
    if still:
        parts += [" ", *_names(still), _verb(still, " does", " do"), " not change."]
    return parts
