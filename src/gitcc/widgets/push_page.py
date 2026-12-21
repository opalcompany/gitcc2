"""Push page: outgoing commits and files to be pushed. See CLAUDE.md §4.5.

Top: one sentence saying exactly what will be pushed where, the command that will
run, and the Push button. Banner when the remote has commits we do not have.
Left: outgoing commits ("All outgoing changes" first) above the folder tree of the
files they change; selecting a commit narrows the tree to that commit.
Right: diff of the selected file or folder.

Outgoing commits are loaded only while the page is visible (and again on every
refresh while it is), so other pages do not pay for the extra queries. The page
only reports the push request; the window confirms and runs it.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

from gitcc.git.models import ChangeSet, Outgoing, RepoState
from gitcc.git.push_plan import (
    PushPlan,
    outgoing_matches,
    pending_push_ok,
    plan_push,
    push_request_key,
)
from gitcc.git.repo import Repo
from gitcc.git.runner import GitError, display_command, explain
from gitcc.widgets import background, layout, summaries, upstream_text
from gitcc.widgets.summaries import plural
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.branch_style import STATEMENT, BranchChip, Chip, Sentence, panel, set_group_tint
from gitcc.widgets.change_tree import TreeItem, build_tree, files_under
from gitcc.widgets.change_tree_view import ChangeTreeView
from gitcc.widgets.commit_rows import AllChangesRow, CommitRow
from gitcc.widgets.diff_view import DiffView
from gitcc.widgets.even_split import even_split
from gitcc.widgets.menus import popup_menu_at
from gitcc.widgets.remote_picker import remote_picker, update_remote_picker
from gitcc.widgets.status_stack import StatusStack
from gitcc.widgets.type_pills import fill_type_pills, type_pills_box
from gitcc.widgets.wrap_box import WrapBox
from gitcc.widgets.zoom_control import titled


class PushPage(Adw.Bin):
    __gtype_name__ = "GitccPushPage"

    __gsignals__ = {
        # (PushPlan, number of outgoing commits)
        "push-requested": (GObject.SignalFlags.RUN_FIRST, None, (object, int)),
        "undo-requested": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "show-in-files-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),  # path: the Files page (M26)
    }

    def __init__(self):
        super().__init__()
        self._repo: Repo | None = None
        self._state: RepoState | None = None
        self._plan = PushPlan(blocked="No repository open.")
        self._outgoing: Outgoing | None = None
        self._error: str | None = None  # loading the outgoing commits failed
        self._selected_oid: str | None = None  # None = all outgoing commits
        self._changes: ChangeSet | None = None  # what the file tree shows
        self._commit_cache: dict[str, ChangeSet] = {}  # commits never change
        self._selected_item: TreeItem | None = None
        self._load_token = 0
        self._files_token = 0
        self._diff_token = 0
        self._filling = False  # rebuilding the commit list (ignore selection signals)
        self._busy = False
        # Ctrl+Shift+P before the page had loaded: the push it was for (_push_key)
        self._push_when_loaded: tuple | None = None
        self.connect("unmap", lambda *_: setattr(self, "_push_when_loaded", None))
        # (remote, push URLs from `git remote get-url --push --all`, their fingerprint),
        # from the last load
        self._read_urls: tuple[str, tuple[str, ...], str | None] | None = None

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._header = self._build_header()
        page.append(self._header)

        # -- body: commits and files on the left, diff on the right ------------------
        self._commits = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self._commits.add_css_class("navigation-sidebar")
        self._commits.connect("row-selected", self._on_commit_selected)
        commits_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        commits_scroll = Gtk.ScrolledWindow(child=self._commits, vexpand=True)
        commits_box.append(titled(self._section_title("Outgoing commits"), commits_scroll, "Outgoing commits"))
        commits_box.append(commits_scroll)

        self._tree = ChangeTreeView(
            checkable=False,
            empty_title="No files",
            empty_description="The selected commits change no files.",
            menu=[("Show in Workspace", "files")],
        )
        self._tree.connect("selection-changed", self._on_file_selected)
        self._tree.connect("row-action", lambda _t, _action, item: self.emit("show-in-files-requested", item.path))
        files_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        files_box.append(Gtk.Separator())
        self._files_title = self._section_title("Files")
        files_box.append(titled(self._files_title, self._tree, "Files"))
        files_box.append(self._tree)

        left = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL, start_child=commits_box,
                         end_child=files_box, position=220,
                         shrink_start_child=False, shrink_end_child=False)
        # Second section: files marked H, sent inside the commits (CLAUDE.md §4.5).
        self._diff = DiffView(titles=("Changes", "Inside the commits, not in the final state"),
                              empty_description="The selection has no changes.")
        self._body = body = Gtk.Paned(start_child=panel(left, start=0, end=layout.INNER),
                         end_child=panel(self._diff, start=layout.INNER, end=0),
                         position=420, shrink_start_child=False, shrink_end_child=False,
                         margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN)
        even_split(body)  # half and half at the start (owner, 2026-12-19); 420 until then

        # A blocked push is said once, with the button that solves it (F2, M5).
        self._stack = StatusStack(body, "go-up-symbolic", "Listing the outgoing commits…")
        page.append(self._stack)
        self._action_separator = Gtk.Separator(margin_top=layout.INNER)
        page.append(self._action_separator)
        self._action_bar = self._build_action_bar()
        page.append(self._action_bar)
        self.set_child(page)

        actions = Gio.SimpleActionGroup()
        undo = Gio.SimpleAction.new("undo", None)
        undo.connect("activate", lambda *_: self.emit("undo-requested"))
        actions.add_action(undo)
        self.insert_action_group("push", actions)

        self.connect("map", lambda *_: self._load())
        self._render()

    def _build_header(self) -> Gtk.Widget:
        """What the push does (M5): sentence, every push URL, file types; the "remote has
        new commits" warning with Pull below them. The panel is in the open
        repository's group color (set_group, owner 2026-12-01); where the push goes
        keeps the remote color, as a frame around the URLs (no tint on a tint)."""
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER,
                       css_classes=[STATEMENT],
                       margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                       margin_top=layout.GAP, margin_bottom=layout.GAP)
        # One row (owner, 2026-12-15): the sentence on the left, where the push goes on
        # the right; stacked in a narrow window (set_narrow).
        self._title_row = Gtk.Box(spacing=layout.GAP)
        self._title = Sentence(hexpand=True, valign=Gtk.Align.CENTER)
        self._title_row.append(self._title)
        card.append(self._title_row)
        # Every push URL, always listed, also when there is one (CLAUDE.md §4.5). One
        # line (milestone 30): "Pushes to: ☁ origin · git@host:x.git ▾", several URLs
        # side by side, wrapping only when they do not fit; never folded or
        # ellipsized (§3: every push URL visible).
        urls = Gtk.Box(spacing=layout.GAP, css_classes=["gitcc-frame", BranchKind.REMOTE.css_class],
                       halign=Gtk.Align.END, valign=Gtk.Align.CENTER, hexpand=False)
        self._urls_caption = Gtk.Label(label="Pushes to:", xalign=0, valign=Gtk.Align.CENTER,
                                       css_classes=["caption-heading"])
        urls.append(self._urls_caption)
        self._urls = WrapBox(spacing=layout.INNER, valign=Gtk.Align.CENTER)
        self._urls_shown: tuple | None = None  # (remote, urls) the line was built for
        urls.append(self._urls)
        # Where the push goes can be changed right here: the same remote selection as
        # the branch bar's and the remote box's (every page follows).
        self._picker = remote_picker()
        urls.append(self._picker)
        self._urls_box = urls
        self._title_row.append(urls)
        # The branch on other remotes too (milestone 30): the target is a choice seen,
        # not a default missed; one click pushes there instead.
        self._also = Gtk.Box(spacing=layout.INNER, visible=False)
        self._also.append(Gtk.Image(icon_name="dialog-information-symbolic"))
        self._also_label = Gtk.Label(xalign=0, wrap=True)
        self._also.append(self._also_label)
        self._also_buttons = Gtk.Box(spacing=layout.INNER)
        self._also.append(self._also_buttons)
        self._also_shown: tuple | None = None
        card.append(self._also)
        # The files in the tree, counted by type (milestone 20; widgets/type_pills.py).
        self._types = type_pills_box()
        card.append(self._types)
        # Behind (F13): the warning and the button that solves it, in the header.
        self._behind = Gtk.Box(spacing=layout.INNER, visible=False,
                               css_classes=["gitcc-frame", "gitcc-warning"])
        self._behind.append(Gtk.Image(icon_name="dialog-warning-symbolic", css_classes=["warning"]))
        self._behind_label = Gtk.Label(xalign=0, hexpand=True, wrap=True)
        self._behind.append(self._behind_label)
        self._behind.append(Gtk.Button(label="Pull", action_name="win.pull", valign=Gtk.Align.CENTER))
        card.append(self._behind)
        self._note = Gtk.Label(xalign=0, wrap=True)
        self._note.add_css_class("caption")
        self._note.add_css_class("dim-label")
        card.append(self._note)
        return card

    def _build_action_bar(self) -> Gtk.Widget:
        """The exact command and the one primary action, bottom right (milestone 21)."""
        box = Gtk.Box(spacing=layout.GAP, margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                      margin_top=layout.GAP, margin_bottom=layout.GAP)
        self._command = Gtk.Label(xalign=0, selectable=True, hexpand=True,
                                  ellipsize=Pango.EllipsizeMode.MIDDLE)
        self._command.add_css_class("monospace")
        self._command.add_css_class("caption")
        box.append(self._command)
        self._push_button = Gtk.Button(label="Push", valign=Gtk.Align.CENTER)
        self._push_button.add_css_class("suggested-action")
        self._push_button.connect("clicked", self._on_push_clicked)
        box.append(self._push_button)
        return box

    @staticmethod
    def _section_title(text: str) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0, margin_start=12, margin_top=6, margin_bottom=6)
        label.add_css_class("heading")
        return label

    # -- public API -----------------------------------------------------------

    def set_repo(self, repo: Repo | None) -> None:
        self._repo = repo
        # A list still loading for the previous repository is dropped when it ends,
        # and its plan goes: never its commits or push URLs under this one (security
        # audit 2026-12-21; switching repository keeps the page since 2026-12-19).
        self._load_token += 1
        self._plan = PushPlan(blocked="No repository open." if repo is None else "Reading the repository…")
        self._push_when_loaded = None  # a shortcut pressed for another repository
        self._read_urls = None
        self._outgoing = None
        self._error = None
        self._selected_oid = None
        self._changes = None
        self._commit_cache.clear()
        self._tree.reset()
        self._fill_commits()
        self._tree.set_tree(build_tree(()))
        self._diff.show_message("No file selected", "Select a file or folder to see its changes.")
        self._render()

    def update(self, state: RepoState | None) -> None:
        """Called by the window after every refresh."""
        self._state = state
        update_remote_picker(self._picker, state)
        self._plan = self._with_read_urls(plan_push(state))
        self._render()
        if self.get_mapped():
            self._load()

    def request_push(self) -> None:
        """Keyboard shortcut: push as if the button were clicked, once the page has
        loaded what it would push (it may just have been opened).

        The request holds only for the push it was made for (milestone 24 audit, H1):
        this repository, branch, remote and remote branch, while the page stays open.
        A blocked plan, a failed load, another repository or leaving the page drops
        it, so a push never starts by itself later."""
        plan = self._plan
        if outgoing_matches(plan, self._outgoing) and self._push_button.get_sensitive():
            self._on_push_clicked()
        else:
            self._push_when_loaded = push_request_key(self._root(), plan)

    def _root(self):
        return self._repo.root if self._repo is not None else None

    def set_group(self, group_color: str | None) -> None:
        """Palette name of the open repository's group, or None."""
        set_group_tint(self._header, group_color)

    def set_narrow(self, narrow: bool) -> None:
        """Narrow window (M5): commits and files above, the diff below; the push URLs
        under the sentence, at the left."""
        self._body.set_orientation(Gtk.Orientation.VERTICAL if narrow else Gtk.Orientation.HORIZONTAL)
        self._title_row.set_orientation(Gtk.Orientation.VERTICAL if narrow else Gtk.Orientation.HORIZONTAL)
        self._title_row.set_spacing(layout.INNER if narrow else layout.GAP)
        self._urls_box.set_halign(Gtk.Align.START if narrow else Gtk.Align.END)

    def focus_default(self) -> None:
        """Initial focus (F18): the outgoing commits, else the status page's button."""
        if self._stack.get_visible_child_name() == "body":
            self._commits.grab_focus()
        else:
            self._stack.focus_button()

    def set_busy(self, busy: bool) -> None:
        """While a push runs, the button is off (no second push by double click)."""
        self._busy = busy
        self._render()

    @property
    def busy(self) -> bool:
        return self._busy

    @property
    def outgoing(self) -> Outgoing | None:
        """The outgoing commits listed for exactly the current push (the push
        summary's files and commits), else None."""
        return self._outgoing if outgoing_matches(self._plan, self._outgoing) else None

    # -- loading ------------------------------------------------------------------

    def _load(self) -> None:
        plan = self._plan
        self._load_token += 1
        if self._repo is None or plan.blocked or plan.target is None:
            self._push_when_loaded = None
            self._set_outgoing(None)
            return
        background.start(self._load_outgoing(self._repo, self._load_token, plan))

    def _with_read_urls(self, plan: PushPlan) -> PushPlan:
        """Show the push URLs read with get-url (what git really uses) instead of
        those of `git remote -v`, as long as they are for the same remote."""
        if self._read_urls is not None and plan.remote == self._read_urls[0]:
            return plan.with_urls(self._read_urls[1], self._read_urls[2])
        return plan

    async def _load_outgoing(self, repo: Repo, token: int, plan: PushPlan) -> None:
        try:
            outgoing, (urls, key) = await asyncio.gather(
                repo.outgoing(plan.local, plan.remote, plan.target if plan.exists else None),
                repo.push_urls_and_key(plan.remote),
            )
        except (GitError, ValueError) as exc:
            if token == self._load_token:
                self._error = explain(exc)
                self._push_when_loaded = None
                self._set_outgoing(None)
            return
        if token == self._load_token:
            self._error = None
            self._read_urls = (plan.remote, urls, key)
            self._plan = self._with_read_urls(self._plan)
            self._set_outgoing(outgoing)
            wanted, self._push_when_loaded = self._push_when_loaded, None
            if (pending_push_ok(wanted, self._root(), self._plan) and self.get_mapped()
                    and self._push_button.get_sensitive()):
                self._on_push_clicked()

    def _set_outgoing(self, outgoing: Outgoing | None) -> None:
        if outgoing == self._outgoing:
            self._render()  # same commits: keep the list, selection and tree as they are
            return
        self._outgoing = outgoing
        oids = {c.oid for c in outgoing.commits} if outgoing else set()
        if self._selected_oid not in oids:
            self._selected_oid = None
        self._fill_commits()
        self._show_files()
        self._render()

    def _fill_commits(self) -> None:
        self._filling = True
        try:
            self._commits.remove_all()
            out = self._outgoing
            if out is None or not out.commits:
                return
            self._commits.append(AllChangesRow(len(out.commits), out.truncated))
            for i, entry in enumerate(out.commits):
                row = CommitRow(entry)
                if i == 0:
                    self._add_undo_menu(row)
                self._commits.append(row)
            i = 0
            while (row := self._commits.get_row_at_index(i)) is not None:
                if row.oid == self._selected_oid:
                    self._commits.select_row(row)
                    break
                i += 1
        finally:
            self._filling = False

    def _add_undo_menu(self, row: CommitRow) -> None:
        """Right click on the newest outgoing commit: "Undo last commit…", only while
        the rules allow it (CLAUDE.md §4.4); otherwise there is no menu at all."""
        click = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)

        def pressed(gesture: Gtk.GestureClick, _n: int, x: float, y: float) -> None:
            state = self._state
            if state is None or not state.can_undo_last_commit or state.head.oid != row.oid:
                return
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            menu = Gio.Menu()
            menu.append("Undo last commit…", "push.undo")
            popup_menu_at(row, menu, x, y)

        click.connect("pressed", pressed)
        row.add_controller(click)

    def _on_commit_selected(self, _list, row: CommitRow | AllChangesRow | None) -> None:
        if self._filling or row is None:
            return
        if row.oid != self._selected_oid:
            self._selected_oid = row.oid
            self._show_files()

    def _show_files(self) -> None:
        self._files_token += 1
        oid = self._selected_oid
        if self._outgoing is None:
            self._set_changes(None)
        elif oid is None:
            self._set_changes(self._outgoing.changes)
        elif oid in self._commit_cache:
            self._set_changes(self._commit_cache[oid])
        elif self._repo is not None:
            background.start(self._load_commit(self._repo, self._files_token, oid))

    async def _load_commit(self, repo: Repo, token: int, oid: str) -> None:
        try:
            changes = await repo.commit_changes(oid)
        except GitError as exc:
            if token == self._files_token:
                self._diff.show_message("Cannot list the files of this commit", explain(exc))
            return
        self._commit_cache[oid] = changes
        if token == self._files_token:
            self._set_changes(changes)

    def _set_changes(self, changes: ChangeSet | None) -> None:
        self._changes = changes
        files = changes.files if changes else ()
        self._files_title.set_label(f"Files · {len(files)}" if files else "Files")
        self._tree.set_tree(build_tree(files))
        fill_type_pills(self._types, files, self._tree)
        self._load_diff()

    # -- diff pane ----------------------------------------------------------------

    def _on_file_selected(self, _tree, item: TreeItem | None) -> None:
        self._selected_item = item
        self._diff.scroll_to_top()
        self._load_diff()

    def _load_diff(self) -> None:
        item, changes = self._selected_item, self._changes
        self._diff_token += 1
        if item is None or changes is None or self._repo is None:
            self._diff.show_message("No file selected", "Select a file or folder to see its changes.")
            return
        # unstage_paths: the item's path plus the old path of renames, so a renamed
        # file shows as a rename instead of an added file.
        paths = list(item.unstage_paths)
        # Files marked H under the selection: their commits, patch by patch.
        history = [f.path for f in files_under(changes.files, item.path, item.is_folder) if f.kind == "history"]
        revs = self._outgoing.revs if self._outgoing is not None else ()
        background.start(self._show_diff(self._repo, self._diff_token, changes, paths,
                                              history if revs else [], revs))

    async def _show_diff(self, repo: Repo, token: int, changes: ChangeSet, paths: list[str],
                         history: list[str], revs: tuple[str, ...]) -> None:
        try:
            text = await repo.diff_changes(changes, paths)
            inside = await repo.history_diff(revs, history) if history else ""
        except GitError as exc:
            if token == self._diff_token:
                self._diff.show_message("Cannot show the diff", explain(exc))
            return
        if token == self._diff_token:
            self._diff.set_diff(text, inside)

    # -- header -------------------------------------------------------------------

    def _render(self) -> None:
        plan = self._plan
        # A list made for another target (still loading the new one) counts as none.
        out = self._outgoing if outgoing_matches(plan, self._outgoing) else None
        self._behind_label.set_label(
            f"Remote has {plural(plan.behind, 'new commit')}. Pull first." if plan.behind else "")
        self._behind.set_visible(plan.behind > 0)

        # Blocked: said once, in the status page, with the button that solves it (F2).
        blocked = bool(plan.blocked)
        self._header.set_visible(not blocked)
        self._action_bar.set_visible(not blocked)
        self._action_separator.set_visible(not blocked)
        if blocked:
            self._push_button.set_sensitive(False)
            step = summaries.push_blocked_step(plan.blocked, plan.urls)
            self._stack.show_message(step.title, step.description, step.button, step.action)
            return

        local, target = Chip(plan.local, BranchKind.CURRENT), Chip(plan.target, BranchKind.REMOTE)
        count = len(out.commits) if out else 0
        if out is not None and out.truncated:
            commits = f"more than {count} commits"
        else:
            commits = plural(count, "commit")
        if out is None:
            title = ["Push", local, "→", target]
        elif not plan.exists and count == 0:
            title = ["Create the branch", target, "at the same commit as", local]
        elif not plan.exists:
            title = [f"Push {commits} from", local, "→ new branch", target]
        elif count == 0:
            title = ["Nothing to push:", target, "already has every commit of", local]
        else:
            title = [f"Push {commits} from", local, "→", target]
        self._title.set_parts(title)
        self._urls_caption.set_label(f"Pushes to {len(plan.urls)} push URLs:" if plan.many_urls
                                     else "Pushes to:")
        self._fill_urls(plan.remote, plan.urls)
        self._fill_also(plan.local, upstream_text.also_on(self._state, plan.local, plan.remote))

        self._command.set_label(display_command(["git", *plan.args()]))
        self._command.set_visible(True)
        notes = []
        if plan.set_upstream:
            notes.append(f"After the push, {plan.target} becomes the upstream of {plan.local}.")
        if plan.other_branch:
            tracks = f"it tracks {plan.upstream}" if plan.upstream else "it has no upstream"
            notes.append(f"{plan.target} is not the upstream of {plan.local} ({tracks}): "
                         "you will be asked to confirm.")
        elif plan.many_urls:
            notes.append(f"{plan.remote} has {len(plan.urls)} push URLs, and one push goes to "
                         "all of them: you will be asked to confirm.")
        if out is not None and out.history_only:
            n = len(out.history_only)
            it, is_ = ("it", "is") if n == 1 else ("them", "are")
            notes.append(f"{plural(n, 'file')} marked H {is_} not in the final state, but the "
                         f"commits contain {it}: the push sends {it} too.")
        self._note.set_label(" ".join(notes))
        self._note.set_visible(bool(notes))

        # Only a list made for exactly this push (CLAUDE.md §3): while the list for a
        # newly chosen target is loading, the old one must not be pushed.
        can_push = out is not None and (count > 0 or not plan.exists)
        self._push_button.set_sensitive(can_push and not self._busy)
        self._push_button.set_label(f"Push {commits}" if out is not None and count else "Push")

        if self._error:
            self._stack.show_message("Cannot list the outgoing commits", self._error)
        elif out is None:
            self._stack.loading_soon()  # a spinner once it takes more than 300 ms (F7)
        elif count == 0:
            if plan.exists:
                self._stack.show_message("Everything is pushed", f"{plan.target} is up to date with {plan.local}.")
            else:
                self._stack.show_message(
                    "No new commits", f"Pushing creates {plan.target} pointing at the same commit as {plan.local}.")
        else:
            self._stack.show_body()

    def _fill_urls(self, remote: str | None, urls: tuple[str, ...]) -> None:
        """"☁ origin · url · url": the remote's chip, then every push URL (already
        redacted by the plan), each selectable; rebuilt only when they change."""
        key = (remote, urls)
        if key == self._urls_shown:
            return
        self._urls_shown = key
        self._urls.remove_all()
        if remote:
            self._urls.append(BranchChip(remote, BranchKind.REMOTE))
        for url in urls or ("(no push URL configured)",):
            self._urls.append(Gtk.Label(label="·", css_classes=["dim-label"]))
            self._urls.append(Gtk.Label(label=url, xalign=0, selectable=True, wrap=True,
                                        wrap_mode=Pango.WrapMode.WORD_CHAR, css_classes=["monospace"]))

    def _fill_also(self, local: str | None, remotes: tuple[str, ...]) -> None:
        """"develop is also on nas  [Push to nas instead]" (milestone 30)."""
        self._also.set_visible(bool(remotes and local))
        key = (local, remotes)
        if key == self._also_shown or not remotes or not local:
            return
        self._also_shown = key
        self._also_label.set_label(upstream_text.also_on_text(local, remotes))
        while (child := self._also_buttons.get_first_child()) is not None:
            self._also_buttons.remove(child)
        for name in remotes:
            button = Gtk.Button(label=f"Push to {name} instead", valign=Gtk.Align.CENTER,
                                action_name="win.select-remote", action_target=GLib.Variant("s", name))
            self._also_buttons.append(button)

    def _on_push_clicked(self, *_args) -> None:
        out = self._outgoing
        if self._push_button.get_sensitive() and outgoing_matches(self._plan, out):
            self._busy = True  # until the window reports the result with set_busy(False)
            self._render()
            # The push checks that the branch still points at the commit the list was
            # made from, and that the URLs are still the ones shown here. The paths
            # inside the commits go to the sensitive files check.
            plan = replace(self._plan, tip=out.tip, sent_paths=out.sent_paths,
                           history_only=out.history_only, remote_refs=out.remote_refs)
            self.emit("push-requested", plan, len(self._outgoing.commits))

    def show_changed_urls(self, remote: str, urls: tuple[str, ...], key: str | None = None) -> None:
        """The push was refused because the URLs changed: show the new ones at once
        (with their fingerprint: the next push is compared with these)."""
        self._read_urls = (remote, urls, key)
        self._plan = self._with_read_urls(self._plan)
        self._render()
