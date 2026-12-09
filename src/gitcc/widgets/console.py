"""Read-only command console at the bottom of the window. See CLAUDE.md §4.9.

Shows every git command the app runs, grouped as blocks: a header line (time,
command, exit status, duration) followed by its output. Output of commands that run
at the same time never interleaves, because each block has its own text marks.
Queries are recorded but only shown when "Show queries" is on.
"""

from __future__ import annotations

import shlex
from datetime import datetime

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

from gitcc import config, system
from gitcc.git.models import Category, CommandRecord
from gitcc.git.runner import GitRunner
from gitcc.widgets.menus import popup_menu_at

# Text tags colored from [colors.console] (light/dark); tags cannot use CSS variables.
_COLOR_TAGS = ("dim", "success", "error")


def _max_records() -> int:
    return config.current()["console.max_records"]


class _Block:
    """Text marks of one command block in the buffer."""

    def __init__(self, record: CommandRecord, start_mark: Gtk.TextMark,
                 status_mark: Gtk.TextMark, end_mark: Gtk.TextMark):
        self.record = record
        self.start_mark = start_mark
        self.status_mark = status_mark
        self.end_mark = end_mark


def _command_text(record: CommandRecord) -> str:
    """Shell-quoted (argv is already redacted), so it can be pasted into a terminal."""
    return shlex.join(record.argv)


