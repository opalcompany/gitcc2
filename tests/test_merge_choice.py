"""The one "Merge…" window, pure part (M31 S1, widgets/merge_choice.py): the
choices and their reasons, the "Now" / "After" drawings, the lines "In practice"."""

from __future__ import annotations

from dataclasses import replace

from conftest import SRC, method_body
from gitcc.git.models import BranchComparison, CompareCommit, LogEntry, MergePreview
from gitcc.git.repo import MAX_OUTGOING
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.merge_choice import (
    PACK_KEY,
    SHOWN,
    TIE_KEY,
    Choice,
    GroupFacts,
    Look,
    MergeInput,
    FROM,
    TO,
    Mark,
    Then,
    Tick,
    after_picture,
    GROUP_FORK,
    bars,
    lines,
    where,
    group_facts,
    group_preview,
    group_view,
    now_picture,
    options,
    practice,
    preselect,
)

BASE = LogEntry("b" * 40, "bbbbbbb", "Shared start", "Ann", 100)
OLDER = LogEntry("a" * 40, "aaaaaaa", "Older shared", "Ann", 50)


def commit(name: str, when: int) -> CompareCommit:
    oid = (name * 40)[:40]
    return CompareCommit(oid, oid[:7], f"Commit {name}", "Ann", when, committed=when)


def comparison(theirs=("t1",), yours=(), base=BASE, truncated=False) -> BranchComparison:
    """`theirs` / `yours`: names, newest first; dates go down from 1000."""
    side = lambda names, start: tuple(commit(n, start - 10 * i) for i, n in enumerate(names))  # noqa: E731
    return BranchComparison("origin/develop", "f" * 40, side(theirs, 1000), side(yours, 995), base,
                            None, truncated, common=(BASE, OLDER) if base else (), common_more=True)


def preview(up_to_date=False, fast_forward=False, conflicts=()) -> MergePreview:
    return MergePreview("origin/develop", (), (), up_to_date, fast_forward, tuple(conflicts))


def merge_input(c=None, p=None, **kw) -> MergeInput:
    c = c if c is not None else comparison()
    p = p if p is not None else preview(fast_forward=not c.current_commits)
    return MergeInput("develop", "origin/develop", kw.pop("kind", BranchKind.REMOTE), c, p, **kw)


def by_choice(m: MergeInput):
    return {o.choice: o for o in options(m)}


def test_forward_only_when_the_branch_has_nothing_of_its_own():
    """Moving forward is offered only when it is what git would do (--ff-only
    succeeds); otherwise it stays in sight, grey, saying why, and the simplest
    possible choice (tie them together) is preselected instead."""
    m = merge_input(comparison(("t1", "t2")))
    assert by_choice(m)[Choice.FORWARD].possible
    assert preselect(options(m)) is Choice.FORWARD
    # A merge commit where moving forward would do: its extra commit is said (was ff_hint).
    assert "moving forward would do without that extra commit" in by_choice(m)[Choice.TIE].history

    m = merge_input(comparison(("t1",), ("y1", "y2")))
    forward = by_choice(m)[Choice.FORWARD]
    assert not forward.possible and "2 commits of its own" in forward.why_not
    assert preselect(options(m)) is Choice.TIE


def test_every_choice_is_listed_with_its_reason_when_impossible():
    """The four choices always appear, in the same order; an impossible one says
    why in words (up to date, uncommitted changes, a local branch cannot
    overwrite), never just disappears."""
    m = merge_input(p=preview(up_to_date=True), overwrite_refused="Only a remote branch can overwrite it.")
    opts = options(m)
    assert [o.choice for o in opts] == [Choice.FORWARD, Choice.TIE, Choice.PACK, Choice.OVERWRITE]
    for option in opts[:3]:
        assert not option.possible and "already has every commit" in option.why_not
    assert opts[3].why_not == "Only a remote branch can overwrite it."

    blocked = "Your working tree has uncommitted changes."
    m = merge_input(blocked=blocked)
    assert all(o.why_not == blocked for o in options(m)[:3])

    waiting = merge_input(p=None)
    waiting = replace(waiting, preview=None, preview_error="git failed")
    assert "git failed" in by_choice(waiting)[Choice.TIE].why_not


def test_overwrite_is_never_preselected():
    """Throwing work away is never the default: when it is the only possible
    choice, nothing is preselected and its button is the destructive one."""
    m = merge_input(comparison((), ("y1",)), preview(up_to_date=True))
    opts = options(m)
    overwrite = opts[3]
    assert overwrite.possible and overwrite.destructive
    assert preselect(opts) is None


def test_overwrite_refused_when_nothing_would_change():
    """A branch already exactly its remote branch, without uncommitted changes,
    has nothing to overwrite: said, not offered."""
    m = merge_input(comparison((), ()), preview(up_to_date=True))
    assert "already exactly" in by_choice(m)[Choice.OVERWRITE].why_not
    assert by_choice(replace(m, dirty=2))[Choice.OVERWRITE].possible


def test_commands_are_the_exact_ones_with_full_ref_names():
    """The command shown is the one Repo.merge runs: the full ref name (a tag or
    local branch called origin/develop never wins, CLAUDE.md §3), the mode's own
    option, and the overwrite resets to the id compared, not to a name."""
    o = by_choice(merge_input())
    assert o[Choice.FORWARD].command[-3:] == ("--no-overwrite-ignore", "--end-of-options",
                                              "refs/remotes/origin/develop")
    assert "--ff-only" in o[Choice.FORWARD].command
    assert "--no-ff" in o[Choice.TIE].command
    assert "--squash" in o[Choice.PACK].command
    assert o[Choice.OVERWRITE].command == ("git", "reset", "--hard", "f" * 40)
    local = by_choice(merge_input(kind=BranchKind.LOCAL))
    assert local[Choice.TIE].command[-1] == "refs/heads/origin/develop"


def test_conflicts_make_the_merge_choices_risky_and_are_listed():
    """Predicted conflicts: the button says "anyway", a warning pill names how many
    files (Cancel becomes the default in the window), and every one is listed
    under the table with what happens."""
    from gitcc.widgets.merge_choice import Tone, summary_facts

    m = merge_input(comparison(("t1",), ("y1",)), preview(conflicts=("a.py", "b.py")))
    tie = by_choice(m)[Choice.TIE]
    assert tie.risky and tie.button == "Merge anyway"
    assert by_choice(m)[Choice.PACK].button == "Squash anyway"
    assert any("2 files" in f.text and f.tone is Tone.WARNING for f in summary_facts(m, tie))
    result = practice(m, tie)
    assert ("Conflicts", ("a.py", "b.py")) in result.lists
    assert any("The merge will stop" in line for line in result.lines)


HAS, NO, LOST = Mark.HAS, Mark.NONE, Mark.LOST


