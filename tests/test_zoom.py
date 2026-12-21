"""Panel zoom and the half and half start of Workspace and Push (owner, 2026-12-19)."""

from __future__ import annotations

from conftest import SRC

from gitcc.config import Config
from gitcc.widgets import zoom
from gitcc.widgets.branch_css import branch_css
from gitcc.widgets.layout import half_position


def test_zoom_steps_stop_at_the_ends_and_reset():
    """"−" and "+" walk the levels one at a time and stop at 70 % and 130 % (never
    an error or a jump to the other end); the middle button goes back to 100 %; an
    unknown level falls back to 100 % instead of breaking the panel."""
    assert zoom.DEFAULT in zoom.LEVELS and list(zoom.LEVELS) == sorted(zoom.LEVELS)
    assert zoom.step(100, -1) == 90 and zoom.step(100, 1) == 115
    assert zoom.step(zoom.LEVELS[0], -1) == zoom.LEVELS[0]
    assert zoom.step(zoom.LEVELS[-1], 1) == zoom.LEVELS[-1]
    assert zoom.step(70, 0) == 100 and zoom.step(55, 1) == 100
    assert zoom.label(80) == "80%"


def test_zoom_css_scales_rows_and_leaves_100_untouched():
    """Every level but 100 % has rules for text, icons, check boxes, expanders and
    the rows' minimum height (a smaller font alone would leave the 36 px rows: no
    more folders on screen, the owner's point); 100 % adds no rule, so an unzoomed
    panel looks exactly as before. The rules are in the app's one CSS provider."""
    css = "".join(zoom.zoom_rules())
    for level in zoom.LEVELS:
        cls = zoom.css_class(level)
        if level == zoom.DEFAULT:
            assert cls not in css
            continue
        assert f".{cls} {{ font-size: {level}%;" in css
        assert f".{cls} check" in css and f".{cls} expander" in css
        assert f".{cls} .navigation-sidebar > row {{ min-height: {round(36 * level / 100)}px; }}" in css
    assert ".gitcc-zoom-70 { font-size: 70%; -gtk-icon-size: 11px; }" in css
    assert css in branch_css(Config(), dark=False)


def test_zoom_controls_on_the_four_panels_and_keys_listed():
    """The owner asked for "−/+" on Workspace (Changes, Will be committed) and Push
    (Outgoing commits, Files), single and group, each its own; the keys are in the
    shortcuts window, and Ctrl+± is caught before the tree's own +/- (expand,
    collapse) could take it."""
    from gitcc import shortcuts
    pages = {name: (SRC / "widgets" / name).read_text(encoding="utf-8")
             for name in ("workspace_page.py", "push_page.py", "group_push_page.py")}
    assert 'ZoomControl(self._tree, "Changes")' in pages["workspace_page.py"]
    assert 'ZoomControl(self._staged_tree, "Will be committed")' in pages["workspace_page.py"]
    for name in ("push_page.py", "group_push_page.py"):
        assert 'commits_scroll, "Outgoing commits")' in pages[name]
        assert 'titled(self._files_title, self._tree, "Files")' in pages[name]
    control = (SRC / "widgets" / "zoom_control.py").read_text(encoding="utf-8")
    assert "PropagationPhase.CAPTURE" in control and "settings" not in control  # not remembered
    titles = {s.title: s.accels for s in shortcuts.SHORTCUTS if s.group == "Panels"}
    assert titles == {"Larger text in the panel": ("<Primary>plus",),
                      "Smaller text in the panel": ("<Primary>minus",),
                      "Text back to 100%": ("<Primary>0",)}
    for direction, accel in ((1, "<Primary>plus"), (-1, "<Primary>minus"), (0, "<Primary>0")):
        assert accel in zoom.KEYS[direction].split("|")


def test_workspace_and_push_start_half_and_half():
    """The right panel started much wider than the left (owner, 2026-12-19): the
    divider goes to the middle, kept where the panels' minimum widths allow it; the
    Workspace page and both Push pages use it."""
    assert half_position(1000, 0, 1000) == 500
    assert half_position(1000, 600, 900) == 600  # the left panel needs more than half
    assert half_position(1000, 0, 300) == 300  # the right one does
    assert half_position(1001, 0, 1001) == 500
    assert half_position(100, 80, 20) == 80  # no room at all: the lowest, never negative
    for name in ("workspace_page.py", "push_page.py", "group_push_page.py"):
        assert "even_split(" in (SRC / "widgets" / name).read_text(encoding="utf-8"), name
