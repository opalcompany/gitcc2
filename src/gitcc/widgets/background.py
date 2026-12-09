"""Starting work in the background from the UI (loads, previews, actions).

asyncio keeps only a weak reference to a running task: a task nobody holds can be
collected before it ends, and the page then never shows its result. `start` holds
every task until it is done (code review of 2026-12-07; the Python documentation's
"save a reference" recipe). Stale results are still dropped by the callers' tokens.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any

_running: set[asyncio.Future] = set()


def start(work: Coroutine[Any, Any, Any] | asyncio.Future) -> asyncio.Future:
    """Schedule `work` on the event loop and keep it alive until it is done."""
    task = asyncio.ensure_future(work)
    _running.add(task)
    task.add_done_callback(_running.discard)
    return task


def running() -> int:
    """How many started tasks are not done yet (tests)."""
    return len(_running)
