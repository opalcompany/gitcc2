"""One commit in the explorer window (full spec §9 M24, approved 2026-12-04).

    summary · author <email> · date · id [Copy id]
    where it is ("only on origin/feature", "already in develop", "in both")
    the full message (folded)
    ( Changes │ Browse │ ⇄ Compare content )   ⌕ name filter
    files (tree)  /  diff or the file's content
    [Cherry-pick into <current>…]   (left half only)

Changes: the files the commit changed (merges: against the first parent). Browse:
every file as it was at that commit, those that differ from the other half marked.
⇄ Compare content: the files that differ between this commit and what the other half
shows (its open commit, else its branch's tip). Read-only; the cherry-pick is only
requested here (a signal), the window asks and runs it. Taking one file from a commit
is the Files page's "Use this version…" (M26: Copy file moved there).
"""

from __future__ import annotations

import time
from collections.abc import Callable

from gi.repository import GObject, Gtk, Pango

from gitcc.git.models import ChangeSet, CompareCommit, FileChange
from gitcc.git.repo import Repo
from gitcc.git.runner import GitError, explain
from gitcc.widgets import background, layout
from gitcc.widgets.change_tree import TreeItem, build_tree, diff_paths, files_under
from gitcc.widgets.change_tree_view import ChangeTreeView
from gitcc.widgets.commit_filter import name_matches, parse_patterns
from gitcc.widgets.commit_tab import CommitTab
from gitcc.widgets.file_preview import FilePreview
from gitcc.widgets.summaries import relative_time
from gitcc.widgets.timeline import Tab

# "⇄ Compare content" (owner, 2026-12-21: "Other side" did not say it compares the
# two commits' contents, whatever the history between them).
TABS = (("changes", "Changes"), ("browse", "Browse"), ("other", "⇄ Compare content"))


