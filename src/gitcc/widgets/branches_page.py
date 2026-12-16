"""Branches page: the merge destination on the right (the current branch unless
another local branch is chosen, M32), any other branch on the left, and merging the
left one into the right one. See CLAUDE.md §4.6 and the revised page (full spec §9,
mockup M18, approved 2026-12-03; M32, approved 2026-12-16).

Layout (top to bottom):
    freshness row   "Remote branches as of the last fetch, 3 h ago" · [Fetch ▾]
                    (no automatic fetch: the user fetches)
    two panels      source (any branch, dropdown; ⋮ on a local one: Delete) →
                    destination (dropdown of the local branches; M32, owner
                    2026-12-16: choosing one never switches, only the band at the
                    top does; after a switch there it is the current branch again);
                    each lists its own commits first, then the common history dimmed, "Show more"
    options         "Only differences" (hides the common history), Explore…,
                    Delete a branch… ▾ (the local branches that can go)
    action bar      "Merge [source] → into [current]", the dry run, [Merge…]: the one
                    "Merge…" window (M31) where the user chooses how by the result
                    (move forward, tie together, pack into one commit, overwrite
                    with the remote branch) and sees it drawn before anything happens

Merges go only from left to right (owner, 2026-12-03). The comparison is loaded while
the page is visible, again after every refresh; the dry run (debounced) when what it
depends on changes. While a merge or cherry-pick is stopped on conflicts, the page
shows that state instead (InProgressView). The page only reports requests; the window
confirms and runs them.
"""

from __future__ import annotations

import time

from gi.repository import Adw, Gio, GLib, GObject, Gtk

from gitcc import config
from gitcc.git.merge import (
    Strategy,
    Verdict,
    into_protected,
    merge_blocked,
    overwrite_refused,
    verdict,
)
from gitcc.git.models import BranchComparison, MergePreview, Operation, RepoState
from gitcc.git.repo import COMMON_HISTORY, Repo
from gitcc.git.runner import GitError, explain
from gitcc.widgets import background, layout, summaries
from gitcc.widgets.branch_style import branch_dropdown
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.branch_panels import NO_COMMON_HISTORY, CommitPanel, align_lists, fill_sides
from gitcc.widgets.branch_style import STATEMENT, Chip, Sentence, set_group_tint
from gitcc.widgets.delete_menu import delete_menu, delete_menu_button
from gitcc.widgets.dry_run_line import DryRunLine
from gitcc.widgets.group_branches_view import GroupBranchesView
from gitcc.widgets.in_progress_view import InProgressView
from gitcc.widgets.merge_choice import MergeInput
from gitcc.widgets.merge_choice import options as merge_options
from gitcc.widgets.status_stack import StatusStack
from gitcc.widgets.warning_line import WarningLine

PREVIEW_DELAY_MS = 300


