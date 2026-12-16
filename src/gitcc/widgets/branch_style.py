"""Branch colors on screen: CSS provider, chips and sentences. See CLAUDE.md §4.11.

- `install()` once at startup adds one Gtk.CssProvider with the branch classes,
  generated from the configuration (branch_css.py) for the current light/dark mode;
  `refresh()` regenerates it (dark mode changed, "Reload configuration"). libadwaita
  1.5 has no per-mode tokens for custom colors, so gitcc swaps the values itself.
- `BranchChip`: icon + name on a tinted, rounded background.
- `Sentence`: one line of text with chips in it ("Committing to [chip]").
- `chip_factory()` / `plain_factory()`: show the selected branch of a Gtk.DropDown as a
  chip, and plain names in its popup list.

Colors appear on chips, panel headers, thin frame borders (`.gitcc-frame`,
branch_css.FRAME_CSS) and, since milestone 22, as a soft tint behind what stands for
a branch, a remote or a group (`set_tint()`), plus the strip under the header bar.
Branch colors never go on single rows; the file rows of the Commit and Files trees
have the colors of their kind instead (owner, 2026-12-08; branch_css._file_rules).
"""

from __future__ import annotations

import weakref
from collections.abc import Callable
from dataclasses import dataclass

from gi.repository import Adw, Gdk, Gtk, Pango

from gitcc import config
from gitcc.git.group_branches import SWITCH_HERE, SwitchLine, SwitchNote, note_text
from gitcc.widgets import layout
from gitcc.widgets.branch_css import (
    PAGE,
    PAGE_KINDS,
    STRIP_GROUP,
    SWITCH_TAGS,
    TINTED,
    BranchKind,
    branch_css,
    group_css_class,
    page_css_class,
    strip_css_class,
    tint_css_class,
)

_provider: Gtk.CssProvider | None = None

# The context band below the header bar (CLAUDE.md §4.1): identity and branch bar
# in one row. Its background is the visible page's (owner, 2026-12-15: "less
# confusion"; was a shade of its own): no background of its own, plus the page's
# tint classes while a tinted page shows (follow_page_tint). A thin line keeps it
# apart from the header bar.
CONTEXT_BAND = "gitcc-context-band"
BARS_CSS = f"""
.{CONTEXT_BAND} {{
  box-shadow: inset 0 1px @headerbar_shade_color;
}}
"""


