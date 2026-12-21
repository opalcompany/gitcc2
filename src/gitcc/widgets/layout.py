"""Spacing and window size of the milestone 22 revision (full spec §9, finding F4,
decision D4). No GTK here: the tests run without a display.

One scale everywhere: 18 px page margins, 12 px between panels and between groups of
controls, 6 px inside a group; action bars 12 px above and below.
"""

from __future__ import annotations

PAGE_MARGIN = 18
GAP = 12
INNER = 6

DEFAULT_WINDOW = (1280, 860)
MIN_WINDOW = (600, 480)
SCREEN_SHARE = 0.9  # a default window larger than the monitor is reduced to 90 % of it

# The sidebar's width is `sidebar.width` in config.toml (config.py: default 420,
# 220–600). Next to it the pages need their minimum width; with less room the window
# cuts off its right edge, and with it the window buttons (seen by the owner,
# 2026-12-01, when 820 was assumed). So the window measures the pages' real minimum
# (MainWindow._measure_pages) and the sidebar becomes an overlay below the sum.
# PAGES_MIN is the value used until the first measurement (the owner saw 1021 px).
PAGES_MIN = 1040
PAGES_FLOOR = 820  # below this the pages use their narrow layouts anyway
# Wider than this, the window's parts have a layout bug (a row that never wraps):
# reported on stderr with the parts (layout_report.LayoutReport.report_wide_parts).
TOO_WIDE = 2 * PAGES_MIN
PAGES_MARGIN = 24  # room for rounding and for a scrollbar


def overlay_below(sidebar_width: int, pages_min: int = PAGES_MIN) -> int:
    """Window width (sp) below which the sidebar becomes an overlay (D1, M3)."""
    return sidebar_width + max(pages_min + PAGES_MARGIN, PAGES_FLOOR)


def fit_window(width: int, height: int, monitor: tuple[int, int] | None) -> tuple[int, int]:
    """The window size to start with: the remembered (or default) size; a side that
    does not fit the monitor is reduced to 90 % of it; never below the minimum."""
    if monitor is not None:
        if width > monitor[0]:
            width = int(monitor[0] * SCREEN_SHARE)
        if height > monitor[1]:
            height = int(monitor[1] * SCREEN_SHARE)
    return max(width, MIN_WINDOW[0]), max(height, MIN_WINDOW[1])


def half_position(size: int, lowest: int, highest: int) -> int:
    """Where a two-panel divider starts (owner, 2026-12-19: Workspace and Push half
    and half; the right panel was much wider): the middle of `size`, kept between
    the positions the panels' minimum widths allow."""
    return max(lowest, min(size // 2, highest)) if highest >= lowest else lowest


WIDE_DIALOG = 720  # a wide confirmation (owner, 2026-12-09: Delete branch… read too little)
DIALOG_MARGIN = 48  # room around a dialog inside its window


def wide_dialog_width(window_width: int) -> int:
    """Width (px) of the extra part of a wide Adw.AlertDialog: WIDE_DIALOG, less in a
    window too narrow for it; WIDE_DIALOG while the window has no width yet (0)."""
    if window_width <= 0:
        return WIDE_DIALOG
    return max(0, min(WIDE_DIALOG, window_width - DIALOG_MARGIN))


def grid_cells(widest: int, available: int, spacing: int) -> tuple[int, int]:
    """A grid of equal cells (wrap_box.WrapBox(grid=True), owner 2026-12-08: the
    group Push page's cards in fixed rows and columns): as many columns of at least
    `widest` px as fit, stretched to fill `available`. (columns, cell width)."""
    if available <= 0 or widest <= 0:
        return 1, max(available, 0)
    columns = max(1, (available + spacing) // (widest + spacing))
    return columns, (available - spacing * (columns - 1)) // columns


def wrap_rows(widths: list[int], available: int, spacing: int) -> list[list[int]]:
    """Items of these widths in rows of at most `available` px, `spacing` between
    two in a row, in order: the indices per row (wrap_box.WrapBox, owner
    2026-12-08: Gtk.FlowBox gave its last row less height than it needed). An item
    wider than a row gets a row of its own."""
    rows: list[list[int]] = []
    used = 0
    for index, width in enumerate(widths):
        if rows and used + spacing + width <= available:
            rows[-1].append(index)
            used += spacing + width
        else:
            rows.append([index])
            used = width
    return rows
