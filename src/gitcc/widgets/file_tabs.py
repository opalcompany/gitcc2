"""The file panel's tabs and when each applies (M27 step W2; file_panel.py shows
them). Pure: no GTK, no git, so the rules are tested without a display.

    Changes   what changed in the file or folder (the Workspace page only)
    Content   the version chosen in Versions or History; at first the file on disk,
              for a file deleted earlier its last committed version
    Versions  the file on disk, in the last commit and on every branch
    History   the commits that changed it

A folder has only its changes (when there is a Changes tab); an untracked file has no
other versions and no history yet. A tab that does not apply is insensitive with its
reason, and the first tab that does is shown instead; the one chosen comes back with
the next file it fits.
"""

from __future__ import annotations

CHANGES, CONTENT, VERSIONS, HISTORY = "changes", "content", "versions", "history"
TABS = ((CHANGES, "Changes", "What changed in the file or folder: staged and not staged"),
        (CONTENT, "Content", "The file at the version chosen in Versions or History (at first: on disk)"),
        (VERSIONS, "Versions", "The file on disk, in your last commit and on every branch"),
        (HISTORY, "History", "The commits that changed the file, on this branch or on every branch"))
FOLDER_REASON = "A folder has only its changes: select a file"
UNTRACKED_REASON = "Not committed yet: no other versions and no history"


def tab_problems(item, with_changes: bool) -> dict[str, str]:
    """The tabs that do not apply to `item` (a tree row: `is_folder`, `change`; None
    when nothing is selected), each with its reason (the tooltip)."""
    if item is None:
        return {}
    if item.is_folder:
        return {CONTENT: FOLDER_REASON, VERSIONS: FOLDER_REASON, HISTORY: FOLDER_REASON} if with_changes else {}
    change = item.change
    if change is not None and change.is_untracked:
        return {VERSIONS: UNTRACKED_REASON, HISTORY: UNTRACKED_REASON}
    return {}


def shown_tab(wanted: str, tabs: tuple[str, ...], problems: dict[str, str]) -> str:
    """The tab shown: the one chosen if it applies, else the first that does."""
    if wanted in tabs and wanted not in problems:
        return wanted
    return next((t for t in tabs if t not in problems), wanted)
