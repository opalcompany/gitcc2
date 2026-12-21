"""A merge or cherry-pick stopped on conflicts. See CLAUDE.md §4.6 and §4.10.

Shown by the Branches page instead of the comparison, whether the app or the
terminal started the operation: what happened in plain words, the conflicted
files, and Open folder / Refresh / Abort, plus Continue for a cherry-pick (enabled
once no conflicted file is left, i.e. all are resolved and staged).
"""

from __future__ import annotations

from gi.repository import Adw, GLib, GObject, Gtk

from gitcc import system
from gitcc.git.models import CherryPickProgress, Operation, RepoState
from gitcc.git.repo import Repo
from gitcc.git.runner import GitError
from gitcc.widgets import background, layout
from gitcc.widgets.summaries import plural


class InProgressView(Gtk.Box):
    __gtype_name__ = "GitccInProgressView"

    __gsignals__ = {
        "abort-requested": (GObject.SignalFlags.RUN_FIRST, None, (object,)),  # Operation
        "continue-requested": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "refresh-requested": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=layout.GAP,
                         margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                         margin_top=layout.PAGE_MARGIN, margin_bottom=layout.GAP)
        self._repo: Repo | None = None
        self._operation = Operation.NONE
        self._conflicted: tuple[str, ...] | None = None
        self._progress: CherryPickProgress | None = None
        self._token = 0

        self._title = Gtk.Label(xalign=0)
        self._title.add_css_class("title-2")
        self.append(self._title)
        self._where = Gtk.Label(xalign=0, wrap=True, selectable=True)
        self.append(self._where)
        self._text = Gtk.Label(xalign=0, wrap=True)
        self.append(self._text)

        self._conflicts = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self._conflicts.add_css_class("boxed-list")
        self.append(Gtk.ScrolledWindow(child=self._conflicts, vexpand=True,
                                       hscrollbar_policy=Gtk.PolicyType.NEVER))

        # M6: helpers on the left, the decisions (Abort, Continue) on the right.
        buttons = Gtk.Box(spacing=8)
        open_folder = Gtk.Button(label="Open folder")
        open_folder.connect("clicked", self._on_open_folder)
        buttons.append(open_folder)
        refresh = Gtk.Button(label="Refresh")
        refresh.connect("clicked", lambda *_: self.emit("refresh-requested"))
        buttons.append(refresh)
        buttons.append(Gtk.Box(hexpand=True))
        self._abort = Gtk.Button()
        self._abort.add_css_class("destructive-action")
        self._abort.connect("clicked", lambda *_: self.emit("abort-requested", self._operation))
        buttons.append(self._abort)
        self._continue = Gtk.Button(label="Continue")
        self._continue.add_css_class("suggested-action")
        self._continue.set_tooltip_text("Commit the resolved changes and go on with the remaining commits")
        self._continue.connect("clicked", lambda *_: self.emit("continue-requested"))
        buttons.append(self._continue)
        self.append(buttons)

    def update(self, repo: Repo | None, state: RepoState) -> None:
        self._repo = repo
        if state.operation is not self._operation:
            self._progress = None
        self._operation = state.operation
        conflicted = tuple(c.path for c in state.status.changes if c.is_conflicted)
        if conflicted != self._conflicted:
            self._conflicted = conflicted
            self._conflicts.remove_all()
            for path in conflicted:
                row = Adw.ActionRow(title=GLib.markup_escape_text(path))
                row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic", css_classes=["warning"]))
                self._conflicts.append(row)
        self._conflicts.set_visible(bool(conflicted))
        cherry = state.operation is Operation.CHERRY_PICK
        self._continue.set_visible(cherry)
        self._continue.set_sensitive(cherry and not conflicted)
        self._render()
        if cherry and repo is not None:
            self._token += 1
            background.start(self._load_progress(repo, self._token))

    async def _load_progress(self, repo: Repo, token: int) -> None:
        try:
            progress = await repo.cherry_pick_progress()
        except GitError:
            progress = None
        if token == self._token:
            self._progress = progress
            self._render()

    def _render(self) -> None:
        conflicted = self._conflicted or ()
        n = plural(len(conflicted), "file")
        if self._operation is Operation.CHERRY_PICK:
            self._title.set_label("Cherry-pick in progress")
            self._abort.set_label("Abort cherry-pick")
            current = self._progress.current if self._progress else None
            where = f"Stopped at commit {current.short} “{current.summary}”." if current else ""
            if self._progress and self._progress.remaining:
                where += f" {plural(self._progress.remaining, 'more commit')} waiting after it."
            self._where.set_label(where)
            self._where.set_visible(bool(where))
            if conflicted:
                self._text.set_label(f"{n} with conflicts. Resolve them in your editor, then tick them on "
                                     "the Workspace page to mark them resolved, and press Continue.")
            else:
                self._text.set_label("No conflicts are left. Press Continue to commit this change "
                                     "and go on with the remaining commits.")
        else:
            self._title.set_label("Merge in progress")
            self._abort.set_label("Abort merge")
            self._where.set_visible(False)
            if conflicted:
                self._text.set_label(f"{n} with conflicts. Resolve them in your editor, then tick them on "
                                     "the Workspace page and commit to complete the merge.")
            else:
                self._text.set_label("All conflicts are resolved. On the Workspace page, check the message "
                                     "and press Commit merge to complete the merge.")

    def _on_open_folder(self, *_args) -> None:
        if self._repo is None:
            return
        system.open_path(self.get_root(), self._repo.root)
