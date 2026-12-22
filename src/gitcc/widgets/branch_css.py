"""Branch color language, display-independent part. See CLAUDE.md §4.11.

Three kinds of branch, each with a color from the configuration and a fixed icon,
so color is never the only signal. `branch_css()` turns the configured colors into
the CSS for:
- chips (`.branch-chip.branch-<kind>`) and panel headers (`.branch-header...`): a
  light tint of the color as background, the text in a shade of the color that keeps
  4.5:1 contrast on it (WCAG AA; `text_color()` darkens in light mode, lightens in
  dark mode; the configured color stays the hue);
- tinted surfaces (milestone 22, `.gitcc-tint-<kind>`, `.gitcc-group-<hex>`):
  `colors.tint` percent of the color behind what stands for a branch, a
  remote or a group; the text keeps the theme's text color (`TINT_MAX` keeps it
  readable);
- the strip under the header bar (`.gitcc-strip`): the current branch's color; in
  group mode 6 px in the group's color (`.gitcc-strip-group`, owner 2026-12-09);
- pages tinted by direction (`.gitcc-page-<kind>`, owner 2026-12-08): Commit in the
  current branch's color, Push in the remote's;
- file rows by kind (`.gitcc-file-<kind>`, owner 2026-12-08): a tint of the kind's
  color behind each file of the Commit and Files trees, and the legend square
  (`.gitcc-swatch`) on the filter's checkbox.
The widget part (CSS provider, chips) is in branch_style.py.
"""

from __future__ import annotations

import enum
import zlib

from gitcc.config import Config
from gitcc.git.group_branches import SWITCH_CREATE, SWITCH_HERE, SWITCH_TRACK
from gitcc.widgets.commit_filter import COLOR_KEYS, Tier, palette_key
from gitcc.widgets.zoom import zoom_rules

# Background tint of chips and panel headers (alpha of the configured color).
_CHIP_ALPHA = {False: 0.14, True: 0.22}
_HEADER_ALPHA = {False: 0.10, True: 0.16}

MIN_CONTRAST = 4.5  # WCAG AA for normal text

# Backgrounds a tint can sit on, per light/dark mode (libadwaita 1.5: view, window,
# header bar, context band). The text must be readable on all of them.
_BASES = {
    False: ("#ffffff", "#fafafa", "#ebebeb", "#dedede"),
    True: ("#1e1e1e", "#242424", "#303030", "#3c3c3c"),
}
# The theme's text color as (color, alpha): light rgba(0, 0, 6, 0.8), dark white.
THEME_TEXT = {False: ("#000006", 0.8), True: ("#ffffff", 1.0)}

_BASE_CSS = """\
.branch-chip { border-radius: 9999px; padding: 1px 8px; font-weight: bold; }
.branch-header { border-radius: 6px; padding: 6px 12px; }
.gitcc-strip { min-height: 3px; }
.gitcc-section { border-radius: 10px; padding: 4px 6px; }
.gitcc-section .navigation-sidebar { background: none; }
.gitcc-statement { border-radius: 12px; padding: 10px 14px; }
.gitcc-pill { border-radius: 9999px; padding: 2px 10px; background-color: alpha(currentColor, 0.08); }
.gitcc-pill.warning { background-color: alpha(@warning_color, 0.15); }
.gitcc-pill.error { background-color: alpha(@error_color, 0.15); }
.gitcc-merge-table { border-radius: 10px; padding: 8px 12px; background-color: alpha(currentColor, 0.04); }
.gitcc-pill-button { padding: 0; min-height: 0; border-radius: 9999px; }
.gitcc-pill-button.gitcc-pill-active > .gitcc-pill { box-shadow: inset 0 0 0 2px @accent_color; }
.gitcc-file-lit { background-color: alpha(@accent_bg_color, 0.25); border-radius: 6px; }
.gitcc-section row.gitcc-shared { background-color: @view_bg_color; }
.gitcc-section row.gitcc-tab-end { padding-right: 0; }
.gitcc-section row.gitcc-tab-start { padding-left: 0; }
.gitcc-section row.gitcc-day-change { box-shadow: inset 0 1px alpha(currentColor, 0.35); }
.gitcc-section row.gitcc-partner { background-color: alpha(@accent_bg_color, 0.18); }
"""

