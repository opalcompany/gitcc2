"""Change tree widget: Gtk.ListView over a Gtk.TreeListModel. See CLAUDE.md §4.4, §4.10.

Rows: expander, tri-state checkbox (= staged state in the index), icon, name, file
count on collapsed folders, status letter. The model is updated in place by path
(change_tree.sync_store), so refreshes keep expanded folders, the selection and the
scroll position. Expanded folders are also remembered by path, so a folder that
disappears for a while (all its files committed) comes back expanded.

The view only reports what the user clicked (signals); the page runs git.
"""

from __future__ import annotations

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

from gitcc.widgets.branch_css import FILE_ROW, HIGHLIGHT, file_css_class
from gitcc.widgets.change_tree import CheckState, FolderNode, TreeItem, file_color_gap, sync_store
from gitcc.widgets.menus import popup_menu_at
from gitcc.widgets.status_stack import set_status

# By the row's code (owner, 2026-12-19: three letters, models.CODES); "mod+" as "mod".
_LETTER_CLASSES = {
    "mod": "accent",
    "typ": "accent",
    "ren": "accent",
    "cpy": "success",
    "add": "success",
    "del": "error",
    "cnf": "error",
    "new": "dim-label",
    "trn": "warning",  # Push page: sent inside the commits, absent from the final state
    "exl": "dim-label",  # ignored by .git/info/exclude (owner, 2026-12-19)
    "ign": "dim-label",  # ignored by a .gitignore
    "exg": "dim-label",  # ignored by the global excludes file
    "skp": "warning",  # git does not look at this file (assume-unchanged, skip-worktree)
    "nch": "dim-label",  # unchanged (owner, 2026-12-08: every row ends with its box's symbol)
    "der": "dim-label",  # deleted in the branch's history (Files page)
}

# The file name's look by state (owner, 2026-12-04; change_tree.file_style): theme
# text colors, italic for ignored, struck through for deleted.
_NAME_CLASSES = {
    "modified": "accent",
    "added": "success",
    "deleted": "error",
    "unmerged": "error",
    "ignored": "dim-label",
    "unchanged": "dim-label",
    "unwatched": "warning",
    "removed": "dim-label",  # Files page, Deleted: grey and struck through
}

_CHECK_TOOLTIPS = {
    CheckState.CHECKED: "Staged: will be committed. Click to unstage.",
    CheckState.PARTIAL: "Partly staged. Click to stage everything.",
    CheckState.UNCHECKED: "Not staged. Click to stage.",
    CheckState.NONE: None,
}


def _name_attributes(style: str) -> Pango.AttrList | None:
    attrs = Pango.AttrList()
    if style == "ignored":
        attrs.insert(Pango.attr_style_new(Pango.Style.ITALIC))
    elif style in ("deleted", "removed"):
        attrs.insert(Pango.attr_strikethrough_new(True))
    else:
        return None
    return attrs


