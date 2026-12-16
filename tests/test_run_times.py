"""The suite says when it ran (owner, 2026-12-16): conftest prints the start and
end time at the end of every run."""

from __future__ import annotations

import time

from conftest import run_times


def test_run_times_say_start_and_end():
    """The line under the results names the run's local start (with the date) and
    end time, so a pasted result can be told apart from an older run."""
    started = time.mktime((2026, 12, 16, 15, 40, 2, 0, 0, -1))
    assert run_times(started, started + 269) == "run started 2026-12-16 15:40:02, ended 15:44:31"
