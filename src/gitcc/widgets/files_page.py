"""Files page (full spec §9 "Files page", mockup M26, approved 2026-12-07): every file
of the current branch, then per file its versions, its history and its content. The
dual of the explorer: there branch → commits → files, here file → versions and the
commits that changed it.

    header      "Files on [current branch] · 412 files · 3 changed" (group tint)
    left        the Commit page's filter bar (Unchanged on here) and a read-only tree
                (nothing is staged here: that is the Commit page's job)
    right       the selected file: ( Versions │ History │ Content ), its preview

Built: the page, the tree, the filters (F1), Versions (F2: versions_list.py), History
(F3: history_list.py), Content (the version last chosen in either, at first the file
on disk), the actions (F4) and the Deleted filter (F5).

A linked group (full spec §9 "Files page", group mode): one tree with the projects as
root folders, as the Commit page, and project chips narrowing it, as the explorer. A
file belongs to one project: Versions, History, Content and the actions are that
project's, run on its own Repo with the path inside it (`_target`).
"""

from __future__ import annotations

from gi.repository import Adw, GObject, Gtk

from gitcc.git.file_versions import DISK, FileVersion, FileVersions, HistoryEntry
from gitcc.git.group_repo import GroupRepo, per_project
from gitcc.git.models import RepoState
from gitcc.git.repo import Repo
from gitcc.git.runner import GitError, explain
from gitcc.widgets import background, layout, summaries
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.branch_style import STATEMENT, Chip, Dim, Sentence, panel, set_group_tint
from gitcc.widgets.change_tree import TreeItem, build_tree, files_under
from gitcc.widgets.change_tree_view import ChangeTreeView
from gitcc.widgets.commit_filter import BOXES, DELETED_BOX, Filter, Kind
from gitcc.widgets.file_preview import FilePreview
from gitcc.widgets.explorer_commit import CommitView
from gitcc.widgets.filter_bar import FilterBar, filter_section
from gitcc.widgets.kind_files import KindFiles
from gitcc.widgets.history_list import HistoryList
from gitcc.widgets.versions_list import VersionsList

# Every file of the branch at first (M26): Unchanged on, Ignored and Deleted off.
START = Filter(kinds=frozenset({Kind.CHANGES, Kind.UNTRACKED, Kind.UNCHANGED}))
BOXES_HERE = (*BOXES, DELETED_BOX)  # the Commit page's boxes, and Deleted
TABS = (("versions", "Versions", "The file on disk, in your last commit and on every branch"),
        ("history", "History", "The commits that changed the file, on this branch or on every branch"),
        ("content", "Content", "The file at the version chosen in Versions or History (at first: on disk)"))


