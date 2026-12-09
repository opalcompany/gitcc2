"""Main window: header bar, view switcher, branch bar, identity box, pages, console,
toasts. See CLAUDE.md §4.1–§4.3, §4.9, §4.10.

Layout (top to bottom, milestone 21):
    Adw.HeaderBar      repo menu · [Commit | Push | Branches | Init] · [fetch|pull|push] menu
    context band       BranchBar, then IdentityBox (identity and remote frames); hidden
                       on the Init page and when no repository is open
    Adw.Banner         operation in progress / detached HEAD; programs banner
    Gtk.Paned          pages (Adw.ViewStack) above, ConsolePanel below (its bar holds
                       Data folder · https · Hooks and LFS)
    Adw.ViewSwitcherBar  the pages, only in a narrow window (Adw.Breakpoint)
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

from gitcc import APP_NAME, config, datadir, diagnostics, shortcuts, snapshots, system
from gitcc.git import group_branches, repo_set, urls
from gitcc.git.repo_set import AlignAction
from gitcc.diagnostics import report_unexpected
from gitcc.git.branches import FULL_ID, delete_args
from gitcc.git.history import (
    CommandHistory,
    adopt_legacy,
    global_history_path,
    legacy_history_path,
    project_history_path,
)
from gitcc.git.discard import DiscardPlan, plan_discard
from gitcc.git.group_repo import (
    GroupDivergedError,
    GroupRepo,
    GroupSwitchError,
    GroupUndoneError,
    split_paths,
    trailer_id,
)
from gitcc.git.ignore import IgnoreWhat, append_everywhere, append_line, ignore_choices, ignore_line, write_problem
from gitcc.git.init_ops import (
    check_identity,
    check_remote_name,
    check_remote_url,
    normalize_remote_url,
    suggest_remote_name,
)
from gitcc.git.merge import Strategy, into_protected, merge_blocked
from gitcc.git.models import Category, CommandRecord, Operation, RepoState
from gitcc.git.push_plan import PushPlan, delete_remote_args, new_destinations
from gitcc.git.repo import NotARepositoryError, NotFastForwardError, PushChangedError, Repo
from gitcc.git.runner import GitError, GitRunner, display_command, redact
from gitcc.git.sensitive import is_folder_pathspec, plan_folder_staging, sensitive_paths
from gitcc.git.sync import blocked_remote, fetch_remote
from gitcc.groups import RepoGroups
from gitcc.settings import Settings
from gitcc.widgets import background, branch_style, dialogs, layout, summaries
from gitcc.widgets.action_gate import SETTLE_MAX_S, SHOW_AFTER_MS, WAIT_TEXT, ActionGate, ActionKind
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.branch_bar import BranchBar
from gitcc.widgets.branches_page import BranchesPage
from gitcc.widgets.busy_strip import BusyStrip
from gitcc.widgets.commit_page import CommitPage
from gitcc.widgets.console import ConsolePanel
from gitcc.widgets.group_bar import GroupBar
from gitcc.widgets.group_switch_dialog import ask_group_switch
from gitcc.widgets.group_push_page import GroupPushPage
from gitcc.widgets.identity_box import IdentityBox
from gitcc.widgets.ignore_dialog import (
    show_ignore_dialog,
    show_ignore_files_dialog,
    show_ignore_group_files_dialog,
)
from gitcc.widgets.init_page import InitPage
from gitcc.widgets.explorer_window import ExplorerWindow
from gitcc.widgets.files_page import FilesPage
from gitcc.widgets.link_dialog import LinkDialog
from gitcc.widgets.new_branch_dialog import NewBranchDialog
from gitcc.widgets.push_page import PushPage
from gitcc.widgets.repo_groups_ui import RepoGroupsController
from gitcc.widgets.repo_list import GroupDot


_OPERATION_TEXT = {
    Operation.MERGE: "Merge in progress. Resolve the conflicts in your editor, then commit or abort.",
    Operation.REBASE: "Rebase in progress. Continue or abort it in the terminal.",
    Operation.CHERRY_PICK: "Cherry-pick in progress. Resolve the conflicts, then continue or abort it "
                           "on the Branches page.",
    Operation.REVERT: "Revert in progress. Continue or abort it in the terminal.",
    Operation.BISECT: "Bisect in progress. Switching branches is disabled until it ends.",
}


class MainWindow(Adw.ApplicationWindow):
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
        self._project_mode: set[str] = set()  # linked groups switched to "Project"
        self._syncing_switch = False
        self._last_group_commit: tuple[str, list[str]] | None = None  # (id, projects committed)
        self._pending_group_commit: tuple[str, str] | None = None  # (message, id) after a partial commit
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
        # -- pages --------------------------------------------------------------
        self._stack = Adw.ViewStack(vexpand=True)
        self._commit_page = CommitPage()
        self._push_page = PushPage()
        # Group mode (M17): the group's Push page takes the Push page's place.
        self._group_push_page = GroupPushPage()
        self._group_push_page.connect("push-requested", self._on_group_push_requested)
        self._group_push_page.connect("show-in-files-requested", lambda _p, path: self._show_in_files(path))
        self._push_holder = Gtk.Stack()
        self._push_holder.add_named(self._push_page, "project")
        self._push_holder.add_named(self._group_push_page, "group")
        # Told apart at a glance (owner, 2026-12-08): Commit = your local work, Push =
        # toward the remote (group mode too: the holder carries the tint).
        branch_style.set_page_tint(self._commit_page, BranchKind.CURRENT)
        branch_style.set_page_tint(self._push_holder, BranchKind.REMOTE)
        self._branches_page = BranchesPage()
        self._init_page = InitPage()
        self._commit_page.connect("stage-requested", lambda _p, paths: self._on_stage_requested(paths))
        self._commit_page.connect("unstage-requested", lambda _p, paths: self._run_on_target("unstage", paths))
        self._commit_page.connect(
            "commit-requested", lambda _p, message, amend: self._run(lambda: self._commit(message, amend))
        )
        self._push_page.connect("push-requested", self._on_push_requested)
        self._push_page.connect("undo-requested", lambda *_: self._run(self._confirm_undo()))
        self._push_page.connect("show-in-files-requested", lambda _p, path: self._show_in_files(path))
        self._commit_page.connect("ignore-requested", self._on_ignore_requested)
        self._commit_page.connect("stage-ignored-requested", self._on_stage_ignored_requested)
        self._commit_page.connect("discard-requested", self._on_discard_requested)
        self._commit_page.connect("show-in-files-requested", lambda _p, path: self._show_in_files(path))
        self._commit_page.connect("toast", lambda _p, message: self.toast(message))
        self._branches_page.connect("merge-requested", self._on_merge_requested)
        self._branches_page.connect("switch-requested", lambda _p, name: self._run(lambda: self._switch(name)))
        self._branches_page.connect("overwrite-requested", self._on_overwrite_requested)
        self._branches_page.connect("group-switch-requested", self._on_group_switch_requested)
        self._branches_page.connect("explore-requested", self._on_explore_requested)
        self._branches_page.connect("group-explore-requested", self._on_group_explore_requested)
        self._branches_page.connect("group-merge-requested", self._on_group_merge_requested)
        self._branches_page.connect("group-overwrite-requested", self._on_group_overwrite_requested)
        self._branches_page.connect("abort-requested", lambda _p, operation: self._confirm_abort(operation))
        self._branches_page.connect("continue-requested", lambda *_: self._run(self._continue_cherry_pick))
        self._branches_page.connect("refresh-requested", lambda *_: self.activate_action("win.refresh"))
        self._page_commit = self._stack.add_titled_with_icon(
            self._commit_page, "commit", "Commit", "document-edit-symbolic"
        )
        self._page_push = self._stack.add_titled_with_icon(
            self._push_holder, "push", "Push", "go-up-symbolic"
        )
        self._page_branches = self._stack.add_titled_with_icon(
            self._branches_page, "branches", "Branches", "gitcc-branch-symbolic"
        )
        # Files (M26): every file of the current branch, its versions and history.
        self._files_page = FilesPage()
        self._files_page.connect("toast", lambda _p, message: self.toast(message))
        self._files_page.connect("use-version-requested", self._on_use_version_requested)
        self._page_files = self._stack.add_titled_with_icon(
            self._files_page, "files", "Files", "folder-documents-symbolic"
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

        # -- header bar ---------------------------------------------------------
        # Only the repository, the pages and the sync actions (milestone 21); gitcc's
        # own status (data folder, https, hooks and LFS) is in the console bar.
        header = Adw.HeaderBar()
        self._switcher = Adw.ViewSwitcher(stack=self._stack, policy=Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(self._switcher)
        # Narrow window: the pages move to a bar at the bottom (see _add_breakpoint).
        self._switcher_bar = Adw.ViewSwitcherBar(stack=self._stack)

        # gitcc's own files (config.toml, settings.json, history without a repository):
        # where they are is always in sight, and can be changed (datadir.py, §4.12).
        self._narrow = False
        self._data_button, data_box = self._status_switch("Data folder", None)
        self._data_caption = data_box.get_first_child()
        branch_style.accessible_label(self._data_button, "Data folder")
        self._data_button.connect("clicked", lambda *_: self._show_data_folder())
        self._data_icon = Gtk.Image(icon_name="drive-harddisk-symbolic")
        data_box.prepend(self._data_icon)
        self._data_label = Gtk.Label(ellipsize=Pango.EllipsizeMode.START, max_width_chars=26,
                                     css_classes=["monospace", "caption"])
        data_box.append(self._data_label)
        # What is off by default and can be turned on (CLAUDE.md §3): always in sight.
        self._https_button, https_box = self._status_switch("https", "win.https")
        self._https_state = Gtk.Label(css_classes=["caption-heading"])
        self._https_warn = Gtk.Image(icon_name="dialog-warning-symbolic", visible=False,
                                     css_classes=["warning"])
        https_box.prepend(self._https_warn)
        https_box.append(self._https_state)
        self._hooks_button, hooks_box = self._status_switch("Hooks and LFS", "win.hooks")
        self._hooks_state = Gtk.Label(css_classes=["caption-heading"])
        self._hooks_warn = Gtk.Image(icon_name="dialog-warning-symbolic", visible=False,
                                     css_classes=["warning"])
        hooks_box.prepend(self._hooks_warn)
        hooks_box.append(self._hooks_state)
        self._update_data_button()
        self._update_switches()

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
        # Group | Project (C): only when the open repository is in a linked group.
        self._mode_switch = Gtk.Box(css_classes=["linked"], valign=Gtk.Align.CENTER, visible=False)
        self._group_toggle = Gtk.ToggleButton(
            label="Group", tooltip_text="Work on every project of the linked group at once: commit, push, "
                                        "branches, fetch, pull")
        self._project_toggle = Gtk.ToggleButton(
            label="Project", group=self._group_toggle, tooltip_text="Work on this project alone")
        self._group_toggle.connect("toggled", lambda *_: self._on_mode_toggled())
        self._mode_switch.append(self._group_toggle)
        self._mode_switch.append(self._project_toggle)
        header.pack_start(self._mode_switch)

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
        self._branch_bar = BranchBar()
        self._branch_bar.connect("switch-requested", lambda _b, name: self._run(lambda: self._switch(name)))
        self._branch_bar.connect("compare-changed", self._on_compare_changed)
        self._branch_bar.connect(
            "set-upstream-requested", lambda _b, ref: self._run(lambda: self.repo.set_upstream(ref))
        )
        self._branch_bar.connect("fetch-requested", lambda *_: self.activate_action("win.fetch"))
        self._branch_bar.connect("add-remote-requested", self._on_add_remote_requested)
        self._identity_box = IdentityBox()
        self._banner = Adw.Banner()
        # Programs named by the repository's own configuration, off until reviewed
        # (git/trust.py, CLAUDE.md §3).
        self._trust_banner = Adw.Banner(button_label="Review…")
        self._trust_banner.connect("button-clicked", lambda *_: self._on_trust_banner())

        # -- content: pages above, console below ------------------------------------
        self._console = ConsolePanel()
        self._console.attach(self.runner)
        for button in (self._data_button, self._https_button, self._hooks_button):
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
        self._wide_reported: int | None = None  # _report_wide_parts, once per width
        self._squeezed_reported: tuple = ()  # _report_squeezed_parts, once per set of paths
        self._squeezed_pending: tuple = ()  # seen once, reported if still there at the next check
        self._overlay_threshold = 0
        toolbar.add_top_bar(header)
        # The current branch's color under the header bar (milestone 22, M1); it
        # also shows that an action runs (owner, 2026-12-09).
        self._strip = BusyStrip()
        toolbar.add_top_bar(self._strip)
        # Branch bar and identity box: one context band with its own shade, edge to
        # edge, two rows (branch_style.BARS_CSS, milestone 21).
        self._context_band = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER,
                                     css_classes=[branch_style.CONTEXT_BAND])
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER,
                        margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                        margin_top=layout.INNER, margin_bottom=layout.GAP)
        inner.append(self._branch_bar)
        # Group mode (M15): the group's branch, its remote and counts per project.
        self._group_bar = GroupBar()
        self._group_bar.set_visible(False)
        self._group_bar.connect("projects-changed", lambda _bar, shown: self._on_projects_shown(shown))
        self._group_bar.connect("switch-requested", self._on_group_switch_requested)
        inner.append(self._group_bar)
        inner.append(self._identity_box)
        self._context_band.append(inner)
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
        self.set_content(self._toasts)
        self._add_breakpoint()
        self._update_repo_title()
        self._update_recent_menu()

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
            self._identity_box.set_orientation(
                Gtk.Orientation.VERTICAL if on else Gtk.Orientation.HORIZONTAL)
            # Milestone 22, M3–M8: every part has its narrow layout.
            self._narrow = on
            for part in (self._branch_bar, self._commit_page, self._push_page, self._group_push_page,
                         self._branches_page, self._files_page, self._console):
                part.set_narrow(on)
            self._update_data_button()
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
            self._report_wide_parts()
            # Heights once the new layout is in place (allocations follow on later frames).
            GLib.timeout_add(500, lambda: self.get_mapped() and self._report_squeezed_parts() and False)
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _part_name(widget: Gtk.Widget) -> str:
        """A widget for the layout reports: its type and gitcc's CSS classes, never
        its text (diagnostics, CLAUDE.md §3)."""
        classes = [c for c in widget.get_css_classes() if c.startswith(("gitcc", "branch"))]
        return ".".join([type(widget).__name__, *classes])

    def _report_squeezed_parts(self, recheck: bool = False) -> None:
        """A layout bug on stderr (owner, 2026-12-08: in a large group something
        covered the Commit page's files): the paths to the innermost shown parts
        that got less height than they need for their width (GTK then draws them
        over what lies below), once per set of paths. A ScrolledWindow's content
        is never squeezed, so a scrolling part ends a path. (The first version
        compared get_height(), which leaves out border and padding, with
        measure(), which counts them: every padded part looked squeezed.)"""
        paths: list[list[str]] = []

        def walk(widget: Gtk.Widget, path: list[str]) -> bool:
            """True when a squeezed part lies inside `widget`; the innermost ones
            are added to `paths` (the whole chain, sizes on the squeezed parts)."""
            inside = False
            child = widget.get_first_child()
            while child is not None:
                # Like for like: measure() includes margins, border and padding;
                # get_height() has none of them. The border box (compute_bounds)
                # against the need without margins.
                # Private parts of GTK / libadwaita show their GType name ("AdwGizmo"):
                # not ours to fix (the view switcher's dot is 2 px short by design).
                private = type(child).__name__.startswith(("Adw", "Gtk"))
                ok, bounds = (child.compute_bounds(child) if child.get_mapped() and not private
                              else (False, None))
                if ok and bounds.get_width() > 0:
                    height = round(bounds.get_height())
                    for_size = round(bounds.get_width()) + child.get_margin_start() + child.get_margin_end()
                    need = (child.measure(Gtk.Orientation.VERTICAL, for_size)[0]
                            - child.get_margin_top() - child.get_margin_bottom())
                    name = self._part_name(child)
                    if need > height + 1:
                        name += f" (needs {need} px, has {height})"
                    chain = [*path, name]
                    below = not isinstance(child, Gtk.ScrolledWindow) and walk(child, chain)
                    if need > height + 1 and not below and len(paths) < 8:
                        paths.append(chain)
                    inside = inside or below or need > height + 1
                child = child.get_next_sibling()
            return inside

        walk(self._toasts, [self._part_name(self._toasts)])
        key = tuple(map(tuple, paths))
        if not paths or key == self._squeezed_reported:
            return
        # Only what is still squeezed 0.7 s later: a part caught in the middle of an
        # update (a dry run line changing its text) is not a layout bug.
        if key != self._squeezed_pending:
            self._squeezed_pending = key
            if not recheck:  # one check again, never a chain of them
                GLib.timeout_add(700, lambda: self.get_mapped() and self._report_squeezed_parts(True) and False)
            return
        self._squeezed_reported = key
        diagnostics.report_squeezed_parts(paths)

    def _report_wide_parts(self) -> None:
        """A layout bug on stderr (owner, 2026-12-08: a group of 20 projects made the
        window wider than the screen): the paths to the innermost parts whose minimum
        width is above layout.TOO_WIDE, once per width. Types and CSS classes only."""
        def width(widget: Gtk.Widget) -> int:
            return widget.measure(Gtk.Orientation.HORIZONTAL, -1)[0]

        total = width(self._toasts)
        if total <= layout.TOO_WIDE or total == self._wide_reported:
            return
        self._wide_reported = total
        name = self._part_name
        paths: list[list[str]] = []

        def walk(widget: Gtk.Widget, path: list[str]) -> None:
            wide = []
            child = widget.get_first_child()
            while child is not None:
                if child.get_visible() and width(child) > layout.TOO_WIDE:
                    wide.append(child)
                child = child.get_next_sibling()
            if not wide:
                paths.append(path)
            for child in wide[:3]:
                walk(child, [*path, f"{name(child)} ({width(child)} px)"])

        walk(self._toasts, [name(self._toasts)])
        diagnostics.report_wide_parts(total, paths[:8])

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
        self._show_push_action = add(
            "show-push", lambda *_: self._stack.set_visible_child_name("push"))
        add("show-commit", lambda *_: self.repo and self._stack.set_visible_child_name("commit"))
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
        add("focus-message", lambda *_: self.repo and (self._stack.set_visible_child_name("commit"),
                                                       self._commit_page.focus_message()))
        add("clear-history", lambda *_: self._confirm_clear_history())
        self._hooks_action = add("hooks", lambda *_: self._review_hooks())
        add("https", lambda *_: self._review_https())
        add("open-config", lambda *_: self._open_config())
        add("reload-config", lambda *_: self._reload_config())
        add("about", lambda *_: self._show_about())

    # =========================================================================
    # Repository lifecycle
    # =========================================================================

    def open_repository(self, path: str | Path) -> None:
        self._close_sidebar_overlay()
        self._run(self._open_repository(Path(path)))

    def _show_page(self, name: str) -> None:
        """Alt+1…5. Pages that need a repository stay where they are without one."""
        if name == "init" or self.repo is not None:
            self._stack.set_visible_child_name(name)

    def _on_page_changed(self) -> None:
        self._update_bars()
        GLib.idle_add(self._measure_pages)
        # Initial focus per page (F18): keyboard users start where the work is.
        push = self._group_push_page if self._group is not None else self._push_page
        page = {"commit": self._commit_page, "push": push, "branches": self._branches_page,
                "files": self._files_page, "init": self._init_page}.get(
                    self._stack.get_visible_child_name())
        if page is not None and self.repo is not None or page is self._init_page:
            GLib.idle_add(lambda: page.focus_default() and False)

    def _show_shortcuts(self) -> None:
        """Gtk.ShortcutsWindow (GTK 4.14; Adw.ShortcutsDialog needs libadwaita 1.8),
        built from shortcuts.SHORTCUTS, the same list main.py registers."""
        window = Gtk.ShortcutsWindow(transient_for=self, modal=True)
        section = Gtk.ShortcutsSection(section_name="main", visible=True)
        for title, items in shortcuts.groups():
            group = Gtk.ShortcutsGroup(title=title, visible=True)
            for item in items:
                group.add_shortcut(Gtk.ShortcutsShortcut(title=item.title, accelerator=" ".join(item.accels),
                                                         visible=True))
            section.add_group(group)
        window.add_section(section)
        window.present()

    def _search_repos(self) -> None:
        """Ctrl+K: show the sidebar and its search field (M2)."""
        self._split.set_show_sidebar(True)
        self._sidebar_list.toggle_search(True)

    def _apply_saved_trust(self, repo: Repo) -> None:
        """What the user trusted for this repository (its programs) and turned on (its
        hooks and LFS), from settings.json (CLAUDE.md §3). Every way of opening a
        repository goes through here; without it nothing is trusted."""
        repo.trusted_fingerprint = self.settings.trusted_fingerprint(repo.root)
        repo.enabled_hooks = self.settings.enabled_hooks(repo.root)

    async def _open_repository(self, path: Path, extra_records: list[CommandRecord] | None = None) -> bool:
        """Open `path`; `extra_records` (the commands that created it) are added to
        its history first."""
        try:
            repo = await Repo.open(self.runner, path)
        except NotARepositoryError as exc:
            # The next step, one click away (audit, usability).
            self.toast(str(exc), "Make it a repository…",
                       on_click=lambda: (self._init_page.prefill_new(str(path)),
                                         self._stack.set_visible_child_name("init")))
            return False
        if repo.worktree_elsewhere is not None and not await self._confirm_worktree_elsewhere(repo):
            return False
        if self.repo is not None:
            self.repo.disconnect_by_func(self._on_state_changed)
            self.repo.disconnect_by_func(self._on_refresh_failed)
            self.repo.disconnect_by_func(self._on_notice)
        self._drop_group()  # rebuilt for the new repository (_sync_group_mode)
        self.repo = repo
        self._apply_saved_trust(repo)
        repo.connect("state-changed", self._on_state_changed)
        repo.connect("refresh-failed", self._on_refresh_failed)
        repo.connect("notice", self._on_notice)

        self._history = CommandHistory(project_history_path(repo.git_common_dir))
        try:  # an older version's history inside .git: copied once (audit M3)
            adopt_legacy(self._history, legacy_history_path(repo.git_common_dir))
        except OSError:
            pass
        self._append_history(self._history, extra_records or [])
        self._console.set_project(repo.name, str(repo.root))
        self._console.load_history(self._history.load())
        self._commit_page.set_repo(repo)
        self._files_page.set_repo(repo)
        self._push_page.set_repo(repo)
        self._branches_page.set_repo(repo)
        self._init_page.set_context(self.runner, repo.root)
        self.settings.add_recent(repo.root)
        self._groups.remember(repo.root)
        self._update_recent_menu()
        self._show_repository(repo)
        await repo.refresh()
        self._stack.set_visible_child_name("commit")
        return True

    async def _confirm_worktree_elsewhere(self, repo: Repo) -> bool:
        """The repository's configuration (core.worktree) points its work tree to
        another folder than the one opened: its files there would be listed, staged
        and pushed. Ask first (CLAUDE.md §4.10)."""
        return await dialogs.ask(
            self, "Files from another folder",
            (f"You opened {repo.worktree_elsewhere}, but this repository's configuration "
             f"(core.worktree) makes Git work on the files of {repo.root}. Everything "
             "shown, staged, committed and pushed would come from there.\n\n"
             "Open it only if you set this up yourself."),
            ("open", "Open anyway"))

    @staticmethod
    def _append_history(history: CommandHistory, records: list[CommandRecord]) -> None:
        for record in records:
            try:
                history.append(record)
            except OSError as exc:
                print(f"gitcc: cannot write history: {exc}")

    async def _open_created(self, path: Path, records: list[CommandRecord]) -> None:
        """A clone or new working repository: open it, with its creation commands
        copied into its history (CLAUDE.md §4.9)."""
        if await self._open_repository(path, records):
            self.toast(f"{path.name} is ready")

    async def _new_repository_created(self, local: str, target: str, bare: bool, remote: str,
                                      initialized: bool, records: list[CommandRecord]) -> None:
        """"New repository" ran (mockup M7b). Its commands also go to the history of
        a new folder that accepts pushes. The local repository is opened with them in
        its history; when it existed already and got a remote, its Push page shows
        what goes there. Without a local folder, the new push target is not opened."""
        if target and not bare:
            await self._copy_to_history(Path(target), records)
        if not local:
            self.toast(f"{'Bare repository' if bare else 'Repository'} created: {Path(target).name}")
            return
        path = Path(local)
        if self.repo is not None and self.repo.root == path:
            # Already open: the commands run in it are in its history already.
            records = [r for r in records if not Path(r.cwd).is_relative_to(path)]
        if not await self._open_repository(path, records):
            return
        if remote and not initialized:
            self.repo.select_remote(remote)  # the new remote, on every page
            self._stack.set_visible_child_name("push")
            self.toast(f"{path.name}: remote {remote} added")
        else:
            # The next step, said (audit, usability): its files are not committed yet.
            self.toast(f"{path.name} is ready: commit your files" + (f", then push to {remote}." if remote else "."))

    async def _copy_to_history(self, path: Path, records: list[CommandRecord]) -> None:
        try:
            target = await Repo.open(self.runner, path)
        except NotARepositoryError:
            return
        if self.repo is not None and self.repo.root == target.root:
            # Commands run inside the open repository are already in its history.
            records = [r for r in records if not Path(r.cwd).is_relative_to(target.root)]
        self._append_history(CommandHistory(project_history_path(target.git_common_dir)), records)

    def _show_repository(self, repo: Repo | None) -> None:
        has_repo = repo is not None
        for page in (self._page_commit, self._page_push, self._page_branches, self._page_files):
            page.set_visible(has_repo)
        self._fetch_button.set_sensitive(has_repo)
        self._update_repo_indicator()
        self._update_repo_title_text()
        if not has_repo:
            self._console.set_project(None)
            self._stack.set_visible_child_name("init")
            self._on_state_changed(None, None)
        self._update_bars()

    def _on_state_changed(self, _repo, state: RepoState | None) -> None:
        self._branch_bar.update(state)
        if self._group is not None:
            # The Commit page and the context band follow through _on_group_state_changed.
            self._group.recombine()
        else:
            self._identity_box.update(state)
            self._commit_page.update(state)
            self._files_page.update(state)
        self._push_page.update(state)
        self._branches_page.update(state)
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
                message = f"Not on a branch (at {(state.head.oid or '')[:7]}). Switch to a branch to push or pull."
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

    def _on_trust_banner(self) -> None:
        """Review… when the programs are known; Retry when the configuration could not
        be read (a refresh reads it again, and stays fail-closed if it still fails)."""
        if self.repo is None:
            return
        if self.repo.programs.known:
            self._review_programs()
        else:
            self.repo.request_refresh()

    def _review_programs(self) -> None:
        """Show exactly what the repository's own configuration would run; trusting
        stores a fingerprint of exactly these settings (git/trust.py)."""
        repo = self.repo
        if repo is None or repo.programs_trusted or not repo.programs.known:
            return
        programs = repo.programs
        why = ("If someone else prepared this folder, these programs could read your files "
               "and send them anywhere: Git runs them by itself, on every status, commit, "
               "fetch or push. Trust them only if you set them up yourself (for example Git "
               "LFS). If they change, gitcc asks again.")
        if programs.network_blockers:
            why += ("\n\n“blocks network”: certificate authorities and proxies for https and "
                    "remote helpers have no harmless replacement, so fetch, pull and push are "
                    "refused while they are not trusted.")
        if programs.unknown:
            why += ("\n\n“unknown”: gitcc does not know these settings; it cannot turn them off, "
                    "only refuse fetch, pull and push until you trust them.")
        why += "\n\nHooks and LFS are a separate choice: “Hooks and LFS” in the console bar."
        in_tree = None
        if programs.worktree_sources:
            in_tree = dialogs.stack(
                dialogs.note("Some of these are files of the work tree, which every branch, pull or "
                             "merge can change; Git uses the new version in that same command, "
                             "before gitcc can ask again:", warning=True),
                dialogs.item_list(list(programs.worktree_sources)))
        def trust() -> None:
            if self.repo is repo:
                self.settings.set_trusted(repo.root, programs.fingerprint)
                repo.trusted_fingerprint = programs.fingerprint
                repo.request_refresh()

        dialogs.confirm(
            self, "Programs of this repository",
            ("The configuration inside this repository names programs Git would run by "
             "itself. gitcc keeps them off until you trust them."),
            ("trust", "Trust and run them"), trust,
            dialogs.item_list(programs.describe()), in_tree, dialogs.explanation(why),
            cancel_label="Keep them off")

    def _review_hooks(self) -> None:
        """Hooks are off in every repository unless turned on here, for exactly the
        hooks (and Git LFS servers) listed (git/trust.py, CLAUDE.md §3 "Hooks")."""
        repo = self.repo
        if repo is None:
            return
        programs = repo.programs
        if not repo.programs_trusted:
            self.toast("Review the programs of this repository first (banner above): "
                       "while they are off, hooks stay off too.")
            return
        found = programs.describe_hooks()
        listing = (dialogs.item_list(found) if found else
                   dialogs.note("This repository has no hooks of its own (your global hooks would run)."))
        in_tree = None
        if programs.worktree_sources:
            in_tree = dialogs.note(
                "The hooks or files they read are in the work tree. Every pull, merge or branch "
                "switch can change them, and Git runs the new version in that same command, "
                "before gitcc notices: turning hooks on here means trusting everyone who can "
                "push to this repository.", warning=True)
        def switch(response: str) -> None:
            if self.repo is not repo:
                return
            fingerprint = programs.hooks_fingerprint if response == "on" else None
            self.settings.set_enabled_hooks(repo.root, fingerprint)
            repo.enabled_hooks = fingerprint
            self._update_switches()
            repo.request_refresh()
            self.toast("Hooks and LFS are on in this repository" if fingerprint
                       else "Hooks and LFS are off in this repository")

        if repo.hooks_enabled:
            dialogs.confirm(
                self, "Hooks and LFS are on",
                ("Git runs these hooks on commit, push, pull and branch switches, and Git "
                 "LFS downloads and uploads its files. If they change, gitcc turns them "
                 "off and tells you."),
                ("off", "Turn them off"), lambda: switch("off"), listing, in_tree,
                appearance=Adw.ResponseAppearance.SUGGESTED, cancel_label="Keep them on")
        else:
            dialogs.confirm(
                self, "Hooks and LFS are off",
                ("gitcc runs no Git hook and no Git LFS transfer unless you turn them on "
                 "for this repository. Turn them on only for hooks and servers you know."),
                ("on", "Turn them on"), lambda: switch("on"), listing, in_tree, dialogs.explanation(
                    "Commits, pushes and pulls run without hooks, also without your global hooks. Git "
                    "LFS stays off the network: no upload, and checkouts get its small pointer files "
                    "instead of the content. A hook is a program: it can read your files and send "
                    "them anywhere; Git LFS sends file contents to its own server. If they change, "
                    "gitcc turns them off again and tells you."),
                cancel_label="Keep them off")

    def _review_https(self) -> None:
        """https is off unless turned on here, for every repository (git/urls.py,
        CLAUDE.md §3 protocol whitelist)."""
        def switch(on: bool) -> None:
            self.settings.set("allow_https", on)
            urls.set_https_allowed(on)
            self._update_switches()
            if self.repo:
                self.repo.request_refresh()  # Fetch / Pull / Push buttons follow
            self.toast("https is allowed" if on else "https is off: SSH and local folders only")

        if urls.https_allowed():
            dialogs.confirm(
                self, "https is on",
                ("Remotes with https:// URLs can be fetched, pulled, pushed and cloned. "
                 "Turning it off leaves SSH and local folders only."),
                ("off", "Turn https off"), lambda: switch(False),
                appearance=Adw.ResponseAppearance.SUGGESTED, cancel_label="Keep it on")
        else:
            dialogs.confirm(
                self, "https is off",
                ("gitcc connects with SSH keys and to local folders only. https brings "
                 "certificate authorities, proxies, redirects and passwords or tokens "
                 "into play, which SSH keys do not need: GitHub, GitLab and Bitbucket all "
                 "offer SSH URLs (git@github.com:owner/repo.git).\n\n"
                 "Turn https on only if a remote has no SSH access. It applies to every "
                 "repository; the checks on certificates and proxies set by a "
                 "repository's own configuration stay."),
                ("on", "Allow https"), lambda: switch(True), cancel_label="Keep it off")

    # -- header switches and gitcc's data folder (CLAUDE.md §4.1, §4.12) ----------------

    @staticmethod
    def _status_switch(caption: str, action: str | None) -> tuple[Gtk.Button, Gtk.Box]:
        """A flat button "caption value" for the console bar: the value is appended by
        the caller."""
        button = Gtk.Button(css_classes=["flat"], valign=Gtk.Align.CENTER, action_name=action)
        box = Gtk.Box(spacing=6)
        box.append(Gtk.Label(label=caption, css_classes=["caption", "dim-label"]))
        button.set_child(box)
        return button, box

    @staticmethod
    def _show_on(state: Gtk.Label, icon: Gtk.Image, on: bool) -> None:
        """Something turned on that is off by default: warning color and icon
        (milestone 21)."""
        state.set_label("on" if on else "off")
        icon.set_visible(on)
        if on:
            state.add_css_class("warning")
        else:
            state.remove_css_class("warning")

    def _update_switches(self) -> None:
        """https (every repository) and hooks / Git LFS (the open repository): on or off."""
        # Narrow window (M8): the words "on"/"off" go; what is on keeps its warning icon.
        self._https_state.set_visible(not self._narrow)
        self._hooks_state.set_visible(not self._narrow)
        https = urls.https_allowed()
        self._show_on(self._https_state, self._https_warn, https)
        self._https_button.set_tooltip_text(
            "https is allowed for every repository. Click to turn it off." if https else
            "Only SSH and local folders are used. Click to allow https.")
        repo = self.repo
        if repo is None:
            self._hooks_state.set_label("–")
            self._hooks_state.remove_css_class("warning")
            self._hooks_warn.set_visible(False)
            self._hooks_button.set_tooltip_text("Hooks and LFS: open a repository first.")
            return
        on = repo.hooks_enabled
        self._show_on(self._hooks_state, self._hooks_warn, on)
        self._hooks_button.set_tooltip_text(
            f"Hooks and LFS run in {repo.name}. Click to review or turn them off." if on else
            f"No hook and no Git LFS transfer runs in {repo.name}. Click to review or turn them on.")

    def _update_data_button(self, pending: Path | None = None) -> None:
        current = datadir.folder()
        problem = self.settings.save_error
        # Narrow window (M8): the icon only, the path in the tooltip.
        self._data_caption.set_visible(not self._narrow)
        self._data_label.set_visible(not self._narrow)
        self._data_icon.set_from_icon_name("dialog-warning-symbolic" if problem else "drive-harddisk-symbolic")
        if pending is not None and pending != current:
            self._data_label.set_label(f"{datadir.shown(pending)} (next start)")
        else:
            self._data_label.set_label(datadir.shown(current))
        tooltip = (f"gitcc's data folder: {current}\n"
                   "config.toml, settings.json and the history of commands run without a "
                   "repository. Click to open or change it.")
        if problem:
            tooltip += f"\n\nIt cannot be written: {problem}"
        self._data_button.set_tooltip_text(tooltip)

    def _show_data_folder(self) -> None:
        current = datadir.folder()
        default = datadir.default_folder()
        files = [name for name in datadir.FILES if (current / name).exists()]
        body = (f"{current}\n\n"
                "gitcc keeps its own files here: config.toml (your preferences), settings.json "
                "(window, recent repositories, trusted settings, hooks), and the history of "
                "the commands run with no repository open. Each repository's own history stays "
                "in its .git folder.\n\n"
                f"Files now: {', '.join(files) if files else 'none yet'}.")
        if current != default:
            body += f"\n\nDefault folder: {default}"
        if self.settings.save_error:
            body += f"\n\nThis folder cannot be written: {self.settings.save_error}"
        actions = [("open", "Open folder", Adw.ResponseAppearance.DEFAULT)]
        if os.environ.get(datadir.ENV):
            body += f"\n\nSet by {datadir.ENV} in the environment: change it there."
        else:
            if current != default:
                actions.append(("default", "Use default", Adw.ResponseAppearance.DEFAULT))
            actions.append(("change", "Change…", Adw.ResponseAppearance.SUGGESTED))

        def chosen(response: str) -> None:
            if response == "open":
                system.open_path(self, current, self.toast)
            elif response == "default":
                self._move_data_folder(None)
            else:
                self._choose_data_folder()

        dialogs.choose(self, "Data folder", body, actions, chosen, cancel_label="Close")

    def _choose_data_folder(self) -> None:
        dialogs.choose_folder(self, "Choose gitcc's data folder", datadir.folder().parent, self._move_data_folder)

    def _move_data_folder(self, target: Path | None) -> None:
        """Use `target` (None: the default) from the next start; the files are copied
        there when it has none of its own. Nothing is deleted."""
        self.settings.save()  # the copy gets everything up to now
        try:
            copied = datadir.choose(target)
        except OSError as exc:
            self.toast(f"Cannot use that folder: {exc.strerror or exc}")
            return
        new = target.expanduser().absolute() if target else datadir.default_folder()
        self._update_data_button(pending=new)
        body = (f"From the next start, gitcc keeps its files in\n{new}\n\n"
                + (f"Copied there: {', '.join(copied)}. " if copied else "")
                + f"The files in {datadir.folder()} stay where they are: delete them yourself "
                  "if you no longer need them.")
        dialogs.confirm(self, "Data folder changed", body, ("quit", "Quit gitcc now"), self.close,
                        appearance=Adw.ResponseAppearance.DEFAULT, cancel_label="Later")

    def _on_refresh_failed(self, _repo, message: str) -> None:
        if self.repo and not self.repo.root.exists():
            self._confirm_forget(self.repo.root)
            self._close_repository()
        elif self.repo and self.repo.worktree_moved is not None:
            # The work tree is now another folder (CLAUDE.md §4.10): every command
            # is refused; close the repository and say why.
            self._close_repository()
            dialogs.inform(self, "Files from another folder", message)
        else:
            self._toast_error("Refresh failed", None, message or "No message from Git.")

    def _close_repository(self) -> None:
        self._drop_group()
        self.repo = None
        self._commit_page.set_repo(None)
        self._push_page.set_repo(None)
        self._branches_page.set_repo(None)
        self._files_page.set_repo(None)
        self._init_page.set_context(self.runner, None)
        self._history = self._global_history
        self._console.load_history(self._history.load())
        self._show_repository(None)

    def _confirm_forget(self, root: Path) -> None:
        """The open repository's folder was deleted or moved (CLAUDE.md §4.10)."""
        def chosen(response: str) -> None:
            if response == "remove":
                self._groups.forget(root)  # also out of its group; the folder is gone anyway
                self._update_recent_menu()
            else:
                self._choose_folder()

        dialogs.choose(
            self, "Repository not found",
            (f"{root} no longer exists: it was deleted or moved. "
             "Open another repository, or remove this one from the list."),
            [("remove", "Remove from list", Adw.ResponseAppearance.DEFAULT),
             ("open", "Open another…", Adw.ResponseAppearance.SUGGESTED)],
            chosen, default="open", cancel_label="Keep in list")

    def _on_notice(self, _repo, message: str) -> None:
        self.toast(message)

    def _update_bars(self) -> None:
        on_init = self._stack.get_visible_child_name() == "init"
        visible = self.repo is not None and not on_init
        self._context_band.set_visible(visible)
        self._strip.set_visible(visible)
        self._banner.set_visible(visible)
        self._trust_banner.set_visible(visible)

    def _update_recent_menu(self) -> None:
        self._groups_ui.changed()  # the sidebar lists the recent repositories

    def _update_repo_indicator(self) -> None:
        """Group dot next to the repository name in the header bar, and the group's
        color on each page's statement panel (the same as its sidebar section)."""
        repo = self.repo
        group = self._groups.group_of(repo.root) if repo else None
        color = config.current().group_color(group.color) if group else None
        self._repo_dot.set_color(color)
        self._repo_dot.set_tooltip_text(f"Group: {group.name}" if group else None)
        palette_name = self._palette_name(group.color) if group else None
        for page in (self._commit_page, self._push_page, self._branches_page, self._files_page):
            page.set_group(palette_name)
        self._group_push_page.set_group_tint(palette_name)
        self._sync_group_mode()
        self._update_repo_title_text()  # a recolored group recolors the strip in group mode

    @staticmethod
    def _palette_name(name: str) -> str | None:
        """The palette entry whose tint class exists: the group's own, else the
        fallback (shown in slate, as its dot), else none."""
        palette = config.current().group_palette()
        if name in palette:
            return name
        return config.FALLBACK_GROUP_COLOR if config.FALLBACK_GROUP_COLOR in palette else None

    # -- group mode (full spec §9 "Group mode") -----------------------------------------

    def link_group(self, group_id: str, then: Callable[[], None] | None = None) -> None:
        """Group menu → Link…: open every project of the group, then the Link dialog.
        `then`: once linked (Open group opens one of its projects)."""
        self._close_sidebar_overlay()
        self._run(self._link_group(group_id, then))

    async def _link_group(self, group_id: str, then: Callable[[], None] | None = None) -> None:
        group = self._groups.group(group_id)
        if group is None:
            return
        if len(group.repos) < 2:
            self.toast("A linked group needs at least two repositories")
            return
        repos = await self._open_group_repos(group)  # ValueError: shown as a toast
        identity = group.identity
        if identity is None:
            # Default: the open project's identity, else the first complete one (F).
            states = [self.repo.state] if self.repo and self.repo.root in repos else []
            states += [r.state for r in repos.values()]
            identity = next(((s.identity.name.value, s.identity.email.value)
                             for s in states if s and s.identity.complete), None)

        def linked(branch: str, chosen: tuple[str, str]) -> None:
            self._project_mode.discard(group_id)  # group mode is the default when linked (C)
            self._groups.link(group_id, branch, chosen)
            self._groups_ui.changed()
            self.toast(f"{group.name} is linked: its projects work as one, on {branch}")
            if self.repo:
                self.repo.request_refresh()
            if then is not None:
                then()

        LinkDialog(self, group, repos, identity, linked).present(self)

    async def _open_group_repos(self, group) -> dict:
        """path -> refreshed Repo for every project of `group`, in group order, each
        with its own trust and hooks settings (§3 applies per project). The open
        repository is reused."""
        repos = {}
        for path in group.repos:
            name = Path(path).name
            if self.repo is not None and str(self.repo.root) == path:
                repo = self.repo
            else:
                try:
                    repo = await Repo.open(self.runner, Path(path))
                except NotARepositoryError:
                    raise ValueError(f"{name} was not found: locate it or remove it from the group first.") from None
                if repo.worktree_elsewhere is not None:
                    raise ValueError(f"{name}'s configuration makes Git work on another folder "
                                     "(core.worktree): open it alone first.")
                self._apply_saved_trust(repo)
            await repo.refresh()
            repos[repo.root] = repo
            self._group_repos[repo.root] = repo
        return repos

    async def _check_group_alignment(self, state: RepoState) -> None:
        """⚠ on a linked group whose projects are not all on its branch (rule E). Reads
        only each project's current branch (`git symbolic-ref`, which runs nothing of
        the repository's configuration)."""
        group = self._groups.group_of(state.root)
        if group is None or not group.linked:
            return
        heads = await repo_set.current_branches(self.runner, group.repos, {str(state.root): state.head.head})
        alert = repo_set.out_of_line(heads, group.branch)
        if self.group_alerts.get(group.id) != alert:
            if alert:
                self.group_alerts[group.id] = alert
            else:
                self.group_alerts.pop(group.id, None)
            self._groups_ui.changed()
            self._update_context_band()  # ⚠ in the group's bar too

    def _linked_group(self):
        """The open repository's group when it is linked, else None."""
        group = self._groups.group_of(self.repo.root) if self.repo else None
        return group if group is not None and group.linked else None

    def _sync_group_mode(self) -> None:
        """Group mode on when the open repository is in a linked group and the user did
        not switch to Project (C); rebuilt only when the group, its branch, its
        projects or the open repository change (this runs after every sidebar change)."""
        group = self._linked_group()
        wanted = group is not None and group.id not in self._project_mode
        self._update_mode_switch(group, wanted)
        key = (group.id, group.branch, group.repos, str(self.repo.root)) if wanted else None
        if key == self._group_key:
            if self._group is not None and group.identity != self._group.identity:
                self._group.identity = group.identity  # ✎ in group mode (F)
                self._group.recombine()
            return
        self._group_key = key
        self._group_token += 1
        self._leave_group_mode()
        if wanted:
            self._run(self._enter_group_mode(group, self._group_token), ActionKind.INTERNAL)

    async def _enter_group_mode(self, group, token: int) -> None:
        try:
            repos = await self._open_group_repos(group)
        except ValueError as exc:
            if token != self._group_token:
                return
            self._project_mode.add(group.id)  # "Group" in the header tries again
            self._sync_group_mode()
            raise ValueError(f"{group.name}: group mode is off. {exc}") from None
        if token != self._group_token or self.repo is None:
            return  # another repository or mode was chosen meanwhile
        facade = GroupRepo(group.name, group.branch, group.identity, list(repos.values()))
        facade.connect("state-changed", self._on_group_state_changed)
        facade.connect("refresh-failed",
                       lambda g, message: g is self._group and self._toast_error("Refresh failed", None, message))
        self._group = facade
        self._commit_page.set_repo(facade)
        self._files_page.set_repo(facade)
        self._group_push_page.set_group(facade)
        self._branches_page.set_group_repo(facade)
        self._group_bar.reset_filter()  # the pages start with every project too
        self._push_holder.set_visible_child_name("group")
        facade.recombine()  # every project was refreshed by _open_group_repos
        self._update_repo_title_text()
        self._groups_ui.changed()  # the sidebar selects the whole group

    def _leave_group_mode(self) -> None:
        """Back to the open project on the Commit page."""
        if self._group is None:
            return
        self._drop_group(keep_key=True)
        if self.repo is not None:
            self._commit_page.set_repo(self.repo)
            self._commit_page.update(self.repo.state)
            self._files_page.set_repo(self.repo)
            self._files_page.update(self.repo.state)
        self._update_context_band()
        self._update_repo_title_text()
        self._groups_ui.changed()  # the sidebar selects the open project again

    def _drop_group(self, keep_key: bool = False) -> None:
        """Forget the group facade (another repository is opened or it is closed)."""
        if self._group is not None:
            self._group.disconnect_by_func(self._on_group_state_changed)
            self._group = None
            self._group_push_page.set_group(None)
            self._branches_page.set_group_repo(None)
            self._push_holder.set_visible_child_name("project")
            self._group_bar.set_visible(False)
            self._branch_bar.set_visible(True)
        if not keep_key:
            self._group_key = None
            self._group_token += 1

    def _on_group_state_changed(self, facade: GroupRepo, state: RepoState) -> None:
        if facade is not self._group:
            return
        self._commit_page.update(state)
        self._files_page.update(state)
        self._group_push_page.update()
        self._branches_page.update_group()
        self._update_context_band()
        self._update_group_sync()
        GLib.idle_add(self._measure_pages)  # a project's rows can widen a page too

    def _group_dropdowns_back(self) -> None:
        """Both dropdowns of the group's branch (Branches page, context band) back on
        the branch every project is on, after a Cancel or a refusal."""
        self._branches_page.update_group()
        self._update_context_band()

    def _on_group_switch_requested(self, _source, branch: str) -> None:
        """The group's branch changed on the Branches page (M19, 3a) or in the context
        band (owner, 2026-12-08): every project switches, all or nothing (owner,
        2026-12-04). Uncommitted changes are named first: Git carries them over or
        refuses, and a refusal anywhere switches the others back."""
        group = self._group
        if group is None:
            return
        try:
            plan = group.switch_plan(branch)
        except ValueError as exc:
            self._group_dropdowns_back()
            self.toast(str(exc))
            return
        blocked = [(label, step.problem) for label, step in plan if step.problem]
        if blocked:
            self._group_dropdowns_back()
            dialogs.inform(self, f"Cannot switch every project to {branch}", "Nothing was switched.",
                           dialogs.item_list(blocked, monospace=False))
            return
        members = [(m.label, m.repo.state) for m in group.members if m.repo.state is not None]
        dirty = group_branches.uncommitted(members)
        # A branch every project has and nothing uncommitted: as before, no question.
        if not dirty and all(step.action in (AlignAction.NOTHING, AlignAction.SWITCH) for _l, step in plan):
            self._run(lambda: self._group_switch(group, branch))
            return

        def switch(starts: dict[str, str]) -> None:
            if self._group is group:
                self._run(lambda: self._group_switch(group, branch, starts))
            else:
                self._group_dropdowns_back()

        locals_of = {label: [b.name for b in state.local_branches] for label, state in members}
        ask_group_switch(self, branch, plan, locals_of, dirty, switch, self._group_dropdowns_back)

    async def _group_switch(self, group: GroupRepo, branch: str, starts: dict[str, str] | None = None) -> None:
        try:
            await group.switch(branch, starts)
        except GroupSwitchError as exc:
            self._group_dropdowns_back()
            # Audit M10: never "nothing was switched" when a project stayed switched.
            heading = (f"Switching to {branch} failed in {exc.project}; some projects could not go back"
                       if exc.not_back else f"Nothing was switched to {branch}")
            items = [(label, "switched back") for label in exc.switched_back] + \
                [(line, "not switched back") for line in exc.not_back]
            dialogs.inform(self, heading, f"Git refused in {exc.project}: {exc.reason}",
                           dialogs.item_list(items, monospace=False) if items else None)
            return
        except ValueError:
            self._group_dropdowns_back()
            raise
        self.group_branch_changed(branch)
        self.toast(f"{group.name}: every project is on {branch}")

    def _on_explore_requested(self, _page, side: str, oid: str) -> None:
        """The explorer window (M24): modal over this window, on the page's two
        branches, the clicked commit open on its side."""
        repo, target = self.repo, self._branches_page.explore_source()
        state = repo.state if repo else None
        if repo is None or state is None or target is None or state.head.head is None:
            return
        source, kind = target
        ExplorerWindow(self, repo, source, state.head.head, kind, side or None, oid or None).present()

    def _on_projects_shown(self, shown: set[str] | None) -> None:
        """The pills of the context band: the project filter of the whole window
        (owner, 2026-12-08). It narrows what the Commit, Branches and Files pages
        show, never what an action does; the Push page stays whole (the commits
        shown are the commits sent) and says so."""
        if self._group is None:
            return
        self._commit_page.set_projects_shown(shown)
        self._files_page.set_projects_shown(shown)
        self._branches_page.set_projects_shown(shown)
        self._group_push_page.set_project_filter_on(shown is not None)

    def _on_group_explore_requested(self, _page, side: str, project: str, oid: str) -> None:
        """The explorer in group mode (step B): every project's commits, each commit
        in its project; the clicked commit open on its side. Its project chips start
        as the band's filter (the band is behind the modal window)."""
        group, target = self._group, self._branches_page.group_explore_source()
        if group is None or target is None or not group.branch:
            return
        source, kind = target
        ExplorerWindow(self, group, source, group.branch, kind, side or None, oid or None, project or None,
                       shown=self._group_bar.shown).present()

    def _on_group_merge_requested(self, _page, source: str, strategy: Strategy, preview) -> None:
        """Group merge (M19, 3b): one confirmation for every project, naming what each
        gets and what is skipped; all or nothing (GroupRepo.merge checks and dry-runs
        again, and puts every project back if one fails)."""
        group = self._group
        if group is None:
            self._branches_page.set_group_busy(False)
            return
        members = [(m.label, m.repo.state) for m in group.members if m.repo.state is not None]
        blocked = {label: reason for label, s in members if (reason := merge_blocked(s)) is not None}
        result = group_branches.group_merge_verdict(preview, strategy, blocked)
        protected = into_protected(group.branch, config.current()["safety.protected_branches"])
        def merge() -> None:
            if self._group is group:
                self._run(lambda: self._group_merge(group, source, strategy))
            else:
                self._branches_page.set_group_busy(False)

        dialogs.confirm(
            self, f"Merge {source} into {group.branch} in {summaries.plural(len(result.projects), 'project')}?",
            ("Each project below gets its incoming commits. All or nothing: if Git fails in "
             "one project, every project goes back to where it is now."),
            ("merge", f"Merge in {summaries.plural(len(result.projects), 'project')}"), merge,
            dialogs.note(summaries.protected_note(group.branch), warning=True)
            if protected else None,
            dialogs.item_list(list(result.lines), monospace=False),
            appearance=Adw.ResponseAppearance.DESTRUCTIVE if protected else Adw.ResponseAppearance.SUGGESTED,
            on_cancel=lambda: self._branches_page.set_group_busy(False))

    async def _group_merge(self, group: GroupRepo, source: str, strategy: Strategy) -> None:
        try:
            outcomes = await group.merge(source, strategy)
        except GroupUndoneError as exc:
            self._show_group_undone(exc)
            return
        finally:
            self._branches_page.set_group_busy(False)
        if strategy is Strategy.SQUASH:
            self.toast(f"Changes from {source} are staged in {summaries.join_names([label for label, _o in outcomes])}. "
                       "Write the commit message and commit the group.")
            self._stack.set_visible_child_name("commit")
            return
        parts = [f"{label} {summaries.plural(o.brought, 'commit')}" + (" + merge commit" if o.merge_commit else "")
                 for label, o in outcomes]
        self.toast(f"Merged {source} into {group.branch}: " + ", ".join(parts), "Review and push", "win.show-push")

    def _on_group_overwrite_requested(self, _page, source: str) -> None:
        self._run(self._confirm_group_overwrite(source))

    async def _confirm_group_overwrite(self, source: str) -> None:
        """Overwrite the group's branch with its remote branch in every project (owner,
        2026-12-04, 3b): what each project loses listed first; destructive, default
        Cancel; all or nothing (projects already overwritten go back if one fails)."""
        group = self._group
        if group is None:
            self._branches_page.set_group_busy(False)
            return
        try:
            plans, missing = await group.overwrite_plans(source)
        except BaseException:
            self._branches_page.set_group_busy(False)
            raise
        parts: list[Gtk.Widget | None] = []
        for label, plan in plans:
            lost = [f"{c.short} {c.summary}" for c in plan.lost_commits]
            items = [(line, "commit lost") for line in lost] + [(p, "uncommitted change lost") for p in plan.dirty] \
                + [(p, "untracked file replaced") for p in plan.replaced]
            parts.append(dialogs.titled_list(f"{label} · {len(items)} thrown away" if items
                                             else f"{label} · only moves forward, nothing lost",
                                             items or ["(nothing)"], monospace=False))
        if missing:
            parts.append(dialogs.note(f"Skipped (no {source} there): {', '.join(missing)}"))
        parts.append(dialogs.note(summaries.reflog_note(group=True)))
        def overwrite() -> None:
            if self._group is group:
                self._run(lambda: self._group_overwrite(group, plans, source))
            else:
                self._branches_page.set_group_busy(False)

        dialogs.confirm(
            self, f"Overwrite {group.branch} with {source} in {summaries.plural(len(plans), 'project')}?",
            (f"{group.branch} becomes exactly {source} in each project, files too (git reset --hard). Nothing "
             "is merged or pushed. All or nothing: if it fails in one project, the others go back."),
            ("overwrite", f"Overwrite in {summaries.plural(len(plans), 'project')}"), overwrite,
            dialogs.stack(*parts), on_cancel=lambda: self._branches_page.set_group_busy(False))

    async def _group_overwrite(self, group: GroupRepo, plans, source: str) -> None:
        try:
            await group.overwrite(plans)
        except GroupUndoneError as exc:
            self._show_group_undone(exc)
            return
        finally:
            self._branches_page.set_group_busy(False)
        self.toast(f"{group.branch} is now exactly {source} in every project")

    def _show_group_undone(self, exc: GroupUndoneError) -> None:
        heading, body, items = summaries.group_undone(exc)
        dialogs.inform(self, heading, body, dialogs.item_list(items, monospace=False) if items else None)

    def _update_context_band(self) -> None:
        """Group mode (M15): the group's bar instead of the branch bar; the identity box
        shows the group's identity (F) and the group's remote with each project's URL.
        Otherwise the open project's branch bar and boxes."""
        facade = self._group
        state = self.repo.state if self.repo else None
        in_group = facade is not None and facade.state is not None and state is not None
        self._branch_bar.set_visible(not in_group)
        self._group_bar.set_visible(in_group)
        if not in_group:
            self._identity_box.update(state)
            return
        group = self._linked_group()
        self._group_bar.update(facade, self.group_alerts.get(group.id) if group else None)
        remote = facade.remote
        projects = [(m.label, m.repo.state.remote(remote) if m.repo.state and remote else None)
                    for m in facade.members]
        self._identity_box.update_group(replace(state, identity=facade.state.identity), remote, projects)

    def _update_mode_switch(self, group, wanted: bool) -> None:
        self._mode_switch.set_visible(group is not None)
        self._syncing_switch = True
        (self._group_toggle if wanted else self._project_toggle).set_active(True)
        self._syncing_switch = False

    def _on_mode_toggled(self) -> None:
        group = self._linked_group()
        if not self._syncing_switch and group is not None:
            self.set_group_mode(group.id, self._group_toggle.get_active())

    def set_group_mode(self, group_id: str, on: bool) -> None:
        if on:
            self._project_mode.discard(group_id)
        else:
            self._project_mode.add(group_id)
        self._sync_group_mode()

    def toggle_group_mode(self, group_id: str) -> None:
        """Double click on a linked group's title in the sidebar: group ↔ project for
        the open repository; from another repository, open the group's first project
        in group mode."""
        group = self._groups.group(group_id)
        if group is None or not group.linked:
            return
        if self.repo is not None and str(self.repo.root) in group.repos:
            self.set_group_mode(group_id, group_id in self._project_mode)
            return
        path = next((p for p in group.repos if Path(p).is_dir()), None)
        if path is not None:
            self._project_mode.discard(group_id)
            self.open_repository(path)

    def _update_repo_title_text(self) -> None:
        repo, facade = self.repo, self._group
        group = self._linked_group() if facade is not None else None
        projects = summaries.plural(len(facade.members), "project") if facade is not None else ""
        branch_style.set_strip_group(self._strip, self._palette_name(group.color) if group else None,
                                     f"Group mode: {facade.name}, {projects} work as one" if facade else None)
        if facade is not None:
            self._repo_label.set_label(f"{facade.name} · {facade.branch} · {projects}")
            self._repo_label.set_tooltip_text(
                "Linked group: " + ", ".join(str(m.repo.root) for m in facade.members))
            self.set_title(f"{facade.name} – {APP_NAME}")
        else:
            self._repo_label.set_label(repo.name if repo else "No repository")
            self._repo_label.set_tooltip_text(str(repo.root) if repo else None)
            self.set_title(f"{repo.name} – {APP_NAME}" if repo else APP_NAME)
        self._repo_link.set_visible(facade is not None)

    @property
    def group_mode_id(self) -> str | None:
        """The linked group open in group mode (the sidebar selects all its projects)."""
        return self._group_key[0] if self._group is not None and self._group_key else None

    def _commit_target(self) -> Repo | GroupRepo | None:
        """What the Commit page acts on: the group in group mode, else the open repository."""
        return self._group or self.repo

    def _refresh(self) -> None:
        """Refresh on focus and from the menu: in group mode every project (the open
        one included), else the open repository."""
        if self._group is not None:
            self._group.request_refresh()
        elif self.repo is not None:
            self.repo.request_refresh()

    def _project_path(self, path: str) -> tuple[Repo, str] | None:
        """(project Repo, path inside it) for a path of the Commit page. In group mode a
        project's own folder has no single path to ignore or show: said in a toast."""
        if self._group is None:
            return (self.repo, path) if self.repo else None
        try:
            repo, inside = self._group.member_of(path)
        except ValueError:
            inside = "."
        if inside == ".":
            self.toast("Choose a file or folder inside a project")
            return None
        return repo, inside

    def _show_in_files(self, path: str) -> None:
        """"Show in the Files page" (Commit and Push pages; M26): the file selected
        there with its History. In group mode the path is a group path, as the
        Files page's tree."""
        self._stack.set_visible_child_name("files")
        self._files_page.reveal(path)

    def _on_use_version_requested(self, _page, path: str, source: str, where: str) -> None:
        """"Use this version…" (Files page, F4; the explorer's Copy file moved here):
        always asked, naming the file, where the version comes from and that the
        file's uncommitted changes are lost; then Repo.use_version. In group mode
        `path` is a group path: the file's project runs it, with the path inside it
        (`source` is that project's commit or branch)."""
        group = self._group
        target = self._project_path(path)
        if target is None:
            return
        repo, inside = target
        if repo.state is None:
            return
        changed = any(c.path == inside and c.kind not in ("untracked", "removed")
                      for c in repo.state.status.changes)
        name = path.rsplit("/", 1)[-1]
        shown = source[:7] if FULL_ID.fullmatch(source) else source
        command = display_command(["git", "restore", f"--source={shown}", "--staged", "--worktree", "--", inside])
        dialogs.confirm(
            self, f"Use the version of {name} from {where}?",
            (f"The version of {path} from {where} replaces the file on disk and is staged, ready to commit. "
             f"{where[0].upper()}{where[1:]} does not change."
             + (" Your uncommitted changes to this file are lost." if changed else "")),
            ("use", "Use this version"),
            lambda: self._run(lambda: self._use_version(repo, inside, source, where, path, group)),
            dialogs.note(f"In {path.split('/', 1)[0]}: {command}" if group is not None else command),
            appearance=Adw.ResponseAppearance.DESTRUCTIVE if changed else Adw.ResponseAppearance.SUGGESTED)

    async def _use_version(self, repo: Repo, inside: str, source: str, where: str, shown: str,
                           group: GroupRepo | None) -> None:
        try:
            await repo.use_version(source, inside)
        finally:
            if group is not None:
                group.request_refresh()  # the project refreshed itself; the group's tree follows
        self.toast(f"{shown} is now the version from {where}: it is among your changes", "Go to Commit",
                   "win.page::commit")

    def _remember_snapshot(self, state: RepoState) -> None:
        """The sidebar badges of the open repository follow every refresh; they are
        stored (counts and time only) for when it is no longer open (D2)."""
        key = str(state.root)
        stored = snapshots.load_all(self.settings.get(snapshots.KEY))
        snapshot = snapshots.from_state(state, time.time())
        changed = not snapshot.same_counts(stored.get(key))
        all_stored = {path: snapshots.to_dict(s) for path, s in stored.items()}
        all_stored[key] = snapshots.to_dict(snapshot)
        # Written when the counts change; the time alone waits for the next save.
        self.settings.update(save=changed, **{snapshots.KEY: all_stored})
        if changed:
            self._groups_ui.changed()

    # =========================================================================
    # User actions
    # =========================================================================

    async def _switch(self, branch: str) -> None:
        if self.repo:
            await self.repo.switch(branch)
            self.toast(f"Switched to {branch}")

    def _new_branch(self, start: str | None) -> None:
        """New branch… (milestone 20.1): from a local branch, `start` or the current
        one. In group mode a branch belongs in every project (Branches page step 3);
        until then it is made in Project mode, so the group stays aligned."""
        if self.repo is None or self.repo.state is None:
            return
        if self._group is not None:
            NewBranchDialog(self, self._group, start, group=self._group).present(self)  # 3c: every project
            return
        NewBranchDialog(self, self.repo, start).present(self)

    def group_branch_changed(self, branch: str) -> None:
        """Every project of the linked group is on `branch` now (a group switch, or a
        new branch made with "Switch to it"): it becomes the group's branch, and group
        mode is rebuilt for it."""
        linked = self._linked_group()
        if linked is not None:
            self._groups.link(linked.id, branch, linked.identity)
            self._groups_ui.changed()
            self._sync_group_mode()

    async def _confirm_delete_branch(self, name: str) -> None:
        """Delete branch… (M18): local only, not the current one, not protected
        (Repo.delete_plan refuses those). Destructive, default Cancel; Repo checks
        everything again before running. Owner, 2026-12-04:
        - its upstream (a remote branch) not in sync: said first; "Delete local
          only" is all that is offered;
        - in sync: "Delete local only" or "Delete local and remote" (unless the
          remote branch cannot go: protected, the remote's default, network refused);
        - always: how far it is from each protected branch, local and remote;
        - the commits that would be lost are listed ("Delete anyway" with -D)."""
        if self._group is not None:
            await self._confirm_group_delete(self._group, name)
            return
        repo = self.repo
        if repo is None:
            return
        plan = await repo.delete_plan(name)
        state = repo.state
        fetched = (summaries.relative_time(state.last_fetch) if state and state.last_fetch else "never fetched")
        local_cmd = display_command(["git", *delete_args(name, plan.force)])
        commits = [f"{c.short} {c.summary}" for c in plan.unique]
        if plan.unique_truncated:
            commits.append(f"(and older ones: more than {len(plan.unique)})")
        reflog = dialogs.note(summaries.reflog_note())
        distance = dialogs.titled_list("Compared with the protected branches",
                                       summaries.distance_rows(plan.protected)) if plan.protected else None
        both = plan.in_sync and plan.remote_refused is None
        parts: list[Gtk.Widget | None] = []
        if plan.upstream_oid is not None and not plan.in_sync:
            # The decision as heading; "anyway" when commits would be lost (audit, usability).
            heading = f"Delete {name} only here?"
            body = (summaries.sync_sentence(name, plan.upstream, plan.upstream_ahead, plan.upstream_behind, fetched)
                    + f" Delete only the local branch {name} anyway? {plan.upstream} stays.")
            local_label = "Delete anyway" if commits else "Delete local only"
        elif plan.in_sync:
            heading = f"Delete {name}?"
            body = summaries.sync_sentence(name, plan.upstream, 0, 0, fetched) + (
                " Delete only the local branch, or the remote branch too?" if both
                else f" {plan.upstream} stays: {plan.remote_refused}")
            local_label = "Delete local only"
        else:
            where = f"the current branch or {plan.upstream}" if plan.upstream else "the current branch"
            heading = f"Delete {name} and its commits?" if commits else f"Delete {name}?"
            body = (f"{summaries.plural(len(plan.unique), 'commit')} exist only on {name}, not in {where}. "
                    "Deleting the branch loses them." if commits
                    else f"Every commit of {name} is also in {where}: nothing is lost.")
            local_label = "Delete anyway" if commits else f"Delete {name}"
        if commits:
            parts += [dialogs.titled_list(f"Commits only on {name} · {len(plan.unique)}", commits), reflog]
        elif plan.force and plan.upstream:
            parts.append(dialogs.note("Git checks this against the branch's upstream and would refuse a plain "
                                      "delete (-d); the commits are in the current branch, so -D is used."))
        parts.append(distance)
        new: tuple[str, ...] = ()
        if both:
            if plan.lost_if_both:
                parts.append(dialogs.titled_list(
                    f"Commits in no other branch or tag, lost if both go · {len(plan.lost_if_both)}",
                    [f"{c.short} {c.summary}" for c in plan.lost_if_both]))
                parts.append(reflog)
            known = self.settings.known_push_urls(repo.root, plan.remote)
            new = new_destinations(known, plan.push_urls)
            if new:
                parts.append(dialogs.note(f"{plan.remote} points somewhere new since your last push from gitcc: "
                                          "check before deleting anything there.", warning=True))
            parts.append(dialogs.titled_list(f"Deleting {plan.upstream} at these push URLs",
                                             [(u, "new") if u in new else u for u in plan.push_urls]))
            remote_cmd = display_command(["git", *delete_remote_args(plan.remote, plan.remote_branch, plan.tip_oid)])
            parts.append(dialogs.note(f"Local and remote: {remote_cmd}, then "
                                      f"{display_command(['git', *delete_args(name, True)])}"))
            parts.append(dialogs.note("The remote branch is deleted only if it is still at "
                                      f"{plan.tip_oid[:7]}: if someone pushed to it since your last fetch, Git "
                                      "refuses and nothing is deleted. Others keep their copy until they fetch."))
        parts.append(dialogs.note(f"Local only: {local_cmd}" if both else local_cmd))
        actions = [("local", local_label, Adw.ResponseAppearance.DESTRUCTIVE)]
        if both:
            actions.append(("both", "Delete local and remote", Adw.ResponseAppearance.DESTRUCTIVE))

        def delete(response: str) -> None:
            if self.repo is repo:
                self._run(lambda: self._delete_branch(repo, plan, response == "both"))

        dialogs.choose(self, heading, body, actions, delete, dialogs.stack(*parts), wide=True)

    async def _confirm_group_delete(self, group: GroupRepo, name: str) -> None:
        """Delete branch… in group mode (3c): in every project that has it, the rules
        of a single repository per project, one confirmation. Per project: in sync or
        not with its remote branch, the commits that would be lost, the distance to
        the protected branches. "Delete local and remote" only when every project's
        remote branch is in sync (owner, 2026-12-04: all or nothing)."""
        plans, missing = await group.delete_plans(name)
        if not plans:
            self.toast(f"No project has a local branch {name}.")
            return
        offered, why = group_branches.remote_deletion(plans)
        lost_any = any(plan.unique for _label, plan in plans)
        parts: list[Gtk.Widget | None] = []
        for label, plan in plans:
            items: list = []
            if plan.upstream_oid is not None:
                items.append(summaries.upstream_row(plan))
            items += [(f"{c.short} {c.summary}", "only here, lost") for c in plan.unique]
            items += summaries.distance_rows(plan.protected, "protected branch")
            new: tuple[str, ...] = ()
            if offered:
                known = self.settings.known_push_urls(group.member(label).root, plan.remote) if plan.remote else None
                new = new_destinations(known, plan.push_urls)
                items += [(u, "new push URL" if u in new else "push URL") for u in plan.push_urls]
            # Folded per project (owner, 2026-12-09); open from the start where commits
            # are lost or a push URL is new: those are never hidden behind a click.
            summary, attention = summaries.delete_project_summary(plan, len(new), offered)
            parts.append(dialogs.folded_list(label, summary, items or [("nothing lost", "")],
                                             expanded=attention, warning=attention, monospace=False))
        if missing:
            parts.append(dialogs.note(f"Not in {', '.join(missing)}: nothing to delete there."))
        if not offered and any(p.upstream_oid is not None for _l, p in plans):
            parts.append(dialogs.note(why, warning=True))
        if offered:
            parts.append(dialogs.note("The remote branches go first, each only if it is still at the commit "
                                      "shown (if someone pushed since your last fetch, Git refuses); a deleted "
                                      "remote branch comes back only with a push. Then the local branches, all "
                                      "or nothing."))
        if lost_any:
            parts.append(dialogs.note(summaries.reflog_note(group=True)))
        actions = [("local", "Delete anyway" if lost_any and not offered else "Delete local only",
                    Adw.ResponseAppearance.DESTRUCTIVE)]
        if offered:
            actions.append(("both", "Delete local and remote", Adw.ResponseAppearance.DESTRUCTIVE))

        def delete(response: str) -> None:
            if self._group is group:
                self._run(lambda: self._group_delete(group, name, plans, response == "both"))

        dialogs.choose(
            self, f"Delete {name} in {summaries.plural(len(plans), 'project')}?",
            ("Some commits exist only on this branch: they are listed. " if lost_any else "")
            + ("Its remote branches are in sync: delete only the local branches, or the remote ones too?"
               if offered else "Only the local branches are deleted; if one fails, the others come back."),
            actions, delete, dialogs.stack(*parts), wide=True)

    async def _group_delete(self, group: GroupRepo, name: str, plans, with_remote: bool) -> None:
        try:
            await group.delete_branch(plans, with_remote)
        except GroupUndoneError as exc:
            self._show_group_undone(exc)
            return
        where = summaries.plural(len(plans), "project")  # push URLs not recorded (audit M2)
        self.toast(f"Deleted {name} and its remote branches in {where}" if with_remote
                   else f"Deleted {name} in {where}")

    async def _delete_branch(self, repo: Repo, plan, with_remote: bool) -> None:
        await repo.delete_branch(plan, with_remote)
        # The push URLs are not recorded as known (audit M2): agreeing to delete a
        # branch there is not agreeing to send file contents there.
        if with_remote:
            self.toast(f"Deleted {plan.branch} and {plan.upstream}")
        else:
            self.toast(f"Deleted {plan.branch}")

    async def _commit(self, message: str, amend: bool) -> None:
        if self._group is not None:
            await self._group_commit(self._group, message)
            return
        if not self.repo:
            return
        state = self.repo.state
        staged = sum(1 for c in state.status.changes if c.has_staged) if state else 0
        self._commit_page.set_busy(True)
        try:
            await self.repo.commit(message, amend)  # on failure the message stays in the box
        finally:
            self._commit_page.set_busy(False)
        self._commit_page.commit_done()
        if amend:
            self.toast("Amended the last commit")
            return
        text = f"Committed {summaries.plural(staged, 'file')}"
        state = await self.repo.refresh()
        # Something to push: on to the Push page (summaries.push_after_commit).
        if summaries.push_after_commit(state):
            self._stack.set_visible_child_name("push")
        if state.can_undo_last_commit:
            self.toast(text, "Undo", "win.undo-commit")
        else:
            self.toast(text)

    async def _group_commit(self, group: GroupRepo, message: str) -> None:
        """Group commit (M16): one warning for projects whose identity is not the
        group's (F), then GroupRepo.commit (it checks every project first: nothing
        runs anywhere if one fails the check). A failure half way is shown per project
        with Retry failed, which reuses the same Group-Commit id; nothing is undone."""
        mismatched = group.identity_mismatches()
        if mismatched and not await self._confirm_group_identity(group, mismatched):
            return
        pending = self._pending_group_commit
        retry_id = pending[1] if pending is not None and pending[0] == message else None
        state = group.state
        files = sum(1 for c in state.status.changes if c.has_staged) if state else 0
        self._commit_page.set_busy(True)
        try:
            commit_id, results = await group.commit(message, retry_id)
        finally:
            self._commit_page.set_busy(False)
        done = [r.project for r in results if r.status is repo_set.Status.DONE]
        failed = [r for r in results if r.status is repo_set.Status.FAILED]
        if done:
            before = self._last_group_commit
            earlier = before[1] if before is not None and before[0] == commit_id else []
            self._last_group_commit = (commit_id, earlier + done)
        if failed:
            self._pending_group_commit = (message, commit_id)  # the message stays in the box
            self._show_group_commit_results(group, message, results)
            return
        self._pending_group_commit = None
        self._commit_page.commit_done()
        # On to the group's Push page (M17), as after a single commit with something to
        # push (summaries.push_after_commit): the new commits are there.
        if not any(m.repo.state and m.repo.state.operation is not Operation.NONE for m in group.members):
            self._stack.set_visible_child_name("push")
        projects = self._last_group_commit[1] if self._last_group_commit else done
        self.toast(f"Committed {summaries.plural(files, 'file')} in {summaries.join_names(projects)}",
                   "Undo", "win.undo-commit")

    async def _confirm_group_identity(self, group: GroupRepo, projects: list[str]) -> bool:
        """Rule F: one warning listing the projects that get the group's identity."""
        name, email = group.identity
        return await dialogs.ask(
            self, f"Commit as {name} <{email}>?",
            ("These projects have another identity. gitcc writes the group's into each "
             "of them (git config --local user.name and user.email; your global "
             "configuration does not change), then commits."),
            ("write", "Write and commit"), dialogs.item_list(projects),
            appearance=Adw.ResponseAppearance.SUGGESTED, default_action=True)

    def _show_group_commit_results(self, group: GroupRepo, message: str, results: list) -> None:
        done = [r.project for r in results if r.status is repo_set.Status.DONE]
        failed = [r.project for r in results if r.status is repo_set.Status.FAILED]
        dialogs.project_results(
            self, "The group commit did not finish",
            (f"Committed in {summaries.join_names(done) or 'no project'}; failed in "
             f"{summaries.join_names(failed)}. Nothing was undone. Fix the problem, then "
             "retry: projects already committed are skipped, and the same Group-Commit "
             "id is used, so the commits stay together."),
            [(f"{r.project}: {r.message}", r.status.value) for r in results],
            lambda: self._group is group and self._run(lambda: self._group_commit(group, message)))

    async def _group_undo_id(self) -> str | None:
        """The group commit Undo is about: the open project's newest commit when it
        carries a Group-Commit line; else the last group commit made here, if the open
        project was skipped by it. None: undo the open project's commit alone."""
        state = self.repo.state if self.repo else None
        if self._group is None or state is None or state.head.unborn:
            return None
        own = trailer_id(await self.repo.last_commit_message())
        if own is not None:
            return own
        last = self._last_group_commit
        label = next((m.label for m in self._group.members if m.repo is self.repo), None)
        return last[0] if last is not None and label not in last[1] else None

    async def _confirm_group_undo(self, group: GroupRepo, commit_id: str) -> None:
        targets = await group.undo_targets(commit_id)  # ValueError (pushed somewhere): a toast
        if not targets:
            raise ValueError("That group commit is no longer the newest one anywhere; nothing was undone.")
        dialogs.confirm(
            self, "Undo the group commit?",
            (f"Its commit is removed from {group.branch} in each project below. The changes "
             "stay staged and the message goes back to the commit box (git reset --soft "
             "HEAD~1 in each). Nothing is lost."),
            ("undo", "Undo group commit"),
            lambda: self._group is group and self._run(lambda: self._group_undo(group, commit_id, len(targets))),
            dialogs.item_list([f"{label}  {oid[:7]}" for label, oid in targets]),
            appearance=Adw.ResponseAppearance.DEFAULT, default_action=True)

    async def _group_undo(self, group: GroupRepo, commit_id: str, count: int) -> None:
        message = await group.undo(commit_id)
        self._last_group_commit = None
        self._pending_group_commit = None
        self._stack.set_visible_child_name("commit")
        where = summaries.plural(count, "project")
        if self._commit_page.restore_message(message):
            self.toast(f"Undid the group commit in {where}; its changes are staged again")
        else:
            self.toast(f"Undid the group commit in {where}. Your text in the message box was kept, "
                       "so the old message was not restored.")

    async def _confirm_undo(self) -> None:
        """Undo last commit (CLAUDE.md §4.4), from the commit toast or the Push page.
        The confirmation names the commit; Repo checks the rules again on execution.
        In group mode, a group commit is undone in every project, all or none."""
        commit_id = await self._group_undo_id()
        if commit_id is not None:
            await self._confirm_group_undo(self._group, commit_id)
            return
        if not self.repo or not self.repo.state or not self.repo.state.can_undo_last_commit:
            self.toast("The last commit cannot be undone (pushed, a merge, or the first commit).")
            return
        oid, short, summary = await self.repo.head_commit()
        dialogs.confirm(
            self, "Undo the last commit?",
            (f"Commit {short} “{summary}” is removed from {self.repo.state.head.head}. "
             "Its changes stay staged and its message goes back to the commit box "
             "(git reset --soft HEAD~1). Nothing is lost."),
            ("undo", "Undo commit"), lambda: self._run(lambda: self._undo(oid, short)),
            appearance=Adw.ResponseAppearance.DEFAULT, default_action=True)

    async def _undo(self, oid: str, short: str) -> None:
        message = await self.repo.undo_last_commit(oid)
        self._stack.set_visible_child_name("commit")
        if self._commit_page.restore_message(message):
            self.toast(f"Undid commit {short}; its changes are staged again")
        else:
            self.toast(f"Undid commit {short}. Your text in the message box was kept, "
                       "so the old message was not restored.")

    def _push_shortcut(self) -> None:
        """Ctrl+Shift+P: open the Push page and push from there, so the same
        confirmation rules apply as for the button."""
        self._stack.set_visible_child_name("push")
        if self._group is not None:
            self._group_push_page.request_push()
        else:
            self._push_page.request_push()

    def _on_discard_requested(self, _page, path: str, is_folder: bool) -> None:
        """Discard changes… (CLAUDE.md §3, §4.4): the confirmation names every file
        that changes; untracked files are deleted only if the user ticks that."""
        target = self._commit_target()  # group mode: GroupRepo.discard splits it per project
        if target is None or target.state is None:
            return
        plan = plan_discard(target.state.status.changes, path, is_folder)
        shown = f"{path}/" if is_folder and path else (path or "the whole repository")
        if plan.empty:
            self.toast(f"Nothing to discard in {shown}")
            return

        # Every file that changes, in sections (F23, M9).
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        for title, paths in (("Go back to the last commit", plan.restored),
                             ("Deleted (added since the last commit)", plan.deleted_new)):
            if paths:
                box.append(dialogs.titled_list(f"{title} · {len(paths)}", list(paths)))
        untracked = Gtk.CheckButton()
        if plan.untracked:
            n = len(plan.untracked)
            untracked.set_label(f"Also delete {summaries.plural(n, 'untracked file')} "
                                "(never committed, cannot be recovered)")
            box.append(untracked)
            box.append(dialogs.item_list(list(plan.untracked)))

        def discard() -> None:
            if self._commit_target() is target:
                delete = untracked.get_active()
                self._run(lambda: self._discard(target, plan, delete, shown))

        dialog = dialogs.confirm(
            self, f"Discard changes in {shown}?",
            "Your uncommitted changes to these files are lost. This cannot be undone.",
            ("discard", "Discard"), discard, box)
        if not (plan.restored or plan.deleted_new):
            # Only untracked files: the dialog is pointless unless they are ticked.
            dialog.set_response_enabled("discard", False)
            untracked.connect("toggled", lambda b: dialog.set_response_enabled("discard", b.get_active()))

    async def _discard(self, repo: Repo | GroupRepo, plan: DiscardPlan, delete_untracked: bool, shown: str) -> None:
        await repo.discard(plan, delete_untracked)
        self.toast(f"Discarded changes in {shown}")

    def _on_stage_requested(self, paths: list[str]) -> None:
        """Single files are staged as asked. Folders: see _stage_folders."""
        repo = self._commit_target()
        if repo is None:
            return
        if not any(is_folder_pathspec(p) for p in paths):
            self._run_on_target("stage", paths)
            return
        self._run(lambda: self._stage_folders(repo, paths), ActionKind.STAGING)

    async def _stage_folders(self, repo: Repo | GroupRepo, paths: list[str]) -> None:
        """A folder is staged as the explicit list of its changed files, read again
        right now, after looking for new files that may hold secrets
        (`safety.sensitive_patterns`, CLAUDE.md §4.4). `git add -- folder/` would
        also take a file created after the check (e.g. a .env written in a
        terminal a moment ago) without anyone seeing it. In group mode a project
        node is such a folder; "Ignore these…" writes each file's line into its
        own project's file (owner, 2026-12-08)."""
        folders = [p for p in paths if is_folder_pathspec(p)]
        only = self._commit_page.stage_filter()  # with a filter: the files shown (M20)
        changes = (await repo.refresh()).status.changes
        plan = plan_folder_staging(changes, paths, config.current().sensitive_patterns(), only)
        if not plan.everything:
            return  # nothing of it is shown any more
        risky = list(plan.risky)
        if not risky:
            await repo.stage_listed(list(plan.everything))
            return

        others = len(plan.without_risky)
        actions = [("ignore", "Ignore these…", Adw.ResponseAppearance.DEFAULT),
                   ("all", "Stage everything", Adw.ResponseAppearance.DESTRUCTIVE),
                   ("without", "Stage without these", Adw.ResponseAppearance.SUGGESTED)]

        def ignored(lines: list[str], file: Path) -> None:
            try:
                written = sum(append_line(file, line) for line in lines)
            except (OSError, ValueError) as exc:
                self.toast(f"Nothing was staged: {getattr(exc, 'strerror', None) or exc}")
                repo.request_refresh()
                return
            where = file.name if file.name == ".gitignore" else "info/exclude"
            # A new .gitignore at the root belongs to a staged root folder.
            extra = [".gitignore"] if file == repo.root / ".gitignore" and "." in folders else []
            self._run(repo.stage_listed(sorted({*plan.without_risky, *extra})), ActionKind.STAGING)
            self.toast(f"Added {summaries.plural(written, 'line')} to {where}; staged the rest")

        def ignored_in_projects(shared: bool) -> None:
            """Group mode (owner, 2026-12-08): each file in its own project's file;
            every target checked before any is written."""
            group = repo
            by_project = split_paths(risky, group.labels)
            targets = {label: (group.member(label).root / ".gitignore" if shared
                               else group.member(label).exclude_path) for label in by_project}
            refused = [f"{label}: {p}" for label, file in targets.items() if (p := write_problem(file))]
            if refused:
                dialogs.inform(self, "Nothing was ignored or staged", "; ".join(refused))
                repo.request_refresh()
                return
            written = 0
            try:
                for label, paths in by_project.items():
                    written += sum(append_line(targets[label], ignore_line(IgnoreWhat.FILE, p)) for p in paths)
            except (OSError, ValueError) as exc:
                self.toast(f"Not every line was written, nothing was staged: {getattr(exc, 'strerror', None) or exc}")
                repo.request_refresh()
                return
            # A new .gitignore belongs to a staged project folder (or every project, ".").
            extra = [f"{label}/.gitignore" for label in by_project
                     if shared and ("." in folders or f"{label}/" in folders)]
            self._run(repo.stage_listed(sorted({*plan.without_risky, *extra})), ActionKind.STAGING)
            where = ".gitignore" if shared else "info/exclude"
            self.toast(f"Added {summaries.plural(written, 'line')} to {where} in "
                       f"{summaries.plural(len(by_project), 'project')}; staged the rest")

        def chosen(response: str) -> None:
            if response == "without":
                self._run(repo.stage_listed(list(plan.without_risky)), ActionKind.STAGING)
            elif response == "all":
                self._run(repo.stage_listed(list(plan.everything)), ActionKind.STAGING)
            elif isinstance(repo, GroupRepo):
                entries = [f"{label}: {ignore_line(IgnoreWhat.FILE, p)}"
                           for label, paths in split_paths(risky, repo.labels).items() for p in paths]
                show_ignore_group_files_dialog(self, entries, ignored_in_projects, repo.request_refresh)
            else:
                show_ignore_files_dialog(self, repo.root, risky, repo.exclude_path, ignored,
                                         repo.request_refresh)

        dialogs.choose(
            self, "This folder contains files that may hold secrets",
            (f"{summaries.plural(len(risky), 'new file has', 'new files have')} a name often used "
             "for passwords or keys. Once committed and pushed, the content leaves this computer. "
             f"The other {summaries.plural(others, 'file')} of the folder "
             f"{'is' if others == 1 else 'are'} staged either way."),
            actions, chosen,
            dialogs.item_list(risky), dialogs.explanation(
                "Names are checked against safety.sensitive_patterns in the configuration file "
                "(.env, SSH keys, *.pem, *.key, …). Turn the check off with safety.warn_sensitive.",
                "Details"),
            on_cancel=repo.request_refresh)  # the checkbox goes back to git's state

    def _on_stage_ignored_requested(self, _page, path: str, rule: str) -> None:
        """"Stage anyway" on an ignored file (M20): always asked, naming the rule;
        a name matching safety.sensitive_patterns is said first (ignored files are
        often ignored for a reason). `git add -f` for that one file."""
        repo = self._commit_target()
        if repo is None:
            return
        cfg = config.current()
        risky = bool(sensitive_paths([path], cfg["safety.sensitive_patterns"]))
        def stage() -> None:
            if self._commit_target() is repo:
                self._run(lambda: self._stage_ignored(repo, path), ActionKind.STAGING)

        dialogs.confirm(
            self, f"Stage {path.rsplit('/', 1)[-1]} anyway?",
            (f"{path} is {rule}. Staging it tracks it from now on (git add -f); the rule stays, "
             "so the other files it matches stay ignored."),
            ("stage", "Stage anyway"), stage,
            dialogs.note("Its name matches safety.sensitive_patterns: it may hold secrets. Once committed "
                         "and pushed, its content leaves this computer.", warning=True) if risky else None,
            dialogs.note(display_command(["git", "add", "-f", "--", path])),
            appearance=Adw.ResponseAppearance.DESTRUCTIVE if risky else Adw.ResponseAppearance.SUGGESTED)

    async def _stage_ignored(self, repo, path: str) -> None:
        await repo.stage_ignored(path)
        self.toast(f"Staged {path} (it is tracked from now on)")

    def _on_ignore_requested(self, _page, path: str, is_folder: bool) -> None:
        target = self._project_path(path)  # group mode: the project's own ignore files
        if target is not None:
            self._run(self._ignore(target[0], target[1], is_folder))

    async def _ignore(self, repo: Repo, path: str, is_folder: bool) -> None:
        # Per choice, the tracked files its line covers: "every .venv folder" reaches
        # beyond the folder clicked (owner, 2026-12-08).
        lines = {what: ignore_line(what, path) for what in ignore_choices(path, is_folder)}
        tracked = {what: await repo.tracked_matching(line) for what, line in lines.items()}
        # Group mode: the same line in every project (owner, 2026-12-08); what it
        # covers there, as group paths.
        group = self._group
        everywhere = None
        if group is not None:
            everywhere = {what: [] for what in lines}
            for member in group.members:
                for what, line in lines.items():
                    everywhere[what] += [f"{member.label}/{p}" for p in await member.repo.tracked_matching(line)]

        def confirmed(line: str, file: Path, untrack: list[str], in_every_project: bool) -> None:
            if in_every_project and group is not None:
                shared = file == repo.root / ".gitignore"
                self._run(self._write_ignore_everywhere(group, line, shared, untrack))
            else:
                self._run(self._write_ignore(repo, path, line, file, untrack))

        show_ignore_dialog(self, repo.root, path, is_folder, tracked, repo.exclude_path, confirmed,
                           everywhere, len(group.members) if group is not None else 0)

    async def _write_ignore_everywhere(self, group: GroupRepo, line: str, shared: bool,
                                       untrack: list[str]) -> None:
        """The line into every project's .gitignore (or info/exclude): every file is
        checked before any is written; the files to untrack (group paths, the list
        the dialog showed) leave the index of their own project, whose programs are
        read again first (stop_tracking_files)."""
        if group is not self._group:
            return  # group mode changed while the dialog was open
        targets = {m.label: (m.repo.root / ".gitignore" if shared else m.repo.exclude_path) for m in group.members}
        result = append_everywhere(targets, line)
        for label, files in split_paths(untrack, group.labels).items():
            await group.member(label).stop_tracking_files(files)
        group.request_refresh()
        text = summaries.group_ignore_text(line, ".gitignore" if shared else "info/exclude", result)
        if result.failed:
            dialogs.inform(self, "Ignore… did not reach every project", text,
                           dialogs.item_list([f"{label}: {reason}" for label, reason in result.failed]))
        else:
            self.toast(text)

    async def _write_ignore(self, repo: Repo, path: str, line: str, file: Path, untrack: list[str]) -> None:
        written = append_line(file, line)
        await repo.stop_tracking_files(untrack)  # exactly the files the dialog listed
        rule = await repo.check_ignore(path)
        repo.request_refresh()
        where = file.name if file.name == ".gitignore" else "info/exclude"
        done = f"Added {line} to {where}" if written else f"{where} already had {line}"
        if rule:
            self.toast(f"{done}. Matching rule: {rule}")
        else:
            self.toast(f"{done}, but Git does not report {path} as ignored. "
                       "A later rule may override it.")

    def _confirm_remove_remote(self, name: str) -> None:
        """Remove a remote from the open repository, after a confirmation that says
        what goes away and what stays (CLAUDE.md §3)."""
        state = self.repo.state if self.repo else None
        remote = state.remote(name) if state else None
        if remote is None:
            return
        branches = [b.name for b in state.remote_branches if b.remote == name]
        tracking = [b.name for b in state.local_branches if b.upstream and b.upstream.startswith(f"{name}/")]
        # Credentials in a URL are never shown (CLAUDE.md §3): redacted here too.
        where = redact(remote.fetch_url) if remote.fetch_url else "(no URL)"
        def remove() -> None:
            if self.repo:
                repo = self.repo
                self._run(lambda: self._remove_remote(repo, name))

        dialogs.confirm(
            self, f"Remove remote {name}?",
            (f"This removes the remote {name} from {self.repo.name} (git remote remove {name}). "
             f"Not touched: the repository at {where} and its files, and your local branches "
             "and commits. You can add the remote again later."),
            ("remove", f"Remove {name}"), remove,
            dialogs.titled_list(f"Its remote branches, removed · {len(branches)}", branches) if branches else None,
            dialogs.titled_list(f"Branches that lose their upstream · {len(tracking)}", tracking)
            if tracking else None)

    async def _remove_remote(self, repo: Repo, name: str) -> None:
        await repo.remove_remote(name)
        self.toast(f"Removed remote {name}")

    def _on_add_remote_requested(self, *_args) -> None:
        """No remote configured (CLAUDE.md §4.10): ask for name and URL."""
        if not self.repo:
            return
        existing = {r.name for r in self.repo.state.remotes} if self.repo.state else set()

        def check(texts: list[str]) -> str | None:
            remote_name, url = texts[0].strip(), texts[1]
            return (check_remote_name(remote_name)
                    or (f"A remote named {remote_name} already exists." if remote_name in existing else None)
                    or (check_remote_url(url) if url.strip() else "Enter the URL."))

        def add(_response: str, texts: list[str]) -> None:
            if self.repo:
                remote_name, remote_url = texts[0].strip(), normalize_remote_url(texts[1])
                self._run(lambda: self.repo.add_remote(remote_name, remote_url))

        dialogs.form(self, "Add remote", "Where this repository fetches from and pushes to.",
                     [("Remote name", suggest_remote_name(existing)), ("URL", "")], check,
                     [("add", "Add remote", Adw.ResponseAppearance.SUGGESTED)], add, checked="add")

    def _edit_identity(self) -> None:
        """Name and email for this repository only (CLAUDE.md §4.3): written with
        `git config --local`, never into the global configuration. In group mode:
        the group's identity, for every project (rule F)."""
        if self._group is not None:
            self._edit_group_identity(self._group)
            return
        repo = self.repo
        if repo is None or repo.state is None:
            return
        identity = repo.state.identity
        own = any(v is not None and v.scope in ("local", "worktree") for v in (identity.name, identity.email))
        # "Use global identity": back to the global (or system) identity, or none.
        actions = [("clear", "Use global identity", Adw.ResponseAppearance.DEFAULT)] if own else []
        actions.append(("save", "Save", Adw.ResponseAppearance.SUGGESTED))

        async def save(new_name: str, new_email: str) -> None:
            await repo.set_identity(new_name, new_email)
            self.toast(f"{repo.name}: commits now by {new_name.strip()} <{new_email.strip()}>")

        async def clear() -> None:
            await repo.clear_identity()
            self.toast(f"{repo.name}: the global identity applies again")

        def chosen(response: str, texts: list[str]) -> None:
            if self.repo is not repo:
                return
            if response == "save":
                self._run(lambda: save(*texts))
            else:
                self._run(clear)

        dialogs.form(
            self, f"Identity for {repo.name}",
            ("The author of the commits you make in this repository. Saved in this "
             "repository only (.git/config): your global Git configuration does not "
             "change, and commits already made keep their author."),
            [("Name", identity.name.value if identity.name else ""),
             ("Email", identity.email.value if identity.email else "")],
            lambda texts: check_identity(*texts), actions, chosen, checked="save", default="save")

    def _edit_group_identity(self, facade: GroupRepo) -> None:
        """Rule F: one identity for the linked group, stored with the group and written
        into each project's own configuration (`--local`), never the global one."""
        group = self._linked_group()
        if group is None:
            return
        current_name, current_email = group.identity or ("", "")

        def save(_response: str, texts: list[str]) -> None:
            if self._group is facade:
                chosen = (texts[0].strip(), texts[1].strip())
                self._run(lambda: self._save_group_identity(group.id, facade, chosen))

        dialogs.form(
            self, f"Identity for {group.name}",
            ("The author of the commits you make in this group. Saved in each of its "
             "projects (their own .git/config): your global Git configuration does not "
             "change, and commits already made keep their author."),
            [("Name", current_name), ("Email", current_email)], lambda texts: check_identity(*texts),
            [("save", "Save for every project", Adw.ResponseAppearance.SUGGESTED)], save,
            dialogs.titled_list(f"Projects · {len(facade.members)}", [m.label for m in facade.members],
                                monospace=False),
            checked="save", default="save")

    async def _save_group_identity(self, group_id: str, facade: GroupRepo, identity: tuple[str, str]) -> None:
        problem = check_identity(*identity)
        if problem:
            raise ValueError(problem)
        self._groups.set_identity(group_id, identity)
        self._groups_ui.changed()  # _sync_group_mode gives the facade the new identity
        missed = []
        for member in facade.members:
            try:
                await member.repo.set_identity(*identity)
            except (GitError, ValueError):
                missed.append(member.label)
        facade.request_refresh()
        name, email = identity
        if missed:
            # Written again before the next group commit, after the usual warning (F).
            self.toast(f"{facade.name}: commits now by {name} <{email}>; not yet written in "
                       f"{summaries.join_names(missed)}")
        else:
            self.toast(f"{facade.name}: commits now by {name} <{email}> in every project")

    @staticmethod
    def _pull_target(state: RepoState | None):
        """The selected remote branch, if pulling makes sense now (else None)."""
        if state is None or state.head.detached or state.operation is not Operation.NONE:
            return None
        return next((b for b in state.remote_branches if b.name == state.compare_ref), None)

    def _fetch(self) -> None:
        """Header button: fetch only the remote of the selected remote branch; in
        group mode the group's remote in every project."""
        if self._group is not None:
            self._run(self._group_fetch(self._group, all_remotes=False))
            return
        remote = fetch_remote(self.repo.state if self.repo else None)
        if remote is not None:
            self._run_on_repo("fetch", remote)

    def _fetch_all(self) -> None:
        if self._group is not None:
            self._run(self._group_fetch(self._group, all_remotes=True))
        else:
            self._run_on_repo("fetch_all")

    async def _group_fetch(self, group: GroupRepo, all_remotes: bool) -> None:
        """Group fetch: checked in every project first (GroupRepo.fetch); a fetch
        that fails in one project is shown per project (nothing to undo: a fetch
        only updates the remote branches here)."""
        results = await group.fetch(all_remotes)
        failed = [r for r in results if r.status is repo_set.Status.FAILED]
        what = "every remote" if all_remotes else group.remote
        if not failed:
            self.toast(f"Fetched {what} in {summaries.plural(len(results), 'project')}")
            return
        dialogs.inform(self, f"Fetch failed in {summaries.join_names([r.project for r in failed])}",
                       "The other projects were fetched. Nothing else changed.",
                       dialogs.item_list([(f"{r.project}: {r.message}" if r.message else r.project, r.status.value)
                                          for r in results], monospace=False))

    async def _group_pull(self, group: GroupRepo) -> None:
        """Group pull, all or nothing (GroupRepo.pull): diverged anywhere → nothing is
        merged and the Branches page shows the group merge of the remote branch."""
        try:
            outcomes = await group.pull()
        except GroupDivergedError as exc:
            self._branches_page.show_group_merge(exc.target)
            self._stack.set_visible_child_name("branches")
            self.toast(str(exc))
            return
        self.toast(summaries.group_pull_done(f"{group.remote}/{group.branch}", outcomes))

    def _set_sync_badges(self, push: str, push_number: int, push_words: str, pull: str, pull_words: str) -> None:
        """The numbers on the Push and Pull buttons and on the Push page's switcher
        entry; the badge numbers alone say nothing to a screen reader (F19)."""
        self._push_content.set_label(push)
        self._pull_content.set_label(pull)
        branch_style.accessible_label(self._push_button, push_words)
        branch_style.accessible_label(self._pull_button, pull_words)
        self._page_push.set_badge_number(push_number)
        self._page_push.set_needs_attention(bool(push) and not push_number)  # "new": a branch to create

    def _update_group_sync(self) -> None:
        """Group mode: Fetch and Pull act on the group's remote in every project; their
        badges count every project (owner, 2026-12-08: they followed the open project
        only, so a group with commits to push showed none)."""
        group = self._group
        if group is None:
            return
        totals = summaries.group_sync_totals([(m.label, m.repo.state) for m in group.members],
                                             group.branch, group.remote)
        self._set_sync_badges(totals.push_badge, totals.ahead,
                              f"Push: {totals.push_words}" if totals.push_words else "Push",
                              str(totals.behind) if totals.behind else "",
                              f"Pull: {totals.pull_words}" if totals.pull_words else "Pull")
        remote = group.remote
        self._fetch_action.set_enabled(remote is not None)
        self._pull_action.set_enabled(remote is not None)
        if remote is not None:
            self._fetch_button.set_tooltip_text(f"Fetch {remote} in every project of {group.name}")
            self._pull_button.set_tooltip_text(
                f"Pull {remote}/{group.branch} in every project: fetch, then fast-forward only, all or nothing")
        else:
            self._fetch_button.set_tooltip_text("The projects have no remote name in common")

    async def _pull(self) -> None:
        if self._group is not None:
            await self._group_pull(self._group)
            return
        target = self._pull_target(self.repo.state if self.repo else None)
        if target is None:
            return
        try:
            incoming = await self.repo.pull(target.remote, target.branch)
        except NotFastForwardError as exc:
            # Never merge silently (CLAUDE.md §4.7): hand over to the Branches page.
            self._branches_page.show_merge(exc.target)
            self._stack.set_visible_child_name("branches")
            self.toast(f"Cannot fast-forward: your branch and {exc.target} have diverged. Merge them here.")
            return
        if incoming:
            self.toast(f"Pulled {summaries.plural(incoming, 'commit')} from {target.name}")
        else:
            self.toast(f"Already up to date with {target.name}")

    def _select_remote(self, name: str) -> None:
        """One remote selection everywhere; in group mode one choice for the whole
        group, only among the names every project has (M17)."""
        if self._group is not None:
            try:
                self._group.select_remote(name)
            except ValueError as exc:
                self.toast(str(exc))
                return
            self._group_push_page.update()
            self._update_context_band()
        elif self.repo is not None:
            self.repo.select_remote(name)

    def _on_group_push_requested(self, _page, items: list) -> None:
        """Group push (M17): one confirmation for the whole push, one section per
        project (branch → remote branch, commits, every push URL), with what needs
        attention first and marked: files that may hold secrets, new destinations,
        several push URLs, a target that is not the upstream. Then GroupRepo.push,
        where each project's checks run again right before its push."""
        group = self._group
        pushing = [i for i in items if i.will_push]
        if group is None or not pushing:
            self._group_push_page.set_busy(False)
            return
        patterns = config.current().sensitive_patterns()
        attention: list = []
        sections: list = []
        for item in pushing:
            plan = item.plan
            repo = group.member(item.label)
            known = self.settings.known_push_urls(repo.root, plan.remote)
            new = new_destinations(known, plan.urls)
            risky = sensitive_paths(plan.sent_paths, patterns) if patterns else []
            later = set(plan.history_only)
            attention += [(f"{item.label}/{p}", "H · may hold secrets" if p in later else "may hold secrets")
                          for p in risky]
            attention += [(f"{item.label}: {u}", "new push URL") for u in new]
            if plan.many_urls:
                attention.append((f"{item.label}: {plan.remote} has {len(plan.urls)} push URLs", "all of them"))
            if plan.other_branch:
                tracks = f"tracks {plan.upstream}" if plan.upstream else "has no upstream"
                attention.append((f"{item.label}: {plan.target} is not the upstream ({plan.local} {tracks})",
                                  "other branch"))
            urls = [(u, "new") if u in new else u for u in plan.urls] or ["(no URL configured)"]
            sections.append(dialogs.titled_list(f"{item.label} · {plan.local} → {item.status}", urls))
        skipped = [(i.label, i.status) for i in items if not i.will_push]
        commits = sum(i.count for i in pushing)
        parts = []
        if attention:
            parts.append(dialogs.titled_list(f"Check these first · {len(attention)}", attention))
        parts += sections
        if skipped:
            parts.append(dialogs.titled_list(f"Not pushed · {len(skipped)}", skipped, monospace=False))

        def push() -> None:
            if self._group is group:
                self._run(lambda: self._group_push(group, items))
            else:
                self._group_push_page.set_busy(False)

        # Nothing to check first: the push is the default (Enter).
        dialogs.confirm(
            self, f"Push {summaries.plural(commits, 'commit')} in {summaries.plural(len(pushing), 'project')}?",
            ("One push per project, never forced. Each is checked again right before it runs "
             "(push URLs, branch tip, remote branches): a project that changed is not pushed, "
             "the others go on."),
            ("push", f"Push to {summaries.plural(len(pushing), 'project')}"), push, dialogs.stack(*parts),
            appearance=Adw.ResponseAppearance.DESTRUCTIVE if attention else Adw.ResponseAppearance.SUGGESTED,
            default_action=not attention, on_cancel=lambda: self._group_push_page.set_busy(False))

    async def _group_push(self, group: GroupRepo, items: list) -> None:
        try:
            results = await group.push(items)
        finally:
            self._group_push_page.set_busy(False)
        by_label = {i.label: i for i in items}
        done = [r for r in results if r.status is repo_set.Status.DONE]
        failed = [r for r in results if r.status is repo_set.Status.FAILED]
        for result in done:
            # The places this push went to: a new one is confirmed next time.
            plan = by_label[result.project].plan
            self.settings.set_known_push_urls(group.member(result.project).root, plan.remote, plan.urls)
        if not failed:
            self._mark_outcome("pushed")
            self.toast(f"Pushed {summaries.join_names([r.project for r in done])}")
            return
        self._mark_outcome("failed")
        # Retry lists every project again and asks again before pushing anything.
        dialogs.project_results(
            self, "The group push did not finish",
            (f"Pushed: {summaries.join_names([r.project for r in done]) or 'no project'}. Not pushed: "
             f"{summaries.join_names([r.project for r in failed])}. Nothing was undone. Retry "
             "lists every project again and asks before pushing what is left."),
            [(f"{r.project}: {r.message}", r.status.value) for r in results],
            lambda: self._group is group and self._group_push_page.request_push())

    def _on_push_requested(self, _page, plan: PushPlan, count: int) -> None:
        """Push from the Push page. First the sensitive files check on every path
        inside the commits (CLAUDE.md §4.5), then the push confirmation if needed."""
        patterns = config.current().sensitive_patterns()
        risky = sensitive_paths(plan.sent_paths, patterns) if patterns is not None else []
        if not risky:
            self._check_destinations(plan, count)
            return
        later = set(plan.history_only)
        # Every file, H files marked (M9): deleted again, but inside the commits.
        shown = [(p, "H · inside the commits") if p in later else p for p in risky]
        dialogs.confirm(
            self, "The commits contain files that may hold secrets",
            (f"{summaries.plural(len(risky), 'file')} inside the commits to push "
             f"{'has' if len(risky) == 1 else 'have'} a name often used for passwords or keys. "
             f"The push sends {'its' if len(risky) == 1 else 'their'} content to {plan.remote}, "
             "also for files that a later commit deletes."),
            ("push", "Push anyway"), lambda: self._check_destinations(plan, count),
            dialogs.item_list(shown), dialogs.explanation(
                "Names are checked against safety.sensitive_patterns in the configuration file "
                "(.env, SSH keys, *.pem, *.key, …).", "Details"),
            on_cancel=lambda: self._push_page.set_busy(False))

    def _check_destinations(self, plan: PushPlan, count: int) -> None:
        """A push URL that the last push from gitcc to this remote did not have
        (changed outside gitcc: a hand edit, another program) is confirmed first,
        naming the old and the new places (push_plan.new_destinations)."""
        known = self.settings.known_push_urls(self.repo.root, plan.remote) if self.repo else None
        new = new_destinations(known, plan.urls)
        if not new:
            self._confirm_push(plan, count)
            return
        dialogs.confirm(
            self, f"{plan.remote} points somewhere new",
            (f"Since your last push from gitcc, the push URLs of {plan.remote} changed. If "
             "you did not change them yourself, someone or something else did: check "
             "before sending anything there."),
            ("push", "Push to the new URLs"), lambda: self._confirm_push(plan, count),
            dialogs.titled_list("This push would go to", [(u, "new") if u in new else u for u in plan.urls]),
            dialogs.titled_list("Your last push went to", list(known or ()) or ["(none)"]),
            on_cancel=lambda: self._push_page.set_busy(False))

    def _confirm_push(self, plan: PushPlan, count: int) -> None:
        """Pushing into a branch that is not the upstream, or to a remote with several
        push URLs, needs a confirmation naming exactly what happens, with every push
        URL (CLAUDE.md §3)."""
        if not plan.needs_confirmation:
            self._run(lambda: self._push(plan, count))
            return
        commits = summaries.plural(count, "commit")
        parts = []
        if plan.other_branch:
            tracks = f"it tracks {plan.upstream}" if plan.upstream else "it has no upstream"
            parts.append(f"{plan.target} is not the upstream of {plan.local} ({tracks}).")
        what = (f"This adds {commits} from {plan.local} to the branch {plan.remote_branch}"
                if plan.exists else f"This creates the branch {plan.remote_branch} with {commits} from {plan.local}")
        if plan.many_urls:
            parts.append(f"{what} on {plan.remote}, which has {len(plan.urls)} push URLs. Git sends to them "
                         "one after the other; if one fails, the ones before it already have the commits:")
        else:
            parts.append(f"{what} on {plan.remote}:")
        dialogs.confirm(
            self, f"Push to {plan.target}?", " ".join(parts),
            ("push", f"Push to {plan.target}"), lambda: self._run(lambda: self._push(plan, count)),
            dialogs.item_list(list(plan.urls) or ["(no URL configured)"]),
            on_cancel=lambda: self._push_page.set_busy(False))

    async def _push(self, plan: PushPlan, count: int) -> None:
        if not self.repo:
            self._push_page.set_busy(False)
            return
        try:
            # The URLs and the commit shown are checked again right before pushing
            # (CLAUDE.md §3, data-flow guarantee).
            await self.repo.push(plan.local, plan.remote, plan.remote_branch, plan.set_upstream,
                                 expected_urls=plan.urls, expected_tip=plan.tip,
                                 expected_remote_refs=plan.remote_refs)
        except PushChangedError as exc:
            self.repo.request_refresh()  # the page lists the commits and URLs as they are now
            body = str(exc)
            if exc.urls:
                self._push_page.show_changed_urls(plan.remote, exc.urls)
                body += f"\n\nPush URLs of {plan.remote} now:\n" + "\n".join(f"• {u}" for u in exc.urls)
            self._mark_outcome("failed")
            dialogs.inform(self, "Nothing was pushed", body)
            return
        except GitError as exc:
            if not plan.many_urls:
                raise
            # Audit M10: with several push URLs git sends to each in turn; the ones
            # before the failure already have the commits. Said, not hidden.
            self.repo.request_refresh()
            self._mark_outcome("failed")
            dialogs.inform(self, f"Push to {plan.remote} failed part way",
                           (f"Git sends to the push URLs of {plan.remote} one after the other. The URLs before "
                            "the one that failed already have the commits; Git's message below names the one "
                            "that failed."),
                           dialogs.item_list(list(plan.urls)), dialogs.monospace_text(str(exc)))
            return
        finally:
            self._push_page.set_busy(False)
        # The places this push went to: a new one is confirmed next time.
        if self.repo:
            self.settings.set_known_push_urls(self.repo.root, plan.remote, plan.urls)
        self._mark_outcome("pushed")
        if count == 0:
            self.toast(f"Created {plan.target}")
        else:
            self.toast(f"Pushed {summaries.plural(count, 'commit')} to {plan.target}")

    def _on_merge_requested(self, _page, source: str, strategy: Strategy, conflicts: tuple,
                            incoming: int) -> None:
        """Merge from the Branches page (always left → right, into the current branch).
        Asks first when conflicts are predicted (listing the files, CLAUDE.md §3) and
        always when the current branch is protected (`safety.protected_branches`)."""
        current = self.repo.state.head.head if self.repo and self.repo.state else None
        protected = into_protected(current, config.current()["safety.protected_branches"])
        if not conflicts and not protected:
            self._run(lambda: self._merge(source, strategy))
            return
        current = current or "your branch"
        commits = summaries.plural(incoming, "commit")
        if conflicts:
            heading = "Merge with conflicts?"
            body = (f"Merging {source} into {current} will stop with conflicts in "
                    f"{summaries.plural(len(conflicts), 'file')}. You then resolve "
                    "them in your editor, or abort the merge.")
        else:
            heading = f"Merge into {current}?"
            body = (f"{current} is a protected branch (safety.protected_branches): this brings "
                    f"{commits} from {source} into it. Others who use {current} get them with "
                    "their next pull once you push.")
        dialogs.confirm(
            self, heading, body, ("merge", "Merge anyway" if conflicts else f"Merge into {current}"),
            lambda: self._run(lambda: self._merge(source, strategy)),
            dialogs.note(summaries.protected_note(current), warning=True)
            if conflicts and protected else None,
            dialogs.item_list(list(conflicts)) if conflicts else None,
            on_cancel=lambda: self._branches_page.set_busy(False))

    async def _merge(self, source: str, strategy: Strategy) -> None:
        if not self.repo:
            self._branches_page.set_busy(False)
            return
        repo = self.repo
        current = repo.state.head.head if repo.state else "your branch"
        try:
            before = (await repo.head_commit())[0]  # for the toast: what the merge brought
            done = await repo.merge(source, strategy)
        finally:
            self._branches_page.set_busy(False)
        if not done:
            self.toast("The merge stopped with conflicts. Resolve them in your editor.")
            if strategy is Strategy.SQUASH:
                self._stack.set_visible_child_name("commit")  # no merge state for squash
        elif strategy is Strategy.SQUASH:
            self.toast(f"Changes from {source} are staged. Write the commit message and commit.")
            self._stack.set_visible_child_name("commit")
        else:
            # What the branch got, and what is left to push (owner, 2026-12-04).
            outcome = await repo.merge_outcome(before)
            state = await repo.refresh()
            text = summaries.merge_done(current, source, outcome.brought, outcome.merge_commit,
                                        state.compare_ahead, state.compare_ref)
            if state.compare_ref and state.compare_ahead:
                self.toast(text, "Review and push", "win.show-push")
            else:
                self.toast(text)

    def _on_overwrite_requested(self, _page, source: str) -> None:
        self._run(lambda: self._confirm_overwrite(source))

    async def _confirm_overwrite(self, source: str) -> None:
        """"Overwrite <branch> with <its remote branch>" (owner, 2026-12-03: the remote
        decides). Everything thrown away is listed first: the commits only the branch
        has, its uncommitted changes, the untracked files replaced; always confirmed,
        destructive, default Cancel. Repo.overwrite checks the ids again."""
        repo = self.repo
        if repo is None:
            self._branches_page.set_busy(False)
            return
        try:
            plan = await repo.overwrite_plan(source)
        except BaseException:
            self._branches_page.set_busy(False)
            raise
        commits = [f"{c.short} {c.summary}" for c in plan.lost_commits]
        if plan.lost_truncated:
            commits.append(f"(and older ones: more than {len(plan.lost_commits)})")

        def overwrite() -> None:
            if self.repo is repo:
                self._run(lambda: self._overwrite(repo, plan))
            else:
                self._branches_page.set_busy(False)

        dialogs.confirm(
            self, f"Overwrite {plan.branch} with {source}?",
            (f"{plan.branch} will be exactly {source} (commit {plan.source_oid[:7]}): its files "
             f"too (git reset --hard). Nothing is merged and nothing is pushed. Other untracked "
             "and ignored files stay."),
            ("overwrite", f"Overwrite {plan.branch}"), overwrite,
            dialogs.titled_list(f"Commits only on {plan.branch}, no longer on it · {len(plan.lost_commits)}",
                                commits) if commits else None,
            dialogs.note(summaries.reflog_note()) if commits else None,
            dialogs.titled_list(f"Uncommitted changes, lost for good · {len(plan.dirty)}", list(plan.dirty))
            if plan.dirty else None,
            dialogs.titled_list(f"Untracked files replaced by {source}'s version · {len(plan.replaced)}",
                                list(plan.replaced)) if plan.replaced else None,
            dialogs.note(f"{plan.branch} only moves forward: nothing of yours is thrown away.")
            if not (commits or plan.dirty or plan.replaced) else None,
            on_cancel=lambda: self._branches_page.set_busy(False))

    async def _overwrite(self, repo: Repo, plan) -> None:
        try:
            await repo.overwrite(plan)
        finally:
            self._branches_page.set_busy(False)
        self.toast(f"{plan.branch} is now exactly {plan.source}")

    # Cherry-pick has no UI until its own view (revised Branches page, 2026-12-03); a
    # cherry-pick started in a terminal still shows its in-progress view, with Continue.

    async def _continue_cherry_pick(self) -> None:
        if not self.repo:
            return
        if await self.repo.continue_cherry_pick():
            self.toast("Cherry-pick completed")
        else:
            self.toast("The cherry-pick stopped again with conflicts, at a later commit.")

    def _confirm_abort(self, operation: Operation) -> None:
        """Abort a merge or cherry-pick that stopped on conflicts, after saying
        exactly what is thrown away."""
        current = self.repo.state.head.head if self.repo and self.repo.state else "the branch"
        if operation is Operation.CHERRY_PICK:
            name, command = "cherry-pick", "git cherry-pick --abort"
            what = ("The commits copied so far by this cherry-pick and your conflict resolutions "
                    "are thrown away")
        else:
            name, command = "merge", "git merge --abort"
            what = "All changes made by the merge are thrown away, including conflict resolutions"
        dialogs.confirm(self, f"Abort the {name}?",
                        f"{what}, and {current} goes back to how it was before the {name} ({command}).",
                        ("abort", f"Abort {name}"),
                        lambda: self.repo and self._run(lambda: self._abort(operation)))

    async def _abort(self, operation: Operation) -> None:
        if operation is Operation.CHERRY_PICK:
            await self.repo.abort_cherry_pick()
            self.toast("Cherry-pick aborted")
        else:
            await self.repo.abort_merge()
            self.toast("Merge aborted")

    def _run_on_repo(self, method: str, *args) -> None:
        """Run a Repo action from a page signal (ignored when no repository is open)."""
        if self.repo:
            repo = self.repo
            self._run(lambda: getattr(repo, method)(*args))

    def _run_on_target(self, method: str, *args) -> None:
        """Stage or unstage on the Commit page, on the group (group mode) or the open
        repository: ticks, queued one after the other (ActionKind.STAGING)."""
        target = self._commit_target()
        if target is not None:
            self._run(lambda: getattr(target, method)(*args), ActionKind.STAGING)

    def _on_compare_changed(self, _bar, ref: str) -> None:
        if self.repo:
            self.repo.set_compare_ref(ref or None)

    def _choose_folder(self) -> None:
        self._close_sidebar_overlay()
        start = self.repo.root.parent if self.repo else None
        dialogs.choose_folder(self, "Open repository", start, self.open_repository)

    def _confirm_clear_history(self) -> None:
        where = self.repo.name if self.repo else "the global history"

        def clear() -> None:
            self._history.clear()
            self._console.load_history([])
            self.toast("Command history cleared")

        dialogs.confirm(self, "Clear command history?",
                        f"All saved commands of {where} will be deleted. This cannot be undone.",
                        ("clear", "Clear history"), clear)

    # -- configuration file (CLAUDE.md §4.12) -----------------------------------------

    def _open_config(self) -> None:
        path = config.config_path()
        config.write_template(path)  # deleted since the start: write the template again
        system.open_path(self, path, self.toast)

    def _reload_config(self) -> None:
        """Apply config.toml without restarting. Limits and thresholds are read when
        used; what is already on screen is updated here."""
        problems = config.reload()
        branch_style.refresh()
        self._apply_sidebar_width()
        self._console.apply_config()
        self._branch_bar.apply_config()
        self._update_recent_menu()  # also redraws the group dots
        if problems or self._groups.unknown_colors(config.current().group_palette()):
            self.report_config_problems(problems)
        else:
            self.toast("Configuration reloaded")

    def report_config_problems(self, problems: list[config.Problem]) -> None:
        """One toast naming the keys; the details in a dialog on click. Groups whose
        color is not in [colors.groups] are reported here too (CLAUDE.md §4.13)."""
        problems = [*problems, *self._groups.unknown_colors(config.current().group_palette())]
        if not problems:
            return
        keys = ", ".join(dict.fromkeys(p.key for p in problems))
        self.toast(f"Problems in config.toml: {keys}", "Details", on_click=lambda: self._show_config_problems(problems))

    def _show_config_problems(self, problems: list[config.Problem]) -> None:
        listing = "\n".join(f"• {p}" for p in problems)
        dialogs.confirm(
            self, "Problems in the configuration file",
            (f"{config.config_path()}\n\n{listing}\n\n"
             "Fix the file, then use Menu → Reload configuration."),
            ("open", "Open file"), self._open_config,
            appearance=Adw.ResponseAppearance.DEFAULT, default_action=True, cancel_label="Close")

    def _show_about(self) -> None:
        about = Adw.AboutDialog(
            application_name=APP_NAME,
            application_icon="folder-symbolic",
            version="0.1.0",
            comments="A lightweight Git client that acts on folders, not just files.",
            license_type=Gtk.License.GPL_3_0,
        )
        about.present(self)

    # =========================================================================
    # Console, history, window state
    # =========================================================================

    def _on_command_started(self, _runner, record: CommandRecord) -> None:
        if record.category is Category.ACTION:
            self._running_actions += 1
            self._update_spinner()

    def _update_spinner(self) -> None:
        # The whole action while the strip shows it (no flicker between its
        # commands); else any git action (e.g. a clone on the Init page).
        busy = self._busy_shown or self._running_actions > 0
        self._spinner.set_visible(busy)
        self._spinner.set_spinning(busy)

    def _on_command_finished(self, _runner, record: CommandRecord) -> None:
        # Only actions are persisted: queries run on every refresh and would push
        # the user's real commands out of the history.
        if record.category is Category.ACTION:
            self._running_actions = max(0, self._running_actions - 1)
            self._update_spinner()
            # The open repository's history; a group project's own history for commands
            # run in it (group mode); else (Init page) the global history.
            cwd = Path(record.cwd)
            if self.repo is not None and cwd.is_relative_to(self.repo.root):
                history = self._history
            else:
                project = next((r for root, r in self._group_repos.items() if cwd.is_relative_to(root)), None)
                history = (CommandHistory(project_history_path(project.git_common_dir)) if project
                           else self._global_history)
            self._append_history(history, [record])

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

    # =========================================================================
    # Helpers
    # =========================================================================

    def toast(self, message: str, button: str | None = None, action: str | None = None,
              on_click: Callable[[], object] | None = None, timeout: int | None = None) -> None:
        """A result, said in a toast (the text is never markup). With `button`: it
        stays 10 s and its button runs the window action `action` ("win.page::commit"
        with a target) or `on_click`."""
        toast = Adw.Toast(title=GLib.markup_escape_text(message), timeout=timeout or (10 if button else 5))
        if button:
            toast.set_button_label(button)
            if action:
                toast.set_detailed_action_name(action)
            if on_click is not None:
                toast.connect("button-clicked", lambda *_: on_click())
        self._toasts.add_toast(toast)

    def _show_error(self, title: str, explanation: str | None, git_message: str) -> None:
        """A git error in full, with "Show in console" (dialogs.git_error)."""
        dialogs.git_error(self, title, explanation, git_message,
                          on_console=lambda: self._console.set_property("expanded", True))

    def _report_git_error(self, exc: GitError) -> None:
        """A git error from a page that runs its own tasks (Init): shown as every other
        one, with plain words at once or a toast with Details."""
        title = summaries.failure_title(exc.result.argv)
        if exc.explanation:
            self._show_error(title, exc.explanation, str(exc))
        else:
            self._toast_error(title, None, str(exc))

    def _toast_error(self, title: str, explanation: str | None, git_message: str) -> None:
        """A failure without plain words for it: a toast that names the action, with
        Details for git's whole message (instead of 5 seconds of its first line)."""
        self.toast(title, "Details", on_click=lambda: self._show_error(title, explanation, git_message), timeout=8)

    def _run(self, work, kind: ActionKind = ActionKind.ACTION) -> None:
        """Run a coroutine from a signal handler; report its errors.

        `work` is a coroutine, or a function returning one: then a lock error
        offers "Retry", which runs it again. One action at a time (owner,
        2026-12-09; widgets/action_gate.py): while one runs, another is refused
        with a toast (never queued: it could act on a state the user has not
        seen); ticks (`STAGING`) run one after the other.
        """
        if not self._gate.may_start(kind):
            if not callable(work):
                work.close()  # never started: no "never awaited" warning
            self._release_refused_pages()
            self.toast(WAIT_TEXT)
            if (target := self._commit_target()) is not None:
                target.request_refresh()  # ticks and dropdowns go back to how things are
            if self._group is not None:
                self._group_dropdowns_back()
            return
        retry = work if callable(work) else None
        if not self._gate.busy:
            self._owner_pages = {name for name, busy, _release in self._waiting_pages() if busy}
        self._gate.start(kind)
        self._busy_changed()
        task = background.start(self._whole_action(work() if retry else work, kind))  # held until done
        task.add_done_callback(lambda t: self._task_done(t, retry, kind))

    def _waiting_pages(self) -> tuple:
        """(name, busy, release) of the pages that turn themselves busy on a click and
        wait for the window to release them (Push, group Push, Branches, group
        Branches)."""
        branches = self._branches_page
        return (("push", self._push_page.busy, lambda: self._push_page.set_busy(False)),
                ("group push", self._group_push_page.busy, lambda: self._group_push_page.set_busy(False)),
                ("branches", branches.busy, lambda: branches.set_busy(False)),
                ("group branches", branches.group_busy, lambda: branches.set_group_busy(False)))

    def _release_refused_pages(self) -> None:
        """A refused click must not leave its page waiting: release the pages that
        turned busy after the running action began (its own page stays as it is)."""
        for name, busy, release in self._waiting_pages():
            if busy and name not in self._owner_pages:
                release()

    async def _whole_action(self, coro, kind: ActionKind):
        """The action, then the refreshes it asked for: it ends when the pages show
        its result. Ticks wait for the tick before them (one `git add` at a time)."""
        try:
            if kind is ActionKind.STAGING:
                before, mine = self._staging_tail, asyncio.get_running_loop().create_future()
                self._staging_tail = mine
                try:
                    if before is not None:
                        await asyncio.wait({before})
                    return await coro
                finally:
                    mine.set_result(None)
                    if self._staging_tail is mine:
                        self._staging_tail = None
            return await coro
        finally:
            if kind is not ActionKind.QUIET:
                await self._settled()

    async def _settled(self) -> None:
        """Every refresh of the open repository, the group and its projects done; at
        most SETTLE_MAX_S, so refreshes that keep asking for more can never leave
        gitcc refusing every click."""
        async def every() -> None:
            targets = [t for t in (self.repo, self._group, *self._group_repos.values()) if t is not None]
            for target in dict.fromkeys(targets):  # once each, in order
                await target.settled()
        try:
            await asyncio.wait_for(every(), SETTLE_MAX_S)
        except TimeoutError:
            pass  # the refreshes go on; the pages follow when they end

    def _busy_changed(self) -> None:
        """The strip's band and the spinner after SHOW_AFTER_MS of work (quick
        actions do not flicker); stopped as soon as nothing runs."""
        if self._gate.busy:
            if not self._busy_shown and not self._busy_timer:
                self._busy_timer = GLib.timeout_add(SHOW_AFTER_MS, self._show_busy)
            return
        if self._busy_timer:
            GLib.source_remove(self._busy_timer)
            self._busy_timer = 0
        if self._busy_shown:
            self._busy_shown = False
            self._strip.stop_band()
            self._update_spinner()

    def _show_busy(self) -> bool:
        self._busy_timer = 0
        if self._gate.busy:
            self._busy_shown = True
            self._strip.start_band()
            self._update_spinner()
        return GLib.SOURCE_REMOVE

    def _mark_outcome(self, outcome: str) -> None:
        """For actions that report their own failure ("Nothing was pushed") or that
        reached the remote: "failed" or "pushed" (the strip's end, _end_action)."""
        self._outcome = outcome

    def _end_action(self, kind: ActionKind, failed: bool) -> None:
        """The gate counts the action out; the strip says how it ended: a flash in
        the warning color on failure, a sweep after a band that was shown or after
        a push (in the remote's color)."""
        shown = self._busy_shown
        self._gate.finish(kind)
        self._busy_changed()
        if kind is ActionKind.QUIET:
            return  # gitcc's own checks: their problems are reported where they occur
        if kind is ActionKind.STAGING:
            if failed:
                self._strip.fail()
            return
        outcome, self._outcome = self._outcome, None
        if failed or outcome == "failed":
            self._strip.fail()
        elif outcome == "pushed":
            self._strip.arrive(toward_remote=True)
        elif shown and not self._gate.busy:
            self._strip.arrive()

    def _task_done(self, task: asyncio.Future, retry=None, kind: ActionKind = ActionKind.ACTION) -> None:
        failed = task.cancelled() or task.exception() is not None
        self._end_action(kind, failed)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is None:
            return
        if isinstance(exc, GitError):
            title = summaries.failure_title(exc.result.argv)
            if exc.is_lock_error:
                self._show_lock_error(exc, retry)
            elif exc.explanation:
                # Plain words exist: the user has to act on it, show it at once.
                self._show_error(title, exc.explanation, str(exc))
            else:
                self._toast_error(title, None, str(exc))
        elif isinstance(exc, GroupUndoneError):
            self._show_group_undone(exc)  # a group action undone: say where and what
        elif isinstance(exc, ValueError):
            # Validation messages are written for the user; one naming several
            # projects, or a long one, in a dialog (audit M10: a toast cuts it).
            parts = summaries.refusal_dialog(str(exc))
            if parts is None:
                self.toast(str(exc))
            else:
                heading, body, items = parts
                dialogs.inform(self, heading, body, dialogs.item_list(items, monospace=False) if items else None)
        else:
            report_unexpected(exc)
            self.toast(f"Unexpected error: {exc}")

    def _show_lock_error(self, exc: GitError, retry) -> None:
        """CLAUDE.md §4.10: explain, offer Retry, never delete the lock file. An old
        lock (> safety.stale_lock_minutes) is probably left over from a crash: show
        where it is."""
        body = "Another Git process is using this repository. Wait for it to finish, then retry."
        path = exc.lock_path
        if path:
            try:
                age = time.time() - Path(path).stat().st_mtime
            except OSError:
                age = 0
            if age > config.current()["safety.stale_lock_minutes"] * 60:
                body += (f"\n\nThe lock file {path} is {int(age // 60)} minutes old. If no Git "
                         "process is running (also check terminals and editors), it was left "
                         "behind by a crash and you can delete it yourself.")
        if retry is None:
            dialogs.inform(self, "Repository is busy", body)
        else:
            dialogs.confirm(self, "Repository is busy", body, ("retry", "Retry"), lambda: self._run(retry),
                            appearance=Adw.ResponseAppearance.SUGGESTED, default_action=True,
                            cancel_label="Close")