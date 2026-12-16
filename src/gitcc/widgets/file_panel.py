"""The panel on one file (M27 step W2; full spec §9 "M27 Workspace"): the right half
of the Files page, made a part of its own so the Workspace page can take it.

    title       "src/app.py · M"
    tabs        ( Changes │ Content │ Versions │ History )   Changes only with `changes`
    body        Changes: the diff pane (the page fills it: DiffView, `diff`)
                Content: the version last chosen in Versions or History, at first
                         the file on disk (a file deleted earlier: as of its last
                         commit)
                Versions / History: their list above, the preview below
    actions     Open commit…   Use this version…   (not on Changes)

A tab that does not apply is insensitive, its reason in the tooltip, and the panel
shows the first tab that does (file_tabs.py, the rules: a folder has only its
changes, with `changes`, else each tab says "select a file"; an untracked file has
no other versions and no history yet).

Group mode: the page's repository is a GroupRepo and paths are group paths; a file's
tabs and actions run in its project's own Repo with the path inside it (`_target`).
Nothing here runs git directly: Repo does.
"""

from __future__ import annotations

from gi.repository import Adw, GObject, Gtk

from gitcc.git.file_versions import DISK, FileVersion, FileVersions, HistoryEntry
from gitcc.git.group_repo import GroupRepo
from gitcc.git.models import FileChange
from gitcc.git.repo import Repo
from gitcc.git.runner import GitError, explain
from gitcc.widgets import background, layout
from gitcc.widgets.change_tree import TreeItem
from gitcc.widgets.diff_view import DiffView
from gitcc.widgets.explorer_commit import CommitView
from gitcc.widgets.file_preview import FilePreview
from gitcc.widgets.file_tabs import CHANGES, HISTORY, TABS, VERSIONS, shown_tab, tab_problems
from gitcc.widgets.history_list import HistoryList
from gitcc.widgets.versions_list import VersionsList


