"""One action at a time (owner, 2026-12-09: "I click things while the previous ones
are still finishing", in large groups and in a single repository alike).

Every action of the window starts in `MainWindow._run`; this gate decides there
whether it may start, and says while something runs (the strip's moving band and
the header spinner, widgets/busy_strip.py). An action lasts from the click until
the pages show its result: the refresh that follows it is part of it
(`Repo.settled`). A dialog waiting for the user is not: confirmations call back,
the work they confirm is a new action.

No GTK here: the tests run without a display.
"""

from __future__ import annotations

import enum
from collections import Counter


class ActionKind(enum.Enum):
    ACTION = "action"  # anything the user starts: refused while anything else runs
    STAGING = "staging"  # a tick or untick: queued behind other ticks, refused during an action
    INTERNAL = "internal"  # gitcc's own long work (opening group mode): never refused, shown, blocks the others
    QUIET = "quiet"  # gitcc's own checks after a refresh: never refused, never shown, blocks nothing


WAIT_TEXT = "Wait: gitcc is still finishing the previous action"
SHOW_AFTER_MS = 300  # quick actions do not make the strip flicker; refusing starts at once
SETTLE_MAX_S = 60  # the longest an action waits for the refreshes after it


class ActionGate:
    """Counts what runs, by kind."""

    def __init__(self) -> None:
        self._running: Counter[ActionKind] = Counter()

    def may_start(self, kind: ActionKind) -> bool:
        """An action only when nothing else runs; a tick also next to other ticks
        (they run one after the other: MainWindow queues them); gitcc's own work
        always."""
        if kind in (ActionKind.INTERNAL, ActionKind.QUIET):
            return True
        others = self._running[ActionKind.ACTION] + self._running[ActionKind.INTERNAL]
        if kind is ActionKind.STAGING:
            return others == 0
        return others + self._running[ActionKind.STAGING] == 0

    def start(self, kind: ActionKind) -> None:
        self._running[kind] += 1

    def finish(self, kind: ActionKind) -> None:
        if self._running[kind] > 0:
            self._running[kind] -= 1

    @property
    def busy(self) -> bool:
        """Whether the strip shows that something runs (QUIET work never does)."""
        return any(self._running[kind] for kind in ActionKind if kind is not ActionKind.QUIET)


def band(t: float, width: float, share: float = 0.25) -> tuple[float, float]:
    """The moving band while something runs: (left, right) in pixels at `t` (0–1 of
    one pass), `share` of the width, coming in from the left and leaving on the
    right."""
    size = width * share
    left = -size + (width + size) * min(1.0, max(0.0, t))
    return max(0.0, left), min(width, left + size)
