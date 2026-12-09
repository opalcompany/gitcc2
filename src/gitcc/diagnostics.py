"""Reporting unexpected errors (bugs) on stderr. See CLAUDE.md §3.

Started from the desktop, an app's stderr ends up in the system journal, which is
kept for a long time and readable by administrators. Exception messages can hold
file names, paths or git output, so only the type and the stack trace (gitcc's own
file and line numbers) are printed; the message is shown in the window only.
"""

from __future__ import annotations

import sys
import traceback


def wide_parts_text(width: int, paths: list[list[str]]) -> str:
    """A layout bug in words: the window's parts ask for `width` px; each path leads
    from the window's content to an innermost part that is too wide. Widget types
    and CSS classes only, never their text (it can name files or projects)."""
    lines = [f"gitcc: layout bug, the window's parts ask for {width} px; the parts too wide:"]
    lines += [f"  {' > '.join(path)}" for path in paths]
    return "\n".join(lines) + "\n"


def report_wide_parts(width: int, paths: list[list[str]]) -> None:
    print(wide_parts_text(width, paths), file=sys.stderr, end="")


def squeezed_parts_text(paths: list[list[str]]) -> str:
    """Parts given less height than they need: GTK draws them over what lies below
    (owner, 2026-12-08: the Commit page's files covered in a large group). Each
    path ends at an innermost such part; types and CSS classes only."""
    lines = ["gitcc: layout bug, parts with less height than they need (drawn over others):"]
    lines += [f"  {' > '.join(path)}" for path in paths]
    return "\n".join(lines) + "\n"


def report_squeezed_parts(paths: list[list[str]]) -> None:
    print(squeezed_parts_text(paths), file=sys.stderr, end="")


def report_unexpected(exc: BaseException) -> None:
    frames = "".join(traceback.format_tb(exc.__traceback__))
    print(f"gitcc: unexpected {type(exc).__name__} (message shown in the window)\n{frames}",
          file=sys.stderr, end="")
