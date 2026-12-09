"""New branch dialog (milestone 20.1; revised Branches page, M18; layout of M11 for one
repository). Opened from "New branch…" in the branch bar and on the Branches page, and
from "New branch from here…" on a local source.

    Name          [feature/login            ]   checked while typing
    Start from    [develop                 ▾]   local branches only
    Switch to it                          [●]
    Will run      git switch --no-track -c feature/login --end-of-options refs/heads/develop
                                         [Cancel] [[Create branch]]

The name is checked by Repo.new_branch_problem (git check-ref-format, not starting
with '-', not existing) 300 ms after typing; Repo.create_branch checks everything
again. A new branch reaches the remote with Push (the Push page creates it, `-u`).
"""

from __future__ import annotations

from gi.repository import Adw, GLib, Gtk, Pango

from gitcc.git.branches import new_branch_args
from gitcc.git.group_branches import group_locals, uncommitted
from gitcc.git.repo import Repo
from gitcc.git.runner import display_command
from gitcc.widgets import layout

CHECK_DELAY_MS = 300


class NewBranchDialog(Adw.Dialog):
    __gtype_name__ = "GitccNewBranchDialog"

    def __init__(self, window, repo: Repo, start: str | None = None, *, group=None):
        """`start`: the local branch to start from; default the current one (a
        detached HEAD has none: the user chooses).

        `group` (a GroupRepo, step 3c): the branch is made in every project, from a
        local branch every project has, all or nothing; `repo` is then the group.
        After a switch, `window.group_branch_changed(name)` updates the group."""
        super().__init__(title="New branch" if group is None else f"New branch in {group.name}", content_width=560)
        self._window = window
        self._repo = repo
        self._group = group
        if group is not None:
            members = [(m.label, m.repo.state) for m in group.members if m.repo.state is not None]
            self._locals = group_locals(members)[0]
            self._head = group.branch
            self._dirty = bool(uncommitted(members))
        else:
            state = repo.state
            self._locals = [b.name for b in state.local_branches] if state else []
            self._head = state.head.head if state and not state.head.detached else None
            self._dirty = bool(state and any(c.is_tracked_change
                                             for c in state.status.changes))
        self._problem: str | None = "Enter a name for the new branch."
        self._token = 0
        self._timer = 0
        self._running = False

        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.GAP,
                      margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                      margin_top=layout.INNER, margin_bottom=layout.PAGE_MARGIN)

        form = Adw.PreferencesGroup()
        self._name = Adw.EntryRow(title="Name")
        self._name.connect("changed", lambda *_: self._on_name_changed())
        self._name.connect("entry-activated", lambda *_: self._on_create())
        form.add(self._name)
        self._start = Adw.ComboRow(title="Start from",
                                   subtitle="Local branches only" if group is None
                                   else "Local branches every project has",
                                   model=Gtk.StringList.new(self._locals))
        wanted = start if start in self._locals else self._head
        self._start.set_selected(self._locals.index(wanted) if wanted in self._locals
                                 else Gtk.INVALID_LIST_POSITION)
        self._start.connect("notify::selected", lambda *_: self._render())
        form.add(self._start)
        self._switch = Adw.SwitchRow(title="Switch to it", active=True)
        self._switch.connect("notify::active", lambda *_: self._render())
        form.add(self._switch)
        box.append(form)

        self._note = Gtk.Label(xalign=0, wrap=True, css_classes=["caption", "dim-label"])
        box.append(self._note)
        self._problem_label = Gtk.Label(xalign=0, wrap=True, css_classes=["error"], visible=False)
        box.append(self._problem_label)
        box.append(Gtk.Label(label="Will run", xalign=0, css_classes=["heading"]))
        self._command = Gtk.Label(xalign=0, wrap=True, selectable=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                                  css_classes=["monospace"])
        box.append(self._command)

        buttons = Gtk.Box(spacing=layout.GAP, halign=Gtk.Align.END)
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda *_: self.close())
        buttons.append(cancel)
        self._create = Gtk.Button(label="Create branch", css_classes=["suggested-action"])
        self._create.connect("clicked", lambda *_: self._on_create())
        buttons.append(self._create)
        box.append(buttons)

        toolbar.set_content(box)
        self.set_child(toolbar)
        self.set_focus(self._name)
        self._render()

    # -- input ----------------------------------------------------------------------

    def _start_name(self) -> str | None:
        index = self._start.get_selected()
        return self._locals[index] if 0 <= index < len(self._locals) else None

    def _on_name_changed(self) -> None:
        self._token += 1
        name = self._name.get_text().strip()
        self._problem = "Checking the name…" if name else "Enter a name for the new branch."
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0
        if name:
            self._timer = GLib.timeout_add(CHECK_DELAY_MS, self._check_name, name, self._token)
        self._render()

    def _check_name(self, name: str, token: int) -> bool:
        self._timer = 0
        self._window._run(self._validate(name, token))
        return GLib.SOURCE_REMOVE

    async def _validate(self, name: str, token: int) -> None:
        problem = await self._repo.new_branch_problem(name)
        if token == self._token:
            self._problem = problem
            self._render()

    # -- render ---------------------------------------------------------------------

    def _render(self) -> None:
        name, start, switch = self._name.get_text().strip(), self._start_name(), self._switch.get_active()
        problem = self._problem if start is not None else (self._problem or "Choose where the new branch starts.")
        command = display_command(["git", *new_branch_args(name or "<name>", start or "<start>", switch)])
        if self._group is not None:
            command += f"\n  in {', '.join(self._group.labels)}; all or nothing: if Git refuses in one " \
                       "project, the branches already made are removed again"
        self._command.set_label(command)
        if switch and self._dirty:
            note = ("Your uncommitted changes come along to the new branch; if they clash with "
                    f"{start or 'its start'}, Git refuses and nothing changes.")
        elif switch:
            note = "You will work on the new branch. It reaches the remote when you push it."
        else:
            note = "The branch is only created; you stay where you are."
        self._note.set_label(note)
        self._problem_label.set_label(problem or "")
        self._problem_label.set_visible(problem is not None and problem != "Checking the name…"
                                        and bool(name))
        self._create.set_sensitive(problem is None and not self._running)

    # -- run ------------------------------------------------------------------------

    def _on_create(self) -> None:
        if self._create.get_sensitive():
            self._window._run(self._run_create())

    async def _run_create(self) -> None:
        name, start, switch = self._name.get_text().strip(), self._start_name(), self._switch.get_active()
        self._running = True
        self._render()
        try:
            await self._repo.create_branch(name, start, switch)
        finally:
            self._running = False
            self._render()
        self.close()
        where = f" in every project of {self._group.name}" if self._group is not None else ""
        self._window.toast(f"Created {name} from {start}{where}" + (" and switched to it" if switch else ""))
        if self._group is not None and switch:
            self._window.group_branch_changed(name)
