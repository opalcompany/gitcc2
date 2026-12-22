"""Repository page: every branch of the open repository in one table (M35, full spec
§9 "Repository page", approved 2026-12-19). Read-only (owner, 2026-12-19): the only
command it starts itself is Fetch; a row's menu leads to what already exists
(Open last commit…: the commit window, M38; Delete branch…, Copy name), as does "Delete a branch… ▾" (the one place
to delete a branch since 2026-12-22). A click on a row does nothing (owner,
2026-12-19: opening Branches was not useful).

Layout (top to bottom):
    statement   "Every branch here and on [☁ origin] measured against [main] [develop]"
                (group tint), then the totals line (milestone 22, rule 3: totals first)
    filters     name · where (all, only local, only on the remote, both) · Hide
                merged · Sort; "Showing n of m"; not remembered between runs;
                a line saying which modules were found and how
    table       Branch · Last commit · vs <default> · vs <each protected branch,
                on the remote and local> · Upstream · ⋮  (a Gtk.ColumnView: titles
                and cells share a column, so they line up whatever the widths;
                owner 2026-12-19); ↑↓ as pills in two colored parts (2026-12-22)
                │ always (owner, 2026-12-19), a second table on its right, one
                column per module (✓ / –): only it scrolls sideways, both scroll
                up and down together, a divider between them; with few modules
                they share the width up to the page's edge
    freshness   [Delete a branch… ▾] (owner, 2026-12-22: moved here from the
                Branches page) · "Remote branches as of the last fetch, 2 h ago" ·
                [Fetch ▾]

Read while the page is shown, again after every refresh (Repo.branch_overview,
queries only, its distances cached by commit ids); the table is refilled only when
what was read changed. Group mode: one repository at a time for now (a message).
"""

from __future__ import annotations

import time
from collections.abc import Callable

from gi.repository import Adw, Gio, GLib, GObject, Gtk, Pango

from gitcc import config
from gitcc.git import modules
from gitcc.git.models import RepoState
from gitcc.git.group_repo import GroupRepo
from gitcc.git.overview import (
    BranchRow,
    GroupBranchRow,
    Overview,
    Where,
    group_rows,
    group_shown_rows,
    group_totals_line,
    short,
    shown_rows,
    totals,
    totals_line,
)
from gitcc.git.repo import Repo
from gitcc.git.runner import GitError, explain
from gitcc.widgets import background, layout, repository_text as words, summaries
from gitcc.widgets.branch_css import (
    SEGMENT,
    SEGMENT_ZERO,
    SEGMENTED,
    BranchKind,
    author_css_class,
    distance_css_class,
    segment_css_class,
    sync_css_class,
)
from gitcc.widgets.branch_style import STATEMENT, BranchChip, Chip, Sentence, panel, set_group_tint
from gitcc.widgets.delete_menu import delete_menu, delete_menu_button
from gitcc.widgets.status_stack import StatusStack

AGE_CHARS = 9
AUTHOR_CHARS = 14
COUNT_CHARS = 11
SUBJECT_CHARS = 40  # the subject's natural width: the branches' side never takes the whole page
SPLIT_SHARE = 0.65  # at most this much of the width for the branches while modules are shown


class _Item(GObject.Object):
    """One table row for the list model: the BranchRow (in group mode the
    GroupBranchRow) and what its cells need."""

    __gtype_name__ = "GitccRepositoryItem"

    def __init__(self, row: BranchRow | GroupBranchRow, measures: tuple[str, ...], now: float, idle_days: int,
                 found: dict[str, frozenset[str]] | None, labels: tuple[str, ...] = ()):
        super().__init__()
        self.row = row
        self.measures = measures
        self.now = now
        self.idle_days = idle_days
        self.found = found  # commit id -> its modules; None while being read
        self.labels = labels  # group mode: the projects shown


_ROW_HEIGHT: list[int] = []


def _row_height() -> int:
    """The height of the ⋮ button, measured once (it follows the theme and the
    text size), for every cell of both tables."""
    if not _ROW_HEIGHT:
        button = Gtk.MenuButton(icon_name="view-more-symbolic", css_classes=["flat"])
        _ROW_HEIGHT.append(max(button.measure(Gtk.Orientation.VERTICAL, -1)[1], 24))
    return _ROW_HEIGHT[0]


