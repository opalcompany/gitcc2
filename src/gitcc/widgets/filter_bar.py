"""The file filter bar (full spec §9 "Commit page filters", M20): the Filters section
above the two panels of the Commit and Files pages (owner, 2026-12-08: the whole
width of the window). Nothing here talks to Git: the page reads the files and draws
the tree.

                     Modified (mod)  Deleted (del)  New (new)  Conflicts (cnf)  Added (add)  Renamed (ren)  Unchanged (nch)  Ignored (exl · ign · exg)
    To work on       ☑ ■ 12          ☑ ■ 2          ☑ ■ 5      ■ always
    Ready to commit  ☑ ■ 3           ☑ ■ 1                                        ☑ ■ 1        ☑ ■ 0
    Everything else                                                                                            ☐ ■              ╭☐ ■ exl  ☐ ■ ign  ☐ ■ exg╮
    ▾ Filters  ⌕ [name filter …                                   ]  Showing 41 of 340 · *.java   Clear

One row per state of work, one column per symbol a file row ends with (owner,
2026-12-08: four rows, the three states and the name filter), a checkbox (with a
square of its row color and its count) where the symbol can be in that state
(commit_filter.BOXES). The grid starts closed (owner, 2026-12-09), only the last
row shows, "Filters" carrying the ticked boxes' squares and counts:

    ▸ Filters ■ 12 mod  ■ 2 del  ■ 5 new  ■ 3 mod  ■ 1 add  All files ○  ⌕ [name filter …  ]  Showing 23 of 340  Clear

"All files" (M27, owner 2026-12-14): one switch for every file; off, the boxes
ticked before it went on (commit_filter.all_files). It follows the boxes: on exactly
while every one is ticked.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from gi.repository import Gio, GLib, GObject, Gtk

from gitcc.git.models import CODES, FileChange
from gitcc.widgets import layout
from gitcc.widgets.branch_css import KIND_GROUP, SWATCH, file_css_class
from gitcc.widgets.branch_style import panel
from gitcc.widgets.commit_filter import (
    BOXES,
    CONFLICTS,
    TIER_TITLES,
    Box,
    Filter,
    Kind,
    Tier,
    all_files,
    box_counts,
    box_on,
    color_key,
    filter_of,
    showing_line,
    shows_every_kind,
    ticked_counts,
    ticked_words,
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
        # Closed by default (owner, 2026-12-09: the height goes to the tree); not
        # remembered between runs, like the filters.
        self._revealer = Gtk.Revealer(
            child=Gtk.ScrolledWindow(child=self._grid(start), vscrollbar_policy=Gtk.PolicyType.NEVER,
                                     propagate_natural_height=True),
            reveal_child=False, transition_type=Gtk.RevealerTransitionType.SLIDE_UP)
        self.append(self._revealer)

        # Last row: "Filters" (opens the grid; closed, it carries the ticked boxes'
        # squares and counts), the name filter and what is shown.
        line = Gtk.Box(spacing=layout.INNER)
        self._toggle = Gtk.ToggleButton(css_classes=["flat"])
        toggle_content = Gtk.Box(spacing=layout.INNER)
        self._arrow = Gtk.Image(icon_name="pan-end-symbolic")
        toggle_content.append(self._arrow)
        toggle_content.append(Gtk.Label(label="Filters", css_classes=["heading"]))
        self._summary = Gtk.Box(spacing=layout.GAP)
        toggle_content.append(self._summary)
        self._toggle.set_child(toggle_content)
        self._toggle.connect("toggled", lambda *_: self._on_toggled())
        line.append(self._toggle)
        # One overall switch (M27, owner 2026-12-14): every file with one click; off,
        # the boxes ticked before. On the line, so it works with the grid closed.
        self._before: Filter | None = None  # the filter before "All files" went on
        self._syncing = False  # while the switch follows the boxes
        all_box = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER,
                          tooltip_text="Show every file of the work tree: unchanged and ignored ones too. "
                                       "Off: back to the boxes ticked before.")
        all_label = Gtk.Label(label="All files")
        self._all = Gtk.Switch(active=shows_every_kind(start, self._boxes), valign=Gtk.Align.CENTER)
        self._all.update_relation([Gtk.AccessibleRelation.LABELLED_BY], [all_label])
        self._all.connect("notify::active", lambda *_: self._on_all_switched())
        all_box.append(all_label)
        all_box.append(self._all)
        line.append(all_box)
        self._number: dict[str, int | None] = {}
        self._on_toggled()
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
        grid = Gtk.Grid(column_spacing=layout.GAP, row_spacing=2)  # corner empty: "Filters" is the toggle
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

        ignored_cell: Gtk.Box | None = None
        for box in self._boxes:
            if box.kind is Kind.IGNORED:
                # One framed cell for exl · ign · exg (owner, 2026-12-19: the same
                # idea, side by side), each box with its code.
                if ignored_cell is None:
                    ignored_cell = Gtk.Box(spacing=layout.GAP, css_classes=[KIND_GROUP])
                    codes = " · ".join(b.symbol for b in self._boxes if b.kind is Kind.IGNORED)
                    grid.attach(ignored_cell, heading(f"Ignored ({codes})"), row[box.tier], 1, 1)
                ignored_cell.append(self._checkbox(box, start, with_code=True))
                continue
            if box.text not in columns:
                heading(box.text)
                if box.kind is Kind.UNTRACKED and Tier.TODO in row:
                    # Conflicts: no box (always shown), but their color in the legend.
                    always = Gtk.Box(spacing=6, tooltip_text="Files with a conflict: always shown, they "
                                                              "block the commit until resolved")
                    always.append(_swatch(color_key(Tier.TODO, CONFLICTS)))
                    always.append(Gtk.Label(label="always", css_classes=["caption", "dim-label"]))
                    grid.attach(always, heading(f"Conflicts ({CODES['U']})"), row[Tier.TODO], 1, 1)
            grid.attach(self._checkbox(box, start), columns[box.text], row[box.tier], 1, 1)
        return grid

    def _checkbox(self, box: Box, start: Filter, with_code: bool = False) -> Gtk.CheckButton:
        """A box: its square and count; `with_code`: its code too (boxes sharing one
        column, whose heading cannot name each)."""
        button = Gtk.CheckButton(active=box_on(start, box),
                                 tooltip_text=f"{box.text}: {box.tooltip}" if with_code else box.tooltip)
        content = Gtk.Box(spacing=6)
        content.append(_swatch(box.key))
        if with_code:
            content.append(Gtk.Label(label=box.symbol, css_classes=["monospace"]))
        self._counts[box.key] = Gtk.Label(label="", css_classes=["numeric"])
        content.append(self._counts[box.key])
        button.set_child(content)
        self._name(button, box, None)
        button.connect("toggled", lambda *_: self._on_box_toggled())
        self._buttons[box.key] = button
        return button

    @staticmethod
    def _name(button: Gtk.CheckButton, box: Box, n: int | None) -> None:
        """For screen readers (a custom child names nothing): "Modified (mod), to
        work on, 12"."""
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
        self._number = number
        self._fill_summary()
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
            self._tick(self._start)
        finally:
            self._quiet = False
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0
        self.filter = self._start
        self._before = None
        self._fill_summary()
        self._sync_all()
        if before != self._start:
            self.emit("changed")

    def show_everything(self, clear_text: bool) -> None:
        """"Show in Workspace" for a file the filters hide (M27): "All files" on, so
        turning it off gives the ticks back; with `clear_text`, no name filter either
        (it hides the file). One "changed" per change."""
        if clear_text and self.filter.text:
            if self._timer:
                GLib.source_remove(self._timer)
                self._timer = 0
            quiet, self._quiet = self._quiet, True
            try:
                self._search.set_text("")
            finally:
                self._quiet = quiet
            self._set(replace(self.filter, text=""))
        if not self._all.get_active():
            self._all.set_active(True)  # _on_all_switched: every box, the ticks before kept

    # -- the controls --------------------------------------------------------------

    def _on_toggled(self) -> None:
        opened = self._toggle.get_active()
        self._revealer.set_reveal_child(opened)
        self._arrow.set_from_icon_name("pan-down-symbolic" if opened else "pan-end-symbolic")
        self._summary.set_visible(not opened)
        self._toggle.update_state([Gtk.AccessibleState.EXPANDED], [opened])
        self._fill_summary()

    def _fill_summary(self) -> None:
        """The closed grid's summary: a square and "12 mod" for each ticked box with
        files (commit_filter.ticked_counts); the words in the tooltip."""
        while (child := self._summary.get_first_child()) is not None:
            self._summary.remove(child)
        items = ticked_counts(self._boxes, self.filter, self._number)
        framed: Gtk.Box | None = None  # exl · ign · exg in one frame, as in the grid
        for box, n in items:
            chip = Gtk.Box(spacing=4)
            chip.append(_swatch(box.key))
            chip.append(Gtk.Label(label=f"{n} {box.symbol}", css_classes=["numeric"]))
            if box.kind is Kind.IGNORED:
                if framed is None:
                    framed = Gtk.Box(spacing=layout.GAP, css_classes=[KIND_GROUP])
                    self._summary.append(framed)
                framed.append(chip)
            else:
                self._summary.append(chip)
        words = ticked_words(items)
        opened = self._toggle.get_active()
        self._toggle.set_tooltip_text("Hide the filters" if opened else f"Show the filters · {words}")
        self._toggle.update_property([Gtk.AccessibleProperty.LABEL],
                                     ["Filters" if opened else f"Filters: {words}"])

    def _set(self, new: Filter) -> None:
        if new != self.filter:
            self.filter = new
            self._fill_summary()
            self._sync_all()
            if not self._quiet:
                self.emit("changed")

    def _tick(self, f: Filter) -> None:
        """The checkboxes as `f` says (the caller keeps them quiet)."""
        for box in self._boxes:
            self._buttons[box.key].set_active(box_on(f, box))

    def _sync_all(self) -> None:
        """The overall switch follows the boxes: on exactly while every one is ticked."""
        every = shows_every_kind(self.filter, self._boxes)
        if self._all.get_active() != every:
            self._syncing = True
            try:
                self._all.set_active(every)
            finally:
                self._syncing = False

    def _on_all_switched(self) -> None:
        """The user turned "All files" on (every box ticked, the filter before kept)
        or off (back to it; commit_filter.all_files)."""
        if self._syncing:
            return
        on = self._all.get_active()
        if on:
            self._before = self.filter
        new = all_files(self.filter, self._boxes, on, self._before, self._start)
        if not on:
            self._before = None
        quiet, self._quiet = self._quiet, True
        try:
            self._tick(new)
        finally:
            self._quiet = quiet
        self._set(new)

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
