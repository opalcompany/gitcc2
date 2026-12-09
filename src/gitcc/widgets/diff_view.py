"""Read-only diff pane based on GtkSourceView 5. See CLAUDE.md §4.4.

Two collapsible sections, "Staged" and "Not staged"; only the ones with content are
shown. Setting the same diff again changes nothing (no flicker, the scroll position
and the collapsed sections stay), so the page can reload it after every refresh.

A clearer diff (owner, 2026-12-08, D2–D3): git's text is read by
`git.unified_diff` and shown as a title per file ("app.py · Modified · +12 −3"),
a title per hunk ("Lines 40–58 · def refresh():"), the old and new line numbers
and the sign in a column on the left (the text holds only the file's own lines,
so copying copies just those), removed and added lines on a tint of
[colors.diff], the words that changed on a stronger one.
"""

from __future__ import annotations

from gi.repository import Adw, Gdk, Gtk, Pango

from gitcc import config
from gitcc.git import unified_diff as ud
from gitcc.widgets import branch_style
from gitcc.widgets.branch_css import diff_tints
from gitcc.widgets.source_view import GtkSource, displayable, follow_scheme
from gitcc.widgets.status_stack import set_status

# Background of a file's title: the console's dim color at this alpha.
_FILE_TITLE_ALPHA = 0.12
_GUTTER_PAD = 8


def _rgba(color: str, alpha: float = 1.0) -> Gdk.RGBA:
    rgba = Gdk.RGBA()
    rgba.parse(color)
    rgba.alpha = alpha
    return rgba


class _Section(Gtk.Expander):
    __gtype_name__ = "GitccDiffSection"

    def __init__(self, title: str):
        super().__init__(expanded=True, margin_top=6)
        self._title = title
        self.buffer = GtkSource.Buffer(highlight_syntax=False)
        view = GtkSource.View(
            buffer=self.buffer,
            editable=False,
            cursor_visible=False,
            monospace=True,
            show_line_numbers=False,
            top_margin=4,
            bottom_margin=8,
            left_margin=8,
        )
        self._labels: list[str] = []
        self._numbers = GtkSource.GutterRendererText(xpad=_GUTTER_PAD)
        self._numbers.connect("query-data", self._on_query_data)
        view.get_gutter(Gtk.TextWindowType.LEFT).insert(self._numbers, 0)
        self._tags = self._make_tags()
        branch_style.on_refresh(self.apply_colors)
        self.apply_colors()
        self.set_child(view)

    def _make_tags(self) -> dict[str, Gtk.TextTag]:
        make = self.buffer.create_tag
        return {
            ud.FILE: make(None, weight=Pango.Weight.BOLD, scale=1.1,
                          pixels_above_lines=14, pixels_below_lines=4),
            ud.HUNK: make(None, style=Pango.Style.ITALIC, pixels_above_lines=8, pixels_below_lines=2),
            ud.HEADING: make(None, weight=Pango.Weight.HEAVY, scale=1.2,
                             pixels_above_lines=18, pixels_below_lines=6),
            ud.COMMIT: make(None, weight=Pango.Weight.BOLD, pixels_above_lines=12, pixels_below_lines=2),
            ud.NOTE: make(None, style=Pango.Style.ITALIC),
            ud.NO_NEWLINE: make(None, style=Pango.Style.ITALIC),
            ud.ADDED: make(None),
            ud.REMOVED: make(None),
            "added-word": make(None),
            "removed-word": make(None),
        }

    def apply_colors(self) -> None:
        """[colors.diff] and the dim color for the light or dark mode (again after a
        mode change or Reload configuration: branch_style.on_refresh)."""
        dark = Adw.StyleManager.get_default().get_dark()
        cfg = config.current()
        for name, (color, alpha) in diff_tints(cfg, dark).items():
            if name.endswith("-word"):
                self._tags[name].props.background_rgba = _rgba(color, alpha)
            else:
                self._tags[name].props.paragraph_background_rgba = _rgba(color, alpha)
        dim = cfg.color("console.dim", dark)
        self._tags[ud.FILE].props.paragraph_background_rgba = _rgba(dim, _FILE_TITLE_ALPHA)
        for name in (ud.HUNK, ud.NOTE, ud.NO_NEWLINE):
            self._tags[name].props.foreground_rgba = _rgba(dim)

    def _on_query_data(self, renderer: GtkSource.GutterRendererText, _lines, line: int) -> None:
        renderer.set_text(self._labels[line] if line < len(self._labels) else "", -1)

    def _iter(self, line: int, offset: int = 0) -> Gtk.TextIter:
        result = self.buffer.get_iter_at_line_offset(line, offset)
        return result[1] if isinstance(result, tuple) else result

    def _line_end(self, line: int) -> Gtk.TextIter:
        """The start of the next line (the tag covers the whole line), or the end."""
        return self._iter(line + 1) if line + 1 < self.buffer.get_line_count() else self.buffer.get_end_iter()

    def set_text(self, text: str) -> None:
        if len(text) > config.current()["diff.max_chars"]:  # per section
            size = len(text) // 1024
            text = f"Diff too large to show here ({size} KiB). Open the file in an editor instead.\n"
        blocks = ud.parse(displayable(text))
        rows = ud.rows(blocks)
        summary = ud.summary(blocks)
        self.set_label(f"{self._title} · {summary}" if summary else self._title)
        width = ud.number_width(rows)
        self._labels = [ud.gutter(row, width) for row in rows]
        self.buffer.set_text("\n".join(row.text for row in rows))
        self._tag_rows(rows)
        sample = max(self._labels, key=len, default="")
        pixels = self._numbers.create_pango_layout(sample).get_pixel_size()[0] if sample else 0
        self._numbers.set_size_request(pixels + 2 * _GUTTER_PAD if pixels else 0, -1)
        self._numbers.queue_draw()

    def _tag_rows(self, rows: list[ud.Row]) -> None:
        """One tag per run of rows of the same style (fast on long diffs), then the
        changed words."""
        start = 0
        for i in range(1, len(rows) + 1):
            if i == len(rows) or rows[i].style != rows[start].style:
                tag = self._tags.get(rows[start].style)
                if tag is not None:
                    self.buffer.apply_tag(tag, self._iter(start), self._line_end(i - 1))
                start = i
        for i, row in enumerate(rows):
            if row.words:
                tag = self._tags[f"{row.style}-word"]
                for begin, end in row.words:
                    self.buffer.apply_tag(tag, self._iter(i, begin), self._iter(i, end))