def install() -> None:
    """Add the branch color CSS to the display (once; needs the display)."""
    global _provider
    if _provider is not None:
        return
    _provider = Gtk.CssProvider()
    Gtk.StyleContext.add_provider_for_display(
        Gdk.Display.get_default(), _provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    Adw.StyleManager.get_default().connect("notify::dark", lambda *_: refresh())
    refresh()


def refresh() -> None:
    """Regenerate the CSS from the current configuration and light/dark mode, then
    call what registered with `on_refresh`."""
    if _provider is not None:
        dark = Adw.StyleManager.get_default().get_dark()
        _provider.load_from_string(branch_css(config.current(), dark) + BARS_CSS)
        alive = []
        for ref in _listeners:
            method = ref()
            if method is not None:
                method()
                alive.append(ref)
        _listeners[:] = alive


_listeners: list[weakref.WeakMethod] = []


def on_refresh(method: Callable[[], None]) -> None:
    """Call the bound `method` after every `refresh` (colors that are not CSS, e.g.
    the diff pane's text tags), as long as its object lives."""
    _listeners.append(weakref.WeakMethod(method))


class BranchChip(Gtk.Box):
    __gtype_name__ = "GitccBranchChip"

    def __init__(self, name: str = "", kind: BranchKind = BranchKind.CURRENT):
        super().__init__(spacing=4, valign=Gtk.Align.CENTER)
        self.add_css_class("branch-chip")
        self._icon = Gtk.Image()
        self._label = Gtk.Label(ellipsize=Pango.EllipsizeMode.MIDDLE, max_width_chars=40)
        self.append(self._icon)
        self.append(self._label)
        self._kind: BranchKind | None = None
        self.set_branch(name, kind)

    def set_branch(self, name: str, kind: BranchKind) -> None:
        if kind is not self._kind:
            if self._kind is not None:
                self.remove_css_class(self._kind.css_class)
            self.add_css_class(kind.css_class)
            self._icon.set_from_icon_name(kind.icon)
            self._kind = kind
        self._label.set_label(name)
        self.set_tooltip_text(f"{name} ({kind.description})")


def panel(child: Gtk.Widget, start: int = layout.INNER, end: int = layout.INNER) -> Gtk.Frame:
    """A page panel (tree, diff, list) in a frame with the theme's neutral border, so
    the parts of a page read apart (milestone 21). `start` / `end`: horizontal
    margins (smaller next to a pane divider, which adds its own)."""
    return Gtk.Frame(child=child, margin_start=start, margin_end=end,
                     margin_top=layout.INNER, margin_bottom=layout.INNER)


_TINT_ATTR = "_gitcc_tint_classes"


def set_tint(widget: Gtk.Widget, kind: BranchKind | None = None, group_color: str | None = None) -> None:
    """Tint `widget` in a branch kind's color or a group palette color (milestone 22,
    `colors.tint`); both None removes the tint. The text keeps the theme's color."""
    for css_class in getattr(widget, _TINT_ATTR, ()):
        widget.remove_css_class(css_class)
    classes: tuple[str, ...] = ()
    if kind is not None:
        classes = (TINTED, tint_css_class(kind))
    elif group_color is not None:
        classes = (TINTED, group_css_class(group_color))
    for css_class in classes:
        widget.add_css_class(css_class)
    setattr(widget, _TINT_ATTR, classes)


STATEMENT = "gitcc-statement"


def set_group_tint(widget: Gtk.Widget, group_color: str | None) -> None:
    """The panel with the sentence that says what a page does is tinted in the color
    of the open repository's group, the same as its sidebar section (owner,
    2026-12-01): only that outer panel; no group, no tint."""
    set_tint(widget, group_color=group_color)


def set_page_tint(page: Gtk.Widget, kind: BranchKind) -> None:
    """A page tinted by direction (owner, 2026-12-08): Commit in the current branch's
    color (your local work), Push in the remote's (toward the remote); the panels
    stay neutral inside (branch_css._page_rules)."""
    page.add_css_class(PAGE)
    page.add_css_class(page_css_class(kind))


def follow_page_tint(widget: Gtk.Widget, kind: BranchKind | None) -> None:
    """The context band in the visible page's background (owner, 2026-12-15): the
    page's tint classes while Workspace (current branch) or Push (remote) shows,
    none on Branches and Init. The page's rules then paint the band's chips opaque,
    as inside the page (never a tint on a tint, branch_css._page_rules)."""
    for other in PAGE_KINDS:
        widget.remove_css_class(page_css_class(other))
    if kind is None:
        widget.remove_css_class(PAGE)
    else:
        widget.add_css_class(PAGE)
        widget.add_css_class(page_css_class(kind))


_STRIP_ATTR = "_gitcc_strip_classes"


def set_strip_group(strip_box: Gtk.Widget, palette_name: str | None, text: str | None = None) -> None:
    """Group mode (owner, 2026-12-09: an action there touches every project, so the
    mode must not be missed): the strip twice as tall, in the group's color, `text`
    in its tooltip; None puts back the current branch's strip."""
    for css_class in getattr(strip_box, _STRIP_ATTR, ()):
        strip_box.remove_css_class(css_class)
    classes = (STRIP_GROUP, strip_css_class(palette_name)) if palette_name is not None else ()
    for css_class in classes:
        strip_box.add_css_class(css_class)
    setattr(strip_box, _STRIP_ATTR, classes)
    strip_box.set_tooltip_text(text if palette_name is not None else None)


def accessible_label(widget: Gtk.Widget, text: str) -> None:
    """Name an icon-only control for screen readers (finding F19): a tooltip alone
    is not announced reliably."""
    widget.update_property([Gtk.AccessibleProperty.LABEL], [text])


@dataclass(frozen=True)
class Chip:
    """A branch inside a Sentence."""
    name: str
    kind: BranchKind


@dataclass(frozen=True)
class Dim:
    """Secondary text inside a Sentence (ellipsized in the middle, full text in the tooltip)."""
    text: str


Part = str | Chip | Dim


class Sentence(Gtk.Box):
    """A line of text and branch chips. Setting the same parts again changes nothing,
    so pages can set it after every refresh without flicker."""

    __gtype_name__ = "GitccSentence"

    def __init__(self, **kwargs):
        super().__init__(spacing=6, **kwargs)
        self._parts: list[Part] | None = None

    def set_parts(self, parts: list[Part], heading: bool = True) -> None:
        if parts == self._parts:
            return
        self._parts = list(parts)
        while (child := self.get_first_child()) is not None:
            self.remove(child)
        for part in parts:
            if isinstance(part, Chip):
                self.append(BranchChip(part.name, part.kind))
            elif isinstance(part, Dim):
                label = Gtk.Label(label=part.text, ellipsize=Pango.EllipsizeMode.MIDDLE,
                                  tooltip_text=part.text, xalign=0, hexpand=True)
                label.add_css_class("dim-label")
                self.append(label)
            elif part.strip():
                label = Gtk.Label(label=part.strip())
                if heading:
                    label.add_css_class("heading")
                self.append(label)


def chip_factory(kind: BranchKind, is_branch: Callable[[str], bool]) -> Gtk.ListItemFactory:
    """For Gtk.DropDown.factory (the selected item on the button): a chip, or plain
    text for placeholder rows such as "(none selected)" (`is_branch` False)."""
    factory = Gtk.SignalListItemFactory()

    def setup(_factory, item: Gtk.ListItem) -> None:
        box = Gtk.Box()
        box.append(BranchChip("", kind))
        box.append(Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END))
        item.set_child(box)

    def bind(_factory, item: Gtk.ListItem) -> None:
        text = item.get_item().get_string()
        chip = item.get_child().get_first_child()
        label = chip.get_next_sibling()
        branch = is_branch(text)
        chip.set_branch(text, kind)
        chip.set_visible(branch)
        label.set_label(text)
        label.set_visible(not branch)

    factory.connect("setup", setup)
    factory.connect("bind", bind)
    return factory


