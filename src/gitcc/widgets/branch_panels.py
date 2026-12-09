"""The two commit panels of the Branches page. See CLAUDE.md §4.6 and the revised page
(full spec §9, mockup M18).

`CommitPanel`: tinted in the branch's color, a header (icon, the branch dropdown,
"remote · source" / "local · current", the page's buttons: New branch…, ⋮), the count
line, then one list by commit date (M25, `timeline.py`): commits only this side has
(●) on the panel's tint, "=" ones dimmed ("= already in develop"), shared ones (○) on
a neutral row; a colored tab (commit_tab.py) of the same color at the right end of a
shared commit in both panels and of the two commits of an "=" pair; a thin line at
each change of day; "Show more" for older shared history. Each row: short id,
summary, author · relative date · number of files; the full id and the exact dates
in the tooltip. `fill_sides` fills the two panels together (the tabs need both
lists).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping, Sequence

from gi.repository import Adw, GLib, Gtk

from gitcc.git.models import CompareCommit
from gitcc.widgets import summaries, timeline
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.branch_style import set_tint
from gitcc.widgets.commit_rows import CommitRow, separator_row
from gitcc.widgets.summaries import relative_time
from gitcc.widgets.timeline import Item, Key, Tab

NO_COMMON_HISTORY = "No common history: the two branches share no commit"
# Scrolling by whole rows (owner, 2026-12-07): every row of both lists has the same
# height, so the two lists share one grid and their top rows are always level.
ROWS_PER_STEP = 3  # one wheel notch or arrow key
SNAP_DELAY_MS = 150  # after a drag of the scrollbar stops, the top row snaps to a whole commit
SCROLL_MS = 100  # the slide to the next whole row


def commit_meta(commit: CompareCommit, other: str | None = None) -> str:
    """"2 h ago · 3 files", plus "= already in develop" / "merge commit", after the
    author (CommitRow, in the author's color). The date is the commit date, the one
    the list is ordered by (M25)."""
    parts = [relative_time(commit.when)]
    if commit.files is not None:
        parts.append(summaries.plural(commit.files, "file"))
    if commit.equivalent and other:
        parts.append(f"= already in {other}")
    elif len(commit.parents) > 1:
        parts.append("merge commit")
    return " · ".join(parts)


def _exact(timestamp: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(timestamp))


def branch_commit_row(commit: CompareCommit, shared: bool, other: str | None, project: str | None = None,
                      activatable: bool = False, check: Gtk.Widget | None = None,
                      tab: Tab | None = None, tab_start: bool = False,
                      day_change: str | None = None) -> CommitRow:
    """A commit of one panel: ● only on this side, = the same change on the other
    side, ○ shared (dimmed like =, on a neutral row). `project`: group mode (M19).
    `activatable`: a click (or Enter) opens the commit in the explorer (M24), shown
    with a "›". `check`: the explorer's "Pick commits" checkbox (or a placeholder of
    the same width where a commit cannot be picked). `tab`, `tab_start`,
    `day_change`: see CommitRow (M25); without a tab, an empty space of its width
    keeps the rows aligned."""
    where = "In both branches" if shared else (f"Already in {other} (same change)" if commit.equivalent
                                                else "Only in this branch")
    prefix = f"{project}: " if project else ""
    dates = f"committed {_exact(commit.when)}"
    if commit.timestamp != commit.when:
        dates += f", written {_exact(commit.timestamp)}"  # a copied or rewritten commit
    mark = "○" if shared else ("=" if commit.equivalent else "●")
    row = CommitRow(commit, meta=commit_meta(commit, other), author=commit.author, mark=mark, project=project,
                    dimmed=shared or commit.equivalent, selectable=False,
                    activatable=activatable, chevron=activatable, check=check, tab=tab, tab_space=True,
                    tab_start=tab_start, day_change=day_change,
                    tooltip=f"{prefix}{commit.oid}\n{commit.summary}\n{commit.author}, {dates}\n{where}")
    if shared:
        row.add_css_class("gitcc-shared")
    return row


def fill_sides(left: CommitPanel, right: CommitPanel, left_own: Iterable, right_own: Iterable,
               shared: Iterable | None, pairs: Iterable[tuple[Key, Key]], names: tuple[str, str], *,
               more: bool, on_more: Callable[[], None], footer: str | None = None, checks=None,
               now: float | None = None, right_context: Iterable = ()) -> None:
    """Both panels at once (M25): each side's own commits and the shared ones (None:
    "Only differences") by time, with the tabs that link a commit across the two.
    `names`: (left branch, right branch), for "also in develop". `pairs`: the "="
    pairs as keys. `checks`: the left panel's Pick commits boxes (explorer).
    `right_context`: group mode, the commits of the projects without the left
    branch (owner, 2026-12-08): on the right by time like shared ones, neutral and
    without a tab (nothing on the left to link to), also with "Only differences"."""
    now = time.time() if now is None else now
    pairs = list(pairs)
    context = list(right_context)
    right_shared = [*(shared or []), *context] if shared is not None or context else None
    left_items, right_items = timeline.side(left_own, shared), timeline.side(right_own, right_shared)
    left_tabs, right_tabs = timeline.tabs(left_items, right_items, pairs, names)
    left_partners, right_partners = timeline.partners(left_items, right_items, pairs)
    left.fill(timeline.with_gaps(left_items, now), left_tabs, names[1], more, on_more, footer, checks)
    # The right panel's tabs at the start of its rows: a commit's two tabs face each other.
    right.fill(timeline.with_gaps(right_items, now), right_tabs, names[0], more, on_more, footer,
               tab_start=True)
    left.link(right, left_partners)
    right.link(left, right_partners)


def align_lists(first: CommitPanel, second: CommitPanel) -> None:
    """The two lists start at the same height (owner, 2026-12-07): the headers (their
    buttons differ) and the count lines (one may wrap) take the taller one's height
    in both panels."""
    for widgets in ((first._header, second._header), (first._count, second._count)):
        group = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.VERTICAL)
        for widget in widgets:
            group.add_widget(widget)


class CommitPanel(Gtk.Box):
    """`title` is the widget next to the icon in the header: the branch dropdown."""

    __gtype_name__ = "GitccCommitPanel"

    def __init__(self, title: Gtk.Widget, kind: BranchKind, empty_text: str):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, hexpand=True, spacing=2)
        # The whole panel tinted in its branch kind's color (milestone 22, F27, M6).
        self.add_css_class("gitcc-section")

        self._header = Gtk.Box(spacing=8)
        self._header.add_css_class("branch-header")
        self._icon = Gtk.Image()
        self._header.append(self._icon)
        title.set_hexpand(True)
        title.set_halign(Gtk.Align.START)
        self._header.append(title)
        self._role = Gtk.Label()
        self._role.add_css_class("caption")
        self._header.append(self._role)
        self.append(self._header)

        self._count = Gtk.Label(xalign=0, margin_start=12, margin_top=6, margin_bottom=4)
        self._count.add_css_class("heading")
        self.append(self._count)

        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.list.add_css_class("navigation-sidebar")
        self._on_activate: Callable | None = None  # (commit, project) → the explorer (M24)
        self.list.connect("row-activated", lambda _l, row: self._on_activate
                          and isinstance(row, CommitRow) and self._on_activate(row.commit, row.project))
        self._placeholder = Gtk.Label(label=empty_text, margin_top=12, margin_bottom=12, wrap=True)
        self._placeholder.add_css_class("dim-label")
        self.list.set_placeholder(self._placeholder)
        self._scroller = Gtk.ScrolledWindow(child=self.list, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.append(self._scroller)
        # Whole rows at the top, always (owner, 2026-12-07): the wheel moves by whole
        # rows; a drag of the scrollbar or a keyboard move snaps once it stops. With
        # align_lists and rows of one height, the two lists' top rows are level.
        self._adjustment = self._scroller.get_vadjustment()
        self._adjustment.connect("value-changed", self._on_scrolled)
        wheel = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL
                                          | Gtk.EventControllerScrollFlags.DISCRETE,
                                          propagation_phase=Gtk.PropagationPhase.CAPTURE)
        wheel.connect("scroll", self._on_wheel)
        self._scroller.add_controller(wheel)
        self._snap_timer = 0
        self._animation: Adw.TimedAnimation | None = None
        self._goal: float | None = None  # where the running slide ends
        self._highlighted: CommitRow | None = None
        self._partner_shown: CommitRow | None = None
        self._rows: dict[Key, CommitRow] = {}
        self._other: CommitPanel | None = None
        self.tabs: dict[Key, Tab] = {}
        self._kind: BranchKind | None = None
        self.set_kind(kind, "")

    def set_kind(self, kind: BranchKind, role: str) -> None:
        """Color and icon follow the kind of branch (CLAUDE.md §4.11)."""
        if kind is not self._kind:
            if self._kind is not None:
                self._header.remove_css_class(self._kind.css_class)
            self._header.add_css_class(kind.css_class)
            self._icon.set_from_icon_name(kind.icon)
            set_tint(self, kind)
            self._kind = kind
        self._role.set_label(role)

    def add_header_widget(self, widget: Gtk.Widget) -> None:
        """Buttons at the end of the header ("New branch…", ⋮)."""
        widget.set_valign(Gtk.Align.CENTER)
        self._header.append(widget)

    def set_count(self, text: str) -> None:
        self._count.set_label(text)

    # -- scrolling by whole rows -------------------------------------------------------

    def _row_tops(self) -> list[tuple[float, float]]:
        """(top, height) of every commit row, in list coordinates."""
        tops = []
        for row in self._rows.values():
            ok, bounds = row.compute_bounds(self.list)
            if ok:
                tops.append((bounds.get_y(), bounds.get_height()))
        return tops

    def _whole_row(self, value: float) -> float | None:
        """The top of the commit row nearest `value`, within the list's ends."""
        tops = self._row_tops()
        if not tops:
            return None
        best = min((top for top, _height in tops), key=lambda top: abs(top - value))
        adjustment = self._adjustment
        return max(adjustment.get_lower(), min(best, adjustment.get_upper() - adjustment.get_page_size()))

    def _slide_to(self, goal: float) -> None:
        """Slide to `goal` in SCROLL_MS (libadwaita skips the animation when the
        system turns animations off)."""
        if self._animation is not None:
            self._animation.pause()
        if abs(goal - self._adjustment.get_value()) < 0.5:
            self._goal = None
            return
        self._goal = goal
        target = Adw.CallbackAnimationTarget.new(lambda value: self._adjustment.set_value(value))
        self._animation = Adw.TimedAnimation.new(self, self._adjustment.get_value(), goal, SCROLL_MS, target)
        self._animation.connect("done", lambda *_: setattr(self, "_goal", None))
        self._animation.play()

    def _on_wheel(self, _controller, _dx: float, dy: float) -> bool:
        """A wheel notch (or a touchpad swipe, in notches): ROWS_PER_STEP whole rows."""
        tops = self._row_tops()
        if not dy or not tops:
            return False
        start = self._goal if self._goal is not None else self._adjustment.get_value()
        goal = self._whole_row(start + dy * ROWS_PER_STEP * tops[0][1])
        if goal is not None:
            self._slide_to(goal)
        return True

    def _on_scrolled(self, *_args) -> None:
        if self._goal is not None:
            return  # our own slide
        if self._snap_timer:
            GLib.source_remove(self._snap_timer)
        self._snap_timer = GLib.timeout_add(SNAP_DELAY_MS, self._snap)

    def _snap(self) -> bool:
        """After a drag of the scrollbar or a keyboard move: slide to the whole commit
        row nearest the top."""
        self._snap_timer = 0
        goal = self._whole_row(self._adjustment.get_value())
        if goal is not None:
            self._slide_to(goal)
        return GLib.SOURCE_REMOVE

    # -- the same commit in the other list ----------------------------------------------

    def link(self, other: CommitPanel, partners: Mapping[Key, Key]) -> None:
        """Pointing at a linked commit here lights up both it and the same commit in
        `other`, in the same tint (owner, 2026-12-07); `partners`: this list's key →
        the other list's."""
        self._other = other
        for key, partner in partners.items():
            row = self._rows.get(key)
            if row is None:
                continue
            motion = Gtk.EventControllerMotion()
            motion.connect("enter", lambda *_a, k=key, p=partner: (self.show_partner(k), other.show_partner(p)))
            motion.connect("leave", lambda *_a: (self.show_partner(None), other.show_partner(None)))
            row.add_controller(motion)

    def show_partner(self, key: Key | None) -> None:
        """Light up the commit `key` (the one pointed at, here or in the other list),
        or none."""
        if self._partner_shown is not None:
            self._partner_shown.remove_css_class("gitcc-partner")
        self._partner_shown = self._rows.get(key) if key is not None else None
        if self._partner_shown is not None:
            self._partner_shown.add_css_class("gitcc-partner")

    def highlight(self, key: Key | None) -> None:
        """Mark the commit `key` (project, id) and scroll it into view, or clear the
        mark (None): the explorer shows here the counterpart of the commit opened on
        the other side (M25)."""
        if self._highlighted is not None:
            self._highlighted.remove_css_class("gitcc-highlight")
            self._highlighted = None
        if key is None:
            return
        row = self._rows.get(key)
        if row is None:
            return
        row.add_css_class("gitcc-highlight")
        self._highlighted = row
        ok, bounds = row.compute_bounds(self.list)
        if ok:
            centered = bounds.get_y() - (self._adjustment.get_page_size() - bounds.get_height()) / 2
            goal = self._whole_row(centered)
            if goal is not None:
                self._slide_to(goal)

    def set_on_activate(self, callback: Callable | None) -> None:
        """Rows become clickable: `callback(commit, project)` (M24, the explorer)."""
        self._on_activate = callback

    def fill(self, rows: Sequence[Item], tabs: Mapping[Key, Tab], other: str | None,
             more: bool, on_more: Callable[[], None], footer: str | None = None, checks=None,
             tab_start: bool = False) -> None:
        """The items of `timeline.with_gaps` (use `fill_sides`), each commit with its
        tab (`tab_start`: at the start of the rows, mirrored) and its day change;
        `footer` a line at the end ("No common history…"), then "Show more" when
        `more`. `checks(commit, project)`: the widget in front of an own commit
        (explorer, Pick commits). The tabs stay readable in `tabs` (the explorer shows
        an open commit's tab in its view)."""
        self.list.remove_all()
        self._highlighted = self._partner_shown = None
        self._rows = {}
        self.tabs = dict(tabs)
        for item in rows:
            check = checks(item.commit, item.project) if checks is not None and not item.shared else None
            row = branch_commit_row(item.commit, item.shared, other, item.project, self._on_activate is not None,
                                    check, tabs.get(item.key), tab_start, item.gap)
            self._rows[item.key] = row
            self.list.append(row)
        if footer:
            self.list.append(separator_row(footer))
        if more:
            button = Gtk.Button(label="Show more", halign=Gtk.Align.START, css_classes=["flat"],
                                margin_start=6, tooltip_text="20 older commits of the common history")
            button.connect("clicked", lambda *_: on_more())
            self.list.append(Gtk.ListBoxRow(child=button, selectable=False, activatable=False))