def _column(title: str, fill: Callable[[Gtk.Box, _Item], None], expand: bool = False) -> Gtk.ColumnViewColumn:
    """A column whose cell is a box `fill` refills on every bind (rows are recycled).
    Every cell is as tall as the row's tallest part (the ⋮ button), so the rows of
    the two tables keep one height and stay level while they scroll together."""
    factory = Gtk.SignalListItemFactory()
    factory.connect("setup", lambda _f, item: item.set_child(Gtk.Box(spacing=layout.INNER,
                                                                       valign=Gtk.Align.CENTER,
                                                                       height_request=_row_height())))

    def bind(_factory, item: Gtk.ListItem) -> None:
        box = item.get_child()
        while (child := box.get_first_child()) is not None:
            box.remove(child)
        fill(box, item.get_item())

    factory.connect("bind", bind)
    return Gtk.ColumnViewColumn(title=title, factory=factory, expand=expand, resizable=True)


class RepositoryPage(Gtk.Box):
    __gtype_name__ = "GitccRepositoryPage"
    __gsignals__ = {
        # Open last commit… on a row (M38): (the branch, the branch to compare it
        # with: the default one, the page's first "vs" column; "" for none).
        "commit-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, str)),
    }

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._repo: Repo | None = None
        self._state: RepoState | None = None
        self._overview: Overview | None = None
        self._token = 0
        self._measures: tuple[str, ...] = ()
        self._measure_columns: list[Gtk.ColumnViewColumn] = []
        self._left_group: bool | None = None  # which left columns are in place
        self._left_columns: list[Gtk.ColumnViewColumn] = []
        # Modules (M36): read after every reading of the branches; one column each.
        self._found: dict[str, frozenset[str]] | None = None
        self._modules_token = 0
        # The right-hand table: the modules, or in group mode the projects.
        self._right_key: tuple = ()
        self._right_columns: list[Gtk.ColumnViewColumn] = []
        # Group mode (owner, 2026-12-19): every project's branches, the projects in
        # the modules' place; the sidebar's project filter narrows the columns.
        self._group: GroupRepo | None = None
        self._group_rows: tuple[GroupBranchRow, ...] | None = None
        self._group_error: str | None = None
        self._projects_shown: set[str] | None = None

        actions = Gio.SimpleActionGroup()
        for name, handler in (("open-tip", lambda name: self.emit("commit-requested", name, self._compare_name())),
                              ("copy", lambda name: self.get_clipboard().set(name))):
            action = Gio.SimpleAction.new(name, GLib.VariantType.new("s"))
            action.connect("activate", lambda _a, p, h=handler: h(p.get_string()))
            actions.add_action(action)
        self.insert_action_group("repository", actions)

        self._stack = StatusStack(self._build_body(), "gitcc-branch-symbolic", loading_title="Reading the branches…")
        self.append(self._stack)
        self.append(self._build_freshness())
        self.connect("map", lambda *_: self._load())

    # =========================================================================
    # Construction
    # =========================================================================

    def _build_body(self) -> Gtk.Widget:
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        statement = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER,
                            margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                            margin_top=layout.GAP, css_classes=[STATEMENT])
        self._statement = statement
        self._sentence = Sentence()
        statement.append(self._sentence)
        self._totals = Gtk.Label(xalign=0, wrap=True, css_classes=["dim-label"])
        statement.append(self._totals)
        body.append(statement)

        filters = Gtk.Box(spacing=layout.GAP, margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                          margin_top=layout.GAP)
        self._filters = filters
        self._search = Gtk.SearchEntry(placeholder_text="Filter by name", width_chars=20)
        self._search.update_property([Gtk.AccessibleProperty.LABEL], ["Filter the branches by name"])
        self._search.connect("search-changed", lambda *_: self._render_rows())
        filters.append(self._search)
        self._where_choices: tuple[tuple[Where, str], ...] = words.where_choices(None)
        self._where = Gtk.DropDown(model=Gtk.StringList.new([label for _w, label in self._where_choices]),
                                   tooltip_text="Where the branches are")
        self._where.connect("notify::selected", lambda *_: self._render_rows())
        filters.append(self._where)
        self._hide_merged = Gtk.CheckButton(
            label="Hide merged",
            tooltip_text="Hide the branches whose every commit is in a protected branch (never the current one)")
        self._hide_merged.connect("toggled", lambda *_: self._render_rows())
        filters.append(self._hide_merged)
        sort_box = Gtk.Box(spacing=layout.INNER)
        sort_box.append(Gtk.Label(label="Sort:", css_classes=["dim-label"]))
        self._sort = Gtk.DropDown(model=Gtk.StringList.new([label for _s, label in words.SORT_CHOICES]))
        self._sort.update_property([Gtk.AccessibleProperty.LABEL], ["Sort the branches"])
        self._sort.connect("notify::selected", lambda *_: self._render_rows())
        sort_box.append(self._sort)
        filters.append(sort_box)
        self._showing = Gtk.Label(xalign=1, hexpand=True, css_classes=["dim-label", "caption"])
        filters.append(self._showing)
        body.append(filters)
        self._modules_line = Gtk.Label(xalign=0, wrap=True, margin_start=layout.PAGE_MARGIN,
                                       margin_end=layout.PAGE_MARGIN, margin_top=layout.INNER,
                                       css_classes=["dim-label", "caption"])
        body.append(self._modules_line)

        # Two tables on one list (owner, 2026-12-19: "limit the scrollbar to the
        # modules"): the branches on the left stay put, the modules on the right
        # scroll sideways; one vertical scroll moves both, rows of one height.
        self._store = Gio.ListStore(item_type=_Item)
        rows = Gtk.NoSelection(model=self._store)
        self._table = Gtk.ColumnView(model=rows, show_row_separators=True, reorderable=False,
                                     css_classes=["data-table"])
        self._table.update_property([Gtk.AccessibleProperty.LABEL], ["Branches"])
        self._set_left_columns(group=False)
        self._modules_table = Gtk.ColumnView(model=rows, show_row_separators=True, reorderable=False,
                                             css_classes=["data-table"])
        self._modules_table.update_property([Gtk.AccessibleProperty.LABEL], ["Modules of each branch"])
        self._left = Gtk.ScrolledWindow(child=self._table, vexpand=True,
                                        hscrollbar_policy=Gtk.PolicyType.NEVER)
        self._right = Gtk.ScrolledWindow(child=self._modules_table, vexpand=True, visible=False,
                                         vadjustment=self._left.get_vadjustment())
        self._split = Gtk.Paned(start_child=self._left, end_child=self._right, vexpand=True,
                                resize_start_child=True, shrink_start_child=False,
                                resize_end_child=True, shrink_end_child=True)
        self._empty = Gtk.Label(label="No branch matches the filters", margin_top=layout.GAP,
                                margin_bottom=layout.GAP, css_classes=["dim-label"], visible=False)
        table = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        table.append(self._split)
        table.append(self._empty)
        frame = panel(table, start=layout.PAGE_MARGIN, end=layout.PAGE_MARGIN)
        frame.set_vexpand(True)
        frame.set_margin_top(layout.GAP)
        body.append(frame)
        return body

    def _build_freshness(self) -> Gtk.Widget:
        fresh = Gtk.Box(spacing=layout.INNER, margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                        margin_top=layout.INNER, margin_bottom=layout.GAP)
        # Deleting a branch lives here (owner, 2026-12-22; it left the Branches
        # page): this button and each row's ⋮, both through win.delete-branch.
        self._delete_menu = delete_menu_button("Delete one of the local branches (never the current one or a "
                                               "protected one)")
        self._deletable: tuple[str, ...] | None = None
        fresh.append(self._delete_menu)
        self._fresh_icon = Gtk.Image(icon_name="dialog-warning-symbolic", css_classes=["warning"], visible=False)
        fresh.append(self._fresh_icon)
        self._fresh = Gtk.Label(xalign=1, hexpand=True, wrap=True, css_classes=["caption"])
        fresh.append(self._fresh)
        menu = Gio.Menu()
        menu.append("Fetch all remotes", "win.fetch-all")
        fresh.append(Adw.SplitButton(label="Fetch", action_name="win.fetch", menu_model=menu,
                                     tooltip_text="Fetch the selected remote: brings its branches up to date here"))
        return fresh

    # =========================================================================
    # Called by the window
    # =========================================================================

    def set_repo(self, repo: Repo | None) -> None:
        self._repo = repo
        self._state = None
        self._overview = None
        self._deletable = None
        self._delete_menu.set_menu_model(None)
        self._token += 1
        self._search.set_text("")
        self._where.set_selected(0)
        self._hide_merged.set_active(False)
        self._sort.set_selected(0)
        self._found = None
        self._modules_token += 1
        self._set_right_columns(())
        self._modules_line.set_label("")
        self._store.remove_all()

    def set_group_repo(self, group: GroupRepo | None) -> None:
        """Group mode on (the linked group) or off (None): one row per branch name
        of any project, a column per project (owner, 2026-12-19)."""
        self._group = group
        self._group_rows = None
        self._group_error = None
        self._projects_shown = None
        self._deletable = None  # its empty words differ by mode
        self._token += 1
        self._modules_token += 1
        self._store.remove_all()
        self._set_right_columns(())
        self._set_left_columns(group=group is not None)
        self._modules_line.set_label("")
        self._modules_line.set_visible(group is None)
        for widget in (self._where, self._hide_merged):  # one repository's notions
            widget.set_visible(group is None)
        if self.get_mapped():
            self._load()

    def set_projects_shown(self, shown: set[str] | None) -> None:
        """Group mode: the sidebar's project filter (the project columns shown, and
        the branches of those projects); never what an action does."""
        self._projects_shown = None if shown is None else set(shown)
        if self._group is not None:
            self._render()

    def set_group(self, group_color: str | None) -> None:
        """Palette name of the open repository's group, or None (§4.11)."""
        set_group_tint(self._statement, group_color)

    def update(self, state: RepoState | None) -> None:
        """Called by the window after every refresh."""
        self._state = state
        self._render_freshness()
        if self.get_mapped():
            self._load()

    def set_narrow(self, narrow: bool) -> None:
        """Narrow window: the filters stack (the table scrolls sideways)."""
        self._filters.set_orientation(Gtk.Orientation.VERTICAL if narrow else Gtk.Orientation.HORIZONTAL)

    def focus_default(self) -> None:
        """Initial focus (F18): the name filter, else the message's button."""
        if self._stack.get_visible_child_name() == "body":
            self._search.grab_focus()
        else:
            self._stack.focus_button()

    # =========================================================================
    # Loading
    # =========================================================================

    def _load(self) -> None:
        self._token += 1
        if self._group is not None:
            if self._group_rows is None:
                self._stack.loading_soon()
            background.start(self._read_group(self._group, self._token))
            return
        if self._repo is None:
            return
        if self._overview is None:
            self._stack.loading_soon()
        background.start(self._read(self._repo, self._token))

    async def _read_group(self, group: GroupRepo, token: int) -> None:
        """Every project's reading (Repo.branch_overview, cached distances), joined
        by branch name; a project that cannot be read is named, the rest shown."""
        overviews, failed = [], []
        for member in group.members:
            try:
                overviews.append((member.label, await member.repo.branch_overview()))
            except (GitError, ValueError) as exc:
                failed.append(f"{member.label}: {explain(exc)}")
        if token != self._token or group is not self._group:
            return
        rows = group_rows(overviews, group.branch)
        error = f"Could not read {'; '.join(failed)}" if failed else None
        if rows != self._group_rows or error != self._group_error or \
                self._stack.get_visible_child_name() != "body":
            self._group_rows, self._group_error = rows, error
            self._render()

    async def _read(self, repo: Repo, token: int) -> None:
        try:
            result, error = await repo.branch_overview(), None
        except (GitError, ValueError) as exc:
            result, error = None, explain(exc)
        if token != self._token:
            return  # another repository, or a newer refresh is reading
        if error is not None:
            self._overview = None
            self._stack.show_message("Could not read the branches", error, "Refresh", "win.refresh")
            return
        if result != self._overview:
            self._overview = result
            self._render()
        elif self._stack.get_visible_child_name() != "body":
            self._render()
        self._load_modules()  # always shown (owner, 2026-12-19: the box went)

    def _load_modules(self) -> None:
        """The modules of every row's newer side (Repo.branch_modules: read once per
        commit; folders shared by branches read once)."""
        ov, repo = self._overview, self._repo
        if ov is None or repo is None or self._group is not None:
            return
        self._modules_token += 1
        if self._found is None:
            self._modules_line.set_label(words.modules_line(None, modules.MODULE_DEPTH, modules.MODULE_MARKERS))
        background.start(self._read_modules(repo, self._modules_token, tuple(r.newest.oid for r in ov.rows)))

    async def _read_modules(self, repo: Repo, token: int, commits: tuple[str, ...]) -> None:
        try:
            found, error = await repo.branch_modules(commits), None
        except (GitError, ValueError) as exc:
            found, error = {}, explain(exc)
        if token != self._modules_token:
            return
        if error is not None:
            self._modules_line.set_label(f"Could not look for modules: {error}")
            return
        columns = modules.module_columns(found.values())
        self._modules_line.set_label(words.modules_line(columns, modules.MODULE_DEPTH, modules.MODULE_MARKERS))
        if found != self._found or ("module", *columns) != self._right_key:
            self._found = found
            self._set_right_columns(columns, module=True)
            self._render_rows()

    def _set_right_columns(self, columns: tuple[str, ...], module: bool = True) -> None:
        """The right-hand table: one column per module (✓ or –), or in group mode per
        project; it alone scrolls sideways (owner, 2026-12-19), the branches stay in
        view on the left."""
        key = ("module" if module else "project", *columns) if columns else ()
        if key != self._right_key:
            for column in self._right_columns:
                self._modules_table.remove_column(column)
            self._right_key = key
            self._right_columns = []
            for name in columns:
                # expand: with few columns they share the width, the table's
                # background reaches the page's right edge (owner, 2026-12-19).
                if module:
                    fill = lambda box, item, m=name: box.append(_pill(words.module_cell(item.row, m, item.found)))
                else:
                    fill = lambda box, item, p=name: box.append(_pill(words.project_cell(item.row, p)))
                column = _column(name, fill, expand=True)
                self._modules_table.append_column(column)
                self._right_columns.append(column)
        shown = bool(columns)
        if shown != self._right.get_visible():
            self._right.set_visible(shown)
            # One vertical scrollbar, the right one's, while both are shown.
            self._left.set_policy(Gtk.PolicyType.NEVER,
                                  Gtk.PolicyType.EXTERNAL if shown else Gtk.PolicyType.AUTOMATIC)
            if shown:
                GLib.idle_add(self._place_split)

    def _place_split(self) -> bool:
        """The branches' side gets what it needs, at most SPLIT_SHARE of the width;
        the divider can be dragged (not remembered)."""
        width = self._split.get_width()
        if width <= 0:
            return GLib.SOURCE_CONTINUE
        _minimum, natural, _b, _b2 = self._table.measure(Gtk.Orientation.HORIZONTAL, -1)
        self._split.set_position(min(natural, int(width * SPLIT_SHARE)))
        return GLib.SOURCE_REMOVE

    # =========================================================================
    # Rendering
    # =========================================================================

    def _render(self) -> None:
        if self._group is not None:
            self._render_group()
            return
        ov = self._overview
        if ov is None:
            return
        if not ov.rows:
            self._stack.show_message("No branches yet", "Make the first commit on the Workspace page.",
                                     "Go to Workspace", "win.show-commit")
            return
        self._sentence.set_parts(_parts(words.header(ov)))
        idle_days = config.current()["repositories.idle_days"]
        self._totals.set_label(totals_line(totals(ov.rows, time.time(), idle_days), ov.remote, idle_days))
        self._set_measure_columns(ov.measures)
        self._set_deletable(words.deletable_names(ov.rows, config.current()["safety.protected_branches"]),
                            "No branch to delete (not the current or a protected one)")
        choices = words.where_choices(ov.remote)
        if choices != self._where_choices:
            selected = self._where.get_selected()
            self._where_choices = choices
            self._where.set_model(Gtk.StringList.new([label for _w, label in choices]))
            self._where.set_selected(selected)
        self._stack.show_body()
        self._render_rows()

    def _shown_labels(self) -> tuple[str, ...]:
        """The group's projects the sidebar's filter shows, in the group's order."""
        labels = tuple(self._group.labels) if self._group is not None else ()
        shown = self._projects_shown
        return labels if shown is None else tuple(label for label in labels if label in shown)

    def _render_group(self) -> None:
        group, rows = self._group, self._group_rows
        if rows is None:
            return
        if not rows:
            self._stack.show_message("No branches yet", self._group_error or "No project has a commit yet.")
            return
        labels = self._shown_labels()
        self._sentence.set_parts(_parts(words.group_header(len(group.labels), group.branch)))
        idle_days = config.current()["repositories.idle_days"]
        line = group_totals_line(rows, len(group.labels), time.time(), idle_days)
        self._totals.set_label(f"{line}. {self._group_error}" if self._group_error else line)
        self._set_right_columns(labels, module=False)
        self._set_deletable(words.deletable_names(rows, config.current()["safety.protected_branches"], group=True),
                            "No branch to delete (not the group's or a protected one)")
        self._stack.show_body()
        self._render_rows()

    def _set_deletable(self, names: tuple[str, ...], empty: str) -> None:
        """"Delete a branch… ▾": rebuilt only when the names change (an open popover
        stays). In group mode win.delete-branch acts on every project."""
        if names == self._deletable:
            return
        self._deletable = names
        self._delete_menu.set_menu_model(delete_menu(names, empty))

    def _set_left_columns(self, group: bool) -> None:
        """One repository: Branch · Last commit · vs … · Upstream · ⋮. Group mode:
        Branch · Last commit (with its project) · Projects (in n of m) · ⋮; the vs
        and Upstream columns are one number per project, not the group's."""
        if group == self._left_group:
            return
        for column in self._left_columns + self._measure_columns:
            self._table.remove_column(column)
        self._measures, self._measure_columns = (), []
        self._left_group = group
        if group:
            self._left_columns = [
                _column("Branch", _fill_group_branch), _column("Last commit", _fill_group_last, expand=True),
                _column("Projects", lambda box, item: box.append(
                    _pill(words.presence_cell(item.row, item.labels)))),
                _column("", _fill_group_menu)]
        else:
            self._left_columns = [
                _column("Branch", _fill_branch), _column("Last commit", _fill_last, expand=True),
                _column("Upstream", lambda box, item: box.append(_pill(words.upstream_cell(item.row)))),
                _column("", _fill_menu)]
        for column in self._left_columns:
            self._table.append_column(column)

    def _compare_name(self) -> str:
        """What "Open last commit…" compares with first (M38): the default branch,
        the first "vs" column ("origin/main"); "" when there is none."""
        return short(self._measures[0]) if self._measures else ""

    def _set_measure_columns(self, measures: tuple[str, ...]) -> None:
        """One "vs" column per branch measured against (the default one, then each
        protected branch that exists), between Last commit and Upstream."""
        if measures == self._measures:
            return
        for column in self._measure_columns:
            self._table.remove_column(column)
        self._measures = measures
        self._measure_columns = []
        for index, measure in enumerate(measures):
            column = _column(words.measure_title(measure),
                             lambda box, item, i=index, m=measure: box.append(_pill(words.measure_cell(item.row, i, m))))
            self._table.insert_column(2 + index, column)
            self._measure_columns.append(column)

    def _render_rows(self) -> None:
        if self._group is not None:
            self._render_group_rows()
            return
        ov = self._overview
        if ov is None:
            return
        where = self._where_choices[min(self._where.get_selected(), len(self._where_choices) - 1)][0]
        sort = words.SORT_CHOICES[min(self._sort.get_selected(), len(words.SORT_CHOICES) - 1)][0]
        rows = shown_rows(ov.rows, self._search.get_text(), where, self._hide_merged.get_active(), sort)
        self._showing.set_label(words.showing_text(len(rows), len(ov.rows)))
        now = time.time()
        idle_days = config.current()["repositories.idle_days"]
        self._store.splice(0, self._store.get_n_items(),
                           [_Item(row, ov.measures, now, idle_days, self._found) for row in rows])
        self._empty.set_visible(not rows)

    def _render_group_rows(self) -> None:
        all_rows = self._group_rows
        if all_rows is None:
            return
        labels = self._shown_labels()
        sort = words.SORT_CHOICES[min(self._sort.get_selected(), len(words.SORT_CHOICES) - 1)][0]
        rows = group_shown_rows(all_rows, self._search.get_text(), sort,
                                None if self._projects_shown is None else set(labels))
        self._showing.set_label(words.showing_text(len(rows), len(all_rows)))
        now = time.time()
        idle_days = config.current()["repositories.idle_days"]
        self._store.splice(0, self._store.get_n_items(),
                           [_Item(row, (), now, idle_days, None, labels) for row in rows])
        self._empty.set_visible(not rows)

    def _render_freshness(self) -> None:
        state = self._state
        text, warn = summaries.freshness(state.last_fetch if state else None,
                                         config.current()["fetch.warning_hours"], time.time())
        self._fresh.set_label(text)
        self._fresh_icon.set_visible(warn)
        for css in ("warning", "dim-label"):
            self._fresh.remove_css_class(css)
        self._fresh.add_css_class("warning" if warn else "dim-label")


