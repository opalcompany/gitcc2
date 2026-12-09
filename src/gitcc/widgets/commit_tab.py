"""The colored tab linking a commit across the two lists of the Branches page and
the explorer (M25, owner 2026-12-07: a dot was too small to match colors): a right
trapezoid at the right end of a left-panel row, its left side slanted, and mirrored
at the start of a right-panel row (the two tabs face each other), in a color of
[colors.commit_marks], darker (lighter in dark mode) along a run of linked commits
(timeline.tab_marks). The same tab, larger, in the explorer's commit view.

GTK's CSS cannot draw a trapezoid, so the shape is drawn (a plain DrawingArea, no
custom CSS). Never color alone: it carries words for the tooltip and screen readers
("Also in develop"). Without a tab it is an empty space of the same width, so the
rows stay aligned.
"""

from __future__ import annotations

from gi.repository import Adw, Gtk

from gitcc import config
from gitcc.widgets.timeline import Tab, tab_color

TAB_WIDTH = 36  # owner, 2026-12-07: 22 px was too small to match colors


class CommitTab(Gtk.DrawingArea):
    __gtype_name__ = "GitccCommitTab"

    def __init__(self, tab: Tab | None, width: int = TAB_WIDTH, height: int = 0, mirrored: bool = False):
        """`mirrored`: the tab at the start of a row (the right panel, owner
        2026-12-07), its right side slanted, so the two tabs of a commit face each
        other across the panels."""
        super().__init__(content_width=width, accessible_role=Gtk.AccessibleRole.IMG)
        if height:
            self.set_content_height(height)
        self.tab = tab
        self.mirrored = mirrored
        self._dark_handler = 0
        if tab is not None:
            self.set_tooltip_text(tab.words)
            self.update_property([Gtk.AccessibleProperty.LABEL], [tab.words])
            self.set_draw_func(self._draw)
            # Redrawn in the colors of the other mode; connected only while shown.
            self.connect("realize", self._on_realize)
            self.connect("unrealize", self._on_unrealize)

    def _on_realize(self, *_args) -> None:
        self._dark_handler = Adw.StyleManager.get_default().connect("notify::dark", lambda *_: self.queue_draw())

    def _on_unrealize(self, *_args) -> None:
        if self._dark_handler:
            Adw.StyleManager.get_default().disconnect(self._dark_handler)
            self._dark_handler = 0

    def _draw(self, _area, cr, width: int, height: int) -> None:
        dark = Adw.StyleManager.get_default().get_dark()
        r, g, b = tab_color(self.tab, config.current().commit_marks(dark), dark)
        slant = min(width / 2, height / 3)
        if self.mirrored:  # straight left side, slanted right side
            cr.move_to(0, 0)
            cr.line_to(width - slant, 0)
            cr.line_to(width, height)
            cr.line_to(0, height)
        else:  # slanted left side, straight right side
            cr.move_to(slant, 0)
            cr.line_to(width, 0)
            cr.line_to(width, height)
            cr.line_to(0, height)
        cr.close_path()
        cr.set_source_rgb(r / 255, g / 255, b / 255)
        cr.fill()
