"""The "− 100% +" of a panel (owner, 2026-12-19; levels and CSS in zoom.py): on the
Workspace panels (Changes, Will be committed) and the Push panels (Outgoing
commits, Files), single and group. Each panel its own level, from 100 % at every
start (not remembered: owner). The keys work while the focus is in the panel.
"""

from __future__ import annotations

from gi.repository import Gtk

from gitcc import system
from gitcc.widgets import layout, zoom


def titled(title: Gtk.Label, target: Gtk.Widget, name: str) -> Gtk.Box:
    """A panel's title row: the title, then the panel's zoom control at the right
    (Push pages: Outgoing commits, Files)."""
    row = Gtk.Box(spacing=layout.INNER, margin_end=layout.INNER)
    title.set_hexpand(True)
    row.append(title)
    row.append(ZoomControl(target, name))
    return row


class ZoomControl(Gtk.Box):
    """Zooms `target` (the panel's contents, which get the level's CSS class).
    `name` names the panel for screen readers ("Changes")."""

    __gtype_name__ = "GitccZoomControl"

    def __init__(self, target: Gtk.Widget, name: str):
        super().__init__(valign=Gtk.Align.CENTER, css_classes=["linked"])
        self._target = target
        self.level = zoom.DEFAULT
        key = system.primary_key_label()
        self._minus = self._button("zoom-out-symbolic", f"Smaller ({key}+−)", f"Smaller: {name}", -1)
        self._reset = Gtk.Button(label=zoom.label(zoom.DEFAULT), css_classes=["flat", "caption", "numeric"],
                                 tooltip_text=f"Back to {zoom.label(zoom.DEFAULT)} ({key}+0)")
        self._reset.connect("clicked", lambda *_: self.change(0))
        self._plus = self._button("zoom-in-symbolic", f"Larger ({key}++)", f"Larger: {name}", 1)
        for button in (self._minus, self._reset, self._plus):
            self.append(button)
        self._name = name
        # Capture phase: the tree's own +/- (expand, collapse) must not take Ctrl+±.
        keys = Gtk.ShortcutController(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        for direction, trigger in zoom.KEYS.items():
            keys.add_shortcut(Gtk.Shortcut(
                trigger=Gtk.ShortcutTrigger.parse_string(trigger),
                action=Gtk.CallbackAction.new(lambda *_, d=direction: self.change(d) or True)))
        target.add_controller(keys)
        self._render()

    def _button(self, icon: str, tooltip: str, name: str, direction: int) -> Gtk.Button:
        button = Gtk.Button(icon_name=icon, tooltip_text=tooltip, css_classes=["flat"])
        button.update_property([Gtk.AccessibleProperty.LABEL], [name])
        button.connect("clicked", lambda *_: self.change(direction))
        return button

    def change(self, direction: int) -> None:
        """One level up (> 0), down (< 0), or back to 100 % (0)."""
        level = zoom.step(self.level, direction)
        if level == self.level:
            return
        if self.level != zoom.DEFAULT:
            self._target.remove_css_class(zoom.css_class(self.level))
        if level != zoom.DEFAULT:
            self._target.add_css_class(zoom.css_class(level))
        self.level = level
        self._render()

    def _render(self) -> None:
        self._reset.set_label(zoom.label(self.level))
        self._reset.update_property([Gtk.AccessibleProperty.LABEL],
                                    [f"{self._name} at {zoom.label(self.level)}; back to {zoom.label(zoom.DEFAULT)}"])
        self._minus.set_sensitive(self.level != zoom.LEVELS[0])
        self._plus.set_sensitive(self.level != zoom.LEVELS[-1])