class _Row(Gtk.Box):
    """Widget of one list row; rebound to different TreeListRows while scrolling."""

    __gtype_name__ = "GitccChangeTreeRow"

    def __init__(self, view: ChangeTreeView):
        super().__init__()
        self._view = view
        self._tree_row: Gtk.TreeListRow | None = None
        self._item: TreeItem | None = None
        self._handlers: list[tuple[GObject.Object, int]] = []
        self._updating = False
        self._kind_class = ""  # the row's file kind color class, when kind_colors

        box = Gtk.Box(spacing=6)
        self._check = Gtk.CheckButton(visible=view.checkable)
        self._check.connect("toggled", self._on_toggled)
        box.append(self._check)
        # The kind's color starts at the icon (owner, 2026-12-08): the indentation,
        # the expander and the checkbox stay outside, so the tree's steps show.
        self._colored = Gtk.Box(spacing=6, hexpand=True, css_classes=[FILE_ROW] if view.kind_colors else [])
        box.append(self._colored)
        self._icon = Gtk.Image()
        self._colored.append(self._icon)
        self._name = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.MIDDLE)
        self._colored.append(self._name)
        self._count = Gtk.Label()
        self._count.add_css_class("caption")
        self._count.add_css_class("dim-label")
        self._colored.append(self._count)
        self._letter = Gtk.Label(width_chars=4, xalign=0)  # "mod+": codes in one column
        self._letter.add_css_class("monospace")
        self._colored.append(self._letter)

        self._expander = Gtk.TreeExpander(child=box, hexpand=True)
        self.append(self._expander)

        if view.has_menu:
            click = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
            click.connect("pressed", self._on_right_click)
            self.add_controller(click)

    def _on_right_click(self, gesture: Gtk.GestureClick, _n: int, x: float, y: float) -> None:
        if self._item is not None:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self._view.show_menu(self, self._item, x, y)

    def bind(self, tree_row: Gtk.TreeListRow) -> None:
        self._tree_row = tree_row
        self._item = tree_row.get_item()
        self._expander.set_list_row(tree_row)
        self._handlers = [
            (self._item, self._item.connect("changed", lambda *_: self._render())),
            (tree_row, tree_row.connect("notify::expanded", lambda *_: self._render_count())),
        ]
        self._render()

    def unbind(self) -> None:
        for obj, handler in self._handlers:
            obj.disconnect(handler)
        self._handlers = []
        self._expander.set_list_row(None)
        self._tree_row = self._item = None

    def _render(self) -> None:
        item = self._item
        if item is None:
            return
        self._updating = True
        try:
            self._check.set_active(item.check_state is CheckState.CHECKED)
            self._check.set_inconsistent(item.check_state is CheckState.PARTIAL)
        finally:
            self._updating = False
        self._check.set_tooltip_text(_CHECK_TOOLTIPS[item.check_state])
        self._check.set_visible(self._view.checkable and item.check_state is not CheckState.NONE)
        # A screen reader names the file, not just "check box" (audit, accessibility).
        verb = "Unstage" if item.check_state is CheckState.CHECKED else "Stage"
        self._check.update_property([Gtk.AccessibleProperty.LABEL], [f"{verb} {item.path or item.name}"])
        if item.style == "unwatched":
            icon = "dialog-warning-symbolic"  # never color alone
        elif item.is_folder or item.path.endswith("/"):
            icon = "folder-symbolic"
        else:
            icon = "text-x-generic-symbolic"
        self._icon.set_from_icon_name(icon)
        self._name.set_label(item.name)
        for css in set(_NAME_CLASSES.values()):
            self._name.remove_css_class(css)
        if self._kind_class:
            self._colored.remove_css_class(self._kind_class)
            self._kind_class = ""
        if self._view.kind_colors:
            # The row's background says its kind (owner, 2026-12-08), a folder's the
            # most important kind inside it; the name keeps the theme's text color,
            # the letter and the italic / struck name stay.
            if item.color is not None:
                self._kind_class = file_css_class(item.color)
                self._colored.add_css_class(self._kind_class)
        elif item.style in _NAME_CLASSES:
            self._name.add_css_class(_NAME_CLASSES[item.style])
        self.apply_gap()
        attributes = _name_attributes(item.style)
        if item.is_folder and self._view.kind_colors:
            attributes = Pango.AttrList()  # folders in bold (owner, 2026-12-08)
            attributes.insert(Pango.attr_weight_new(Pango.Weight.BOLD))
        self._name.set_attributes(attributes)
        self.set_tooltip_text(item.tooltip)
        for css in set(_LETTER_CLASSES.values()):
            self._letter.remove_css_class(css)
        self._letter.set_label(item.letter)
        if (css := _LETTER_CLASSES.get(item.letter.rstrip("+"))) is not None:
            self._letter.add_css_class(css)
        self._render_count()
        self.render_highlight()

    def render_highlight(self) -> None:
        """A file the view lights up (ChangeTreeView.highlight) on the accent's tint."""
        lit = self._item is not None and self._item.path in self._view.highlighted
        if lit:
            self._colored.add_css_class(HIGHLIGHT)
        else:
            self._colored.remove_css_class(HIGHLIGHT)

    def apply_gap(self) -> None:
        """A file's color ends where every file's does (the view's `file_gap`); a
        folder's runs to the end of the row."""
        item = self._item
        file_row = self._view.kind_colors and item is not None and not item.is_folder
        self._colored.set_margin_end(self._view.file_gap if file_row else 0)

    def _render_count(self) -> None:
        if self._item is None or self._tree_row is None:
            return
        collapsed_folder = self._item.is_folder and not self._tree_row.get_expanded()
        # Commit and Files trees: what the folder holds by code ("18 mod · 5 new"), else a count.
        self._count.set_label(self._item.summary if self._view.kind_colors else str(self._item.file_count))
        self._count.set_visible(collapsed_folder)

    def _on_toggled(self, _button: Gtk.CheckButton) -> None:
        if self._updating or self._item is None:
            return
        self._updating = True
        self._check.set_inconsistent(False)
        self._updating = False
        self._view.toggle(self._item)