class FilePanel(Gtk.Box):
    __gtype_name__ = "GitccFilePanel"

    __gsignals__ = {
        "toast": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # (path, source: a full commit id or a full branch ref, its name for the
        # confirmation): "Use this version…" (the window asks and runs it)
        "use-version-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, str, str)),
    }

    def __init__(self, changes: bool = False, start: str | None = None):
        """`changes`: with the Changes tab (the diff pane, filled by the page).
        `start`: the tab at first (default the first one)."""
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER,
                         margin_start=layout.GAP, margin_end=layout.GAP, margin_top=layout.INNER)
        self._tabs = tuple(name for name, _l, _t in TABS if changes or name != CHANGES)
        self._repo: Repo | GroupRepo | None = None
        self._status_changes: list[FileChange] = []
        self._selected: TreeItem | None = None
        self._folder_text = ""
        self._token = 0
        self._wanted = start if start in self._tabs else self._tabs[0]  # the tab the user chose
        self._tab = self._wanted  # the tab shown
        self._syncing = False  # while the tab buttons follow `_tab`
        self._versions: FileVersions | None = None  # of the selected file
        self._version: FileVersion | None = None  # chosen in Versions (None: on disk)
        self._chosen: FileVersion | HistoryEntry | None = None  # last chosen anywhere: Content shows it

        self._file_title = Gtk.Label(xalign=0, wrap=True, selectable=True, css_classes=["heading"])
        self.append(self._file_title)
        switcher = Gtk.Box(css_classes=["linked"], halign=Gtk.Align.START)
        first = None
        self._tab_buttons: dict[str, Gtk.ToggleButton] = {}
        for name, label, tooltip in TABS:
            if name not in self._tabs:
                continue
            button = Gtk.ToggleButton(label=label, tooltip_text=tooltip, group=first, active=name == self._tab)
            button.connect("toggled", lambda b, n=name: b.get_active() and self._on_tab_clicked(n))
            first = first or button
            switcher.append(button)
            self._tab_buttons[name] = button
        self.append(switcher)

        # Changes: the diff pane; the page shows the selection's diff in it.
        self.diff = DiffView()
        self._versions_list = VersionsList()
        self._versions_list.connect("selected", self._on_version_selected)
        self._history_list = HistoryList()
        self._history_list.connect("selected", self._on_history_selected)
        self._history_list.connect("mode-changed", lambda *_: self._show_selected())
        self._lists = Gtk.Stack()
        self._lists.add_named(self._versions_list, VERSIONS)
        self._lists.add_named(self._history_list, HISTORY)
        below = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER)
        self._caption = Gtk.Label(xalign=0, wrap=True, css_classes=["caption-heading"])
        below.append(self._caption)
        self._preview = FilePreview(empty_description="The two versions are the same.")
        below.append(self._preview)
        self._right_paned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL, start_child=self._lists,
                                      end_child=below, position=260, vexpand=True,
                                      shrink_start_child=False, shrink_end_child=False)
        self._body = Gtk.Stack(vexpand=True)
        self._body.add_named(self.diff, CHANGES)
        self._body.add_named(self._right_paned, "file")
        self.append(self._body)
        # The file actions, bottom right (§4.16): on the version chosen.
        self._actions = Gtk.Box(spacing=layout.INNER, halign=Gtk.Align.END, margin_bottom=layout.INNER)
        self._open_commit = Gtk.Button(label="Open commit…", sensitive=False,
                                       tooltip_text="The whole commit chosen in History, read-only")
        self._open_commit.connect("clicked", lambda *_: self._on_open_commit())
        self._actions.append(self._open_commit)
        self._use_version = Gtk.Button(label="Use this version…", sensitive=False, css_classes=["suggested-action"],
                                       tooltip_text="Put the version chosen in Versions or History on disk, "
                                                    "ready to commit")
        self._use_version.connect("clicked", lambda *_: self._on_use_version())
        self._actions.append(self._use_version)
        self.append(self._actions)
        self._apply_tab()
        self._show_nothing_selected()

    # -- public API --------------------------------------------------------------------

    @property
    def tab(self) -> str:
        """The tab shown."""
        return self._tab

    def set_repo(self, repo: Repo | GroupRepo | None) -> None:
        """Another repository opened (or closed), or group mode on or off."""
        self._repo = repo
        self._token += 1  # what is still being read belongs to the one before
        self._selected = self._versions = self._version = self._chosen = None
        self._history_list.clear_choice()
        self.diff.show_message("No file selected", "Select a file or folder to see its changes.")
        self._show_nothing_selected()

    def set_status(self, changes: list[FileChange]) -> None:
        """The status's changes (group paths in group mode), after every refresh."""
        self._status_changes = changes

    def select(self, item: TreeItem | None, folder_text: str = "") -> None:
        """The page's selection changed. Another file goes back to its file on disk,
        nothing chosen. `folder_text`: what a folder's tabs say ("12 files · select a
        file"), when there is no Changes tab."""
        if item is None or self._selected is None or item.path != self._selected.path:
            self._versions = self._version = self._chosen = None
            self._history_list.clear_choice()
        self._selected = item
        self._folder_text = folder_text
        self._show_selected()

    def reload(self, folder_text: str | None = None) -> None:
        """After a refresh: the selected file read again in the tab shown."""
        if folder_text is not None:
            self._folder_text = folder_text
        self._show_selected()

    def set_tab(self, name: str) -> None:
        """Choose a tab (Show history, Show in Workspace: History)."""
        if name in self._tabs:
            self._wanted = name
            self._show_selected()

    # -- tabs --------------------------------------------------------------------------

    def _on_tab_clicked(self, name: str) -> None:
        if self._syncing:
            return
        self._wanted = name
        self._show_selected()

    def _apply_tab(self) -> None:
        """Tab buttons, their sensitivity and the body for the selection."""
        problems = tab_problems(self._selected, CHANGES in self._tabs)
        self._tab = shown_tab(self._wanted, self._tabs, problems)
        self._syncing = True
        try:
            for name, button in self._tab_buttons.items():
                button.set_sensitive(name not in problems)
                tooltip = next(t for n, _l, t in TABS if n == name)
                button.set_tooltip_text(problems.get(name, tooltip))
                if name == self._tab and not button.get_active():
                    button.set_active(True)
        finally:
            self._syncing = False
        self._body.set_visible_child_name(CHANGES if self._tab == CHANGES else "file")
        self._actions.set_visible(self._tab != CHANGES)
        self._lists.set_visible(self._tab in (VERSIONS, HISTORY))
        if self._tab in (VERSIONS, HISTORY):
            self._lists.set_visible_child_name(self._tab)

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
        """`repo` is still the panel's repository (or one of its group's projects)."""
        source = self._repo
        return repo is source or (isinstance(source, GroupRepo) and any(m.repo is repo for m in source.members))

    def _show_nothing_selected(self) -> None:
        self._file_title.set_label("No file selected")
        self._caption.set_label("")
        self._versions_list.show_message("No file selected", "Select a file to see it on every branch.")
        self._history_list.show_message("No file selected", "Select a file to see the commits that changed it.")
        self._preview.show_content_message("No file selected", "Select a file to see its content.")
        self._update_actions()

    def _show_selected(self) -> None:
        """The selected file in the tab shown, read again (after a refresh too)."""
        self._apply_tab()
        item = self._selected
        if item is None or self._repo is None:
            self._show_nothing_selected()
            return
        self._token += 1
        self._update_actions()
        letter = f" · {item.change.letter}" if item.change is not None and item.change.letter else ""
        self._file_title.set_label(f"{item.path}/" if item.is_folder else f"{item.path}{letter}")
        if self._tab == CHANGES:
            return  # the page fills the diff pane
        if item.is_folder:
            text = self._folder_text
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
        if self._tab == VERSIONS:
            background.start(self._load_versions(repo, path, self._token))
            self._show_version(repo, path, self._version)
        elif self._tab == HISTORY:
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
        the file on disk, or for a file deleted earlier its last committed version."""
        token, chosen = self._token, self._chosen
        if chosen is None and self._deleted_earlier():
            self._caption.set_label(f"{path} as in its last commit, before it was deleted")
            background.start(self._show_last_version(repo, path, token))
        elif chosen is None:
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

    async def _show_last_version(self, repo: Repo, path: str, token: int) -> None:
        """A file deleted earlier: the newest commit of its history that still has it
        (the newest one is the deletion)."""
        try:
            history = await repo.file_history(path, False)
            for entry in history.entries[:3]:
                try:
                    content = await repo.file_content(entry.commit.oid, entry.path)
                except (GitError, ValueError):
                    continue  # the deletion itself: the file is not in that commit
                if token == self._token and self._owns(repo):
                    self._caption.set_label(f"{entry.path} as in {entry.commit.short} · {entry.commit.summary}, "
                                            "before it was deleted")
                    self._preview.show_content(content)
                return
        except (GitError, ValueError) as exc:
            if token == self._token:
                self._preview.show_content_message("Cannot show the file", explain(exc))
            return
        if token == self._token:
            self._preview.show_content_message("No earlier version found",
                                               "Choose a commit in History to see the file as it was then.")

    def _change(self) -> FileChange | None:
        """The selected file's entry in the status (group paths in group mode, as the
        tree), or its own row's (unchanged, ignored, deleted earlier)."""
        item = self._selected
        if item is None:
            return None
        return next((c for c in self._status_changes if c.path == item.path), item.change)

    def _untracked(self) -> bool:
        change = self._change()
        return change is not None and change.is_untracked

    def _deleted_earlier(self) -> bool:
        item = self._selected
        return item is not None and item.change is not None and item.change.kind == "removed"

    # -- the file actions ------------------------------------------------------------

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