class CommitView(Gtk.Box):
    __gtype_name__ = "GitccCommitView"

    __gsignals__ = {
        "cherry-pick-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),  # full id
        "toast": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self, repo: Repo, commit: CompareCommit, where: str, other_oid: Callable[[], str | None],
                 other_name: str, actions: tuple[str, str] | None = None, pick_problem: str | None = None,
                 tab: Tab | None = None, tab_start: bool = False, no_other: str | None = None):
        """`where`: the sentence saying where the commit is. `other_oid()`: the
        commit the other half shows (⇄ Other side). `actions`: (source, current)
        names on the left half, which offers Cherry-pick; None on the right and in the
        Files page's "Open commit…". `pick_problem`: why this commit cannot be
        cherry-picked, or None.
        `tab`: the colored tab of its row (M25), shown larger next to the summary:
        after it, or before it mirrored (`tab_start`, the right half) like the row.
        `no_other`: why there is nothing to compare with (group mode, a project
        without the other branch, owner 2026-12-08): ⇄ Other side is off with these
        words, and Browse does not speak of differences."""
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER,
                         margin_start=layout.GAP, margin_end=layout.GAP, margin_bottom=layout.GAP)
        self._repo = repo
        self.commit = commit
        self._other_oid = (lambda: None) if no_other else other_oid
        self._other_name = other_name
        self._no_other = no_other
        self._changes: dict[str, ChangeSet | None] = {}
        self._files: dict[str, tuple[FileChange, ...]] = {}
        self._selected: TreeItem | None = None
        self._token = 0  # the selected file's diff or content
        self._tab_token = 0  # a tab's file list
        self._tab = "changes"

        self._summary = Gtk.Label(label=commit.summary, xalign=0, wrap=True, css_classes=["title-4"],
                                  selectable=True, hexpand=True)
        title = Gtk.Box(spacing=layout.INNER)
        if tab is not None and tab_start:
            title.append(CommitTab(tab, width=52, height=40, mirrored=True))
        title.append(self._summary)
        if tab is not None and not tab_start:
            title.append(CommitTab(tab, width=52, height=40))
        self.append(title)
        meta = Gtk.Box(spacing=layout.INNER)
        exact = time.strftime("%Y-%m-%d %H:%M", time.localtime(commit.timestamp))
        self._when = f"{relative_time(commit.timestamp)} ({exact}) · {commit.short}"
        self._meta = Gtk.Label(label=f"{commit.author} · {self._when}", xalign=0, wrap=True, hexpand=True,
                               css_classes=["caption", "dim-label"], selectable=True)
        meta.append(self._meta)
        copy = Gtk.Button(label="Copy id", css_classes=["flat"], valign=Gtk.Align.CENTER,
                          tooltip_text=commit.oid)
        copy.connect("clicked", lambda *_: (self.get_clipboard().set(commit.oid),
                                            self.emit("toast", f"Copied {commit.oid}")))
        meta.append(copy)
        self.append(meta)
        self.append(Gtk.Label(label=where, xalign=0, wrap=True, css_classes=["caption-heading"]))
        self._body = Gtk.Label(xalign=0, wrap=True, selectable=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        self._message = Gtk.Expander(label="Full message", child=self._body, visible=False)
        self.append(self._message)

        tabs = Gtk.Box(spacing=layout.INNER)
        switcher = Gtk.Box(css_classes=["linked"])
        self._tab_buttons: dict[str, Gtk.ToggleButton] = {}
        first = None
        for name, label in TABS:
            button = Gtk.ToggleButton(label=label)
            if first is not None:
                button.set_group(first)
            first = first or button
            button.connect("toggled", lambda b, n=name: b.get_active() and self._set_tab(n))
            switcher.append(button)
            self._tab_buttons[name] = button
        self._tab_buttons["other"].set_tooltip_text(no_other or f"What differs from {other_name}")
        self._tab_buttons["other"].set_sensitive(no_other is None)
        tabs.append(switcher)
        self._search = Gtk.SearchEntry(placeholder_text="Filter by name: *.py  src/  !test/", hexpand=True)
        self._search.connect("search-changed", lambda *_: self._render_tree())
        tabs.append(self._search)
        self.append(tabs)
        self._totals = Gtk.Label(xalign=0, css_classes=["caption", "dim-label"])
        self.append(self._totals)

        self._tree = ChangeTreeView(checkable=False, empty_title="No files", empty_description="")
        self._tree.connect("selection-changed", self._on_selected)
        self._preview = FilePreview()
        paned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL, start_child=self._tree, end_child=self._preview,
                          vexpand=True, shrink_start_child=False, shrink_end_child=False, position=220)
        self.append(paned)

        if actions is not None:
            _source, current = actions
            bar = Gtk.Box(spacing=layout.INNER, halign=Gtk.Align.END)
            pick = Gtk.Button(label=f"Cherry-pick into {current}…", sensitive=pick_problem is None,
                              css_classes=["suggested-action"],
                              tooltip_text=pick_problem or f"Copy this commit onto {current} (origin recorded)")
            pick.connect("clicked", lambda *_: self.emit("cherry-pick-requested", commit.oid))
            bar.append(pick)
            self.append(bar)

        background.start(self._load_info())
        self._tab_buttons["changes"].set_active(True)  # loads the first tab

    # -- loading --------------------------------------------------------------------

    async def _load_info(self) -> None:
        try:
            info = await self._repo.commit_info(self.commit.oid)
        except (GitError, ValueError):
            return
        self._meta.set_label(f"{info.author} <{info.email}> · {self._when}")
        self._body.set_label(info.body)
        self._message.set_visible(bool(info.body))
        if len(info.parents) > 1:
            self._summary.set_tooltip_text("A merge commit: its changes are shown against its first parent")

    def _set_tab(self, name: str) -> None:
        self._tab = name
        self._selected = None
        self._tree.reset()  # every folder collapsed, in every tab (owner, 2026-12-08)
        if name == "browse":
            self._preview.show_content_message("No file selected", "Select a file to see its content at this commit.")
        else:
            self._preview.show_diff_message("No file selected", "Select a file or folder to see its changes.")
        if name in self._files:
            self._render_tree()
            return
        self._totals.set_label("Loading…")
        self._tab_token += 1
        background.start(self._load_tab(name, self._tab_token))

    async def _load_tab(self, name: str, token: int) -> None:
        oid = self.commit.oid
        try:
            if name == "changes":
                changes = await self._repo.commit_changes(oid)
                files = changes.files
            elif name == "other":
                other = self._other_oid()
                changes = await self._repo.changes_between(other, oid) if other else None
                files = changes.files if changes else ()
            else:
                other = self._other_oid()
                paths = await self._repo.tree_files(oid)
                differ = {}
                if other:
                    differ = {c.path: c for c in (await self._repo.changes_between(other, oid)).files}
                changes = None
                files = tuple(differ.get(p) or FileChange(p, ".", ".", "unchanged",
                                                          note="the same on both sides" if other else None)
                              for p in paths)
        except (GitError, ValueError) as exc:
            if token == self._tab_token:
                self._totals.set_label(f"Cannot read it: {explain(exc)}")
            return
        self._changes[name], self._files[name] = changes, files
        if self._tab == name:
            self._render_tree()

    def _shown_files(self) -> list[FileChange]:
        include, exclude = parse_patterns(self._search.get_text())
        return [f for f in self._files.get(self._tab, ()) if name_matches(f.path, include, exclude)]

    def _render_tree(self) -> None:
        files = self._shown_files()
        every = self._files.get(self._tab, ())
        if self._tab == "browse" and self._no_other:
            text = f"{len(every)} files at this commit"
        elif self._tab == "browse":
            differ = sum(1 for f in every if f.kind != "unchanged")
            text = f"{len(every)} files at this commit · {differ} differ from {self._other_name}"
        elif self._tab == "other":
            text = f"{len(every)} files differ from {self._other_name}"
        else:
            text = f"{len(every)} files changed by this commit"
        if len(files) != len(every):
            text += f" · showing {len(files)}"
        self._totals.set_label(text)
        self._tree.set_tree(build_tree(files))

    # -- selection ------------------------------------------------------------------

    def _on_selected(self, _tree, item: TreeItem | None) -> None:
        self._selected = item
        if item is None:
            return
        self._token += 1
        if self._tab == "browse":
            if item.is_folder:
                self._preview.show_content_message(f"{item.path}/", "Select a file to see its content.")
                return
            background.start(self._show_content(item.path, self._token))
            return
        changes = self._changes.get(self._tab)
        if changes is None:
            return
        paths = diff_paths(files_under(self._files[self._tab], item.path, item.is_folder))
        background.start(self._show_diff(changes, paths, self._token))

    async def _show_diff(self, changes: ChangeSet, paths: list[str], token: int) -> None:
        try:
            text = await self._repo.diff_changes(changes, paths)
        except GitError as exc:
            if token == self._token:
                self._preview.show_diff_message("Cannot show the diff", explain(exc))
            return
        if token == self._token:
            self._preview.show_diff(text)

    async def _show_content(self, path: str, token: int) -> None:
        try:
            content = await self._repo.file_content(self.commit.oid, path)
        except (GitError, ValueError) as exc:
            if token == self._token:
                self._preview.show_content_message("Cannot read the file", explain(exc))
            return
        if token == self._token:
            self._preview.show_content(content)
