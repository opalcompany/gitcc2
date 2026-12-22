"""One picture of the "Merge…" window (M31 S2), drawn from merge_choice.Picture:
one row per commit, newest at the top, each commit's title a real label beside
its row (readable, selectable by screen readers); two columns, the branch merged
from on the left, into on the right (owner, 2026-12-16), each with a bead where
the branch holds the commit. A commit in both has a bead in each column joined
by a bar; each column's beads are joined by its line.

Colors as everywhere (CLAUDE.md §4.11): the source's commits in its color (local
or remote), the destination's in its own (current or local), shared ones in the
theme's text color, faint; the merge commit a diamond in both colors; the squash
commit striped in the source's color, its outline dashed while its message is
still to be written; a step decided later hollow and dashed; lost commits struck
through in the diff's "removed" red, their titles struck through too, and every
row says its columns in words (never color or place alone). Beads, lines and
bars are drawn (GTK's CSS cannot); the shapes say the same as the colors.

Pointing at a row emits "hovered" with the keys it stands for; `light_up` rings
the beads of those keys (the other picture's counterpart).
"""

from __future__ import annotations

import math

from gi.repository import Adw, GObject, Gtk, Pango

from gitcc import config
from gitcc.widgets import layout
from gitcc.widgets.branch_css import BranchKind, rgb
from gitcc.widgets.branch_style import BranchChip
from gitcc.widgets.merge_choice import FROM, TO, Bead, Look, Mark, Picture, bars, lines, new_on_top, where

# Wider since the "In practice" table lost its Push column (owner, 2026-12-22: the
# room to the drawing, not to the messages): the columns further apart, the beads
# and rows bigger.
ROW = 34  # px per bead row; the labels have the same height, so rows line up
LANE = 72  # px between the two columns when their names are not placed yet
LANE_GAP = 48  # px between the two columns' names (their beads are under them)
MARGIN = 16  # px left of the first column
RADIUS = 8
SHARED_ALPHA = 0.45
LINE_ALPHA = 0.7

Color = tuple[float, float, float, float]


def _rgba(hex_color: str, alpha: float = 1.0) -> Color:
    r, g, b = rgb(hex_color)
    return r / 255, g / 255, b / 255, alpha


