"""The one "Merge…" window (M31, full spec §9, approved 2026-12-16): the choices in
plain words, what each one does to the history, drawn as "Now" and "After", and
the lines "In practice". Pure: no GTK, no git. The window is S2.

Owner (2026-12-15): "people like me, who only guessed the differences, finally
understand what they are about to do". Plain words first, the technical name in
parentheses; a choice that is not possible stays in sight, grey, with its reason;
the simplest possible one is preselected, never the one that throws work away.

The drawing is a list of beads, one per row, top (newest) to bottom, each with the
lines to the beads under it (`parents`). A commit has the same key in "Now" and
"After", so pointing at one lights up the other; a new commit (the merge commit,
the squash commit) names the beads it stands for (`same`).
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, replace

from gitcc.git.group_repo import without_trailer
from gitcc.git.merge import Strategy, default_merge_message, merge_args
from gitcc.git.models import BranchComparison, CompareCommit, LogEntry, MergePreview
from gitcc.git.repo import MAX_OUTGOING, remote_ref
from gitcc.git.sync import fetch_args
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.summaries import plural, reflog_note

SHOWN = 5  # newest commits drawn per side; the others are "+ n earlier"
SHARED_SHOWN = 2  # shared commits drawn under the fork
TIE_KEY = "new:merge-commit"
PACK_KEY = "new:squash-commit"


class Choice(enum.Enum):
    FORWARD = "forward"  # fast-forward
    PULL = "pull"  # fetch the remote branch's remote, then fast-forward (owner, 2026-12-22)
    TIE = "tie"  # merge commit
    PACK = "pack"  # squash
    OVERWRITE = "overwrite"  # reset --hard to the remote branch


@dataclass(frozen=True)
class GroupFacts:
    """Group mode (owner, 2026-12-16): the same window for a linked group, which
    behaves like one repository (§4.15): every project's commits in one picture,
    all or nothing, and what happens in each project said one line each."""
    projects: int  # projects in the group
    merging: tuple[str, ...]  # projects with something to bring
    having: tuple[str, ...]  # projects that have the source (an overwrite acts there)
    lines: tuple[str, ...]  # one per project: what happens there
    conflicts: tuple[str, ...] = ()  # "app: a.py", every conflict predicted
    failed: tuple[str, ...] = ()  # "api: <why>", projects where the dry run failed
    # M32: per project (label, destination's id, source's id) as compared, for
    # GroupRepo.merge_into (a destination the group is not on).
    ids: tuple[tuple[str, str, str], ...] = ()


@dataclass(frozen=True)
class MergeInput:
    """What the window knows when it opens (and after every dry run)."""
    current: str
    source: str
    source_kind: BranchKind  # LOCAL or REMOTE
    comparison: BranchComparison | None
    preview: MergePreview | None  # the dry run; None while it runs or when it failed
    preview_error: str | None = None
    blocked: str | None = None  # merge.merge_blocked: no merge can start now
    overwrite_refused: str | None = None  # merge.overwrite_refused (a local source: its reason)
    dirty: int = 0  # tracked files with uncommitted changes
    compare_ref: str | None = None  # the selected remote branch (band)
    protected: bool = False  # current is in safety.protected_branches
    group: GroupFacts | None = None  # group mode; None for one repository
    # M32: `current` is the destination; `on` is the branch you are on when that is
    # another one (nothing is switched: merge_into), None when they are the same.
    on: str | None = None
    target_oid: str | None = None  # the destination's commit the dry run saw (M32)
    # A remote source as (remote, branch): what Pull fetches and moves to; None for
    # a local source (nothing to fetch).
    pull_from: tuple[str, str] | None = None


@dataclass(frozen=True)
class Option:
    choice: Choice
    title: str  # plain words
    technical: str  # in parentheses after the title
    does: str  # what it does, one sentence
    history: str  # "Your history: …"
    possible: bool
    why_not: str | None  # shown when not possible
    button: str  # the action button, named by the choice
    command: tuple[str, ...]  # the exact command, "git" included; () when unknown
    strategy: Strategy | None = None  # None: overwrite
    risky: bool = False  # conflicts expected
    destructive: bool = False  # throws work away: red button
    needs_message: bool = False  # M32 pack: the new commit's message is written in the window
    commands: tuple[tuple[str, ...], ...] = ()  # M32: several commands, in order (else `command`)


# ---------------------------------------------------------------------------
# The choices
# ---------------------------------------------------------------------------

def full_ref(name: str, kind: BranchKind) -> str:
    """The full ref name git is given (CLAUDE.md §3: never a short `origin/main`)."""
    return remote_ref(name) if kind is BranchKind.REMOTE else f"refs/heads/{name}"


def _capped(commits: tuple, comparison: BranchComparison) -> bool:
    """This side's list stopped at the limit (`truncated` is for the whole
    comparison: a short side is complete)."""
    return comparison.truncated and len(commits) >= MAX_OUTGOING


def _count(commits: tuple, comparison: BranchComparison | None) -> str:
    text = plural(len(commits), "commit")
    return f"more than {text}" if comparison is not None and _capped(commits, comparison) else text


def packed(c: BranchComparison) -> tuple[CompareCommit, ...]:
    """The commits a pack stands for (M34): the source's own ones, without those from
    before the destination was last merged into it (`earlier`) and without that
    merge itself (what it brought is in the destination already)."""
    return tuple(e for e in c.source_commits if e.oid not in c.earlier and e.oid not in c.brought_in)


def options(m: MergeInput) -> tuple[Option, ...]:
    """The five choices, always in this order (Choice's), possible or not."""
    comparison, preview = m.comparison, m.preview
    theirs = len(comparison.source_commits) if comparison else 0
    yours = len(comparison.current_commits) if comparison else 0
    n_theirs = _count(comparison.source_commits if comparison else (), comparison)
    n_yours = _count(comparison.current_commits if comparison else (), comparison)
    n_packed = _count(packed(comparison), comparison) if comparison else n_theirs
    cur, src = m.current, m.source

    # Why no merge at all (forward, tie, pack): the same reason for the three.
    merge_no: str | None = m.blocked
    if merge_no is None:
        if preview is None:
            merge_no = (f"The dry run did not finish: {m.preview_error}" if m.preview_error
                        else "Dry run running…")
        elif preview.up_to_date:
            merge_no = f"{cur} already has every commit of {src}: nothing to merge."
    g = m.group
    if merge_no is None and m.on is not None and preview is not None and preview.conflicts:
        # M32: without the files on disk nothing can be resolved: never half done.
        merge_no = (f"Conflicts expected in {', '.join(preview.conflicts)}: they can only be resolved on "
                    f"{cur} itself. Switch to {cur} from the bar at the top, then merge there.")
    if merge_no is None and g is not None and g.failed:
        merge_no = "The dry run failed in " + "; ".join(g.failed)
    if merge_no is None and g is not None and g.conflicts:
        # All or nothing (§4.15): a merge stopped halfway in one project would leave
        # the group apart; that project is merged alone first.
        merge_no = (f"Conflicts expected in {', '.join(g.conflicts)}: in a group every project must "
                    "merge cleanly. Merge that project alone first (Open alone), resolve, then merge the group.")
    conflicts = bool(preview and preview.conflicts) and g is None

    def command(strategy: Strategy) -> tuple[str, ...]:
        """As Repo.merge runs it: the full ref name (CLAUDE.md §3); a merge commit
        with the message written in the window (MESSAGE: its private file)."""
        message = "MESSAGE" if strategy is Strategy.MERGE_COMMIT else None
        return ("git", *merge_args(full_ref(src, m.source_kind), strategy, message))

    forward_no = merge_no
    if forward_no is None and not preview.fast_forward:
        forward_no = (f"{cur} has {n_yours} of its own: it cannot just move forward. "
                      "Tie the two histories together, or pack the work into one commit.")
    forward = Option(
        Choice.FORWARD, f"Move {cur} forward", "fast-forward",
        f"{cur} simply moves up to {src}: no new commit, nothing to combine.",
        f"Your history: {cur} gets the {n_theirs} of {src}, exactly as they are.",
        forward_no is None, forward_no, "Move forward", command(Strategy.FF_ONLY), Strategy.FF_ONLY)
    pull = _pull_option(m, n_theirs, n_yours)

    tie = Option(
        Choice.TIE, "Keep both histories, tie them together", "merge commit",
        f"A new commit on {cur} joins its work and {src}'s; both stay visible in the history.",
        (f"Your history: {cur} keeps its {n_yours} and gets the {n_theirs} of {src}, "
         "joined by one new merge commit." if yours else
         f"Your history: {cur} gets the {n_theirs} of {src} and one new merge commit; "
         "moving forward would do without that extra commit."),
        merge_no is None, merge_no, "Merge anyway" if conflicts else "Merge",
        command(Strategy.MERGE_COMMIT), Strategy.MERGE_COMMIT, risky=conflicts)

    pack = Option(
        Choice.PACK, f"Pack {src}'s work into one new commit", "squash",
        f"All the changes of {src} are staged on {cur} as one change; you write its message "
        "and commit it in Workspace.",
        f"Your history: {cur} gets one new commit with the changes of {n_packed}; "
        f"those commits themselves stay only on {src}.",
        merge_no is None, merge_no, "Squash anyway" if conflicts else "Squash",
        command(Strategy.SQUASH), Strategy.SQUASH, risky=conflicts)

    overwrite_no = m.overwrite_refused
    if overwrite_no is None and comparison is None:
        overwrite_no = "The comparison is still loading."
    if overwrite_no is None and not (yours or theirs or m.dirty):
        overwrite_no = f"{cur} is already exactly {src}: nothing to overwrite."
    lost = [n_yours] if yours else []
    if m.dirty:
        lost.append(f"uncommitted changes in {plural(m.dirty, 'file')}")
    overwrite = Option(
        Choice.OVERWRITE, f"Throw away {cur}'s own work, take {src}", "overwrite, reset --hard",
        f"{cur} becomes exactly {src}, without merging: \"the remote decides\".",
        f"Your history: {cur} becomes {src}"
        + (f"; lost from {cur}: {' and '.join(lost)}." if lost else "."),
        overwrite_no is None, overwrite_no, f"Overwrite {cur}…",
        ("git", "reset", "--hard", comparison.tip) if comparison and comparison.tip else (),
        None, destructive=True)
    if m.on is not None:
        forward, tie, pack, overwrite = _without_switching(m, forward, tie, pack, overwrite)
    if g is not None:  # the buttons name the projects (§4.15: the mode can't be missed)
        merging, having = plural(len(g.merging), "project"), plural(len(g.having), "project")
        forward, tie, pack = (replace(o, button=f"{o.button} in {merging}") for o in (forward, tie, pack))
        overwrite = replace(overwrite, button=f"Overwrite in {having}…")
    return forward, pull, tie, pack, overwrite


def _pull_option(m: MergeInput, n_theirs: str, n_yours: str) -> Option:
    """Pull (owner, 2026-12-22): fetch the remote branch's remote first, then move
    forward only, as the header's Pull does (Repo.pull: never a merge, never
    forced). Only a remote branch, only into the branch you are on, one repository
    (a group pulls with the header's Pull, all or nothing). The fetch may bring
    commits newer than those drawn: said in its words. No "anyway": if the branch
    you are on has its own commits, a pull cannot move it."""
    cur, src, preview = m.current, m.source, m.preview
    why: str | None = m.blocked
    if why is None and (m.source_kind is not BranchKind.REMOTE or m.pull_from is None):
        why = f"{src} is a local branch: there is nothing to fetch. Pull brings a remote branch."
    if why is None and m.group is not None:
        why = "In a group, Pull is the button at the top: it pulls every project, all or nothing."
    if why is None and m.on is not None:
        why = f"Only the branch you are on can pull: switch to {cur} from the bar at the top first."
    if why is None and preview is None:
        why = f"The dry run did not finish: {m.preview_error}" if m.preview_error else "Dry run running…"
    if why is None and not (preview.fast_forward or preview.up_to_date):
        why = (f"{cur} has {n_yours} of its own: a pull only moves forward. "
               "Tie the two histories together, or pack the work into one commit.")
    remote, branch = m.pull_from or ("REMOTE", "BRANCH")
    # The commands only where a pull can be about the branch you are on: never a
    # `git merge` shown for a destination you are not on (M32), a group or a local
    # source.
    commands = () if m.on is not None or m.group is not None or m.pull_from is None else (
        ("git", *fetch_args(remote, prune=False)),
        ("git", *merge_args(remote_ref(f"{remote}/{branch}"), Strategy.FF_ONLY)))
    gets = (f"{cur} gets the {n_theirs} of {src}, and whatever the fetch brings."
            if preview is None or not preview.up_to_date else
            f"{cur} has every commit of {src} shown here: it gets only what the fetch brings, if anything.")
    return Option(
        Choice.PULL, f"Pull {src}: fetch {remote} first, then move {cur} forward", "pull, fast-forward only",
        f"Asks {remote} for its newest {branch} first, then {cur} moves up to it: no new commit. "
        "The fetch may bring commits not drawn here.",
        f"Your history: {gets}",
        why is None, why, "Pull", commands[0] if commands else (), Strategy.FF_ONLY, commands=commands)


def _short(oid: str | None, placeholder: str) -> str:
    return (oid or "")[:7] or placeholder


def without_switching_commands(m: MergeInput, strategy: Strategy) -> tuple[tuple[str, ...], ...]:
    """What Repo.merge_into runs (M32), with short ids for reading; TREE, NEW and
    MESSAGE stand for what the previous command gives (the console shows each one
    in full); in group mode OLD and SOURCE for each project's own ids."""
    dest = f"refs/heads/{m.current}"
    target = _short(m.target_oid, "OLD")
    source = _short(m.comparison.tip if m.comparison and m.group is None else None, "SOURCE")
    if strategy is Strategy.FF_ONLY:
        return (("git", "update-ref", dest, source, target),)
    parents = ("-p", target, *(("-p", source) if strategy is Strategy.MERGE_COMMIT else ()))
    return (("git", "merge-tree", "--write-tree", target, source),
            ("git", "commit-tree", *parents, "-F", "MESSAGE", "TREE"),
            ("git", "update-ref", dest, "NEW", target))


def _without_switching(m: MergeInput, forward: Option, tie: Option, pack: Option,
                       overwrite: Option) -> tuple[Option, ...]:
    """The destination is not the branch you are on (M32): the same ways, made
    without touching your files; never "anyway" (conflicts refuse); the overwrite
    stays for the current branch."""
    cur, src = m.current, m.source
    stay = f"without switching: your files stay as they are and you stay on {m.on}."

    def done(option: Option, does: str, **changes) -> Option:
        commands = without_switching_commands(m, option.strategy)
        return replace(option, does=does, risky=False, commands=commands, command=commands[0], **changes)

    return (
        done(forward, f"{cur} simply moves up to {src}, {stay}"),
        done(tie, f"A new commit on {cur} joins its work and {src}'s, {stay}", button="Merge"),
        done(pack, f"One new commit on {cur} with all the changes of {src}, {stay} You write its message here.",
             button="Squash", needs_message=True),
        replace(overwrite, possible=False,
                why_not=f"Only the branch you are on can be overwritten: switch to {cur} from the bar at the "
                        "top first."),
    )


def preselect(opts: tuple[Option, ...]) -> Choice | None:
    """The simplest possible choice: move forward, else tie, else pack. Never the
    overwrite, which throws work away: the user picks it."""
    for option in opts:
        if option.possible and not option.destructive:
            return option.choice
    return None


# ---------------------------------------------------------------------------
# The drawing
# ---------------------------------------------------------------------------

#
# One row per commit, one column per branch, a bead where the branch holds that
# commit (owner, 2026-12-16: "commits that go from one to the other should show in
# the other's branch too"; from on the left, to on the right). A commit in both
# has a bead in each column joined by a bar. It reads like the Branches page's
# lists (each branch by date), not git's parent lines.

FROM, TO = 0, 1  # the columns: the branch merged from (left), into (right)


class Look(enum.Enum):
    YOURS = "yours"  # the destination's own commits: its color
    THEIRS = "theirs"  # the source's own commits: its color (local or remote)
    SHARED = "shared"  # in both from the start: grey
    TIE = "tie"  # the new merge commit: both colors
    PACK = "pack"  # the new squash commit: striped, dashed while its message is to write
    EARLIER = "earlier"  # "+ n earlier": commits not drawn


class Mark(enum.Enum):
    """What a column shows in a row."""
    NONE = "none"  # the branch does not hold the commit
    HAS = "has"  # it does: a bead
    LOST = "lost"  # it no longer will: a bead struck through, red


@dataclass(frozen=True)
class Bead:
    key: str  # full commit id; TIE_KEY / PACK_KEY / "earlier:<yours|theirs>" otherwise
    title: str  # the label beside the row (a real label: readable, screen reader)
    look: Look
    marks: tuple[Mark, Mark]  # (from, to)
    tail: bool = False  # older history goes on below (a short dotted line)
    same: tuple[str, ...] = ()  # keys in the other picture this bead stands for
    draft: bool = True  # a PACK bead whose message is still to write (dashed outline)

    @property
    def links(self) -> tuple[str, ...]:
        """What pointing at it lights up in the other picture."""
        return self.same or (self.key,)

    @property
    def lost(self) -> bool:
        return Mark.LOST in self.marks

    def has(self, lane: int) -> bool:
        return self.marks[lane] is not Mark.NONE


@dataclass(frozen=True)
class Picture:
    title: str
    lanes: tuple[str, str]  # (from, to) names over the columns
    beads: tuple[Bead, ...]  # top to bottom, newest first
    note: str = ""
    # The column of the branch you are on (its chip in the current branch's color
    # and icon), None when neither (M32: merging elsewhere).
    here: int | None = TO


def where(picture: Picture, bead: Bead) -> str:
    """The row's columns in words (screen readers, tooltips: never by place or color
    alone): "in develop_local and develop", "only in develop", "lost from develop"."""
    names = picture.lanes
    lost = [names[lane] for lane in (FROM, TO) if bead.marks[lane] is Mark.LOST]
    has = [names[lane] for lane in (FROM, TO) if bead.marks[lane] is Mark.HAS]
    parts = []
    if len(has) == 2:
        parts.append(f"in {has[0]} and {has[1]}")
    elif has:
        parts.append(f"only in {has[0]}")
    if lost:
        parts.append(f"lost from {lost[0]}")
    return ", ".join(parts)


def _side(c: BranchComparison, source: bool, marks: tuple[Mark, Mark]) -> list[tuple[int, Bead]]:
    """One side's own commits, newest first, the newest SHOWN of them and one "+ n
    earlier" for the rest (`capped`: "+ more than n earlier"), all with `marks`.
    Returned with their dates, so two sides can be put in one order."""
    commits = c.source_commits if source else c.current_commits
    look = Look.THEIRS if source else Look.YOURS
    shown, hidden = commits[:SHOWN], len(commits) - SHOWN
    rows = [(commit.when, Bead(commit.oid, commit.summary, look, marks)) for commit in shown]
    if hidden > 0:
        words = f"+ more than {hidden} earlier" if _capped(commits, c) else f"+ {hidden} earlier"
        # By side, not column: the same key in "Now" and "After".
        rows.append((-1, Bead(f"earlier:{look.value}", words, Look.EARLIER, marks)))
    return rows


def _order(*sides: list[tuple[int, Bead]]) -> list[Bead]:
    """Both sides in one list, newest first; each "+ n earlier" right under its side."""
    commits = sorted((row for side in sides for row in side if row[1].look is not Look.EARLIER),
                     key=lambda row: -row[0])
    beads = [bead for _when, bead in commits]
    for side in sides:
        own = {bead.key for _when, bead in side}
        for _when, bead in side:
            if bead.look is Look.EARLIER:
                last = max((i for i, b in enumerate(beads) if b.key in own), default=len(beads) - 1)
                beads.insert(last + 1, bead)
    return beads


def _shared(comparison: BranchComparison, marks: tuple[Mark, Mark] = (Mark.HAS, Mark.HAS)) -> list[Bead]:
    """The fork (common ancestor) and the shared commits under it, grey: in both."""
    entries: list[LogEntry] = list(comparison.common[:SHARED_SHOWN])
    base = comparison.base
    if base is not None and (not entries or entries[0].oid != base.oid):
        entries = [base, *entries[:SHARED_SHOWN - 1]]
    older = comparison.common_more or len(comparison.common) > len(entries)
    return [Bead(entry.oid, entry.summary, Look.SHARED, marks, tail=i + 1 == len(entries) and older)
            for i, entry in enumerate(entries)]


def now_picture(m: MergeInput) -> Picture | None:
    """Both branches as they are: each one's own commits in its column, the shared
    history in both, newest first."""
    c = m.comparison
    if c is None:
        return None
    theirs = _side(c, True, (Mark.HAS, Mark.NONE))
    yours = _side(c, False, (Mark.NONE, Mark.HAS))
    note = "" if c.base is not None else "The two branches share no history."
    here = TO if m.on is None else (FROM if m.on == m.source else None)
    return Picture("Now", (m.source, m.current), tuple(_order(theirs, yours) + _shared(c)), note, here)


def after_picture(m: MergeInput, choice: Choice) -> Picture | None:
    """Both branches as they will be after `choice`, with the same keys as in "Now":
    a commit that comes into the destination gets a bead in its column too. Only
    the merge itself (M37 S6, owner 2026-12-22: what follows a merge is a pipeline's
    step now, the "Then…" ticks went)."""
    c = m.comparison
    if c is None:
        return None
    cur, src = m.current, m.source
    shared = _shared(c, (Mark.HAS, Mark.HAS))
    yours = _side(c, False, (Mark.NONE, Mark.HAS))

    def picture(title: str, beads, note: str = "") -> Picture:
        here = TO if m.on is None else (FROM if m.on == src else None)
        return Picture(title, (src, cur), tuple(beads), note, here)

    if choice in (Choice.FORWARD, Choice.PULL):
        theirs = _side(c, True, (Mark.HAS, Mark.HAS))
        if choice is Choice.PULL:  # what the fetch brings is not known yet: said, never drawn
            return picture(f"After: {cur} moved forward", _order(theirs) + shared,
                           f"Plus any newer commit of {src} the fetch brings.")
        return picture(f"After: {cur} moved forward", _order(theirs) + shared)
    if choice is Choice.TIE:
        theirs = _side(c, True, (Mark.HAS, Mark.HAS))
        tie = Bead(TIE_KEY, f"New merge commit: joins {src} into {cur}", Look.TIE, (Mark.NONE, Mark.HAS))
        return picture("After: both histories, tied together", (tie, *_order(theirs, yours), *shared))
    if choice is Choice.PACK:
        return _pack_picture(m, shared, yours, picture)
    theirs = _side(c, True, (Mark.HAS, Mark.HAS))
    lost = _side(c, False, (Mark.NONE, Mark.LOST))
    note = f"Struck through: no longer on {cur}." if c.current_commits else ""
    return picture(f"After: {cur} is exactly {src}", _order(theirs, lost) + shared, note)


def _pack_picture(m: MergeInput, shared, yours, picture) -> Picture:
    """A pack: one new commit in the destination standing for the source's work,
    whose own commits stay in the from column only."""
    c = m.comparison
    cur, src = m.current, m.source
    theirs = _side(c, True, (Mark.HAS, Mark.NONE))
    # The pack's bead links only to the commits it stands for (M34: not those from
    # before the destination was last merged into the source).
    keys = tuple(b.key for _w, b in theirs if b.key not in c.earlier and b.key not in c.brought_in)
    draft = m.on is None  # staged only: the message is written in Workspace
    state = "message to write" if draft else "its message written here"
    pack = Bead(PACK_KEY, f"New commit with the changes of {_count(packed(c), c)} ({state})", Look.PACK,
                (Mark.NONE, Mark.HAS), same=keys, draft=draft)
    title = f"After: {src}'s work packed into one commit"
    beads = [pack, *_order(theirs, yours), *shared]
    return picture(title, beads, f"{src}'s commits stay on {src}; {cur} gets one new commit with their changes.")


@dataclass(frozen=True)
class Line:
    """A column's line between two of its beads (rows `top` < `bottom`): the
    branch's commits by date. Dashed toward or between lost commits."""
    lane: int
    top: int
    bottom: int
    dashed: bool = False


def lines(picture: Picture) -> list[Line]:
    """Each column's beads joined top to bottom."""
    result = []
    for lane in (FROM, TO):
        rows = [i for i, bead in enumerate(picture.beads) if bead.has(lane)]
        for top, bottom in zip(rows, rows[1:]):
            a, b = picture.beads[top], picture.beads[bottom]
            dashed = Mark.LOST in (a.marks[lane], b.marks[lane])
            result.append(Line(lane, top, bottom, dashed))
    return result


def new_on_top(now: Picture | None, after: Picture | None) -> int:
    """How many rows "After" has on top that "Now" has not (a merge commit, a pack
    commit): "Now" leaves that many rows empty on top, so the same
    commits sit on the same line in both (owner, 2026-12-16). Below them both
    pictures list the same commits in the same order."""
    if now is None or after is None:
        return 0
    keys = {bead.key for bead in now.beads}
    count = 0
    for bead in after.beads:
        if bead.key in keys:
            break
        count += 1
    return count


def bars(picture: Picture) -> list[int]:
    """The rows whose commit is in both branches: a bar joins its two beads."""
    return [i for i, bead in enumerate(picture.beads) if bead.marks == (Mark.HAS, Mark.HAS)]


# ---------------------------------------------------------------------------
# In practice
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Practice:
    """The sentences and full lists under the table (M33): what the summary pills
    and the table do not say, why, and every item."""
    lines: tuple[str, ...]  # plain remarks
    lists: tuple[tuple[str, tuple[str, ...]], ...] = ()  # (title, every item)


def practice(m: MergeInput, option: Option) -> Practice:
    """Under the table: what conflicts mean here (and every file), why a protected
    branch matters, how lost commits can still be found, that the group is all or
    nothing (and each project's line). Counts and messages are the
    table's; conflicts, protection and losses are also its summary pills."""
    lines: list[str] = []
    lists: list[tuple[str, tuple[str, ...]]] = []
    c, p = m.comparison, m.preview
    cur, choice = m.current, option.choice
    if choice is Choice.OVERWRITE:
        if c is not None and c.current_commits:
            lines.append(reflog_note())
        lines.append("Every file that is lost or replaced is listed before anything happens.")
    elif choice is Choice.PULL:
        remote = m.pull_from[0] if m.pull_from else "the remote"
        lines.append(f"The fetch asks {remote} for its branches first (only commit ids are sent to it). If "
                     f"{m.source} got commits meanwhile, they come too; if it can then no longer move "
                     f"forward, nothing is merged and this window opens again.")
    elif choice is not Choice.FORWARD and p is not None and p.conflicts:
        lines.append(f"They cannot be resolved without switching: switch to {cur} from the bar at the top, then "
                     "merge there." if m.on is not None else
                     "The merge will stop on them; you then resolve them in your editor, or abort.")
        lists.append(("Conflicts", tuple(p.conflicts)))
    if choice is Choice.PACK and c is not None and c.earlier:
        # M34: said, never silently left out; the dry run's files are the truth.
        earlier = [e for e in c.source_commits if e.oid in c.earlier]
        lines.append(f"Not counted: {plural(len(earlier), 'earlier commit')} of {m.source}, from before {cur} "
                     f"was last merged into it; their changes came with that merge or an earlier pack. "
                     "The files above are exactly what this pack brings.")
        lists.append((f"Earlier, not counted ({len(earlier)})", tuple(f"{e.short} {e.summary}" for e in earlier)))
    if m.protected and choice is not Choice.OVERWRITE:
        lines.append(f"{cur} is protected (safety.protected_branches): others who use it get these changes "
                     "with their next pull once you push.")
    if m.group is not None:
        lines.append(f"All or nothing: if Git fails in one project, {cur} goes back where it is now in every "
                     "project.")
        lists.append(("In each project", m.group.lines))
    return Practice(tuple(lines), tuple(lists))


# ---------------------------------------------------------------------------
# M33: "In practice" as a summary line and a table, one row per branch
# ---------------------------------------------------------------------------

class Tone(enum.Enum):
    """A summary pill's color and icon: never color alone (§4.11)."""
    OK = "object-select-symbolic"
    INFO = "dialog-information-symbolic"
    WARNING = "dialog-warning-symbolic"
    ERROR = "dialog-error-symbolic"


@dataclass(frozen=True)
class Fact:
    """One pill of the summary line above the table."""
    text: str
    tone: Tone


@dataclass(frozen=True)
class BranchRow:
    """One branch in the table: what its commits become.
    `message`: the prefill of an editable message (None: no field); `note`: a
    short remark under the commits (where the message is written). What follows
    a merge (switch, commit, push, delete, merge back) is a pipeline's step (M37
    S6, owner 2026-12-22: the "Then…" ticks went; the Push column too, its room
    went to the drawing)."""
    branch: str
    kind: BranchKind
    role: str  # "from" / "to"
    commits: str
    lost: bool = False  # commits leave this branch (overwrite): struck, error color
    message: str | None = None
    note: str | None = None


def summary_facts(m: MergeInput, option: Option) -> tuple[Fact, ...]:
    """The pills above the table (the file types come before them, as pills of their
    own): conflicts, the protected branch, what is lost, where you stay, all or
    nothing. Warnings and errors here are the window's warnings (Cancel default)."""
    c, p = m.comparison, m.preview
    cur, choice = m.current, option.choice
    facts: list[Fact] = []
    if choice in (Choice.FORWARD, Choice.PULL, Choice.OVERWRITE):
        facts.append(Fact("Nothing is combined: no conflicts", Tone.OK))
    if choice is Choice.PULL and m.pull_from is not None:
        facts.append(Fact(f"Fetches {m.pull_from[0]} first", Tone.INFO))
    elif p is not None and p.conflicts:
        facts.append(Fact(f"Conflicts expected in {plural(len(p.conflicts), 'file')}", Tone.WARNING))
    elif p is not None:
        facts.append(Fact("No conflicts expected", Tone.OK))
    if m.protected and choice is not Choice.OVERWRITE:
        facts.append(Fact(f"{cur} is a protected branch", Tone.WARNING))
    if choice is Choice.OVERWRITE:
        yours = c.current_commits if c else ()
        if yours:
            facts.append(Fact(f"{_count(yours, c)} lost from {cur}", Tone.ERROR))
        if m.dirty:
            facts.append(Fact(f"Uncommitted changes in {plural(m.dirty, 'file')} lost", Tone.ERROR))
    if m.on is not None:
        facts.append(Fact(f"You stay on {m.on}, your files untouched", Tone.INFO))
    if m.group is not None:
        facts.append(Fact(f"All or nothing in {plural(len(m.group.merging or m.group.having), 'project')}",
                          Tone.INFO))
    return tuple(facts)


def pack_message(m: MergeInput) -> str:
    """The suggested message of a pack commit (owner, 2026-12-21: the sum of the
    messages, and a title that says what is inside: GitHub and `git log --oneline`
    show only the first line). Title: the one commit's, or every title joined by
    "; ", however long (owner: as the packs written by hand). Then every
    whole message, oldest first, each once (a group commit has the same one in
    every project), without `Group-Commit:` lines (Undo would take the pack for
    that group commit). Only the commits the pack counts (M34).

    Nothing said twice (owner, 2026-12-21, a pack of a branch holding an earlier
    pack and its merge back): merge commits say no work of their own ("Merge
    branch 'develop' into develop_local") and are left out; a paragraph already
    said is not repeated, nor an earlier pack's title made of titles already said
    ("a; b; c", "a (+ 2 more)")."""
    c = m.comparison
    commits = tuple(e for e in reversed(packed(c)) if not e.is_merge) if c is not None else ()
    whole = dict(c.messages) if c is not None else {}
    texts: list[str] = []
    said: list[str] = []  # paragraphs, in order
    for e in commits:
        text = without_trailer(whole.get(e.oid) or e.summary)
        fresh = [p for p in _paragraphs(text) if p not in said and not _titles_of(p, said)]
        if fresh:
            said += fresh
            texts.append("\n\n".join(fresh))
    if not texts:
        return f"Squash {m.source} into {m.current}"
    if len(texts) == 1:
        return texts[0]
    # Every title, however long (owner, 2026-12-21: as the owner's own pack titles;
    # "a (+ 5 more)" hid what is inside).
    title = "; ".join(dict.fromkeys(text.split("\n", 1)[0].strip() for text in texts))
    return "\n\n".join([title, *texts])


def _paragraphs(text: str) -> list[str]:
    """A message's paragraphs (separated by blank lines), trimmed, none empty."""
    blocks, current = [], []
    for line in text.splitlines():
        if line.strip():
            current.append(line.rstrip())
        elif current:
            blocks.append("\n".join(current))
            current = []
    if current:
        blocks.append("\n".join(current))
    return blocks


def _titles_of(paragraph: str, said: list[str]) -> bool:
    """`paragraph` is an earlier pack's title made only of titles already said:
    "a; b; c", or "a (+ n more)" (pack_message's own forms)."""
    if "\n" in paragraph:
        return False
    titles = {p.split("\n", 1)[0] for p in said}
    more = paragraph.rpartition(" (+ ")
    if more[1] and more[2].endswith(" more)") and more[2][:-6].isdigit():
        return more[0] in titles
    parts = paragraph.split("; ")
    return len(parts) > 1 and all(part in titles for part in parts)


def table_rows(m: MergeInput, option: Option) -> tuple[BranchRow, BranchRow]:
    """The two rows of the table, (from, to), for the choice shown."""
    c = m.comparison
    cur, src, choice = m.current, m.source, option.choice
    n_theirs = _count(c.source_commits if c else (), c)
    target_kind = BranchKind.LOCAL if m.on is not None else BranchKind.CURRENT

    # -- the source: never changed by the merge
    source = BranchRow(src, m.source_kind, "from", "unchanged")

    # -- the destination: what it gets, its message
    message, note = None, None
    lost = False
    if choice is Choice.FORWARD:
        commits = f"+{n_theirs}, moves forward"
    elif choice is Choice.PULL:
        commits = f"+{n_theirs} and any newer ones the fetch brings, moves forward"
    elif choice is Choice.TIE:
        commits = f"+{n_theirs}, +1 merge commit"
        message = default_merge_message(src, cur, m.source_kind is BranchKind.REMOTE)
    elif choice is Choice.PACK:
        commits = f"+1 new commit with the changes of {_count(packed(c), c) if c else n_theirs}"
        if c is not None and c.earlier:
            commits += f" (since {cur} was last merged into {src})"
        message = pack_message(m)
        if m.on is None:  # a pack into the branch you are on: only staged until the commit
            note = "The changes are staged and this message goes to Workspace, where you commit them."
    else:
        yours = c.current_commits if c else ()
        commits = f"becomes {src}" + (f"; −{_count(yours, c)} of its own" if yours else "")
        lost = bool(yours)

    target = BranchRow(cur, target_kind, "to", commits, lost, message, note)
    return source, target


# ---------------------------------------------------------------------------
# Group mode: the projects as one repository
# ---------------------------------------------------------------------------

GROUP_FORK = "group:fork"


def _project_commit(label: str, commit: CompareCommit) -> CompareCommit:
    """A project's commit in the group's picture: its key holds the project (the same
    id can be in two projects), its title starts with it."""
    return replace(commit, oid=f"{label}:{commit.oid}", summary=f"{label}: {commit.summary}")


def group_view(per_project, truncated: bool) -> BranchComparison | None:
    """Every project's comparison as one (`per_project`: (label, BranchComparison)):
    both sides' commits of all projects by date, one fork bead standing for the
    common ancestor of each project. None without any project compared."""
    if not per_project:
        return None
    side = lambda name: tuple(sorted(  # noqa: E731
        (_project_commit(label, c) for label, comparison in per_project for c in getattr(comparison, name)),
        key=lambda c: c.when, reverse=True))
    based = any(comparison.base is not None for _label, comparison in per_project)
    fork = LogEntry(GROUP_FORK, "", "Where the branches part, in each project", "", 0) if based else None
    # M34: each project's earlier commits, with the project in their keys.
    keyed = lambda name: frozenset(  # noqa: E731
        f"{label}:{oid}" for label, comparison in per_project for oid in getattr(comparison, name))
    earlier, brought = keyed("earlier"), keyed("brought_in")
    messages = tuple((f"{label}:{oid}", text) for label, comparison in per_project
                     for oid, text in comparison.messages)  # the keys of _project_commit
    return BranchComparison(per_project[0][1].source, "", side("source_commits"), side("current_commits"),
                            fork, None, truncated, common=(fork,) if fork else (), common_more=bool(fork),
                            brought_in=brought, earlier=earlier, messages=messages)


def group_preview(source: str, previews) -> MergePreview | None:
    """Every project's dry run as one (`previews`: (label, MergePreview)): up to date
    when every project is, a fast-forward when every project bringing something
    can; files and conflicts named with their project."""
    if not previews:
        return None
    return MergePreview(
        source,
        tuple(c for _label, p in previews for c in p.commits),
        tuple(replace(f, path=f"{label}/{f.path}") for label, p in previews for f in p.files),
        all(p.up_to_date for _label, p in previews),
        all(p.fast_forward or p.up_to_date for _label, p in previews),
        tuple(f"{label}: {path}" for label, p in previews for path in p.conflicts),
        any(p.truncated for _label, p in previews))


def group_facts(projects: int, source: str, previews, missing, problems,
                blocked: dict[str, str]) -> GroupFacts:
    """What happens in each project, one line each: what it brings, already up to
    date (skipped), conflicts, no such branch (skipped), dry run failed, or why no
    merge can start there. `previews`: (label, MergePreview) of the projects that
    have `source`; `missing`: labels without it; `problems`: (label, why) of failed
    dry runs; `blocked`: label → merge.merge_blocked reason."""
    lines: list[str] = []
    for label, p in previews:
        if p.up_to_date:
            lines.append(f"{label}: already up to date, skipped")
            continue
        text = f"{label}: {'more than ' if p.truncated else ''}{plural(len(p.commits), 'incoming commit')}"
        if p.conflicts:
            text += f", conflicts expected in {', '.join(p.conflicts)}"
        elif p.fast_forward:
            text += ", moves forward"
        if label in blocked:
            text += f"; {blocked[label]}"
        lines.append(text)
    lines += [f"{label}: no branch {source}, skipped" for label in missing]
    lines += [f"{label}: the dry run did not finish ({why})" for label, why in problems]
    return GroupFacts(
        projects,
        tuple(label for label, p in previews if not p.up_to_date),
        tuple(label for label, _p in previews) + tuple(label for label, _w in problems),
        tuple(lines),
        tuple(f"{label}: {path}" for label, p in previews for path in p.conflicts),
        tuple(f"{label}: {why}" for label, why in problems))
