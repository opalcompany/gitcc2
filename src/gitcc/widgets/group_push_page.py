"""Push page in group mode (full spec §9 "Group mode", mockup M17).

Top, in the group's color: "Push from [branch] → [remote ▾] in n projects · m commits",
then one row per project (where it goes, how many commits, every push URL; or why it
is not pushed), the file types of everything sent. Body: the outgoing commits of every
project, the files they change (each project a top-level folder), the diff. Bottom
right: the exact commands and "Push n commits in m projects".

The page lists; the window confirms (one confirmation for the whole push) and runs
GroupRepo.push, where each project's own checks run right before its push.
"""

from __future__ import annotations

from gi.repository import Adw, GObject, Gtk, Pango

from gitcc.git.group_push import ProjectPush
from gitcc.git.group_repo import GroupRepo, prefixed, split_paths
from gitcc.git.runner import GitError, display_command, explain
from gitcc.widgets import background, layout, summaries
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.branch_style import STATEMENT, Chip, Dim, Sentence, panel, set_group_tint
from gitcc.widgets.change_tree import TreeItem, build_tree
from gitcc.widgets.change_tree_view import ChangeTreeView
from gitcc.widgets.commit_rows import CommitRow
from gitcc.widgets.diff_view import DiffView
from gitcc.widgets.even_split import even_split
from gitcc.widgets.remote_picker import missing_remotes_text, update_group_remote_button
from gitcc.widgets.status_stack import StatusStack
from gitcc.widgets.type_pills import fill_type_pills, type_pills_box
from gitcc.widgets.wrap_box import WrapBox
from gitcc.widgets.zoom_control import titled

# The project cards' texts at most this wide (characters), so several fit in a row.
CARD_CHARS = 40