def test_now_draws_each_branch_in_its_column():
    """"Now" (owner, 2026-12-16): from on the left, to on the right; one row per
    commit, newest first by date across both; a bead in the column of each branch
    that holds it: the source's own commits left, the destination's right, the
    shared history (the fork first) in both."""
    m = merge_input(comparison(("t1", "t2"), ("y1",)))
    picture = now_picture(m)
    beads = {b.key: b for b in picture.beads}
    keys = [b.key for b in picture.beads]
    t1, t2, y1 = commit("t1", 0).oid, commit("t2", 0).oid, commit("y1", 0).oid
    assert keys == [t1, y1, t2, BASE.oid, OLDER.oid]  # 1000, 995, 990, then shared
    assert picture.lanes == ("origin/develop", "develop")  # (from, to)
    assert beads[t1].marks == (HAS, NO) and beads[t1].look is Look.THEIRS
    assert beads[y1].marks == (NO, HAS) and beads[y1].look is Look.YOURS
    assert beads[BASE.oid].marks == (HAS, HAS) and beads[BASE.oid].look is Look.SHARED
    assert beads[OLDER.oid].tail and picture.here == TO


def test_after_keeps_every_commit_recognisable():
    """The same commit has the same key in "Now" and "After" (pointing at one
    lights up the other); a new commit names the commits it stands for, which
    are all in "Now"."""
    m = merge_input(comparison(("t1", "t2"), ("y1",)))
    now = {b.key for b in now_picture(m).beads}
    for choice in Choice:
        for bead in after_picture(m, choice).beads:
            assert set(bead.links) <= now or bead.key in (TIE_KEY, PACK_KEY), (choice, bead)
            if bead.key in (TIE_KEY, PACK_KEY) and bead.same:
                assert set(bead.same) <= now


def test_after_shows_what_each_choice_makes():
    """Commits that come into the destination show in its column too (owner,
    2026-12-16). Tie: a new merge commit in the destination, the source's commits
    now in both. Pack: one new commit in the destination standing for the source's
    commits, which stay in the source only. Overwrite: the destination's own
    commits struck through there, the source's in both. Forward: the source's
    commits in both."""
    m = merge_input(comparison(("t1", "t2"), ("y1",)))
    t1, t2, y1 = commit("t1", 0).oid, commit("t2", 0).oid, commit("y1", 0).oid

    tie = {b.key: b for b in after_picture(m, Choice.TIE).beads}
    assert after_picture(m, Choice.TIE).beads[0].key == TIE_KEY and tie[TIE_KEY].marks == (NO, HAS)
    assert tie[t1].marks == (HAS, HAS) and tie[y1].marks == (NO, HAS)

    pack = after_picture(m, Choice.PACK)
    beads = {b.key: b for b in pack.beads}
    assert pack.beads[0].look is Look.PACK and pack.beads[0].marks == (NO, HAS)
    assert set(pack.beads[0].same) == {t1, t2} and beads[t1].marks == (HAS, NO)

    over = {b.key: b for b in after_picture(m, Choice.OVERWRITE).beads}
    assert over[y1].marks == (NO, LOST) and over[y1].lost and over[t1].marks == (HAS, HAS)

    f = merge_input(comparison(("t1",)))
    forward = after_picture(f, Choice.FORWARD).beads
    assert forward[0].key == t1 and forward[0].marks == (HAS, HAS)


def test_long_sides_draw_the_newest_and_count_the_rest():
    """A side with many commits draws the newest five and one "+ n earlier" row
    right under them, in the same column, before the fork: the drawing stays
    readable, nothing is hidden without being counted."""
    names = tuple(f"t{i}" for i in range(SHOWN + 3))
    picture = now_picture(merge_input(comparison(names)))
    beads = picture.beads
    theirs = [b for b in beads if b.marks == (HAS, NO)]
    assert len(theirs) == SHOWN + 1
    earlier = theirs[-1]
    assert earlier.look is Look.EARLIER and earlier.title == "+ 3 earlier"
    assert beads[beads.index(earlier) + 1].key == BASE.oid
    # In both columns after a fast-forward, it keeps its key: still linked to "Now".
    after = {b.key: b for b in after_picture(merge_input(comparison(names)), Choice.FORWARD).beads}
    assert after[earlier.key].marks == (HAS, HAS)


def test_more_than_only_on_a_side_that_hit_the_limit():
    """`truncated` is for the whole comparison: a short side keeps its exact count;
    only the side that stopped at the limit says "more than"."""
    capped = tuple(commit("x", 1000 - i) for i in range(MAX_OUTGOING))
    c = replace(comparison(("t1",), ()), current_commits=capped, truncated=True)
    m = merge_input(c, preview())
    forward = by_choice(m)[Choice.FORWARD]
    assert "the 1 commit of" in forward.history
    assert f"more than {MAX_OUTGOING} commits" in forward.why_not


def test_push_to_share_said_only_when_it_can_be_counted():
    """The push cell counts ("↑ 3 to origin/develop") only when the source is the
    band's remote branch (the count is then exact); elsewhere the Push page
    counts, never a number that could be wrong."""
    from gitcc.widgets.merge_choice import table_rows

    m = merge_input(comparison(("t1",), ("y1", "y2")), compare_ref="origin/develop")
    assert table_rows(m, by_choice(m)[Choice.TIE])[1].push == "↑ 3 to origin/develop"
    assert table_rows(m, by_choice(m)[Choice.PACK])[1].push == "↑ 3 to origin/develop, once committed"
    f = merge_input(comparison(("t1",)), compare_ref="origin/develop")
    assert "in step" in table_rows(f, by_choice(f)[Choice.FORWARD])[1].push.lower()
    other = replace(m, compare_ref="nas/develop")
    assert table_rows(other, by_choice(other)[Choice.TIE])[1].push == "Counted on the Push page"
    capped = merge_input(comparison(tuple(f"t{i}" for i in range(MAX_OUTGOING)), ("y1",), truncated=True),
                         compare_ref="origin/develop")
    assert table_rows(capped, by_choice(capped)[Choice.TIE])[1].push == "Counted on the Push page"


def test_overwrite_warns_about_everything_it_throws_away():
    """Overwrite: the commits only here and the uncommitted changes are error pills
    (Cancel the default), with the reflog note under the table; a protected
    branch is a warning pill, explained under the table, for the merge choices."""
    from gitcc.widgets.merge_choice import Tone, summary_facts

    m = merge_input(comparison(("t1",), ("y1",)), dirty=2, protected=True)
    overwrite = by_choice(m)[Choice.OVERWRITE]
    pills = {f.text: f.tone for f in summary_facts(m, overwrite)}
    assert pills["1 commit lost from develop"] is Tone.ERROR
    assert pills["Uncommitted changes in 2 files lost"] is Tone.ERROR
    assert "develop is a protected branch" not in pills  # becoming the remote branch shares nothing
    assert any("reflog" in line for line in practice(m, overwrite).lines)
    tie = by_choice(m)[Choice.TIE]
    assert {f.text: f.tone for f in summary_facts(m, tie)}["develop is a protected branch"] is Tone.WARNING
    assert any("protected" in line for line in practice(m, tie).lines)


def test_each_column_is_one_line_and_shared_commits_have_a_bar():
    """Each column's beads are joined top to bottom (the branch's commits by date);
    a commit in both branches has a bar between its two beads; lines toward lost
    commits are dashed. Rows now: t1 0, y1 1, t2 2, base 3, older 4."""
    m = merge_input(comparison(("t1", "t2"), ("y1",)))
    now = now_picture(m)
    assert [(line.lane, line.top, line.bottom) for line in lines(now)] == [
        (FROM, 0, 2), (FROM, 2, 3), (FROM, 3, 4), (TO, 1, 3), (TO, 3, 4)]
    assert bars(now) == [3, 4]
    tie = after_picture(m, Choice.TIE)  # merge commit 0, t1 1, y1 2, t2 3, base 4, older 5
    assert [(line.top, line.bottom) for line in lines(tie) if line.lane == TO][:3] == [(0, 1), (1, 2), (2, 3)]
    assert bars(tie) == [1, 3, 4, 5]
    over = after_picture(m, Choice.OVERWRITE)
    assert any(line.dashed and line.lane == TO for line in lines(over))
    assert not any(line.dashed for line in lines(now))


