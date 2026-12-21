"""Panel zoom (owner, 2026-12-19): a "− 100% +" on the Workspace panels (Changes,
Will be committed) and the Push panels (Outgoing commits, Files), so a smaller tree
shows more folders. Each panel its own; not remembered between runs (owner).

Pure: the levels, the steps and the CSS (branch_css adds it to the one provider).
A level is a CSS class on the panel's contents: text, icons, check boxes, tree
expanders and the rows' minimum height scale with it. 100 % adds no rule, so the
panels look exactly as before until the user zooms.
"""

from __future__ import annotations

LEVELS = (70, 80, 90, 100, 115, 130)
DEFAULT = 100

# Sizes at 100 % (libadwaita 1.5): icons 16 px, check boxes 14 px, the rows of a
# .navigation-sidebar list (both the trees and the commit lists) at least 36 px.
ICON = 16
CHECK = 14
ROW = 36


# Keys on the panel that has the focus (zoom_control; listed in shortcuts.py):
# direction -> Gtk.ShortcutTrigger strings ("|" = alternatives: the main keyboard's
# + is "equal" or "plus" depending on the layout, and the keypad's).
KEYS = {
    1: "<Primary>plus|<Primary>equal|<Primary>KP_Add",
    -1: "<Primary>minus|<Primary>KP_Subtract",
    0: "<Primary>0|<Primary>KP_0",
}


def css_class(level: int) -> str:
    return f"gitcc-zoom-{level}"


def step(level: int, direction: int) -> int:
    """The next level up (direction > 0), down (< 0), or the default (0); the ends
    stay where they are. A level not in LEVELS goes to the default."""
    if direction == 0 or level not in LEVELS:
        return DEFAULT
    i = LEVELS.index(level) + (1 if direction > 0 else -1)
    return LEVELS[max(0, min(i, len(LEVELS) - 1))]


def label(level: int) -> str:
    return f"{level}%"


def _px(base: int, level: int) -> int:
    return max(1, round(base * level / 100))


def zoom_rules() -> list[str]:
    """One rule set per level but 100: font size (labels inside inherit it, the
    theme's caption and heading sizes are relative), icon size (inherited), check
    boxes, the tree's expanders and indentation, and the rows' minimum height."""
    rules = []
    for level in LEVELS:
        if level == DEFAULT:
            continue
        cls, icon, check = css_class(level), _px(ICON, level), _px(CHECK, level)
        rules.append(f".{cls} {{ font-size: {level}%; -gtk-icon-size: {icon}px; }}\n")
        rules.append(f".{cls} check {{ min-width: {check}px; min-height: {check}px; "
                     f"-gtk-icon-size: {check}px; }}\n")
        rules.append(f".{cls} expander, .{cls} indent {{ min-width: {icon}px; min-height: {icon}px; "
                     f"-gtk-icon-size: {icon}px; }}\n")
        rules.append(f".{cls} .navigation-sidebar > row {{ min-height: {_px(ROW, level)}px; }}\n")
    return rules
