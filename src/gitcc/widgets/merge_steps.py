"""The steps after a merge, as the user sees them (owner, 2026-12-16: the second
"Merge…" window of "Then merge back" looked like the first one coming back, and
was closed; "apply it to every option with more than one step").

The "Merge…" window is step 1; each "Afterwards" tick that runs is one more step,
in the order the window runs them (`MainWindow._after_merge`). Every dialog of a
later step (the commit summary, Delete branch…, the second "Merge…" window) says
"Step n of m: …" as its heading, what is done already, and why this step; its
Cancel reads "Skip this step" (the last one) or "Stop here" (later steps do not
run). Skipping is said in a toast, with a button that opens the step again.
Steps without a dialog (the switch, the Push page) are said in a toast.

Pure: no GTK, no git.
"""

from __future__ import annotations

from dataclasses import dataclass

from gitcc.widgets.merge_choice import DELETES, Choice, Then


@dataclass(frozen=True)
class Step:
    then: Then
    title: str  # what it does, lower case: "merge develop back into develop_local"
    done: str  # once done: "switched to develop"
    why: str = ""  # one sentence, shown in its dialog
    if_skipped: str = ""  # what skipping it leaves, said in the toast


@dataclass(frozen=True)
class StepView:
    """What a step's dialog shows."""
    heading: str  # "Step 2 of 2: merge develop back into develop_local"
    done: str  # "✓ Done: step 1, develop_local packed into develop."
    why: str  # may be empty
    cancel: str  # "Skip this step" (the last step) or "Stop here"
    skipped: str  # the toast when it is skipped


@dataclass(frozen=True)
class Steps:
    first: str  # what the merge (step 1) did: "develop_local packed into develop"
    rest: tuple[Step, ...]

    @property
    def total(self) -> int:
        return 1 + len(self.rest)

    def _index(self, then: Then) -> int:
        for i, step in enumerate(self.rest):
            if step.then is then or (then in DELETES and step.then in DELETES):
                return i
        raise ValueError(f"Not a step of this merge: {then}")

    def view(self, then: Then) -> StepView:
        i = self._index(then)
        step, number = self.rest[i], i + 2
        done = [f"step 1, {self.first}"] + [f"step {k + 2}, {s.done}" for k, s in enumerate(self.rest[:i])]
        last = number == self.total
        later = [s.title for s in self.rest[i + 1:]]
        skipped = f"Skipped step {number} of {self.total}: {step.title}."
        if later:
            skipped = f"Stopped at step {number} of {self.total}: not done: " + "; ".join([step.title, *later]) + "."
        if step.if_skipped:
            skipped += f" {step.if_skipped}"
        return StepView(
            heading=f"Step {number} of {self.total}: {step.title}",
            done="✓ Done: " + "; ".join(done) + ".",
            why=step.why,
            cancel="Skip this step" if last else "Stop here",
            skipped=skipped,
        )


def first_done(choice: Choice, source: str, destination: str, staged: bool, group: bool = False) -> str:
    """What step 1 did, in words."""
    where = " in every project" if group else ""
    if choice is Choice.FORWARD:
        return f"{destination} moved forward to {source}{where}"
    if choice is Choice.PACK:
        return f"{source} packed into {destination}{where}" + (" (staged)" if staged else "")
    return f"{source} merged into {destination}{where}"


def plan(choice: Choice, source: str, destination: str, then: frozenset[Then] | set[Then],
         group: bool = False) -> Steps | None:
    """The steps the ticks `then` add after the merge, in the order
    MainWindow._after_merge runs them; None when nothing is ticked (one step only).
    After "Then commit": Delete or merge back. After "Then switch": Delete, then
    merge back or the Push page. Otherwise: Delete or merge back, then the Push page."""
    if not then:
        return None
    src, dst = source, destination
    rest: list[Step] = []
    commit = Then.COMMIT in then
    switch = bool(then & {Then.SWITCH, Then.SWITCH_AND_DELETE})
    if commit:
        rest.append(Step(Then.COMMIT, f"commit the pack on {dst}", "pack committed",
                         f"The pack is staged on {dst}: the commit makes it one commit.",
                         "The pack stays staged in Workspace."))
    elif switch:
        rest.append(Step(Then.SWITCH, f"switch to {dst}", f"switched to {dst}"))
    delete = next((t for t in (Then.SWITCH_AND_DELETE, Then.DELETE_SOURCE) if t in then), None)
    if delete is not None:
        rest.append(Step(delete, f"delete {src}", f"{src} deleted",
                         f"Its work is in {dst} now; the dialog lists anything that would still be lost."))
    if Then.BRING_BACK in then:
        rest.append(Step(Then.BRING_BACK, f"merge {dst} back into {src}", f"{dst} merged back into {src}",
                         f"So that {src} has the pack too and its next pack counts only new work.",
                         f"{src} was not brought up to date: its next pack will count these commits again."))
    if Then.PUSH_PAGE in then and not commit and Then.BRING_BACK not in then:
        rest.append(Step(Then.PUSH_PAGE, f"review and push {dst}", "Push page opened"))
    if not rest:
        return None
    return Steps(first_done(choice, src, dst, commit, group), tuple(rest))