def _source(name: str) -> str:
    return (SRC / "widgets" / name).read_text(encoding="utf-8")


# --- M33: summary pills and the table per branch ---------------------------------


def test_merge_window_shows_pills_and_a_table_per_branch():
    """M33 (owner, 2026-12-16): "In practice" is the summary pills (each with its
    tone's icon; only warnings and errors colored, a dry run never success green)
    and a table with one row per branch (chip, Commits, Push, Afterwards); lost
    commits struck through and said; a message field where a commit is made here,
    one per choice so what is typed stays; the ticks only report what opens
    afterwards; the command folded."""
    window = _source("merge_window.py")
    assert 'pill.append(Gtk.Image(icon_name=tone.value))' in window
    assert 'Tone.OK: ()' in window and '"success"' not in window
    assert 'COLUMNS = ("Commits", "Push", "Afterwards")' in window
    assert "for index, row in enumerate(rows, start=1):" in window
    assert "Pango.attr_strikethrough_new(True)" in window and '[f"{row.commits} (lost)"]' in window
    assert "commits.append(self._message_field(option.choice, row.message))" in window
    assert "frame = self._message_frames.get(choice)" in window
    assert "def then(self) -> frozenset[Then]:" in window
    assert 'Gtk.Expander(label="Command" if len(commands) == 1' in window
    css = (SRC / "widgets" / "branch_css.py").read_text(encoding="utf-8")
    assert ".gitcc-pill.error {" in css and ".gitcc-merge-table {" in css
    # The three columns share the room (owner, 2026-12-16: Commits took it all):
    # every cell expands, every text wraps at the same width.
    table = window[window.index("def _table("):]
    table = table[:table.index("def _set_tone(")]  # _table and _then_tick
    assert table.count("max_width_chars=CELL_CHARS") == 5  # commits, note, push, tick, its reason
    assert table.count("hexpand=True") >= 4  # commits box, push, "—", tick


def test_summary_pills_say_conflicts_protection_and_losses_with_a_tone():
    """The summary line: no conflicts in the OK tone, predicted ones and a
    protected branch as warnings, what an overwrite throws away as errors; each
    pill has its tone (icon and color), never color alone."""
    from gitcc.widgets.merge_choice import Tone, summary_facts

    clean = merge_input(comparison(("t1",), ("y1",)), preview(), protected=True)
    facts = summary_facts(clean, by_choice(clean)[Choice.TIE])
    assert ("No conflicts expected", Tone.OK) in [(f.text, f.tone) for f in facts]
    assert ("develop is a protected branch", Tone.WARNING) in [(f.text, f.tone) for f in facts]

    risky = merge_input(comparison(("t1",), ("y1",)), preview(conflicts=("a.py", "b.py")))
    assert summary_facts(risky, by_choice(risky)[Choice.TIE])[0].tone is Tone.WARNING

    lossy = merge_input(comparison(("t1",), ("y1", "y2")), preview(), dirty=3)
    texts = {f.text: f.tone for f in summary_facts(lossy, by_choice(lossy)[Choice.OVERWRITE])}
    assert texts["2 commits lost from develop"] is Tone.ERROR
    assert texts["Uncommitted changes in 3 files lost"] is Tone.ERROR


def test_table_has_one_row_per_branch_with_what_each_gets():
    """Two rows, from and to: the source is never changed by a merge; the
    destination says what it gets in each way (moves forward, merge commit, one
    new commit, becomes the source with its own commits struck)."""
    from gitcc.widgets.merge_choice import table_rows

    ahead = merge_input(comparison(("t1", "t2")))
    source, target = table_rows(ahead, by_choice(ahead)[Choice.FORWARD])
    assert (source.role, source.branch, source.commits) == ("from", "origin/develop", "unchanged")
    assert (target.role, target.branch, target.commits) == ("to", "develop", "+2 commits, moves forward")

    apart = merge_input(comparison(("t1",), ("y1",)), preview())
    rows = {choice: table_rows(apart, by_choice(apart)[choice])[1] for choice in Choice}
    assert rows[Choice.TIE].commits == "+1 commit, +1 merge commit"
    assert rows[Choice.PACK].commits.startswith("+1 new commit")
    assert rows[Choice.OVERWRITE].commits == "becomes origin/develop; −1 commit of its own"
    assert rows[Choice.OVERWRITE].lost and not rows[Choice.TIE].lost


def test_messages_are_editable_where_a_commit_is_made_here():
    """The merge commit's message is prefilled with git's own and editable; a pack
    has its message in the window too: into a branch you are not on it is the new
    commit's, into the current branch it goes to Workspace and to "Then commit"
    (owner, 2026-12-16), as the note says."""
    from gitcc.widgets.merge_choice import table_rows

    m = merge_input(comparison(("t1",), ("y1",)), preview())
    tie = table_rows(m, by_choice(m)[Choice.TIE])[1]
    assert tie.message == "Merge remote-tracking branch 'origin/develop' into develop"
    pack = table_rows(m, by_choice(m)[Choice.PACK])[1]
    assert pack.message.startswith("Squash origin/develop into develop")
    assert "Workspace" in pack.note and "Then commit" in pack.note
    away = elsewhere(comparison(("t1",), ("y1",)), preview())
    assert table_rows(away, by_choice(away)[Choice.PACK])[1].message.startswith("Squash origin/develop into develop")
    assert table_rows(m, by_choice(m)[Choice.FORWARD])[1].message is None


def test_push_cell_counts_only_when_exact_and_never_pushes():
    """The push cell counts what is left to push only when the source is the
    selected remote branch; otherwise the Push page counts; a destination you are
    not on cannot be pushed (switch first). The tick only opens the Push page, and
    is not offered when there is nothing to push; for a destination you are not on
    it needs "Then switch" (only the branch you are on is pushed)."""
    from gitcc.widgets.merge_choice import Then, table_rows

    m = merge_input(comparison(("t1",), ("y1",)), preview(), compare_ref="origin/develop")
    tie = table_rows(m, by_choice(m)[Choice.TIE])[1]
    assert tie.push == "↑ 2 to origin/develop" and [t.then for t in tie.ticks] == [Then.PUSH_PAGE]
    forward = merge_input(comparison(("t1",)), compare_ref="origin/develop")
    row = table_rows(forward, by_choice(forward)[Choice.FORWARD])[1]
    assert row.push == "In step with origin/develop: nothing to push" and row.ticks == ()
    other = merge_input(comparison(("t1",), ("y1",)), preview())
    assert table_rows(other, by_choice(other)[Choice.TIE])[1].push == "Counted on the Push page"
    away = elsewhere(comparison(("t1",), ("y1",)), preview())
    row = table_rows(away, by_choice(away)[Choice.TIE])[1]
    assert "switch to develop first" in row.push
    assert row.tick(Then.PUSH_PAGE).needs is Then.SWITCH and "Then switch to develop" in row.tick(Then.PUSH_PAGE).needs_why


