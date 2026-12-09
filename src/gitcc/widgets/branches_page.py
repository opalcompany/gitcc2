"""Branches page: the current branch on the right, any other branch on the left, and
merging the left one into the current one. See CLAUDE.md §4.6 and the revised page
(full spec §9, mockup M18, approved 2026-12-03).

Layout (top to bottom):
    freshness row   "Remote branches as of the last fetch, 3 h ago" · [Fetch ▾]
                    (no automatic fetch: the user fetches)
    two panels      source (any branch, dropdown; ⋮ on a local one: New branch from
                    here…, Delete) → current branch (dropdown of the local branches:
                    choosing one switches to it; New branch…, ⋮ Delete branch ▸); each
                    lists its own commits first, then the common history dimmed, "Show more"
    options         "Only differences" (hides the common history)
    action bar      "Merge [source] → into [current]", the dry run, the exact command,
                    [Merge ▾] with the mode (merge commit, fast-forward only, squash)

Merges go only from left to right (owner, 2026-12-03). The comparison is loaded while
the page is visible, again after every refresh; the dry run (debounced) when what it
depends on changes. While a merge or cherry-pick is stopped on conflicts, the page
shows that state instead (InProgressView). The page only reports requests; the window
confirms and runs them.
"""

from __future__ import annotations

import time

from gi.repository import Adw, Gio, GLib, GObject, Gtk, Pango

from gitcc import config
from gitcc.git.merge import (
    STRATEGIES,
    Strategy,
    Verdict,
    ff_hint,
    into_protected,
    merge_args,
    merge_blocked,
    overwrite_refused,
    verdict,
)
from gitcc.git.models import BranchComparison, MergePreview, Operation, RepoState
from gitcc.git.repo import COMMON_HISTORY, Repo
from gitcc.git.runner import GitError, display_command, explain
from gitcc.widgets import background, layout, summaries
from gitcc.widgets.branch_style import branch_dropdown
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.branch_panels import NO_COMMON_HISTORY, CommitPanel, align_lists, fill_sides
from gitcc.widgets.branch_style import STATEMENT, Chip, Dim, Sentence, set_group_tint
from gitcc.widgets.dry_run_line import DryRunLine
from gitcc.widgets.group_branches_view import GroupBranchesView
from gitcc.widgets.in_progress_view import InProgressView
from gitcc.widgets.status_stack import StatusStack
from gitcc.widgets.warning_line import WarningLine

PREVIEW_DELAY_MS = 300

_TITLES = {strategy: title for strategy, title, _d in STRATEGIES}


