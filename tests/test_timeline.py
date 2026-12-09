"""Commit lists by time (M25, owner 2026-12-07): order, day changes and the tabs
that link a commit across the two lists. Pure functions, no GTK."""

from __future__ import annotations

from datetime import datetime

from gitcc.git.models import CompareCommit
from gitcc.widgets import summaries, timeline


def at(day: int, hour: int = 12, month: int = 12, year: int = 2026) -> int:
    """A local time, as git's seconds since the epoch."""
    return int(datetime(year, month, day, hour).timestamp())


def commit(name: str, when: int, equivalent: bool = False) -> CompareCommit:
    oid = (name * 40)[:40]
    return CompareCommit(oid, oid[:7], name, "Anna", when - 3600, ("p" * 40,), equivalent, 1, when)


NOW = at(7)


def test_one_list_newest_first_by_commit_date():
    """Own and shared commits are mixed into one list, newest first by commit date
    (not the author date: a copied commit can carry an old one); the shared ones are
    marked; "Only differences" (shared None) leaves only the own commits."""
    own = [commit("a", at(6)), commit("b", at(2))]
    shared = [commit("c", at(4)), commit("d", at(1))]
    items = timeline.side(own, shared)
    assert [(i.commit.summary, i.shared) for i in items] == [("a", False), ("c", True), ("b", False), ("d", True)]
    assert [i.commit.summary for i in timeline.side(own, None)] == ["a", "b"]


def test_group_items_keep_their_project():
    """Group mode (M19): items are (project, commit); the key that links a commit
    across the lists includes the project, so equal ids in two projects stay apart."""
    items = timeline.side([("app", commit("a", at(6)))], [("api", commit("a", at(5)))])
    assert [i.key for i in items] == [("app", "a" * 40), ("api", "a" * 40)]


def test_day_change_on_the_first_commit_of_each_day():
    """Commits of the same day follow each other; the first commit of a new day says
    how much earlier it is and its date, inside its own row (no separator rows: every
    row keeps the same height, owner 2026-12-07); the list keeps every commit."""
    items = timeline.side([commit("a", at(6, 18)), commit("b", at(6, 9)), commit("c", at(3))], None)
    rows = timeline.with_gaps(items, NOW)
    assert [(r.commit.summary, r.gap) for r in rows] == [
        ("a", None), ("b", None), ("c", "3 days earlier · 3 Dec")]


def test_partners_point_at_the_same_commit():
    """Pointing at a linked commit lights up the same commit in the other list
    (owner, 2026-12-07): shared commits map to themselves, "=" commits to their
    partner, both ways; own commits and pairs outside the lists map to nothing."""
    shared = [commit("s", at(5))]
    left = timeline.side([commit("a", at(6)), commit("e", at(4), equivalent=True)], shared)
    right = timeline.side([commit("f", at(3), equivalent=True)], shared)
    s, e, f, x = ((None, c * 40) for c in "sefx")
    forward, backward = timeline.partners(left, right, [(e, f), (x, f)])
    assert forward == {s: s, e: f}
    assert backward == {s: s, f: e}


def test_time_gap_wording():
    """Days up to two weeks, then weeks, months from 60 days, years from 730; the
    year only when it is not this year; nothing on the same calendar day."""
    assert summaries.time_gap(at(6, 23), at(6, 1), NOW) is None
    assert summaries.time_gap(at(6, 1), at(5, 23), NOW) == "1 day earlier · 5 Dec"
    assert summaries.time_gap(at(30, month=11), at(10, month=11), NOW) == "2 weeks earlier · 10 Nov"
    assert summaries.time_gap(at(6), at(1, month=8), NOW) == "4 months earlier · 1 Aug"
    assert summaries.time_gap(at(6), at(9, month=3, year=2024), NOW) == "2 years earlier · 9 Mar 2024"


def test_tabs_link_the_same_commit_in_both_lists():
    """A shared commit has the same colored tab in both lists; both commits of an "="
    pair share a tab; own commits without a partner have none. Here no two linked
    commits follow each other in both lists, so each is its own run, with its own
    color, newest first."""
    shared = [commit("s", at(5)), commit("t", at(3))]
    left = timeline.side([commit("a", at(6)), commit("e", at(4), equivalent=True)], shared)
    right = timeline.side([commit("f", at(2), equivalent=True)], shared)
    pairs = [((None, "e" * 40), (None, "f" * 40))]
    marks = timeline.tab_marks(left, right, pairs)
    assert {key: tab.index for key, tab in marks.items()} == {
        (None, "s" * 40): 0, (None, "e" * 40): 1, (None, "f" * 40): 1, (None, "t" * 40): 2}
    assert all(tab.shade == 0 for tab in marks.values())
    assert (None, "a" * 40) not in marks


