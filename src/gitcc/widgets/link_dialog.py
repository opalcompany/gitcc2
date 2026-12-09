"""Link a group (full spec §9 "Group mode", mockup M14): pick the group's branch and
identity, see what happens in each project, then align and link.

A group is linked only when every project is on its branch (rule E): the dialog
offers the alignment (repo_set.plan_alignment) and links only if every project
ends up there; a project that fails is reported and nothing is saved.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from gitcc.git import init_ops, repo_set
from gitcc.git.repo_set import AlignAction, AlignStep, Status
from gitcc.git.runner import GitError, display_command
from gitcc.groups import Group
from gitcc.widgets import dialogs, layout

CHECK_DELAY_MS = 300


class LinkDialog(Adw.Dialog):
    __gtype_name__ = "GitccLinkDialog"

    def __init__(self, window, group: Group, repos: dict, identity: tuple[str, str] | None,
                 on_linked: Callable[[str, tuple[str, str]], None]):
        """`repos`: path -> refreshed Repo, in group order. `on_linked(branch,
        identity)` is called once every project is aligned."""
        super().__init__(title=f"Link the group {group.name}", content_width=640)
        self._window = window
        self._group = group
        self._repos = repos
        self._on_linked = on_linked
        self._starts: dict[Path, str] = {}
        self._name_problem: str | None = None
        self._steps: list[AlignStep] = []
        self._timer = 0
        self._running = False
        projects = self._projects()

        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.GAP,
                      margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                      margin_top=layout.INNER, margin_bottom=layout.PAGE_MARGIN)
        box.append(Gtk.Label(
            label="Its projects will work as one: one branch, commits and pushes across them. "
                  "Each stays a separate Git repository. The group is linked only when every "
                  "project is on the group's branch.", wrap=True, xalign=0))

        settings = Adw.PreferencesGroup()
        self._branch = Adw.EntryRow(title="Group branch", text=repo_set.default_group_branch(projects) or "")
        self._branch.add_suffix(self._branch_menu(repo_set.branch_choices(projects)))
        self._branch.connect("changed", lambda *_: self._on_branch_changed())
        settings.add(self._branch)
        self._name = Adw.EntryRow(title="Identity: name", text=identity[0] if identity else "")
        self._email = Adw.EntryRow(title="Identity: email", text=identity[1] if identity else "")
        for row in (self._name, self._email):
            row.connect("changed", lambda *_: self._render())
            settings.add(row)
        box.append(settings)

        self._rows = Adw.PreferencesGroup(title="What happens in each project")
        box.append(self._rows)
        self._row_widgets: list[Gtk.Widget] = []

        self._preview = Gtk.Label(xalign=0, wrap=True, selectable=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                                  css_classes=["monospace"])
        box.append(dialogs.stack(Gtk.Label(label="Will run", xalign=0, css_classes=["heading"]), self._preview))
        self._problem = Gtk.Label(xalign=0, wrap=True, css_classes=["error"], visible=False)
        box.append(self._problem)
        self._results = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, visible=False)
        box.append(self._results)

        buttons = Gtk.Box(spacing=layout.GAP, halign=Gtk.Align.END)
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda *_: self.close())
        buttons.append(cancel)
        self._go = Gtk.Button(css_classes=["suggested-action"])
        self._go.connect("clicked", lambda *_: self._window._run(self._link()))
        buttons.append(self._go)
        box.append(buttons)

        toolbar.set_content(Gtk.ScrolledWindow(child=box, propagate_natural_height=True,
                                               hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.set_child(toolbar)
        self._on_branch_changed()

    # -- input ----------------------------------------------------------------------

    def _branch_menu(self, names: list[str]) -> Gtk.MenuButton:
        """Every local branch of any project, to pick instead of typing."""
        actions = Gio.SimpleActionGroup()
        pick = Gio.SimpleAction.new("pick", GLib.VariantType.new("s"))
        pick.connect("activate", lambda _a, value: self._branch.set_text(value.get_string()))
        actions.add_action(pick)
        self.insert_action_group("link", actions)
        menu = Gio.Menu()
        for name in names:
            item = Gio.MenuItem.new(name, None)
            item.set_action_and_target_value("link.pick", GLib.Variant("s", name))
            menu.append_item(item)
        button = Gtk.MenuButton(icon_name="pan-down-symbolic", menu_model=menu, valign=Gtk.Align.CENTER,
                                tooltip_text="Branches of the projects")
        button.add_css_class("flat")
        button.update_property([Gtk.AccessibleProperty.LABEL], ["Branches of the projects"])
        return button

    def _on_branch_changed(self) -> None:
        self._name_problem = "Checking the name…" if self._branch.get_text().strip() else "Enter the group's branch."
        if self._timer:
            GLib.source_remove(self._timer)
        self._timer = GLib.timeout_add(CHECK_DELAY_MS, self._check_name)
        self._replan()

    def _check_name(self) -> bool:
        self._timer = 0
        name = self._branch.get_text().strip()
        if name:
            self._window._run(self._validate(name))
        return GLib.SOURCE_REMOVE

    async def _validate(self, name: str) -> None:
        """git check-ref-format --branch, as for any new branch (no option-like names)."""
        runner = next(iter(self._repos.values())).runner
        try:
            if name.startswith("-"):
                raise ValueError
            await init_ops.check_branch_name(runner, name)
            problem = None
        except (GitError, ValueError):
            problem = f"Not a valid branch name: {name}"
        if self._branch.get_text().strip() == name:
            self._name_problem = problem
            self._render()

    # -- plan -----------------------------------------------------------------------

    def _projects(self) -> list[repo_set.Project]:
        return [repo_set.project_of(repo.state) for repo in self._repos.values()]

    def _replan(self) -> None:
        branch = self._branch.get_text().strip()
        self._steps = repo_set.plan_alignment(branch, self._projects(), self._starts) if branch else []
        for widget in self._row_widgets:
            self._rows.remove(widget)
        self._row_widgets = []
        for step in self._steps:
            row = Adw.ActionRow(title=GLib.markup_escape_text(step.project.name),
                                subtitle=GLib.markup_escape_text(step.describe(branch)))
            row.set_subtitle_lines(3)
            if step.problem or step.warning:
                icon = Gtk.Image(icon_name="dialog-warning-symbolic",
                                 css_classes=["error" if step.problem else "warning"],
                                 tooltip_text=step.problem or step.warning)
                row.add_prefix(icon)
            if step.warning and not step.problem:
                row.set_subtitle(GLib.markup_escape_text(f"{step.describe(branch)}\n⚠ {step.warning}"))
            if step.action is AlignAction.CREATE:
                row.add_suffix(self._start_dropdown(step))
            self._rows.add(row)
            self._row_widgets.append(row)
        self._render()

    def _start_dropdown(self, step: AlignStep) -> Gtk.DropDown:
        """Where the new branch starts in this project: its local branches, the
        current one first (it changes no file)."""
        project = step.project
        names = [project.head] + [b for b in project.local_branches if b != project.head]
        labels = [f"{n} (current)" if n == project.head else n for n in names]
        dropdown = Gtk.DropDown(model=Gtk.StringList.new(labels), valign=Gtk.Align.CENTER,
                                tooltip_text="Where the new branch starts")
        if step.start in names:
            dropdown.set_selected(names.index(step.start))

        def chosen(*_args) -> None:
            index = dropdown.get_selected()
            if 0 <= index < len(names) and names[index] != self._starts.get(project.path, project.head):
                self._starts[project.path] = names[index]
                GLib.idle_add(lambda: self._replan() and False)  # not while the popup closes

        dropdown.connect("notify::selected", chosen)
        return dropdown

    def _identity(self) -> tuple[str, str]:
        return self._name.get_text().strip(), self._email.get_text().strip()

    def _problem_text(self) -> str | None:
        if self._name_problem:
            return self._name_problem
        blocked = repo_set.problems(self._steps)
        if blocked:
            return "Cannot align: " + "; ".join(f"{s.project.name}: {s.problem}" for s in blocked)
        return init_ops.check_identity(*self._identity())

    def _render(self) -> None:
        branch = self._branch.get_text().strip()
        lines = [f"{s.project.name}: {display_command(['git', *s.args(branch)])}"
                 for s in self._steps if s.args(branch)]
        self._preview.set_label("\n".join(lines) or "Nothing to run: every project is on this branch.")
        problem = self._problem_text()
        self._problem.set_label(problem or "")
        self._problem.set_visible(problem is not None and problem != "Checking the name…")
        self._go.set_label("Link and align" if lines else "Link")
        self._go.set_sensitive(problem is None and not self._running)

    # -- run ------------------------------------------------------------------------

    async def _link(self) -> None:
        """Check again on fresh states (the projects may have changed since the dialog
        opened), align, and link only if every project is on the branch."""
        branch, identity = self._branch.get_text().strip(), self._identity()
        self._running = True
        self._render()
        try:
            for repo in self._repos.values():
                await repo.refresh()
            self._replan()
            if self._problem_text() is not None:
                return
            results = await repo_set.align(self._repos, self._steps, branch)
            for repo in self._repos.values():
                await repo.refresh()
        finally:
            self._running = False
        if repo_set.aligned(self._projects(), branch):
            self._on_linked(branch, identity)
            self.close()
            return
        # Not every project is on the branch: show what happened; nothing is saved.
        while (child := self._results.get_first_child()) is not None:
            self._results.remove(child)
        items = [(f"{r.project}: {r.message}", r.status.value) for r in results]
        self._results.append(dialogs.titled_list("Not linked: not every project could be aligned", items,
                                                 monospace=False))
        self._results.set_visible(True)
        self._replan()
        self._go.set_label("Retry")
        if any(r.status is Status.FAILED for r in results):
            self._window.toast(f"{self._group.name} is not linked: see the results")