class GroupPushPage(Adw.Bin):
    __gtype_name__ = "GitccGroupPushPage"

    __gsignals__ = {
        "push-requested": (GObject.SignalFlags.RUN_FIRST, None, (object,)),  # list[ProjectPush]
        "show-in-files-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),  # group path: the Files page
    }

    def __init__(self):
        super().__init__()
        self._group: GroupRepo | None = None
        self._items: list[ProjectPush] | None = None
        self._error: str | None = None
        self._token = 0
        self._diff_token = 0
        self._busy = False
        self._push_when_loaded = False
        self.connect("unmap", lambda *_: setattr(self, "_push_when_loaded", False))
        self._selected: TreeItem | None = None

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER,
                               css_classes=[STATEMENT],
                               margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                               margin_top=layout.GAP, margin_bottom=layout.GAP)
        title_row = Gtk.Box(spacing=layout.INNER)
        self._title = Sentence(hexpand=True)
        title_row.append(self._title)
        # The group's one remote choice: only names every project has (M17).
        self._remote_button = Gtk.MenuButton(valign=Gtk.Align.CENTER,
                                             tooltip_text="Choose the remote (the same name in every project)")
        title_row.append(self._remote_button)
        self._header.append(title_row)
        self._missing = Gtk.Label(xalign=0, wrap=True, visible=False, css_classes=["caption", "dim-label"])
        self._header.append(self._missing)
        # The project filter of the context band never narrows this page: the commits
        # shown are the commits sent (CLAUDE.md §3), so it says so while it is on.
        self._filter_note = Gtk.Label(label=summaries.PUSH_NOT_FILTERED, xalign=0, wrap=True, visible=False,
                                      css_classes=["caption", "dim-label"])
        self._header.append(self._filter_note)
        # One card per project in a grid of fixed rows and columns (owner, 2026-12-08:
        # one under the other took the whole page with many projects).
        self._rows = WrapBox(spacing=layout.INNER, row_spacing=layout.INNER, grid=True)
        self._header.append(self._rows)
        self._types = type_pills_box()
        self._header.append(self._types)
        page.append(self._header)

        # -- body: commits and files on the left, diff on the right ---------------------
        self._commits = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self._commits.add_css_class("navigation-sidebar")
        commits_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._commits_title = self._section_title("Outgoing commits")
        commits_scroll = Gtk.ScrolledWindow(child=self._commits, vexpand=True)
        commits_box.append(titled(self._commits_title, commits_scroll, "Outgoing commits"))
        commits_box.append(commits_scroll)
        self._tree = ChangeTreeView(checkable=False, empty_title="No files",
                                    empty_description="The outgoing commits change no files.",
                                    menu=[("Show in Workspace", "files")])
        self._tree.connect("selection-changed", self._on_file_selected)
        self._tree.connect("row-action", lambda _t, _action, item: self.emit("show-in-files-requested", item.path))
        files_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        files_box.append(Gtk.Separator())
        self._files_title = self._section_title("Files")
        files_box.append(titled(self._files_title, self._tree, "Files"))
        files_box.append(self._tree)
        left = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL, start_child=commits_box,
                         end_child=files_box, position=220, shrink_start_child=False, shrink_end_child=False)
        self._diff = DiffView(titles=("Changes", "Inside the commits, not in the final state"),
                              empty_description="The selection has no changes.")
        self._body = Gtk.Paned(start_child=panel(left, start=0, end=layout.INNER),
                               end_child=panel(self._diff, start=layout.INNER, end=0),
                               position=420, shrink_start_child=False, shrink_end_child=False,
                               margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN)
        even_split(self._body)  # half and half at the start (owner, 2026-12-19); 420 until then

        self._stack = StatusStack(self._body, "go-up-symbolic", "Listing the outgoing commits of every project…")
        page.append(self._stack)

        page.append(Gtk.Separator(margin_top=layout.INNER))
        bar = Gtk.Box(spacing=layout.GAP, margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                      margin_top=layout.GAP, margin_bottom=layout.GAP)
        self._command = Gtk.Label(xalign=0, selectable=True, hexpand=True, wrap=True,
                                  css_classes=["monospace", "caption"])
        bar.append(self._command)
        self._push_button = Gtk.Button(label="Push", valign=Gtk.Align.CENTER, css_classes=["suggested-action"])
        self._push_button.connect("clicked", lambda *_: self._on_push_clicked())
        bar.append(self._push_button)
        page.append(bar)
        self.set_child(page)
        self.connect("map", lambda *_: self.load())
        self._render()

    @staticmethod
    def _section_title(text: str) -> Gtk.Label:
        return Gtk.Label(label=text, xalign=0, margin_start=12, margin_top=6, margin_bottom=6,
                         css_classes=["heading"])

    # -- public API -----------------------------------------------------------------

    def set_group(self, group: GroupRepo | None) -> None:
        self._group = group
        self._push_when_loaded = False  # a shortcut pressed for another group
        self._items = None
        self._error = None
        self._tree.reset()
        self._filter_note.set_visible(False)
        self._render()

    def set_project_filter_on(self, on: bool) -> None:
        """The project filter (the sidebar's rows) narrows the other pages: here only a note,
        everything stays listed (the commits shown are the commits sent)."""
        self._filter_note.set_visible(on)

    def update(self) -> None:
        """After every refresh of the group (or of one of its projects)."""
        self._update_remote_menu()
        if self.get_mapped():
            self.load()

    def request_push(self) -> None:
        """Ctrl+Shift+P, or Retry failed: push once what it would push is listed again."""
        self._push_when_loaded = True
        self.load()

    def set_group_tint(self, group_color: str | None) -> None:
        set_group_tint(self._header, group_color)

    def set_narrow(self, narrow: bool) -> None:
        self._body.set_orientation(Gtk.Orientation.VERTICAL if narrow else Gtk.Orientation.HORIZONTAL)

    def focus_default(self) -> None:
        self._push_button.grab_focus()

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._render()

    @property
    def busy(self) -> bool:
        return self._busy

    # -- loading --------------------------------------------------------------------

    def load(self) -> None:
        group = self._group
        self._token += 1
        if group is None:
            return
        token = self._token
        if self._items is None:
            self._stack.loading_soon()
        background.start(self._load(group, token))

    async def _load(self, group: GroupRepo, token: int) -> None:
        try:
            items = await group.push_items()
        except (GitError, ValueError) as exc:
            if token == self._token:
                self._error = explain(exc)
                self._items = None
                self._push_when_loaded = False  # milestone 24 audit, H1: never later
                self._render()
            return
        if token != self._token or group is not self._group:
            return
        changed = items != self._items
        self._items, self._error = items, None
        if changed:
            self._fill()
        self._render()
        wanted, self._push_when_loaded = self._push_when_loaded, False
        if wanted and self.get_mapped():
            self._on_push_clicked()

    # -- content --------------------------------------------------------------------

    def _update_remote_menu(self) -> None:
        group = self._group
        choice = group.remote_choice() if group else None
        update_group_remote_button(self._remote_button, choice, group.remote if group else None)
        # Names one project lacks are not offered; say why (M15).
        missing = missing_remotes_text(choice)
        self._missing.set_label(missing)
        self._missing.set_visible(bool(missing))

    def _fill(self) -> None:
        """Rows per project, the commits of every project, the files of every project
        (each under its label), and the types of everything sent."""
        items = self._items or []
        while (child := self._rows.get_first_child()) is not None:
            self._rows.remove(child)
        for item in items:
            self._rows.append(self._project_row(item))
        self._commits.remove_all()
        for item in items:
            if not item.will_push or item.outgoing is None:
                continue
            for entry in item.outgoing.commits:
                self._commits.append(CommitRow(entry, project=item.label))
        files = tuple(prefixed(f, item.label) for item in items
                      if item.will_push and item.outgoing is not None and item.outgoing.changes is not None
                      for f in item.outgoing.changes.files)
        self._files_title.set_label(f"Files · {len(files)}" if files else "Files")
        self._tree.set_tree(build_tree(files))
        fill_type_pills(self._types, files, self._tree)
        self._load_diff()

    def _project_row(self, item: ProjectPush) -> Gtk.Widget:
        """"my-project → origin/feature · 2 commits" with every push URL, in the remote
        color; a project not pushed says why (warning when it is a problem)."""
        # A card of the grid (WrapBox): the project and its status on the first line,
        # then the push URLs from the card's left edge, using its whole width; texts
        # wrap (at most CARD_CHARS wide when the cell is measured), a push URL too,
        # but it is always shown whole (CLAUDE.md §3).
        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, css_classes=["gitcc-frame"])
        top = Gtk.Box(spacing=layout.INNER)
        if item.will_push:
            row.add_css_class(BranchKind.REMOTE.css_class)
        elif item.problem:
            row.add_css_class("gitcc-warning")
            top.append(Gtk.Image(icon_name="dialog-warning-symbolic", css_classes=["warning"],
                                 valign=Gtk.Align.START))
        top.append(Gtk.Label(label=item.label, css_classes=["heading"], valign=Gtk.Align.START))
        status = Gtk.Label(label=item.status, xalign=0, wrap=True, hexpand=True, max_width_chars=CARD_CHARS)
        if not item.will_push and not item.problem:
            status.add_css_class("dim-label")
        top.append(status)
        row.append(top)
        if item.will_push:
            urls = item.plan.urls
            caption = f"pushes to {len(urls)} push URLs:" if len(urls) > 1 else "pushes to:"
            row.append(Gtk.Label(label=f"{caption}\n" + "\n".join(urls or ("(no push URL configured)",)),
                                 xalign=0, selectable=True, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                                 max_width_chars=CARD_CHARS, css_classes=["monospace", "caption"]))
            notes = []
            if item.plan.set_upstream:
                notes.append(f"becomes the upstream of {item.plan.local}")
            if item.plan.other_branch:
                notes.append(f"not the upstream of {item.plan.local}: you will be asked to confirm")
            if item.plan.history_only:
                notes.append(f"{len(item.plan.history_only)} file(s) marked H are sent inside the commits")
            if notes:
                row.append(Gtk.Label(label="; ".join(notes), xalign=0, wrap=True, max_width_chars=CARD_CHARS,
                                     css_classes=["caption", "dim-label"]))
        return row

    def _render(self) -> None:
        group, items = self._group, self._items
        if group is None:
            return
        pushing = [i for i in items or () if i.will_push]
        commits = sum(i.count for i in pushing)
        self._title.set_parts(["Push from", Chip(group.branch, BranchKind.CURRENT), "→",
                               f"in {summaries.plural(len(group.members), 'project')}",
                               Dim(summaries.plural(commits, "commit") if items is not None else "listing…")])
        self._command.set_label("\n".join(f"{i.label}: {display_command(['git', *i.plan.args()])}"
                                          for i in pushing))
        self._push_button.set_label(
            f"Push {summaries.plural(commits, 'commit')} in {summaries.plural(len(pushing), 'project')}"
            if pushing else "Push")
        self._push_button.set_sensitive(bool(pushing) and not self._busy)
        if self._error:
            self._stack.show_message("Cannot list the outgoing commits", self._error)
        elif items is None:
            pass  # loading: the spinner appears after 300 ms
        elif group.remote is None:
            self._stack.show_message("No remote that every project has",
                                     "A group pushes to the same remote name in every project. Add a remote "
                                     "with the same name (for example origin) where it is missing.")
        elif not pushing:
            self._stack.show_message("Nothing to push",
                                     "No project has commits to push to its remote branch; the rows above "
                                     "say why for each project.")
        else:
            self._stack.show_body()

    # -- diff pane ------------------------------------------------------------------

    def _on_file_selected(self, _tree, item: TreeItem | None) -> None:
        self._diff.scroll_to_top()
        self._selected = item
        self._load_diff()

    def _load_diff(self) -> None:
        item = self._selected
        self._diff_token += 1
        if item is None or self._group is None or not self._items:
            self._diff.show_message("No file selected", "Select a file or folder to see its changes.")
            return
        background.start(self._show_diff(self._diff_token, item))

    async def _show_diff(self, token: int, item: TreeItem) -> None:
        """Each project's part of the selection, under its label when several."""
        group, by_label = self._group, {i.label: i for i in self._items or ()}
        try:
            split = split_paths(list(item.unstage_paths), group.labels)
        except ValueError:
            split = {}
        texts, inside = [], []
        try:
            for label, paths in split.items():
                project = by_label.get(label)
                if project is None or project.outgoing is None or project.outgoing.changes is None:
                    continue
                repo, changes = group.member(label), project.outgoing.changes
                paths = [] if "." in paths else paths  # the whole project
                head = f"### {label}\n" if len(split) > 1 else ""
                text = await repo.diff_changes(changes, paths)
                if text:
                    texts.append(head + text)
                prefixes = tuple(p.rstrip("/") for p in paths)
                history = [f.path for f in changes.files if f.kind == "history"
                           and (not paths or any(f.path == p or f.path.startswith(f"{p}/") for p in prefixes))]
                if history and project.outgoing.revs:
                    patch = await repo.history_diff(project.outgoing.revs, history)
                    if patch:
                        inside.append(head + patch)
        except GitError as exc:
            if token == self._diff_token:
                self._diff.show_message("Cannot show the diff", explain(exc))
            return
        if token == self._diff_token:
            self._diff.set_diff("\n".join(texts), "\n".join(inside))

    # -- push -----------------------------------------------------------------------

    def _on_push_clicked(self) -> None:
        if self._push_button.get_sensitive() and self._items:
            self._busy = True  # until the window reports the result with set_busy(False)
            self._render()
            self.emit("push-requested", list(self._items))
