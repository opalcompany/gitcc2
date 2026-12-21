"""Workspace page (M27, full spec §9 "M27 Workspace", approved 2026-12-13/14): the
Commit and Files pages joined. See CLAUDE.md §4.4.

Left, top to bottom: filters (full spec §9 "Commit page filters", M20, and "All
files", M27 W1): by name and by kind (each with its color and symbol; every file is
in one kind, so with all on nothing is invisible; Deleted earlier too); the tree
(rows colored by kind; checkbox = staged state; always folders; Expand all /
Collapse all); "Will be committed" (every staged file, never filtered, a tree too;
unticking unstages); the commit message box.
Right: the file panel (file_panel.py): Changes (the diff of the selected file or
folder, reloaded after every refresh; the diff view ignores identical content, so
this never flickers) · Content · Versions · History, with Use this version and
Open commit.

With a filter hiding changes, a folder stands for the files shown: staging,
unstaging and its diff take only those. Filters are not remembered between runs.

Row context menu: Stage, Unstage, Discard changes…, Ignore…, Show history, Open in
Files, Copy path; on an ignored file: Stage anyway…, Open the rule's file.

Group mode (full spec §9, mockup M16): the repository is a `GroupRepo`; each project
is a top-level folder of the tree, the header and the totals speak per project, and
the button commits in every project with staged files; a file's tabs run in its
project's own Repo (FilePanel._target).
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from gi.repository import Adw, Gio, GLib, GObject, Gtk

from gitcc import system
from gitcc.git.group_repo import TRAILER, GroupRepo, per_project
from gitcc.git.models import FileChange, Operation, RepoState
from gitcc.git.repo import Repo
from gitcc.git.runner import GitError, explain
from gitcc.git.sensitive import is_folder_pathspec
from gitcc.widgets import background, layout, summaries
from gitcc.widgets.branch_style import panel
from gitcc.widgets.change_tree import CheckState, TreeItem, build_tree, diff_paths, files_under
from gitcc.widgets.change_tree_view import ChangeTreeView
from gitcc.widgets.commit_filter import BOXES, DELETED_BOX, Filter, name_matches
from gitcc.widgets.even_split import even_split
from gitcc.widgets.file_panel import FilePanel
from gitcc.widgets.file_tabs import HISTORY
from gitcc.widgets.filter_bar import FilterBar, filter_section
from gitcc.widgets.kind_files import KindFiles
from gitcc.widgets.status_stack import LOADING_DELAY_MS  # a spinner only when reading takes longer (F7)
from gitcc.widgets.type_pills import fill_type_pills, type_pills_box
from gitcc.widgets.zoom_control import ZoomControl

SUMMARY_WARNING = 72  # customary maximum length of the first line
BOXES_HERE = (*BOXES, DELETED_BOX)  # every kind of file, Deleted earlier too (M27)

# Context menu entries per kind of row (ChangeTreeView menu_enabled).
_FOR_CHANGES = {"stage", "unstage", "discard", "ignore", "history", "open", "copy"}
_FOR_IGNORED = {"stage-anyway", "open-rule", "open", "copy"}
_FOR_UNCHANGED = {"ignore", "history", "open", "copy"}
_FOR_DELETED = {"history", "copy"}  # deleted earlier: nothing on disk to open


def _inside(path: str, folder: str) -> bool:
    """`folder` is a pathspec of the tree: "src/" or "." for the root."""
    return folder == "." or path.startswith(folder)

_BLOCKING_OPERATIONS = {
    Operation.REBASE: "A rebase is in progress: finish or abort it in the terminal.",
    # Its Continue commits the resolved change (with the original message).
    Operation.CHERRY_PICK: ("A cherry-pick is in progress: tick the resolved files here, "
                            "then press Continue on the Branches page."),
    Operation.REVERT: "A revert is in progress: finish or abort it in the terminal.",
}


class WorkspacePage(Adw.Bin):
    __gtype_name__ = "GitccWorkspacePage"

    __gsignals__ = {
        "stage-requested": (GObject.SignalFlags.RUN_FIRST, None, (object,)),  # list[str]
        "unstage-requested": (GObject.SignalFlags.RUN_FIRST, None, (object,)),  # list[str]
        "commit-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, bool)),  # message, amend
        "ignore-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, bool)),  # path, is folder
        "discard-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, bool)),
        "stage-ignored-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, str)),  # path, its rule
        # (path, source, its name): "Use this version…" of the file panel (the window
        # asks and runs it)
        "use-version-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, str, str)),
        "toast": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self):
        super().__init__()
        self._state: RepoState | None = None
        self._repo: Repo | GroupRepo | None = None
        self._group: GroupRepo | None = None  # group mode
        self._changes: list = []  # entries currently shown in the tree (filtered)
        self._status_changes: list[FileChange] = []  # every change of the status
        self._filter = Filter()
        self._projects: set[str] | None = None  # group mode: the window's project filter
        self._extra = KindFiles(self._render_trees, lambda text: self.emit("toast", text))
        self._selected: TreeItem | None = None
        self._selected_staged = False  # the selection is in "Will be committed"
        self._reveal: str | None = None  # "Show in Workspace": selected once the tree has it
        self._diff_token = 0
        self._amend_message: str | None = None  # message loaded by "Amend"
        self._merge_offered = False  # git's merge message was put in the box for this merge
        self._busy = False  # a commit is running

        # -- left: filters, the tree, "Will be committed" -----------------------------
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        header = Gtk.Box(spacing=6, margin_start=layout.GAP, margin_end=layout.INNER,
                         margin_top=layout.INNER, margin_bottom=layout.INNER)
        self._tree_title = Gtk.Label(label="Changes", xalign=0, hexpand=True)
        self._tree_title.add_css_class("heading")
        header.append(self._tree_title)
        self._tree = ChangeTreeView(menu=[
            ("Stage", "stage"), ("Unstage", "unstage"), None,
            ("Discard changes…", "discard"), ("Ignore…", "ignore"), None,
            ("Stage anyway…", "stage-anyway"), ("Open the rule's file", "open-rule"), None,
            ("Show history", "history"), ("Open in Files", "open"), ("Copy path", "copy"),
        ], menu_enabled=self._menu_enabled, kind_colors=True)
        for button in self._tree.expand_buttons():
            header.append(button)
        header.append(ZoomControl(self._tree, "Changes"))  # owner, 2026-12-19
        left.append(header)
        # The Filters section spans both panels, above them (owner, 2026-12-08).
        self._filter_bar = FilterBar(Filter(), BOXES_HERE)
        self._filter_bar.connect("changed", self._on_filter_changed)

        self._tree.connect("stage-requested", lambda _t, p: self.emit("stage-requested", p))
        self._tree.connect("unstage-requested", lambda _t, p: self._unstage(p))
        self._tree.connect("selection-changed", self._on_selection_changed)
        self._tree.connect("row-action", self._on_row_action)

        self._staged_tree = ChangeTreeView(empty_title="Nothing staged yet",
                                           empty_description="Tick files above to commit them.")
        self._staged_tree.connect("unstage-requested", lambda _t, p: self.emit("unstage-requested", p))
        self._staged_tree.connect("stage-requested", lambda _t, p: self.emit("stage-requested", p))
        self._staged_tree.connect("selection-changed", self._on_selection_changed)
        self._lower = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL, start_child=self._tree,
                                end_child=self._build_staged_panel(), resize_end_child=False,
                                shrink_start_child=False, shrink_end_child=False, vexpand=True)
        left.append(self._lower)
        left.append(Gtk.Separator())
        left.append(self._build_commit_box())

        actions = Gio.SimpleActionGroup()
        # The tree's empty state ("No file matches the filter") offers Clear too.
        clear = Gio.SimpleAction.new("clear-filter", None)
        clear.connect("activate", lambda *_: self._filter_bar.clear())
        actions.add_action(clear)
        self.insert_action_group("commit", actions)

        # -- right: the file panel (Changes · Content · Versions · History) -------------
        self._panel = FilePanel(changes=True)
        self._panel.connect("toast", lambda _p, text: self.emit("toast", text))
        self._panel.connect("use-version-requested",
                            lambda _p, path, source, where: self.emit("use-version-requested", path, source, where))
        self._diff = self._panel.diff

        self._paned = paned = Gtk.Paned(
            start_child=panel(left, start=0, end=layout.INNER),
            end_child=panel(self._panel, start=layout.INNER, end=0),
            position=420,
            shrink_start_child=False,
            shrink_end_child=False,
            margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
            margin_bottom=layout.INNER, vexpand=True,
        )
        even_split(paned)  # half and half at the start (owner, 2026-12-19); 420 until then
        # No header of its own (owner, 2026-12-15): "Committing to [branch] 6 changed ·
        # 2 staged" repeated the context band's sentence; the counts are in the
        # tree's and "Will be committed"'s titles and the Filters grid, per project
        # on the tree's root rows, a detached HEAD in its banner.
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        filters = filter_section(self._filter_bar)
        filters.set_margin_top(layout.GAP)
        page.append(filters)
        page.append(paned)
        self.set_child(page)
        self._loading_timer = 0

        # Ctrl/⌘+Enter commits, also while typing the message (capture phase: the text
        # view would otherwise take the key press as a new line).
        shortcuts = Gtk.ShortcutController(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        for trigger in ("<Primary>Return", "<Primary>KP_Enter"):
            shortcuts.add_shortcut(Gtk.Shortcut(
                trigger=Gtk.ShortcutTrigger.parse_string(trigger),
                action=Gtk.CallbackAction.new(lambda *_: self._on_commit_clicked() or True),
            ))
        self.add_controller(shortcuts)

    def _build_commit_box(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                      margin_start=12, margin_end=12, margin_top=8, margin_bottom=12)

        top = Gtk.Box(spacing=8)
        label = Gtk.Label(label="Commit message", xalign=0, hexpand=True)
        label.add_css_class("caption-heading")
        top.append(label)
        # Above the customary length: warning icon too, not color alone (F20).
        self._summary_warn = Gtk.Image(icon_name="dialog-warning-symbolic", visible=False,
                                       css_classes=["warning"])
        self._summary_warn.update_property(
            [Gtk.AccessibleProperty.LABEL], [f"Summary longer than {SUMMARY_WARNING} characters"])
        top.append(self._summary_warn)
        self._summary_count = Gtk.Label()
        self._summary_count.add_css_class("caption")
        self._summary_count.add_css_class("numeric")
        self._summary_count.set_tooltip_text(
            f"Length of the summary (first line). Up to {SUMMARY_WARNING} is customary."
        )
        top.append(self._summary_count)
        box.append(top)

        self._message = Gtk.TextView(
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
            accepts_tab=False,
            top_margin=6, bottom_margin=6, left_margin=6, right_margin=6,
        )
        self._message.set_tooltip_text("First line: short summary. Then an empty line and details.")
        self._message.get_buffer().connect("changed", lambda *_: self._update_commit_box())
        scroller = Gtk.ScrolledWindow(child=self._message, min_content_height=90, max_content_height=200,
                                      propagate_natural_height=True)
        box.append(Gtk.Frame(child=scroller))

        # Group mode (M16): where the commit goes, said before it happens.
        self._group_line = Gtk.Label(xalign=0, wrap=True, visible=False, css_classes=["caption"])
        box.append(self._group_line)

        bottom = Gtk.Box(spacing=8)
        self._amend = Gtk.CheckButton(label="Amend last commit", hexpand=True)
        self._amend.set_tooltip_text("Replace the last commit (only offered while it is not pushed)")
        self._amend.connect("toggled", self._on_amend_toggled)
        bottom.append(self._amend)
        self._commit_button = Gtk.Button(label="Commit")
        self._commit_button.add_css_class("suggested-action")
        self._commit_button.set_tooltip_text(f"Commit ({system.primary_key_label()}+Enter)")
        self._commit_button.connect("clicked", lambda *_: self._on_commit_clicked())
        bottom.append(self._commit_button)
        box.append(bottom)

        reason_row = Gtk.Box(spacing=8)
        self._reason = Gtk.Label(xalign=0, wrap=True, hexpand=True)
        self._reason.add_css_class("caption")
        self._reason.add_css_class("dim-label")
        reason_row.append(self._reason)
        # Missing identity (F12, M4): the fix is one click away.
        self._identity_button = Gtk.Button(label="Set identity…", action_name="win.edit-identity",
                                           valign=Gtk.Align.CENTER, visible=False)
        reason_row.append(self._identity_button)
        box.append(reason_row)
        return box

    def _build_staged_panel(self) -> Gtk.Widget:
        """"Will be committed" (owner's idea, 2026-12-04): every staged file, never
        filtered, in its folders; small, resizable, collapsible to its header."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(Gtk.Separator())
        header = Gtk.Box(spacing=6, margin_start=layout.GAP, margin_end=layout.INNER,
                         margin_top=layout.INNER, margin_bottom=layout.INNER)
        self._staged_title = Gtk.Label(label="Will be committed", xalign=0, hexpand=True, wrap=True,
                                       css_classes=["heading"])
        header.append(self._staged_title)
        for button in self._staged_tree.expand_buttons():
            header.append(button)
        header.append(ZoomControl(self._staged_tree, "Will be committed"))
        self._staged_toggle = Gtk.ToggleButton(icon_name="go-down-symbolic", active=True, css_classes=["flat"],
                                               tooltip_text="Show or hide the list", valign=Gtk.Align.CENTER)
        self._staged_toggle.update_property([Gtk.AccessibleProperty.LABEL], ["Show or hide the list"])
        self._staged_toggle.connect("toggled", self._on_staged_toggled)
        header.append(self._staged_toggle)
        box.append(header)
        # What the commit takes, by file type, like the Push pages (owner, 2026-12-09:
        # "five .py files, or did a .sh slip in?"); outside the fold, so it shows
        # also with the list hidden; a click lights the files up in the list.
        self._staged_types = type_pills_box()
        self._staged_types.set_margin_start(layout.GAP)
        self._staged_types.set_margin_end(layout.GAP)
        self._staged_types.set_margin_bottom(layout.INNER)
        box.append(self._staged_types)
        self._staged_tree.set_size_request(-1, 120)
        self._staged_revealer = Gtk.Revealer(child=self._staged_tree, reveal_child=True, vexpand=True)
        box.append(self._staged_revealer)
        return box

    def _on_staged_toggled(self, button: Gtk.ToggleButton) -> None:
        shown = button.get_active()
        self._staged_revealer.set_reveal_child(shown)
        self._staged_revealer.set_vexpand(shown)
        button.set_icon_name("go-down-symbolic" if shown else "go-up-symbolic")
        if shown:
            self._lower.set_property("position-set", False)
        else:
            self._lower.set_position(self._lower.get_height())  # the header line only

    # -- public API -----------------------------------------------------------

    def set_repo(self, repo: Repo | GroupRepo | None) -> None:
        """A different repository was opened (or closed), or group mode went on or
        off: every folder collapsed (owner, 2026-12-08). The commit message is kept:
        it is the user's text."""
        self._repo = repo
        self._group = repo if isinstance(repo, GroupRepo) else None
        self._projects = None  # group mode: every project shown until a pill is clicked
        self._extra.set_repo(repo)  # read again for this repository (update)
        self._tree.reset()
        self._staged_tree.reset()
        self._selected = None
        self._reveal = None
        self._merge_offered = False
        self._amend.set_active(False)
        self._panel.set_repo(repo)
        # Until its first refresh, a spinner after 300 ms instead of an empty list (F7).
        self._stop_loading_timer()
        if repo is not None:
            self._loading_timer = GLib.timeout_add(LOADING_DELAY_MS, self._show_loading)

    def _show_loading(self) -> bool:
        self._loading_timer = 0
        self._tree.set_loading(True)
        return GLib.SOURCE_REMOVE

    def _stop_loading_timer(self) -> None:
        if self._loading_timer:
            GLib.source_remove(self._loading_timer)
            self._loading_timer = 0

    def update(self, state: RepoState | None) -> None:
        """Called by the window after every refresh."""
        self._stop_loading_timer()
        self._state = state
        self._status_changes = [] if state is None else [c for c in state.status.changes if c.kind != "ignored"]
        self._panel.set_status(self._status_changes)
        self._render_trees()
        self._update_heading()
        self._update_commit_box()
        self._offer_merge_message(state)
        self._load_diff()
        self._panel.reload()
        self._extra.load(self._filter.kinds)  # they change with every refresh too

    def _offer_merge_message(self, state: RepoState | None) -> None:
        """A merge in progress (one repository): git's prepared message ("Merge branch
        'x' into y") goes into an empty box once, so "Commit merge" can complete it
        (owner, 2026-12-21: after resolving a conflict there was nothing to commit
        with). Never over the user's text; offered again for the next merge."""
        if state is None or state.operation is not Operation.MERGE or self._group is not None:
            self._merge_offered = False
            return
        if self._merge_offered or not isinstance(self._repo, Repo) or self._message_text().strip():
            return
        self._merge_offered = True
        background.start(self._load_merge_message(self._repo))

    async def _load_merge_message(self, repo: Repo) -> None:
        message = await repo.merge_message()
        if message and repo is self._repo and not self._message_text().strip():
            self._message.get_buffer().set_text(message)
            self._update_commit_box()

    def set_projects_shown(self, shown: set[str] | None) -> None:
        """Group mode: the projects the window's filter shows (owner, 2026-12-08;
        the sidebar's rows since M28), None for all. Only the tree, its counts and what ticking a
        folder takes; "Will be committed" and the header always tell everything."""
        self._projects = shown
        self._render_trees()
        self._load_diff()

    def reveal(self, path: str) -> None:
        """"Show in Workspace" (Push pages) and "Show history": select `path` in the
        tree, its folders opened, with its History tab. A file the filters hide makes
        them wider ("All files" on, which gives the ticks back when turned off; the
        name filter cleared if it hides the file); then it is selected once the tree
        has it (unchanged, ignored and deleted files are read in the background)."""
        self._reveal = path
        self._panel.set_tab(HISTORY)
        if not self._try_reveal():
            self._filter_bar.show_everything(clear_text=not name_matches(path, *self._filter.patterns))

    def _try_reveal(self) -> bool:
        """Select the file waiting to be revealed, if the tree has it; True when
        nothing waits any more."""
        if self._reveal is not None and self._tree.select_path(self._reveal):
            self._reveal = None
        return self._reveal is None

    def _in_projects(self, path: str) -> bool:
        # Group paths start with the project's label, which never contains "/".
        return self._projects is None or path.split("/", 1)[0] in self._projects

    def _visible(self, change) -> bool:
        return self._in_projects(change.path) and self._filter.shows(change)

    def _hides_changes(self) -> bool:
        return (self._filter.hides_changes(self._status_changes)
                or any(not self._in_projects(c.path) for c in self._status_changes))

    def _render_trees(self) -> None:
        """Both trees and the filter bar from the status, the extra kinds read so
        far and the filter (and in group mode the projects shown)."""
        state, f = self._state, self._filter
        everything = [c for c in self._extra.everything(self._status_changes, f.kinds)
                      if self._in_projects(c.path)]
        self._changes = [c for c in everything if f.shows(c)]

        # Counts among the files the name filter lets through; Ignored, Unchanged and
        # Deleted earlier only once read (they are read while their box is ticked).
        note = (" — ticking a folder takes only the files shown"  # audit, usability
                if self._hides_changes() else None)
        self._filter_bar.show_counts(everything, self._extra.read, len(self._changes), note)

        if self._status_changes and not self._changes:
            self._tree.set_empty("No file matches the filter",
                                 "Change the name filter or turn on more kinds of files.",
                                 "Clear filter", "commit.clear-filter")
        else:
            empty = summaries.commit_empty_state(state)
            self._tree.set_empty(empty.title, empty.description, empty.button, empty.action)
        self._tree.set_tree(build_tree(self._changes))

        # "Will be committed": every staged file, never filtered; shown fully staged
        # (its checkbox unstages), "partly" and "hidden by the filter" said.
        shown = {c.path for c in self._changes}
        staged = []
        hidden = 0
        for c in self._status_changes:
            if not c.has_staged:
                continue
            notes = []  # the panel's title says "will be committed" already
            if c.has_unstaged:
                notes.append("partly: its changes not staged stay out of the commit")
            if c.path not in shown:
                notes.append("hidden by the filter above")
                hidden += 1
            if c.orig_path:
                notes.append(f"renamed from {c.orig_path}")
            staged.append(replace(c, worktree=".", note=" · ".join(notes) or None))
        # Submodule references staged outside gitcc: the status hides them, the commit
        # takes them (audit M6), so they are listed too.
        staged += list(state.staged_hidden) if state is not None else []
        title = f"Will be committed · {summaries.plural(len(staged), 'file')}" if staged else "Will be committed"
        if hidden:
            title += f" · {hidden} hidden by the filter"
        self._staged_title.set_label(title)
        self._staged_tree.set_tree(build_tree(staged))
        fill_type_pills(self._staged_types, staged, self._staged_tree,
                        reveal=lambda: self._staged_toggle.set_active(True))
        self._try_reveal()

    # -- filters ----------------------------------------------------------------------

    def _on_filter_changed(self, *_args) -> None:
        """The filter bar changed: a kind turned off is read again next time it is on
        (it may have changed); Ignored, Unchanged or Deleted earlier turned on are
        read now."""
        old, new = self._filter, self._filter_bar.filter
        self._extra.forget(old.kinds - new.kinds)
        self._filter = new
        self._render_trees()
        self._load_diff()
        self._extra.load(new.kinds - old.kinds)

    def stage_filter(self):
        """For staging folders (window): the files a folder stands for. Always the
        filter (audit, low): the status is read again before staging, and a file that
        appeared meanwhile must match the filter too, not only those drawn. In group
        mode also the projects shown: a folder never takes a hidden project's files."""
        return self._visible

    def _unstage(self, paths: list[str]) -> None:
        """Unticking a folder while a filter hides changes unstages only the files
        shown under it (an explicit list), never the hidden ones."""
        if not self._hides_changes() or not any(is_folder_pathspec(p) for p in paths):
            self.emit("unstage-requested", paths)
            return
        explicit: list[str] = []
        for p in paths:
            if not is_folder_pathspec(p):
                explicit.append(p)
                continue
            for c in self._status_changes:
                if c.has_staged and _inside(c.path, p) and self._visible(c):
                    explicit += [c.path] + ([c.orig_path] if c.orig_path else [])
        if explicit:
            self.emit("unstage-requested", sorted(set(explicit)))

    def _update_heading(self) -> None:
        """The tree's title: every change, never filtered (M20; the Filters line says
        how much of it the tree shows), the totals by status in its tooltip. The
        page's header went (owner, 2026-12-15): the band says the branch."""
        changes = self._status_changes if self._state is not None else ()
        n = len(changes)
        self._tree_title.set_label(f"Changes · {n}" if n else "Changes")
        self._tree_title.set_tooltip_text(summaries.status_totals(changes) or None)

    def set_narrow(self, narrow: bool) -> None:
        """Narrow window (M3): the file panel goes below the tree and the message."""
        self._paned.set_orientation(Gtk.Orientation.VERTICAL if narrow else Gtk.Orientation.HORIZONTAL)

    def focus_default(self) -> None:
        """Initial focus (F18): the tree."""
        self._tree.focus_list()

    def focus_message(self) -> None:
        """Ctrl+L: write the commit message."""
        self._message.grab_focus()

    def set_busy(self, busy: bool) -> None:
        """While a commit runs, the button is off (no second commit by double click)."""
        self._busy = busy
        self._update_commit_box()

    def commit_done(self) -> None:
        """The commit succeeded: start over with an empty message."""
        self._amend.set_active(False)
        self._message.get_buffer().set_text("")

    def restore_message(self, message: str) -> bool:
        """Put an undone commit's message back. The user's own text is never
        overwritten: returns False if the box is not empty."""
        if self._message_text().strip():
            return False
        self._message.get_buffer().set_text(message)
        return True

    # -- context menu -----------------------------------------------------------------

    @staticmethod
    def _menu_enabled(item: TreeItem, name: str) -> bool:
        """Which entries apply to a row: ignored, unchanged and deleted files cannot
        be staged or discarded; only an ignored file can be staged anyway; a folder
        and a file never committed have no history."""
        if item.is_folder:
            if name in ("stage", "unstage"):
                return item.check_state is not CheckState.NONE
            return name in _FOR_CHANGES - {"history"}
        kind = item.change.kind if item.change else ""
        if kind == "ignored":
            if name == "stage-anyway":
                return not item.path.endswith("/")
            if name == "open-rule":
                return bool(item.change.source)
            return name in _FOR_IGNORED
        if kind == "unchanged":
            return name in _FOR_UNCHANGED
        if kind == "removed":
            return name in _FOR_DELETED
        if kind == "untracked":
            if item.path.endswith("/"):
                return name in ("ignore", "open", "copy")  # a nested repository: never staged (M6)
            return name in _FOR_CHANGES - {"history"}
        return name in _FOR_CHANGES

    def _on_row_action(self, _tree, action: str, item: TreeItem) -> None:
        if action == "stage":
            self.emit("stage-requested", list(item.stage_paths))
        elif action == "unstage":
            self._unstage(list(item.unstage_paths))
        elif action == "stage-anyway" and item.change is not None:
            self.emit("stage-ignored-requested", item.path, item.change.note or "ignored")
        elif action == "open-rule" and item.change is not None and item.change.source:
            system.open_path(self.get_root(), Path(item.change.source), lambda msg: self.emit("toast", msg))
        elif action in ("ignore", "discard"):
            self.emit(f"{action}-requested", item.path, item.is_folder)
        elif action == "history":
            self.reveal(item.path)
        elif action in ("open", "copy") and self._repo is not None:
            path = self._repo.resolve(item.path)
            if action == "copy":
                self.get_clipboard().set(str(path))
                self.emit("toast", f"Copied {path}")
            elif item.is_folder or not path.exists():
                folder = path if item.is_folder else path.parent
                system.open_path(self.get_root(), folder, lambda msg: self.emit("toast", msg))
            else:
                system.show_in_folder(self.get_root(), path, lambda msg: self.emit("toast", msg))

    # -- commit box -------------------------------------------------------------

    def _message_text(self) -> str:
        buffer = self._message.get_buffer()
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)

    def _can_amend(self) -> bool:
        state = self._state
        return (
            state is not None
            and not state.head.unborn
            and state.head_pushed is False
            and state.operation is Operation.NONE
        )

    def _update_commit_box(self) -> None:
        state = self._state
        message = self._message_text()
        summary = message.split("\n", 1)[0]
        self._summary_count.set_label(str(len(summary)) if summary else "")
        too_long = len(summary) > SUMMARY_WARNING
        self._summary_warn.set_visible(too_long)
        if too_long:
            self._summary_count.add_css_class("warning")
        else:
            self._summary_count.remove_css_class("warning")

        can_amend = self._can_amend()
        self._amend.set_visible(can_amend)
        if not can_amend and self._amend.get_active():
            self._amend.set_active(False)
        amend = self._amend.get_active()

        all_changes = state.status.changes if state else ()
        # The commit takes submodule references too (audit M6): counted like files.
        staged = sum(1 for c in all_changes if c.has_staged) + (len(state.staged_hidden) if state else 0)
        merging = state is not None and state.operation is Operation.MERGE

        if self._group is not None and state is not None:
            self._update_group_commit_box(state, message, staged)
            return
        self._group_line.set_visible(False)

        reason = None
        if state is None:
            reason = "No repository open."
        elif state.operation in _BLOCKING_OPERATIONS:
            reason = _BLOCKING_OPERATIONS[state.operation]
        elif not state.identity.complete:
            reason = summaries.identity_reason()
        elif any(c.is_conflicted for c in all_changes):
            reason = "Resolve the conflicts in your editor, then tick the files to mark them resolved."
        elif not staged and not amend and not merging:
            reason = "Tick the files you want to commit."
        elif not message.strip():
            reason = "Write a commit message."

        if amend:
            label = "Amend last commit"
        elif merging:
            label = "Commit merge"
        else:
            label = f"Commit {staged} file{'s' if staged != 1 else ''}"
        self._commit_button.set_label(label)
        self._commit_button.set_sensitive(reason is None and not self._busy)
        self._reason.set_label(reason or "")
        self._reason.set_visible(reason is not None)
        self._identity_button.set_visible(state is not None and not state.identity.complete)

    def _update_group_commit_box(self, state: RepoState, message: str, staged: int) -> None:
        """Group mode (M16, rules E and F): one commit per project with staged files.
        The checks are the group's (every project with staged files on the group's
        branch, nothing in progress, no conflicts); amend is not offered."""
        group = self._group
        staged_in = summaries.staged_projects(per_project(state.status.changes, group.labels))
        problems = group.problems()
        reason = None
        if problems:
            reason = " ".join(problems)
        elif not state.identity.complete:
            reason = "The group has no identity yet: set it for all its projects."
        elif not message.strip():
            reason = "Write a commit message."
        line = summaries.group_commit_line(staged_in, TRAILER)
        self._group_line.set_label(line)
        self._group_line.set_visible(bool(line))
        self._commit_button.set_label(summaries.group_commit_button(staged, len(staged_in)))
        self._commit_button.set_sensitive(reason is None and not self._busy)
        self._reason.set_label(reason or "")
        self._reason.set_visible(reason is not None)
        self._identity_button.set_visible(not state.identity.complete)

    def _on_commit_clicked(self) -> None:
        if self._commit_button.get_sensitive():
            self.emit("commit-requested", self._message_text(), self._amend.get_active())

    def _on_amend_toggled(self, button: Gtk.CheckButton) -> None:
        buffer = self._message.get_buffer()
        if button.get_active():
            # Start from the last commit's message, unless the user already typed one.
            if not self._message_text().strip() and self._repo is not None:
                background.start(self._load_amend_message(self._repo))
        elif self._amend_message is not None and self._message_text() == self._amend_message:
            buffer.set_text("")  # untouched loaded message: take it away again
        if not button.get_active():
            self._amend_message = None
        self._update_commit_box()

    async def _load_amend_message(self, repo: Repo) -> None:
        try:
            message = await repo.last_commit_message()
        except GitError:
            return
        if self._amend.get_active() and not self._message_text().strip():
            self._amend_message = message
            self._message.get_buffer().set_text(message)

    # -- the file panel: Changes ------------------------------------------------------

    def _on_selection_changed(self, tree, item: TreeItem | None) -> None:
        self._selected = item
        self._selected_staged = tree is self._staged_tree  # its folders are never filtered
        self._diff.scroll_to_top()
        self._panel.select(item)
        self._load_diff()

    def _load_diff(self) -> None:
        item = self._selected
        self._diff_token += 1
        if item is None or self._repo is None:
            self._diff.show_message("No file selected", "Select a file or folder to see its changes.")
            return
        change = item.change
        if change is not None and change.kind in ("ignored", "unchanged", "removed"):
            title = {"ignored": "Ignored file", "unchanged": "No changes", "removed": "Deleted earlier"}[change.kind]
            hint = ("\n\nTo stage it anyway or open the rule's file: right-click the file, or press "
                    "Shift+F10 / the Menu key." if change.kind == "ignored" and not change.path.endswith("/")
                    else "")
            if change.kind == "removed":
                hint = "\n\nContent shows its last version, History the commits that changed it."
            self._diff.show_message(title, (change.note or "") + hint)
            return
        token = self._diff_token
        under = files_under(self._changes, item.path, item.is_folder)
        untracked = [c.path for c in under if c.is_untracked]
        paths = list(item.unstage_paths)
        if item.is_folder and not self._selected_staged and self._hides_changes():
            # A folder's diff covers the files shown (M20).
            paths = diff_paths(c for c in under if c.kind not in ("ignored", "unchanged", "untracked", "removed"))
            if not paths and not untracked:
                self._diff.show_message("Nothing to show", "No changed file of this folder is shown.")
                return
        background.start(self._show_diff(self._repo, token, paths, untracked))

    async def _show_diff(self, repo: Repo, token: int, paths: list[str], untracked: list[str]) -> None:
        try:
            staged, unstaged = await repo.diff(paths, untracked)
        except GitError as exc:
            if token == self._diff_token:
                self._diff.show_message("Cannot show the diff", explain(exc))
            return
        if token == self._diff_token:  # otherwise the selection changed meanwhile
            self._diff.set_diff(staged, unstaged)