# =============================================================================
# Cells
# =============================================================================


_CHIP_KINDS = {"remote": BranchKind.REMOTE, "remote-branch": BranchKind.REMOTE,
               "local-branch": BranchKind.LOCAL, "current-branch": BranchKind.CURRENT}


def _parts(header: tuple[tuple[str, str], ...]) -> list:
    """repository_text's header parts as a Sentence's words and chips."""
    return [Chip(text, _CHIP_KINDS[kind]) if kind in _CHIP_KINDS else text for kind, text in header]


def _fill_group_branch(box: Gtk.Box, item: _Item) -> None:
    """Group mode: the branch name as a chip (the group's branch teal, local in some
    project blue, only on the remotes purple), "idle" with its words."""
    row = item.row
    kind = BranchKind.CURRENT if row.current else BranchKind.LOCAL if row.has_local else BranchKind.REMOTE
    box.append(BranchChip(row.name, kind))
    if row.idle(item.now, item.idle_days):
        mark = Gtk.Box(spacing=2, css_classes=["dim-label"],
                       tooltip_text=f"Idle: no commit in any project for more than {item.idle_days} days")
        mark.append(Gtk.Image(icon_name="document-open-recent-symbolic"))
        mark.append(Gtk.Label(label="idle", css_classes=["caption"]))
        box.append(mark)
    box.update_property([Gtk.AccessibleProperty.LABEL],
                        [f"{row.name}. {words.presence_cell(row, item.labels).tooltip}"])