# Frames (milestone 21): a thin border, thicker on the left, around what stands for
# a kind of thing: the identity (theme accent color: "you"), the remote and the push
# URLs (remote color: where things go), anything to look at (theme warning color).
FRAME_CSS = """\
.gitcc-frame {
  border: 1px solid alpha(currentColor, 0.15);
  border-left-width: 3px;
  border-radius: 8px;
  padding: 3px 10px;
}
.gitcc-frame.gitcc-identity { border-color: alpha(@accent_color, 0.45); border-left-color: @accent_color; }
"""

RGB = tuple[int, int, int]


class BranchKind(enum.Enum):
    CURRENT = ("current", "computer-symbolic", "current branch")
    LOCAL = ("local", "gitcc-branch-symbolic", "local branch")
    REMOTE = ("remote", "gitcc-remote-symbolic", "remote branch")

    def __init__(self, key: str, icon: str, description: str):
        self.key = key  # also the name of its colors in config.toml
        self.icon = icon
        self.description = description

    @property
    def css_class(self) -> str:
        return f"branch-{self.key}"


# The tag of each line under a group branch in the switch dropdowns (owner,
# 2026-12-09: the projects by state, easy to tell apart): (CSS classes, icon) in the
# color language above, never color alone. Taken from a remote = remote (purple,
# cloud); created = a local branch (blue, branch icon); already local = neutral pill.
SWITCH_TAGS = {
    SWITCH_TRACK: (("branch-chip", BranchKind.REMOTE.css_class), BranchKind.REMOTE.icon),
    SWITCH_CREATE: (("branch-chip", BranchKind.LOCAL.css_class), BranchKind.LOCAL.icon),
    SWITCH_HERE: (("gitcc-pill",), BranchKind.CURRENT.icon),
}


def rgb(color: str) -> RGB:
    """"#1c71d8" or "#17d" -> (r, g, b); the configuration has validated the form."""
    digits = color.lstrip("#")
    if len(digits) == 3:
        digits = "".join(c * 2 for c in digits)
    return int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16)


def hex_color(value: RGB) -> str:
    return "#{:02x}{:02x}{:02x}".format(*value)


def over(color: RGB, alpha: float, base: RGB) -> RGB:
    """`color` with `alpha` painted on `base`."""
    return tuple(round(c * alpha + b * (1 - alpha)) for c, b in zip(color, base))  # type: ignore[return-value]


def luminance(value: RGB) -> float:
    """Relative luminance (WCAG 2)."""
    def channel(c: int) -> float:
        s = c / 255
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(c) for c in value)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: RGB, b: RGB) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def surfaces(color: str, alpha: float, dark: bool) -> list[RGB]:
    """The tinted background on every base of the mode."""
    return [over(rgb(color), alpha, rgb(base)) for base in _BASES[dark]]


def readable(color: str, backgrounds: list[RGB], dark: bool) -> str:
    """`color`, darkened (light mode) or lightened (dark mode) just enough to reach
    MIN_CONTRAST on every one of `backgrounds`; at worst black or white."""
    target = (0, 0, 0) if not dark else (255, 255, 255)
    for step in range(21):
        candidate = over(target, step / 20, rgb(color))
        if all(contrast(candidate, bg) >= MIN_CONTRAST for bg in backgrounds):
            return hex_color(candidate)
    return hex_color(target)


def text_color(color: str, alpha: float, dark: bool) -> str:
    """The configured color, darkened (light mode) or lightened (dark mode) just
    enough to reach MIN_CONTRAST on its own tint (`alpha`) on every base. Ends at
    black or white, which always reach it on the chip and header tints."""
    return readable(color, surfaces(color, alpha, dark), dark)


# Commit authors (owner, 2026-12-08): one of AUTHOR_COLORS per name, the same in
# every list and every run (CRC-32 of the name, not Python's hash, which changes
# from run to run).
AUTHOR_COLORS = 8


