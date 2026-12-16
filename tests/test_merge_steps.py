"""The steps after a merge (widgets/merge_steps.py; owner, 2026-12-16: the second
"Merge…" window of "Then merge back" looked like the first one coming back and was
closed, so the merge back never happened; "apply it to every option with more than
one step")."""

from __future__ import annotations

from conftest import SRC, method_body
from gitcc.widgets.merge_choice import Choice, Then
from gitcc.widgets.merge_steps import plan


def _source(name: str) -> str:
    return (SRC / "widgets" / name).read_text(encoding="utf-8")


def test_no_ticks_is_a_single_step():
    """Without "Afterwards" ticks nothing says "Step 1 of 1": the dialogs stay as
    they were."""
    assert plan(Choice.TIE, "feature", "develop", frozenset()) is None


def test_pack_then_merge_back_says_step_two_of_two():
    """The owner's case: a pack into another branch, then the merge back. Its
    window says which step it is, what is done, why it matters, and that closing
    it skips the step (with what that leaves: the next pack counts again)."""
    steps = plan(Choice.PACK, "develop_local", "develop", frozenset({Then.BRING_BACK}))
    view = steps.view(Then.BRING_BACK)
    assert view.heading == "Step 2 of 2: merge develop back into develop_local"
    assert view.done == "✓ Done: step 1, develop_local packed into develop."
    assert "next pack counts only new work" in view.why
    assert view.cancel == "Skip this step"
    assert view.skipped.startswith("Skipped step 2 of 2: merge develop back into develop_local.")
    assert "will count these commits again" in view.skipped


def test_commit_then_merge_back_counts_three_steps_and_stops_the_rest():
    """A pack on the branch you are on: commit, then merge back. The commit's
    summary is step 2 of 3; its Cancel stops what follows ("Stop here"), and the
    toast names every step not done, so nothing is left half done unsaid."""
    steps = plan(Choice.PACK, "develop_local", "develop", frozenset({Then.COMMIT, Then.BRING_BACK}))
    assert steps.total == 3
    commit = steps.view(Then.COMMIT)
    assert commit.heading == "Step 2 of 3: commit the pack on develop"
    assert commit.done == "✓ Done: step 1, develop_local packed into develop (staged)."
    assert commit.cancel == "Stop here"
    assert "commit the pack on develop; merge develop back into develop_local" in commit.skipped
    assert "stays staged in Workspace" in commit.skipped
    back = steps.view(Then.BRING_BACK)
    assert back.heading.startswith("Step 3 of 3")
    assert back.done == ("✓ Done: step 1, develop_local packed into develop (staged); "
                         "step 2, pack committed.")


def test_switch_delete_and_push_page_in_the_order_they_run():
    """Switch, then Delete branch…, then the Push page: numbered in the order the
    window runs them, the delete dialog being step 3 of 4 whichever delete tick
    it is."""
    steps = plan(Choice.TIE, "feature", "develop",
                 frozenset({Then.SWITCH, Then.SWITCH_AND_DELETE, Then.PUSH_PAGE}))
    assert [s.then for s in steps.rest] == [Then.SWITCH, Then.SWITCH_AND_DELETE, Then.PUSH_PAGE]
    assert steps.view(Then.DELETE_SOURCE).heading == "Step 3 of 4: delete feature"
    assert steps.view(Then.PUSH_PAGE).done.endswith("step 3, feature deleted.")


def test_delete_comes_before_the_push_page():
    """Delete and the Push page without a switch: the Delete dialog first, the
    Push page after it (before, the page opened under the dialog at once)."""
    steps = plan(Choice.FORWARD, "feature", "develop", frozenset({Then.PUSH_PAGE, Then.DELETE_SOURCE}))
    assert [s.then for s in steps.rest] == [Then.DELETE_SOURCE, Then.PUSH_PAGE]
    assert steps.first == "develop moved forward to feature"


def test_group_mode_counts_the_same_steps():
    """Group mode (owner, 2026-12-16: the group gaps): commit, switch and merge back
    are steps there too, numbered the same; step 1 says "in every project"."""
    steps = plan(Choice.PACK, "develop_local", "develop", frozenset({Then.COMMIT, Then.BRING_BACK}), group=True)
    assert [s.then for s in steps.rest] == [Then.COMMIT, Then.BRING_BACK]
    assert steps.first == "develop_local packed into develop in every project (staged)"
    switch = plan(Choice.TIE, "feature", "develop", frozenset({Then.SWITCH, Then.PUSH_PAGE}), group=True)
    assert [s.then for s in switch.rest] == [Then.SWITCH, Then.PUSH_PAGE]


def test_dialogs_of_a_step_say_it_and_skip_reads_as_skip():
    """Every dialog of a later step goes through dialogs.choose with `step`: the
    step as heading, the dialog's own question first in the body, what is done
    first among the parts, Cancel worded by the step. The commit summary and both
    Delete branch… dialogs pass it, and their Cancel says what was skipped."""
    dialogs = _source("dialogs.py")
    choose = dialogs[dialogs.index("def choose("):dialogs.index("def confirm(")]
    assert "heading, cancel_label = step.heading, step.cancel" in choose
    assert "parts = (step_notes(step), *parts)" in choose
    assert "step=step" in _source("confirm_dialog.py")
    for name in ("_confirm_delete_branch", "_confirm_group_delete"):
        body = method_body(name)
        assert "step=step" in body and "on_cancel=self._delete_skipped(name, step)" in body, name
        assert "then=after" in body, name
    summarize = method_body("_summarize_commit")
    assert "on_cancel=skipped, step=step" in summarize
    skipped = method_body("_commit_step_skipped")
    assert "self._workspace_page.restore_message(message)" in skipped  # the message is not lost
    assert "_delete_branch(" in method_body("_delete_branch") and "return True" in method_body("_delete_branch")
    assert "return True" in method_body("_group_delete") and "return False" in method_body("_group_delete")


def test_merge_back_window_is_marked_as_a_step_and_closing_it_is_said():
    """The second "Merge…" window: its title and a heading above everything say
    the step, Cancel reads "Skip this step", and closing it without choosing a
    way (Cancel, Esc, the window's ×) gives the toast with "Merge back…"; choosing
    a way does not."""
    window = _source("merge_window.py")
    assert "title=step.heading if step else" in window
    assert "said.append(dialogs.step_notes(step))" in window
    assert 'label=self._step.cancel if self._step else "Cancel"' in window
    action = window[window.index("def _on_action("):]
    assert action.index("self._chosen = True") < action.index('self.emit("chosen", option)')
    closed = method_body("_on_merge_window_closed")
    assert "if on_skip is not None and not window.chosen:" in closed
    bring = method_body("_bring_back")
    assert 'on_skip = lambda: self.toast(step.skipped, "Merge back…"' in bring
