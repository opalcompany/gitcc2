"""The Branches page in group mode, step 3a (full spec §9 M19, "Step 3 split into
sub-steps", approved 2026-12-04): the group behaves like one repository.

    freshness row     the oldest fetch among the projects
    project chips     [app] [api] [web]: which projects' commits are listed
    two panels        source (any branch of any project, "in 2 of 3 projects") →
                      the group's branch (the local names every project has;
                      choosing one switches every project, all or nothing)
                      each lists the commits of every project, newest first, with
                      the project's label; then the common history, dimmed
    options           "Only differences"
    action bar        "Merge [source] → into [branch] in 3 projects · mode", the dry
                      run of every project (step 3b), the command, [Overwrite with
                      <remote>/<branch>…] [Merge in n projects… ▾]; all or nothing:
                      conflicts expected anywhere keep Merge off (merge that project
                      alone first). New branch… and ⋮ Delete branch (step 3c) act on
                      every project, through the window's win.* actions.

The view only reports requests; the window confirms and runs.
"""

from __future__ import annotations

import time

from gi.repository import Adw, Gio, GLib, GObject, Gtk

from gitcc import config
from gitcc.git.group_branches import (
    GroupComparison,
    GroupMergePreview,
    deletable_names,
    group_locals,
    group_merge_verdict,
    group_sources,
    in_projects,
    oldest_fetch,
    switch_choices,
)
from gitcc.git.merge import STRATEGIES, Strategy, into_protected, merge_args, merge_blocked
from gitcc.git.repo import COMMON_HISTORY
from gitcc.git.runner import GitError, display_command, explain
from gitcc.widgets import background, layout, summaries
from gitcc.widgets.branch_style import branch_dropdown, noted_factory
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.branch_panels import CommitPanel, align_lists, fill_sides
from gitcc.widgets.branch_style import STATEMENT, Chip, Dim, Sentence, set_group_tint
from gitcc.widgets.dry_run_line import DryRunLine
from gitcc.widgets.warning_line import WarningLine