class FilesPage(Adw.Bin):
    __gtype_name__ = "GitccFilesPage"

    __gsignals__ = {
        "toast": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # (path, source: a full commit id or a full branch ref, its name for the
        # confirmation): "Use this version…" (the window asks and runs it, F4)
        "use-version-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, str, str)),
    }

    def __init__(self):
        super().__init__()
        self._repo: Repo | GroupRepo | None = None
        self._state: RepoState | None = None
        self._status_changes: list = []
        self._filter = START
        self._extra = KindFiles(self._render_tree, lambda text: self.emit("toast", text))
        self._selected: TreeItem | None = None
        self._token = 0
        self._tab = "versions"
        self._versions: FileVersions | None = None  # of the selected file
        self._version: FileVersion | None = None  # chosen in Versions (None: on disk)
        self._chosen: FileVersion | HistoryEntry | None = None  # last chosen anywhere: Content shows it
        self._reveal: str | None = None  # "Show in Files": selected once the tree has it

        # -- header: what the page shows, the totals never filtered ----------------------
        self._header_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2,
                                   margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                                   margin_top=layout.GAP, margin_bottom=layout.INNER, css_classes=[STATEMENT])
        self._heading = Sentence()
        self._header_box.append(self._heading)

        # -- left: filters and the tree ---------------------------------------------------
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        title_row = Gtk.Box(spacing=6, margin_start=layout.GAP, margin_end=layout.INNER,
                            margin_top=layout.INNER, margin_bottom=layout.INNER)
        self._tree_title = Gtk.Label(label="Files", xalign=0, hexpand=True, css_classes=["heading"])
        title_row.append(self._tree_title)
        self._tree = ChangeTreeView(checkable=False, empty_title="No files yet",
                                    empty_description="This branch has no files.", kind_colors=True)
        self._tree.connect("selection-changed", self._on_selected)
        for button in self._tree.expand_buttons():
            title_row.append(button)
        left.append(title_row)
        # Group mode: whose files the tree shows, from the pills of the context band
        # (owner, 2026-12-08; the header's totals stay whole).
        self._projects: set[str] | None = None
        self._filter_bar = FilterBar(START, BOXES_HERE)
        self._filter_bar.connect("changed", self._on_filter_changed)  # above both panels
        self._tree.set_vexpand(True)
        left.append(self._tree)

        # -- right: the selected file ----------------------------------------------------
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER,
                        margin_start=layout.GAP, margin_end=layout.GAP, margin_top=layout.INNER)
        self._file_title = Gtk.Label(xalign=0, wrap=True, selectable=True, css_classes=["heading"])
        right.append(self._file_title)
        switcher = Gtk.Box(css_classes=["linked"], halign=Gtk.Align.START)
        first = None
        self._tab_buttons: dict[str, Gtk.ToggleButton] = {}
        for name, label, tooltip in TABS:
            button = Gtk.ToggleButton(label=label, tooltip_text=tooltip, group=first, active=name == self._tab)
            button.connect("toggled", lambda b, n=name: b.get_active() and self._set_tab(n))
            first = first or button
            switcher.append(button)
            self._tab_buttons[name] = button
        right.append(switcher)
        self._versions_list = VersionsList()
        self._versions_list.connect("selected", self._on_version_selected)
        self._history_list = HistoryList()
        self._history_list.connect("selected", self._on_history_selected)
        self._history_list.connect("mode-changed", lambda *_: self._show_selected())
        self._lists = Gtk.Stack()
        self._lists.add_named(self._versions_list, "versions")
        self._lists.add_named(self._history_list, "history")
        below = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER)
        self._caption = Gtk.Label(xalign=0, wrap=True, css_classes=["caption-heading"])
        below.append(self._caption)
        self._preview = FilePreview(empty_description="The two versions are the same.")
        below.append(self._preview)
        self._right_paned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL, start_child=self._lists,
                                      end_child=below, position=260, vexpand=True,
                                      shrink_start_child=False, shrink_end_child=False)
        right.append(self._right_paned)
        # The file actions (F4), bottom right (§4.16): on the version chosen.
        actions = Gtk.Box(spacing=layout.INNER, halign=Gtk.Align.END, margin_bottom=layout.INNER)
        self._open_commit = Gtk.Button(label="Open commit…", sensitive=False,
                                       tooltip_text="The whole commit chosen in History, read-only")
        self._open_commit.connect("clicked", lambda *_: self._on_open_commit())
        actions.append(self._open_commit)
        self._use_version = Gtk.Button(label="Use this version…", sensitive=False, css_classes=["suggested-action"],
                                       tooltip_text="Put the version chosen in Versions or History on disk, "
                                                    "ready to commit")
        self._use_version.connect("clicked", lambda *_: self._on_use_version())
        actions.append(self._use_version)
        right.append(actions)

        self._paned = Gtk.Paned(start_child=panel(left, start=0, end=layout.INNER),
                                end_child=panel(right, start=layout.INNER, end=0), position=420,
                                shrink_start_child=False, shrink_end_child=False,
                                margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                                margin_bottom=layout.INNER, vexpand=True)
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        page.append(self._header_box)
        page.append(filter_section(self._filter_bar))  # the whole width (owner, 2026-12-08)
        page.append(self._paned)
        self.set_child(page)
        self._show_nothing_selected()

    # -- public API --------------------------------------------------------------------

    def set_repo(self, repo: Repo | GroupRepo | None) -> None:
        """Another repository opened (or closed), or group mode on or off."""
        group = repo if isinstance(repo, GroupRepo) else None
        self._repo = repo
        self._token += 1  # what is still being read belongs to the one before
        self._extra.set_repo(repo)
        self._projects = None
        self._tree.reset()  # the whole branch: every folder closed at first
        self._selected = self._versions = self._version = self._chosen = None
        self._history_list.clear_choice()
        self._show_nothing_selected()

    def update(self, state: RepoState | None) -> None:
        """After every refresh of the open repository; in group mode the group's
        combined state (every project's changes under its label)."""
        if self._repo is None:
            return
        self._state = state
        self._status_changes = [] if state is None else [c for c in state.status.changes if c.kind != "ignored"]
        self._render_tree()
        # The unchanged files are always read: the header counts every file.
        self._extra.load(self._filter.kinds | {Kind.UNCHANGED})
        self._show_selected()

    def set_group(self, group_color: str | None) -> None:
        set_group_tint(self._header_box, group_color)

    def set_projects_shown(self, shown: set[str] | None) -> None:
        """Group mode: the projects the pills of the context band show, None for all."""
        self._projects = shown
        self._render_tree()

    def set_narrow(self, narrow: bool) -> None:
        self._paned.set_orientation(Gtk.Orientation.VERTICAL if narrow else Gtk.Orientation.HORIZONTAL)

    def focus_default(self) -> None:
        self._tree.focus_list()

    def reveal(self, path: str) -> None:
        """"Show in Files" (Commit and Push pages, F4): select `path` in the tree, its
        folders opened, with its History; once the tree has it (the unchanged files
        are read in the background)."""
        self._reveal = path
        self._tab_buttons["history"].set_active(True)
        self._try_reveal()

    def _try_reveal(self) -> None:
        if self._reveal is not None and self._tree.select_path(self._reveal):
            self._reveal = None

    # -- the tree ----------------------------------------------------------------------

    def _render_tree(self) -> None:
        """The files the filter shows; `everything` always holds the unchanged ones
        too (the header and the Unchanged toggle count them). In group mode the
        project filter of the context band narrows the tree and the toggles' counts,
        never the header."""
        f = self._filter
        everything = self._extra.everything(self._status_changes, f.kinds | {Kind.UNCHANGED})
        projects = self._projects
        if projects is None or not isinstance(self._repo, GroupRepo):
            mine = everything
        else:
            mine = [c for label, changes in per_project(everything, self._repo.labels).items()
                    if label in projects for c in changes]
        shown = [c for c in mine if f.shows(c)]
        self._filter_bar.show_counts(mine, self._extra.read, len(shown))
        self._tree.set_tree(build_tree(shown))
        self._update_heading(everything)
        self._try_reveal()

    def _update_heading(self, everything: list) -> None:
        state = self._state
        self._header_box.set_visible(state is not None)
        if state is None:
            return
        changed = len(self._status_changes)
        parts = [f"{summaries.plural(changed, 'changed file')}" if changed else "no changes"]
        if Kind.UNCHANGED in self._extra.read:
            parts.insert(0, summaries.plural(len(everything), "file"))
        group = self._repo if isinstance(self._repo, GroupRepo) else None
        if group is not None:
            parts.insert(0, summaries.plural(len(group.labels), "project"))
        branch = state.head.head
        if branch:
            lead = ["Files on", Chip(branch, BranchKind.CURRENT)]
        elif group is not None:
            lead = ["Files of the group, its projects not on one branch"]  # combine(): head None
        else:
            lead = ["Files at a detached HEAD"]
        self._heading.set_parts([*lead, Dim(" · ".join(parts))])

    def _on_filter_changed(self, *_args) -> None:
        old, new = self._filter, self._filter_bar.filter
        self._extra.forget((old.kinds - new.kinds) - {Kind.UNCHANGED})  # unchanged: the header counts them
        self._filter = new
        self._render_tree()
        self._extra.load(new.kinds - old.kinds)

    # -- the selected file -------------------------------------------------------------

    def _target(self, path: str) -> tuple[Repo, str] | None:
        """(the Repo, the path inside it) of a file of the tree: in group mode its
        project's Repo and the path without the project's label."""
        source = self._repo
        if not isinstance(source, GroupRepo):
            return (source, path) if source is not None else None
        try:
            repo, inside = source.member_of(path)
        except ValueError:
            return None
        return (repo, inside) if inside != "." else None

    def _owns(self, repo) -> bool:
        """`repo` is still the page's repository (or one of its group's projects)."""
        source = self._repo
        return repo is source or (isinstance(source, GroupRepo) and any(m.repo is repo for m in source.members))

    def _on_selected(self, _tree, item: TreeItem | None) -> None:
        if item is None or self._selected is None or item.path != self._selected.path:
            # Another file: back to its file on disk, nothing chosen.
            self._versions = self._version = self._chosen = None
            self._history_list.clear_choice()
        self._selected = item
        self._show_selected()

    def _set_tab(self, name: str) -> None:
        self._tab = name
        self._lists.set_visible(name != "content")
        if name != "content":
            self._lists.set_visible_child_name(name)
        self._show_selected()

    def _show_nothing_selected(self) -> None:
        self._file_title.set_label("No file selected")
        self._caption.set_label("")
        self._versions_list.show_message("No file selected", "Select a file to see it on every branch.")
        self._history_list.show_message("No file selected", "Select a file to see the commits that changed it.")
        self._preview.show_content_message("No file selected", "Select a file to see its content.")
        self._update_actions()

    def _show_selected(self) -> None:
        """The selected file in the current tab, read again (after a refresh too)."""
        item = self._selected
        if item is None or self._repo is None:
            self._show_nothing_selected()
            return
        self._token += 1
        self._update_actions()
        letter = f" · {item.change.letter}" if item.change is not None and item.change.letter else ""
        self._file_title.set_label(f"{item.path}/" if item.is_folder else f"{item.path}{letter}")
        if item.is_folder:
            count = len(files_under(self._extra.everything(self._status_changes, self._filter.kinds),
                                    item.path, True))
            text = f"{summaries.plural(count, 'file')} · select a file"
            self._caption.set_label("")
            self._versions_list.show_message(f"{item.path}/", text)
            self._history_list.show_message(f"{item.path}/", text)
            self._preview.show_content_message(f"{item.path}/", text)
            return
        target = self._target(item.path)
        if target is None:
            self._show_nothing_selected()
            return
        repo, path = target
        if self._tab == "versions":
            background.start(self._load_versions(repo, path, self._token))
            self._show_version(repo, path, self._version)
        elif self._tab == "history":
            background.start(self._load_history(repo, path, self._history_list.all_branches, self._token))
            self._show_history_choice(repo, self._history_list.chosen())
        else:
            self._show_chosen(repo, path)

    async def _load_versions(self, repo: Repo, path: str, token: int) -> None:
        try:
            versions = await repo.file_versions(path)
        except (GitError, ValueError) as exc:
            if token == self._token:
                self._versions_list.show_message("Cannot read the versions", explain(exc))
            return
        if token == self._token and self._owns(repo):
            self._versions = versions
            self._versions_list.show(versions, self._version)

    def _on_version_selected(self, _list, version: FileVersion) -> None:
        self._version = None if version.kind == DISK else version
        self._chosen = self._version
        self._update_actions()
        target = self._target(self._selected.path) if self._selected is not None else None
        if target is not None:
            self._token += 1
            self._show_version(*target, self._version)

    def _show_version(self, repo: Repo, path: str, version: FileVersion | None) -> None:
        """Versions: the chosen version compared with the file on disk (from it to
        yours); None: the file on disk."""
        token = self._token
        if version is None:
            self._caption.set_label("Your file on disk · choose a version above to compare it")
            background.start(self._show_disk(repo, path, token))
        elif self._untracked():
            # The file on disk untracked: git compares only tracked files, so the
            # version is shown as it is (a diff would claim the file was deleted).
            self._caption.set_label(f"{path} on {version.name} · your file is untracked, so it is not compared")
            background.start(self._show_blob(repo, version, path, token))
        else:
            self._caption.set_label(f"Compared with {version.name}: from its version to yours")
            background.start(self._show_compare(repo, version, path, token))

    def _show_chosen(self, repo: Repo, path: str) -> None:
        """Content: the version last chosen in Versions or History, as it is; at first
        the file on disk."""
        token, chosen = self._token, self._chosen
        if chosen is None:
            self._caption.set_label("Your file on disk")
            background.start(self._show_disk(repo, path, token))
        elif isinstance(chosen, FileVersion):
            self._caption.set_label(f"{path} on {chosen.name}")
            background.start(self._show_blob(repo, chosen, path, token))
        else:
            self._caption.set_label(f"{chosen.path} at {chosen.commit.short} · {chosen.commit.summary}")
            background.start(self._show_at_commit(repo, chosen, token))

    # -- History ---------------------------------------------------------------------

    async def _load_history(self, repo: Repo, path: str, all_branches: bool, token: int) -> None:
        try:
            history = await repo.file_history(path, all_branches)
        except (GitError, ValueError) as exc:
            if token == self._token:
                self._history_list.show_message("Cannot read the history", explain(exc))
            return
        if token == self._token and self._owns(repo):
            state = repo.state  # in group mode the project's own (its branches)
            local_names = {b.name for b in state.local_branches} if state else set()
            self._history_list.show(history, state.head.head if state else None, local_names)

    def _on_history_selected(self, _list, chosen: list[HistoryEntry]) -> None:
        if chosen:
            self._chosen = chosen[0]
        self._update_actions()
        target = self._target(self._selected.path) if self._selected is not None else None
        if target is not None:
            self._token += 1
            self._show_history_choice(target[0], chosen)

    def _show_history_choice(self, repo: Repo, chosen: list[HistoryEntry]) -> None:
        """One commit: its change to the file; two: the file from the older to the
        newer."""
        token = self._token
        if not chosen:
            self._caption.set_label("")
            self._preview.show_diff_message("No commit chosen", "Click a commit to see its change to this file; "
                                                                "tick a second one to compare the two versions.")
        elif len(chosen) == 1:
            entry = chosen[0]
            self._caption.set_label(f"{entry.commit.short} · its change to {entry.path}")
            background.start(self._show_diff_of(repo, token, repo.commit_path_diff(entry.commit.oid, entry.path)))
        else:
            newer, older = chosen
            self._caption.set_label(f"From {older.commit.short} to {newer.commit.short} (the newer one)")
            background.start(self._show_diff_of(repo, token, repo.diff_between(
                older.commit.oid, newer.commit.oid, [older.path, newer.path])))

    async def _show_diff_of(self, repo: Repo, token: int, reading) -> None:
        try:
            text = await reading
        except (GitError, ValueError) as exc:
            if token == self._token:
                self._preview.show_diff_message("Cannot show the change", explain(exc))
            return
        if token == self._token and self._owns(repo):
            self._preview.show_diff(text)

    async def _show_at_commit(self, repo: Repo, entry: HistoryEntry, token: int) -> None:
        try:
            content = await repo.file_content(entry.commit.oid, entry.path)
        except (GitError, ValueError) as exc:
            if token == self._token:
                self._preview.show_content_message("Cannot show this version", explain(exc))
            return
        if token == self._token and self._owns(repo):
            self._preview.show_content(content)

    def _untracked(self) -> bool:
        """The selected file is untracked (the status holds group paths in group mode,
        as the tree)."""
        item = self._selected
        return item is not None and any(c.path == item.path and c.is_untracked for c in self._status_changes)

    # -- the file actions (F4) -----------------------------------------------------------

    def _update_actions(self) -> None:
        """"Use this version…" for the version last chosen (a branch's, or a commit's
        under the same name); "Open commit…" for a commit chosen in History."""
        item, chosen = self._selected, self._chosen
        target = self._target(item.path) if item is not None and not item.is_folder else None
        a_file = target is not None
        self._open_commit.set_sensitive(a_file and isinstance(chosen, HistoryEntry))
        usable, why = False, "Choose a version in Versions or a commit in History first"
        if a_file and isinstance(chosen, FileVersion):
            usable = chosen.blob is not None
            why = (f"Put {chosen.name}'s version of the file on disk, ready to commit" if usable
                   else f"The file is not on {chosen.name}")
        elif a_file and isinstance(chosen, HistoryEntry):
            usable = chosen.path == target[1]  # the path inside its project in group mode
            why = (f"Put the file as it was at {chosen.commit.short} on disk, ready to commit" if usable
                   else f"At {chosen.commit.short} the file had another name ({chosen.path})")
        self._use_version.set_sensitive(usable)
        self._use_version.set_tooltip_text(why)

    def _on_use_version(self) -> None:
        item, chosen = self._selected, self._chosen
        if item is None or chosen is None:
            return
        if isinstance(chosen, FileVersion):
            where = "your last commit" if chosen.ref == "HEAD" else chosen.name
            self.emit("use-version-requested", item.path, chosen.ref, where)
        else:
            commit = chosen.commit
            self.emit("use-version-requested", item.path, commit.oid, f"commit {commit.short} ({commit.summary})")

    def _on_open_commit(self) -> None:
        """The whole commit, read-only (the explorer's commit view, in a dialog); in
        group mode in the file's project."""
        entry = self._chosen
        target = self._target(self._selected.path) if self._selected is not None else None
        if not isinstance(entry, HistoryEntry) or target is None:
            return
        repo = target[0]
        state = repo.state
        current = state.head.head if state else None
        if entry.on_current:
            where = f"On {current}" if current else "On the current branch"
        else:
            where = f"Not on {current}" + (f": on {', '.join(entry.branches)}" if entry.branches else "")
        head = state.head.oid if state else None
        view = CommitView(repo, entry.commit, where, lambda: head, current or "HEAD")
        view.connect("toast", lambda _v, text: self.emit("toast", text))
        toolbar = Adw.ToolbarView(content=view)
        toolbar.add_top_bar(Adw.HeaderBar())
        project = f"{self._selected.path.split('/', 1)[0]}: " if isinstance(self._repo, GroupRepo) else ""
        dialog = Adw.Dialog(title=f"{project}{entry.commit.short} · {entry.commit.summary}", content_width=1000,
                            content_height=700, child=toolbar)
        dialog.present(self)

    async def _show_disk(self, repo: Repo, path: str, token: int) -> None:
        try:
            content = await repo.worktree_content(path)
        except (GitError, ValueError) as exc:
            if token == self._token:
                self._preview.show_content_message("Cannot show the file", explain(exc))
            return
        if token == self._token and self._owns(repo):
            self._preview.show_content(content)

    async def _show_blob(self, repo: Repo, version: FileVersion, path: str, token: int) -> None:
        if version.blob is None:
            if token == self._token:
                self._preview.show_content_message(f"Not on {version.name}", f"{path} is not there.")
            return
        try:
            content = await repo.blob_content(version.blob, path)
        except (GitError, ValueError) as exc:
            if token == self._token:
                self._preview.show_content_message("Cannot show this version", explain(exc))
            return
        if token == self._token and self._owns(repo):
            self._preview.show_content(content)

    async def _show_compare(self, repo: Repo, version: FileVersion, path: str, token: int) -> None:
        try:
            text = await repo.diff_with_version(version.ref, path)
        except (GitError, ValueError) as exc:
            if token == self._token:
                self._preview.show_diff_message("Cannot compare", explain(exc))
            return
        if token == self._token and self._owns(repo):
            self._preview.show_diff(text)
