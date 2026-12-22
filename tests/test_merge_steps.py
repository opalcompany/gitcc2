"""One merge, nothing after it (M37 S6, owner 2026-12-22): the "Merge…" window's
"Then…" ticks went, what follows a merge is a pipeline's step. What is left of
widgets/merge_steps.py is StepView, the words of a dialog that is one step of
several (a pipeline's steps)."""

from __future__ import annotations

from conftest import SRC, method_body
from gitcc.widgets import merge_choice


def _source(name: str) -> str:
    return (SRC / "widgets" / name).read_text(encoding="utf-8")


def test_the_merge_window_has_no_ticks_and_runs_one_merge():
    """Protects against a "Then…" coming back half way: no tick in the pure
    module, no Afterwards column in the window, and a way chosen runs only the
    merge (no step chained after it)."""
    for gone in ("Then", "Tick", "offered", "DELETES"):
        assert not hasattr(merge_choice, gone), gone
    window = _source("merge_window.py")
    assert 'COLUMNS = ("Commits",)' in window  # the Push column went too (2026-12-22)
    assert "_then" not in window and "step" not in window.split('"""', 2)[2]
    chosen = method_body("_on_merge_chosen")
    assert "then=" not in chosen and "_after_merge" not in chosen
    opened = method_body("_open_merge_window")
    assert "MergeWindow(self, facts)" in opened
    assert 'self._on_merge_chosen(w.facts, option, w.message))' in opened
    branches = (SRC / "win" / "branches.py").read_text(encoding="utf-8")
    for gone in ("def _after_merge", "def _merge_step", "def _bring_back", "def _switch_after_merge",
                 "def _group_switch_after_merge", "def _delete_skipped"):
        assert gone not in branches, gone


def test_the_follow_up_hooks_of_the_ticks_are_gone():
    """Cleanup of 2026-12-22 (second): `_run(then=)` and `show_merge(destination=)`
    were left with no caller after M37 S6. Protects against a follow-up action
    chained after a merge coming back through them (sequences are pipelines)."""
    run = (SRC / "win" / "run.py").read_text(encoding="utf-8")
    assert "then" not in run.split("def _run(")[1].split("\n")[0]
    assert "then" not in run.split("def _task_done(")[1].split("\n")[0]
    for name in ("branches_page.py", "group_branches_view.py"):
        assert "def show_merge(self, source: str) -> None:" in _source(name), name


def test_step_dialogs_still_say_the_step_for_pipelines():
    """A pipeline's step dialogs (Delete branch…, the commit and push summaries)
    go through dialogs.choose with `step`: the step as heading, the dialog's own
    question first in the body, what is done first among the parts, Cancel worded
    by the step. Protects against losing that with the merge's steps."""
    dialogs = _source("dialogs.py")
    choose = dialogs[dialogs.index("def choose("):dialogs.index("def confirm(")]
    assert "heading, cancel_label = step.heading, step.cancel" in choose
    assert "parts = (step_notes(step), *parts)" in choose
    assert "step=step" in _source("confirm_dialog.py")
    assert "step=step, on_cancel=on_cancel" in method_body("_show_delete_dialog")


def test_commit_and_delete_from_their_buttons_have_no_step():
    """The Workspace's Commit and Delete branch… on their own are single actions:
    no step words, no follow-up (the follow-ups were the merge's)."""
    for name in ("_confirm_commit", "_summarize_commit", "_summarize_group_commit",
                 "_confirm_delete_branch", "_confirm_group_delete"):
        body = method_body(name)
        assert "then=" not in body and "step=" not in body, name
