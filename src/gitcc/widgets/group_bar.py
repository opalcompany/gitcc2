"""The branch bar of group mode (full spec §9 "Group mode", mockup M15).

First row of the context band while a linked group is open as one repository:
"[💻 feature/login] · 3 projects  [☁ origin ▾]", ⚠ when the projects are out of line.
The branch is a dropdown, as in the branch bar of one repository (owner,
2026-12-08): choosing another switches every project, all or nothing, through the
window (the same path as the Branches page); "＋" is New branch… in every project.

The project filter is the group's rows in the sidebar (M28; the pills that were
here went there, with their counts): this bar only says "Showing 3 of 20 projects ·
Show all" while it narrows the pages, so it is seen also with the sidebar hidden.
"""

from __future__ import annotations

from gi.repository import GObject, Gtk

from gitcc.git.group_branches import SwitchNote, switch_choices
from gitcc.widgets import layout, summaries
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.branch_style import branch_dropdown, noted_factory
from gitcc.widgets.remote_chip import RemoteChip
from gitcc.widgets.remote_picker import missing_remotes_text


class GroupBar(Gtk.Box):
    __gtype_name__ = "GitccGroupBar"

    __gsignals__ = {
        # "Show all" next to "Showing 3 of 20 projects": the window clears the filter.
        "show-all": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # Another branch chosen in the dropdown: the window switches every project,
        # all or nothing, after naming uncommitted changes (as from the Branches page).
        "switch-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER)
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
        # M29: the remote on its chip, every project's URL in its popover (owner,
        # 2026-12-03: a URL per project at the top of the window takes too much room).
        top.append(Gtk.Label(label="→", css_classes=["dim-label"]))
        self.remote_chip = RemoteChip()
        top.append(self.remote_chip)
        self._alert = Gtk.Box(spacing=6, visible=False, css_classes=["warning"])
        self._alert.append(Gtk.Image(icon_name="dialog-warning-symbolic"))
        self._alert_label = Gtk.Label(xalign=0, wrap=True, css_classes=["caption"])
        self._alert.append(self._alert_label)
        top.append(self._alert)
        self.append(top)
        self._filter_row = Gtk.Box(spacing=layout.GAP, visible=False)
        self._filter_text = Gtk.Label(xalign=0, css_classes=["caption", "dim-label"])
        self._filter_row.append(self._filter_text)
        show_all = Gtk.Button(label="Show all", css_classes=["flat", "caption"])
        show_all.connect("clicked", lambda *_: self.emit("show-all"))
        self._filter_row.append(show_all)
        self.append(self._filter_row)
        self._missing = Gtk.Label(xalign=0, wrap=True, visible=False, css_classes=["caption", "dim-label"])
        self.append(self._missing)

    def update(self, group, alert: str | None, remote: summaries.GroupRemote) -> None:
        """`group`: the GroupRepo; `alert`: the out-of-line text (repo_set.out_of_line);
        `remote`: summaries.group_remote_summary (its warning also on the band's line)."""
        self._fill_branches(group)
        self._projects.set_label(f"· {summaries.plural(len(group.members), 'project')}")
        choice = group.remote_choice()
        self.remote_chip.update_group(choice.common if choice else (), group.remote, remote.line,
                                      remote.urls, remote.warning is not None)
        missing = missing_remotes_text(choice)
        self._missing.set_label(missing)
        self._missing.set_visible(bool(missing))
        self._alert_label.set_label(alert or "")
        self._alert.set_visible(bool(alert))

    def set_filter_text(self, text: str) -> None:
        """`summaries.project_filter_text`: "" hides the line (every project shown)."""
        self._filter_text.set_label(text)
        self._filter_row.set_visible(bool(text))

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