def test_delete_source_offered_for_a_local_source_never_with_the_overwrite():
    """"Then delete <source>…" for a local source, never with the overwrite or for
    a remote branch ("—": a remote branch goes only with its local one); it only
    opens the usual Delete dialog afterwards."""
    from gitcc.widgets.merge_choice import Then, table_rows

    local = merge_input(comparison(("t1",), ("y1",)), preview(), kind=BranchKind.LOCAL)
    source = table_rows(local, by_choice(local)[Choice.TIE])[0]
    assert source.ticks == (Tick(Then.DELETE_SOURCE, "Then delete origin/develop…"),)
    assert table_rows(local, by_choice(local)[Choice.OVERWRITE])[0].ticks == ()
    remote = merge_input(comparison(("t1",), ("y1",)), preview())
    assert table_rows(remote, by_choice(remote)[Choice.TIE])[0].ticks == ()
    away = replace(local, on="feature", target_oid="d" * 40)
    tick = table_rows(away, by_choice(away)[Choice.PACK])[0].tick(Then.DELETE_SOURCE)
    assert tick.why_not is None and tick.needs is None  # committed at once


def test_delete_source_greyed_with_its_reason():
    """Owner, 2026-12-16: a tick that cannot be offered is shown grey with why,
    never hidden: a protected source; after a pack into the current branch the
    delete waits for "Then commit" (only staged until then: the source would go
    before its changes are committed)."""
    from gitcc.widgets.merge_choice import Then, table_rows

    protected = merge_input(comparison(("t1",), ("y1",)), preview(), kind=BranchKind.LOCAL, source_protected=True)
    tick = table_rows(protected, by_choice(protected)[Choice.TIE])[0].tick(Then.DELETE_SOURCE)
    assert "protected branch" in tick.why_not and tick.label == "Then delete origin/develop…"
    local = merge_input(comparison(("t1",), ("y1",)), preview(), kind=BranchKind.LOCAL)
    staged = table_rows(local, by_choice(local)[Choice.PACK])[0].tick(Then.DELETE_SOURCE)
    assert staged.why_not is None and staged.needs is Then.COMMIT and "only staged" in staged.needs_why


def test_pack_into_the_current_branch_offers_then_commit():
    """Owner, 2026-12-16: a pack into the branch you are on can be committed at
    once with the window's message ("Then commit", through the commit summary);
    no Push page tick there (the commit opens it when there is something to push);
    the delete runs only with the commit ticked (offered() drops it otherwise)."""
    from gitcc.widgets.merge_choice import Then, offered, table_rows

    m = merge_input(comparison(("t1",), ("y1",)), preview(), kind=BranchKind.LOCAL)
    rows = table_rows(m, by_choice(m)[Choice.PACK])
    assert [t.then for t in rows[1].ticks] == [Then.COMMIT]
    assert offered(rows, {Then.DELETE_SOURCE}) == frozenset()
    assert offered(rows, {Then.DELETE_SOURCE, Then.COMMIT}) == {Then.DELETE_SOURCE, Then.COMMIT}
    group = replace(m, group=GroupFacts(2, (), ("app", "lib"), ()))
    assert table_rows(group, by_choice(group)[Choice.PACK])[1].ticks[0].label == "Then commit in every project"


def test_merge_elsewhere_offers_then_switch():
    """Owner, 2026-12-16: after merging into a branch you are not on, "Then switch
    to <it>", and the Push page after it; grey with why with uncommitted changes
    (a switch would carry them). Group mode offers it too since 2026-12-16 (every
    project switches, all or nothing)."""
    from gitcc.widgets.merge_choice import Then, offered, table_rows

    away = elsewhere(comparison(("t1",), ("y1",)), preview())
    rows = table_rows(away, by_choice(away)[Choice.TIE])
    assert [t.then for t in rows[1].ticks] == [Then.SWITCH, Then.PUSH_PAGE]
    assert rows[1].tick(Then.SWITCH).label == "Then switch to develop" and rows[1].tick(Then.SWITCH).why_not is None
    assert offered(rows, {Then.PUSH_PAGE}) == frozenset()
    assert offered(rows, {Then.PUSH_PAGE, Then.SWITCH}) == {Then.PUSH_PAGE, Then.SWITCH}
    dirty = replace(away, dirty=1)
    tick = table_rows(dirty, by_choice(dirty)[Choice.TIE])[1].tick(Then.SWITCH)
    assert "uncommitted changes in 1 file" in tick.why_not
    assert offered(table_rows(dirty, by_choice(dirty)[Choice.TIE]), {Then.SWITCH}) == frozenset()
    group = replace(away, group=GroupFacts(2, (), ("app", "lib"), ()))
    assert table_rows(group, by_choice(group)[Choice.TIE])[1].tick(Then.SWITCH).why_not is None
    dirty_group = replace(group, dirty=3)
    assert "uncommitted changes in 3 files" in table_rows(
        dirty_group, by_choice(dirty_group)[Choice.TIE])[1].tick(Then.SWITCH).why_not


def test_squash_from_the_branch_you_are_on_offers_switch_and_delete():
    """The owner's case (2026-12-16): on develop_local, pack it into develop (not
    checked out). develop_local cannot be deleted while you are on it, so the tick
    switches to develop first, then opens Delete branch…; with uncommitted changes
    it is grey and says why (switching would carry them to develop); in group mode
    grey too (switch from the bar)."""
    from gitcc.widgets.merge_choice import Then, table_rows

    m = replace(merge_input(comparison(("t1",), ("y1",)), preview(), kind=BranchKind.LOCAL),
                source="develop_local", on="develop_local", target_oid="d" * 40)
    tick = table_rows(m, by_choice(m)[Choice.PACK])[0].tick(Then.SWITCH_AND_DELETE)
    assert tick.why_not is None and tick.label == "Then switch to develop and delete develop_local…"
    dirty = replace(m, dirty=2)
    grey = table_rows(dirty, by_choice(dirty)[Choice.PACK])[0].tick(Then.SWITCH_AND_DELETE)
    assert "uncommitted changes in 2 files" in grey.why_not and grey.label == tick.label  # the same tick, grey
    guarded = replace(m, source_protected=True)
    assert "protected branch" in table_rows(guarded, by_choice(guarded)[Choice.PACK])[0].tick(
        Then.SWITCH_AND_DELETE).why_not


def test_window_shows_a_grey_tick_with_its_reason():
    """The grey tick is insensitive, with its reason as a caption under it and as
    tooltip; one that needs another is grey with why until that one is on; "—"
    only when nothing applies; the window reports only what offered() keeps."""
    window = _source("merge_window.py")
    tick = window[window.index("def _then_tick("):window.index("def _set_tone(")]
    assert "button.set_sensitive(False)" in tick and "button.set_tooltip_text(tick.why_not)" in tick
    assert "reason.set_label(tick.why_not)" in tick
    assert "why = tick.blocked(on - {tick.then})" in tick
    assert "button.set_sensitive(why is None)" in tick and 'reason.set_label(why or "")' in tick
    assert "if not row.ticks:" in window
    assert "return offered(table_rows(self._input, option), {t for t, on in self._then.items() if on})" in window