class BranchesPage(Adw.Bin):
    __gtype_name__ = "GitccBranchesPage"

    __gsignals__ = {
        # "Merge…" (M31): the window asks merge_input() and opens the "Merge…" window.
        "merge-window-requested": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # The comparison, the dry run or the state changed: an open "Merge…" window
        # reads merge_input() again.
        "merge-facts-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # The explorer window (M24): ("left" / "right" / "" for none, full id or "")
        "explore-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, str)),
        # Group mode (explorer step B): (side, project, full id), "" for none
        "group-explore-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, str, str)),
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
        # M32: the destination chosen on the right when it is not the current branch,
        # and the current branch then (a switch from the band resets it).
        self._target: str | None = None
        self._target_head: str | None = None
        self._compared_target: str | None = None  # the destination self._comparison is for
        self._wanted_source: str | None = None  # preselection requested by the window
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
        # The same "Merge…" window in group mode (2026-12-16): the view's requests
        # pass through as the page's own; merge_input() answers for the group then.
        self._group_view.connect("merge-window-requested", lambda *_: self.emit("merge-window-requested"))
        self._group_view.connect("merge-facts-changed", lambda *_: self.emit("merge-facts-changed"))
        self._group_view.connect("explore-requested", lambda _v, side, project, oid:
                                 self.emit("group-explore-requested", side, project, oid))
        self._stack.add_named(self._group_view, "group")
        self._group = None
        self.set_child(self._stack)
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
        self._source.set_tooltip_text("Any branch, local or remote: the one to merge into the branch on the right")
        self._source.connect("notify::selected", self._on_source_selected)
        self._left = CommitPanel(self._source, BranchKind.REMOTE, "")

        self._current, self._current_model = branch_dropdown(BranchKind.CURRENT)
        self._current.set_tooltip_text("The branch that receives the merge: the current one, or any other local "
                                       "branch (nothing is switched; switch from the bar at the top)")
        self._current.connect("notify::selected", self._on_current_selected)
        self._right = CommitPanel(self._current, BranchKind.CURRENT, "")
        self._right.set_kind(BranchKind.CURRENT, "local · current")
        align_lists(self._left, self._right)
        # M24: a commit opens in the explorer window, on its side.
        self._left.set_on_activate(lambda commit, _p: self.emit("explore-requested", "left", commit.oid))
        self._right.set_on_activate(lambda commit, _p: self.emit("explore-requested", "right", commit.oid))

        # ⋮ on a local source: Delete. Remote branches have no menu: no remote
        # deletion (M18). "Delete a branch…" is in the row under the panels (owner,
        # 2026-12-09: in the current branch's header it read as deleting it). New
        # branch… is the band's only (M32, owner 2026-12-16).
        self._delete_menu = delete_menu_button("Delete one of the other local branches (never the current one)")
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
        options.append(self._delete_menu)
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
        self._protected = WarningLine()
        what.append(self._protected)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER, valign=Gtk.Align.END)
        self._reason = Gtk.Label(xalign=1, wrap=True, max_width_chars=40, css_classes=["dim-label"])
        right.append(self._reason)
        # M31 (owner, 2026-12-15): the four ways (Merge ▾'s modes and "Overwrite with
        # its remote branch") are one window, where each is chosen by its result.
        self._action = Gtk.Button(label="Merge…", halign=Gtk.Align.END, css_classes=["suggested-action"],
                                  tooltip_text="Choose how, and see the result before anything happens: move "
                                               "forward, tie both histories together, pack the work into one "
                                               "commit, or take the remote branch")
        self._action.connect("clicked", self._on_action_clicked)
        right.append(self._action)
        bar.append(right)
        return bar

    # =========================================================================
    # Public API
    # =========================================================================

    def set_repo(self, repo: Repo | None) -> None:
        self._repo = repo
        self._state = None  # the new repository's state arrives with update()
        self._wanted_source = None
        self._target = self._target_head = self._compared_target = None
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
        if (state.head.head if state else None) != self._target_head:
            self._target = None  # switched from the band: the destination is the current branch again
        self._fill_current()
        self._fill_sources()
        self._render()
        if self.get_mapped():
            self._load()

    def show_merge(self, source: str, destination: str | None = None) -> None:
        """`source` preselected (a pull that could not fast-forward), into the
        current branch (M32: a destination chosen before is dropped), or into the
        local branch `destination` (M34: merging back after a pack). Group mode:
        the group's view (owner, 2026-12-16: the merge back in group mode)."""
        if self._group is not None:
            self._group_view.show_merge(source, destination)
            return
        self._choose_destination(destination)
        self._fill_current()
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

    @property
    def busy(self) -> bool:
        return self._busy

    @property
    def group_busy(self) -> bool:
        return self._group_view.busy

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
        """The right panel: every local branch; the destination selected."""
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
            destination = self.destination
            if destination in names:
                self._current.set_selected(names.index(destination))
        finally:
            self._filling = False

    @property
    def destination(self) -> str | None:
        """The branch that receives the merge (M32): the one chosen on the right if
        it still exists, else the current branch (None when detached)."""
        head = self._state.head.head if self._state else None
        if self._target is not None and self._target in self._locals and self._target != head:
            return self._target
        return head

    def _target_arg(self) -> str | None:
        """The destination for Repo.compare / merge_preview: None for the current
        branch (HEAD), else the local branch's name."""
        head = self._state.head.head if self._state else None
        destination = self.destination
        return None if destination == head else destination

    def _comparison_fits(self) -> bool:
        """The comparison shown is for the source and the destination selected now."""
        c = self._comparison
        return c is not None and c.source == self.source and self._compared_target == self._target_arg()

    def _fill_sources(self) -> None:
        state = self._state
        local: list[str] = []
        sources: list[str] = []
        if state is not None:
            destination = self.destination
            local = [b.name for b in state.local_branches if b.name != destination]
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

    @property
    def group_destination(self) -> str | None:
        """Group mode: the merge destination of every project (M32)."""
        return self._group_view.destination

    def merge_input(self) -> MergeInput | None:
        """What the "Merge…" window shows (M31): the comparison and the dry run of the
        source selected now, never of a previous one (None while loading or running).
        None without a current branch. In group mode, the group's (GroupBranchesView)."""
        if self._group is not None:
            return self._group_view.merge_input()
        state, source, current = self._state, self.source, self.destination
        if state is None or source is None or current is None:
            return None
        kind = self._source_kind()
        comparison = self._comparison if self._comparison_fits() else None
        fresh = self._merge_current() and not self._preview_running
        refused = (overwrite_refused(state, source, [r.name for r in state.remotes])
                   if kind is BranchKind.REMOTE else
                   f"Only a remote branch can overwrite {current}: choose its remote branch on the left.")
        elsewhere = self._target_arg() is not None
        if elsewhere:
            # M32: your files are not touched, so uncommitted changes do not matter;
            # an operation in progress still does (a rebase may be rewriting it).
            blocked = (f"A {state.operation.value} is in progress: finish or abort it first."
                       if state.operation is not Operation.NONE else None)
        else:
            blocked = merge_blocked(state)
        return MergeInput(
            current, source, kind, comparison,
            self._merge_preview if fresh else None,
            preview_error=self._merge_error if fresh else None,
            blocked=blocked,
            overwrite_refused=refused,
            # Also when merging elsewhere (only the overwrite, refused there, and the
            # "Then switch and delete" tick read it: switching would carry them).
            dirty=sum(1 for c in state.status.changes if c.is_tracked_change),
            compare_ref=state.compare_ref,
            protected=into_protected(current, config.current()["safety.protected_branches"]),
            on=(state.head.head or "a detached HEAD") if elsewhere else None,
            target_oid=(comparison.target_tip or None) if comparison is not None else None,
            # M33 "Then delete <source>…" (the Delete dialog checks everything again).
            source_protected=source in set(config.current()["safety.protected_branches"]))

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
        background.start(self._load_comparison(self._repo, self._compare_token, source, self._common,
                                               self._target_arg()))

    def _show_comparing(self, token: int) -> bool:
        """Comparing takes more than 300 ms (F7): say so."""
        if token == self._compare_token and self._comparing:
            self._status.set_label("Comparing…")
        return GLib.SOURCE_REMOVE

    async def _load_comparison(self, repo: Repo, token: int, source: str, common: int,
                               target: str | None) -> None:
        try:
            comparison, error = await repo.compare(source, common, target=target), None
        except (GitError, ValueError) as exc:
            comparison, error = None, explain(exc)
        if token != self._compare_token:
            return  # the source changed meanwhile, or a newer refresh is loading
        self._comparing = False
        self._comparison_error = error
        if comparison != self._comparison or target != self._compared_target:
            self._comparison, self._compared_target = comparison, target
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
        current = self.destination if state else None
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
        """What the dry run depends on: (current commit, destination or None,
        destination's commit, source, source's commit)."""
        state, comparison = self._state, self._comparison
        if state is None or not self._comparison_fits():
            return None
        return (state.head.oid, self._compared_target, comparison.target_tip, comparison.source, comparison.tip)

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
            preview, error = await repo.merge_preview(key[3], key[1]), None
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

        current, source = self.destination or "", self.source or ""
        kind = self._source_kind()
        self._render_menus(state.head.head or "", source if kind is BranchKind.LOCAL else None)
        self._left.set_kind(kind, "local · source" if kind is BranchKind.LOCAL else "remote · source")
        # M32: the destination in the current branch's color only when it is the current one.
        target_kind = BranchKind.LOCAL if self._target_arg() is not None else BranchKind.CURRENT
        self._right.set_kind(target_kind, "local · destination, not checked out"
                             if target_kind is BranchKind.LOCAL else "local · current")
        self._status.set_label(self._comparison_error or "")
        self._sentence.set_parts(["Merge", Chip(source, kind), "→ into", Chip(current, target_kind)]
                                 + (["· you stay on", Chip(state.head.head, BranchKind.CURRENT)]
                                    if target_kind is BranchKind.LOCAL and state.head.head else []))

        fresh = self._merge_current()
        preview = self._merge_preview if fresh else None
        # The badge reads the dry run as the simplest merge would (the window then
        # says what each way does).
        result = verdict(preview, Strategy.FAST_FORWARD) if preview else None
        self._set_badge(result, self._merge_error if fresh else None)
        if preview is not None and self._comparison is not None and self._comparison.changes is not None:
            files = len({f.path for f in self._comparison.changes.files} | set(preview.conflicts))
            self._summary.set_label("\n".join(summaries.merge_summary(
                len(preview.commits), preview.truncated, files, preview.conflicts)))
        else:
            self._summary.set_label("")
        self._summary.set_visible(bool(self._summary.get_label()))

        protected = into_protected(current, config.current()["safety.protected_branches"])
        self._protected.set_text(summaries.protected_note(current) if protected else None)

        # "Merge…" opens the window while any of its ways is possible (also only the
        # overwrite, e.g. with uncommitted changes); otherwise the reason, once.
        facts = self.merge_input()
        opts = merge_options(facts) if facts is not None else ()
        possible = any(o.possible for o in opts)
        reason = None if possible or not opts else (facts.blocked or opts[0].why_not)
        if self._preview_running or self._comparing:
            reason = None  # the dry run or the comparison is still on its way
        self._reason.set_label(reason or "")
        self._reason.set_visible(reason is not None)
        self._action.set_sensitive(possible and not self._busy)
        self._again.set_sensitive(not self._preview_running and source != "")
        self.emit("merge-facts-changed")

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
        self._delete_menu.set_menu_model(
            delete_menu(deletable, "No branch to delete (not the current or a protected one)"))

        # Only Delete is left (M32: New branch… is the band's): no menu where it cannot
        # go (protected, or the current branch, now a possible source).
        deletable_source = local_source is not None and local_source in deletable
        self._source_menu.set_visible(deletable_source)
        if deletable_source:
            source_menu = Gio.Menu()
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
        """Choosing a local branch on the right makes it the merge destination (M32,
        owner 2026-12-16): nothing is switched, your files stay; only the band at the
        top switches. The comparison and the dry run are made again for it."""
        if self._filling or self._state is None:
            return
        index = self._current.get_selected()
        name = self._locals[index] if 0 <= index < len(self._locals) else None
        if name is not None:
            self._choose_destination(name)

    def _choose_destination(self, name: str | None) -> None:
        """`name` becomes the destination (None: the current branch); what was
        compared for the previous one is dropped."""
        head = self._state.head.head if self._state else None
        if (name or head) == self.destination:
            return
        self._target, self._target_head = (None if name == head else name), head
        self._comparison, self._compared_target, self._comparison_error = None, None, None
        self._merge_preview = self._merge_key = self._merge_error = None
        self._common = COMMON_HISTORY
        self._fill_sources()
        self._fill_panels()
        self._render()
        self._load()

    def _on_only_toggled(self, button: Gtk.CheckButton) -> None:
        if self._filling:
            return
        if self._repo is not None:
            self._only_differences[str(self._repo.root)] = button.get_active()
        self._fill_panels()

    def _on_action_clicked(self, *_args) -> None:
        """"Merge…": the window opens the "Merge…" window (nothing runs yet; the page
        turns busy only when a way is chosen there, MainWindow._on_merge_chosen)."""
        if self._action.get_sensitive() and self.source is not None and not self._busy:
            self.emit("merge-window-requested")

    def begin_action(self) -> None:
        """A way chosen in the "Merge…" window starts: the page waits, like after its
        own clicks, until the window calls set_busy(False) (or _run releases it). In
        group mode the group's view waits (set_group_busy releases it)."""
        if self._group is not None:
            self._group_view.begin_action()
            return
        self._busy = True  # until the window calls set_busy(False)
        self._render()
