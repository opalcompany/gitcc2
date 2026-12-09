"""The commit lists of the Branches page and the explorer by time (M25, owner
2026-12-07): one list per side, newest first, own and shared commits mixed by commit
date; the first commit of each day says how much earlier it is; a colored tab of the
same color on a shared commit in both lists and on the two commits of an "=" pair,
one color per run of linked commits that follow each other in both lists, darkening
along the run.

Pure (no GTK), so the order, the day changes and the colors are unit-tested;
branch_panels.CommitPanel shows them. Items are CompareCommits, or (project,
CompareCommit) in group mode; a commit is known by its key (project, id).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from gitcc.config import COMMIT_MARKS
from gitcc.git.models import CompareCommit
from gitcc.widgets.branch_css import over, rgb
from gitcc.widgets.summaries import time_gap

PALETTE_SIZE = COMMIT_MARKS  # tab colors ([colors.commit_marks]); neighbors get different ones

Key = tuple[str | None, str]  # (project or None, full id)


@dataclass(frozen=True)
class Item:
    commit: CompareCommit
    project: str | None
    shared: bool
    # The first commit of a new day: "3 days earlier · 4 Dec", shown inside its row
    # (a thin line on top, the words on its second line), so every row keeps the
    # same height and the two lists share one grid (owner, 2026-12-07).
    gap: str | None = None

    @property
    def key(self) -> Key:
        return self.project, self.commit.oid


def _items(entries: Iterable, shared: bool) -> list[Item]:
    result = []
    for entry in entries:
        project, commit = entry if isinstance(entry, tuple) else (None, entry)
        result.append(Item(commit, project, shared))
    return result


def side(own: Iterable, shared: Iterable | None) -> list[Item]:
    """One side's list: its own commits and (unless None, "Only differences") the
    shared ones, newest first by commit date. Equal dates keep git's order, own
    commits first."""
    items = _items(own, False) + (_items(shared, True) if shared is not None else [])
    return sorted(items, key=lambda item: -item.commit.when)


def with_gaps(items: Sequence[Item], now: float) -> list[Item]:
    """The items, the first commit of each new day carrying how much earlier it is."""
    return [replace(item, gap=time_gap(items[index - 1].commit.when, item.commit.when, now)) if index else item
            for index, item in enumerate(items)]


def partners(left: Sequence[Item], right: Sequence[Item],
             pairs: Iterable[tuple[Key, Key]]) -> tuple[dict[Key, Key], dict[Key, Key]]:
    """For each list, its linked commits → the same commit in the other list (a
    shared commit is itself there, an "=" commit its partner): pointing at one lights
    up the other (owner, 2026-12-07)."""
    left_keys, right_keys = {item.key for item in left}, {item.key for item in right}
    forward = {item.key: item.key for item in left if item.shared and item.key in right_keys}
    forward.update({a: b for a, b in pairs if a in left_keys and b in right_keys})
    return forward, {b: a for a, b in forward.items()}


MAX_SHADE = 0.45  # the last commit of a run: its color this far toward black (light) / white (dark)


@dataclass(frozen=True)
class Tab:
    """The colored tab of a commit linked across the two lists (commit_tab.py)."""

    index: int  # color of [colors.commit_marks]
    shade: float = 0.0  # 0: the color itself … MAX_SHADE: the end of its run
    words: str = ""  # for the tooltip and screen readers


def tab_color(tab: Tab, colors: Sequence[str], dark: bool) -> tuple[int, int, int]:
    """The tab's palette color (`colors`: [colors.commit_marks] of the mode) moved
    `shade` toward black (light mode) or white (dark mode): away from the background,
    so the contrast only grows along a run."""
    return over((255, 255, 255) if dark else (0, 0, 0), tab.shade, rgb(colors[tab.index % len(colors)]))


def tab_marks(left: Sequence[Item], right: Sequence[Item], pairs: Iterable[tuple[Key, Key]],
              size: int = PALETTE_SIZE) -> dict[Key, Tab]:
    """The tab of every commit linked across the lists: the shared commits (the same
    key in both) and both commits of each "=" pair (`pairs`: (left key, right key)).
    Linked commits that follow each other in **both** lists form a run (owner,
    2026-12-07: ten shared commits in a row read as one block): one color per run,
    darkening from its first commit to its last; runs go round the palette newest
    first, so neighboring runs differ."""
    left_at = {item.key: index for index, item in enumerate(left)}
    right_at = {item.key: index for index, item in enumerate(right)}
    links = [(item.key, item.key) for item in left if item.shared and item.key in right_at]
    links += [(a, b) for a, b in pairs if a in left_at and b in right_at]
    links.sort(key=lambda link: left_at[link[0]])
    runs: list[list[tuple[Key, Key]]] = []
    for a, b in links:
        if runs and left_at[a] == left_at[runs[-1][-1][0]] + 1 and right_at[b] == right_at[runs[-1][-1][1]] + 1:
            runs[-1].append((a, b))
        else:
            runs.append([(a, b)])
    marks: dict[Key, Tab] = {}
    for number, run in enumerate(runs):
        for step, (a, b) in enumerate(run):
            tab = Tab(number % size, MAX_SHADE * step / (len(run) - 1) if len(run) > 1 else 0.0)
            marks[a] = marks[b] = tab
    return marks


def counterpart(key: Key, shared: Iterable[Key], pairs: Iterable[tuple[Key, Key]]) -> Key | None:
    """The same commit in the other list: itself when shared, its partner when it is
    one of an "=" pair, else None (the explorer highlights it, M25)."""
    if key in set(shared):
        return key
    for a, b in pairs:
        if key == a:
            return b
        if key == b:
            return a
    return None


Tabs = dict[Key, Tab]


def tabs(left: Sequence[Item], right: Sequence[Item], pairs: Iterable[tuple[Key, Key]],
         names: tuple[str, str]) -> tuple[Tabs, Tabs]:
    """The tabs of each list with their words: "Also in develop" on a shared commit,
    "Same change as 3c3c3c in develop" on an "=" commit. `names`: (left branch,
    right branch); each list names the other one."""
    pairs = list(pairs)
    marks = tab_marks(left, right, pairs)
    partner = {a: b for a, b in pairs} | {b: a for a, b in pairs}
    short = {item.key: item.commit.short for item in (*left, *right)}

    def words(items: Sequence[Item], other: str) -> Tabs:
        return {item.key: replace(marks[item.key], words=f"Same change as {short[partner[item.key]]} in {other}"
                                  if item.key in partner else f"Also in {other}")
                for item in items if item.key in marks}

    return words(left, names[1]), words(right, names[0])
