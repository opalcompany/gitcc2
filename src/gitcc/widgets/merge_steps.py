"""What a dialog says when it is one step of several (owner, 2026-12-16: "Step n
of m", what is done already and why this step). Born for the "Merge…" window's
"Then…" ticks; those went (M37 S6, owner 2026-12-22) and a pipeline's steps use
it now (`pipeline_run.step_view`; `dialogs.choose(step=)`, the commit and push
summaries, Delete branch…).

Pure: no GTK, no git.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class StepView:
    """What a step's dialog shows."""
    heading: str  # "Step 2 of 4: delete develop_local"
    done: str  # "✓ Done: step 1, develop_local packed into develop."
    why: str  # may be empty
    cancel: str  # "Skip this step" (the last step) or "Stop here"
    skipped: str  # the toast when it is skipped
