"""The branch bar of group mode (full spec §9 "Group mode", mockup M15).

First row of the context band while a linked group is open as one repository:
"[💻 feature/login] · 3 projects  [☁ origin ▾]", ⚠ when the projects are out of line,
then one pill per project with its counts against `<remote>/<branch>` (never summed).
The branch is a dropdown, as in the branch bar of one repository (owner,
2026-12-08): choosing another switches every project, all or nothing, through the
window (the same path as the Branches page); "＋" is New branch… in every project.

The pills are the project filter of the whole window (owner, 2026-12-08; it
replaces the project chips of the Branches and Files pages): a click shows only that
project, Ctrl+click adds or removes one (`summaries.next_shown`); "projects-changed"
tells the window, which narrows the Commit, Branches and Files pages (never the Push
page: a push sends every project).
"""

from __future__ import annotations

from gi.repository import Gdk, GObject, Gtk

from gitcc.git.group_branches import SwitchNote, switch_choices
from gitcc.widgets import layout, summaries
from gitcc.widgets.branch_css import BranchKind, sync_css_class
from gitcc.widgets.branch_style import branch_dropdown, noted_factory
from gitcc.widgets.remote_picker import missing_remotes_text, update_group_remote_button
from gitcc.widgets.wrap_box import WrapBox

PILL_HELP = "Click: show only this project. Ctrl+click: add or remove it."


def _ctrl_held(widget: Gtk.Widget) -> bool:
    """Ctrl held during the click or key press (only Ctrl: on Linux the Meta bit can
    come with Alt)."""
    seat = widget.get_display().get_default_seat()
    keyboard = seat.get_keyboard() if seat else None
    if keyboard is None:
        return False
    return bool(keyboard.get_modifier_state() & Gdk.ModifierType.CONTROL_MASK)


