"""A box that wraps its children onto more rows (owner, 2026-12-08).

Gtk.FlowBox gave its last row less height than its children needed when they had
different widths (the project pills of the context band drew over the identity
box; "gitcc: layout bug … FlowBoxChild (needs 32 px, has 6)"), and libadwaita's
WrapBox needs 1.7 (CLAUDE.md §2: 1.5). This one measures and lays out with the same
rule, `layout.wrap_rows`: each child at its natural width (at most the row's), in
order, a new row when the next one does not fit; a row is as tall as its tallest
child. Height for width, so it fits in any Gtk.Box.
"""

from __future__ import annotations

from gi.repository import Gdk, Gtk

from gitcc.widgets.layout import grid_cells, wrap_rows


class WrapBox(Gtk.Widget):
    __gtype_name__ = "GitccWrapBox"

    def __init__(self, spacing: int = 6, row_spacing: int = 4, grid: bool = False,
                 max_natural: int | None = None, **kwargs):
        """`grid`: fixed rows and columns (owner, 2026-12-08): every cell as wide as
        the widest child needs, as many columns as fit, stretched to fill the row
        (`layout.grid_cells`); else each child at its own width. `max_natural`:
        the natural width asked at most (px), so a long sentence wraps instead of
        asking for one endless row where the width is free (a sideways scroller)."""
        super().__init__(**kwargs)
        self._spacing = spacing
        self._row_spacing = row_spacing
        self._grid = grid
        self._max_natural = max_natural

    # -- children -----------------------------------------------------------------------

    def append(self, child: Gtk.Widget) -> None:
        child.set_parent(self)
        self.queue_resize()

    def remove(self, child: Gtk.Widget) -> None:
        if child.get_parent() is self:
            child.unparent()
            self.queue_resize()

    def remove_all(self) -> None:
        while (child := self.get_first_child()) is not None:
            child.unparent()
        self.queue_resize()

    def children(self) -> list[Gtk.Widget]:
        result = []
        child = self.get_first_child()
        while child is not None:
            result.append(child)
            child = child.get_next_sibling()
        return result

    def do_dispose(self) -> None:
        # A widget must unparent its children before it goes (GTK warns otherwise).
        while (child := self.get_first_child()) is not None:
            child.unparent()
        super().do_dispose()

    # -- size ---------------------------------------------------------------------------

    def _shown(self) -> list[Gtk.Widget]:
        return [c for c in self.children() if c.get_visible()]

    def _rows(self, shown: list[Gtk.Widget], width: int) -> tuple[list[list[int]], list[int]]:
        """The rows for `width` and each child's width in them."""
        widths = [min(c.measure(Gtk.Orientation.HORIZONTAL, -1)[1], width) for c in shown]
        if self._grid:
            _columns, cell = grid_cells(max(widths), width, self._spacing)
            widths = [cell] * len(shown)
        return wrap_rows(widths, width, self._spacing), widths

    def do_get_request_mode(self) -> Gtk.SizeRequestMode:
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation: Gtk.Orientation, for_size: int) -> tuple[int, int, int, int]:
        shown = self._shown()
        if not shown:
            return 0, 0, -1, -1
        if orientation == Gtk.Orientation.HORIZONTAL:
            sizes = [c.measure(Gtk.Orientation.HORIZONTAL, -1) for c in shown]
            minimum = max(s[0] for s in sizes)  # one child per row
            natural = sum(s[1] for s in sizes) + self._spacing * (len(sizes) - 1)
            if self._max_natural is not None:
                natural = max(minimum, min(natural, self._max_natural))
            return minimum, natural, -1, -1
        if for_size < 0:  # no width given: as at the natural width (one row)
            for_size = self.do_measure(Gtk.Orientation.HORIZONTAL, -1)[1]
        rows, widths = self._rows(shown, for_size)
        height = sum(max(shown[i].measure(Gtk.Orientation.VERTICAL, widths[i])[1] for i in row) for row in rows)
        height += self._row_spacing * (len(rows) - 1)
        return height, height, -1, -1

    def do_size_allocate(self, width: int, height: int, baseline: int) -> None:
        shown = self._shown()
        if not shown:
            return
        rows, widths = self._rows(shown, width)
        y = 0
        for row in rows:
            row_height = max(shown[i].measure(Gtk.Orientation.VERTICAL, widths[i])[1] for i in row)
            x = 0
            for i in row:
                allocation = Gdk.Rectangle()
                allocation.x, allocation.y, allocation.width, allocation.height = x, y, widths[i], row_height
                shown[i].size_allocate(allocation, -1)
                x += widths[i] + self._spacing
            y += row_height + self._row_spacing