class DiffView(Gtk.Stack):
    __gtype_name__ = "GitccDiffView"

    def __init__(
        self,
        titles: tuple[str, str] = ("Staged", "Not staged"),
        empty_description: str = "The selection has no staged or unstaged changes.",
    ):
        """`titles` of the two sections; pages with a single diff pass it as the
        first one and leave the second empty."""
        super().__init__(vexpand=True, hexpand=True)
        self._current: tuple[str, str] | None = None
        self._empty_description = empty_description

        self._status = Adw.StatusPage(icon_name="text-x-generic-symbolic")
        self._status.add_css_class("compact")
        self.add_named(self._status, "message")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_start=6, margin_end=6)
        self._staged = _Section(titles[0])
        self._unstaged = _Section(titles[1])
        box.append(self._staged)
        box.append(self._unstaged)
        self._scroller = Gtk.ScrolledWindow(child=box)
        self.add_named(self._scroller, "diff")

        follow_scheme(self._staged.buffer, self._unstaged.buffer)
        self.show_message("No file selected", "Select a file or folder to see its changes.")

    def show_message(self, title: str, description: str = "") -> None:
        self._current = None
        set_status(self._status, title, description)
        self.set_visible_child_name("message")

    def scroll_to_top(self) -> None:
        """For a newly selected file (a refresh of the same file keeps the position)."""
        self._scroller.get_vadjustment().set_value(0)

    def set_diff(self, staged: str, unstaged: str) -> None:
        if (staged, unstaged) == self._current:
            return
        if not staged.strip() and not unstaged.strip():
            self.show_message("No changes to show", self._empty_description)
            return
        self._current = (staged, unstaged)
        for section, text in ((self._staged, staged), (self._unstaged, unstaged)):
            section.set_visible(bool(text.strip()))
            section.set_text(text)
        self.set_visible_child_name("diff")
