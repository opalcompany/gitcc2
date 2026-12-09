"""Init page: clone, new repository (local ← link → remote), and the welcome section
(open a repository, your repositories). See CLAUDE.md §4.8.

The forms are in init_forms.py and new_repo_form.py. This page is their host: it runs one operation at a
time (`run`), collects the action commands of that operation (they are copied into
the new repository's history, CLAUDE.md §4.9), reports errors, and tells the
window about results through signals. The window opens repositories.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from gi.repository import Adw, GObject, Gtk

from gitcc import config
from gitcc.diagnostics import report_unexpected
from gitcc.git import init_ops
from gitcc.git.models import Category, CommandRecord, Identity
from gitcc.git.runner import GitError, GitRunner, explain
from gitcc.widgets import background
from gitcc.widgets.init_forms import CloneForm
from gitcc.widgets.new_repo_form import NewRepositoryForm

FORM_WIDTH = 680  # single-column forms and lists
WIDE_WIDTH = 1200  # "New repository": two panels side by side


class InitPage(Adw.Bin):
    __gtype_name__ = "GitccInitPage"

    __gsignals__ = {
        "recent-activated": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # (path, list[CommandRecord]) a repository was cloned
        "repository-created": (GObject.SignalFlags.RUN_FIRST, None, (str, object)),
        # "New repository" ran (new_repo_form.py): (local folder or "", new remote
        # repository or "", that one is bare, remote name in the local one or "",
        # the local one was initialized now, list[CommandRecord])
        "new-repository-created": (GObject.SignalFlags.RUN_FIRST, None, (str, str, bool, str, bool, object)),
        "toast": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # A git error, shown like every other one (§4.16: action as heading, Details)
        "git-error": (GObject.SignalFlags.RUN_FIRST, None, (object,)),  # GitError
    }

    def __init__(self):
        super().__init__()
        self.runner: GitRunner | None = None
        self.open_repo: Path | None = None
        self.open_branch: str | None = None  # current branch of the open repository
        self.busy = False
        self.global_identity = Identity(None, None)
        self.default_branch = config.current()["repositories.default_branch"]  # until git's is read
        self._task: asyncio.Future | None = None

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)

        # -- welcome, only while no repository is open (M7) ---------------------------
        self._welcome = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                                halign=Gtk.Align.CENTER, margin_top=12, margin_bottom=6)
        self._welcome.append(Gtk.Label(label="gitcc", css_classes=["title-1"]))
        self._welcome.append(Gtk.Label(label="Git for folders, with every command shown before it runs.",
                                       css_classes=["dim-label"]))
        welcome_buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER, margin_top=12)
        open_button = Gtk.Button(action_name="win.open", css_classes=["pill", "suggested-action"])
        open_button.set_child(Adw.ButtonContent(icon_name="folder-open-symbolic", label="Open repository…"))
        welcome_buttons.append(open_button)
        self._welcome.append(welcome_buttons)
        box.append(self._welcome)

        # -- Clone | New repository ---------------------------------------------------
        switch = Gtk.Box(halign=Gtk.Align.CENTER)
        switch.add_css_class("linked")
        self._clone_toggle = Gtk.ToggleButton(active=True)
        self._clone_toggle.set_child(Adw.ButtonContent(icon_name="folder-download-symbolic",
                                                       label="Clone repository"))
        self._new_toggle = Gtk.ToggleButton(group=self._clone_toggle)
        self._new_toggle.set_child(Adw.ButtonContent(icon_name="list-add-symbolic", label="New repository"))
        for toggle in (self._clone_toggle, self._new_toggle):
            toggle.connect("toggled", lambda *_: self._sync_mode())
            switch.append(toggle)
        box.append(switch)

        self._clone = CloneForm(self)
        self._new = NewRepositoryForm(self)
        self._forms = (self._clone, self._new)

        self._mode_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self._mode_stack.add_named(Adw.Clamp(maximum_size=FORM_WIDTH, child=self._clone), "clone")
        self._mode_stack.add_named(self._new, "new")
        box.append(self._mode_stack)
        # Opening an existing repository and the list of known ones are in the
        # sidebar (milestone 22, D1), not repeated here.

        clamp = Adw.Clamp(maximum_size=WIDE_WIDTH, margin_top=18, margin_bottom=24,
                          margin_start=12, margin_end=12, child=box)
        self.set_child(Gtk.ScrolledWindow(child=clamp, vexpand=True))
        self._sync_mode()

    # -- public API -----------------------------------------------------------

    def set_context(self, runner: GitRunner, open_repo: Path | None) -> None:
        """Called by the window at start and whenever another repository is opened."""
        self.runner = runner
        self.open_repo = open_repo
        self._welcome.set_visible(open_repo is None)
        for form in self._forms:
            form.refresh_context()
        background.start(self._load_defaults())

    def set_open_branch(self, branch: str | None) -> None:
        """The open repository's current branch (None: none open, or detached). New
        repositories that will receive its pushes default to the same branch name."""
        if branch != self.open_branch:
            self.open_branch = branch
            for form in self._forms:
                form.refresh_context()

    def focus_default(self) -> None:
        """Initial focus (F18): the first field of the shown form."""
        self._forms[0 if self._clone_toggle.get_active() else 1].focus_default()

    def prefill_clone(self, url: str) -> None:
        self._clone_toggle.set_active(True)
        self._clone.prefill(url)

    def prefill_new(self, folder: str) -> None:
        """New repository with `folder` as the local folder (a folder opened that is
        not a repository yet: "Make it a repository…")."""
        self._new_toggle.set_active(True)
        self._new.prefill_folder(folder)

    def run(self, coro, on_done, on_error=None) -> None:
        """Run one operation of a form. `on_done(result, records)` gets the action
        commands it ran; errors are shown as a toast and passed to `on_error`."""
        if self.busy or self.runner is None:
            coro.close()
            return
        records: list[CommandRecord] = []

        def collect(_runner, record: CommandRecord) -> None:
            if record.category is Category.ACTION:
                records.append(record)

        handler = self.runner.connect("command-finished", collect)
        self._set_busy(True)
        task = background.start(coro)
        self._task = task

        def done(t: asyncio.Future) -> None:
            self.runner.disconnect(handler)
            self._task = None
            self._set_busy(False)
            if t.cancelled():
                self.emit("toast", "Cancelled")
                if on_error:
                    on_error("Cancelled")
                return
            exc = t.exception()
            if exc is None:
                on_done(t.result(), records)
                return
            if isinstance(exc, GitError):
                message = explain(exc)
                self.emit("git-error", exc)  # with Details (audit, usability)
            else:
                if isinstance(exc, (ValueError, OSError)):
                    message = str(exc)
                else:
                    report_unexpected(exc)
                    message = "Unexpected error: see the terminal gitcc was started from"
                self.emit("toast", message)
            if on_error:
                on_error(message)

        task.add_done_callback(done)

    def cancel(self) -> None:
        if self._task is not None:
            self._task.cancel()

    # -- internals ----------------------------------------------------------------

    async def _load_defaults(self) -> None:
        try:
            self.default_branch = await init_ops.default_branch(self.runner)
            self.global_identity = await init_ops.global_identity(self.runner)
        except (GitError, OSError):
            return
        for form in self._forms:
            form.refresh_context()

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        self._clone_toggle.set_sensitive(not busy)
        self._new_toggle.set_sensitive(not busy)
        for form in self._forms:
            form.set_busy(busy)

    def _sync_mode(self) -> None:
        self._mode_stack.set_visible_child_name("clone" if self._clone_toggle.get_active() else "new")