def test_then_ticks_only_open_their_own_dialogs_after_success():
    """The "Afterwards" ticks run only after the merge fully succeeded (the
    merge returns True; conflicts, refusals and errors do not), once the
    one-action gate is free; the Push page is only opened and the source goes
    only through the usual Delete branch… dialog: the window never pushes or
    deletes by itself."""
    chosen = method_body("_on_merge_chosen")
    assert "after = (lambda: self._after_merge(facts, option, then, message)) if then else None" in chosen
    # One step after the other (merge_steps, owner 2026-12-16), each only after the
    # one before went through.
    step = method_body("_merge_step")
    assert 'self._stack.set_visible_child_name("push")' in step
    assert "self._run(self._confirm_delete_branch(facts.source, view, after=next_step))" in step
    assert "self._run(self._switch_after_merge(facts), then=next_step)" in step
    assert "push(" not in step and "delete_branch(" not in step.replace("_confirm_delete_branch(", "")
    # "Then commit": the usual summary, with the status read first; what follows
    # only after the commit succeeded.
    assert "self._confirm_commit(message, False, then=next_step, fresh=True, step=view)" in step
    # Switch first: uncommitted changes looked at again right before (a switch
    # would carry them); what follows only when it switched.
    both = method_body("_switch_after_merge")
    assert "state = await repo.refresh()" in both
    assert 'if (state.head.head or "a detached HEAD") != facts.on or dirty:' in both
    assert "return False" in both and both.rstrip().endswith("return True")
    assert "delete_branch(" not in both.replace("_confirm_delete_branch(", "")


def test_then_commit_puts_the_message_in_workspace_and_commits_through_the_summary():
    """A pack into the current branch: the window's message goes to Workspace
    (never over the user's own text); "Then commit" goes through the commit
    summary, and what follows runs only when the commit returned True."""
    assert "self._workspace_page.restore_message(message)" in method_body("_merge")
    assert "self._workspace_page.restore_message(message)" in method_body("_group_merge")
    summarize = method_body("_summarize_commit")
    assert "if fresh:" in summarize and "await repo.refresh()" in summarize
    assert "lambda: self._run(lambda: self._commit(message, amend), then=then)" in summarize
    commit = method_body("_commit")
    assert "return True" in commit and "return False" in commit
    assert "return True" in method_body("_group_commit") and "return False" in method_body("_group_commit")
    merge = method_body("_merge")
    assert "return False" in merge and "return True" in merge
    done = method_body("_task_done")
    assert "if then is not None and task.result():" in done
    assert done.index("self._end_action(kind, failed)") < done.index("then()")


def test_no_row_activated_handler_re_emits_activate():
    """A row-activated handler that emits the row's "activate" again loops forever
    (GTK answers with row-activated): clicking a choice's text in the "Merge…"
    window closed gitcc (owner, 2026-12-16). No widget does it; the window picks
    the row's choice directly."""
    for path in (SRC / "widgets").glob("*.py"):
        assert 'emit("activate")' not in path.read_text(encoding="utf-8"), path.name
    window = _source("merge_window.py")
    assert 'rows.connect("row-activated", self._on_row_activated)' in window
    assert "check.set_active(True)" in window[window.index("def _on_row_activated("):]


def test_merge_drawing_lanes_sit_under_their_names():
    """Each column's beads are drawn under the middle of its name (the branch chip,
    or "<from> deleted"), read from where GTK placed it, never at a fixed distance
    that leaves them beside the names (owner, 2026-12-16); the drawing widens to
    hold them. From on the left, to on the right, each under its word."""
    drawing = _source("merge_drawing.py")
    assert "ok, bounds = widget.compute_bounds(self._area)" in drawing
    assert "return bounds.get_x() + bounds.get_width() / 2" in drawing
    assert "self._lane_xs = {lane: self._lane_x(lane) for lane in (FROM, TO)}" in drawing
    assert "return self._lane_xs.get(lane, MARGIN + lane * LANE), (row + self._offset) * ROW + ROW / 2" in drawing
    assert 'for lane, word, name in ((FROM, "from", source), (TO, "to", target)):' in drawing
    assert "self._lane_widgets[lane] = widget" in drawing
    assert "@staticmethod\n    def _point(" not in drawing


def test_merge_window_only_reports_the_choice():
    """The window decides nothing and runs nothing (S3 wires it): no git, no Repo;
    the action button emits the chosen option only when it is possible, then
    closes. It is modal over the main window and Esc closes it (nothing done)."""
    window = _source("merge_window.py")
    assert "Repo" not in window and ".git(" not in window and "background" not in window
    assert "modal=True, transient_for=main_window" in window
    assert '"Escape"' in window and '"window.close"' in window
    action = window[window.index("def _on_action("):]
    assert "if option is None or not option.possible or (self._needs_message and not self.message):" in action
    assert action.index('self.emit("chosen", option)') < action.index("self.close()")


def test_merge_window_cancels_by_default_when_warned():
    """With a warning (conflicts, protected branch, work thrown away) Enter
    cancels, as in every summary (CLAUDE.md §3); the action that throws work away
    or stops on conflicts is red. The focus is set once, when the window opens,
    never taken away from a choice the user is moving through."""
    window = _source("merge_window.py")
    tone = window[window.index("def _set_tone("):window.index("def _fill_commits(")]
    assert "self._cancel if (warned or danger or not self._action.get_sensitive()) else self._action" in tone
    assert '"destructive-action" if danger else "suggested-action"' in tone
    assert "if not self._focused:" in tone
    assert "warned = any(f.tone in (Tone.WARNING, Tone.ERROR) for f in facts)" in window
    assert "self._set_tone(option.destructive or option.risky, warned)" in window


def test_merge_window_shows_every_commit_and_every_reason():
    """The pictures draw the newest commits only: every commit of both sides is in
    the "Every commit" list (never "… and n more", §4.16); an impossible choice
    shows its reason instead of what it does."""
    window = _source("merge_window.py")
    assert 'Gtk.Expander(label="Every commit"' in window
    assert "[f\"{e.short} {e.summary}\" for e in commits]" in window
    assert "[option.why_not or \"\", option.history]" in window
    assert "self._checks[option.choice].set_sensitive(option.possible)" in window


def test_merge_drawing_never_says_it_by_color_alone():
    """Lost commits are struck through, the bead and the title, not only red; the
    titles are real labels (readable, screen readers); colors come from the
    configuration and follow dark mode (§4.11)."""
    drawing = _source("merge_drawing.py")
    assert "Pango.attr_strikethrough_new(True)" in drawing
    assert 'f"{bead.title} ({place})" if place else bead.title' in drawing
    assert "cfg.color(self._target_kind.key, dark)" in drawing and "cfg.color(self._kind.key, dark)" in drawing
    assert '"notify::dark"' in drawing
    assert "Gtk.Label(label=bead.title" in drawing


def test_every_row_says_its_columns_in_words():
    """Where a commit is, in words for screen readers and tooltips: in both, only
    in one, lost from one (never by place or color alone)."""
    m = merge_input(comparison(("t1",), ("y1",)), preview())
    over = after_picture(m, Choice.OVERWRITE)
    beads = {b.key: b for b in over.beads}
    assert where(over, beads[commit("t1", 0).oid]) == "in origin/develop and develop"
    assert where(over, beads[commit("y1", 0).oid]) == "lost from develop"
    now = now_picture(m)
    assert where(now, next(b for b in now.beads if b.key == commit("y1", 0).oid)) == "only in develop"