def _fill_group_last(box: Gtk.Box, item: _Item) -> None:
    """The newest commit of the branch in any project: age, author, project, subject."""
    label, newest = item.row.newest
    idle = item.row.idle(item.now, item.idle_days)
    box.append(Gtk.Label(label=summaries.age_text(item.now - newest.date), xalign=0, width_chars=AGE_CHARS,
                         css_classes=["dim-label", "numeric"]))
    box.append(Gtk.Label(label=newest.author, xalign=0, width_chars=AUTHOR_CHARS, max_width_chars=AUTHOR_CHARS,
                         ellipsize=Pango.EllipsizeMode.END, css_classes=[author_css_class(newest.author)]))
    box.append(Gtk.Label(label=label, css_classes=["gitcc-pill", "caption"], tooltip_text=f"In {label}"))
    box.append(Gtk.Label(label=newest.subject, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END,
                         max_width_chars=SUBJECT_CHARS, tooltip_text=f"{label}, {short(newest.ref)}: {newest.subject}",
                         css_classes=["dim-label"] if idle else []))


def _fill_group_menu(box: Gtk.Box, item: _Item) -> None:
    """⋮ Delete <branch>… (the group's Delete branch…, every project), Copy name."""
    row = item.row
    menu = Gio.Menu()
    deletable = words.group_deletable(row)
    if deletable:
        delete = Gio.MenuItem.new(f"Delete {deletable}…", None)
        delete.set_action_and_target_value("win.delete-branch", GLib.Variant("s", deletable))
        menu.append_item(delete)
    copy = Gio.MenuItem.new("Copy name", None)
    copy.set_action_and_target_value("repository.copy", GLib.Variant("s", row.name))
    menu.append_item(copy)
    more = Gtk.MenuButton(icon_name="view-more-symbolic", menu_model=menu, css_classes=["flat"],
                          tooltip_text=f"More for {row.name}")
    more.update_property([Gtk.AccessibleProperty.LABEL], [f"More for {row.name}"])
    box.append(more)


