"""The explorer window (full spec §9 M24, approved by the owner 2026-12-04): browse,
compare and cherry-pick between the Branches page's two branches.

A **modal secondary window** (owner's choice): while it is open, the main window
cannot be changed, so the two never disagree. Two halves, the page's two branches
(assumption A1): left the source, right the current branch or the page's merge
destination (M32: then cherry-picking is off, it copies onto the branch you are on). Each half is a
navigation stack: its commit list, and a commit view (explorer_commit.CommitView)
pushed on a click, with ‹ Back. Actions only on the left (changes go left → right,
like merging): "Pick commits" ticks with the chained dry run, and on a commit view
"Cherry-pick into <current>…". (Copy file moved to the Files page as "Use this
version…", M26.)

Everything is asked and reported over this window (never over the blocked main
window). A cherry-pick that stops on conflicts closes it: the Branches page shows
its in-progress view.
"""

from __future__ import annotations

import asyncio

from gi.repository import Adw, GLib, Gtk, Pango

from gitcc import config
from gitcc.diagnostics import report_unexpected
from gitcc.git.branches import cherry_pick_args, cherry_pick_blocked, cherry_verdict, not_pickable, pick_order
from gitcc.git.group_branches import GroupComparison, group_pick_verdict
from gitcc.git.group_repo import GroupRepo, GroupUndoneError
from gitcc.git.merge import Badge, into_protected
from gitcc.git.models import BranchComparison, CompareCommit
from gitcc.git.repo import COMMON_HISTORY, Repo
from gitcc.git.runner import GitError, display_command, explain
from gitcc.widgets import background, dialogs, layout, summaries
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.branch_panels import NO_COMMON_HISTORY, CommitPanel, align_lists, fill_sides
from gitcc.widgets.branch_style import set_tint
from gitcc.widgets.dry_run_line import DryRunLine
from gitcc.widgets.explorer_commit import CommitView
from gitcc.widgets.project_chips import ProjectChips
from gitcc.widgets.timeline import Key, counterpart

PREVIEW_DELAY_MS = 300


class ExplorerHalf(Gtk.Box):
    """One side: its commit list, and the commit opened from it."""

    __gtype_name__ = "GitccExplorerHalf"

    def __init__(self, window: ExplorerWindow, side: str, branch: str, kind: BranchKind, role: str):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, hexpand=True, vexpand=True)
        self._window = window
        self.kind = kind
        self.side = side
        self.branch = branch
        self.view: CommitView | None = None
        self.project: str | None = None  # group mode: the project of the open commit
        self._page: Adw.NavigationPage | None = None
        self.panel = CommitPanel(Gtk.Label(label=branch, xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE,
                                           css_classes=["heading"]), kind, "")
        self.panel.set_kind(kind, role)
        self.panel.set_on_activate(lambda commit, project: window.open_commit(side, commit, project))
        self._nav = Adw.NavigationView(vexpand=True, hexpand=True)
        self._nav.add(Adw.NavigationPage(title=branch, child=self.panel))
        self._nav.connect("popped", self._on_popped)
        self.append(self._nav)

    def push(self, view: CommitView, project: str | None = None) -> None:
        if self.view is not None:
            self._nav.pop()
        bar = Adw.HeaderBar(show_start_title_buttons=False, show_end_title_buttons=False)
        # The commit keeps the background of the list it was opened from (owner, 2026-12-07).
        view.add_css_class("gitcc-section")
        set_tint(view, self.kind)
        content = Adw.ToolbarView(content=view)
        content.add_top_bar(bar)
        where = f"{project}: " if project else ""
        self._page = Adw.NavigationPage(title=f"{where}{view.commit.short} · {self.branch}", child=content)
        self._nav.push(self._page)
        self.view, self.project = view, project

    def _on_popped(self, _nav, page: Adw.NavigationPage) -> None:
        # "popped" may come after the transition: only the page shown now counts.
        if page is self._page:
            self.view, self._page, self.project = None, None, None
            self._window.update_highlights()