class MergeDrawing(Gtk.Box):
    """A title, the two columns' names ("from", "to") with their chips, and the
    rows: drawing on the left, the commit titles on the right."""

    __gtype_name__ = "GitccMergeDrawing"

    __gsignals__ = {
        "hovered": (GObject.SignalFlags.RUN_FIRST, None, (object,)),  # tuple of keys, () when none
    }

    def __init__(self, source_kind: BranchKind, target_kind: BranchKind = BranchKind.CURRENT):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER, hexpand=True)
        self._kind = source_kind
        self._target_kind = target_kind  # the destination's color: current, or local (M32)
        self._picture: Picture | None = None
        self._lit: set[str] = set()
        self._dark_handler = 0
        # The widget naming each column (chip, or "<from> deleted"): its beads are
        # drawn under its middle (owner, 2026-12-16).
        self._lane_widgets: dict[int, Gtk.Widget] = {}
        self._lane_xs: dict[int, float] = {}
        # Empty rows on top, so that the same commits sit on the same line as in the
        # picture beside it ("Now" under a new commit of "After", owner 2026-12-16).
        self._offset = 0

        self._title = Gtk.Label(xalign=0, wrap=True, valign=Gtk.Align.END, css_classes=["heading"])
        self.append(self._title)
        self._lanes = Gtk.Box(spacing=LANE_GAP, valign=Gtk.Align.END)
        self.append(self._lanes)

        rows = Gtk.Box(spacing=layout.INNER)
        self._area = Gtk.DrawingArea(content_width=2 * MARGIN + LANE, valign=Gtk.Align.START,
                                     accessible_role=Gtk.AccessibleRole.IMG)
        self._area.set_draw_func(self._draw)
        rows.append(self._area)
        self._labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.START)
        self._space = Gtk.Box(height_request=0)  # the empty rows on top
        self._labels_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.START)
        self._labels_box.append(self._space)
        self._labels_box.append(self._labels)
        rows.append(self._labels_box)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        motion.connect("leave", lambda *_: self.emit("hovered", ()))
        rows.add_controller(motion)
        self.append(rows)

        self._note = Gtk.Label(xalign=0, wrap=True, visible=False, css_classes=["caption", "dim-label"])
        self.append(self._note)
        self.connect("realize", self._on_realize)
        self.connect("unrealize", self._on_unrealize)

    # -- public ---------------------------------------------------------------------

    def set_picture(self, picture: Picture | None) -> None:
        self._picture = picture
        self._lit = set()
        self._title.set_label(picture.title if picture else "")
        for box in (self._lanes, self._labels):
            while (child := box.get_first_child()) is not None:
                box.remove(child)
        beads = picture.beads if picture else ()
        if picture is not None:
            self._fill_lanes(picture)
            for bead in beads:
                self._labels.append(self._row_label(picture, bead))
        self._area.set_content_height((max(len(beads), 1) + self._offset) * ROW)
        # Wide enough for the columns under their names; _draw corrects it to the
        # exact places once GTK has placed the names.
        names = self._lanes.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
        self._area.set_content_width(max(2 * MARGIN + LANE, names + MARGIN // 2))
        self._area.update_property([Gtk.AccessibleProperty.LABEL],
                                   [f"{picture.title}: {len(beads)} rows, titles beside them" if picture else ""])
        self._note.set_label(picture.note if picture else "")
        self._note.set_visible(bool(picture and picture.note))
        self._area.queue_draw()

    def set_offset(self, rows: int) -> None:
        """Leave `rows` empty rows on top (merge_choice.new_on_top)."""
        if rows == self._offset:
            return
        self._offset = rows
        self._space.set_size_request(-1, rows * ROW)
        beads = self._picture.beads if self._picture else ()
        self._area.set_content_height((max(len(beads), 1) + rows) * ROW)
        self._area.queue_draw()

    @property
    def header(self) -> tuple[Gtk.Widget, Gtk.Widget]:
        """The title and the columns' names: put in a vertical Gtk.SizeGroup with the
        picture beside it, so that their rows start at the same height."""
        return self._title, self._lanes

    def light_up(self, keys) -> None:
        """Ring the beads standing for any of `keys` (the other picture is pointed at)."""
        lit = set(keys)
        if lit == self._lit or self._picture is None:
            return
        self._lit = lit
        for bead, label in zip(self._picture.beads, self._iter_labels()):
            on = bool(lit & set(bead.links)) or bead.key in lit
            (label.add_css_class if on else label.remove_css_class)("heading")
        self._area.queue_draw()

    # -- building -------------------------------------------------------------------

    def _fill_lanes(self, picture: Picture) -> None:
        """The names over the columns, each under its word ("from", "to"): the branch
        you are on (`picture.here`) has the current branch's chip, the others their
        own kind."""
        self._lane_widgets = {}
        source, target = picture.lanes
        for lane, word, name in ((FROM, "from", source), (TO, "to", target)):
            column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            column.append(Gtk.Label(label=word, xalign=0, css_classes=["caption", "dim-label"]))
            own = self._kind if lane == FROM else BranchKind.LOCAL
            widget = BranchChip(name, BranchKind.CURRENT if picture.here == lane else own)
            column.append(widget)
            self._lane_widgets[lane] = widget
            self._lanes.append(column)

    def _row_label(self, picture: Picture, bead: Bead) -> Gtk.Label:
        place = where(picture, bead)
        label = Gtk.Label(label=bead.title, xalign=0, ellipsize=Pango.EllipsizeMode.END,
                          tooltip_text=f"{bead.title}\n{place}" if place else bead.title,
                          height_request=ROW, valign=Gtk.Align.START)
        label.update_property([Gtk.AccessibleProperty.LABEL], [f"{bead.title} ({place})" if place else bead.title])
        if bead.look in (Look.SHARED, Look.EARLIER):
            label.add_css_class("dim-label")
        if bead.look in (Look.TIE, Look.PACK):
            label.add_css_class("caption-heading")
        if bead.lost:
            attrs = Pango.AttrList()
            attrs.insert(Pango.attr_strikethrough_new(True))
            label.set_attributes(attrs)
            label.add_css_class("error")
        return label

    def _iter_labels(self):
        child = self._labels.get_first_child()
        while child is not None:
            yield child
            child = child.get_next_sibling()

    # -- pointing -------------------------------------------------------------------

    def _on_motion(self, _controller, _x: float, y: float) -> None:
        beads = self._picture.beads if self._picture else ()
        row = int(y // ROW) - self._offset
        self.emit("hovered", beads[row].links if 0 <= row < len(beads) else ())

    # -- drawing --------------------------------------------------------------------

    def _on_realize(self, *_args) -> None:
        self._dark_handler = Adw.StyleManager.get_default().connect("notify::dark",
                                                                    lambda *_: self._area.queue_draw())

    def _on_unrealize(self, *_args) -> None:
        if self._dark_handler:
            Adw.StyleManager.get_default().disconnect(self._dark_handler)
            self._dark_handler = 0

    def _colors(self) -> dict[str, Color]:
        dark = Adw.StyleManager.get_default().get_dark()
        cfg = config.current()
        fg = self.get_color()
        return {
            "from": _rgba(cfg.color(self._kind.key, dark)),
            "to": _rgba(cfg.color(self._target_kind.key, dark)),
            "shared": (fg.red, fg.green, fg.blue, SHARED_ALPHA),
            "lost": _rgba(cfg.color("diff.removed", dark)),
            "ring": (fg.red, fg.green, fg.blue, 0.9),
        }

    def _lane_x(self, lane: int) -> float:
        """The middle of the column's name, in the drawing's coordinates (both start
        at the picture's left edge); without a placed name, the fixed spacing."""
        widget = self._lane_widgets.get(lane)
        if widget is not None and widget.get_mapped():
            ok, bounds = widget.compute_bounds(self._area)
            if ok:
                return bounds.get_x() + bounds.get_width() / 2
        return MARGIN + lane * LANE

    def _point(self, lane: int, row: float) -> tuple[float, float]:
        return self._lane_xs.get(lane, MARGIN + lane * LANE), (row + self._offset) * ROW + ROW / 2

    def _bead_color(self, bead: Bead, lane: int, colors: dict[str, Color]) -> Color:
        if bead.marks[lane] is Mark.LOST:
            return colors["lost"]
        if bead.look in (Look.THEIRS, Look.PACK):
            return colors["from"]
        if bead.look in (Look.YOURS, Look.TIE):
            return colors["to"]
        return colors["shared"]

    def _draw(self, _area, cr, _width: int, _height: int) -> None:
        picture = self._picture
        if picture is None:
            return
        colors = self._colors()
        self._lane_xs = {lane: self._lane_x(lane) for lane in (FROM, TO)}
        needed = math.ceil(max(self._lane_xs.values()) + RADIUS + 6)
        if needed > self._area.get_content_width():
            self._area.set_content_width(needed)  # a name wider than measured: once more, wider
        # A commit in both branches: a bar joins its two beads.
        cr.set_line_width(3)
        cr.set_source_rgba(*colors["shared"])
        for row in bars(picture):
            cr.move_to(*self._point(FROM, row))
            cr.line_to(*self._point(TO, row))
            cr.stroke()
        # Each column's line, in its branch's color; dashed toward lost commits.
        cr.set_line_width(2.5)
        for line in lines(picture):
            color = colors["from" if line.lane == FROM else "to"]
            cr.set_source_rgba(color[0], color[1], color[2], LINE_ALPHA)
            cr.set_dash([5, 4] if line.dashed else [])
            cr.move_to(*self._point(line.lane, line.top))
            cr.line_to(*self._point(line.lane, line.bottom))
            cr.stroke()
        cr.set_dash([])
        for row, bead in enumerate(picture.beads):
            for lane in (FROM, TO):
                if not bead.has(lane):
                    continue
                x, y = self._point(lane, row)
                if bead.tail:
                    cr.set_source_rgba(*colors["shared"])
                    cr.set_dash([2, 3])
                    cr.move_to(x, y)
                    cr.line_to(x, y + ROW / 2)
                    cr.stroke()
                    cr.set_dash([])
                self._draw_bead(cr, bead, lane, x, y, colors)
                if bead.key in self._lit or self._lit & set(bead.links):
                    cr.set_source_rgba(*colors["ring"])
                    cr.set_line_width(2)
                    cr.arc(x, y, RADIUS + 4, 0, 2 * math.pi)
                    cr.stroke()
                    cr.set_line_width(2.5)

    def _draw_bead(self, cr, bead: Bead, lane: int, x: float, y: float, colors: dict[str, Color]) -> None:
        color = self._bead_color(bead, lane, colors)
        if bead.look is Look.EARLIER:  # three small dots: commits not drawn
            cr.set_source_rgba(*color)
            for dy in (-6, 0, 6):
                cr.arc(x, y + dy, 2, 0, 2 * math.pi)
                cr.fill()
            return
        if bead.look is Look.TIE:  # a diamond, the source's color left, the destination's right
            r = RADIUS + 2
            for half, side in ((colors["from"], -1), (colors["to"], 1)):
                cr.move_to(x, y - r)
                cr.line_to(x + side * r, y)
                cr.line_to(x, y + r)
                cr.close_path()
                cr.set_source_rgba(*half)
                cr.fill()
            return
        cr.arc(x, y, RADIUS, 0, 2 * math.pi)
        if bead.look is Look.PACK:  # stripes of the commits it packs; outline dashed while a draft
            cr.save()
            cr.clip_preserve()
            cr.set_source_rgba(color[0], color[1], color[2], 0.3)
            cr.fill()
            cr.set_source_rgba(*color)
            cr.set_line_width(2)
            for dx in (-RADIUS, -RADIUS / 3, RADIUS / 3, RADIUS):
                cr.move_to(x + dx - RADIUS, y + RADIUS)
                cr.line_to(x + dx + RADIUS, y - RADIUS)
            cr.stroke()
            cr.restore()
            cr.new_path()
            cr.arc(x, y, RADIUS + 1, 0, 2 * math.pi)
            cr.set_source_rgba(*color)
            cr.set_dash([3, 2] if bead.draft else [])
            cr.set_line_width(1.5)
            cr.stroke()
            cr.set_dash([])
            cr.set_line_width(2.5)
            return
        cr.set_source_rgba(*color)
        cr.fill()
        if bead.marks[lane] is Mark.LOST:  # struck through, in the text color (the bead is red already)
            cr.set_source_rgba(*colors["ring"])
            cr.set_line_width(2)
            cr.move_to(x - RADIUS - 3, y + RADIUS + 3)
            cr.line_to(x + RADIUS + 3, y - RADIUS - 3)
            cr.stroke()
            cr.set_line_width(2.5)


FADE_MS = 200  # "After" cross-fades when it changes (none without animations)


class MergePictures(Gtk.Box):
    """"Now → After": the two pictures side by side, the same commits on the same
    line (titles and the columns' names as high as each other's, "Now" moved down
    by the new commits on top of "After"), pointing at a commit in one lights it up
    in the other (owner, 2026-12-16). The "Merge…" window and a pipeline's merge
    block (M37 S3b) show the same pair."""

    __gtype_name__ = "GitccMergePictures"

    def __init__(self, source_kind: BranchKind, target_kind: BranchKind = BranchKind.CURRENT,
                 placeholder: str = "Choose what should happen to see the result."):
        super().__init__(spacing=layout.GAP, hexpand=True)
        self._now = MergeDrawing(source_kind, target_kind)
        self._after_a, self._after_b = MergeDrawing(source_kind, target_kind), MergeDrawing(source_kind, target_kind)
        self._now_picture: Picture | None = None
        self._shown = "a"
        self._after = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE,
                                transition_duration=FADE_MS, hexpand=True, vhomogeneous=False,
                                interpolate_size=True)
        self._after.add_named(self._after_a, "a")
        self._after.add_named(self._after_b, "b")
        self._after.add_named(Gtk.Label(label=placeholder, wrap=True, css_classes=["dim-label"],
                                        valign=Gtk.Align.START, xalign=0), "none")
        # The titles and the columns' names as high as each other's, so that the rows
        # start at the same height and the same commits sit on the same line.
        self._header_groups = (Gtk.SizeGroup(mode=Gtk.SizeGroupMode.VERTICAL),
                               Gtk.SizeGroup(mode=Gtk.SizeGroupMode.VERTICAL))
        for drawing in (self._now, self._after_a, self._after_b):
            for group, widget in zip(self._header_groups, drawing.header):
                group.add_widget(widget)
            drawing.connect("hovered", lambda _d, keys: self._light(keys))
        self.append(self._now)
        self.append(Gtk.Label(label="→", valign=Gtk.Align.START, margin_top=layout.GAP,
                              css_classes=["title-2", "dim-label"]))
        self.append(self._after)

    def show_now(self, picture: Picture | None) -> None:
        self._now_picture = picture
        self._now.set_picture(picture)

    def show_after(self, picture: Picture | None) -> None:
        """The result; None: the placeholder. The hidden one gets the new picture,
        then fades in."""
        if picture is None:
            self._after.set_visible_child_name("none")
            self._now.set_offset(0)
            return
        self._shown = "b" if self._shown == "a" else "a"
        (self._after_a if self._shown == "a" else self._after_b).set_picture(picture)
        self._after.set_visible_child_name(self._shown)
        # "Now" moves down by the new commits on top of "After": the same commits on
        # the same line (owner, 2026-12-16).
        self._now.set_offset(new_on_top(self._now_picture, picture))

    def _light(self, keys) -> None:
        for drawing in (self._now, self._after_a, self._after_b):
            drawing.light_up(keys)