class ChangeTreeView(Gtk.Box):
    __gtype_name__ = "GitccChangeTreeView"

    __gsignals__ = {
        "stage-requested": (GObject.SignalFlags.RUN_FIRST, None, (object,)),  # list[str]
        "unstage-requested": (GObject.SignalFlags.RUN_FIRST, None, (object,)),  # list[str]
        "selection-changed": (GObject.SignalFlags.RUN_FIRST, None, (object,)),  # TreeItem | None
        # (action name, TreeItem) chosen in the row's context menu
        "row-action": (GObject.SignalFlags.RUN_FIRST, None, (str, object)),
    }

    def __init__(
        self,
        checkable: bool = True,
        empty_title: str = "No changes",
        empty_description: str = "The working tree matches the last commit.",
        menu: list[tuple[str, str] | None] | None = None,
        menu_enabled=None,
        kind_colors: bool = False,
    ):
        """`checkable` False: read-only tree (Push page), rows have no checkbox.
        Every folder starts collapsed, in every tree (owner, 2026-12-08); only the
        user opens them (and Expand all), and a refresh keeps what is open.
        `menu`: context menu entries (label, action name), None = separator; the
        chosen one is reported with "row-action". `menu_enabled(item, name)`: whether
        an entry applies to that row (default: all).
        `kind_colors`: each file row's background in its kind's color, the legend
        of the filter bar's checkboxes (the Commit and Files trees; owner,
        2026-12-08); otherwise the file names are colored by state.
        """
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.checkable = checkable
        self.kind_colors = kind_colors
        self.has_menu = bool(menu)
        self._menu_item: TreeItem | None = None
        self._menu_enabled = menu_enabled
        self._actions: dict[str, Gio.SimpleAction] = {}
        self._folder_paths: set[str] = set()
        self._menu_model = Gio.Menu()
        if menu:
            group = Gio.SimpleActionGroup()
            section = Gio.Menu()
            for entry in menu:
                if entry is None:
                    self._menu_model.append_section(None, section)
                    section = Gio.Menu()
                    continue
                label, name = entry
                section.append(label, f"tree.{name}")
                action = Gio.SimpleAction.new(name, None)
                action.connect("activate", lambda _a, _p, n=name: self._menu_item
                               and self.emit("row-action", n, self._menu_item))
                group.add_action(action)
                self._actions[name] = action
            self._menu_model.append_section(None, section)
            self.insert_action_group("tree", group)
        self._root = Gio.ListStore(item_type=TreeItem)
        self._expanded: set[str] = set()
        self._generation = 0
        self._selected_path: str | None = None
        self.highlighted: set[str] = set()  # files lit up (Push pages: a type pill)
        self._emitted: TreeItem | None = None
        self._syncing = False
        self._restoring = False
        self._idle_id = 0

        self._tree_model = Gtk.TreeListModel.new(self._root, False, False, self._create_children)
        self._tree_model.connect("items-changed", lambda *_: self._schedule_check())
        self._selection = Gtk.SingleSelection(
            model=self._tree_model, autoselect=False, can_unselect=True
        )
        self._selection.connect("notify::selected-item", self._on_selected)

        # kind_colors: file rows' color ends at FILE_COLOR_SHARE of the visible width,
        # updated when it changes (every row widget is kept to apply it).
        self.file_gap = 0
        self._rows: list[_Row] = []

        def setup(_factory, list_item) -> None:
            row = _Row(self)
            self._rows.append(row)
            list_item.set_child(row)

        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", setup)
        factory.connect("bind", lambda _f, li: li.get_child().bind(li.get_item()))
        factory.connect("unbind", lambda _f, li: li.get_child().unbind())
        self._list = Gtk.ListView(model=self._selection, factory=factory)
        self._list.add_css_class("navigation-sidebar")
        if menu:
            # The row menu from the keyboard too (audit, usability): Shift+F10 / Menu.
            keys = Gtk.ShortcutController()
            keys.add_shortcut(Gtk.Shortcut(
                trigger=Gtk.ShortcutTrigger.parse_string("<Shift>F10|Menu"),
                action=Gtk.CallbackAction.new(lambda *_: self._menu_for_selection() or True)))
            self._list.add_controller(keys)

        self._stack = Gtk.Stack(vexpand=True)
        scroller = Gtk.ScrolledWindow(child=self._list)
        if kind_colors:
            scroller.get_hadjustment().connect("notify::page-size", self._on_width_changed)
        self._stack.add_named(scroller, "list")
        empty = Adw.StatusPage(
            icon_name="object-select-symbolic",
            title=empty_title,
            description=empty_description,
        )
        empty.add_css_class("compact")
        self._empty = empty
        self._empty_button = Gtk.Button(halign=Gtk.Align.CENTER, visible=False,
                                        css_classes=["pill", "suggested-action"])
        empty.set_child(self._empty_button)
        self._stack.add_named(empty, "empty")
        # Loading (F7): shown by the page only when reading takes more than 300 ms.
        self._loading_page = Adw.StatusPage(title="Reading changes…",
                                            child=Gtk.Spinner(spinning=True, halign=Gtk.Align.CENTER))
        self._loading_page.add_css_class("compact")
        self._stack.add_named(self._loading_page, "loading")
        self._has_items = False
        self._stack.set_visible_child_name("empty")
        self.append(self._stack)

    def _on_width_changed(self, adjustment: Gtk.Adjustment, _pspec) -> None:
        """The width is set while GTK lays the window out: the rows' margins change
        right after, not in the middle of it."""
        gap = file_color_gap(int(adjustment.get_page_size()))
        if gap != self.file_gap:
            self.file_gap = gap
            GLib.idle_add(self._apply_gaps)

    def _apply_gaps(self) -> bool:
        for row in self._rows:
            row.apply_gap()
        return GLib.SOURCE_REMOVE

    # -- public API -----------------------------------------------------------

    def set_empty(self, title: str, description: str, button: str | None = None,
                  action: str | None = None) -> None:
        """The empty state, with the one action that helps next (F8), or none."""
        set_status(self._empty, title, description)
        self._empty_button.set_visible(button is not None)
        if button is not None:
            self._empty_button.set_label(button)
            self._empty_button.set_action_name(action)

    def focus_list(self) -> None:
        """Keyboard focus on the rows (or on the empty state's button)."""
        if self._has_items:
            self._list.grab_focus()
        elif self._empty_button.get_visible():
            self._empty_button.grab_focus()

    def set_loading(self, loading: bool, title: str | None = None) -> None:
        """A spinner instead of the (stale or empty) list while it is read again."""
        if title:
            self._loading_page.set_title(title)
        if loading:
            self._stack.set_visible_child_name("loading")
        else:
            self._stack.set_visible_child_name("list" if self._has_items else "empty")

    def reset(self) -> None:
        """Start over for another repository (or list): every folder collapsed."""
        self._root.remove_all()
        self._has_items = False
        self._expanded = set()
        self._selected_path = None

    def expand_all(self) -> None:
        """Every folder open (children rows are inserted after their folder, so one
        pass reaches the deepest ones)."""
        self._expanded |= self._folder_paths
        i = 0
        while i < self._tree_model.get_n_items():
            row = self._tree_model.get_row(i)
            if row.get_item().is_folder and not row.get_expanded():
                row.set_expanded(True)
            i += 1

    def collapse_all(self) -> None:
        self._expanded.clear()
        for i in reversed(range(self._tree_model.get_n_items())):
            row = self._tree_model.get_row(i)
            if row is not None and row.get_expanded():
                row.set_expanded(False)

    def highlight(self, paths: set[str]) -> None:
        """Light up these files (owner, 2026-12-08: a click on a type pill of the
        Push pages), open the folders above them and scroll to the first; an empty
        set clears it. Kept across refreshes of the same tree."""
        self.highlighted = set(paths)
        above = {"/".join(p.split("/")[:i]) for p in paths for i in range(1, p.count("/") + 1)}
        self._expanded |= above
        first = None
        i = 0
        while i < self._tree_model.get_n_items():  # children follow their folder: one pass
            row = self._tree_model.get_row(i)
            item = row.get_item()
            if item.is_folder and item.path in above and not row.get_expanded():
                row.set_expanded(True)
            if first is None and item.path in self.highlighted:
                first = i
            i += 1
        for row_widget in self._rows:
            row_widget.render_highlight()
        if first is not None:
            self._list.scroll_to(first, Gtk.ListScrollFlags.NONE, None)

    def select_path(self, path: str) -> bool:
        """Open the folders above `path` and select it ("Show in Workspace"); False when
        the tree does not have it (yet). Children are inserted right after their
        folder, so one pass opens every level."""
        parts = path.split("/")
        above = {"/".join(parts[:i]) for i in range(1, len(parts))}
        self._expanded |= above
        i = 0
        while i < self._tree_model.get_n_items():
            row = self._tree_model.get_row(i)
            item = row.get_item()
            if item.is_folder and item.path in above and not row.get_expanded():
                row.set_expanded(True)
            if item.path == path:
                self._selection.set_selected(i)
                self._list.scroll_to(i, Gtk.ListScrollFlags.FOCUS, None)
                return True
            i += 1
        return False

    def expand_buttons(self) -> list[Gtk.Widget]:
        """Expand all / Collapse all (owner, 2026-12-04), for the tree's header."""
        buttons = []
        for icon, label, callback in (("pan-down-symbolic", "Expand all", self.expand_all),
                                      ("pan-end-symbolic", "Collapse all", self.collapse_all)):
            button = Gtk.Button(icon_name=icon, tooltip_text=label, css_classes=["flat"],
                                valign=Gtk.Align.CENTER)
            button.update_property([Gtk.AccessibleProperty.LABEL], [label])
            button.connect("clicked", lambda *_a, c=callback: c())
            buttons.append(button)
        return buttons

    def set_tree(self, root: FolderNode) -> None:
        self._folder_paths = {folder.path for folder in root.iter_folders()}
        self._syncing = True
        try:
            sync_store(self._root, root.children)
        finally:
            self._syncing = False
        self._has_items = bool(root.children)
        self._stack.set_visible_child_name("list" if root.children else "empty")
        self._schedule_check()

    def _menu_for_selection(self) -> None:
        row = self._selection.get_selected_item()
        if row is not None:
            width = self._list.get_width()
            self.show_menu(self._list, row.get_item(), width / 3, 24)

    def show_menu(self, row: Gtk.Widget, item: TreeItem, x: float, y: float) -> None:
        self._menu_item = item
        for name, action in self._actions.items():
            action.set_enabled(self._menu_enabled is None or self._menu_enabled(item, name))
        popup_menu_at(row, self._menu_model, x, y)

    def toggle(self, item: TreeItem) -> None:
        """Checkbox clicked: checked -> unstage, unchecked or partial -> stage."""
        item.dirty = True  # redraw on the next refresh even if git refused
        if item.check_state is CheckState.CHECKED:
            self.emit("unstage-requested", list(item.unstage_paths))
        else:
            self.emit("stage-requested", list(item.stage_paths))

    # -- model ------------------------------------------------------------------

    @staticmethod
    def _create_children(item: TreeItem) -> Gio.ListModel | None:
        return item.children

    def _on_selected(self, *_args) -> None:
        if not self._syncing and not self._restoring:
            row = self._selection.get_selected_item()
            self._selected_path = row.get_item().path if row else None
        self._schedule_check()

    def _schedule_check(self) -> None:
        if not self._idle_id:
            self._idle_id = GLib.idle_add(self._check_rows)

    def _check_rows(self) -> bool:
        """After any change of the visible rows: track or restore expansion, then
        restore the selection.

        A folder row that was already visible at the previous check and changed its
        expanded state was toggled by the user: remember that. A folder row that is
        new (just added, or its parent was just expanded) gets its remembered state.
        """
        self._idle_id = 0
        self._generation += 1
        previous = self._generation - 1
        i = 0
        while i < self._tree_model.get_n_items():
            row = self._tree_model.get_row(i)
            item: TreeItem = row.get_item()
            if item.is_folder:
                expanded = row.get_expanded()
                if item.seen_generation == previous:
                    if expanded:
                        self._expanded.add(item.path)
                    else:
                        self._expanded.discard(item.path)
                elif item.path in self._expanded and not expanded:
                    row.set_expanded(True)  # children are inserted after i
                item.seen_generation = self._generation
            i += 1
        self._restore_selection()
        return GLib.SOURCE_REMOVE

    def _restore_selection(self) -> None:
        row = self._selection.get_selected_item()
        current = row.get_item() if row else None
        if self._selected_path is not None and (current is None or current.path != self._selected_path):
            for i in range(self._tree_model.get_n_items()):
                if self._tree_model.get_row(i).get_item().path == self._selected_path:
                    self._restoring = True
                    self._selection.set_selected(i)
                    self._restoring = False
                    current = self._tree_model.get_row(i).get_item()
                    break
        if current is not self._emitted:
            self._emitted = current
            self.emit("selection-changed", current)