class ConsolePanel(Gtk.Box):
    __gtype_name__ = "GitccConsolePanel"

    expanded = GObject.Property(type=bool, default=True)

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("view")
        self._records: list[CommandRecord] = []
        self._blocks: dict[int, _Block] = {}
        self._root = ""
        self._placeholder_shown = False
        self._filter = ""
        self._menu_block: _Block | None = None

        # -- header row ---------------------------------------------------------
        header = Gtk.Box(spacing=8, margin_start=12, margin_end=6, margin_top=4, margin_bottom=4)
        header.append(Gtk.Image(icon_name="utilities-terminal-symbolic",
                                tooltip_text="The Git commands gitcc runs. Read-only: you cannot type here."))
        title = Gtk.Label(label="Commands")
        title.add_css_class("heading")
        # "read-only" (the console takes no input) is in the tooltip: next to a
        # repository name it read as "the repository is read-only" (F15).
        title.set_tooltip_text("The Git commands gitcc runs. Read-only: you cannot type here.")
        header.append(title)
        self._title = title
        self._project_label = Gtk.Label(ellipsize=Pango.EllipsizeMode.END, max_width_chars=20)
        self._project_label.add_css_class("dim-label")
        header.append(self._project_label)

        # One-line summary of the last command, shown when the console is collapsed.
        self._last_label = Gtk.Label(hexpand=True, xalign=0, ellipsize=3)  # END
        self._last_label.add_css_class("monospace")
        self._last_label.add_css_class("dim-label")
        header.append(self._last_label)
        # Keeps the controls and the status on the right while the summary is hidden.
        self._spacer = Gtk.Box(hexpand=True)
        header.append(self._spacer)

        # M8: search behind an icon that reveals the field, "Show queries" as a toggle
        # icon; the bar keeps room for the status on the right.
        self._search = Gtk.SearchEntry(placeholder_text="Search commands", width_chars=18)
        self._search.set_tooltip_text(
            f"Show only commands whose text or output contains this ({system.primary_key_label()}+F)")
        self._search.connect("search-changed", self._on_search_changed)
        self._search.connect("stop-search", lambda *_: self._search_toggle.set_active(False))
        self._search_revealer = Gtk.Revealer(child=self._search, reveal_child=False,
                                             transition_type=Gtk.RevealerTransitionType.SLIDE_LEFT)
        header.append(self._search_revealer)
        self._search_toggle = Gtk.ToggleButton(icon_name="system-search-symbolic", css_classes=["flat"],
                                               tooltip_text=f"Search commands ({system.primary_key_label()}+F)")
        self._search_toggle.update_property([Gtk.AccessibleProperty.LABEL], ["Search commands"])
        self._search_toggle.connect("toggled", self._on_search_toggled)
        header.append(self._search_toggle)

        self._queries_check = Gtk.ToggleButton(icon_name="view-reveal-symbolic", css_classes=["flat"],
                                               active=config.current()["console.show_queries"])
        self._queries_check.set_tooltip_text(
            "Show queries: also show the read-only commands the app runs to refresh its views"
        )
        self._queries_check.update_property([Gtk.AccessibleProperty.LABEL], ["Show queries"])
        self._queries_check.connect("toggled", lambda *_: self._rebuild())
        header.append(self._queries_check)

        # Status of gitcc itself (milestone 21): data folder, https, hooks and LFS,
        # set by the window. In the bar, so it stays in sight also when collapsed.
        self.status_box = Gtk.Box(spacing=2, margin_start=6)
        header.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL, margin_top=4, margin_bottom=4))
        header.append(self.status_box)

        self._toggle = Gtk.Button(icon_name="pan-down-symbolic")
        self._toggle.add_css_class("flat")
        self._toggle.set_tooltip_text(f"Hide console ({system.primary_key_label()}+`)")
        self._toggle.connect("clicked", lambda *_: self.set_property("expanded", not self.expanded))
        header.append(self._toggle)
        self.append(header)

        # -- log ----------------------------------------------------------------
        self._view = Gtk.TextView(
            editable=False,
            cursor_visible=False,
            monospace=True,
            wrap_mode=Gtk.WrapMode.NONE,
            top_margin=6,
            bottom_margin=6,
            left_margin=12,
            right_margin=12,
        )
        self._buffer = self._view.get_buffer()
        self._tags = {name: self._buffer.create_tag(name) for name in _COLOR_TAGS}
        self._buffer.create_tag("command", weight=600)
        self._scroller = Gtk.ScrolledWindow(vexpand=True, child=self._view)

        # Right click on an entry: copy its command or its output.
        click = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        click.connect("pressed", self._on_right_click)
        self._view.add_controller(click)
        actions = Gio.SimpleActionGroup()
        for name, callback in (("copy-command", self._copy_command), ("copy-output", self._copy_output)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda *_a, cb=callback: cb())
            actions.add_action(action)
        self.insert_action_group("console", actions)
        self._menu = Gio.Menu()
        self._menu.append("Copy command", "console.copy-command")
        self._menu.append("Copy output", "console.copy-output")
        self._revealer = Gtk.Revealer(
            child=self._scroller,
            reveal_child=True,
            vexpand=True,
            transition_type=Gtk.RevealerTransitionType.SLIDE_UP,
        )
        self.append(Gtk.Separator())
        self.append(self._revealer)

        style = Adw.StyleManager.get_default()
        style.connect("notify::dark", lambda *_: self.apply_config())
        self.apply_config()
        self.connect("notify::expanded", lambda *_: self._on_expanded())
        self._on_expanded()

    # -- public API -----------------------------------------------------------

    def attach(self, runner: GitRunner) -> None:
        runner.connect("command-started", self._on_started)
        runner.connect("command-output", self._on_output)
        runner.connect("command-finished", self._on_finished)

    @property
    def show_queries(self) -> bool:
        return self._queries_check.get_active()

    def set_project(self, name: str | None, root: str = "") -> None:
        self._root = root
        self._project_label.set_label(name or "")

    def load_history(self, records: list[CommandRecord]) -> None:
        """Replace the content with saved history (entries are finished commands)."""
        self._records = list(records)[-_max_records():]
        self._rebuild()

    def apply_config(self) -> None:
        """Colors for the light/dark mode, and the record limit (after a reload)."""
        dark = Adw.StyleManager.get_default().get_dark()
        for name in _COLOR_TAGS:
            self._tags[name].set_property("foreground", config.current().color(f"console.{name}", dark))
        if len(self._records) > _max_records():
            self._records = self._records[-_max_records():]
            self._rebuild()

    def focus_search(self) -> None:
        self.set_property("expanded", True)
        self._search_toggle.set_active(True)
        self._search.grab_focus()

    def set_narrow(self, narrow: bool) -> None:
        """Narrow window (M3, M8): icons only; the window does the same for the status
        buttons, except what is turned on."""
        self._title.set_visible(not narrow)
        self._project_label.set_visible(not narrow)

    # -- search and context menu ----------------------------------------------------

    def _on_search_toggled(self, button: Gtk.ToggleButton) -> None:
        self._search_revealer.set_reveal_child(button.get_active())
        if button.get_active():
            self._search.grab_focus()
        elif self._search.get_text():
            self._search.set_text("")  # hidden search filters nothing

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        self._filter = entry.get_text().strip().lower()
        self._rebuild()

    def _matches(self, record: CommandRecord) -> bool:
        if not self._filter:
            return True
        if self._filter in _command_text(record).lower():
            return True
        return any(self._filter in text.lower() for _stream, text in record.output)

    def _on_right_click(self, gesture: Gtk.GestureClick, _n: int, x: float, y: float) -> None:
        bx, by = self._view.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, int(x), int(y))
        found, it = self._view.get_iter_at_location(bx, by)
        if not found:
            return
        offset = it.get_offset()
        for block in self._blocks.values():
            start = self._buffer.get_iter_at_mark(block.start_mark).get_offset()
            end = self._buffer.get_iter_at_mark(block.end_mark).get_offset()
            if start <= offset <= end:
                self._menu_block = block
                break
        else:
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        popup_menu_at(self._view, self._menu, x, y)

    def _copy_command(self) -> None:
        if self._menu_block is not None:
            self.get_clipboard().set(_command_text(self._menu_block.record))

    def _copy_output(self) -> None:
        if self._menu_block is not None:
            self.get_clipboard().set("\n".join(text for _s, text in self._menu_block.record.output))

    # -- runner signals ---------------------------------------------------------

    def _on_started(self, _runner, record: CommandRecord) -> None:
        self._records.append(record)
        if len(self._records) > _max_records():
            self._records = self._records[-_max_records():]
        if self._visible(record):
            self._insert_block(record)
            self._update_last(record)

    def _on_output(self, _runner, record: CommandRecord, stream: str, text: str) -> None:
        block = self._blocks.get(record.id)
        if block is not None:
            self._insert_output(block, stream, text, failed=False)
            self._scroll_to_end()

    def _on_finished(self, _runner, record: CommandRecord) -> None:
        block = self._blocks.get(record.id)
        if block is not None:
            self._insert_status(block, record)
            self._update_last(record)
            self._scroll_to_end()

    # -- rendering --------------------------------------------------------------

    def _visible(self, record: CommandRecord) -> bool:
        return (record.category is Category.ACTION or self.show_queries) and self._matches(record)

    def _rebuild(self) -> None:
        self._buffer.set_text("")
        self._blocks.clear()
        self._placeholder_shown = False
        last = None
        for record in self._records:
            if not self._visible(record):
                continue
            block = self._insert_block(record)
            for stream, text in record.output:
                self._insert_output(block, stream, text, failed=bool(record.exit_code))
            if not record.running:
                self._insert_status(block, record)
            last = record
        if last:
            self._update_last(last)
        else:
            self._show_placeholder()
        self._scroll_to_end()

    def _show_placeholder(self) -> None:
        if self._filter:
            text = "No command matches the search."
        else:
            text = "Every Git command that changes something will appear here."
            if not self.show_queries:
                text += " Turn on “Show queries” to also see the read-only ones."
        self._buffer.insert_with_tags(self._buffer.get_end_iter(), text, self._tags["dim"])
        self._placeholder_shown = True

    def _insert_block(self, record: CommandRecord) -> _Block:
        buf = self._buffer
        if self._placeholder_shown:
            buf.set_text("")
            self._placeholder_shown = False
        end = buf.get_end_iter()
        if buf.get_char_count():
            buf.insert(end, "\n")
        start_mark = buf.create_mark(None, end, True)
        stamp = datetime.fromtimestamp(record.started).strftime("%H:%M:%S")
        buf.insert_with_tags(end, f"{stamp}  ", self._tags["dim"])
        buf.insert_with_tags_by_name(end, "$ " + _command_text(record), "command")
        if self._root and record.cwd and record.cwd != self._root:
            buf.insert_with_tags(end, f"  (in {record.cwd})", self._tags["dim"])
        status_mark = buf.create_mark(None, end, True)
        end_mark = buf.create_mark(None, end, False)  # moves forward with output
        block = _Block(record, start_mark, status_mark, end_mark)
        self._blocks[record.id] = block
        return block

    def _insert_output(self, block: _Block, stream: str, text: str, failed: bool) -> None:
        it = self._buffer.get_iter_at_mark(block.end_mark)
        tag = self._tags["error"] if failed and stream == "stderr" else self._tags["dim"]
        self._buffer.insert_with_tags(it, "\n          " + text, tag)

    def _insert_status(self, block: _Block, record: CommandRecord) -> None:
        it = self._buffer.get_iter_at_mark(block.status_mark)
        ok = record.exit_code == 0
        status = f"   {'✓' if ok else '✗'} {record.exit_code}"
        self._buffer.insert_with_tags(it, status, self._tags["success" if ok else "error"])
        it = self._buffer.get_iter_at_mark(block.status_mark)
        it.forward_chars(len(status))
        if record.duration is not None:
            self._buffer.insert_with_tags(it, f"  {record.duration:.1f}s", self._tags["dim"])
        if not ok:
            # Re-color the output of a failed command so the error stands out.
            start = self._buffer.get_iter_at_mark(block.status_mark)
            start.forward_line()
            end = self._buffer.get_iter_at_mark(block.end_mark)
            self._buffer.remove_tag(self._tags["dim"], start, end)
            self._buffer.apply_tag(self._tags["error"], start, end)

    def _update_last(self, record: CommandRecord) -> None:
        if record.running:
            mark = "…"
        else:
            mark = "✓" if record.exit_code == 0 else f"✗ {record.exit_code}"
        self._last_label.set_label(f"$ {_command_text(record)}   {mark}")

    def _scroll_to_end(self) -> None:
        adj = self._scroller.get_vadjustment()
        at_bottom = adj.get_value() >= adj.get_upper() - adj.get_page_size() - 40
        if at_bottom:
            # Wait for the new text to be measured, then follow it.
            def follow() -> bool:
                adj.set_value(adj.get_upper() - adj.get_page_size())
                return GLib.SOURCE_REMOVE

            GLib.idle_add(follow)

    def _on_expanded(self) -> None:
        self._revealer.set_reveal_child(self.expanded)
        self._last_label.set_visible(not self.expanded)
        self._spacer.set_visible(self.expanded)
        self._toggle.set_icon_name("pan-down-symbolic" if self.expanded else "pan-up-symbolic")
        self._toggle.set_tooltip_text(
            f"{'Hide' if self.expanded else 'Show'} console ({system.primary_key_label()}+`)"
        )
        self._toggle.update_property([Gtk.AccessibleProperty.LABEL],
                                     [f"{'Hide' if self.expanded else 'Show'} console"])