# The popup list of a branch dropdown is as wide as these labels need (owner,
# 2026-12-03: the names did not fit): at least POPUP_MIN_CHARS, growing with long
# names up to POPUP_MAX_CHARS; longer ones end in "…" with the full name as tooltip.
POPUP_MIN_CHARS = 48
POPUP_MAX_CHARS = 100


def _bind_plain(_factory, item: Gtk.ListItem) -> None:
    text = item.get_item().get_string()
    label = item.get_child()
    label.set_label(text)
    label.set_tooltip_text(text if len(text) > POPUP_MAX_CHARS else None)


def plain_factory() -> Gtk.ListItemFactory:
    """For Gtk.DropDown.list_factory: plain names in the popup list, wide enough to
    read them."""
    factory = Gtk.SignalListItemFactory()
    factory.connect("setup", lambda _f, item: item.set_child(
        Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END,
                  width_chars=POPUP_MIN_CHARS, max_width_chars=POPUP_MAX_CHARS)))
    factory.connect("bind", _bind_plain)
    return factory


SWITCH_TAG_CHARS = 14  # tags of one width, so the project names start in one column


def switch_line(line: SwitchLine) -> Gtk.Widget:
    """One line under a group branch: a colored tag with its icon and words ("from
    origin", "new branch", "already local"), then the projects."""
    classes, icon = SWITCH_TAGS[line.how]
    tag = Gtk.Box(spacing=4, valign=Gtk.Align.START, css_classes=[*classes, "caption"])
    tag.append(Gtk.Image(icon_name=icon))
    tag.append(Gtk.Label(label=line.words, xalign=0, width_chars=SWITCH_TAG_CHARS,
                         ellipsize=Pango.EllipsizeMode.END))
    projects = Gtk.Label(label=", ".join(line.projects), xalign=0, hexpand=True, wrap=True,
                         wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=POPUP_MAX_CHARS)
    if line.how == SWITCH_HERE:
        projects.add_css_class("dim-label")  # nothing changes there
    row = Gtk.Box(spacing=8)
    row.append(tag)
    row.append(projects)
    return row


def noted_factory(notes: dict[str, SwitchNote]) -> Gtk.ListItemFactory:
    """For Gtk.DropDown.list_factory: plain names, and under a name its note from
    `notes` (read at each bind: the caller updates the dict in place): what
    switching a linked group to a branch some projects lack does, one line per
    state with its projects (owner, 2026-12-08 and 2026-12-09)."""
    factory = Gtk.SignalListItemFactory()

    def setup(_factory, item: Gtk.ListItem) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.append(Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END,
                             width_chars=POPUP_MIN_CHARS, max_width_chars=POPUP_MAX_CHARS))
        box.append(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3,
                           margin_start=layout.INNER, margin_bottom=2))
        item.set_child(box)

    def bind(_factory, item: Gtk.ListItem) -> None:
        text = item.get_item().get_string()
        name = item.get_child().get_first_child()
        lines = name.get_next_sibling()
        note = notes.get(text, ())
        name.set_label(text)
        name.set_tooltip_text(text if len(text) > POPUP_MAX_CHARS else None)
        while (child := lines.get_first_child()) is not None:
            lines.remove(child)
        for line in note:
            lines.append(switch_line(line))
        lines.set_visible(bool(note))
        item.get_child().update_property([Gtk.AccessibleProperty.LABEL],
                                         [f"{text}: {note_text(note)}" if note else text])

    factory.connect("setup", setup)
    factory.connect("bind", bind)
    return factory


def branch_dropdown(kind: BranchKind | None = None,
                    is_branch: Callable[[str], bool] | None = None) -> tuple[Gtk.DropDown, Gtk.StringList]:
    """A searchable dropdown of branch names (branch bar, Branches page). With `kind`,
    the selected branch is shown as a chip of that kind (`is_branch(label)` False: a
    placeholder row, shown as plain text); the popup lists plain names, wide enough to
    read them (POPUP_MIN_CHARS)."""
    model = Gtk.StringList()
    dropdown = Gtk.DropDown(model=model, enable_search=True)
    dropdown.set_expression(Gtk.PropertyExpression.new(Gtk.StringObject, None, "string"))
    if kind is not None:
        dropdown.set_factory(chip_factory(kind, is_branch or (lambda _label: True)))
    dropdown.set_list_factory(plain_factory())
    return dropdown, model