def _fill_branch(box: Gtk.Box, item: _Item) -> None:
    """The branch's chip (the current one teal, a local one blue, a remote-only one
    purple), a cloud-only chip when it is on the remote too, "idle" with its words."""
    row = item.row
    if row.local is not None:
        box.append(BranchChip(row.name, BranchKind.CURRENT if row.current else BranchKind.LOCAL))
        also = words.also_on(row)
        if also:
            cloud = Gtk.Box(tooltip_text=also, valign=Gtk.Align.CENTER,
                            css_classes=["branch-chip", BranchKind.REMOTE.css_class])
            cloud.append(Gtk.Image(icon_name=BranchKind.REMOTE.icon))
            cloud.update_property([Gtk.AccessibleProperty.LABEL], [also])
            box.append(cloud)
    else:
        box.append(BranchChip(row.name, BranchKind.REMOTE))
    idle = words.idle_text(row, item.now, item.idle_days)
    if idle:
        mark = Gtk.Box(spacing=2, tooltip_text=idle, css_classes=["dim-label"])
        mark.append(Gtk.Image(icon_name="document-open-recent-symbolic"))
        mark.append(Gtk.Label(label="idle", css_classes=["caption"]))
        box.append(mark)
    box.update_property([Gtk.AccessibleProperty.LABEL],
                        [words.row_label(row, item.measures, item.now, item.idle_days)])