def author_index(name: str) -> int:
    return zlib.crc32(name.strip().casefold().encode("utf-8")) % AUTHOR_COLORS


def author_css_class(name: str) -> str:
    return f"gitcc-author-{author_index(name)}"


def author_backgrounds(config: Config, dark: bool) -> list[RGB]:
    """Where an author's name can stand: every base, and every branch kind's tint
    laid twice over it (a tinted page, then a tinted panel)."""
    alpha = 1 - (1 - config.tint(dark)) ** 2
    result = [rgb(base) for base in _BASES[dark]]
    for kind in BranchKind:
        result += surfaces(config.color(kind.key, dark), alpha, dark)
    return result


def author_color(config: Config, dark: bool, index: int) -> str:
    """The author color `index` of [colors.authors], readable on author_backgrounds."""
    return readable(config.authors(dark)[index], author_backgrounds(config, dark), dark)


def theme_text_contrast(color: str, alpha: float, dark: bool) -> float:
    """Lowest contrast of the theme's text on a tinted surface (for the tests)."""
    text, text_alpha = THEME_TEXT[dark]
    return min(contrast(over(rgb(text), text_alpha, bg), bg) for bg in surfaces(color, alpha, dark))


# The group's project pills by what they have to sync (owner, 2026-12-08): red with
# commits to push, light blue with commits to pull, both split on a diagonal; the
# "↑n ↓m" text stays (never color alone). Alpha of [colors.sync] per mode.
SYNC_ALPHA = {False: 0.22, True: 0.30}


def sync_css_class(sync: str) -> str:
    """"ahead", "behind" or "both" (summaries.ProjectSync.sync) -> its CSS class."""
    return f"gitcc-sync-{sync}"


def _sync_rules(config: Config, dark: bool) -> list[str]:
    alpha = SYNC_ALPHA[dark]
    ahead, behind = _rgba(config.color("sync.ahead", dark), alpha), _rgba(config.color("sync.behind", dark), alpha)
    return [
        f".gitcc-pill.{sync_css_class('ahead')} {{ background-color: {ahead}; }}\n",
        f".gitcc-pill.{sync_css_class('behind')} {{ background-color: {behind}; }}\n",
        # A hard stop at half way: the two colors meet on a diagonal.
        f".gitcc-pill.{sync_css_class('both')} {{ background-color: transparent; "
        f"background-image: linear-gradient(135deg, {ahead} 50%, {behind} 50%); }}\n",
    ]


# Delete branch… rows (owner, 2026-12-09): a tint of [colors.distance] behind each
# row that compares the branch with a protected branch or its upstream; the words
# ("↑2 only here", "fully merged") stay (never color alone). Same alpha as the pills.
DISTANCES = ("merged", "behind", "ahead")


def distance_css_class(tone: str) -> str:
    """summaries.distance_tone -> its CSS class."""
    return f"gitcc-distance-{tone}"


def _distance_rules(config: Config, dark: bool) -> list[str]:
    # ".boxed-list > row" too: the theme's own row background must not win over it.
    rules = [f".boxed-list > row.{distance_css_class(tone)}, row.{distance_css_class(tone)} {{ background-color: "
             f"{_rgba(config.color(f'distance.{tone}', dark), SYNC_ALPHA[dark])}; }}\n" for tone in DISTANCES]
    # The same colors on a pill: the Repository page's "Merged" cells (M35).
    return rules + [f".gitcc-pill.{distance_css_class(tone)} {{ background-color: "
                    f"{_rgba(config.color(f'distance.{tone}', dark), SYNC_ALPHA[dark])}; }}\n"
                    for tone in DISTANCES]