def test_now_moves_down_by_the_new_commits_of_after():
    """Owner, 2026-12-16: the same commits on the same line in both pictures. "Now"
    leaves as many empty rows on top as "After" has new commits there (a merge
    commit 1, a pack 1, a pack with a merge back 2, a fast-forward 0); below them
    both pictures list the same commits in the same order."""
    from gitcc.widgets.merge_choice import new_on_top

    m = _owner_case()
    now = now_picture(m)
    assert new_on_top(now, after_picture(m, Choice.TIE)) == 1
    assert new_on_top(now, after_picture(m, Choice.PACK)) == 1
    assert new_on_top(now, after_picture(m, Choice.PACK, frozenset({Then.BRING_BACK}))) == 2
    assert new_on_top(now, after_picture(m, Choice.OVERWRITE)) == 0
    for choice in Choice:
        after = after_picture(m, choice)
        rest = [b.key for b in after.beads[new_on_top(now, after):]]
        assert rest == [b.key for b in now.beads if b.key in rest]  # same order below
    assert new_on_top(None, after_picture(m, Choice.TIE)) == 0


def test_window_lines_up_now_and_after():
    """The window moves "Now" down by new_on_top whenever "After" changes (back to
    0 without a choice); the titles and the columns' names share their heights
    (vertical size groups), so the rows start at the same height; the drawing
    draws, labels and points at its rows below its empty rows."""
    window = _source("merge_window.py")
    assert "self._now.set_offset(new_on_top(self._now_picture, picture))" in window
    assert "self._now.set_offset(0)" in window
    assert "Gtk.SizeGroup(mode=Gtk.SizeGroupMode.VERTICAL)" in window and "drawing.header" in window
    drawing = _source("merge_drawing.py")
    assert "self._space.set_size_request(-1, rows * ROW)" in drawing
    assert "row = int(y // ROW) - self._offset" in drawing


def test_no_common_history_is_said():
    """Branches without a common ancestor: no fork drawn, a note says so, no
    commit in both."""
    picture = now_picture(merge_input(comparison(("t1",), ("y1",), base=None)))
    assert picture.note == "The two branches share no history."
    assert bars(picture) == []


# -- group mode (2026-12-16: the same window for a linked group) ---------------------


def _group_parts(conflicts=(), up_to_date=False):
    """Two projects, app and api: app has t1 to bring, api has t2 and y1 (its own)."""
    app = comparison(("t1",), ())
    api = comparison(("t2",), ("y1",))
    previews = (("app", MergePreview("origin/develop", (LogEntry("1" * 40, "1111111", "x", "A", 0),), (),
                                     up_to_date, True, ())),
                ("api", MergePreview("origin/develop", (LogEntry("2" * 40, "2222222", "x", "A", 0),), (),
                                     up_to_date, False, tuple(conflicts))))
    return (("app", app), ("api", api)), previews


def group_input(conflicts=(), up_to_date=False, **kw) -> MergeInput:
    per_project, previews = _group_parts(conflicts, up_to_date)
    facts = group_facts(3, "origin/develop", previews, ("web",), (), {})
    return MergeInput("develop", "origin/develop", BranchKind.REMOTE, group_view(per_project, False),
                      group_preview("origin/develop", previews), group=facts, **kw)


def test_group_picture_holds_every_project_as_one():
    """Group mode behaves like one repository (§4.15): one picture with every
    project's commits by date, each title naming its project, each key holding it
    (the same id may be in two projects), and one fork for all."""
    per_project, _previews = _group_parts()
    view = group_view(per_project, False)
    keys = [c.oid for c in view.source_commits]
    assert keys == [f"app:{commit('t1', 0).oid}", f"api:{commit('t2', 0).oid}"]  # 1000 before 1000: stable
    assert view.source_commits[0].summary == "app: Commit t1"
    assert view.current_commits[0].oid == f"api:{commit('y1', 0).oid}"
    assert view.base.oid == GROUP_FORK and "each project" in view.base.summary
    now = now_picture(group_input())
    assert now.beads[-1].key == GROUP_FORK


def test_group_dry_run_is_all_or_nothing():
    """One project that cannot fast-forward makes the group's move forward
    impossible; conflicts in any project make every merge impossible, saying
    which project and to merge it alone first; the buttons name the projects."""
    o = by_choice(group_input())
    assert not o[Choice.FORWARD].possible
    assert o[Choice.TIE].possible and o[Choice.TIE].button == "Merge in 2 projects"
    assert o[Choice.OVERWRITE].button == "Overwrite in 2 projects…"
    bad = by_choice(group_input(conflicts=("a.py",)))
    for choice in (Choice.FORWARD, Choice.TIE, Choice.PACK):
        assert not bad[choice].possible
    assert "api: a.py" in bad[Choice.TIE].why_not and "Open alone" in bad[Choice.TIE].why_not
    assert not bad[Choice.TIE].risky  # never "Merge anyway" in a group
    done = by_choice(group_input(up_to_date=True))
    assert "already has every commit" in done[Choice.TIE].why_not


def test_group_says_what_happens_in_each_project():
    """"In practice" lists every project, those skipped too, and says that it is
    all or nothing; a failed dry run in one project blocks the merges."""
    m = group_input()
    result = practice(m, by_choice(m)[Choice.TIE])
    projects = dict(result.lists)["In each project"]
    assert projects[0].startswith("app: 1 incoming commit") and "moves forward" in projects[0]
    assert projects[-1] == "web: no branch origin/develop, skipped"
    assert any("All or nothing" in line for line in result.lines)
    failed = replace(m, group=replace(m.group, failed=("api: broken",)))
    assert "api: broken" in by_choice(failed)[Choice.TIE].why_not


def test_group_view_and_window_use_the_same_window():
    """The group view has the one "Merge…" button too (no Merge ▾, no Overwrite
    button) and always gives group facts, also while the dry run runs (the window
    never reads as a single repository in group mode); a way chosen runs the
    group's own all-or-nothing flows; a group pull that diverged opens it."""
    view = _source("group_branches_view.py")
    assert 'self.emit("merge-window-requested")' in view and "Adw.SplitButton(label=\"Merge\"" not in view
    assert "GroupFacts(len(group.members), ()," in view
    chosen = method_body("_on_merge_chosen")
    assert ("self._run(lambda: self._group_merge(group, facts.source, option.strategy, message,\n"
            "                                                    facts.group.ids), then=after)") in chosen
    assert "self._run(self._confirm_group_overwrite(facts.source))" in chosen
    assert "if (facts.group is not None) != (group is not None):" in chosen
    pull = method_body("_group_pull")
    assert "self._open_merge_window()" in pull
    window = _source("merge_window.py")
    assert 'where = "   in each project" if m.group is not None else ""' in window


# --- M32: merging into a branch you are not on --------------------------------

TARGET = "d" * 40


def elsewhere(c=None, p=None, **kw) -> MergeInput:
    """develop is the destination, the user stays on feature."""
    return merge_input(c, p, on="feature", target_oid=TARGET, **kw)


