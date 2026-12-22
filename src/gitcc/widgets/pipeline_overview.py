"""The overview at the bottom of the Pipelines page (M37; owner, 2026-12-22: the
table was "not pretty and not very clear"; the comic strip chosen; then "cards
all of one size, on a different background, black I'd suggest"): one card per
step, left to right, on a dark board (`colors.pipelines.board`), scrolling
sideways. Every card has the size of the biggest (a Gtk.SizeGroup). A card: its
number and short name, who gives (a chip), a big arrow with what moves, who
receives (a chip) and its state, then "at this point" in words with the
branches as chips. Under the board, how everything ends. Words from
pipeline_story (pure); this widget only lays them out.

A card is opaque, tinted in the color of the place that receives (§4.11:
current teal, other local blue, remote purple; branch_css._board_rules). Done
cards have ✓, the next one an accent outline, later ones are faded. A click on a
card's title scrolls to its block ("column-clicked"); pointing at a block
outlines its card (`light`).
"""

from __future__ import annotations

from collections.abc import Sequence

from gi.repository import GObject, Gtk

from gitcc.widgets import layout
from gitcc.widgets.branch_css import BOARD, BOARD_CARD, BOARD_LIT, BOARD_NEXT, BOARD_WORD
from gitcc.widgets.branch_style import BranchChip, accessible_label, set_tint
from gitcc.widgets.pipeline_block import DONE, LATER, NEXT, WAITING, sentence
from gitcc.widgets.pipeline_story import Card, Story
from gitcc.widgets.pipeline_text import plain

CARD_WIDTH = 250  # px: room for a chip and a few lines of words


class PipelineOverview(Gtk.Box):
    __gtype_name__ = "GitccPipelineOverview"
    __gsignals__ = {
        "column-clicked": (GObject.SignalFlags.RUN_FIRST, None, (int,)),
    }

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER,
                         margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN)
        self.append(Gtk.Label(label="Overview", xalign=0, css_classes=["heading"]))
        self._scroller = Gtk.ScrolledWindow(vscrollbar_policy=Gtk.PolicyType.NEVER,
                                            hscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                                            propagate_natural_height=True, css_classes=[BOARD])
        self.append(self._scroller)
        self._end = Gtk.Box(margin_bottom=layout.INNER)
        self.append(self._end)
        self._cards: list[Gtk.Widget] = []
        self._lit: int | None = None
        self._key: tuple | None = None

    def show(self, told: Story | None, statuses: Sequence[str]) -> None:
        """Rebuilt only when what it shows changed (a refresh must not move it)."""
        key = (told, tuple(statuses))
        if key == self._key:
            return
        self._key = key
        self._lit = None
        self._cards = []
        strip = Gtk.Box(spacing=layout.GAP, margin_start=layout.GAP, margin_end=layout.GAP,
                        margin_top=layout.GAP, margin_bottom=layout.GAP)
        same = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.BOTH)  # every card the size of the biggest
        cards = told.cards if told is not None else ()
        for j, (card, status) in enumerate(zip(cards, statuses)):
            if j:
                strip.append(Gtk.Label(label="▶", valign=Gtk.Align.CENTER, css_classes=[BOARD_WORD, "title-3"]))
            widget = self._card(card, status, j)
            same.add_widget(widget)
            strip.append(widget)
            self._cards.append(widget)
        self._scroller.set_child(strip)
        while (child := self._end.get_first_child()) is not None:
            self._end.remove(child)
        if told is not None and told.end:
            self._end.append(sentence(told.end, hexpand=True))
        self.set_visible(bool(cards))

    def light(self, index: int | None) -> None:
        """Pointing at a block: its card outlined (None: none)."""
        if index == self._lit:
            return
        for j in (self._lit, index):
            if j is not None and 0 <= j < len(self._cards):
                (self._cards[j].add_css_class if j == index else self._cards[j].remove_css_class)(BOARD_LIT)
        self._lit = index

    def _card(self, card: Card, status: str, index: int) -> Gtk.Widget:
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER, margin_start=layout.GAP,
                        margin_end=layout.GAP, margin_top=layout.INNER, margin_bottom=layout.GAP,
                        valign=Gtk.Align.START)
        box = Gtk.Box(width_request=CARD_WIDTH, css_classes=[BOARD_CARD])
        box.append(inner)
        receiver = card.get or card.give
        if receiver is not None:
            set_tint(box, receiver.kind)
        if status in (NEXT, WAITING):
            box.add_css_class(BOARD_NEXT)
        elif status == LATER:
            box.add_css_class("dim-label")  # future steps faded

        mark = "✓ " if status == DONE else "⚠ " if status == WAITING else "▶ " if status == NEXT else ""
        title = Gtk.Button(label=f"{mark}{card.number} {card.title}", css_classes=["flat", "heading"],
                           halign=Gtk.Align.START, tooltip_text=f"Step {card.number}: scroll to it")
        title.connect("clicked", lambda _b: self.emit("column-clicked", index))
        inner.append(title)

        if card.give is not None:
            inner.append(_chip(card.give))
        if card.get is None and card.arrow:  # a deletion: no receiver
            inner.append(Gtk.Label(label=card.arrow, xalign=0, css_classes=["caption-heading"]))
        elif card.give is not None and card.get is not None:
            arrow = Gtk.Box(spacing=layout.INNER, margin_start=layout.GAP)
            arrow.append(Gtk.Label(label="↓", css_classes=["title-2"]))
            arrow.append(Gtk.Label(label=card.arrow, xalign=0, wrap=True, css_classes=["caption", "dim-label"]))
            inner.append(arrow)
        if card.get is not None:
            got = Gtk.Box(spacing=layout.INNER)
            got.append(_chip(card.get))
            if card.get_note:
                got.append(Gtk.Label(label=card.get_note, xalign=0, wrap=True, css_classes=["caption-heading"]))
            inner.append(got)
        inner.append(Gtk.Separator())
        inner.append(sentence(card.now, caption=True, max_natural=CARD_WIDTH - 2 * layout.GAP))
        accessible_label(box, f"Step {card.number}, {card.title}: {plain(card.now)}")
        return box


def _chip(ref) -> Gtk.Widget:
    chip = BranchChip(ref.name, ref.kind)
    chip.set_halign(Gtk.Align.START)
    return chip