def _fill_last(box: Gtk.Box, item: _Item) -> None:
    """Age, author in its color, subject of the row's newer side."""
    newest = item.row.newest
    idle = item.row.idle(item.now, item.idle_days)
    box.append(Gtk.Label(label=words.age_of(item.row, item.now), xalign=0, width_chars=AGE_CHARS,
                         css_classes=["dim-label", "numeric"]))
    box.append(Gtk.Label(label=newest.author, xalign=0, width_chars=AUTHOR_CHARS, max_width_chars=AUTHOR_CHARS,
                         ellipsize=Pango.EllipsizeMode.END, css_classes=[author_css_class(newest.author)]))
    box.append(Gtk.Label(label=newest.subject, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END,
                         max_width_chars=SUBJECT_CHARS,
                         tooltip_text=f"{short(newest.ref)}: {newest.subject}",
                         css_classes=["dim-label"] if idle else []))


def _fill_menu(box: Gtk.Box, item: _Item) -> None:
    """⋮ Open last commit… (the commit window, M38), Delete <branch>… (local, not
    the current one), Copy name."""
    row = item.row
    menu = Gio.Menu()
    source = words.tip_source(row)
    if source:
        tip = Gio.MenuItem.new("Open last commit…", None)
        tip.set_action_and_target_value("repository.open-tip", GLib.Variant("s", source))
        menu.append_item(tip)
    deletable = words.deletable(row)
    if deletable:
        delete = Gio.MenuItem.new(f"Delete {deletable}…", None)
        delete.set_action_and_target_value("win.delete-branch", GLib.Variant("s", deletable))
        menu.append_item(delete)
    copy = Gio.MenuItem.new("Copy name", None)
    copy.set_action_and_target_value("repository.copy", GLib.Variant("s", row.name))
    menu.append_item(copy)
    more = Gtk.MenuButton(icon_name="view-more-symbolic", menu_model=menu, css_classes=["flat"],
                          tooltip_text=f"More for {row.name}")
    more.update_property([Gtk.AccessibleProperty.LABEL], [f"More for {row.name}"])
    box.append(more)