class GroupBar(Gtk.Box):
    __gtype_name__ = "GitccGroupBar"

    __gsignals__ = {
        # The projects shown: a set of labels, or None for all (as a Python object).
        "projects-changed": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        # Another branch chosen in the dropdown: the window switches every project,
        # all or nothing, after naming uncommitted changes (as from the Branches page).
        "switch-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER)
        self._labels: list[str] = []
        self.shown: set[str] | None = None
        top = Gtk.Box(spacing=layout.GAP)
        # The group's branch, chosen here too (owner, 2026-12-08): the local branches
        # every project has, like the Branches page's right dropdown.
        self._branch, self._branch_model = branch_dropdown(BranchKind.CURRENT)
        self._branch.set_valign(Gtk.Align.CENTER)
        self._branch_notes: dict[str, SwitchNote] = {}
        self._branch.set_list_factory(noted_factory(self._branch_notes))
        self._branch_names: list[str] = []
        self._group_branch: str | None = None
        self._filling = False
        self._branch.connect("notify::selected", self._on_branch_selected)
        top.append(self._branch)
        top.append(Gtk.Button(icon_name="list-add-symbolic", action_name="win.new-branch", valign=Gtk.Align.CENTER,
                              css_classes=["flat"], tooltip_text="New branch… in every project"))
        self._projects = Gtk.Label(css_classes=["dim-label"])
        top.append(self._projects)
        top.append(Gtk.Image(icon_name=BranchKind.REMOTE.icon))
        self._remote = Gtk.MenuButton(valign=Gtk.Align.CENTER,
                                      tooltip_text="The group's remote: the same name in every project")
        top.append(self._remote)
        self._alert = Gtk.Box(spacing=6, visible=False, css_classes=["warning"])
        self._alert.append(Gtk.Image(icon_name="dialog-warning-symbolic"))
        self._alert_label = Gtk.Label(xalign=0, wrap=True, css_classes=["caption"])
        self._alert.append(self._alert_label)
        top.append(self._alert)
        self.append(top)
        self._counts = WrapBox(spacing=6, row_spacing=4)
        self._pills: list[tuple[str, Gtk.Button]] = []
        self.append(self._counts)
        self._filter_row = Gtk.Box(spacing=layout.GAP, visible=False)
        self._filter_text = Gtk.Label(xalign=0, css_classes=["caption", "dim-label"])
        self._filter_row.append(self._filter_text)
        show_all = Gtk.Button(label="Show all", css_classes=["flat", "caption"])
        show_all.connect("clicked", lambda *_: self._set_shown(None))
        self._filter_row.append(show_all)
        self.append(self._filter_row)
        self._missing = Gtk.Label(xalign=0, wrap=True, visible=False, css_classes=["caption", "dim-label"])
        self.append(self._missing)

    def update(self, group, alert: str | None) -> None:
        """`group`: the GroupRepo; `alert`: the out-of-line text (repo_set.out_of_line)."""
        self._fill_branches(group)
        self._projects.set_label(f"· {summaries.plural(len(group.members), 'project')}")
        choice = group.remote_choice()
        update_group_remote_button(self._remote, choice, group.remote)
        missing = missing_remotes_text(choice)
        self._missing.set_label(missing)
        self._missing.set_visible(bool(missing))
        self._alert_label.set_label(alert or "")
        self._alert.set_visible(bool(alert))
        labels = [m.label for m in group.members]
        if labels != self._labels:  # another group (or its projects changed): all shown
            self._labels, self.shown = labels, None
        self._counts.remove_all()
        self._pills = []
        members = [(m.label, m.repo.state) for m in group.members]
        for item in summaries.group_sync(members, group.branch, group.remote):
            pill = Gtk.Box(spacing=4, css_classes=["gitcc-pill"])
            if item.sync is not None:  # red to push, light blue to pull, both split diagonally
                pill.add_css_class(sync_css_class(item.sync))
            if item.warning:
                pill.add_css_class("warning")
                pill.append(Gtk.Image(icon_name="dialog-warning-symbolic"))
            pill.append(Gtk.Label(label=item.label, css_classes=["heading"]))
            pill.append(Gtk.Label(label=item.text, css_classes=["numeric"]))
            button = Gtk.Button(child=pill, css_classes=["flat", "gitcc-pill-button"],
                                tooltip_text=f"{item.tooltip}\n{PILL_HELP}" if item.tooltip else PILL_HELP)
            button.connect("clicked", lambda b, label=item.label: self._on_pill_clicked(b, label))
            if self.shown is not None and item.label not in self.shown:
                button.add_css_class("dim-label")  # hidden by the filter; still a button
            self._counts.append(button)
            self._pills.append((item.label, button))
        self._show_filter_text()

    def _fill_branches(self, group) -> None:
        """The dropdown: every branch of any project (owner, 2026-12-08), those every
        project has first, the others with what switching does where they are not
        local; the group's branch selected."""
        members = [(m.label, m.repo.state) for m in group.members if m.repo.state is not None]
        names, notes = switch_choices(members, group.branch)
        changed = names != self._branch_names or notes != self._branch_notes
        self._branch_notes.clear()
        self._branch_notes.update(notes)
        self._group_branch = group.branch
        self._filling = True
        try:
            if changed:  # also new notes only: the rows are drawn again
                self._branch_names = names
                self._branch_model.splice(0, self._branch_model.get_n_items(), names)
            self._branch.set_selected(names.index(group.branch))
        finally:
            self._filling = False
        self._branch.set_tooltip_text(f"{group.branch}: the group's branch. Choose another to switch every "
                                      "project to it (all or nothing)")

    def _on_branch_selected(self, *_args) -> None:
        if self._filling:
            return
        index = self._branch.get_selected()
        name = self._branch_names[index] if 0 <= index < len(self._branch_names) else None
        if name and name != self._group_branch:
            self.emit("switch-requested", name)

    def reset_filter(self) -> None:
        """Group mode starts (again): every project shown, without a signal (the
        pages start that way too); the next update draws the pills."""
        self._labels, self.shown = [], None
        self._show_filter_text()

    def _on_pill_clicked(self, button: Gtk.Button, label: str) -> None:
        self._set_shown(summaries.next_shown(self.shown, label, self._labels, _ctrl_held(button)))

    def _set_shown(self, shown: set[str] | None) -> None:
        if shown == self.shown:
            return
        self.shown = shown
        for label, button in self._pills:
            if shown is None or label in shown:
                button.remove_css_class("dim-label")
            else:
                button.add_css_class("dim-label")
        self._show_filter_text()
        self.emit("projects-changed", shown)

    def _show_filter_text(self) -> None:
        text = summaries.project_filter_text(self.shown, self._labels)
        self._filter_text.set_label(text)
        self._filter_row.set_visible(bool(text))
