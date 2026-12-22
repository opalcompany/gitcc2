"""Main window: header bar, view switcher, branch bar, identity box, pages, console,
toasts. See CLAUDE.md §4.1–§4.3, §4.9, §4.10. Its methods by area are in gitcc/win/
(mixins, refactoring R4); this file builds the window and holds all of its state.

Layout (top to bottom, milestone 21):
    Adw.HeaderBar      repo menu · [Workspace | Push | Branches | Repository | Init] · [fetch|pull|push] menu
    context band       ContextBand, one row (M29): IdentityBox, then BranchBar (or
                       GroupBar) with the remote chip; a remote warning line under it;
                       hidden on the Init page and when no repository is open
    Adw.Banner         operation in progress / detached HEAD; programs banner
    Gtk.Paned          pages (Adw.ViewStack) above, ConsolePanel below (its bar holds
                       Data folder · https · Hooks and LFS)
    Adw.ViewSwitcherBar  the pages, only in a narrow window (Adw.Breakpoint)
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

from gitcc import APP_NAME, config, system
from gitcc.git import urls
from gitcc.git.history import CommandHistory, global_history_path
from gitcc.git.group_repo import GroupRepo
from gitcc.git.models import Operation, RepoState
from gitcc.git.repo import Repo
from gitcc.git.runner import GitRunner
from gitcc.git.sync import blocked_remote, fetch_remote
from gitcc.groups import RepoGroups
from gitcc.settings import Settings
from gitcc.widgets import background, branch_style, layout, summaries
from gitcc.widgets.action_gate import ActionGate, ActionKind
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.branches_page import BranchesPage
from gitcc.widgets.busy_strip import BusyStrip
from gitcc.widgets.console import ConsolePanel
from gitcc.widgets.console_status import ConsoleStatus
from gitcc.widgets.context_band import ContextBand
from gitcc.widgets.group_push_page import GroupPushPage
from gitcc.widgets.init_page import InitPage
from gitcc.widgets.layout_report import LayoutReport
from gitcc.widgets.push_page import PushPage
from gitcc.widgets.repo_groups_ui import RepoGroupsController
from gitcc.widgets.repo_list import GroupDot
from gitcc.widgets.pipelines_page import PipelinesPage
from gitcc.widgets.repository_page import RepositoryPage
from gitcc.widgets.workspace_page import WorkspacePage
from gitcc.win.branches import BranchesMixin
from gitcc.win.commit import CommitMixin
from gitcc.win.group_mode import GroupModeMixin
from gitcc.win.lifecycle import LifecycleMixin
from gitcc.win.menu import MenuMixin
from gitcc.win.pipelines import PipelinesMixin
from gitcc.win.push import PushMixin
from gitcc.win.remotes import RemotesMixin
from gitcc.win.run import RunMixin
from gitcc.win.sync import SyncMixin
from gitcc.win.trust import TrustMixin


_OPERATION_TEXT = {
    Operation.MERGE: "Merge in progress. Resolve the conflicts in your editor, then commit or abort.",
    Operation.REBASE: "Rebase in progress. Continue or abort it in the terminal.",
    Operation.CHERRY_PICK: "Cherry-pick in progress. Resolve the conflicts, then continue or abort it "
                           "on the Branches page.",
    Operation.REVERT: "Revert in progress. Continue or abort it in the terminal.",
    Operation.BISECT: "Bisect in progress. Switching branches is disabled until it ends.",
}


class MainWindow(RunMixin, TrustMixin, LifecycleMixin, MenuMixin, GroupModeMixin, RemotesMixin, SyncMixin,
                 BranchesMixin, CommitMixin, PushMixin, PipelinesMixin, Adw.ApplicationWindow):
    __gtype_name__ = "GitccMainWindow"

    def __init__(self, app: Adw.Application, settings: Settings, runner: GitRunner):
        super().__init__(application=app, title=APP_NAME)
        self.settings = settings
        self.runner = runner
        # https off unless the user turned it on (CLAUDE.md §3, protocol whitelist).
        urls.set_https_allowed(settings.get("allow_https") is True)
        self.repo: Repo | None = None
        self._global_history = CommandHistory(global_history_path())
        self._history = self._global_history  # the open repository's, else global
        self._console_placed = False  # ignore paned moves until the first placement
        self.set_default_size(*layout.fit_window(
            settings.get("window_width"), settings.get("window_height"), self._monitor_size()))
        self._groups = RepoGroups(settings)
        self.group_alerts: dict[str, str] = {}  # linked group id -> out-of-line text
        self._group_repos: dict[Path, Repo] = {}  # projects of a group opened besides the open one
        # Group mode (full spec §9): the Commit page acts on the linked group of the open
        # repository, through a GroupRepo; the other pages keep the open project.
        self._group: GroupRepo | None = None
        self._group_key: tuple | None = None  # what self._group was built for
        self._group_token = 0  # a newer _sync_group_mode wins over a slower one
        # A linked group always opens in group mode (M28); "Open alone": this project's
        # path, opened as a single repository until the group's title or another open.
        self._open_alone: str | None = None
        # The project filter (M28: the group's rows in the sidebar): labels shown, None = all.
        self._projects_shown: set[str] | None = None
        self._project_rows_seen: dict | None = None  # the sidebar's rows last drawn
        self._last_group_commit: tuple[str, list[str]] | None = None  # (id, projects committed)
        self._pending_group_commit: tuple[str, str] | None = None  # (message, id) after a partial commit
        self._merge_window = None  # the open "Merge…" window (M31), fed by the Branches page
        self._groups_ui = RepoGroupsController(
            self, self._groups, on_changed=self._update_repo_indicator,
            before_dialog=self._close_sidebar_overlay)

        self._build_ui()
        self._install_actions()
        runner.connect("command-started", self._on_command_started)
        runner.connect("command-finished", self._on_command_finished)
        self.connect("notify::is-active", self._on_active_changed)
        self.connect("close-request", self._on_close_request)
        self.connect("map", lambda *_: GLib.idle_add(self._measure_pages))

        self._console.load_history(self._history.load())
        self._init_page.set_context(runner, None)
        self._show_repository(None)

    # =========================================================================
    # UI construction
    # =========================================================================

    def _build_ui(self) -> None:
        self._build_pages()

        # -- header bar ---------------------------------------------------------
        # Only the repository, the pages and the sync actions (milestone 21); gitcc's
        # own status (data folder, https, hooks and LFS) is in the console bar.
        header = Adw.HeaderBar()
        self._switcher = Adw.ViewSwitcher(stack=self._stack, policy=Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(self._switcher)
        # Narrow window: the pages move to a bar at the bottom (see _add_breakpoint).
        self._switcher_bar = Adw.ViewSwitcherBar(stack=self._stack)

        # Data folder, https, Hooks and LFS: in the console bar (widgets/console_status.py).
        self._narrow = False
        self._status = ConsoleStatus(self, self.settings)

        # The sidebar (milestone 22, D1) lists the repositories by group; ◧ shows or
        # hides it. While it is hidden, the open repository's name and group dot
        # stand next to ◧.
        self._sidebar_button = Gtk.ToggleButton(
            icon_name="sidebar-show-symbolic", tooltip_text="Repositories (F9)")
        branch_style.accessible_label(self._sidebar_button, "Show or hide the repositories")
        header.pack_start(self._sidebar_button)
        self._repo_title = Gtk.Box(spacing=6)
        self._repo_dot = GroupDot()
        self._repo_title.append(self._repo_dot)
        self._repo_label = Gtk.Label(label="No repository", ellipsize=Pango.EllipsizeMode.END,
                                     max_width_chars=24, css_classes=["heading"])
        self._repo_title.append(self._repo_label)
        # Group mode (M15): "● Work ⛓ · feature/login", icon and words.
        self._repo_link = Gtk.Image(icon_name="insert-link-symbolic", visible=False)
        self._repo_title.insert_child_after(self._repo_link, self._repo_dot)
        header.pack_start(self._repo_title)

        menu = Gio.Menu()
        section = Gio.Menu()
        section.append("Refresh", "win.refresh")
        section.append("Fetch all remotes", "win.fetch-all")
        section.append("Show or hide console", "win.toggle-console")
        section.append("Clear command history…", "win.clear-history")
        menu.append_section(None, section)
        config_section = Gio.Menu()
        config_section.append("Open configuration file", "win.open-config")
        config_section.append("Reload configuration", "win.reload-config")
        menu.append_section(None, config_section)
        about = Gio.Menu()
        about.append("Keyboard shortcuts", "win.shortcuts")
        about.append(f"About {APP_NAME}", "win.about")
        menu.append_section(None, about)
        main_menu = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                   tooltip_text="Main menu")
        branch_style.accessible_label(main_menu, "Main menu")
        header.pack_end(main_menu)

        # Fetch, Pull and Push as one linked group (milestone 21).
        sync = Gtk.Box(css_classes=["linked"])
        self._fetch_button = Gtk.Button(icon_name="gitcc-fetch-symbolic",
                                        tooltip_text="Fetch from the remote", action_name="win.fetch")
        branch_style.accessible_label(self._fetch_button, "Fetch")
        sync.append(self._fetch_button)

        self._pull_button = Gtk.Button(tooltip_text="Pull: fetch, then fast-forward only",
                                       action_name="win.pull")
        self._pull_content = Adw.ButtonContent(icon_name="go-down-symbolic", label="")
        self._pull_button.set_child(self._pull_content)
        sync.append(self._pull_button)

        # Push opens the Push page: the user sees what goes where before pushing.
        self._push_button = Gtk.Button(tooltip_text="Review and push outgoing commits",
                                       action_name="win.show-push")
        self._push_content = Adw.ButtonContent(icon_name="go-up-symbolic", label="")
        self._push_button.set_child(self._push_content)
        sync.append(self._push_button)
        header.pack_end(sync)

        # Spinning while an action runs (CLAUDE.md §3). Queries are not counted: they
        # run on every refresh and would make it flicker on each window focus.
        self._spinner = Gtk.Spinner(tooltip_text="An action is running: wait for it to finish", visible=False)
        header.pack_end(self._spinner)
        self._running_actions = 0
        # One action at a time, said by the strip and the spinner for the whole action
        # (owner, 2026-12-09; widgets/action_gate.py): _run asks the gate.
        self._gate = ActionGate()
        self._busy_timer = 0
        self._busy_shown = False
        self._staging_tail: asyncio.Future | None = None  # ticks run one after the other
        self._outcome: str | None = None  # _mark_outcome
        self._owner_pages: set[str] = set()  # pages already busy when the running action began

        # -- bars below the header -------------------------------------------------
        # Branch bar (or the group's bar) and identity box: one context band
        # (widgets/context_band.py); its parts keep their names here.
        self._context_band = ContextBand()
        # The page shown now (the pages are built before the band, _build_pages):
        # later changes come through _on_page_changed.
        self._tint_band()
        self._branch_bar = self._context_band.branch_bar
        self._group_bar = self._context_band.group_bar
        self._branch_bar.connect("switch-requested", lambda _b, name: self._run(lambda: self._switch(name)))
        self._branch_bar.connect("compare-changed", self._on_compare_changed)
        # "Make default…" (milestone 30): confirmed in words, then the upstream is set.
        self._branch_bar.connect("set-upstream-requested", lambda _b, ref: self._make_default(ref))
        self._branch_bar.connect("fetch-requested", lambda *_: self.activate_action("win.fetch"))
        self._branch_bar.connect("add-remote-requested", self._on_add_remote_requested)
        self._group_bar.connect("show-all", lambda *_: self.show_all_projects())
        self._group_bar.connect("switch-requested", self._on_group_switch_requested)
        self._banner = Adw.Banner()
        # Programs named by the repository's own configuration, off until reviewed
        # (git/trust.py, CLAUDE.md §3).
        self._trust_banner = Adw.Banner(button_label="Review…")
        self._trust_banner.connect("button-clicked", lambda *_: self._on_trust_banner())

        # -- content: pages above, console below ------------------------------------
        self._console = ConsolePanel()
        self._console.attach(self.runner)
        for button in self._status.buttons:
            self._console.status_box.append(button)
        # Open at every start (owner, 2026-12-08: always visible by default); it can
        # be collapsed while gitcc runs, which is not remembered.
        self._console.set_property("expanded", True)
        self._console.connect("notify::expanded", lambda *_: self._on_console_expanded())

        self._paned = Gtk.Paned(
            orientation=Gtk.Orientation.VERTICAL,
            start_child=self._stack,
            end_child=self._console,
            resize_start_child=True,
            resize_end_child=False,
            shrink_start_child=True,  # pages scroll; the console keeps its height
            shrink_end_child=False,
        )
        self._paned.connect("notify::position", self._on_paned_moved)
        self._paned.connect("map", lambda *_: GLib.idle_add(self._place_console))

        # The context band and the banners sit in the content, above the pages, not
        # among the toolbar view's top bars: there a wrapping part (the group's
        # project pills, a long warning) was given the height it needs at its
        # narrowest, one pill per line, so a group of 20 projects left an empty
        # band over half the page (owner, 2026-12-08). In a Box the height follows
        # the real width.
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._paned.set_vexpand(True)
        toolbar = Adw.ToolbarView(content=content)
        self._toolbar = toolbar
        self._pages_min = layout.PAGES_MIN  # until measured (_measure_pages)
        self._overlay_threshold = 0
        toolbar.add_top_bar(header)
        # The current branch's color under the header bar (milestone 22, M1); it
        # also shows that an action runs (owner, 2026-12-09).
        self._strip = BusyStrip()
        toolbar.add_top_bar(self._strip)
        content.append(self._context_band)
        content.append(self._banner)
        content.append(self._trust_banner)
        content.append(self._paned)
        toolbar.add_bottom_bar(self._switcher_bar)
        toolbar.set_top_bar_style(Adw.ToolbarStyle.RAISED_BORDER)

        # Sidebar on the left, the rest on the right (milestone 22, D1); in a narrow
        # window the same sidebar opens as an overlay.
        self._split = Adw.OverlaySplitView(
            sidebar=self._build_sidebar(), content=toolbar,
            show_sidebar=self.settings.get("sidebar_shown") is not False)
        self._split.bind_property("show-sidebar", self._sidebar_button, "active",
                                  GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE)
        self._split.connect("notify::show-sidebar", lambda *_: self._on_sidebar_shown())
        self._split.connect("notify::collapsed", lambda *_: self._update_repo_title())
        self._toasts = Adw.ToastOverlay(child=self._split)
        self._layout_report = LayoutReport(self._toasts)
        self.set_content(self._toasts)
        self._add_breakpoint()
        self._update_repo_title()
        self._update_recent_menu()

    def _build_pages(self) -> None:
        """The pages and their signals: the one place that wires them (milestone 27
        joined the Commit and Files pages into the Workspace page)."""
        self._stack = Adw.ViewStack(vexpand=True)
        self._workspace_page = WorkspacePage()
        self._push_page = PushPage()
        # Group mode (M17): the group's Push page takes the Push page's place.
        self._group_push_page = GroupPushPage()
        self._group_push_page.connect("push-requested", self._on_group_push_requested)
        self._group_push_page.connect("show-in-files-requested", lambda _p, path: self._show_in_files(path))
        self._push_holder = Gtk.Stack()
        self._push_holder.add_named(self._push_page, "project")
        self._push_holder.add_named(self._group_push_page, "group")
        # Told apart at a glance (owner, 2026-12-08): Workspace = your local work, Push =
        # toward the remote (group mode too: the holder carries the tint).
        branch_style.set_page_tint(self._workspace_page, BranchKind.CURRENT)
        branch_style.set_page_tint(self._push_holder, BranchKind.REMOTE)
        self._branches_page = BranchesPage()
        # Every branch in one table (M35): read-only, its steps on the other pages.
        self._repository_page = RepositoryPage()
        self._repository_page.connect("explore-requested", self._on_repository_explore)
        # Sequences of single actions, one step at a time (M37).
        self._pipelines_page = PipelinesPage()
        self._pipelines_page.connect("start-requested", lambda _p, name: self._run(self._start_pipeline(name)))
        self._pipelines_page.connect("toast", lambda _p, message: self.toast(message))
        # S3a: the next step's dry run (queries only), Run… (dry run again, the one
        # confirmation, then the step through _run), a step waiting on its conflicts.
        self._pipelines_page.connect(
            "dry-run-requested", lambda _p, name, index: background.start(self._pipeline_dry_run(name, index)))
        self._pipelines_page.connect(
            "run-requested",
            lambda _p, name, index, message: background.start(self._pipeline_run_step(name, index, message)))
        self._pipelines_page.connect(
            "waiting-check-requested", lambda _p, name: background.start(self._pipeline_check_waiting(name)))
        # S4: Undo last step… (its confirmation, then the undo through _run).
        self._pipelines_page.connect("undo-requested", lambda _p, name: background.start(self._pipeline_undo(name)))
        self._pipelines_page.connect("restore-requested",
                                     lambda _p, name: background.start(self._pipeline_restore(name)))
        self._init_page = InitPage()
        self._workspace_page.connect("stage-requested", lambda _p, paths: self._on_stage_requested(paths))
        self._workspace_page.connect("unstage-requested", lambda _p, paths: self._run_on_target("unstage", paths))
        self._workspace_page.connect(
            "commit-requested", lambda _p, message, amend: self._confirm_commit(message, amend)
        )
        self._push_page.connect("push-requested", self._on_push_requested)
        self._push_page.connect("undo-requested", lambda *_: self._run(self._confirm_undo()))
        self._push_page.connect("show-in-files-requested", lambda _p, path: self._show_in_files(path))
        self._workspace_page.connect("ignore-requested", self._on_ignore_requested)
        self._workspace_page.connect("stage-ignored-requested", self._on_stage_ignored_requested)
        self._workspace_page.connect("discard-requested", self._on_discard_requested)
        self._workspace_page.connect("use-version-requested", self._on_use_version_requested)
        self._workspace_page.connect("toast", lambda _p, message: self.toast(message))
        self._branches_page.connect("merge-window-requested", lambda *_: self._open_merge_window())
        self._branches_page.connect("merge-facts-changed", lambda *_: self._feed_merge_window())
        self._branches_page.connect("explore-requested", self._on_explore_requested)
        self._branches_page.connect("group-explore-requested", self._on_group_explore_requested)
        self._branches_page.connect("abort-requested", lambda _p, operation: self._confirm_abort(operation))
        self._branches_page.connect("continue-requested", lambda *_: self._run(self._continue_cherry_pick))
        self._branches_page.connect("refresh-requested", lambda *_: self.activate_action("win.refresh"))
        # Workspace (M27): the Commit and Files pages joined; every file, a file's
        # changes, content, versions and history.
        self._page_workspace = self._stack.add_titled_with_icon(
            self._workspace_page, "workspace", "Workspace", "document-edit-symbolic"
        )
        self._page_push = self._stack.add_titled_with_icon(
            self._push_holder, "push", "Push", "go-up-symbolic"
        )
        self._page_branches = self._stack.add_titled_with_icon(
            self._branches_page, "branches", "Branches", "gitcc-branch-symbolic"
        )
        self._page_pipelines = self._stack.add_titled_with_icon(
            self._pipelines_page, "pipelines", "Pipelines", "gitcc-pipeline-symbolic"
        )
        self._page_repository = self._stack.add_titled_with_icon(
            self._repository_page, "repository", "Repository", "view-list-symbolic"
        )
        self._stack.add_titled_with_icon(self._init_page, "init", "Init", "list-add-symbolic")
        self._stack.connect("notify::visible-child-name", lambda *_: self._on_page_changed())
        self._init_page.connect("recent-activated", lambda _p, path: self.open_repository(path))
        self._init_page.connect("toast", lambda _p, message: self.toast(message))
        self._init_page.connect("git-error", lambda _p, exc: self._report_git_error(exc))
        self._init_page.connect(
            "repository-created",
            lambda _p, path, records: self._run(self._open_created(Path(path), records)))
        self._init_page.connect(
            "new-repository-created",
            lambda _p, local, target, bare, remote, initialized, records:
                self._run(self._new_repository_created(local, target, bare, remote, initialized, records)))

    def _build_sidebar(self) -> Gtk.Widget:
        """Repositories by group with their badges (mockup M2)."""
        header = Adw.HeaderBar(show_title=True)
        header.set_title_widget(Adw.WindowTitle(title="Repositories"))
        search = Gtk.Button(icon_name="system-search-symbolic",
                            tooltip_text=f"Search repositories ({system.primary_key_label()}+K)",
                            action_name="win.search-repos")
        branch_style.accessible_label(search, "Search repositories")
        header.pack_start(search)
        new_group = Gtk.Button(icon_name="list-add-symbolic", tooltip_text="New group…",
                               action_name="win.group-new")
        branch_style.accessible_label(new_group, "New group…")
        header.pack_end(new_group)

        self._sidebar_list = self._groups_ui.make_list()
        self._sidebar_list.set_margin_start(layout.INNER)
        self._sidebar_list.set_margin_end(layout.INNER)
        self._sidebar_list.set_margin_top(layout.INNER)
        self._sidebar_list.set_margin_bottom(layout.INNER)
        scroller = Gtk.ScrolledWindow(child=self._sidebar_list, vexpand=True,
                                      hscrollbar_policy=Gtk.PolicyType.NEVER)
        open_button = Gtk.Button(action_name="win.open", margin_start=layout.INNER,
                                 margin_end=layout.INNER, margin_top=layout.INNER,
                                 margin_bottom=layout.INNER,
                                 tooltip_text=f"{system.primary_key_label()}+O")
        open_button.set_child(Adw.ButtonContent(icon_name="folder-open-symbolic",
                                                label="Open repository…"))
        open_button.add_css_class("flat")
        # Open group (owner, 2026-12-08): a folder's repositories as one linked group.
        open_group = Gtk.Button(action_name="win.open-group", margin_start=layout.INNER,
                                margin_end=layout.INNER, margin_bottom=layout.INNER,
                                tooltip_text=f"The repositories directly inside a folder, as one group "
                                             f"({system.primary_key_label()}+Shift+O)")
        open_group.set_child(Adw.ButtonContent(icon_name="folder-symbolic", label="Open group…"))
        open_group.add_css_class("flat")
        bottom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        bottom.append(open_button)
        bottom.append(open_group)
        sidebar = Adw.ToolbarView(content=scroller)
        sidebar.add_top_bar(header)
        sidebar.add_bottom_bar(bottom)
        return sidebar

    def _close_sidebar_overlay(self) -> None:
        """Narrow window: the sidebar is an overlay; close it before a dialog or once
        a repository is chosen. In a wide window it stays."""
        if self._split.get_collapsed():
            self._split.set_show_sidebar(False)

    def _on_sidebar_shown(self) -> None:
        # Remembered only in a wide window: the overlay opens and closes per use.
        if not self._split.get_collapsed():
            self.settings.update(save=False, sidebar_shown=self._split.get_show_sidebar())
        self._update_repo_title()

    def _update_repo_title(self) -> None:
        """The open repository's name next to ◧, always: the sidebar row can be
        scrolled out of sight, and which repository a commit or push comes from must
        never be in doubt (CLAUDE.md §1, always-visible context)."""
        self._repo_title.set_visible(True)

    @staticmethod
    def _monitor_size() -> tuple[int, int] | None:
        """The first monitor's size, for the default window size (D4)."""
        display = Gdk.Display.get_default()
        monitors = display.get_monitors() if display else None
        monitor = monitors.get_item(0) if monitors and monitors.get_n_items() else None
        if monitor is None:
            return None
        geometry = monitor.get_geometry()
        return geometry.width, geometry.height

    def _add_breakpoint(self) -> None:
        """Narrow window (milestone 21): the pages move from the header bar to a bar at
        the bottom, and the identity and remote boxes stack."""
        self.set_size_request(600, 480)
        narrow_window = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 820sp"))

        def narrow(on: bool) -> None:
            self._switcher.set_visible(not on)
            self._switcher_bar.set_reveal(on)
            # Milestone 22, M3–M8: every part has its narrow layout.
            self._narrow = on
            for part in (self._context_band, self._workspace_page, self._push_page, self._group_push_page,
                         self._branches_page, self._pipelines_page, self._repository_page, self._console):
                part.set_narrow(on)
            self._status.set_narrow(on)
            self._update_switches()
            if not on:
                GLib.idle_add(self._measure_pages)  # the wide layout is back

        narrow_window.connect("apply", lambda *_: narrow(True))
        narrow_window.connect("unapply", lambda *_: narrow(False))
        self.add_breakpoint(narrow_window)

        # Without room for both, the sidebar would squeeze the pages: it becomes an
        # overlay, closed until ◧ opens it (D1, mockup M3). The width at which this
        # happens follows sidebar.width (_apply_sidebar_width).
        self._no_room = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 1240sp"))

        def overlay(on: bool) -> None:
            self._split.set_collapsed(on)
            self._split.set_show_sidebar(not on and self.settings.get("sidebar_shown") is not False)

        self._no_room.connect("apply", lambda *_: overlay(True))
        self._no_room.connect("unapply", lambda *_: overlay(False))
        self.add_breakpoint(self._no_room)
        self._apply_sidebar_width()

    def _apply_sidebar_width(self) -> None:
        """sidebar.width from config.toml: a fixed width (minimum = maximum, so the
        split view's share of the window does not shrink it), and the overlay
        threshold that goes with it. Called again on Reload configuration."""
        width = config.current()["sidebar.width"]
        self._split.set_min_sidebar_width(width)
        self._split.set_max_sidebar_width(width)
        threshold = layout.overlay_below(width, self._pages_min)
        if threshold != self._overlay_threshold:
            self._overlay_threshold = threshold
            self._no_room.set_condition(Adw.BreakpointCondition.parse(f"max-width: {threshold}sp"))

    def _measure_pages(self) -> bool:
        """The pages' real minimum width (header, context band, page, console), so the
        sidebar becomes an overlay exactly when they would not fit beside it. Only in
        the wide layout: the narrow one is smaller and only applies below 820."""
        if not self._narrow and self.get_mapped():
            minimum = self._toolbar.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
            if minimum > 0 and minimum != self._pages_min:
                self._pages_min = minimum
                self._apply_sidebar_width()
        if self.get_mapped():
            self._layout_report.report_wide_parts()
            # Heights once the new layout is in place (allocations follow on later frames).
            GLib.timeout_add(500, lambda: self.get_mapped() and self._layout_report.report_squeezed_parts() and False)
        return GLib.SOURCE_REMOVE

    def _install_actions(self) -> None:
        def add(name: str, callback, param: GLib.VariantType | None = None) -> Gio.SimpleAction:
            action = Gio.SimpleAction.new(name, param)
            action.connect("activate", callback)
            self.add_action(action)
            return action

        add("open", lambda *_: self._choose_folder())
        add("open-recent", lambda _a, p: self.open_repository(p.get_string()),
            GLib.VariantType.new("s"))
        add("refresh", lambda *_: self._refresh())
        self._fetch_action = add("fetch", lambda *_: self._fetch())
        self._fetch_all_action = add("fetch-all", lambda *_: self._fetch_all())
        self._pull_action = add("pull", lambda *_: self._run(self._pull))
        add("undo-commit", lambda *_: self._run(self._confirm_undo()))
        self._push_action = add("push", lambda *_: self._push_shortcut())
        add("console-search", lambda *_: self._console.focus_search())
        add("add-remote", lambda *_: self._on_add_remote_requested())
        add("edit-identity", lambda *_: self._edit_identity())
        add("remove-remote", lambda _a, p: self._confirm_remove_remote(p.get_string()),
            GLib.VariantType.new("s"))
        # One remote selection, changeable from every page (remote box, Push page).
        add("select-remote", lambda _a, p: self._select_remote(p.get_string()), GLib.VariantType.new("s"))
        # The default remote branch = the upstream (milestone 30; remote chip, Push page).
        add("make-default", lambda _a, p: self._make_default(p.get_string()), GLib.VariantType.new("s"))
        self._show_push_action = add(
            "show-push", lambda *_: self._stack.set_visible_child_name("push"))
        add("show-commit", lambda *_: self.repo and self._stack.set_visible_child_name("workspace"))
        add("new-branch", lambda *_: self._new_branch(None))
        add("new-branch-from", lambda _a, p: self._new_branch(p.get_string()), GLib.VariantType.new("s"))
        add("delete-branch", lambda _a, p: self._run(self._confirm_delete_branch(p.get_string())),
            GLib.VariantType.new("s"))
        add("toggle-console", lambda *_: self._console.set_property(
            "expanded", not self._console.expanded))
        add("toggle-sidebar", lambda *_: self._split.set_show_sidebar(not self._split.get_show_sidebar()))
        add("search-repos", lambda *_: self._search_repos())
        add("page", lambda _a, p: self._show_page(p.get_string()), GLib.VariantType.new("s"))
        add("shortcuts", lambda *_: self._show_shortcuts())
        add("focus-message", lambda *_: self.repo and (self._stack.set_visible_child_name("workspace"),
                                                       self._workspace_page.focus_message()))
        add("clear-history", lambda *_: self._confirm_clear_history())
        self._hooks_action = add("hooks", lambda *_: self._review_hooks())
        add("https", lambda *_: self._review_https())
        add("open-config", lambda *_: self._open_config())
        add("reload-config", lambda *_: self._reload_config())
        add("about", lambda *_: self._show_about())

    # =========================================================================
    # Pages and repository state
    # =========================================================================

    def _show_page(self, name: str) -> None:
        """Alt+1…6. Pages that need a repository stay where they are without one."""
        if name == "init" or self.repo is not None:
            self._stack.set_visible_child_name(name)

    def _tint_band(self) -> None:
        """The context band takes the visible page's background (owner, 2026-12-15)."""
        kind = {"workspace": BranchKind.CURRENT, "push": BranchKind.REMOTE}.get(
            self._stack.get_visible_child_name())
        branch_style.follow_page_tint(self._context_band, kind)

    def _on_page_changed(self) -> None:
        self._tint_band()
        self._update_bars()
        GLib.idle_add(self._measure_pages)
        # Initial focus per page (F18): keyboard users start where the work is.
        push = self._group_push_page if self._group is not None else self._push_page
        page = {"workspace": self._workspace_page, "push": push, "branches": self._branches_page,
                "pipelines": self._pipelines_page, "repository": self._repository_page,
                "init": self._init_page}.get(
                    self._stack.get_visible_child_name())
        if page is not None and self.repo is not None or page is self._init_page:
            GLib.idle_add(lambda: page.focus_default() and False)

    def _on_state_changed(self, _repo, state: RepoState | None) -> None:
        if self._group is not None:
            # The Workspace page and the context band follow through _on_group_state_changed.
            self._group.recombine()
        else:
            self._context_band.update(state)
            self._workspace_page.update(state)
        self._push_page.update(state)
        self._branches_page.update(state)
        self._repository_page.update(state)
        self._pipelines_page.update(state)
        self._init_page.set_open_branch(state.head.head if state and not state.head.detached else None)

        if state is not None:
            self._remember_snapshot(state)
            self._run(self._check_group_alignment(state), ActionKind.QUIET)
        GLib.idle_add(self._measure_pages)  # long names or new rows can widen a page
        ahead = state.compare_ahead if state else None
        behind = state.compare_behind if state else None
        if self._group is None:  # group mode: the group's totals (_update_group_sync)
            self._set_sync_badges(str(ahead) if ahead else "", ahead or 0,
                                  f"Push {summaries.plural(ahead, 'commit')}" if ahead else "Push",
                                  str(behind) if behind else "",
                                  f"Pull {summaries.plural(behind, 'commit')}" if behind else "Pull")
        pull_target = self._pull_target(state)
        pull_blocked = blocked_remote(state, pull_target.remote) if pull_target else None
        self._pull_action.set_enabled(pull_target is not None and pull_blocked is None)
        self._show_push_action.set_enabled(state is not None)
        self._push_action.set_enabled(state is not None)
        if pull_blocked:
            self._pull_button.set_tooltip_text(pull_blocked)
        elif state is not None and state.compare_ref:
            self._pull_button.set_tooltip_text(f"Pull from {state.compare_ref}: fetch, then fast-forward only")

        # Banner for states the app did not create (CLAUDE.md §4.10).
        message = None
        if state is not None:
            if state.operation is not Operation.NONE:
                message = _OPERATION_TEXT[state.operation]
            elif state.head.detached:
                # The commit warning lives here since the Workspace header went (2026-12-15).
                message = (f"Not on a branch (at {(state.head.oid or '')[:7]}): a commit will not be on "
                           "any branch. Switch to a branch to commit, push or pull.")
            busy = state.operation in (Operation.REBASE, Operation.CHERRY_PICK,
                                       Operation.REVERT, Operation.BISECT)
            self._branch_bar.set_sensitive(not busy)
        # Rebase / cherry-pick / revert: only Refresh stays (CLAUDE.md §4.10); pull and
        # push are already off through _pull_target and the push plan.
        blocked = state is not None and state.operation in (
            Operation.REBASE, Operation.CHERRY_PICK, Operation.REVERT)
        # Fetch contacts only the remote of the selected remote branch (CLAUDE.md §4.7).
        remote = fetch_remote(state)
        fetch_blocked = blocked_remote(state, remote)
        self._fetch_action.set_enabled(remote is not None and not blocked and fetch_blocked is None)
        # One remote with a blocked transport blocks Fetch all remotes (Repo.fetch_all).
        self._fetch_all_action.set_enabled(
            state is not None and bool(state.remotes) and not blocked
            and not any(blocked_remote(state, r.name) for r in state.remotes))
        self._hooks_action.set_enabled(state is not None)
        self._update_switches()
        if fetch_blocked:
            self._fetch_button.set_tooltip_text(f"Cannot fetch from {remote}. {fetch_blocked}")
        elif remote is not None:
            self._fetch_button.set_tooltip_text(f"Fetch from {remote}")
        elif state is not None and state.remotes:
            self._fetch_button.set_tooltip_text(
                "No remote branch selected: choose one in the branch bar, or use Fetch all remotes in the menu")
        else:
            self._fetch_button.set_tooltip_text("No remote to fetch from")
        self._banner.set_title(message or "")
        self._banner.set_revealed(message is not None)
        self._update_group_sync()  # group mode wins over the open project's buttons

        # One short line and one button (F14, M9); the details are in the dialog.
        untrusted = state is not None and not state.programs_trusted
        if not untrusted:
            title, button = "", None
        elif not state.programs.known:
            title, button = ("gitcc could not read this repository's configuration: hooks off, "
                             "network refused", "Retry")
        else:
            title, button = ("This repository's configuration runs programs: off until you review them",
                             "Review…")
        self._trust_banner.set_title(GLib.markup_escape_text(title))
        self._trust_banner.set_button_label(button)
        self._trust_banner.set_revealed(untrusted)

    def _update_switches(self) -> None:
        """https (every repository) and hooks / Git LFS (the open repository): on or off."""
        self._status.update_switches(self.repo)

    def _update_bars(self) -> None:
        on_init = self._stack.get_visible_child_name() == "init"
        visible = self.repo is not None and not on_init
        self._context_band.set_visible(visible)
        self._strip.set_visible(visible)
        self._banner.set_visible(visible)
        self._trust_banner.set_visible(visible)

    def _update_recent_menu(self) -> None:
        self._groups_ui.changed()  # the sidebar lists the recent repositories

    # =========================================================================
    # Console, window state
    # =========================================================================

    def _place_console(self) -> bool:
        height = self._paned.get_height()
        if height <= 0:
            return GLib.SOURCE_CONTINUE
        self._console_placed = False
        if self._console.expanded:
            self._paned.set_position(height - self.settings.get("console_height"))
        else:
            self._paned.set_position(height)
        self._console_placed = True
        return GLib.SOURCE_REMOVE

    def _on_console_expanded(self) -> None:
        GLib.idle_add(self._place_console)

    def _on_paned_moved(self, *_args) -> None:
        if self._console_placed and self._console.expanded:
            console_height = self._paned.get_height() - self._paned.get_position()
            if console_height > 80:
                self.settings.update(save=False, console_height=console_height)

    def _on_active_changed(self, *_args) -> None:
        if self.is_active():
            self._refresh()

    def _on_close_request(self, *_args) -> bool:
        width, height = self.get_default_size()
        self.settings.update(window_width=width, window_height=height)
        return False
