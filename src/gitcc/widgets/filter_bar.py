"""The file filter bar (full spec §9 "Commit page filters", M20): the Filters section
above the two panels of the Commit and Files pages (owner, 2026-12-08: the whole
width of the window). Nothing here talks to Git: the page reads the files and draws
the tree.

    Filters          Modified (M)  Deleted (D)  New (?)  Conflicts (U)  Added (A)  Renamed (R)  Unchanged (=)  Ignored (!)
    To work on       ☑ ■ 12        ☑ ■ 2        ☑ ■ 5    ■ always
    Ready to commit  ☑ ■ 3         ☑ ■ 1                                ☑ ■ 1      ☑ ■ 0
    Everything else                                                                             ☐ ■            ☐ ■
    ⌕ [name filter …                                              ]  Showing 41 of 340 · *.java   Clear

One row per state of work, one column per symbol a file row ends with (owner,
2026-12-08: four rows, the three states and the name filter), a checkbox (with a
square of its row color and its count) where the symbol can be in that state
(commit_filter.BOXES).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from gi.repository import Gio, GLib, GObject, Gtk

from gitcc.git.models import FileChange
from gitcc.widgets import layout
from gitcc.widgets.branch_css import SWATCH, file_css_class
from gitcc.widgets.branch_style import panel
from gitcc.widgets.commit_filter import (
    BOXES,
    CONFLICTS,
    TIER_TITLES,
    Box,
    Filter,
    Kind,
    Tier,
    box_counts,
    box_on,
    color_key,
    filter_of,
    showing_line,
)

FILTER_DELAY_MS = 200  # the name filter applies while typing


def filter_section(bar: Gtk.Widget) -> Gtk.Widget:
    """The Filters section of a page: a panel across the page's width, above its two
    panels (Commit and Files pages)."""
    section = panel(bar, start=0, end=0)
    section.set_margin_start(layout.PAGE_MARGIN)
    section.set_margin_end(layout.PAGE_MARGIN)
    return section


def _swatch(key: str) -> Gtk.Widget:
    return Gtk.Box(css_classes=[SWATCH, file_css_class(key)], valign=Gtk.Align.CENTER)


class FilterBar(Gtk.Box):
    """Emits "changed" when the filter changes (`filter` is the new one; a Clear
    emits once)."""

    __gtype_name__ = "GitccFilterBar"

    __gsignals__ = {"changed": (GObject.SignalFlags.RUN_FIRST, None, ())}

    def __init__(self, start: Filter, boxes: Sequence[Box] = BOXES):
        """`start`: the filter at the beginning and after Clear. `boxes`: the
        checkboxes (commit_filter.BOXES, plus DELETED_BOX on the Files page)."""
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER,
                         margin_start=layout.GAP, margin_end=layout.GAP,
                         margin_top=layout.INNER, margin_bottom=layout.INNER)
        self.filter = start
        self._start = start
        self._boxes = tuple(boxes)
        self._timer = 0
        self._quiet = False  # while Clear resets the controls one by one

        actions = Gio.SimpleActionGroup()
        clear = Gio.SimpleAction.new("clear", None)
        clear.connect("activate", lambda *_: self.clear())
        actions.add_action(clear)
        self.insert_action_group("filter", actions)

        # The grid scrolls sideways in a narrow window (the window can still shrink).
        self.append(Gtk.ScrolledWindow(child=self._grid(start), vscrollbar_policy=Gtk.PolicyType.NEVER,
                                       propagate_natural_height=True))

        # Last row: the name filter and what is shown.
        line = Gtk.Box(spacing=layout.INNER)
        self._search = Gtk.SearchEntry(placeholder_text="Filter by name: *.java  src/  !test/", hexpand=True)
        self._search.set_tooltip_text("Patterns separated by spaces: *.java (any .java file), src/ "
                                      "(everything in a folder src), !test/ (but not these), or "
                                      "any part of a path. Nothing is sent to Git.")
        self._search.connect("search-changed", lambda *_: self._on_search_changed())
        line.append(self._search)
        self._showing = Gtk.Label(xalign=0, wrap=True, css_classes=["caption", "dim-label"])
        line.append(self._showing)
        self._clear = Gtk.Button(label="Clear", action_name="filter.clear", css_classes=["flat"],
                                 tooltip_text="Reset the filters to how they started, with no name filter")
        line.append(self._clear)
        self.append(line)

    def _grid(self, start: Filter) -> Gtk.Grid:
        """Rows: the states of work present, under a row of headings ("Filters", then
        the symbols in the order of the boxes, conflicts after the new files);
        columns: the symbols."""
        grid = Gtk.Grid(column_spacing=layout.GAP, row_spacing=2)
        grid.attach(Gtk.Label(label="Filters", xalign=0, css_classes=["heading"]), 0, 0, 1, 1)
        tiers = [tier for tier in Tier if any(box.tier is tier for box in self._boxes)]
        row = {tier: i + 1 for i, tier in enumerate(tiers)}
        for tier in tiers:
            grid.attach(Gtk.Label(label=TIER_TITLES[tier], xalign=0, css_classes=["caption-heading"]),
                        0, row[tier], 1, 1)
        columns: dict[str, int] = {}
        self._buttons: dict[str, Gtk.CheckButton] = {}
        self._counts: dict[str, Gtk.Label] = {}

        def heading(text: str) -> int:
            columns[text] = len(columns) + 1
            grid.attach(Gtk.Label(label=text, xalign=0, css_classes=["caption-heading"]), columns[text], 0, 1, 1)
            return columns[text]

        for box in self._boxes:
            if box.text not in columns:
                heading(box.text)
                if box.symbol == "?" and Tier.TODO in row:
                    # Conflicts: no box (always shown), but their color in the legend.
                    always = Gtk.Box(spacing=6, tooltip_text="Files with a conflict: always shown, they "
                                                              "block the commit until resolved")
                    always.append(_swatch(color_key(Tier.TODO, CONFLICTS)))
                    always.append(Gtk.Label(label="always", css_classes=["caption", "dim-label"]))
                    grid.attach(always, heading("Conflicts (U)"), row[Tier.TODO], 1, 1)
            grid.attach(self._checkbox(box, start), columns[box.text], row[box.tier], 1, 1)
        return grid

    def _checkbox(self, box: Box, start: Filter) -> Gtk.CheckButton:
        button = Gtk.CheckButton(active=box_on(start, box), tooltip_text=box.tooltip)
        content = Gtk.Box(spacing=6)
        content.append(_swatch(box.key))
        self._counts[box.key] = Gtk.Label(label="", css_classes=["numeric"])
        content.append(self._counts[box.key])
        button.set_child(content)
        self._name(button, box, None)
        button.connect("toggled", lambda *_: self._on_box_toggled())
        self._buttons[box.key] = button
        return button

    @staticmethod
    def _name(button: Gtk.CheckButton, box: Box, n: int | None) -> None:
        """For screen readers (a custom child names nothing): "Modified (M), to work
        on, 12"."""
        text = f"{box.text}, {TIER_TITLES[box.tier].lower()}" + ("" if n is None else f", {n}")
        button.update_property([Gtk.AccessibleProperty.LABEL], [text])

    # -- the page tells what it shows ------------------------------------------------

    def show_counts(self, everything: Sequence[FileChange], read: set[Kind], shown: int,
                    note: str | None = None) -> None:
        """Counts on the boxes among the files the name filter lets through (only for
        kinds whose files were `read`; the changed and new files always are), and
        the "Showing n of m" line, with `note` after it when something is hidden."""
        f = self.filter
        number = box_counts(everything, f, read)
        for box in self._boxes:
            n = number.get(box.key)
            self._counts[box.key].set_label("" if n is None else str(n))
            self._name(self._buttons[box.key], box, n)
        line = showing_line(shown, len(everything), f.text)
        if line and note:
            line += note
        self._showing.set_label(line)
        self._showing.set_visible(bool(line))
        self._clear.set_visible(bool(line) or f != self._start)

    def clear(self) -> None:
        """Back to the start: no name filter, the starting boxes; one "changed"."""
        before = self.filter
        self._quiet = True
        try:
            self._search.set_text("")
            for box in self._boxes:
                self._buttons[box.key].set_active(box_on(self._start, box))
        finally:
            self._quiet = False
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0
        self.filter = self._start
        if before != self._start:
            self.emit("changed")

    # -- the controls --------------------------------------------------------------

    def _set(self, new: Filter) -> None:
        if new != self.filter:
            self.filter = new
            if not self._quiet:
                self.emit("changed")

    def _on_search_changed(self) -> None:
        if self._quiet:
            return
        if self._timer:
            GLib.source_remove(self._timer)
        self._timer = GLib.timeout_add(FILTER_DELAY_MS, self._apply_search)

    def _apply_search(self) -> bool:
        self._timer = 0
        self._set(replace(self.filter, text=self._search.get_text()))
        return GLib.SOURCE_REMOVE

    def _on_box_toggled(self) -> None:
        if self._quiet:
            return
        ticked = {key for key, button in self._buttons.items() if button.get_active()}
        self._set(filter_of(self.filter, self._boxes, ticked))
