"""One action at a time (owner, 2026-12-09: "I click things while the previous ones
are still finishing", in large groups and in a single repository alike):
widgets/action_gate.py decides in MainWindow._run whether an action may start, and
the strip (widgets/busy_strip.py) shows while one runs. No display needed."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from conftest import commit_file
from gitcc.git.repo import Repo
from gitcc.git.runner import GitRunner
from gitcc.widgets import action_gate
from gitcc.widgets.action_gate import ActionGate, ActionKind, band

SRC = Path(action_gate.__file__).parents[1]


def test_one_action_at_a_time():
    """While an action runs, another action and a tick are refused (a click on Push
    while a merge finishes must not act on a state the user has not seen); once
    it ends, they may start again."""
    gate = ActionGate()
    assert gate.may_start(ActionKind.ACTION) and not gate.busy
    gate.start(ActionKind.ACTION)
    assert gate.busy
    assert not gate.may_start(ActionKind.ACTION)
    assert not gate.may_start(ActionKind.STAGING)
    gate.finish(ActionKind.ACTION)
    assert gate.may_start(ActionKind.ACTION) and not gate.busy


def test_ticks_follow_each_other_but_block_actions():
    """Ticking ten files in a row is normal: a tick may start next to other ticks
    (the window runs them one after the other), but an action waits until every
    tick is done."""
    gate = ActionGate()
    gate.start(ActionKind.STAGING)
    assert gate.may_start(ActionKind.STAGING)
    gate.start(ActionKind.STAGING)
    assert not gate.may_start(ActionKind.ACTION)
    gate.finish(ActionKind.STAGING)
    assert not gate.may_start(ActionKind.ACTION)
    gate.finish(ActionKind.STAGING)
    assert gate.may_start(ActionKind.ACTION)


def test_gitcc_own_work_is_never_refused():
    """Opening group mode (long with many projects) always starts, is shown and
    blocks the user's actions meanwhile; the checks after a refresh always start,
    are never shown and block nothing (else every refresh would block clicks)."""
    gate = ActionGate()
    gate.start(ActionKind.ACTION)
    assert gate.may_start(ActionKind.INTERNAL) and gate.may_start(ActionKind.QUIET)
    gate.finish(ActionKind.ACTION)

    gate.start(ActionKind.QUIET)
    assert not gate.busy and gate.may_start(ActionKind.ACTION) and gate.may_start(ActionKind.STAGING)
    gate.finish(ActionKind.QUIET)

    gate.start(ActionKind.INTERNAL)
    assert gate.busy and not gate.may_start(ActionKind.ACTION) and not gate.may_start(ActionKind.STAGING)
    gate.finish(ActionKind.INTERNAL)
    gate.finish(ActionKind.INTERNAL)  # one finish too many never goes below zero
    assert gate.may_start(ActionKind.ACTION) and not gate.busy


def test_the_band_moves_across_the_strip():
    """The band comes in from the left, crosses the whole strip and leaves on the
    right, never drawn outside it."""
    assert band(0.0, 400) == (0.0, 0.0)
    left, right = band(0.5, 400)
    assert 0 < left < right < 400 and right - left == 100
    assert band(1.0, 400) == (400.0, 400.0)
    for t in (-1.0, 0.1, 0.9, 2.0):
        left, right = band(t, 400)
        assert 0.0 <= left <= right <= 400.0


def test_an_action_ends_when_the_refresh_after_it_is_done(setup):
    """The action ends when the pages show its result: Repo.settled waits for the
    refresh an action asked for (also one asked again meanwhile), and returns at
    once when none runs."""
    async def scenario():
        repo = await Repo.open(GitRunner(), setup.alice)
        await repo.settled()  # nothing runs: returns at once
        commit_file(setup.alice, "b.txt", "b\n", "Second")
        repo.request_refresh()
        repo.request_refresh()  # asked again while the first runs: one more pass
        await repo.settled()
        assert not repo._refreshing
        assert repo.state is not None and repo.state.head.oid is not None
        return repo.state.head.oid

    head = asyncio.run(scenario())
    assert len(head) >= 7


def test_every_page_that_waits_is_released_after_a_refusal():
    """Pages that turn themselves busy on a click (Push, group Push, Branches, group
    Branches) wait for the window to release them; a click refused while another
    action runs must not leave them waiting: each has a `busy` property and is in
    MainWindow._waiting_pages, and _run releases them when it refuses."""
    window = (SRC / "window.py").read_text(encoding="utf-8")
    run = window[window.index("    def _run(self, work"):window.index("    def _waiting_pages")]
    assert "may_start" in run and "_release_refused_pages()" in run and "WAIT_TEXT" in run
    waiting = window[window.index("    def _waiting_pages"):window.index("    def _release_refused_pages")]
    for name in ("push_page.py", "group_push_page.py", "branches_page.py", "group_branches_view.py"):
        text = (SRC / "widgets" / name).read_text(encoding="utf-8")
        assert re.search(r"self\._busy = True", text), name
        assert "def busy(self) -> bool:" in text, name
    for call in ("self._push_page.busy", "self._group_push_page.busy", "branches.busy", "branches.group_busy"):
        assert call in waiting, call


def test_the_window_names_gitcc_own_work_and_the_ticks():
    """The check after each refresh must never block a click (QUIET), opening group
    mode shows the strip (INTERNAL), and the Commit page's ticks are queued, not
    refused, while other ticks run (STAGING); everything else is an action."""
    window = (SRC / "window.py").read_text(encoding="utf-8")
    assert "self._run(self._check_group_alignment(state), ActionKind.QUIET)" in window
    assert "self._enter_group_mode(group, self._group_token), ActionKind.INTERNAL)" in window
    assert "self._run(lambda: self._stage_folders(repo, paths), ActionKind.STAGING)" in window
    target = window[window.index("    def _run_on_target"):window.index("    def _on_compare_changed")]
    assert "ActionKind.STAGING" in target
