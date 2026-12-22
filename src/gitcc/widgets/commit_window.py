"""The commit window (M38, full spec §9 "M38 The commit window", approved
2026-12-22): one modal window for one commit, not split in two.

    a1b2c3d  Fix login                                        (header bar)
    summary · author · date · Copy id
    on [develop_local] · not in [develop]        (CommitHeader, chips)
    [ Look ] [ Actions ]
    Look:    ( Changes | Browse | Compare with… )  (explorer_commit.CommitView)
             Compare with: [ tip of develop ▾ ]  ▸ 5 commits between
    Actions: Copy this commit onto [ develop_local (you are on it) ▾ ]
             dry run: applies cleanly · 2 files          [ Copy onto … ]

Look changes nothing. Compare with… takes a branch's tip or any commit (search by
id or summary); Actions need a destination, a local branch (a commit is never
written into, a remote branch would be a push). The copy: `Repo.copy_preview`
(dry run), the summary (CLAUDE.md §3), `Repo.copy_commit` with the id the dry
run saw. Group mode (owner, 2026-12-22): `repo` is the commit's project, the only
one touched, said in words.

Everything is asked and reported over this window (the main window is blocked
behind it). A copy onto the branch you are on that stops on conflicts closes it:
the Branches page shows the cherry-pick in progress.
"""

from __future__ import annotations

import asyncio

from gi.repository import Adw, GLib, Gtk

from gitcc import config
from gitcc.diagnostics import report_unexpected
from gitcc.git.merge import Badge
from gitcc.git.models import CopyPreview, LogEntry
from gitcc.git.repo import Repo
from gitcc.git.runner import GitError, explain
from gitcc.widgets import background, dialogs, layout, summaries
from gitcc.widgets.branch_style import Chip, Sentence
from gitcc.widgets.commit_rows import CommitRow
from gitcc.widgets.commit_window_text import (
    CompareChoice,
    between_detail,
    between_title,
    compare_choices,
    copy_done,
    copy_refused,
    copy_summary,
    dry_run_verdict,
    onto_choices,
    title_text,
    where_line,
)
from gitcc.widgets.confirm_dialog import show_summary
from gitcc.widgets.dry_run_line import DryRunLine
from gitcc.widgets.explorer_commit import CommitHeader, CommitView

SEARCH_DELAY_MS = 300
SEARCH_MIN_CHARS = 3  # fewer letters would find most of the history
BETWEEN_LIMIT = 50