class BranchesPage(Adw.Bin):
    __gtype_name__ = "GitccBranchesPage"

    __gsignals__ = {
        # (source, Strategy, predicted conflicts tuple[str], incoming commits)
        "merge-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, object, object, int)),
        "switch-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),  # a local branch
        "group-switch-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),  # group mode
        # The explorer window (M24): ("left" / "right" / "" for none, full id or "")
        "explore-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, str)),
        # Group mode (explorer step B): (side, project, full id), "" for none
        "group-explore-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, str, str)),
        "group-merge-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, object, object)),
        "group-overwrite-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "overwrite-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),  # its remote branch
        "abort-requested": (GObject.SignalFlags.RUN_FIRST, None, (object,)),  # Operation
        "continue-requested": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "refresh-requested": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self):
        super().__init__()
        self._repo: Repo | None = None
        self._state: RepoState | None = None
        self._sources: list[str] = []
        self._local_sources: set[str] = set()
        self._locals: list[str] = []  # the right panel's dropdown
        self._wanted_source: str | None = None  # preselection requested by the window
        self._strategy = Strategy.FAST_FORWARD
        self._only_differences: dict[str, bool] = {}  # per repository, while gitcc runs
        self._common = COMMON_HISTORY

        self._comparison: BranchComparison | None = None
        self._comparison_error: str | None = None
        self._compare_token = 0
        self._comparing = False

        self._merge_preview: MergePreview | None = None
        self._merge_key: tuple | None = None
        self._merge_error: str | None = None
        self._preview_running = False
        self._preview_token = 0
        self._timer = 0
        self._filling = False
        self._busy = False

        # Messages come with the step that helps (F8): Go to Commit, Fetch…
        self._stack = StatusStack(self._build_body(), "gitcc-branch-symbolic")
        self._in_progress = InProgressView()
        self._in_progress.connect("abort-requested", lambda _v, op: self.emit("abort-requested", op))
        self._in_progress.connect("continue-requested", lambda *_: self.emit("continue-requested"))
        self._in_progress.connect("refresh-requested", lambda *_: self.emit("refresh-requested"))
        self._stack.add_named(self._in_progress, "in-progress")
        # Group mode (M19, step 3a): the group's own view.
        self._group_view = GroupBranchesView()
        self._group_view.connect("switch-requested", lambda _v, name: self.emit("group-switch-requested", name))
        self._group_view.connect("merge-requested", lambda _v, source, strategy, preview:
                                 self.emit("group-merge-requested", source, strategy, preview))
        self._group_view.connect("overwrite-requested", lambda _v, source:
                                 self.emit("group-overwrite-requested", source))
        self._group_view.connect("explore-requested", lambda _v, side, project, oid:
                                 self.emit("group-explore-requested", side, project, oid))
        self._stack.add_named(self._group_view, "group")
        self._group = None
        self.set_child(self._stack)

        actions = Gio.SimpleActionGroup()
        strategy = Gio.SimpleAction.new_stateful("strategy", GLib.VariantType.new("s"),
                                                 GLib.Variant("s", self._strategy.value))
        strategy.connect("change-state", self._on_strategy_changed)
        actions.add_action(strategy)
        self.insert_action_group("branches", actions)
        self.connect("map", lambda *_: self._load())

    # =========================================================================
    # Construction
    # =========================================================================

    def _build_body(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)

        # -- freshness: how old the remote branches are, and Fetch -------------------
        fresh = Gtk.Box(spacing=layout.INNER, margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                        margin_top=layout.GAP)
        self._fresh_icon = Gtk.Image(icon_name="dialog-warning-symbolic", css_classes=["warning"], visible=False)
        fresh.append(self._fresh_icon)
        self._fresh = Gtk.Label(xalign=0, hexpand=True, wrap=True, css_classes=["caption"])
        fresh.append(self._fresh)
        menu = Gio.Menu()
        menu.append("Fetch all remotes", "win.fetch-all")
        fetch = Adw.SplitButton(label="Fetch", action_name="win.fetch", menu_model=menu,
                                tooltip_text="Fetch the selected remote: brings its branches up to date here")
        fresh.append(fetch)
        page.append(fresh)

        # -- panels: source → current ---------------------------------------------------
        self._source, self._source_model = branch_dropdown()
        self._source.set_tooltip_text("Any branch, local or remote: the one to merge into the current branch")
        self._source.connect("notify::selected", self._on_source_selected)
        self._left = CommitPanel(self._source, BranchKind.REMOTE, "")

        self._current, self._current_model = branch_dropdown(BranchKind.CURRENT)
        self._current.set_tooltip_text("The current branch: choose another local branch to switch to it")
        self._current.connect("notify::selected", self._on_current_selected)
        self._right = CommitPanel(self._current, BranchKind.CURRENT, "")
        self._right.set_kind(BranchKind.CURRENT, "local · current")
        align_lists(self._left, self._right)
        # M24: a commit opens in the explorer window, on its side.
        self._left.set_on_activate(lambda commit, _p: self.emit("explore-requested", "left", commit.oid))
        self._right.set_on_activate(lambda commit, _p: self.emit("explore-requested", "right", commit.oid))

        # New branch… and ⋮ (Delete branch ▸ the local branches that can go) on the
        # right; ⋮ on a local source: New branch from here…, Delete. Remote branches
        # have no menu: no branch from a remote branch, no remote deletion (M18).
        self._right.add_header_widget(Gtk.Button(label="New branch…", action_name="win.new-branch",
                                                 tooltip_text="A new branch from a local branch"))
        self._right_menu = Gtk.MenuButton(icon_name="view-more-symbolic", css_classes=["flat"],
                                          tooltip_text="More branch actions")
        self._right_menu.update_property([Gtk.AccessibleProperty.LABEL], ["More branch actions"])
        self._right.add_header_widget(self._right_menu)
        self._source_menu = Gtk.MenuButton(icon_name="view-more-symbolic", css_classes=["flat"],
                                           tooltip_text="Actions on this local branch", visible=False)
        self._source_menu.update_property([Gtk.AccessibleProperty.LABEL], ["Actions on this local branch"])
        self._left.add_header_widget(self._source_menu)
        self._menu_key: tuple | None = None

        panels = Gtk.Box(spacing=layout.GAP, margin_start=layout.PAGE_MARGIN,
                         margin_end=layout.PAGE_MARGIN, margin_top=layout.GAP, vexpand=True)
        panels.append(self._left)
        arrow = Gtk.Label(label="→", valign=Gtk.Align.CENTER, tooltip_text="Merges go from left to right")
        arrow.add_css_class("title-2")
        panels.append(arrow)
        panels.append(self._right)
        self._panels_row, self._arrow = panels, arrow
        page.append(panels)

        options = Gtk.Box(spacing=layout.GAP, margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                          margin_top=layout.INNER)
        self._only = Gtk.CheckButton(label="Only differences",
                                     tooltip_text="Hide the history both branches share")
        self._only.connect("toggled", self._on_only_toggled)
        options.append(self._only)
        explore = Gtk.Button(label="Explore…", tooltip_text="Browse, compare and cherry-pick between the two "
                                                             "branches, in a window of its own")
        explore.connect("clicked", lambda *_: self.emit("explore-requested", "", ""))
        options.append(explore)
        self._status = Gtk.Label(xalign=0, hexpand=True, css_classes=["caption", "dim-label"])
        options.append(self._status)
        page.append(options)
        page.append(self._build_action_bar())
        return page

    def _build_action_bar(self) -> Gtk.Widget:
        """What happens on the left (sentence, the dry run, the command); the reason and
        the one primary action on the right, bottom right (§4.16)."""
        bar = Gtk.Box(spacing=layout.PAGE_MARGIN, margin_start=layout.PAGE_MARGIN,
                      margin_end=layout.PAGE_MARGIN, margin_top=layout.GAP, margin_bottom=layout.GAP,
                      css_classes=[STATEMENT])
        self._action_bar = bar
        what = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER, hexpand=True)
        bar.append(what)
        self._sentence = Sentence()
        what.append(self._sentence)

        head = Gtk.Box(spacing=layout.INNER)
        self._dry = DryRunLine(caption=False)
        head.append(self._dry)
        self._again = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Dry run again",
                                 css_classes=["flat"], valign=Gtk.Align.CENTER)
        self._again.update_property([Gtk.AccessibleProperty.LABEL], ["Dry run again"])
        self._again.connect("clicked", lambda *_: self._run_preview(force=True))
        head.append(self._again)
        what.append(head)
        self._summary = Gtk.Label(xalign=0, wrap=True, css_classes=["caption"])
        what.append(self._summary)
        self._hint = WarningLine()
        what.append(self._hint)
        self._protected = WarningLine()
        what.append(self._protected)
        self._command = Gtk.Label(xalign=0, selectable=True, ellipsize=Pango.EllipsizeMode.MIDDLE,
                                  css_classes=["monospace", "caption"])
        what.append(self._command)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER, valign=Gtk.Align.END)
        self._reason = Gtk.Label(xalign=1, wrap=True, max_width_chars=40, css_classes=["dim-label"])
        right.append(self._reason)
        menu = Gio.Menu()
        for strategy, title, _description in STRATEGIES:
            item = Gio.MenuItem.new(title, None)
            item.set_action_and_target_value("branches.strategy", GLib.Variant("s", strategy.value))
            menu.append_item(item)
        self._action = Adw.SplitButton(label="Merge", menu_model=menu, halign=Gtk.Align.END,
                                       dropdown_tooltip="How to merge")
        self._action.add_css_class("suggested-action")
        self._action.connect("clicked", self._on_action_clicked)
        # "The remote decides" (owner, 2026-12-03): make the current branch exactly its
        # own remote branch, without merging. Only for that pair; always confirmed.
        self._overwrite = Gtk.Button(halign=Gtk.Align.END, visible=False, css_classes=["destructive-action"])
        self._overwrite.connect("clicked", self._on_overwrite_clicked)
        buttons = Gtk.Box(spacing=layout.INNER, halign=Gtk.Align.END)
        buttons.append(self._overwrite)
        buttons.append(self._action)
        right.append(buttons)
        bar.append(right)
        return bar

    # =========================================================================
    # Public API
    # =========================================================================

    def set_repo(self, repo: Repo | None) -> None:
        self._repo = repo
        self._state = None  # the new repository's state arrives with update()
        self._wanted_source = None
        self._common = COMMON_HISTORY
        self._comparison = None
        self._comparison_error = None
        self._merge_preview = self._merge_key = self._merge_error = None
        self._filling = True
        try:
            self._only.set_active(self._only_differences.get(str(repo.root), False) if repo else False)
        finally:
            self._filling = False
        self._fill_panels()
        self._render()

    def set_group_repo(self, group) -> None:
        """Group mode on (a GroupRepo) or off (None): the page shows the group."""
        self._group = group
        self._group_view.set_group(group)
        self._render()

    def set_projects_shown(self, shown: set[str] | None) -> None:
        """Group mode: the project filter of the context band (lists only)."""
        self._group_view.set_projects_shown(shown)

    def show_group_merge(self, source: str) -> None:
        """A group pull that could not fast-forward: the group's remote branch as
        source, ready to merge."""
        self._group_view.select_source(source)

    def set_group_busy(self, busy: bool) -> None:
        self._group_view.set_busy(busy)

    def update_group(self) -> None:
        """After a refresh of any project of the group."""
        if self._group is not None:
            self._group_view.update()
            self._render()

    def update(self, state: RepoState | None) -> None:
        """Called by the window after every refresh."""
        self._state = state
        self._fill_current()
        self._fill_sources()
        self._render()
        if self.get_mapped():
            self._load()

    def show_merge(self, source: str) -> None:
        """`source` preselected (a pull that could not fast-forward)."""
        self._wanted_source = source
        if source in self._sources and source != self.source:
            self._select_source(source)
            self._wanted_source = None
            self._source_changed()
        self._render()
        if self.get_mapped():
            self._load()

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._render()

    def set_group(self, group_color: str | None) -> None:
        """Palette name of the open repository's group, or None."""
        set_group_tint(self._action_bar, group_color)
        self._group_view.set_group_color(group_color)

    def set_narrow(self, narrow: bool) -> None:
        """Narrow window (M6): source above current (↓), the button under the text."""
        self._group_view.set_narrow(narrow)
        vertical = Gtk.Orientation.VERTICAL if narrow else Gtk.Orientation.HORIZONTAL
        self._panels_row.set_orientation(vertical)
        self._arrow.set_label("↓" if narrow else "→")
        self._action_bar.set_orientation(vertical)

    def focus_default(self) -> None:
        """Initial focus (F18): the source dropdown, else the status page's button."""
        if self._usable():
            self._source.grab_focus()
        else:
            self._stack.focus_button()

    # =========================================================================
    # Branches in the dropdowns
    # =========================================================================

    def _fill_current(self) -> None:
        """The right panel: every local branch; the current one selected."""
        state = self._state
        names = [b.name for b in state.local_branches] if state else []
        head = state.head.head if state else None
        if head and head not in names:
            names.insert(0, head)  # unborn: not listed by for-each-ref yet
        self._filling = True
        try:
            if names != self._locals:
                self._locals = names
                self._current_model.splice(0, self._current_model.get_n_items(), names)
            if head in names:
                self._current.set_selected(names.index(head))
        finally:
            self._filling = False

    def _fill_sources(self) -> None:
        state = self._state
        local: list[str] = []
        sources: list[str] = []
        if state is not None:
            local = [b.name for b in state.local_branches if b.name != state.head.head]
            sources = local + [b.name for b in state.remote_branches]
        self._local_sources = set(local)
        current = self.source
        if sources != self._sources:
            self._filling = True
            try:
                self._sources = sources
                self._source_model.splice(0, self._source_model.get_n_items(), sources)
            finally:
                self._filling = False
        # The requested one (once); else keep the user's choice; else the selected
        # remote branch (usually the upstream); else the first one.
        if self._wanted_source in sources:
            current, self._wanted_source = self._wanted_source, None
        for candidate in (current, state and state.compare_ref, sources[0] if sources else None):
            if candidate in sources:
                self._select_source(candidate)
                break
        if self.source != current and current is not None:
            self._source_changed()

    def _select_source(self, name: str) -> None:
        self._filling = True
        try:
            self._source.set_selected(self._sources.index(name))
        finally:
            self._filling = False

    @property
    def source(self) -> str | None:
        index = self._source.get_selected()
        return self._sources[index] if 0 <= index < len(self._sources) else None

    def explore_source(self) -> tuple[str, BranchKind] | None:
        """The left branch and its kind, for the explorer window (M24)."""
        return (self.source, self._source_kind()) if self.source else None

    def group_explore_source(self) -> tuple[str, BranchKind] | None:
        """The same in group mode (explorer step B)."""
        return self._group_view.explore_source()

    def _source_kind(self) -> BranchKind:
        return BranchKind.LOCAL if self.source in self._local_sources else BranchKind.REMOTE

    # =========================================================================
    # Loading the comparison
    # =========================================================================

    def _usable(self) -> bool:
        """The comparison view is shown (not a message or the in-progress view)."""
        return self._stack.get_visible_child_name() == "body"

    def _load(self) -> None:
        self._compare_token += 1
        source = self.source
        if self._repo is None or source is None or not self._usable():
            return
        self._comparing = True
        GLib.timeout_add(PREVIEW_DELAY_MS, self._show_comparing, self._compare_token)
        background.start(self._load_comparison(self._repo, self._compare_token, source, self._common))

    def _show_comparing(self, token: int) -> bool:
        """Comparing takes more than 300 ms (F7): say so."""
        if token == self._compare_token and self._comparing:
            self._status.set_label("Comparing…")
        return GLib.SOURCE_REMOVE

    async def _load_comparison(self, repo: Repo, token: int, source: str, common: int) -> None:
        try:
            comparison, error = await repo.compare(source, common), None
        except (GitError, ValueError) as exc:
            comparison, error = None, explain(exc)
        if token != self._compare_token:
            return  # the source changed meanwhile, or a newer refresh is loading
        self._comparing = False
        self._comparison_error = error
        if comparison != self._comparison:
            self._comparison = comparison
            self._fill_panels()
        self._render()
        self._maybe_preview()

    def _fill_panels(self) -> None:
        comparison = self._comparison
        state = self._state
        if comparison is None:
            for side in (self._left, self._right):
                side.list.remove_all()
                side.set_count("")
            return
        current = state.head.head if state else None
        shared = None if self._only.get_active() else comparison.common
        more = "more than " if comparison.truncated else ""
        fill_sides(self._left, self._right, comparison.source_commits, comparison.current_commits, shared,
                   [((None, a), (None, b)) for a, b in comparison.pairs], (comparison.source, current or ""),
                   more=comparison.common_more and shared is not None, on_more=self._show_more,
                   footer=NO_COMMON_HISTORY if comparison.base is None and shared is not None else None)
        same = sum(1 for c in comparison.source_commits if c.equivalent)
        left = f"{more}{summaries.plural(len(comparison.source_commits), 'commit')} only here"
        if same:
            left += f" · {same} already in {current}"
        self._left.set_count(left)
        self._right.set_count(f"{more}{summaries.plural(len(comparison.current_commits), 'commit')} only here")

    def _show_more(self) -> None:
        # The comparison may hold more than asked (M25: down to the oldest own commit).
        shown = len(self._comparison.common) if self._comparison else 0
        self._common = max(self._common, shown) + COMMON_HISTORY
        self._load()

    # =========================================================================
    # Dry run
    # =========================================================================

    def _merge_key_now(self) -> tuple | None:
        state, comparison = self._state, self._comparison
        if state is None or comparison is None or comparison.source != self.source:
            return None
        return (state.head.oid, comparison.source, comparison.tip)

    def _merge_current(self) -> bool:
        return self._merge_key is not None and self._merge_key == self._merge_key_now()

    def _maybe_preview(self) -> None:
        """Schedule the dry run if what it depends on changed."""
        if not self.get_mapped() or not self._usable():
            return
        if self._merge_key_now() is None or self._merge_current():
            return
        if self._timer:
            GLib.source_remove(self._timer)
        self._timer = GLib.timeout_add(PREVIEW_DELAY_MS, self._on_timer)

    def _on_timer(self) -> bool:
        self._timer = 0
        self._run_preview()
        return GLib.SOURCE_REMOVE

    def _run_preview(self, force: bool = False) -> None:
        repo = self._repo
        key = self._merge_key_now()
        if repo is None or key is None or (not force and self._merge_current()):
            return
        self._merge_key = key
        self._preview_token += 1
        self._preview_running = True
        self._render()
        background.start(self._load_preview(repo, key, self._preview_token))

    async def _load_preview(self, repo: Repo, key: tuple, token: int) -> None:
        try:
            preview, error = await repo.merge_preview(key[1]), None
        except (GitError, ValueError) as exc:
            preview, error = None, explain(exc)
        if token != self._preview_token:
            return  # a newer dry run started meanwhile
        self._merge_preview, self._merge_error = preview, error
        self._preview_running = False
        self._render()
        self._maybe_preview()

    # =========================================================================
    # Rendering
    # =========================================================================

    def _render(self) -> None:
        state = self._state
        self._render_freshness()
        if self._group is not None:
            self._render_group()
            return
        if state is not None and state.operation in (Operation.MERGE, Operation.CHERRY_PICK):
            self._stack.set_visible_child_name("in-progress")
            self._in_progress.update(self._repo, state)
            return
        message = summaries.branches_message(state, bool(self._sources))
        if message is not None:
            self._stack.show_message(message.title, message.description, message.button, message.action)
            return
        self._stack.set_visible_child_name("body")

        current, source = state.head.head or "", self.source or ""
        kind = self._source_kind()
        self._render_menus(current, source if kind is BranchKind.LOCAL else None)
        self._left.set_kind(kind, "local · source" if kind is BranchKind.LOCAL else "remote · source")
        self._status.set_label(self._comparison_error or "")
        self._sentence.set_parts(["Merge", Chip(source, kind), "→ into", Chip(current, BranchKind.CURRENT),
                                  Dim(_TITLES[self._strategy].lower())])

        self._command.set_label(display_command(["git", *merge_args(source, self._strategy)]) if source else "")
        fresh = self._merge_current()
        preview = self._merge_preview if fresh else None
        result = verdict(preview, self._strategy) if preview else None
        self._set_badge(result, self._merge_error if fresh else None)
        if preview is not None and self._comparison is not None and self._comparison.changes is not None:
            files = len({f.path for f in self._comparison.changes.files} | set(preview.conflicts))
            self._summary.set_label("\n".join(summaries.merge_summary(
                len(preview.commits), preview.truncated, files, preview.conflicts)))
        else:
            self._summary.set_label("")
        self._summary.set_visible(bool(self._summary.get_label()))

        self._hint.set_text(ff_hint(preview, self._strategy))

        # Overwrite: only with the current branch's own remote branch; usable when it
        # would change something (own commits, missing commits, or local edits).
        comparison = self._comparison
        dirty = any(c.is_tracked_change for c in state.status.changes)
        differs = dirty or (comparison is not None and comparison.source == source
                            and bool(comparison.current_commits or comparison.source_commits))
        refused = overwrite_refused(state, source, [r.name for r in state.remotes]) \
            if kind is BranchKind.REMOTE else "a local branch"
        # Always in sight with the branch's own remote branch on the left (owner,
        # 2026-12-03: a hidden button cannot be found); off when there is nothing to do.
        self._overwrite.set_label(f"Overwrite with {source}…")
        self._overwrite.set_tooltip_text(
            f"Make {current} exactly {source}, without merging: its own commits and uncommitted "
            "changes are thrown away (listed before anything happens)" if differs
            else f"{current} is already exactly {source}: nothing to overwrite")
        self._overwrite.set_visible(refused is None)
        self._overwrite.set_sensitive(differs and not self._busy)

        protected = into_protected(current, config.current()["safety.protected_branches"])
        self._protected.set_text(f"{current} is a protected branch: you will be asked to confirm."
                                 if protected else None)

        reason = merge_blocked(state)
        self._reason.set_label(reason or "")
        self._reason.set_visible(reason is not None)
        can_run = (reason is None and result is not None and result.can_run
                   and not self._preview_running and not self._busy)
        risky = bool(result and result.risky)
        self._action.set_label("Merge anyway…" if risky else ("Merge…" if protected else "Merge"))
        for css in ("suggested-action", "destructive-action"):
            self._action.remove_css_class(css)
        self._action.add_css_class("destructive-action" if risky else "suggested-action")
        self._action.set_sensitive(can_run)
        self._again.set_sensitive(not self._preview_running and source != "")

    def _render_group(self) -> None:
        """Group mode: the group's view, unless a project has an operation in
        progress (its own view, in Project mode, finishes or aborts it)."""
        busy = [(m.label, m.repo.state.operation) for m in self._group.members
                if m.repo.state is not None and m.repo.state.operation is not Operation.NONE]
        if busy:
            names = ", ".join(f"{label} ({op.value})" for label, op in busy)
            self._stack.show_message("An operation is in progress",
                                     f"In {names}. Switch the header to Project, open that project, and "
                                     "finish or abort it there; then the group's branches are shown again.")
            return
        self._stack.set_visible_child_name("group")

    def _render_menus(self, current: str, local_source: str | None) -> None:
        """The ⋮ menus (win.* actions; the window asks before deleting). Rebuilt only
        when the branches change, so an open popover is not replaced."""
        protected = set(config.current()["safety.protected_branches"])
        deletable = [n for n in self._locals if n != current and n not in protected]
        key = (tuple(deletable), local_source, local_source in protected)
        if key == self._menu_key:
            return
        self._menu_key = key
        delete = Gio.Menu()
        for name in deletable:
            item = Gio.MenuItem.new(name, None)
            item.set_action_and_target_value("win.delete-branch", GLib.Variant("s", name))
            delete.append_item(item)
        if not deletable:
            delete.append("No branch to delete (not the current or a protected one)", None)
        menu = Gio.Menu()
        menu.append_submenu("Delete branch", delete)
        self._right_menu.set_menu_model(menu)

        self._source_menu.set_visible(local_source is not None)
        if local_source is not None:
            source_menu = Gio.Menu()
            item = Gio.MenuItem.new("New branch from here…", None)
            item.set_action_and_target_value("win.new-branch-from", GLib.Variant("s", local_source))
            source_menu.append_item(item)
            if local_source not in protected:
                item = Gio.MenuItem.new(f"Delete {local_source}…", None)
                item.set_action_and_target_value("win.delete-branch", GLib.Variant("s", local_source))
                source_menu.append_item(item)
            self._source_menu.set_menu_model(source_menu)

    def _render_freshness(self) -> None:
        state = self._state
        text, warn = summaries.freshness(state.last_fetch if state else None,
                                         config.current()["fetch.warning_hours"], time.time())
        self._fresh.set_label(text)
        self._fresh_icon.set_visible(warn)
        for css in ("warning", "dim-label"):
            self._fresh.remove_css_class(css)
        self._fresh.add_css_class("warning" if warn else "dim-label")

    def _set_badge(self, result: Verdict | None, error: str | None) -> None:
        if self._preview_running:
            self._dry.set_running()
        elif error is not None:
            self._dry.set_failed(error)
        elif result is not None:
            self._dry.set_verdict(result.text, result.badge)
        else:
            self._dry.set_text("")

    # =========================================================================
    # User input
    # =========================================================================

    def _on_source_selected(self, *_args) -> None:
        if self._filling:
            return
        self._wanted_source = None  # the user decides now
        self._source_changed()
        self._render()
        self._load()

    def _source_changed(self) -> None:
        self._common = COMMON_HISTORY

    def _on_current_selected(self, *_args) -> None:
        """Choosing another local branch on the right switches to it (the checkout
        command, owner 2026-12-03); git's refusal is shown by the window, and the next
        refresh puts the dropdown back on the real current branch."""
        if self._filling or self._state is None:
            return
        index = self._current.get_selected()
        name = self._locals[index] if 0 <= index < len(self._locals) else None
        if name and name != self._state.head.head:
            self.emit("switch-requested", name)

    def _on_only_toggled(self, button: Gtk.CheckButton) -> None:
        if self._filling:
            return
        if self._repo is not None:
            self._only_differences[str(self._repo.root)] = button.get_active()
        self._fill_panels()

    def _on_strategy_changed(self, action: Gio.SimpleAction, value: GLib.Variant) -> None:
        action.set_state(value)
        self._strategy = Strategy(value.get_string())
        self._render()

    def _on_overwrite_clicked(self, *_args) -> None:
        if self.source is not None and not self._busy:
            self._busy = True  # until the window calls set_busy(False)
            self._render()
            self.emit("overwrite-requested", self.source)

    def _on_action_clicked(self, *_args) -> None:
        preview = self._merge_preview
        if not self._action.get_sensitive() or self.source is None or preview is None:
            return
        self._busy = True  # until the window calls set_busy(False)
        self._render()
        self.emit("merge-requested", preview.source, self._strategy, preview.conflicts, len(preview.commits))
