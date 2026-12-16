"""List of known repositories by group: the window's sidebar. See CLAUDE.md §4.13,
milestone 22 mockup M2.

One section per group (colored dot, name; collapsible), then "Ungrouped" (no
"Recent" since 2026-12-08, owner: it only confused). Each group section is tinted in its color, its header shows the sums of
its repositories' badges; rows show the name, badges (snapshots.py), ✓ for the open
repository and ⋮. Missing repositories are dimmed with "Not found" and cannot be
opened. The search field appears on request (`toggle_search()`, ⌕ and Ctrl+K).

The widget only shows what `provider(query)` returns and offers menus whose items
are window actions (`win.repo-*`, `win.group-*`, installed by repo_groups_ui.py);
it never changes anything itself, except asking for a collapse state change.

In group mode (M28) the open group's project rows are the window's project filter:
each shows its live ↑n ↓m against the group's remote branch in the sync tints (the
band's pills, moved here), the projects shown are the selected rows, a click emits
"project-clicked" (Ctrl+click: add or remove) and the window decides
(`summaries.next_shown`); "Show all" on the group's header while it narrows.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field

from gi.repository import Gdk, Gio, GLib, GObject, Gtk, Pango

from gitcc import config, snapshots
from gitcc.groups import Group, RepoEntry, Section
from gitcc.snapshots import Badge, Snapshot
from gitcc.widgets import layout
from gitcc.widgets.branch_css import sync_css_class
from gitcc.widgets.branch_style import set_tint
from gitcc.widgets.summaries import ProjectRow

ROW_FILTER_HELP = "Click: show only this project. Ctrl+click: add or remove it."


class GroupDot(Gtk.DrawingArea):
    """A small colored circle, drawn with cairo: the group's color plus its name,
    never color alone (CLAUDE.md §4.13)."""

    __gtype_name__ = "GitccGroupDot"

    def __init__(self, color: str | None = None, size: int = 10):
        super().__init__(content_width=size, content_height=size, valign=Gtk.Align.CENTER)
        self._rgba = Gdk.RGBA()
        self.set_color(color)
        self.set_draw_func(self._draw)

    def set_color(self, color: str | None) -> None:
        """`color`: "#rrggbb"; None hides the dot."""
        self.set_visible(color is not None)
        if color is not None:
            self._rgba.parse(color)
            self.queue_draw()

    def _draw(self, _area, cr, width: int, height: int) -> None:
        radius = min(width, height) / 2
        cr.arc(width / 2, height / 2, radius, 0, 2 * math.pi)
        Gdk.cairo_set_source_rgba(cr, self._rgba)
        cr.fill()


@dataclass(frozen=True)
class RepoListModel:
    sections: list[Section]
    groups: list[Group]  # all groups, for the "Move to group" menus
    open_path: str | None  # the open repository, marked in the list
    snapshots: dict[str, Snapshot]  # path -> what gitcc saw when it was last open
    now: float
    group_alerts: dict[str, str]  # linked group id -> "Needs alignment on …" (repo_set.out_of_line)
    # The linked group open in group mode: ✓ on its header, its rows the filter.
    group_mode_id: str | None = None
    # Group mode: path -> the project's live counts and whether the filter shows it
    # (summaries.project_rows); empty otherwise.
    project_rows: dict[str, ProjectRow] = field(default_factory=dict)


def repo_menu(path: str, groups: list[Group], missing: bool) -> Gio.Menu:
    """Actions on one repository: Open alone (a project of a linked group, M28),
    Remove from <group> (a linked group stays linked while two or more are left,
    owner 2026-12-08), Move to group ▸, Locate… (missing only), Remove from list.
    Used on every row and for the open repository in the popover."""
    group = next((g for g in groups if path in g.repos), None)
    current = group.id if group else None
    menu = Gio.Menu()
    if group is not None and group.linked and not missing:
        # The project as a single repository, still in its group (owner, 2026-12-13).
        alone = Gio.Menu()
        item = Gio.MenuItem.new("Open alone", None)
        item.set_action_and_target_value("win.repo-open-alone", GLib.Variant("s", path))
        alone.append_item(item)
        menu.append_section(None, alone)
    if group is not None:
        leave = Gio.Menu()
        item = Gio.MenuItem.new(f"Remove from {group.name}", None)
        item.set_action_and_target_value("win.repo-move", GLib.Variant("(ss)", (path, "")))
        leave.append_item(item)
        menu.append_section(None, leave)
    move = Gio.Menu()
    targets = Gio.Menu()
    for group in groups:
        if group.id != current:
            item = Gio.MenuItem.new(group.name, None)
            item.set_action_and_target_value("win.repo-move", GLib.Variant("(ss)", (path, group.id)))
            targets.append_item(item)
    move.append_section(None, targets)
    extra = Gio.Menu()
    item = Gio.MenuItem.new("New group…", None)
    item.set_action_and_target_value("win.repo-new-group", GLib.Variant("s", path))
    extra.append_item(item)
    move.append_section(None, extra)
    menu.append_submenu("Move to group", move)
    rest = Gio.Menu()
    if missing:
        item = Gio.MenuItem.new("Locate…", None)
        item.set_action_and_target_value("win.repo-locate", GLib.Variant("s", path))
        rest.append_item(item)
    item = Gio.MenuItem.new("Remove from list", None)
    item.set_action_and_target_value("win.repo-forget", GLib.Variant("s", path))
    rest.append_item(item)
    menu.append_section(None, rest)
    return menu


def _group_menu(group_id: str, first: bool, last: bool, linked: bool) -> Gio.Menu:
    def entry(label: str, action: str) -> Gio.MenuItem:
        item = Gio.MenuItem.new(label, None)
        item.set_action_and_target_value(action, GLib.Variant("s", group_id))
        return item

    menu = Gio.Menu()
    link = Gio.Menu()
    # Group mode: link (aligns the projects first) or unlink (a gitcc setting only).
    link.append_item(entry("Unlink" if linked else "Link…", "win.group-unlink" if linked else "win.group-link"))
    menu.append_section(None, link)
    top = Gio.Menu()
    top.append_item(entry("Add repository…", "win.group-add-repo"))
    menu.append_section(None, top)
    edit = Gio.Menu()
    edit.append_item(entry("Rename…", "win.group-rename"))
    edit.append_item(entry("Change color…", "win.group-color"))
    if not first:
        edit.append_item(entry("Move up", "win.group-up"))
    if not last:
        edit.append_item(entry("Move down", "win.group-down"))
    menu.append_section(None, edit)
    danger = Gio.Menu()
    danger.append_item(entry("Delete group…", "win.group-delete"))
    menu.append_section(None, danger)
    return menu


def _menu_button(model: Gio.Menu, tooltip: str) -> Gtk.MenuButton:
    button = Gtk.MenuButton(icon_name="view-more-symbolic", menu_model=model, tooltip_text=tooltip,
                            valign=Gtk.Align.CENTER)
    button.add_css_class("flat")
    button.update_property([Gtk.AccessibleProperty.LABEL], [tooltip])
    return button


def _badges(items: list[Badge], note: str = "") -> Gtk.Box:
    """Small numeric labels, each with its tooltip; a warning badge is an icon in
    the warning color (with its text for screen readers)."""
    box = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
    for badge in items:
        tooltip = f"{badge.tooltip}\n{note}" if note else badge.tooltip
        if badge.warning:
            widget = Gtk.Image(icon_name="dialog-warning-symbolic", css_classes=["warning"])
            widget.update_property([Gtk.AccessibleProperty.LABEL], [badge.tooltip])
        else:
            widget = Gtk.Label(label=badge.text, css_classes=["caption", "numeric", "dim-label"])
        widget.set_tooltip_text(tooltip)
        box.append(widget)
    return box


def _sync_pill(project: ProjectRow) -> Gtk.Box:
    """A project's counts in group mode, as the band's pill was (M15, M28): "↑1 ↓0"
    in the sync tint (red to push, light blue to pull, both split diagonally), the
    warning icon and tint when out of line; words, never color alone."""
    sync = project.sync
    pill = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER, css_classes=["gitcc-pill"])
    if sync.sync is not None:
        pill.add_css_class(sync_css_class(sync.sync))
    if sync.warning:
        pill.add_css_class("warning")
        icon = Gtk.Image(icon_name="dialog-warning-symbolic")
        icon.update_property([Gtk.AccessibleProperty.LABEL], [sync.tooltip or sync.text])
        pill.append(icon)
    pill.append(Gtk.Label(label=sync.text, css_classes=["caption", "numeric"]))
    return pill


class RepoList(Gtk.Box):
    """`provider(query)` returns a RepoListModel; it is asked again on `reload()`
    and whenever the widget is shown (missing repositories are checked then)."""

    __gtype_name__ = "GitccRepoList"

    __gsignals__ = {
        # (section id, collapsed)
        "collapse-toggled": (GObject.SignalFlags.RUN_FIRST, None, (str, bool)),
        # group id: a click on a linked group's title (group mode, M28)
        "group-activated": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # Group mode (M28): (path, add) a project's row clicked; add = Ctrl held.
        "project-clicked": (GObject.SignalFlags.RUN_FIRST, None, (str, bool)),
        # Group mode: "Show all" on the group's header.
        "projects-show-all": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self, provider: Callable[[str], RepoListModel]):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=layout.GAP)
        self._provider = provider
        self._open_marked = False  # the open repository's row is selected once per reload
        self._project_paths: dict[Gtk.ListBoxRow, str] = {}  # group mode: the filter's rows
        # "New group…" is the + in the sidebar's header bar.
        self._search = Gtk.SearchEntry(placeholder_text="Search repositories", visible=False)
        self._search.connect("search-changed", lambda *_: self.reload())
        self._search.connect("stop-search", lambda *_: self.toggle_search(False))
        self.append(self._search)
        self._sections = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER)
        self.append(self._sections)
        self.connect("map", lambda *_: self.reload())

    def toggle_search(self, show: bool | None = None) -> None:
        """Show or hide the search field (always available, not only for long lists)."""
        show = not self._search.get_visible() if show is None else show
        self._search.set_visible(show)
        if not show:
            self._search.set_text("")  # a hidden search filters nothing
        self.reload()
        if show:
            self._search.grab_focus()

    def reload(self) -> None:
        model = self._provider(self._search.get_text() if self._search.get_visible() else "")
        self._open_marked = False
        self._project_paths = {}
        while (child := self._sections.get_first_child()) is not None:
            self._sections.remove(child)
        groups = [s for s in model.sections if s.is_group]
        for section in model.sections:
            index = next((i for i, s in enumerate(groups) if s.id == section.id), None)
            self._sections.append(self._build_section(section, model, index, len(groups)))
        if not model.sections:
            empty = Gtk.Label(label="No repository matches" if self._search.get_text()
                              else "No repositories yet. Open one below, or clone or create one on the "
                                   "Init page.", xalign=0, wrap=True)
            empty.add_css_class("dim-label")
            self._sections.append(empty)

    # -- building -------------------------------------------------------------------

    def _build_section(self, section: Section, model: RepoListModel,
                       index: int | None, n_groups: int) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        if section.color is not None:
            # The whole group section in its color, with its dot and name (M2).
            box.add_css_class("gitcc-section")
            set_tint(box, group_color=section.color)
        header = Gtk.Box(spacing=6)
        toggle = Gtk.Button(icon_name="pan-end-symbolic" if section.collapsed else "pan-down-symbolic",
                            tooltip_text="Expand" if section.collapsed else "Collapse",
                            valign=Gtk.Align.CENTER)
        toggle.add_css_class("flat")
        toggle.update_property([Gtk.AccessibleProperty.LABEL],
                               [f"{'Expand' if section.collapsed else 'Collapse'} {section.title}"])
        toggle.connect("clicked", lambda *_: self.emit("collapse-toggled", section.id, not section.collapsed))
        header.append(toggle)
        if section.color is not None:
            dot = GroupDot(config.current().group_color(section.color))
            dot.set_tooltip_text(f"Group: {section.title}")
            header.append(dot)
        title = Gtk.Label(label=section.title, xalign=0, ellipsize=Pango.EllipsizeMode.END)
        title.add_css_class("heading")
        header.append(title)
        group = next((g for g in model.groups if g.id == section.id), None)
        group_mode = section.id == model.group_mode_id  # this group is open as one
        if group is not None and group.linked:
            # One click on the title: the whole group (M28: a linked group always
            # opens in group mode; also back from a project opened alone).
            click = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY)
            click.connect("pressed", lambda _g, _n, _x, _y, gid=group.id: self.emit("group-activated", gid))
            title.add_controller(click)
            title.set_tooltip_text("Click: work on the whole group")
            # Group mode: icon and word, never the icon alone; ⚠ when out of line.
            linked = Gtk.Box(spacing=4, tooltip_text=f"Linked: its projects work as one, on {group.branch}")
            linked.append(Gtk.Image(icon_name="insert-link-symbolic"))
            linked.append(Gtk.Label(label="linked", css_classes=["caption"]))
            header.append(linked)
            alert = model.group_alerts.get(group.id)
            if alert:
                warn = Gtk.Image(icon_name="dialog-warning-symbolic", css_classes=["warning"], tooltip_text=alert)
                warn.update_property([Gtk.AccessibleProperty.LABEL], [alert])
                header.append(warn)
        count = Gtk.Label(label=str(section.count), hexpand=True, xalign=0)
        count.add_css_class("dim-label")
        count.add_css_class("numeric")
        count.set_tooltip_text(f"{section.count} repositor{'ies' if section.count != 1 else 'y'}")
        header.append(count)
        if section.is_group:
            # Totals first (F28): the sums stay visible when the group is collapsed.
            sums = snapshots.totals(model.snapshots.get(p) for p in self._section_paths(section, model))
            header.append(_badges(snapshots.group_badges(sums)))
        if group_mode:
            if any(not row.shown for row in model.project_rows.values()):
                # The rows narrow the pages (M28): one click back to every project.
                show_all = Gtk.Button(label="Show all", css_classes=["flat", "caption"], valign=Gtk.Align.CENTER,
                                      tooltip_text="Show every project of the group on the pages")
                show_all.connect("clicked", lambda *_: self.emit("projects-show-all"))
                header.append(show_all)
            # Open now as a group: the ✓ is the group's, not one project's (owner, 2026-12-03).
            header.append(Gtk.Image(icon_name="object-select-symbolic", tooltip_text="Open now, in group mode"))
        if index is not None:
            header.append(_menu_button(_group_menu(section.id, index == 0, index == n_groups - 1,
                                                   bool(group and group.linked)),
                                       f"Group {section.title}"))
        box.append(header)

        if not section.collapsed:
            if section.entries:
                # The open repository is the selected row: GNOME's own "you are here"
                # highlight, readable on the group's tint too (owner, 2026-12-01).
                # In group mode the projects the filter shows are selected (every
                # one without a filter, as if they were one repository; M28).
                rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.MULTIPLE if group_mode
                                   else Gtk.SelectionMode.SINGLE)
                rows.add_css_class("navigation-sidebar")
                if group_mode:
                    # The keyboard's Enter on a project row: a plain click.
                    rows.connect("row-activated", self._on_project_row_activated)
                for entry in section.entries:
                    row = self._build_row(entry, model, group_mode)
                    rows.append(row)
                    if group_mode and not entry.missing:
                        project = model.project_rows.get(entry.path)
                        if project is None or project.shown:
                            rows.select_row(row)
                    elif (entry.path == model.open_path and not self._open_marked
                          and model.group_mode_id is None):
                        rows.select_row(row)  # once (a guard: each repository is in one section)
                        self._open_marked = True
                box.append(rows)
            elif section.is_group:
                hint = Gtk.Label(label="No repositories in this group yet: use its menu to add one.",
                                 xalign=0, wrap=True, margin_start=12)
                hint.add_css_class("dim-label")
                hint.add_css_class("caption")
                box.append(hint)
        return box

    def _on_project_pressed(self, gesture: Gtk.GestureClick, _n: int, _x: float, _y: float, path: str) -> None:
        """A click on a project's row in group mode: the filter (Ctrl only: on Linux
        the Meta bit can come with Alt)."""
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        add = bool(gesture.get_current_event_state() & Gdk.ModifierType.CONTROL_MASK)
        self.emit("project-clicked", path, add)

    def _on_project_row_activated(self, _rows: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        path = self._project_paths.get(row)
        if path is not None:
            self.emit("project-clicked", path, False)

    @staticmethod
    def _section_paths(section: Section, model: RepoListModel) -> list[str]:
        """Every repository of a group, also when collapsed (entries are then empty)."""
        group = next((g for g in model.groups if g.id == section.id), None)
        return list(group.repos) if group else [e.path for e in section.entries]

    def _build_row(self, entry: RepoEntry, model: RepoListModel, group_mode: bool = False) -> Gtk.Widget:
        """Name · badges · ✓ open now · ⋮ (M2); the path is in the tooltip. In group
        mode the ✓ is on the group's header instead, and a project's row is the
        filter: its live counts instead of the badges, a click emits
        "project-clicked" instead of opening it."""
        content = Gtk.Box(spacing=layout.INNER)
        name = Gtk.Label(label=entry.name, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        content.append(name)
        row = Gtk.ListBoxRow(child=content)
        is_open = entry.path == model.open_path
        project = model.project_rows.get(entry.path) if group_mode else None
        if entry.missing:
            content.add_css_class("dim-label")
            content.append(Gtk.Label(label="Not found", css_classes=["caption"]))
            row.set_activatable(False)
            row.set_selectable(False)
            row.set_tooltip_text(f"{entry.path}\nThe folder no longer exists or is no longer a Git "
                                 "repository. Use Locate… if it was moved.")
        elif project is not None:
            content.append(_sync_pill(project))
            tip = f"{project.sync.tooltip}\n" if project.sync.tooltip else ""
            row.set_tooltip_text(f"{entry.path}\n{tip}{ROW_FILTER_HELP}")
            self._project_paths[row] = entry.path
            # The click is the row's own (claimed: the list's selection never decides,
            # the window sets it from the filter); the ⋮ button claims its own clicks
            # first, so it still opens its menu.
            click = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY)
            click.connect("pressed", self._on_project_pressed, entry.path)
            content.add_controller(click)
        else:
            badges, note = snapshots.repo_badges(model.snapshots.get(entry.path), model.now, live=is_open)
            content.append(_badges(badges, note))
            row.set_action_name("win.open-recent")
            row.set_action_target_value(GLib.Variant("s", entry.path))
            row.set_tooltip_text(entry.path)
        if is_open and model.group_mode_id is not None:
            # Group mode: no ✓ on any project; in bold inside the group, as the branch
            # bar and the remote box show this project.
            if group_mode:
                name.add_css_class("heading")
        elif is_open:
            name.add_css_class("heading")
            content.append(Gtk.Image(icon_name="object-select-symbolic", tooltip_text="Open now"))
        content.append(_menu_button(repo_menu(entry.path, model.groups, entry.missing),
                                    f"Actions for {entry.name}"))
        return row