# The Repository page's ↑↓ pills (owner, 2026-12-22: "more expressive"): one pill
# in parts, ↑ in the ahead color and ↓ in the behind one ([colors.distance] for the
# "vs" columns, [colors.sync] for Upstream), each stronger than a row's tint and
# bold when it counts, plain and dim at zero; "= same" / "= in step" green. The
# numbers stay written (never color alone); the theme's text keeps 4.5:1 on them.
SEGMENTED = "gitcc-segmented"
SEGMENT = "gitcc-segment"
SEGMENT_ZERO = "gitcc-segment-zero"
SEGMENT_ALPHA = {False: 0.40, True: 0.38}  # dark: white text keeps 4.5:1 on the green
SEGMENT_TONES = {"distance": DISTANCES, "sync": ("ahead", "behind")}


def segment_css_class(palette: str, tone: str) -> str:
    """("distance", "ahead") -> the CSS class of that part of a segmented pill."""
    return f"gitcc-segment-{palette}-{tone}"


def _segment_rules(config: Config, dark: bool) -> list[str]:
    rules = [
        f".gitcc-pill.{SEGMENTED} {{ padding: 0; background-color: transparent; "
        "box-shadow: inset 0 0 0 1px alpha(currentColor, 0.15); }\n",
        f".{SEGMENT} {{ padding: 2px 8px; }}\n",
        f".{SEGMENT}:first-child {{ border-radius: 9999px 0 0 9999px; }}\n",
        f".{SEGMENT}:last-child {{ border-radius: 0 9999px 9999px 0; }}\n",
        f".{SEGMENT}:only-child {{ border-radius: 9999px; }}\n",
        f".{SEGMENT}.{SEGMENT_ZERO} {{ opacity: 0.55; }}\n",
    ]
    for palette, tones in SEGMENT_TONES.items():
        for tone in tones:
            color = _rgba(config.color(f"{palette}.{tone}", dark), SEGMENT_ALPHA[dark])
            rules.append(f".{SEGMENT}.{segment_css_class(palette, tone)} {{ background-color: {color}; "
                         "font-weight: bold; }\n")
    return rules


# The diff pane (owner, 2026-12-08): alpha of [colors.diff] behind a removed or
# added line, and behind its changed words (drawn on top of the line's tint).
DIFF_ALPHA = {"line": {False: 0.12, True: 0.18}, "word": {False: 0.35, True: 0.32}}


def diff_tints(cfg: Config, dark: bool) -> dict[str, tuple[str, float]]:
    """Tag name -> (color, alpha) for the diff pane's text tags."""
    tints = {}
    for kind in ("added", "removed"):
        color = cfg.color(f"diff.{kind}", dark)
        tints[kind] = (color, DIFF_ALPHA["line"][dark])
        tints[f"{kind}-word"] = (color, DIFF_ALPHA["word"][dark])
    return tints


def word_alpha(dark: bool) -> float:
    """The word's tint over the line's, as one alpha (for the contrast test)."""
    return 1 - (1 - DIFF_ALPHA["line"][dark]) * (1 - DIFF_ALPHA["word"][dark])


TINTED = "gitcc-tinted"  # on every tinted widget, so a warning can win over any tint


def tint_css_class(kind: BranchKind) -> str:
    return f"gitcc-tint-{kind.key}"


def group_css_class(name: str) -> str:
    """Tint class of a group palette color. Palette names are free text in
    config.toml, so the class is built from their bytes: always a valid name."""
    return "gitcc-group-" + name.encode("utf-8").hex()


STRIP_GROUP = "gitcc-strip-group"  # the strip in group mode: taller, in the group's color


def strip_css_class(name: str) -> str:
    """The strip's class in group mode for a group palette color (built from the
    name's bytes like group_css_class)."""
    return "gitcc-strip-" + name.encode("utf-8").hex()


def _rgba(color: str, alpha: float) -> str:
    r, g, b = rgb(color)
    return f"rgba({r}, {g}, {b}, {alpha})"


# Pages tinted by direction (owner, 2026-12-08: Commit and Push must be told apart at
# a glance): Commit = your local work (current branch), Push = toward the remote. The
# page's background around its panels; the panels stay neutral inside.
PAGE = "gitcc-page"
PAGE_KINDS = (BranchKind.CURRENT, BranchKind.REMOTE)


def page_css_class(kind: BranchKind) -> str:
    return f"gitcc-page-{kind.key}"


