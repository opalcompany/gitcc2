"""The Branches page in group mode, step 3a (full spec §9 M19, "Step 3 split into
sub-steps", approved 2026-12-04): the group behaves like one repository.

    freshness row     the oldest fetch among the projects
    project chips     [app] [api] [web]: which projects' commits are listed
    two panels        source (any branch of any project, "in 2 of 3 projects") →
                      the merge destination (the local names every project has,
                      the group's branch by default; M32: choosing one never
                      switches, only the band does)
                      each lists the commits of every project, newest first, with
                      the project's label; then the common history, dimmed
    options           "Only differences", Explore…, Delete a branch… ▾
    action bar        "Merge [source] → into [branch] in 3 projects", the dry run of
                      every project (step 3b), [Merge…]: the one "Merge…" window
                      (M31, group mode 2026-12-16), as for one repository; all or
                      nothing: conflicts expected anywhere keep its merges off (merge
                      that project alone first). Delete a branch… (step 3c) acts on
                      every project, through the window's win.* actions; New branch…
                      is the band's only (M32).

The view only reports requests; the window confirms and runs.
"""

from __future__ import annotations

import time
from dataclasses import replace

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
)
from gitcc.git.merge import Strategy, into_protected, merge_blocked
from gitcc.git.models import Operation
from gitcc.git.repo import COMMON_HISTORY
from gitcc.git.runner import GitError, explain
from gitcc.widgets import background, layout, summaries
from gitcc.widgets.branch_style import branch_dropdown
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.branch_panels import CommitPanel, align_lists, fill_sides
from gitcc.widgets.branch_style import STATEMENT, Chip, Sentence, set_group_tint
from gitcc.widgets.delete_menu import delete_menu, delete_menu_button
from gitcc.widgets.dry_run_line import DryRunLine
from gitcc.widgets.merge_choice import GroupFacts, MergeInput, group_facts, group_preview, group_view
from gitcc.widgets.merge_choice import options as merge_options
from gitcc.widgets.warning_line import WarningLine