def _segment_class(tone: str) -> str:
    """repository_text's "distance-ahead" / "sync-behind" -> the part's CSS class."""
    if tone.startswith(words.DISTANCE):
        return segment_css_class("distance", tone.removeprefix(words.DISTANCE))
    return segment_css_class("sync", tone.removeprefix(words.SYNC))


def _pill(cell: words.Cell) -> Gtk.Widget:
    """A cell as a pill in its tone (the band's sync colors, or the Delete branch…
    distance colors), the numbers or words always written; "–" plain. A cell with
    parts (owner, 2026-12-22: "more expressive"): ↑ and ↓ side by side in one pill,
    each in its own stronger color and bold when it counts, plain when zero."""
    if cell.segments:
        pill = Gtk.Box(css_classes=["gitcc-pill", SEGMENTED], tooltip_text=cell.tooltip, valign=Gtk.Align.CENTER)
        for text, tone in cell.segments:
            part = Gtk.Label(label=text, css_classes=["caption", "numeric", SEGMENT])
            part.add_css_class(_segment_class(tone) if tone else SEGMENT_ZERO)
            pill.append(part)
        pill.update_property([Gtk.AccessibleProperty.LABEL], [cell.tooltip])
        return pill
    label = Gtk.Label(label=cell.text, ellipsize=Pango.EllipsizeMode.END, max_width_chars=COUNT_CHARS,
                      css_classes=["caption", "numeric"])
    if cell.text == words.NONE:
        label.add_css_class("dim-label")
        label.set_tooltip_text(cell.tooltip)
        return label
    pill = Gtk.Box(css_classes=["gitcc-pill"], tooltip_text=cell.tooltip)
    if cell.tone and cell.tone.startswith(words.DISTANCE):
        pill.add_css_class(distance_css_class(cell.tone.removeprefix(words.DISTANCE)))
    elif cell.tone is not None:
        pill.add_css_class(sync_css_class(cell.tone))
    pill.append(label)
    return pill