def _page_rules(config: Config, dark: bool, tint: float) -> list[str]:
    """The page tints, and inside a tinted page every tinted surface painted opaque
    (`mix` with the window's background): exactly the color it has on a neutral
    page, never a tint on a tint, so the contrast checks of the tints still hold."""
    rules = []
    for kind in PAGE_KINDS:
        page = page_css_class(kind)
        rules.append(f".{page} {{ background-color: {_rgba(config.color(kind.key, dark), tint)}; }}\n")
        rules.append(f".{page} frame:not(.{TINTED}), .{page} .gitcc-statement:not(.{TINTED}) "
                     "{ background-color: @window_bg_color; }\n")
    opaque = [(tint_css_class(kind), config.color(kind.key, dark)) for kind in BranchKind]
    opaque += [(group_css_class(name), color) for name, color in config.group_palette().items()]
    for css_class, color in opaque:
        rules.append(f".{PAGE} .{css_class} {{ background-color: mix(@window_bg_color, {color}, {tint}); }}\n")
    rules.append(f".{PAGE} .{TINTED}.gitcc-warning {{ background-color: mix(@window_bg_color, @warning_color, "
                 f"{tint}); }}\n")
    return rules


# The Pipelines page's overview (owner, 2026-12-22): cards all of one size on a
# dark board. The cards are opaque (`mix` with the window's background, as inside
# a tinted page), so a tint never sits on the board's black and the text keeps
# the contrast it has everywhere else.
BOARD = "gitcc-board"
BOARD_CARD = "gitcc-board-card"
BOARD_WORD = "gitcc-board-word"  # words drawn on the board itself (the ▶ between cards)
BOARD_NEXT = "gitcc-board-next"  # the run's next step
BOARD_LIT = "gitcc-board-lit"  # the card of the block pointed at


def board_word_color(board: str) -> str:
    """Black or white, whichever reads better on the board's color."""
    value = rgb(board)
    return "#ffffff" if contrast((255, 255, 255), value) >= contrast((0, 0, 0), value) else "#000000"


def _board_rules(config: Config, dark: bool, tint: float) -> list[str]:
    board = config.color("pipelines.board", dark)
    rules = [f".{BOARD} {{ background-color: {board}; border-radius: 12px; }}\n",
             f".{BOARD} .{BOARD_WORD} {{ color: {board_word_color(board)}; }}\n",
             f".{BOARD} .{BOARD_CARD} {{ background-color: @window_bg_color; border-radius: 10px; }}\n",
             f".{BOARD} .{BOARD_CARD}.{BOARD_NEXT} {{ box-shadow: 0 0 0 2px @accent_bg_color; }}\n",
             f".{BOARD} .{BOARD_CARD}.{BOARD_LIT} {{ box-shadow: 0 0 0 3px {board_word_color(board)}; }}\n"]
    for kind in BranchKind:
        rules.append(f".{BOARD} .{BOARD_CARD}.{tint_css_class(kind)} {{ background-color: "
                     f"mix(@window_bg_color, {config.color(kind.key, dark)}, {tint}); }}\n")
    return rules


def file_css_class(key: str) -> str:
    """Row and legend class of a color key (commit_filter.color_key: tier and hue)."""
    return f"gitcc-file-{key}"


SWATCH = "gitcc-swatch"  # the square of a kind's color next to its filter checkbox
# The colored part of a tree row: from the icon to the end, not the indentation and
# the expander (owner, 2026-12-08: the tree's steps must show).
FILE_ROW = "gitcc-file-row"
# A frame around filter boxes of one idea (owner, 2026-12-19: exl · ign · exg, the
# ignored files by where their rule is); neutral, not a .gitcc-frame (accent, warning).
KIND_GROUP = "gitcc-kind-group"
# A file lit up in a tree (Push pages: the files of a type pill, owner 2026-12-08).
HIGHLIGHT = "gitcc-file-lit"
PILL_ACTIVE = "gitcc-pill-active"