class CommitWindow(Adw.Window):
    __gtype_name__ = "GitccCommitWindow"

    def __init__(self, main_window, repo: Repo, commit: LogEntry, compare_with: str | None = None,
                 project: str | None = None):
        """`repo`: the commit's repository (group mode: its project's, `project` its
        label). `compare_with`: the branch Compare with… starts from (the other
        panel's branch, a short name as `Repo.resolve_commit` takes it); default
        the branch you are on."""
        super().__init__(modal=True, transient_for=main_window, title=title_text(commit))
        width, height = main_window.get_width(), main_window.get_height()
        self.set_default_size(max(860, int(width * 0.85)), max(600, int(height * 0.9)))
        self._main = main_window
        self._repo = repo
        self.commit = commit
        self._project = project
        state = repo.state
        self._current = state.head.head if state is not None and not state.head.detached else None
        # A branch this repository does not have (group mode: a project shown as
        # context, without the other panel's branch) is never compared with.
        local, remote = self._names()
        if compare_with not in (*local, *remote):
            compare_with = None
        self._first = compare_with or self._current
        self._parents: int | None = None  # read with the commit's details
        self._holders: tuple[str, ...] = ()
        self._target_oid: str | None = None
        self._target_name = compare_with or self._current or "?"
        self._found: tuple[LogEntry, ...] = ()
        self._search_token = 0
        self._search_timer = 0
        self._check_token = 0
        self._preview: CopyPreview | None = None
        self._busy = False

        self._header = CommitHeader(commit, "Reading where it is…", summary_classes=("title-3",))
        self._header.connect("toast", lambda _h, text: self.toast(text))
        self._stack = Adw.ViewStack(vexpand=True)
        self._view = CommitView(repo, commit, "", lambda: self._target_oid, self._target_name, header=False,
                                compare_bar=self._build_compare_bar())
        self._view.connect("toast", lambda _v, text: self.toast(text))
        self._stack.add_titled_with_icon(self._view, "look", "Look", "edit-find-symbolic")
        self._stack.add_titled_with_icon(self._build_actions(), "actions", "Actions", "edit-copy-symbolic")
        switcher = Adw.ViewSwitcher(stack=self._stack, policy=Adw.ViewSwitcherPolicy.WIDE,
                                    halign=Gtk.Align.START, margin_start=layout.GAP)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.GAP)
        top = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER, margin_start=layout.GAP,
                      margin_end=layout.GAP, margin_top=layout.INNER)
        if project is not None:
            top.append(Gtk.Label(label=f"Project {project}", xalign=0, css_classes=["caption-heading"]))
        top.append(self._header)
        body.append(top)
        body.append(switcher)
        body.append(self._stack)
        self._toasts = Adw.ToastOverlay(child=body)
        toolbar = Adw.ToolbarView(content=self._toasts)
        toolbar.add_top_bar(Adw.HeaderBar())
        self.set_content(toolbar)
        self.connect("close-request", self._on_close)
        background.start(self._load())

    # -- Look: Compare with… --------------------------------------------------------

    def _build_compare_bar(self) -> Gtk.Widget:
        bar = Gtk.Box(spacing=layout.GAP)
        bar.append(Gtk.Label(label="Compare with:", css_classes=["dim-label"]))
        self._search = Gtk.SearchEntry(placeholder_text="Branch, commit id or words of its summary",
                                       width_chars=36)
        self._search.connect("search-changed", lambda *_: self._on_search())
        self._choices = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["navigation-sidebar"])
        self._choices.connect("row-activated", lambda _l, row: self._choose(row.choice))
        scroller = Gtk.ScrolledWindow(child=self._choices, min_content_height=260, max_content_height=420,
                                      propagate_natural_height=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER)
        box.append(self._search)
        box.append(scroller)
        self._popover = Gtk.Popover(child=box)
        self._popover.connect("show", lambda *_: (self._render_choices(), self._search.grab_focus()))
        self._target_button = Gtk.MenuButton(label=f"tip of {self._target_name}", popover=self._popover,
                                             tooltip_text="A branch's tip or any commit, by id or summary")
        bar.append(self._target_button)
        self._between_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER)
        self._between = Gtk.Expander(label="", child=self._between_box, hexpand=True)
        bar.append(self._between)
        return bar

    def _on_search(self) -> None:
        self._render_choices()
        if self._search_timer:
            GLib.source_remove(self._search_timer)
        self._search_timer = GLib.timeout_add(SEARCH_DELAY_MS, self._start_search)

    def _start_search(self) -> bool:
        self._search_timer = 0
        self._search_token += 1
        typed = self._search.get_text().strip()
        if len(typed) >= SEARCH_MIN_CHARS:
            background.start(self._find(typed, self._search_token))
        else:
            self._found = ()
            self._render_choices()
        return GLib.SOURCE_REMOVE

    async def _find(self, typed: str, token: int) -> None:
        try:
            found = await self._repo.find_commits(typed)
        except (GitError, ValueError):
            found = ()
        if token == self._search_token:
            self._found = found
            self._render_choices()

    def _render_choices(self) -> None:
        state = self._repo.state
        local = [b.name for b in state.local_branches] if state else []
        remote = [b.name for b in state.remote_branches] if state else []
        rows = compare_choices(local, remote, self._current, self._search.get_text(), self._found, self._first)
        while (child := self._choices.get_first_child()) is not None:
            self._choices.remove(child)
        for choice in rows:
            if choice.is_tip:  # the tips stand out: chips in their colors (owner: 99% of the time)
                content = Sentence()
                content.set_parts(["tip of", Chip(choice.text, choice.kind)], heading=False)
            else:
                content = Gtk.Label(label=choice.label, xalign=0, css_classes=["monospace"])
            row = Gtk.ListBoxRow(child=content, activatable=True)
            row.choice = choice
            self._choices.append(row)
        if not rows:
            self._choices.append(Gtk.ListBoxRow(child=Gtk.Label(label="Nothing found", css_classes=["dim-label"]),
                                                activatable=False))

    def _choose(self, choice: CompareChoice) -> None:
        self._popover.popdown()
        self._run(self._set_target(choice))

    async def _set_target(self, choice: CompareChoice) -> None:
        if choice.oid is not None:
            oid, name = choice.oid, f"commit {choice.oid[:7]}"
        else:
            oid, name = (await self._repo.resolve_commit(choice.text))[0], choice.text
        self._target_oid, self._target_name = oid, name
        self._target_button.set_label(choice.label if choice.oid is None else name)
        self._view.set_other(name)
        self._between.set_label("Counting the commits between…")
        between = await self._repo.compare_commits(self.commit.oid, oid, BETWEEN_LIMIT)
        if self._target_oid != oid:
            return  # another choice meanwhile
        here, there = len(between.only_here), len(between.only_there)
        self._between.set_label(between_title(here, there, between.truncated, name))
        while (child := self._between_box.get_first_child()) is not None:
            self._between_box.remove(child)
        for title, commits in zip(between_detail(here, there, name), (between.only_here, between.only_there)):
            self._between_box.append(Gtk.Label(label=title, xalign=0, css_classes=["heading"]))
            listing = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
            for entry in commits:
                listing.append(CommitRow(entry, selectable=False, activatable=False))
            if commits:
                self._between_box.append(listing)
        self._between.set_sensitive(bool(here or there))

    # -- Actions: Copy onto… ----------------------------------------------------------

    def _build_actions(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.GAP, margin_start=layout.GAP,
                      margin_end=layout.GAP, margin_bottom=layout.GAP)
        row = Gtk.Box(spacing=layout.GAP)
        row.append(Gtk.Label(label="Copy this commit onto", css_classes=["heading"]))
        state = self._repo.state
        local = [b.name for b in state.local_branches] if state else []
        self._onto = onto_choices(local, self._current)
        self._onto_dropdown = Gtk.DropDown.new_from_strings([c.label for c in self._onto])
        self._onto_dropdown.connect("notify::selected", lambda *_: self._check_copy())
        row.append(self._onto_dropdown)
        if self._project is not None:
            row.append(Gtk.Label(label=f"only in {self._project}", css_classes=["dim-label"],
                                 tooltip_text="A commit belongs to one project: the copy acts only there "
                                              "(owner, 2026-12-22), also in a linked group"))
        box.append(row)
        box.append(Gtk.Label(label="The copy is a new commit with the same changes and author; its message says "
                                   "where it came from (git cherry-pick -x). Onto another branch your files are "
                                   "not touched.", xalign=0, wrap=True, css_classes=["dim-label"]))
        self._dry = DryRunLine(caption=False)
        box.append(self._dry)
        self._copy_button = Gtk.Button(label="Copy onto…", halign=Gtk.Align.END, sensitive=False,
                                       css_classes=["suggested-action"])
        self._copy_button.connect("clicked", lambda *_: self._run(self._confirm_copy()))
        box.append(self._copy_button)
        return box

    def _onto_name(self) -> str | None:
        index = self._onto_dropdown.get_selected()
        return self._onto[index].name if 0 <= index < len(self._onto) else None

    def _refusal(self) -> str | None:
        state = self._repo.state
        if state is None or self._parents is None:
            return "Reading the commit…"
        local = [b.name for b in state.local_branches]
        return copy_refused(self._parents, self._onto_name(), self._holders, state, local)

    def _check_copy(self) -> None:
        """Whenever the destination or the repository changes: the reason it is
        off, or a new dry run."""
        self._preview = None
        self._check_token += 1
        onto = self._onto_name()
        self._copy_button.set_label(f"Copy onto {onto}…" if onto else "Copy onto…")
        self._copy_button.set_sensitive(False)
        reason = self._refusal()
        if reason is not None:
            self._dry.set_text(reason)
            return
        self._dry.set_running()
        background.start(self._dry_run(onto, self._check_token))

    async def _dry_run(self, onto: str, token: int) -> None:
        try:
            preview = await self._repo.copy_preview(self.commit.oid, onto)
        except (GitError, ValueError) as exc:
            if token == self._check_token:
                self._dry.set_failed(explain(exc))
            return
        if token != self._check_token:
            return
        verdict = dry_run_verdict(preview)
        badge = Badge.WARNING if verdict.warning else Badge.OK if verdict.can_copy else Badge.ERROR
        self._dry.set_verdict(verdict.text, badge)
        self._preview = preview if verdict.can_copy else None
        self._copy_button.set_sensitive(verdict.can_copy and not self._busy)

    async def _confirm_copy(self) -> None:
        """Checked and dry-run again right now, then the summary (§3); the copy uses
        the id of the destination this dry run saw (refused if it moves)."""
        onto = self._onto_name()
        state = await self._repo.refresh()
        self._holders = await self._repo.branches_containing(self.commit.oid)
        reason = self._refusal()
        if reason is not None:
            raise ValueError(reason)
        preview = await self._repo.copy_preview(self.commit.oid, onto)
        verdict = dry_run_verdict(preview)
        if not verdict.can_copy:
            raise ValueError(verdict.text)
        current = state.head.head if not state.head.detached else None
        protected = config.current()["safety.protected_branches"]
        show_summary(self, copy_summary(self.commit, preview, state, current, protected, self._project),
                     lambda: self._run(self._copy(preview)))

    async def _copy(self, preview: CopyPreview) -> None:
        self._busy = True
        self._copy_button.set_sensitive(False)
        try:
            new = await self._repo.copy_commit(self.commit.oid, preview.onto, preview.onto_oid)
        finally:
            self._busy = False
        if new is None:  # onto the branch you are on, stopped on conflicts
            self.close()
            self._main.toast("The copy stopped with conflicts: resolve them, then Continue or Abort on the "
                             "Branches page.")
            return
        self.toast(copy_done(self.commit, preview.onto, preview.on_current, self._project))
        await self._load_where()

    # -- loading ----------------------------------------------------------------------

    async def _load(self) -> None:
        try:
            info = await self._repo.commit_info(self.commit.oid)
        except (GitError, ValueError) as exc:
            self._show_problem("Cannot read the commit", exc)
            return
        self._header.show_info(info)
        self._parents = len(info.parents)
        await self._load_where()
        if self._first is not None:
            first = next((c for c in compare_choices(*self._names(), self._current, first=self._first)
                          if c.text == self._first), None)
            if first is not None:
                self._run(self._set_target(first))

    def _names(self) -> tuple[list[str], list[str]]:
        state = self._repo.state
        if state is None:
            return [], []
        return [b.name for b in state.local_branches], [b.name for b in state.remote_branches]

    async def _load_where(self) -> None:
        """Where the commit is, again after a copy (one more branch holds it), and
        what that means for Copy onto…."""
        try:
            self._holders = await self._repo.branches_containing(self.commit.oid)
        except (GitError, ValueError) as exc:
            self._header.set_where(f"Cannot tell where it is: {explain(exc)}")
            return
        local, remote = self._names()
        compared = (f"refs/heads/{self._first}" if self._first in local
                    else f"refs/remotes/{self._first}" if self._first in remote else None)
        self._header.set_where(where_line(self._holders, self._current, compared))
        self._check_copy()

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
        if isinstance(exc, GitError):
            dialogs.git_error(self, heading, exc.explanation, str(exc))
        else:
            dialogs.inform(self, heading, str(exc))

    def _on_close(self, *_args) -> bool:
        if self._search_timer:
            GLib.source_remove(self._search_timer)
            self._search_timer = 0
        self._repo.request_refresh()  # the pages show what a copy changed
        return False