class GroupBranchesView(Gtk.Box):
    __gtype_name__ = "GitccGroupBranchesView"

    __gsignals__ = {
        "switch-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),  # the group's new branch
        # (source, Strategy, GroupMergePreview): the window confirms and runs it
        "merge-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, object, object)),
        "overwrite-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),  # the group's remote branch
        # The explorer in group mode (step B): ("left" / "right" / "", project, full id), "" for none.
        "explore-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, str, str)),
    }

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._group = None  # GroupRepo
        self._sources: list[str] = []
        self._have: dict[str, list[str]] = {}
        self._locals: list[str] = []
        self._shown_projects: set[str] | None = None  # None: all
        self._comparison: GroupComparison | None = None
        self._error: str | None = None
        self._token = 0
        self._common = COMMON_HISTORY
        self._filling = False

        fresh = Gtk.Box(spacing=layout.INNER, margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                        margin_top=layout.GAP)
        self._fresh_icon = Gtk.Image(icon_name="dialog-warning-symbolic", css_classes=["warning"], visible=False)
        fresh.append(self._fresh_icon)
        self._fresh = Gtk.Label(xalign=0, hexpand=True, wrap=True, css_classes=["caption"])
        fresh.append(self._fresh)
        fetch_menu = Gio.Menu()
        fetch_menu.append("Fetch all remotes", "win.fetch-all")
        fresh.append(Adw.SplitButton(label="Fetch", action_name="win.fetch", menu_model=fetch_menu,
                                     tooltip_text="Fetch the group's remote in every project"))
        self.append(fresh)
        # Whose commits the lists show: the pills of the context band (owner,
        # 2026-12-08: no list of projects of its own here), set_projects_shown.

        self._source, self._source_model = branch_dropdown()
        self._source.set_tooltip_text("Any branch of any project of the group")
        self._source.connect("notify::selected", self._on_source_selected)
        self._left = CommitPanel(self._source, BranchKind.REMOTE, "")
        self._current, self._current_model = branch_dropdown(BranchKind.CURRENT)
        self._current_notes: dict[str, str] = {}
        self._current.set_list_factory(noted_factory(self._current_notes))
        self._current.set_tooltip_text("The group's branch: choose another to switch every project to it")
        self._current.connect("notify::selected", self._on_current_selected)
        self._right = CommitPanel(self._current, BranchKind.CURRENT, "")
        self._right.set_kind(BranchKind.CURRENT, "group branch")
        align_lists(self._left, self._right)
        # Explorer step B: a commit opens in the explorer, in its project, on its side.
        self._left.set_on_activate(lambda commit, project: self.emit("explore-requested", "left", project or "",
                                                                     commit.oid))
        self._right.set_on_activate(lambda commit, project: self.emit("explore-requested", "right", project or "",
                                                                      commit.oid))
        # Step 3c: New branch… and ⋮ Delete branch ▸, in every project (win.* actions,
        # which act on the group in group mode).
        self._right.add_header_widget(Gtk.Button(label="New branch…", action_name="win.new-branch",
                                                 tooltip_text="A new branch in every project, from a local "
                                                              "branch every project has"))
        self._right_menu = Gtk.MenuButton(icon_name="view-more-symbolic", css_classes=["flat"],
                                          tooltip_text="More branch actions")
        self._right_menu.update_property([Gtk.AccessibleProperty.LABEL], ["More branch actions"])
        self._right.add_header_widget(self._right_menu)
        self._source_menu = Gtk.MenuButton(icon_name="view-more-symbolic", css_classes=["flat"], visible=False,
                                           tooltip_text="Actions on this local branch, in every project")
        self._source_menu.update_property([Gtk.AccessibleProperty.LABEL], ["Actions on this local branch"])
        self._left.add_header_widget(self._source_menu)
        self._menu_key: tuple | None = None
        panels = Gtk.Box(spacing=layout.GAP, margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                         margin_top=layout.GAP, vexpand=True)
        panels.append(self._left)
        self._arrow = Gtk.Label(label="→", valign=Gtk.Align.CENTER, css_classes=["title-2"])
        panels.append(self._arrow)
        panels.append(self._right)
        self._panels = panels
        # Projects without the left branch: said above the lists, where they show as
        # context on the right (owner, 2026-12-08).
        self._context_note = Gtk.Box(spacing=6, visible=False, margin_start=layout.PAGE_MARGIN,
                                     margin_end=layout.PAGE_MARGIN, margin_top=layout.INNER)
        self._context_note.append(Gtk.Image(icon_name="dialog-information-symbolic", valign=Gtk.Align.START))
        self._context_text = Gtk.Label(xalign=0, wrap=True, hexpand=True, css_classes=["caption"])
        self._context_note.append(self._context_text)
        self.append(self._context_note)
        self.append(panels)

        options = Gtk.Box(spacing=layout.GAP, margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                          margin_top=layout.INNER)
        self._only = Gtk.CheckButton(label="Only differences", tooltip_text="Hide the history both branches share")
        self._only.connect("toggled", lambda *_: self._fill_panels())
        options.append(self._only)
        explore = Gtk.Button(label="Explore…", tooltip_text="Browse and compare the two branches, project by "
                                                             "project, in a window of their own")
        explore.connect("clicked", lambda *_: self.emit("explore-requested", "", "", ""))
        options.append(explore)
        self._status = Gtk.Label(xalign=0, hexpand=True, wrap=True, css_classes=["caption", "dim-label"])
        options.append(self._status)
        self.append(options)

        bar = Gtk.Box(spacing=layout.PAGE_MARGIN, margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                      margin_top=layout.GAP, margin_bottom=layout.GAP, css_classes=[STATEMENT])
        what = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER, hexpand=True)
        self._sentence = Sentence()
        what.append(self._sentence)
        self._missing = Gtk.Label(xalign=0, wrap=True, css_classes=["caption"])
        what.append(self._missing)
        # Step 3b: the dry run of every project, all or nothing.
        self._dry = DryRunLine(selectable=True)
        what.append(self._dry)
        self._protected = WarningLine()
        what.append(self._protected)
        self._command = Gtk.Label(xalign=0, selectable=True, wrap=True, css_classes=["monospace", "caption"])
        what.append(self._command)
        bar.append(what)
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER, valign=Gtk.Align.END)
        self._reason = Gtk.Label(xalign=1, wrap=True, max_width_chars=44, css_classes=["dim-label"])
        right.append(self._reason)
        menu = Gio.Menu()
        for strategy, title, _description in STRATEGIES:
            item = Gio.MenuItem.new(title, None)
            item.set_action_and_target_value("groupbranches.strategy", GLib.Variant("s", strategy.value))
            menu.append_item(item)
        self._merge = Adw.SplitButton(label="Merge", menu_model=menu, halign=Gtk.Align.END,
                                      dropdown_tooltip="How to merge", css_classes=["suggested-action"])
        self._merge.connect("clicked", self._on_merge_clicked)
        self._overwrite = Gtk.Button(halign=Gtk.Align.END, visible=False, css_classes=["destructive-action"])
        self._overwrite.connect("clicked", self._on_overwrite_clicked)
        buttons = Gtk.Box(spacing=layout.INNER, halign=Gtk.Align.END)
        buttons.append(self._overwrite)
        buttons.append(self._merge)
        right.append(buttons)
        bar.append(right)
        self._bar = bar
        self.append(bar)

        self._strategy = Strategy.FAST_FORWARD
        self._preview: GroupMergePreview | None = None
        self._preview_error: str | None = None
        self._preview_key: tuple | None = None
        self._preview_token = 0
        self._previewing = False
        self._busy = False
        actions = Gio.SimpleActionGroup()
        strategy_action = Gio.SimpleAction.new_stateful("strategy", GLib.VariantType.new("s"),
                                                        GLib.Variant("s", self._strategy.value))
        strategy_action.connect("change-state", self._on_strategy)
        actions.add_action(strategy_action)
        self.insert_action_group("groupbranches", actions)
        self.connect("map", lambda *_: self._load())

    # -- public API -------------------------------------------------------------------

    def set_group(self, group) -> None:
        """The GroupRepo, or None when group mode ends."""
        self._group = group
        self._comparison = self._error = None
        self._common = COMMON_HISTORY
        self._shown_projects = None
        self.update()

    def set_projects_shown(self, shown: set[str] | None) -> None:
        """The projects the pills of the context band show, None for all: only the
        lists; switch, merge and the rest still act on every project."""
        self._shown_projects = shown
        self._fill_panels()

    @property
    def projects_shown(self) -> set[str] | None:
        return self._shown_projects

    def set_group_color(self, group_color: str | None) -> None:
        set_group_tint(self._bar, group_color)

    def set_narrow(self, narrow: bool) -> None:
        self._panels.set_orientation(Gtk.Orientation.VERTICAL if narrow else Gtk.Orientation.HORIZONTAL)
        self._arrow.set_label("↓" if narrow else "→")

    def select_source(self, name: str) -> None:
        if name in self._sources:
            self._source.set_selected(self._sources.index(name))  # loads it (_on_source_selected)

    def update(self) -> None:
        """After every refresh of any project."""
        self._fill_dropdowns()
        self._render()
        if self.get_mapped():
            self._load()

    # -- data -------------------------------------------------------------------------

    def _members(self):
        group = self._group
        return [(m.label, m.repo.state) for m in group.members if m.repo.state is not None] if group else []

    def _fill_dropdowns(self) -> None:
        members = self._members()
        group = self._group
        branch = group.branch if group else None
        # Every branch, those not local everywhere with what switching does (owner,
        # 2026-12-08; the same list as the context band's dropdown).
        targets, notes = switch_choices(members, branch)
        sources = group_sources(members, branch)
        self._have = dict(sources)
        self._filling = True
        try:
            if targets != self._locals or notes != self._current_notes:
                self._locals = targets
                self._current_notes.clear()
                self._current_notes.update(notes)
                self._current_model.splice(0, self._current_model.get_n_items(), targets)
            if branch in targets:
                self._current.set_selected(targets.index(branch))
            names = [name for name, _have in sources]
            current = self.source
            if names != self._sources:
                self._sources = names
                self._source_model.splice(0, self._source_model.get_n_items(), names)
            # Keep the choice; else the group's remote branch; else the first.
            remote = f"{group.remote}/{branch}" if group and group.remote and branch else None
            for candidate in (current, remote, names[0] if names else None):
                if candidate in names:
                    self._source.set_selected(names.index(candidate))
                    break
        finally:
            self._filling = False

    @property
    def source(self) -> str | None:
        index = self._source.get_selected()
        return self._sources[index] if 0 <= index < len(self._sources) else None

    def explore_source(self) -> tuple[str, BranchKind] | None:
        """The left branch and its kind, for the explorer in group mode (step B)."""
        source = self.source
        if not source:
            return None
        local_names = {b.name for _label, s in self._members() for b in s.local_branches}
        return source, BranchKind.LOCAL if source in local_names else BranchKind.REMOTE

    def _load(self) -> None:
        self._token += 1
        group, source = self._group, self.source
        if group is None or source is None:
            return
        self._status.set_label("Comparing…")
        background.start(self._compare(group, source, self._token, self._common))

    async def _compare(self, group, source: str, token: int, common: int) -> None:
        try:
            comparison, error = await group.compare(source, common), None
        except (GitError, ValueError) as exc:
            comparison, error = None, explain(exc)
        if token != self._token or group is not self._group:
            return
        self._comparison, self._error = comparison, error
        self._fill_panels()
        self._render()
        self._maybe_preview()

    # -- dry run (step 3b) ------------------------------------------------------------

    def _preview_key_now(self) -> tuple | None:
        """What the dry run depends on: the source, every project's current commit
        and the source's commit in each project."""
        group, comparison = self._group, self._comparison
        if group is None or comparison is None or comparison.source != self.source:
            return None
        heads = tuple((m.label, m.repo.state.head.oid if m.repo.state else None) for m in group.members)
        return comparison.source, heads, tuple((label, c.tip) for label, c in comparison.per_project)

    def _maybe_preview(self) -> None:
        key = self._preview_key_now()
        if key is None or key == self._preview_key or not self.get_mapped():
            return
        self._preview_key = key
        self._preview_token += 1
        self._previewing = True
        self._render_action()
        background.start(self._run_preview(self._group, key[0], self._preview_token))

    async def _run_preview(self, group, source: str, token: int) -> None:
        try:
            preview, error = await group.merge_preview(source), None
        except (GitError, ValueError) as exc:
            preview, error = None, explain(exc)
        if token != self._preview_token or group is not self._group:
            return
        self._preview, self._preview_error, self._previewing = preview, error, False
        self._render_action()

    def set_busy(self, busy: bool) -> None:
        """While the window confirms or runs a group merge or overwrite."""
        self._busy = busy
        self._render_action()

    def _render_action(self) -> None:
        group = self._group
        if group is None:
            return
        members, source = self._members(), self.source or ""
        fresh = (self._preview is not None and self._preview.source == source
                 and self._preview_key == self._preview_key_now())
        preview = self._preview if fresh else None
        blocked = {label: reason for label, s in members if (reason := merge_blocked(s)) is not None}
        result = group_merge_verdict(preview, self._strategy, blocked) if preview else None
        if self._previewing:
            self._dry.set_running("dry run in every project…")
        elif self._preview_error and not preview:
            self._dry.set_failed(self._preview_error)
        elif result is not None:
            self._dry.set_text("dry run:\n" + "\n".join(result.lines))
        else:
            self._dry.set_text("")
        self._command.set_label(display_command(["git", *merge_args(source, self._strategy)]) + "   in each project"
                                if source else "")
        protected = into_protected(group.branch, config.current()["safety.protected_branches"])
        self._protected.set_text(f"{group.branch} is a protected branch: you will be asked to confirm."
                                 if protected else None)
        reason = result.reason if result is not None else None
        self._reason.set_label(reason or "")
        self._reason.set_visible(bool(reason))
        self._merge.set_label(f"Merge in {summaries.plural(len(result.projects), 'project')}…"
                              if result is not None and result.projects else "Merge…")
        self._merge.set_sensitive(result is not None and result.can_run and not self._busy
                                  and not self._previewing)

        # Overwrite (owner, 2026-12-04: in 3b, for every project): with the group's
        # own remote branch only; off when every project is exactly it already.
        own = f"{group.remote}/{group.branch}" if group.remote else None
        comparison = self._comparison
        differs = any(s is not None and any(c.is_tracked_change for c in s.status.changes)
                      for _l, s in members) or (
            comparison is not None and comparison.source == source
            and any(c.source_commits or c.current_commits for _l, c in comparison.per_project))
        self._overwrite.set_visible(source == own and own is not None)
        self._overwrite.set_label(f"Overwrite with {source}…")
        self._overwrite.set_tooltip_text(
            f"Make {group.branch} exactly {source} in every project, without merging (what is lost is "
            "listed first; all or nothing)" if differs else f"{group.branch} is already exactly {source}")
        self._overwrite.set_sensitive(differs and not self._busy)

    def _on_strategy(self, action: Gio.SimpleAction, value: GLib.Variant) -> None:
        action.set_state(value)
        self._strategy = Strategy(value.get_string())
        self._render()
        self._render_action()

    def _on_merge_clicked(self, *_args) -> None:
        if self._merge.get_sensitive() and self._preview is not None and self.source:
            self._busy = True
            self._render_action()
            self.emit("merge-requested", self.source, self._strategy, self._preview)

    def _on_overwrite_clicked(self, *_args) -> None:
        if self.source and not self._busy:
            self._busy = True
            self._render_action()
            self.emit("overwrite-requested", self.source)

    def _show_more(self) -> None:
        shown = self._comparison.common_count if self._comparison else 0  # may be more than asked (M25)
        self._common = max(self._common, shown) + COMMON_HISTORY
        self._load()

    # -- render -----------------------------------------------------------------------

    def _fill_panels(self) -> None:
        comparison = self._comparison
        if comparison is None or comparison.source != self.source:
            for side in (self._left, self._right):
                side.list.remove_all()
                side.set_count("")
            self._context_note.set_visible(False)
            return
        shown = self._shown_projects
        branch = self._group.branch if self._group else ""
        shared = None if self._only.get_active() else comparison.merged("common", shown)
        left = comparison.merged("source", shown)
        right = comparison.merged("current", shown)
        context = comparison.context_commits(shown)
        fill_sides(self._left, self._right, left, right, shared, comparison.pairs(shown),
                   (comparison.source, branch), more=comparison.common_more and (shared is not None or bool(context)),
                   on_more=self._show_more, right_context=context)
        missing = [label for label in comparison.missing if shown is None or label in shown]
        note = summaries.context_note(comparison.source, missing, len(self._group.members) if self._group else 0)
        self._context_text.set_label(note)
        self._context_note.set_visible(bool(note))
        prefix = "more than " if comparison.truncated else ""
        same = sum(1 for _label, c in left if c.equivalent)
        text = f"{prefix}{summaries.plural(len(left), 'commit')} only here"
        if same:
            text += f" · {same} already in {branch}"
        self._left.set_count(text)
        self._right.set_count(f"{prefix}{summaries.plural(len(right), 'commit')} only here")

    def _render(self) -> None:
        members, group = self._members(), self._group
        stamp, oldest = oldest_fetch(members)
        text, warn = summaries.freshness(stamp, config.current()["fetch.warning_hours"], time.time())
        if oldest is not None and len(members) > 1:
            text += f" (oldest: {oldest})"
        self._fresh.set_label(text)
        self._fresh_icon.set_visible(warn)
        if group is None:
            return
        source, branch = self.source or "", group.branch
        local_names = {b.name for _label, s in members for b in s.local_branches}
        kind = BranchKind.LOCAL if source in local_names else BranchKind.REMOTE
        self._left.set_kind(kind, "remote · source" if kind is BranchKind.REMOTE else "local · source")
        self._right.set_kind(BranchKind.CURRENT, f"group branch · {summaries.plural(len(members), 'project')}")
        title = next(t for s, t, _d in STRATEGIES if s is self._strategy)
        self._sentence.set_parts(["Merge", Chip(source, kind), "→ into", Chip(branch, BranchKind.CURRENT),
                                  f"in {summaries.plural(len(members), 'project')}", Dim(title.lower())])
        lines = []
        where = in_projects(self._have.get(source, []), members)
        if where:
            lines.append(f"{source}: {where}")
        comparison = self._comparison
        if comparison is not None:
            lines += [f"{label}: {problem}" for label, problem in comparison.problems]
        self._missing.set_label("\n".join(lines))
        self._missing.set_visible(bool(lines))
        self._status.set_label(self._error or "")
        self._render_menus(members, kind is BranchKind.LOCAL and source)
        self._render_action()

    def _render_menus(self, members, local_source) -> None:
        """⋮ menus, rebuilt only when the branches change (an open popover stays)."""
        protected = config.current()["safety.protected_branches"]
        group = self._group
        deletable = deletable_names(members, group.branch, protected)
        common = set(group_locals(members)[0])
        key = (tuple(deletable), local_source or None, local_source in common)
        if key == self._menu_key:
            return
        self._menu_key = key
        delete = Gio.Menu()
        for name in deletable:
            item = Gio.MenuItem.new(name, None)
            item.set_action_and_target_value("win.delete-branch", GLib.Variant("s", name))
            delete.append_item(item)
        if not deletable:
            delete.append("No branch to delete (not the group's or a protected one)", None)
        menu = Gio.Menu()
        menu.append_submenu("Delete branch", delete)
        self._right_menu.set_menu_model(menu)
        self._source_menu.set_visible(bool(local_source))
        if local_source:
            source_menu = Gio.Menu()
            if local_source in common:
                item = Gio.MenuItem.new("New branch from here…", None)
                item.set_action_and_target_value("win.new-branch-from", GLib.Variant("s", local_source))
                source_menu.append_item(item)
            if local_source in deletable:
                item = Gio.MenuItem.new(f"Delete {local_source}…", None)
                item.set_action_and_target_value("win.delete-branch", GLib.Variant("s", local_source))
                source_menu.append_item(item)
            self._source_menu.set_menu_model(source_menu)

    # -- input ------------------------------------------------------------------------

    def _on_source_selected(self, *_args) -> None:
        if not self._filling:
            self._common = COMMON_HISTORY
            self._render()
            self._load()

    def _on_current_selected(self, *_args) -> None:
        """Choosing another branch switches every project (the window confirms and
        runs it; the next refresh puts the dropdown back on the real branch)."""
        if self._filling or self._group is None:
            return
        index = self._current.get_selected()
        name = self._locals[index] if 0 <= index < len(self._locals) else None
        if name and name != self._group.branch:
            self.emit("switch-requested", name)