def test_without_switching_offers_the_same_ways_but_the_overwrite():
    """Merging into another branch keeps the three ways that need no file on disk
    (forward, tie, pack) and refuses the overwrite (reset --hard acts on the branch
    you are on), saying to switch from the bar at the top: the page never switches."""
    opts = by_choice(elsewhere())
    assert opts[Choice.FORWARD].possible and opts[Choice.TIE].possible and opts[Choice.PACK].possible
    overwrite = opts[Choice.OVERWRITE]
    assert not overwrite.possible and "bar at the top" in overwrite.why_not
    assert preselect(options(elsewhere())) is Choice.FORWARD
    for choice in (Choice.FORWARD, Choice.TIE, Choice.PACK):
        assert "you stay on feature" in opts[choice].does


def test_without_switching_conflicts_refuse_instead_of_stopping_halfway():
    """With conflicts predicted there are no files on disk to resolve them in: the
    merges are refused (never "Merge anyway", never risky), naming the files and
    saying to switch to the destination first; the practice lines agree."""
    m = elsewhere(comparison(("t1",), ("y1",)), preview(conflicts=("a.py",)))
    opts = by_choice(m)
    for choice in (Choice.FORWARD, Choice.TIE, Choice.PACK):
        option = opts[choice]
        assert not option.possible and not option.risky
        assert "a.py" in option.why_not and "Switch to develop" in option.why_not
        assert "anyway" not in option.button
    text = " ".join(practice(m, opts[Choice.TIE]).lines)
    assert "cannot be resolved without switching" in text and "The merge will stop" not in text
    assert preselect(options(m)) is None


def test_without_switching_shows_the_commands_merge_into_runs():
    """The commands shown are the ones Repo.merge_into runs: update-ref with the old
    id for a move forward (git refuses if the branch moved); merge-tree, commit-tree
    with the right parents and update-ref for a tie or a pack; never `git merge`,
    which would work on the branch you are on."""
    opts = by_choice(elsewhere(comparison(("t1",), ("y1",)), preview()))
    forward = opts[Choice.FORWARD].commands
    assert forward == (("git", "update-ref", "refs/heads/develop", "fffffff", "ddddddd"),)
    tie = opts[Choice.TIE].commands
    assert [c[1] for c in tie] == ["merge-tree", "commit-tree", "update-ref"]
    assert tie[1][2:6] == ("-p", "ddddddd", "-p", "fffffff")
    pack = opts[Choice.PACK].commands
    assert pack[1][2:4] == ("-p", "ddddddd") and "fffffff" not in pack[1]
    for option in opts.values():
        assert all(c[1] != "merge" for c in option.commands) and option.command[:2] != ("git", "merge")


def test_without_switching_pack_asks_for_its_message_here():
    """A pack into another branch cannot stage anything in Workspace (your files are
    another branch's): the new commit's message is written in the window (its field
    in the table); on the current branch it stays the Workspace's job."""
    from gitcc.widgets.merge_choice import table_rows

    m = elsewhere()
    pack = by_choice(m)[Choice.PACK]
    assert pack.needs_message and "message here" in pack.does
    assert table_rows(m, pack)[1].message is not None
    assert not by_choice(merge_input())[Choice.PACK].needs_message


def test_without_switching_says_your_files_stay_and_how_to_push():
    """A pill says the files and the branch you are on stay as they are; the push
    cell that only the branch you are on is pushed (switch to share the
    destination), never a count as if the destination were current."""
    from gitcc.widgets.merge_choice import summary_facts, table_rows

    m = elsewhere(compare_ref="origin/develop", protected=True)
    tie = by_choice(m)[Choice.TIE]
    texts = [f.text for f in summary_facts(m, tie)]
    assert "You stay on feature, your files untouched" in texts
    assert "develop is a protected branch" in texts
    push = table_rows(m, tie)[1].push
    assert "Only the branch you are on is pushed" in push and "↑" not in push


def test_branches_page_never_switches():
    """M32 (owner, 2026-12-16): the right dropdown chooses the merge destination and
    never switches (only the band at the top does); a switch there makes the current
    branch the destination again. New branch… and New branch from here… left the
    page (the band has New branch…)."""
    page = _source("branches_page.py")
    assert '"switch-requested": (' not in page and 'self.emit("switch-requested"' not in page
    assert "win.new-branch" not in page and "New branch from here" not in page
    assert "self._target = None  # switched from the band" in page
    assert '_branches_page.connect("switch-requested"' not in (SRC / "window.py").read_text(encoding="utf-8")


def test_branches_page_compares_and_dry_runs_against_the_destination():
    """The comparison, the dry run and the window's facts are all for the
    destination shown: a comparison made for another destination is never used,
    the dry run is keyed on the destination's commit, and the window learns the
    branch you are on and the destination's id (what merge_into checks)."""
    page = _source("branches_page.py")
    assert "repo.compare(source, common, target=target)" in page
    assert "repo.merge_preview(key[3], key[1])" in page
    assert "self._compared_target == self._target_arg()" in page
    assert "comparison = self._comparison if self._comparison_fits() else None" in page
    assert 'on=(state.head.head or "a detached HEAD") if elsewhere else None' in page
    assert "target_oid=(comparison.target_tip or None)" in page
    # Uncommitted changes do not block a merge that touches no file (only an
    # operation in progress does); they are still counted, for the switch tick.
    assert "blocked = merge_blocked(state)" in page and "if elsewhere:" in page
    assert "dirty=sum(1 for c in state.status.changes if c.is_tracked_change)," in page


def test_merge_into_another_branch_runs_without_switching():
    """A way chosen for a destination you are not on runs Repo.merge_into with the
    ids the window showed, never `git merge` (which works on the current branch);
    a pack's message comes from the window, which keeps its button off while it is
    empty."""
    chosen = method_body("_on_merge_chosen")
    assert "if facts.on is not None and group is None:" in chosen
    assert "self._run(lambda: self._merge_into(facts, option.strategy, message), then=after)" in chosen
    into = method_body("_merge_into")
    assert "repo.merge_into(facts.source, facts.current, strategy, facts.target_oid," in into
    assert "facts.comparison.tip, message or None)" in into
    window = _source("merge_window.py")
    assert "not (self._needs_message and not self.message)" in window
    assert "option.commands or ((option.command,) if option.command else ())" in window


def test_explorer_picks_only_onto_the_branch_you_are_on():
    """The explorer's right half is the page's destination; when that is not the
    branch you are on, cherry-picking (which copies onto the branch you are on) is
    off with its reason, in the list and on a commit."""
    explorer = _source("explorer_window.py")
    assert "self._repo.compare(self.source, self._common, target=self.current)" in explorer
    assert 'sensitive=self._no_pick is None' in explorer
    assert "problem = (self._no_pick or" in explorer
    body = method_body("_on_explore_requested")
    assert "destination = self._branches_page.destination" in body
    assert 'on=state.head.head or "a detached HEAD"' in body


def test_merged_into_toast_says_you_stayed():
    """The toast after merging into another branch says what it got, that you are
    still on your branch with your files, and that pushing it needs a switch."""
    from gitcc.widgets.summaries import merged_into

    text = merged_into("develop", "topic", 2, True, False, "topic")
    assert text.startswith("develop now has 2 commits from topic and 1 merge commit.")
    assert "You are still on topic" in text and "switch to it first" in text
    assert "1 new commit with the changes of topic" in merged_into("develop", "topic", 0, False, True, "x")
    assert "(moved forward)" in merged_into("develop", "topic", 1, False, False, "x")


