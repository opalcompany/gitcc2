"""The strip under the header bar (milestone 22, mockup M1): 3 px in the current
branch's color, "you work on this branch", visible from across the room; 6 px in
the group's color in group mode (branch_style.set_strip_group).
Owner, 2026-12-09, it also says when to wait (widgets/action_gate.py):

- while an action runs, a band of light moves along it (still dashes when the
  system's animations are off);
- when it ends well, a fill sweeps from the left; after a push in the remote's
  color, the work leaving for the remote;
- when it fails, it flashes in the warning color (the error says the rest).

The color under the drawing stays the CSS background (`.gitcc-strip`), so group
mode and Reload configuration keep working as before; the drawing is on top.
"""

from __future__ import annotations

import cairo
from gi.repository import Adw, Gtk

from gitcc import config
from gitcc.widgets.action_gate import band
from gitcc.widgets.branch_css import rgb

BAND_MS = 1400  # one pass of the band
ARRIVE_MS = 700
FAIL_MS = 900
WARNING = "#e5a50a"  # libadwaita 1.5's warning background, the same in both modes
DASH = 12  # px: the still pattern when animations are off


def _animations_on() -> bool:
    settings = Gtk.Settings.get_default()
    return settings is None or bool(settings.get_property("gtk-enable-animations"))


class BusyStrip(Gtk.Box):
    __gtype_name__ = "GitccBusyStrip"

    def __init__(self) -> None:
        super().__init__(css_classes=["gitcc-strip"])
        self._area = Gtk.DrawingArea(hexpand=True, vexpand=True, can_target=False)
        self._area.set_draw_func(self._draw)
        self.append(self._area)
        self._mode = ""  # "", "busy", "still", "arrive", "remote", "fail"
        self._t = 0.0
        self._animation: Adw.TimedAnimation | None = None

    # -- what the window asks ------------------------------------------------------

    def start_band(self) -> None:
        """Something runs: the moving band (still dashes without animations)."""
        if not _animations_on():
            self._set("still")
            return
        self._animate("busy", BAND_MS, repeat=True)

    def stop_band(self) -> None:
        if self._mode in ("busy", "still"):
            self._set("")

    def arrive(self, toward_remote: bool = False) -> None:
        """It ended well: a sweep from the left (in the remote's color after a push)."""
        if _animations_on():
            self._animate("remote" if toward_remote else "arrive", ARRIVE_MS)
        else:
            self._set("")

    def fail(self) -> None:
        """It failed: a flash in the warning color, fading."""
        if _animations_on():
            self._animate("fail", FAIL_MS)
        else:
            self._set("")

    # -- drawing -------------------------------------------------------------------

    def _set(self, mode: str) -> None:
        if self._animation is not None:
            self._animation.pause()
            self._animation = None
        self._mode, self._t = mode, 0.0
        self._area.queue_draw()

    def _animate(self, mode: str, duration: int, repeat: bool = False) -> None:
        self._set(mode)
        target = Adw.CallbackAnimationTarget.new(self._on_value)
        animation = Adw.TimedAnimation.new(self._area, 0.0, 1.0, duration, target)
        if repeat:
            animation.set_repeat_count(0)  # until stop_band
            animation.set_easing(Adw.Easing.LINEAR)
        else:
            animation.connect("done", lambda a: a is self._animation and self._set(""))
        self._animation = animation
        animation.play()

    def _on_value(self, value: float) -> None:
        self._t = value
        self._area.queue_draw()

    def _draw(self, _area, cr, width: int, height: int) -> None:
        mode, t = self._mode, self._t
        if not mode or width <= 0:
            return
        if mode == "busy":
            left, right = band(t, width)
            gradient = cairo.LinearGradient(left, 0, right, 0)
            gradient.add_color_stop_rgba(0, 1, 1, 1, 0)
            gradient.add_color_stop_rgba(0.5, 1, 1, 1, 0.75)
            gradient.add_color_stop_rgba(1, 1, 1, 1, 0)
            cr.rectangle(left, 0, right - left, height)
            cr.set_source(gradient)
            cr.fill()
        elif mode == "still":
            cr.set_source_rgba(1, 1, 1, 0.6)
            for x in range(0, width, 2 * DASH):
                cr.rectangle(x, 0, DASH, height)
            cr.fill()
        elif mode in ("arrive", "remote"):
            # First 60% the fill sweeps in, then it fades.
            reach = width * min(1.0, t / 0.6)
            fade = 1.0 if t < 0.6 else 1 - (t - 0.6) / 0.4
            if mode == "remote":
                dark = Adw.StyleManager.get_default().get_dark()
                r, g, b = (c / 255 for c in rgb(config.current().color("remote", dark)))
            else:
                r, g, b = 1.0, 1.0, 1.0
            gradient = cairo.LinearGradient(0, 0, max(1.0, reach), 0)
            gradient.add_color_stop_rgba(0, r, g, b, 0.2 * fade)
            gradient.add_color_stop_rgba(1, r, g, b, (1.0 if mode == "remote" else 0.7) * fade)
            cr.rectangle(0, 0, reach, height)
            cr.set_source(gradient)
            cr.fill()
        elif mode == "fail":
            r, g, b = (c / 255 for c in rgb(WARNING))
            cr.set_source_rgba(r, g, b, 1 - t)
            cr.rectangle(0, 0, width, height)
            cr.fill()