# How strong a row's tint is, by how much work it still asks for (owner, 2026-12-08:
# the files to work on must catch the eye, the staged ones much less): times the
# configured tint.
TIER_STRENGTH = {Tier.TODO: 1.8, Tier.DONE: 0.9, Tier.REST: 0.6}
# Never stronger than this: at tint 15 in dark mode, 1.8× would put light hues
# (yellow, lime, green) behind white text below 4.5:1.
TIER_ALPHA_MAX = 0.30


def tier_alpha(tint: float, tier: Tier) -> float:
    return min(round(tint * TIER_STRENGTH[tier], 3), TIER_ALPHA_MAX)


def _file_rules(config: Config, dark: bool, tint: float) -> list[str]:
    """Rows of the Commit and Files pages by symbol and work left (owner,
    2026-12-08): the row a tint of its color (warm to cool along the work,
    commit_filter.palette_key), as strong as its tier asks (the text keeps the
    theme's color, as on every tint); the legend square the color itself."""
    rules = [f".{SWATCH} {{ min-width: 12px; min-height: 12px; border-radius: 3px; }}\n",
             f".{FILE_ROW} {{ padding: 2px 6px; }}\n",
             f".{KIND_GROUP} {{ border: 1px solid alpha(currentColor, 0.3); border-radius: 6px; "
             "padding: 1px 6px; }\n"]
    for key in COLOR_KEYS:
        color = config.color(f"file_kinds.{palette_key(key)}", dark)
        tier = Tier(key.split("-", 1)[0])
        css_class = file_css_class(key)
        rules.append(f".{css_class} {{ background-color: {_rgba(color, tier_alpha(tint, tier))}; "
                     "border-radius: 6px; }\n")
        rules.append(f".{SWATCH}.{css_class} {{ background-color: {color}; }}\n")
    return rules


def branch_css(config: Config, dark: bool) -> str:
    rules = [_BASE_CSS, FRAME_CSS]
    tint = config.tint(dark)
    for kind in BranchKind:
        color = config.color(kind.key, dark)
        for variant, alpha in (("chip", _CHIP_ALPHA[dark]), ("header", _HEADER_ALPHA[dark])):
            rules.append(
                f".branch-{variant}.{kind.css_class} {{ color: {text_color(color, alpha, dark)}; "
                f"background-color: {_rgba(color, alpha)}; }}\n"
            )
        rules.append(
            f".gitcc-frame.{kind.css_class} {{ border-color: {_rgba(color, 0.45)}; "
            f"border-left-color: {color}; }}\n"
        )
        rules.append(f".{tint_css_class(kind)} {{ background-color: {_rgba(color, tint)}; }}\n")
    rules.append(f".gitcc-strip {{ background-color: {config.color('current', dark)}; }}\n")
    for name, color in config.group_palette().items():
        rules.append(f".{group_css_class(name)} {{ background-color: {_rgba(color, tint)}; }}\n")
        # Group mode (owner, 2026-12-09: never miss that an action touches every project).
        rules.append(f".gitcc-strip.{strip_css_class(name)} {{ background-color: {color}; }}\n")
    rules.append(f".gitcc-strip.{STRIP_GROUP} {{ min-height: 6px; }}\n")
    # Warning wins over a branch color and its tint (a remote with a blocked protocol).
    rules.append(".gitcc-frame.gitcc-warning { border-color: alpha(@warning_color, 0.6); "
                 "border-left-color: @warning_color; }\n")
    rules.append(f".{TINTED}.gitcc-warning {{ background-color: alpha(@warning_color, {tint}); }}\n")
    rules += _file_rules(config, dark, tint)
    rules += [f".gitcc-author-{i} {{ color: {author_color(config, dark, i)}; }}\n" for i in range(AUTHOR_COLORS)]
    rules += _sync_rules(config, dark)
    rules += _distance_rules(config, dark)
    rules += _segment_rules(config, dark)
    rules += zoom_rules()  # panel zoom (owner, 2026-12-19; widgets/zoom.py)
    rules += _board_rules(config, dark, tint)
    if tint:
        rules += _page_rules(config, dark, tint)
    return "".join(rules)