class ExplorerWindow(Adw.Window):
    __gtype_name__ = "GitccExplorerWindow"

    def __init__(self, main_window, repo: Repo | GroupRepo, source: str, current: str, source_kind: BranchKind,
                 open_side: str | None = None, open_oid: str | None = None, open_project: str | None = None,
                 shown: set[str] | None = None, on: str | None = None):
        """`repo`: the open repository, or the linked group (explorer step B: every
        project's commits, each commit in its project; Pick commits in every project).
        `on` (M32): the branch you are (the group is) on when the right half is
        another local branch, the page's merge destination; cherry-picking copies
        onto the branch you are on, so it is off then, with its reason."""
        group = repo if isinstance(repo, GroupRepo) else None
        where = f" in {summaries.plural(len(group.members), 'project')}" if group else ""
        super().__init__(modal=True, transient_for=main_window, title=f"Explore {source} → {current}{where}")
        width, height = main_window.get_width(), main_window.get_height()
        self.set_default_size(max(900, int(width * 0.95)), max(600, int(height * 0.92)))
        self._main = main_window
        self._repo = repo
        self._group = group
        self.source, self.current = source, current
        self._on = on if on != current else None
        self._no_pick = (f"Cherry-pick copies commits onto the branch you are on ({self._on}): switch to "
                         f"{current} from the bar at the top first." if self._on else None)
        self._comparison: BranchComparison | GroupComparison | None = None
        self._common = COMMON_HISTORY
        self._open = (open_side, open_oid, open_project)
        self._picking = False
        self._ticked: set[Key] = set()  # (project or None, full id)
        self._preview = None
        self._preview_token = 0
        self._timer = 0
        self._busy = False

        self._left = ExplorerHalf(self, "left", source, source_kind, "source")
        self._right = (ExplorerHalf(self, "right", current, BranchKind.LOCAL, "local · destination") if self._on
                       else ExplorerHalf(self, "right", current, BranchKind.CURRENT, "current branch"))
        align_lists(self._left.panel, self._right.panel)

        left_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER, hexpand=True)
        left_box.append(self._left)
        options = Gtk.Box(spacing=layout.GAP, margin_start=layout.GAP)
        self._pick_toggle = Gtk.ToggleButton(label="Pick commits", sensitive=self._no_pick is None,
                                             tooltip_text=self._no_pick or f"Tick commits of {source} to copy onto "
                                             f"{current}" + (", in every project at once" if group else ""))
        self._pick_toggle.connect("toggled", self._on_pick_toggled)
        options.append(self._pick_toggle)
        left_box.append(options)
        left_box.append(self._build_pick_bar())

        paned = Gtk.Paned(start_child=left_box, end_child=self._right, wide_handle=True,
                          shrink_start_child=False, shrink_end_child=False,
                          position=self.get_default_size()[0] // 2,
                          margin_start=layout.GAP, margin_end=layout.GAP, margin_bottom=layout.GAP, vexpand=True)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        # Group mode (M24): whose commits the two lists show, as on the Branches page.
        self._chips = ProjectChips(margin_start=layout.GAP, margin_end=layout.GAP, margin_bottom=layout.INNER,
                                   visible=group is not None)
        # The project opened is always shown, also when the window's filter hid it.
        start = None if shown is None else shown | ({open_project} if open_project else set())
        self._chips.set_projects(group.labels if group else [], shown=start)
        self._chips.connect("changed", lambda *_: self._fill())
        body.append(self._chips)
        body.append(paned)
        self._toasts = Adw.ToastOverlay(child=body)
        toolbar = Adw.ToolbarView(content=self._toasts)
        toolbar.add_top_bar(Adw.HeaderBar())
        self.set_content(toolbar)
        self.connect("close-request", self._on_close)
        background.start(self._load())

    # -- lists ------------------------------------------------------------------------

    async def _load(self) -> None:
        try:
            if self._on is not None:  # M32: the page's destination, not checked out (GroupRepo too)
                comparison = await self._repo.compare(self.source, self._common, target=self.current)
            else:
                comparison = await self._repo.compare(self.source, self._common)
        except (GitError, ValueError) as exc:
            self._show_problem("Cannot compare the branches", exc)
            return
        self._comparison = comparison
        if self._group is not None and comparison.problems:
            self.toast("Not compared in " + "; ".join(f"{label}: {why}" for label, why in comparison.problems))
        self._fill()
        side, oid, project = self._open
        self._open = (None, None, None)
        if oid:
            lists = self._lists()
            own = lists[0] if side == "left" else [*lists[1], *self._context()]
            for entry in [*own, *lists[2]]:
                entry_project, commit = entry if isinstance(entry, tuple) else (None, entry)
                if commit.oid == oid and entry_project == project:
                    self.open_commit(side, commit, project)
                    break

    def _lists(self) -> tuple[list, list, list, list]:
        """(left own, right own, shared, "=" pairs as keys): CompareCommits for one
        repository, (project, CompareCommit) for the projects the chips show."""
        c = self._comparison
        if c is None:
            return [], [], [], []
        if isinstance(c, GroupComparison):
            shown = self._chips.shown
            return (c.merged("source", shown), c.merged("current", shown), c.merged("common", shown),
                    c.pairs(shown))
        return (list(c.source_commits), list(c.current_commits), list(c.common),
                [((None, a), (None, b)) for a, b in c.pairs])

    def _context(self) -> list[tuple[str, CompareCommit]]:
        """Group mode: the commits of the projects without the source, on the right as
        context (owner, 2026-12-08: the right list always holds every project)."""
        c = self._comparison
        return c.context_commits(self._chips.shown) if isinstance(c, GroupComparison) else []

    def _missing_shown(self) -> list[str]:
        c, shown = self._comparison, self._chips.shown
        if not isinstance(c, GroupComparison):
            return []
        return [label for label in c.missing if shown is None or label in shown]

    def _fill(self) -> None:
        c = self._comparison
        if c is None:
            return
        left, right, shared, pairs = self._lists()
        no_history = isinstance(c, BranchComparison) and c.base is None
        fill_sides(self._left.panel, self._right.panel, left, right, shared, pairs, (self.source, self.current),
                   more=c.common_more, on_more=self._show_more, footer=NO_COMMON_HISTORY if no_history else None,
                   checks=self._check_for if self._picking else None, right_context=self._context())
        self.update_highlights()  # filling the lists cleared the marks
        commits = [entry[1] if isinstance(entry, tuple) else entry for entry in left]
        same = sum(1 for x in commits if x.equivalent)
        prefix = "more than " if c.truncated else ""
        text = f"{prefix}{summaries.plural(len(left), 'commit')} only here"
        self._left.panel.set_count(text + (f" · {same} already in {self.current}" if same else ""))
        missing = self._missing_shown()
        context = (f" · {summaries.plural(len(missing), 'project')} without {self.source}, shown as context"
                   if missing else "")
        self._right.panel.set_count(f"{prefix}{summaries.plural(len(right), 'commit')} only here{context}")
        self._render_pick_bar()

    def _show_more(self) -> None:
        c = self._comparison  # may hold more than asked (M25)
        shown = 0 if c is None else c.common_count if isinstance(c, GroupComparison) else len(c.common)
        self._common = max(self._common, shown) + COMMON_HISTORY
        background.start(self._load())

    def _check_for(self, commit: CompareCommit, project: str | None) -> Gtk.Widget:
        problem = not_pickable(commit)
        if problem is not None:
            return Gtk.CheckButton(sensitive=False, tooltip_text=problem, valign=Gtk.Align.START)
        key = (project, commit.oid)
        where = f" in {project}" if project else ""
        check = Gtk.CheckButton(active=key in self._ticked, valign=Gtk.Align.START,
                                tooltip_text=f"Copy {commit.short} onto {self.current}{where}")
        check.update_property([Gtk.AccessibleProperty.LABEL], [f"Pick {commit.short} {commit.summary}{where}"])
        check.connect("toggled", lambda b, k=key: self._on_tick(k, b.get_active()))
        return check

    def _left_commits(self) -> list[tuple[str | None, CompareCommit]]:
        """Every commit of the left list, own and shared, with its project (None: one
        repository)."""
        left, _right, shared, _pairs = self._lists()
        return [entry if isinstance(entry, tuple) else (None, entry) for entry in (*left, *shared)]

    # -- commit views -----------------------------------------------------------------

    def _shared_keys(self) -> list[Key]:
        return [(entry[0], entry[1].oid) if isinstance(entry, tuple) else (None, entry.oid)
                for entry in self._lists()[2]]

    def open_commit(self, side: str, commit: CompareCommit, project: str | None = None) -> None:
        """A commit of either list, in its own view; in group mode in its project's
        repository, "⇄ Other side" within that project."""
        key = (project, commit.oid)
        shared = key in set(self._shared_keys())
        # A project without the source (group mode): its commit is context only.
        no_other = (f"{project} has no {self.source}: nothing to compare with" if project is not None
                    and self._group is not None and project in self._missing_shown() else None)
        if no_other:
            where = f"On {self.current}; {no_other}"
        elif shared:
            where = "In both branches (their common history)"
        elif commit.equivalent:
            where = (f"Already in {self.current} (the same change, as another commit)" if side == "left"
                     else f"Already in {self.source} (the same change, as another commit)")
        else:
            where = (f"Only on {self.source}: not in {self.current}" if side == "left"
                     else f"Only on {self.current}: not in {self.source}")
        if project is not None:
            where = f"{project} · {where}"
        other = self._right if side == "left" else self._left
        half = self._left if side == "left" else self._right
        repo = self._repo_of(project)
        actions, problem = None, None
        if self._group is None and side == "left":  # group mode: Pick commits does it (B3)
            actions = (self.source, self.current)
            problem = (self._no_pick or (f"Only commits that {self.current} does not have can be copied"
                                         if shared else not_pickable(commit) or cherry_pick_blocked(repo.state)))
        view = CommitView(repo, commit, where, lambda o=other, p=project: self._oid_of(o, p), other.branch,
                          actions, problem, half.panel.tabs.get(key), tab_start=side == "right", no_other=no_other)
        view.connect("cherry-pick-requested", lambda _v, oid: self._run(self._confirm_pick({None: [oid]})))
        view.connect("toast", lambda _v, text: self.toast(text))
        half.push(view, project)
        self.update_highlights()

    def update_highlights(self) -> None:
        """A half showing its list marks the counterpart of the commit open in the
        other half (M25): the same shared commit, or the other commit of an "=" pair."""
        shared, pairs = self._shared_keys(), self._lists()[3]
        for half, other in ((self._left, self._right), (self._right, self._left)):
            key = None
            if half.view is None and other.view is not None:
                key = counterpart((other.project, other.view.commit.oid), shared, pairs)
            half.panel.highlight(key)

    def _repo_of(self, project: str | None) -> Repo:
        return self._group.member(project) if self._group is not None and project is not None else self._repo

    def _oid_of(self, half: ExplorerHalf, project: str | None) -> str | None:
        """What a half shows in `project` (None: the one repository): its open commit
        if it belongs there, else its branch's tip there."""
        if half.view is not None and half.project == project:
            return half.view.commit.oid
        c = self._comparison
        if half is self._left:
            if isinstance(c, GroupComparison):
                return next((comparison.tip for label, comparison in c.per_project if label == project), None)
            return c.tip if c else None
        state = self._repo_of(project).state
        return state.head.oid if state else None

    # -- Pick commits ---------------------------------------------------------------

    def _build_pick_bar(self) -> Gtk.Widget:
        bar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER, visible=False,
                      margin_start=layout.GAP, margin_end=layout.GAP, css_classes=["card"])
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER, margin_start=layout.GAP,
                        margin_end=layout.GAP, margin_top=layout.INNER, margin_bottom=layout.INNER)
        self._pick_sentence = Gtk.Label(xalign=0, wrap=True, css_classes=["heading"])
        self._pick_dry = DryRunLine()
        self._pick_command = Gtk.Label(xalign=0, wrap=True, selectable=True, css_classes=["monospace", "caption"])
        self._pick_button = Gtk.Button(label="Cherry-pick…", halign=Gtk.Align.END, css_classes=["suggested-action"])
        self._pick_button.connect("clicked", lambda *_: self._run(self._confirm_pick(self._orders())))
        for widget in (self._pick_sentence, self._pick_dry, self._pick_command, self._pick_button):
            inner.append(widget)
        bar.append(inner)
        self._pick_bar = bar
        return bar

    def _orders(self) -> dict[str | None, list[str]]:
        """The ticked commits to copy, oldest first: per project in group mode (also
        for projects the chips hide: the confirmation lists them), {None: ids} for one
        repository."""
        c = self._comparison
        if c is None:
            return {}
        if isinstance(c, GroupComparison):
            orders = {}
            for label, comparison in c.per_project:
                oids = {oid for project, oid in self._ticked if project == label}
                if oids:
                    orders[label] = pick_order(comparison.source_commits, oids)
            return orders
        oids = {oid for _project, oid in self._ticked}
        return {None: pick_order(c.source_commits, oids)} if oids else {}

    def _on_pick_toggled(self, button: Gtk.ToggleButton) -> None:
        self._picking = button.get_active()
        self._fill()

    def _on_tick(self, key: Key, on: bool) -> None:
        (self._ticked.add if on else self._ticked.discard)(key)
        self._preview = None
        self._render_pick_bar()
        if self._timer:
            GLib.source_remove(self._timer)
        self._timer = GLib.timeout_add(PREVIEW_DELAY_MS, self._start_preview)

    def _start_preview(self) -> bool:
        self._timer = 0
        orders = self._orders()
        if orders:
            self._preview_token += 1
            background.start(self._load_preview(orders, self._preview_token))
        return GLib.SOURCE_REMOVE

    async def _load_preview(self, orders: dict[str | None, list[str]], token: int) -> None:
        """The chained dry run: of the one repository, or of every project (B2)."""
        try:
            if self._group is not None:
                preview, error = await self._group.cherry_pick_preview(orders), None
            else:
                preview, error = await self._repo.cherry_pick_preview(orders[None]), None
        except (GitError, ValueError) as exc:
            preview, error = None, explain(exc)
        if token == self._preview_token and orders == self._orders():
            self._preview = preview if preview is not None else error
            self._render_pick_bar()

    def _blocked(self, orders: dict[str | None, list[str]]) -> dict[str | None, str]:
        """Where no cherry-pick can start now (uncommitted changes, an operation in
        progress, no identity), by project (None: the one repository)."""
        return {label: reason for label in (orders if self._group is not None else [None])
                if (reason := cherry_pick_blocked(self._repo_of(label).state)) is not None}

    def _render_pick_bar(self) -> None:
        self._pick_bar.set_visible(self._picking)
        if not self._picking:
            return
        orders = self._orders()
        n = sum(len(oids) for oids in orders.values())
        in_projects = f" in {summaries.plural(len(orders), 'project')}" if self._group is not None else ""
        self._pick_sentence.set_label(f"Copy {summaries.plural(n, 'commit')} from {self.source} onto "
                                      f"{self.current}{in_projects}, oldest first" if n else
                                      f"Tick the commits of {self.source} to copy onto {self.current}")
        blocked = self._blocked(orders)
        can_run = False
        if self._group is None and blocked:
            self._pick_dry.set_text(blocked[None])
        elif not n:
            self._pick_dry.set_text("")
        elif self._preview is None:
            self._pick_dry.set_running("dry run in every project…" if self._group is not None else "dry run…")
        elif isinstance(self._preview, str):
            self._pick_dry.set_failed(self._preview)
        elif self._group is not None:
            result = group_pick_verdict(self._preview, self._shorts(), blocked)
            can_run = result.can_run
            self._pick_dry.set_text("dry run:\n" + "\n".join(result.lines) + ("" if can_run else f"\n{result.reason}"),
                                    Badge.OK if can_run else Badge.WARNING)
        else:
            result = cherry_verdict(self._preview, self._shorts())
            can_run = result.can_run
            self._pick_dry.set_verdict(result.text, result.badge)
        self._pick_command.set_label(self._commands(orders))
        self._pick_button.set_label(f"Cherry-pick {n}{in_projects}…" if n else "Cherry-pick…")
        self._pick_button.set_sensitive(bool(n) and can_run and not self._busy)

    @staticmethod
    def _commands(orders: dict[str | None, list[str]]) -> str:
        """The exact commands, one per project ("app: git cherry-pick -x …")."""
        return "\n".join((f"{label}: " if label else "") + display_command(["git", *cherry_pick_args(oids, True)])
                         for label, oids in orders.items())

    def _shorts(self) -> dict[str, str]:
        return {commit.oid: commit.short for _project, commit in self._left_commits()}

    # -- confirmations and actions -----------------------------------------------------

    async def _confirm_pick(self, orders: dict[str | None, list[str]]) -> None:
        """Every cherry-pick is asked first, listing the commits (oldest first); a dry
        run is made right now; a protected current branch is named."""
        if self._group is not None:
            await self._confirm_group_pick(orders)
            return
        oids = orders.get(None, [])
        state = await self._repo.refresh()
        blocked = cherry_pick_blocked(state)
        if blocked:
            raise ValueError(blocked)
        preview = await self._repo.cherry_pick_preview(oids)
        result = cherry_verdict(preview, self._shorts())
        if not result.can_run:
            raise ValueError(result.text)
        by_oid = {c.oid: c for _project, c in self._left_commits()}
        items = [f"{by_oid[o].short} {by_oid[o].summary}" if o in by_oid else o[:7] for o in oids]
        protected = into_protected(self.current, config.current()["safety.protected_branches"])
        n = len(oids)
        dialogs.confirm(
            self, f"Copy {summaries.plural(n, 'commit')} onto {self.current}?",
            (f"Each commit is copied onto {self.current} as a new commit, oldest first; the original "
             f"stays on {self.source}. Its message records where it came from."),
            ("pick", "Cherry-pick anyway" if result.risky else f"Cherry-pick {n}"),
            lambda: self._run(self._pick(oids)),
            dialogs.note(f"Conflicts expected: {result.text}. You then resolve them in your editor, or "
                         "abort.", warning=True) if result.risky else None,
            dialogs.note(summaries.protected_note(self.current), warning=True)
            if protected else None,
            dialogs.item_list(items),
            dialogs.note(display_command(["git", *cherry_pick_args(oids, True)])),
            appearance=Adw.ResponseAppearance.DESTRUCTIVE if result.risky or protected
            else Adw.ResponseAppearance.SUGGESTED)

    async def _pick(self, oids: list[str]) -> None:
        self._busy = True
        try:
            done = await self._repo.cherry_pick(oids, True)
        finally:
            self._busy = False
        if not done:
            # Stopped on conflicts: the Branches page shows how to go on.
            self.close()
            self._main.toast("The cherry-pick stopped with conflicts: resolve them, then Continue or Abort "
                             "on the Branches page.")
            return
        self._ticked.clear()
        self.toast(f"{self.current} now has {summaries.plural(len(oids), 'commit')} copied from {self.source}: "
                   "push them from the Push page")
        await self._load()

    async def _confirm_group_pick(self, orders: dict[str | None, list[str]]) -> None:
        """Group mode (B3): one confirmation for every project, listing each one's
        commits and commands; checked and dry-run in every project right now (all or
        nothing: GroupRepo.cherry_pick checks it all again before anything runs)."""
        group = self._group
        for m in group.members:
            await m.repo.refresh()
        result = group_pick_verdict(await group.cherry_pick_preview(orders), self._shorts(), self._blocked(orders))
        if not result.can_run:
            raise ValueError(f"Nothing can be copied: {result.reason}")
        by_key = {(project, c.oid): c for project, c in self._left_commits()}
        parts = [dialogs.titled_list(f"{label} · {summaries.plural(len(oids), 'commit')}",
                                     [f"{by_key[(label, o)].short} {by_key[(label, o)].summary}"
                                      if (label, o) in by_key else o[:7] for o in oids])
                 for label, oids in orders.items()]
        protected = into_protected(self.current, config.current()["safety.protected_branches"])
        n, projects = result.incoming, summaries.plural(len(orders), "project")
        dialogs.confirm(
            self, f"Copy {summaries.plural(n, 'commit')} onto {self.current} in {projects}?",
            (f"Each project's commits are copied onto {self.current} there as new commits, oldest first; the "
             f"originals stay on {self.source}, and each message records where it came from. All or nothing: "
             "if Git fails in one project, every project goes back to where it is now."),
            ("pick", f"Cherry-pick in {projects}"), lambda: self._run(self._pick_group(orders)),
            dialogs.note(summaries.protected_note(self.current), warning=True) if protected else None,
            *parts, dialogs.note(self._commands(orders)),
            appearance=Adw.ResponseAppearance.DESTRUCTIVE if protected else Adw.ResponseAppearance.SUGGESTED)

    async def _pick_group(self, orders: dict[str | None, list[str]]) -> None:
        self._busy = True
        self._render_pick_bar()
        try:
            copied = await self._group.cherry_pick(orders, self._shorts())
        except GroupUndoneError as exc:
            heading, body, items = summaries.group_undone(exc)
            dialogs.inform(self, heading, body, dialogs.item_list(items, monospace=False) if items else None)
            return
        finally:
            self._busy = False
            self._render_pick_bar()
        self._ticked.clear()
        got = summaries.join_names([f"{label} {n}" for label, n in copied])
        self.toast(f"{self.current} now has commits copied from {self.source} ({got}): push them from the Push page")
        await self._load()

    # -- helpers ----------------------------------------------------------------------

    def toast(self, text: str) -> None:
        self._toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=6))

    def _run(self, coro) -> None:
        """Errors are shown over this window: the main window is blocked behind it."""
        task = background.start(coro)
        task.add_done_callback(self._done)

    def _done(self, task: asyncio.Future) -> None:
        if task.cancelled() or task.exception() is None:
            return
        exc = task.exception()
        if isinstance(exc, (GitError, ValueError)):
            self._show_problem("Not possible" if isinstance(exc, ValueError)
                               else summaries.failure_title(exc.result.argv), exc)
        else:
            report_unexpected(exc)

    def _show_problem(self, heading: str, exc: Exception) -> None:
        """The same dialogs as the main window's, over the explorer (its console is
        behind this modal window: no "Show in console")."""
        if isinstance(exc, GitError):
            dialogs.git_error(self, heading, exc.explanation, str(exc))
        else:
            dialogs.inform(self, heading, str(exc))

    def _on_close(self, *_args) -> bool:
        self._repo.request_refresh()  # the page shows what a cherry-pick or a copy changed
        return False