class GroupBranchesView(Gtk.Box):
    __gtype_name__ = "GitccGroupBranchesView"

    __gsignals__ = {
        # "Merge…" (M31): the window asks merge_input() and opens the "Merge…" window.
        "merge-window-requested": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # The comparison, the dry run or a project's state changed (an open window reads again).
        "merge-facts-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # The explorer in group mode (step B): ("left" / "right" / "", project, full id), "" for none.
        "explore-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, str, str)),
    }

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._group = None  # GroupRepo
        self._sources: list[str] = []
        self._have: dict[str, list[str]] = {}
        self._locals: list[str] = []
        # M32: the destination chosen on the right when not the group's branch, and
        # the group's branch then (a switch from the band resets it).
        self._target: str | None = None
        self._target_branch: str | None = None
        self._compared_target: str | None = None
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
        # Whose commits the lists show: the window's project filter, the sidebar's
        # rows (owner, 2026-12-08: no list of projects of its own here; M28),
        # set_projects_shown.

        self._source, self._source_model = branch_dropdown()
        self._source.set_tooltip_text("Any branch of any project of the group")
        self._source.connect("notify::selected", self._on_source_selected)
        self._left = CommitPanel(self._source, BranchKind.REMOTE, "")
        self._current, self._current_model = branch_dropdown(BranchKind.CURRENT)
        self._current.set_tooltip_text("The branch that receives the merge in every project: the group's, or "
                                       "another local branch every project has (nothing is switched; switch "
                                       "from the bar at the top)")
        self._current.connect("notify::selected", self._on_current_selected)
        self._right = CommitPanel(self._current, BranchKind.CURRENT, "")
        self._right.set_kind(BranchKind.CURRENT, "group branch")
        align_lists(self._left, self._right)
        # Explorer step B: a commit opens in the explorer, in its project, on its side.
        self._left.set_on_activate(lambda commit, project: self.emit("explore-requested", "left", project or "",
                                                                     commit.oid))
        self._right.set_on_activate(lambda commit, project: self.emit("explore-requested", "right", project or "",
                                                                      commit.oid))
        # Step 3c: Delete a branch… under the panels (owner, 2026-12-09: not in the
        # group branch's header), in every project (win.* actions, which act on the
        # group in group mode). New branch… is the band's only (M32).
        self._delete_menu = delete_menu_button("Delete one of the other local branches in every project that "
                                               "has it (never the group's branch)")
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
        options.append(self._delete_menu)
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
        bar.append(what)
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER, valign=Gtk.Align.END)
        self._reason = Gtk.Label(xalign=1, wrap=True, max_width_chars=44, css_classes=["dim-label"])
        right.append(self._reason)
        # M31 in group mode (owner, 2026-12-16): the same one window as for a single
        # repository (Merge ▾'s modes and the overwrite with the group's remote branch).
        self._merge = Gtk.Button(label="Merge…", halign=Gtk.Align.END, css_classes=["suggested-action"],
                                 tooltip_text="Choose how, in every project, and see the result before "
                                              "anything happens")
        self._merge.connect("clicked", self._on_merge_clicked)
        right.append(self._merge)
        bar.append(right)
        self._bar = bar
        self.append(bar)

        self._preview: GroupMergePreview | None = None
        self._preview_error: str | None = None
        self._preview_key: tuple | None = None
        self._preview_token = 0
        self._previewing = False
        self._busy = False
        self.connect("map", lambda *_: self._load())

    # -- public API -------------------------------------------------------------------

    def set_group(self, group) -> None:
        """The GroupRepo, or None when group mode ends."""
        self._group = group
        self._comparison = self._error = None
        self._target = self._target_branch = self._compared_target = None
        self._common = COMMON_HISTORY
        self._shown_projects = None
        self.update()

    def set_projects_shown(self, shown: set[str] | None) -> None:
        """The projects the window's filter shows (the sidebar's rows), None for all: only the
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
        """A group pull that diverged: `name` into the group's branch (M32: a
        destination chosen before is dropped)."""
        self.show_merge(name)

    def show_merge(self, source: str, destination: str | None = None) -> None:
        """`source` into `destination` in every project (None: the group's branch);
        M34 in group mode (owner, 2026-12-16): the merge back after a pack."""
        self._choose_destination(destination)
        self._fill_dropdowns()
        if source in self._sources:
            self._source.set_selected(self._sources.index(source))  # loads it (_on_source_selected)

    def update(self) -> None:
        """After every refresh of any project."""
        if (self._group.branch if self._group else None) != self._target_branch:
            self._target = None  # switched from the band: the group's branch again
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
        # M32: the destinations are the local branches every project has (merge_into
        # needs the branch in each); the group's branch first if a project lacks it.
        targets = group_locals(members)[0]
        if branch and branch not in targets:
            targets = [branch, *targets]
        changed = targets != self._locals
        self._locals = targets  # before self.destination reads them
        destination = self.destination
        sources = group_sources(members, destination)
        self._have = dict(sources)
        self._filling = True
        try:
            if changed:
                self._current_model.splice(0, self._current_model.get_n_items(), targets)
            if destination in targets:
                self._current.set_selected(targets.index(destination))
            names = [name for name, _have in sources]
            current = self.source
            if names != self._sources:
                self._sources = names
                self._source_model.splice(0, self._source_model.get_n_items(), names)
            # Keep the choice; else the group's remote branch; else the first.
            remote = f"{group.remote}/{destination}" if group and group.remote and destination else None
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

    @property
    def destination(self) -> str | None:
        """The branch that receives the merge in every project (M32): the one chosen
        on the right while every project still has it, else the group's branch."""
        branch = self._group.branch if self._group else None
        if self._target is not None and self._target in self._locals and self._target != branch:
            return self._target
        return branch

    def _target_arg(self) -> str | None:
        """None for the group's branch (each project's HEAD), else the destination."""
        branch = self._group.branch if self._group else None
        destination = self.destination
        return None if destination == branch else destination

    def _comparison_fits(self) -> bool:
        c = self._comparison
        return c is not None and c.source == self.source and self._compared_target == self._target_arg()

    def _choose_destination(self, name: str | None) -> None:
        """`name` becomes the destination (None: the group's branch); what was
        compared for the previous one is dropped."""
        branch = self._group.branch if self._group else None
        if (name or branch) == self.destination:
            return
        self._target, self._target_branch = (None if name == branch else name), branch
        self._comparison = self._error = self._compared_target = None
        self._preview = self._preview_error = self._preview_key = None
        self._preview_token += 1  # a dry run still running was for the previous destination
        self._previewing = False
        self._common = COMMON_HISTORY
        self._fill_dropdowns()
        self._fill_panels()
        self._render()
        self._load()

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
        background.start(self._compare(group, source, self._token, self._common, self._target_arg()))

    async def _compare(self, group, source: str, token: int, common: int, target: str | None) -> None:
        try:
            comparison, error = await group.compare(source, common, target=target), None
        except (GitError, ValueError) as exc:
            comparison, error = None, explain(exc)
        if token != self._token or group is not self._group:
            return
        self._comparison, self._error, self._compared_target = comparison, error, target
        self._fill_panels()
        self._render()
        self._maybe_preview()

    # -- dry run (step 3b) ------------------------------------------------------------

    def _preview_key_now(self) -> tuple | None:
        """What the dry run depends on: the source, every project's current commit,
        the destination (None: the group's branch) and, in each project, the
        source's and the destination's commits."""
        group, comparison = self._group, self._comparison
        if group is None or not self._comparison_fits():
            return None
        heads = tuple((m.label, m.repo.state.head.oid if m.repo.state else None) for m in group.members)
        return (comparison.source, heads, tuple((label, c.tip, c.target_tip) for label, c in comparison.per_project),
                self._compared_target)

    def _maybe_preview(self) -> None:
        key = self._preview_key_now()
        if key is None or key == self._preview_key or not self.get_mapped():
            return
        self._preview_key = key
        self._preview_token += 1
        self._previewing = True
        self._render_action()
        background.start(self._run_preview(self._group, key[0], key[3], self._preview_token))

    async def _run_preview(self, group, source: str, target: str | None, token: int) -> None:
        try:
            preview, error = await group.merge_preview(source, target), None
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

    @property
    def busy(self) -> bool:
        return self._busy

    def _render_action(self) -> None:
        group = self._group
        if group is None:
            return
        members, source = self._members(), self.source or ""
        fresh = (self._preview is not None and self._preview.source == source
                 and self._preview_key is not None and self._preview_key == self._preview_key_now())
        preview = self._preview if fresh else None
        blocked = self._blocked(members)
        # The page's line reads every project's dry run as the simplest merge would;
        # the window says what each way does.
        result = group_merge_verdict(preview, Strategy.FAST_FORWARD, blocked) if preview else None
        if self._previewing:
            self._dry.set_running("dry run in every project…")
        elif self._preview_error and not preview:
            self._dry.set_failed(self._preview_error)
        elif result is not None:
            self._dry.set_text("dry run:\n" + "\n".join(result.lines))
        else:
            self._dry.set_text("")
        destination = self.destination or ""
        protected = into_protected(destination, config.current()["safety.protected_branches"])
        self._protected.set_text(summaries.protected_note(destination) if protected else None)

        # "Merge…" opens the window while any of its ways is possible; else the reason.
        facts = self.merge_input()
        opts = merge_options(facts) if facts is not None else ()
        possible = any(o.possible for o in opts)
        reason = None if possible or not opts or self._previewing else opts[0].why_not
        self._reason.set_label(reason or "")
        self._reason.set_visible(bool(reason))
        self._merge.set_sensitive(possible and not self._busy)
        self.emit("merge-facts-changed")

    def merge_input(self) -> MergeInput | None:
        """What the "Merge…" window shows in group mode (owner, 2026-12-16): every
        project's comparison and dry run of the source selected now, as one; the
        overwrite only with the group's own remote branch (owner, 2026-12-04)."""
        group, source, destination = self._group, self.source, self.destination
        if group is None or source is None or group.branch is None or destination is None:
            return None
        members = self._members()
        comparison = self._comparison if self._comparison_fits() else None
        fresh = (not self._previewing and self._preview is not None and self._preview.source == source
                 and self._preview_key is not None and self._preview_key == self._preview_key_now())
        preview = self._preview if fresh else None
        blocked = self._blocked(members)
        elsewhere = self._target_arg() is not None
        own = f"{group.remote}/{group.branch}" if group.remote else None
        local_names = {b.name for _label, s in members for b in s.local_branches}
        kind = BranchKind.LOCAL if source in local_names else BranchKind.REMOTE
        # M32: each project's ids as compared, for GroupRepo.merge_into.
        ids = tuple((label, c.target_tip, c.tip) for label, c in comparison.per_project) if comparison else ()
        # Always group facts, also while the dry run runs: the window never reads as
        # a single repository in group mode.
        facts = (group_facts(len(group.members), source, preview.previews, preview.missing, preview.problems,
                             blocked) if preview is not None else
                 GroupFacts(len(group.members), (),
                            tuple(label for label, _c in comparison.per_project) if comparison else (), ()))
        return MergeInput(
            destination, source, kind,
            group_view(comparison.per_project, comparison.truncated) if comparison else None,
            group_preview(source, preview.previews) if preview is not None else None,
            preview_error=self._preview_error if not self._previewing else None,
            blocked="; ".join(f"{label}: {why}" for label, why in blocked.items()) or None,
            overwrite_refused=None if own is not None and source == own else
            f"Only the group's own remote branch{f' ({own})' if own else ''} can overwrite {group.branch} "
            "in every project.",
            dirty=sum(1 for _l, s in members for c in s.status.changes if c.is_tracked_change),
            protected=into_protected(destination, config.current()["safety.protected_branches"]),
            group=replace(facts, ids=ids),
            on=group.branch if elsewhere else None,
            # M33 "Then delete <source>…": the group's branch is refused by the
            # group-mode reason, a protected one here (as Delete a branch…).
            source_protected=source in set(config.current()["safety.protected_branches"]))

    def _blocked(self, members) -> dict[str, str]:
        """Why no merge can start, per project. Into a destination the group is not
        on (M32) your files are not touched: only an operation in progress blocks."""
        if self._target_arg() is None:
            return {label: reason for label, s in members if (reason := merge_blocked(s)) is not None}
        return {label: f"a {s.operation.value} is in progress" for label, s in members
                if s.operation is not Operation.NONE}

    def _on_merge_clicked(self, *_args) -> None:
        """"Merge…": the window opens the "Merge…" window; nothing runs yet."""
        if self._merge.get_sensitive() and self.source and not self._busy:
            self.emit("merge-window-requested")

    def begin_action(self) -> None:
        """A way chosen in the "Merge…" window starts: the view waits until the window
        calls set_busy(False) (or _run releases it)."""
        self._busy = True
        self._render_action()

    def _show_more(self) -> None:
        shown = self._comparison.common_count if self._comparison else 0  # may be more than asked (M25)
        self._common = max(self._common, shown) + COMMON_HISTORY
        self._load()

    # -- render -----------------------------------------------------------------------

    def _fill_panels(self) -> None:
        comparison = self._comparison
        if comparison is None or not self._comparison_fits():
            for side in (self._left, self._right):
                side.list.remove_all()
                side.set_count("")
            self._context_note.set_visible(False)
            return
        shown = self._shown_projects
        branch = self.destination or ""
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
        source, branch = self.source or "", self.destination or ""
        local_names = {b.name for _label, s in members for b in s.local_branches}
        kind = BranchKind.LOCAL if source in local_names else BranchKind.REMOTE
        self._left.set_kind(kind, "remote · source" if kind is BranchKind.REMOTE else "local · source")
        projects = summaries.plural(len(members), "project")
        # M32: a destination the group is not on, in the local branch color.
        elsewhere = self._target_arg() is not None
        target_kind = BranchKind.LOCAL if elsewhere else BranchKind.CURRENT
        self._right.set_kind(target_kind, f"local · destination, not checked out · {projects}" if elsewhere
                             else f"group branch · {projects}")
        self._sentence.set_parts(["Merge", Chip(source, kind), "→ into", Chip(branch, target_kind), f"in {projects}"]
                                 + (["· the group stays on", Chip(group.branch, BranchKind.CURRENT)]
                                    if elsewhere and group.branch else []))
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
        key = (tuple(deletable), local_source or None)
        if key == self._menu_key:
            return
        self._menu_key = key
        self._delete_menu.set_menu_model(
            delete_menu(deletable, "No branch to delete (not the group's or a protected one)"))
        # Only Delete is left (M32: New branch… is the band's).
        deletable_source = bool(local_source) and local_source in deletable
        self._source_menu.set_visible(deletable_source)
        if deletable_source:
            source_menu = Gio.Menu()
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
        """Choosing a branch on the right makes it the merge destination in every
        project (M32, owner 2026-12-16): nothing is switched; only the band at the
        top switches the group."""
        if self._filling or self._group is None:
            return
        index = self._current.get_selected()
        name = self._locals[index] if 0 <= index < len(self._locals) else None
        if name is not None:
            self._choose_destination(name)