def test_consecutive_linked_commits_are_one_run():
    """Linked commits that follow each other in both lists are one block (owner,
    2026-12-07): one color, darkening from the first to the last; an own commit in
    between on either side ends the run, and the next run takes the next color."""
    first = [commit(c, at(20 - i)) for i, c in enumerate("abcd")]
    later = [commit(c, at(10 - i)) for i, c in enumerate("xy")]
    left = timeline.side([], [*first, *later])
    right = timeline.side([commit("o", at(12))], [*first, *later])  # "o" sits between d and x
    marks = timeline.tab_marks(left, right, [])
    assert [marks[i.key].index for i in left] == [0, 0, 0, 0, 1, 1]
    assert [round(marks[i.key].shade, 2) for i in left] == [0, 0.15, 0.3, 0.45, 0, 0.45]
    assert timeline.MAX_SHADE == 0.45


def test_runs_go_round_the_palette():
    """More runs than colors: the palette repeats, never two neighboring runs with the
    same color."""
    hour = 3600
    shared = [commit(chr(ord("a") + i), NOW - (2 * i) * hour) for i in range(10)]
    own = [commit(chr(ord("A") + i), NOW - (2 * i + 1) * hour) for i in range(10)]  # one between each pair
    left, right = timeline.side([], shared), timeline.side(own, shared)
    marks = timeline.tab_marks(left, right, [], size=8)
    colors = [marks[i.key].index for i in left]
    assert colors == [0, 1, 2, 3, 4, 5, 6, 7, 0, 1]


def test_tab_color_moves_away_from_the_background():
    """Along a run the color goes toward black in light mode and toward white in dark
    mode, so it never fades into the panel; shade 0 is the palette color itself."""
    tab = timeline.Tab(0)
    assert timeline.tab_color(tab, ["#1a5fb4"], False) == (0x1a, 0x5f, 0xb4)
    dark_end = timeline.tab_color(timeline.Tab(0, 0.45), ["#1a5fb4"], False)
    light_end = timeline.tab_color(timeline.Tab(0, 0.45), ["#99c1f1"], True)
    assert all(c < o for c, o in zip(dark_end, (0x1a, 0x5f, 0xb4)))
    assert all(c > o for c, o in zip(light_end, (0x99, 0xc1, 0xf1)))


def test_tab_words_name_the_other_branch():
    """A tab is never color alone: its words (tooltip, screen readers) say where the
    commit is too, naming the other list's branch, and for an "=" commit which commit
    there is the same change."""
    shared = [commit("s", at(5))]
    left = timeline.side([commit("e", at(4), equivalent=True)], shared)
    right = timeline.side([commit("f", at(3), equivalent=True)], shared)
    left_tabs, right_tabs = timeline.tabs(left, right, [((None, "e" * 40), (None, "f" * 40))],
                                          ("origin/feature", "develop"))
    assert left_tabs[(None, "s" * 40)].words == "Also in develop"
    assert right_tabs[(None, "s" * 40)].words == "Also in origin/feature"
    assert left_tabs[(None, "e" * 40)].words == "Same change as fffffff in develop"
    assert right_tabs[(None, "f" * 40)].words == "Same change as eeeeeee in origin/feature"
    assert right_tabs[(None, "f" * 40)].index == left_tabs[(None, "e" * 40)].index


def test_counterpart_in_the_other_list():
    """The explorer marks, in the other half's list, the same commit as the one
    opened (M25): a shared commit is itself there, an "=" commit is its partner in
    either direction, a commit only on one side has none."""
    s, e, f, a = ((None, x * 40) for x in "sefa")
    assert timeline.counterpart(s, [s], [(e, f)]) == s
    assert timeline.counterpart(e, [s], [(e, f)]) == f
    assert timeline.counterpart(f, [s], [(e, f)]) == e
    assert timeline.counterpart(a, [s], [(e, f)]) is None


def test_commit_mark_colors_are_readable():
    """The tabs ([colors.commit_marks]) keep at least 3:1 (WCAG, non-text) on every
    panel background of their mode, tint included; a list of another length is
    refused and the defaults stay."""
    from gitcc import config
    from gitcc.widgets.branch_css import _BASES, contrast, over, rgb
    cfg = config.Config()
    for dark in (False, True):
        colors = cfg.commit_marks(dark)
        assert len(colors) == config.COMMIT_MARKS == timeline.PALETTE_SIZE
        for color in colors:
            for base in _BASES[dark]:
                for kind in ("current", "local", "remote"):
                    panel = over(rgb(cfg.color(kind, dark)), cfg.tint(dark), rgb(base))
                    assert contrast(rgb(color), panel) >= 3, (dark, color, base, kind)
    parsed, problems = config.parse('[colors.commit_marks]\nlight = ["#000000"]\n')
    assert parsed.commit_marks(False) == config.Config().commit_marks(False)
    assert [p.key for p in problems] == ["colors.commit_marks.light"]