def test_group_view_merges_into_a_destination_without_switching():
    """Group mode (M32 S4): the right dropdown is the destination in every project,
    never a switch (the band switches the group); New branch… left the view; the
    comparison and the dry run are for the destination; the window gets every
    project's ids, and a way chosen runs GroupRepo.merge_into, all or nothing."""
    view = _source("group_branches_view.py")
    assert "win.new-branch" not in view and "New branch from here" not in view
    assert "self._choose_destination(name)" in view
    assert "group.compare(source, common, target=target)" in view
    assert "group.merge_preview(source, target)" in view
    assert "ids = tuple((label, c.target_tip, c.tip) for label, c in comparison.per_project)" in view
    assert "on=group.branch if elsewhere else None" in view
    page = _source("branches_page.py")
    assert "group-switch-requested" not in page
    chosen = method_body("_on_merge_chosen")
    assert "self._run(lambda: self._group_merge_into(group, facts, option.strategy, message), then=after)" in chosen
    into = method_body("_group_merge_into")
    assert "group.merge_into(facts.source, facts.current, strategy, ids, message or None)" in into


def test_group_without_switching_says_all_or_nothing_and_uses_placeholders():
    """The group's window says the destination goes back everywhere if Git fails
    in one project, lists each project, and shows the commands with OLD / SOURCE
    (each project has its own ids), never one project's ids as if they were all."""
    m = replace(group_input(), on="main")
    tie = by_choice(m)[Choice.TIE]
    assert tie.button.endswith("projects")
    from gitcc.widgets.merge_choice import summary_facts

    text = " ".join(practice(m, tie).lines)
    assert "All or nothing" in text and "In each project" in dict(practice(m, tie).lists)
    assert "You stay on main, your files untouched" in [f.text for f in summary_facts(m, tie)]
    assert tie.commands[1][2:6] == ("-p", "OLD", "-p", "SOURCE")


# -- the "Afterwards" ticks drawn in "After" (owner, 2026-12-16) -----------------------

def _owner_case(**kw) -> MergeInput:
    """On develop_local (a local branch, the source), merging into develop."""
    return replace(merge_input(comparison(("t1", "t2"), ("y1",)), preview(), kind=BranchKind.LOCAL),
                   source="develop_local", on="develop_local", target_oid=TARGET, **kw)


def test_after_draws_where_you_are():
    """The branch you are on has the current branch's chip: the destination when
    you are on it or a switch is ticked; the source's column when you stay on it;
    none when you are on a third branch. The title says the switch in words."""
    assert after_picture(merge_input(), Choice.FORWARD).here == TO
    m = _owner_case()
    tie = after_picture(m, Choice.TIE)
    assert tie.here == FROM and tie.lanes == ("develop_local", "develop")
    switched = after_picture(m, Choice.TIE, frozenset({Then.SWITCH}))
    assert switched.here == TO and switched.title.endswith(" · then you are on develop")
    assert after_picture(elsewhere(), Choice.TIE).here is None
    assert now_picture(m).here == FROM and now_picture(merge_input()).here == TO


def test_after_draws_the_delete_and_its_losses():
    """A delete names the from column "<from> deleted" and empties it: after a
    pack the source's commits are on no branch, drawn lost (struck through, red)
    before the dialog asks; after a tie they stay in the destination, nothing
    lost; the shared history stays in the destination only."""
    m = _owner_case()
    t1 = commit("t1", 0).oid
    pack = after_picture(m, Choice.PACK, frozenset({Then.SWITCH_AND_DELETE}))
    assert pack.gone == "develop_local deleted: its commits on no branch"
    assert {b.key: b for b in pack.beads}[t1].marks == (LOST, NO)
    assert {b.key: b for b in pack.beads}[BASE.oid].marks == (NO, HAS)
    assert "then develop_local deleted" in pack.title and pack.here == TO
    tie = after_picture(m, Choice.TIE, frozenset({Then.SWITCH_AND_DELETE}))
    assert tie.gone == "develop_local deleted" and not any(b.lost for b in tie.beads)
    assert {b.key: b for b in tie.beads}[t1].marks == (NO, HAS)
    plain = after_picture(m, Choice.PACK)
    assert plain.gone == "" and {b.key: b for b in plain.beads}[t1].marks == (HAS, NO)


def test_after_draws_the_merge_back_as_a_next_step():
    """"Then merge back" adds a hollow bead on top of the from column, joined to
    the source's commits by its dashed line, said as decided in the next window;
    the source's commits stay (not lost)."""
    from gitcc.widgets.merge_choice import BACK_KEY

    picture = after_picture(_owner_case(), Choice.PACK, frozenset({Then.BRING_BACK}))
    back = picture.beads[0]
    assert back.key == BACK_KEY and back.look is Look.NEXT and back.marks == (HAS, NO)
    assert "next window" in back.title and not any(b.lost for b in picture.beads)
    first = next(line for line in lines(picture) if line.lane == FROM)
    assert first.top == 0 and first.dashed


def test_after_draws_the_pack_solid_once_committed():
    """The pack commit's outline is dashed while its message is still to write
    (staged only); solid with "Then commit", or when it is made at once with the
    window's message (a destination you are not on)."""
    here = merge_input(comparison(("t1",), ("y1",)), preview())
    assert after_picture(here, Choice.PACK).beads[0].draft
    committed = after_picture(here, Choice.PACK, frozenset({Then.COMMIT})).beads[0]
    assert not committed.draft and "committed after the summary" in committed.title
    assert not after_picture(elsewhere(comparison(("t1",), ("y1",)), preview()), Choice.PACK).beads[0].draft


def test_push_page_tick_is_not_drawn():
    """Nothing is pushed by the window: "Then open the Push page" changes nothing
    in the picture."""
    m = merge_input(comparison(("t1",), ("y1",)), preview())
    assert after_picture(m, Choice.TIE, frozenset({Then.PUSH_PAGE})) == after_picture(m, Choice.TIE)


def test_window_redraws_after_when_a_tick_changes():
    """The window draws the ticks that will run (offered()) and redraws "After"
    when one changes; the drawing gives the current branch's chip to `here`, the
    gone lane its words, the next step a hollow dashed bead, the pack a solid
    outline once committed."""
    window = _source("merge_window.py")
    assert "picture = after_picture(self._input, self._choice, self.then)" in window
    assert "target.set_picture(picture)" in window
    toggled = window[window.index("def _on_tick_toggled("):window.index("def _update_needs(")]
    assert "self._show_after()" in toggled
    drawing = _source("merge_drawing.py")
    assert "own = self._kind if lane == FROM else BranchKind.LOCAL" in drawing
    assert "BranchChip(name, BranchKind.CURRENT if picture.here == lane else own)" in drawing
    assert "if lane == FROM and picture.gone:" in drawing and "Gtk.Label(label=picture.gone)" in drawing
    assert "if bead.look is Look.NEXT:  # hollow, dashed" in drawing
    assert "cr.set_dash([3, 2] if bead.draft else [])" in drawing
    # Both columns drawn: a bar for a commit in both, each column's line, a bead per column.
    assert "for row in bars(picture):" in drawing and "for line in lines(picture):" in drawing
    assert "if not bead.has(lane):" in drawing
    # The destination's color stays what it is (current, or local when merging elsewhere).
    window = _source("merge_window.py")
    assert "target = BranchKind.CURRENT if self._input.on is None else BranchKind.LOCAL" in window
