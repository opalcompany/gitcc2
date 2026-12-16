"""Configuration file (CLAUDE.md §4.12) and the branch colors generated from it
(§4.11). No display needed."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from conftest import window_files
from gitcc import config
from gitcc.git.history import CommandHistory, record_to_dict
from gitcc.git.init_ops import suggest_remote_name
from gitcc.git.models import Category, CommandRecord
from gitcc.settings import DEFAULTS as SETTINGS_DEFAULTS
from gitcc.widgets import layout
from gitcc.widgets.branch_css import (
    _CHIP_ALPHA,
    _HEADER_ALPHA,
    MIN_CONTRAST,
    BranchKind,
    branch_css,
    contrast,
    group_css_class,
    rgb,
    surfaces,
    text_color,
    theme_text_contrast,
    tint_css_class,
)


@pytest.fixture(autouse=True)
def restore_config():
    """Tests that load a configuration must not leak it into other tests."""
    saved = config.current()
    yield
    config.set_current(saved)


def test_sensitive_patterns_in_one_place():
    """Folder staging, the push check and the Push page's type pills read the
    sensitive files patterns from one method, so they can never disagree: the
    patterns while safety.warn_sensitive is on, None when the user turned the check
    off; an empty list stays an (empty) list of patterns (refactoring R1d,
    2026-12-07). No caller reads the two keys by itself any more."""
    on = config.Config({"safety.sensitive_patterns": [".env", "*.pem"]})
    assert on.sensitive_patterns() == (".env", "*.pem")
    assert config.Config({"safety.warn_sensitive": False}).sensitive_patterns() is None
    assert config.Config({"safety.sensitive_patterns": []}).sensitive_patterns() == ()
    src = Path(config.__file__).parent
    for path in [*window_files(), *(src / "widgets").glob("*.py")]:
        assert 'cfg["safety.warn_sensitive"]' not in path.read_text(encoding="utf-8"), path.name


def test_template_parses_to_the_defaults():
    """The template written on first start must show exactly the defaults in the
    code; otherwise the file and the code drift apart."""
    parsed, problems = config.parse(config.TEMPLATE)
    assert problems == []
    assert parsed == config.Config()
    for key in config.SCHEMA:
        assert key.rsplit(".", 1)[-1] in config.TEMPLATE  # every option is present


def test_protected_branches_key():
    """safety.protected_branches exists with main, master and develop (the Branches
    page reads it before every merge: a missing key crashed the page); the user's own
    list is kept, an invalid one falls back to the defaults and is reported."""
    assert config.Config()["safety.protected_branches"] == ["main", "master", "develop"]
    loaded, problems = config.parse('[safety]\nprotected_branches = ["main", "release/1.x"]\n')
    assert problems == [] and loaded["safety.protected_branches"] == ["main", "release/1.x"]
    for bad in ('"main"', '["-x"]', '[1]', '["a b"]'):
        loaded, problems = config.parse(f"[safety]\nprotected_branches = {bad}\n")
        assert [p.key for p in problems] == ["safety.protected_branches"], bad
        assert loaded["safety.protected_branches"] == ["main", "master", "develop"]


def test_security_and_safety_keys():
    """security.extra_protocols accepts only "git" (http can never be enabled), the
    sensitive patterns must be a list of names, and invalid values fall back to the
    safe defaults (nothing extra enabled, the default patterns, warning on)."""
    loaded, problems = config.parse('[security]\nextra_protocols = ["git"]\n')
    assert problems == [] and loaded["security.extra_protocols"] == ["git"]
    for bad in ('["http"]', '["ext"]', '"git"', '[1]'):
        loaded, problems = config.parse(f"[security]\nextra_protocols = {bad}\n")
        assert [p.key for p in problems] == ["security.extra_protocols"], bad
        assert loaded["security.extra_protocols"] == []
    loaded, problems = config.parse('[safety]\nsensitive_patterns = ".env"\nwarn_sensitive = "no"\n')
    assert {p.key for p in problems} == {"safety.sensitive_patterns", "safety.warn_sensitive"}
    assert loaded["safety.sensitive_patterns"] == config.DEFAULTS["safety.sensitive_patterns"]
    assert loaded["safety.warn_sensitive"] is True
    loaded, problems = config.parse('[safety]\nsensitive_patterns = ["*.secret"]\nwarn_sensitive = false\n')
    assert problems == [] and loaded["safety.sensitive_patterns"] == ["*.secret"]
    assert loaded["safety.warn_sensitive"] is False


def test_missing_file_means_defaults(tmp_path: Path):
    """No config.toml (e.g. deleted by the user) is normal, not a problem."""
    loaded, problems = config.load(tmp_path / "config.toml")
    assert problems == []
    assert loaded == config.Config()


def test_partial_file_overrides_only_its_keys():
    """A file with a few keys keeps the defaults for everything else."""
    loaded, problems = config.parse('[fetch]\nwarning_hours = 6\n[colors.local]\ndark = "#123"\n')
    assert problems == []
    assert loaded["fetch.warning_hours"] == 6
    assert loaded["colors.local.dark"] == "#123"
    assert loaded["colors.local.light"] == config.DEFAULTS["colors.local.light"]
    assert loaded["console.max_records"] == config.DEFAULTS["console.max_records"]


@pytest.mark.parametrize("text, key", [
    ('[colors.current]\nlight = "teal"\n', "colors.current.light"),
    ('[colors.current]\nlight = "#12345"\n', "colors.current.light"),
    ("[fetch]\nwarning_hours = -3\n", "fetch.warning_hours"),
    ("[fetch]\nwarning_hours = 2.5\n", "fetch.warning_hours"),
    ("[fetch]\nwarning_hours = true\n", "fetch.warning_hours"),
    ('[diff]\nmax_chars = "big"\n', "diff.max_chars"),
    ("[console]\nshow_queries = 1\n", "console.show_queries"),
    ("[safety]\nstale_lock_minutes = -1\n", "safety.stale_lock_minutes"),
    ('[repositories]\nprojects_folder = "Projects"\n', "repositories.projects_folder"),
    ('[repositories]\ndefault_branch = "my branch"\n', "repositories.default_branch"),
    ('[repositories]\ndefault_branch = "-x"\n', "repositories.default_branch"),
    ('[repositories]\ndefault_remote = "-origin"\n', "repositories.default_remote"),
    ('[colors.console]\ndim = { light = "#fff", dark = 3 }\n', "colors.console.dim.dark"),
])
def test_invalid_value_falls_back_to_default(text: str, key: str):
    """A wrong value (bad color, negative or non-integer number, wrong type) never
    crashes: it is reported by key and the default is used."""
    loaded, problems = config.parse(text)
    assert [p.key for p in problems] == [key]
    assert "default" in problems[0].message
    assert loaded[key] == config.DEFAULTS[key]


def test_zero_minutes_is_valid_for_stale_lock():
    """stale_lock_minutes = 0 is meaningful (always mention the lock file)."""
    loaded, problems = config.parse("[safety]\nstale_lock_minutes = 0\n")
    assert problems == []
    assert loaded["safety.stale_lock_minutes"] == 0


def test_unknown_keys_are_reported():
    """Typos must be visible: unknown keys and sections are named, and ignored."""
    text = ("[fetch]\nwarning_hour = 3\n"
            "[colours.local]\nlight = \"#000\"\n"
            "[colors.console]\nwarn = { light = \"#000\", dark = \"#fff\" }\n")
    loaded, problems = config.parse(text)
    assert [p.key for p in problems] == ["fetch.warning_hour", "colours", "colors.console.warn"]
    assert all("unknown" in p.message for p in problems)
    assert loaded == config.Config()


def test_group_palette_is_replaced_by_the_file():
    """[colors.groups] has free names (CLAUDE.md §4.13): a table in the file is the
    whole palette, so entries can be removed as well as added or recolored."""
    loaded, problems = config.parse('[colors.groups]\nteal = "#2190a4"\nslate = "#555"\n')
    assert problems == []
    assert loaded.group_palette() == {"teal": "#2190a4", "slate": "#555"}
    assert loaded.group_color("teal") == "#2190a4"
    assert loaded.group_color("blue") == "#555"  # not in the palette any more: slate


def test_invalid_group_colors_are_left_out():
    """A bad color drops only its entry; with no valid entry at all, or a value
    instead of a table, the default palette is used. Each case is reported."""
    loaded, problems = config.parse('[colors.groups]\nwork = "#123456"\nhome = "pink"\n')
    assert [p.key for p in problems] == ["colors.groups.home"]
    assert loaded.group_palette() == {"work": "#123456"}
    loaded, problems = config.parse('[colors.groups]\nhome = 3\n')
    assert [p.key for p in problems] == ["colors.groups.home", "colors.groups"]
    assert loaded.group_palette() == config.DEFAULT_GROUP_PALETTE
    loaded, problems = config.parse('[colors]\ngroups = "blue"\n')
    assert [p.key for p in problems] == ["colors.groups"]
    assert loaded.group_palette() == config.DEFAULT_GROUP_PALETTE
    # Without slate in the palette, unknown names still get the default slate.
    loaded, _ = config.parse('[colors.groups]\nwork = "#123456"\n')
    assert loaded.group_color("gone") == config.DEFAULT_GROUP_PALETTE["slate"]


def test_value_instead_of_section_is_reported():
    """`dim = "#fff"` where light/dark are expected must not crash."""
    loaded, problems = config.parse('[colors.console]\ndim = "#ffffff"\n')
    assert [p.key for p in problems] == ["colors.console.dim"]
    assert loaded.color("console.dim", False) == config.DEFAULTS["colors.console.dim.light"]


def test_broken_toml_uses_all_defaults():
    """A syntax error anywhere means defaults for everything, plus one problem."""
    loaded, problems = config.parse("[fetch\nwarning_hours = 3\n")
    assert [p.key for p in problems] == ["config.toml"]
    assert loaded == config.Config()


def test_unreadable_file_uses_all_defaults(tmp_path: Path):
    """Invalid UTF-8 is reported instead of raising."""
    path = tmp_path / "config.toml"
    path.write_bytes(b"[fetch]\nwarning_hours = 3 # \xff\n")
    loaded, problems = config.load(path)
    assert [p.key for p in problems] == ["config.toml"]
    assert loaded == config.Config()


def test_template_is_written_once_and_never_overwritten(tmp_path: Path):
    """First start writes the commented template; the user's edits are never lost."""
    path = tmp_path / "gitcc" / "config.toml"
    assert config.write_template(path) is True
    assert path.read_text(encoding="utf-8") == config.TEMPLATE
    path.write_text("[fetch]\nwarning_hours = 1\n", encoding="utf-8")
    assert config.write_template(path) is False
    assert path.read_text(encoding="utf-8") == "[fetch]\nwarning_hours = 1\n"


def test_reload_applies_new_values(tmp_path: Path):
    """"Reload configuration" changes current() without restarting, including
    the branch colors."""
    path = tmp_path / "config.toml"
    path.write_text('[colors.remote]\nlight = "#aa0000"\n', encoding="utf-8")
    assert config.reload(path) == []
    assert config.current()["colors.remote.light"] == "#aa0000"
    assert "rgba(170, 0, 0, 0.14)" in branch_css(config.current(), dark=False)

    path.write_text('[colors.remote]\nlight = "#00aa00"\nlite = 1\n', encoding="utf-8")
    problems = config.reload(path)
    assert [p.key for p in problems] == ["colors.remote.lite"]
    assert config.current()["colors.remote.light"] == "#00aa00"


def test_projects_folder_expands_home():
    """"~/Projects" refers to the user's home, not a folder named "~"."""
    loaded, _ = config.parse('[repositories]\nprojects_folder = "~/Code"\n')
    assert loaded.projects_folder() == Path.home() / "Code"


def test_branch_css_has_every_kind_in_both_modes():
    """Chips and panel headers exist for current, local and remote branches, with
    the light color in light mode and the dark color in dark mode (the text in its
    readable shade, the background a tint of the configured color)."""
    cfg = config.Config()
    for dark in (False, True):
        css = branch_css(cfg, dark)
        for kind in BranchKind:
            color = cfg.color(kind.key, dark)
            r, g, b = rgb(color)
            for variant, alpha in (("chip", _CHIP_ALPHA[dark]), ("header", _HEADER_ALPHA[dark])):
                assert (f".branch-{variant}.{kind.css_class} {{ color: {text_color(color, alpha, dark)}; "
                        f"background-color: rgba({r}, {g}, {b}, {alpha}); }}") in css
    assert cfg.color("current", False) != cfg.color("current", True)


@pytest.mark.parametrize("text, ok", [
    ("[colors]\ntint = 0\n", True),
    (f"[colors]\ntint = {config.TINT_MAX}\n", True),
    (f"[colors]\ntint = {config.TINT_MAX + 1}\n", False),
    ("[colors]\ntint = -1\n", False),
    ("[colors]\ntint = 7.5\n", False),
    ("[colors]\ntint = true\n", False),
])
def test_tint_percent_validation(text: str, ok: bool):
    """colors.tint is a whole percent from 0 (no tint) to TINT_MAX; above it the
    theme's text would no longer be readable on a tint in dark mode, so a wrong value
    falls back to the default 10."""
    loaded, problems = config.parse(text)
    assert (problems == []) is ok
    if not ok:
        assert [p.key for p in problems] == ["colors.tint"]
        assert loaded["colors.tint"] == 10


def test_tint_is_stronger_in_dark_mode():
    """One value tunes both modes (D3): used as is in light mode, ×1.6 in dark mode,
    where the same alpha would hardly show."""
    loaded, _ = config.parse("[colors]\ntint = 10\n")
    assert loaded.tint(dark=False) == 0.1
    assert loaded.tint(dark=True) == 0.16
    assert config.parse("[colors]\ntint = 0\n")[0].tint(dark=True) == 0


EXTREME_COLORS = ["#000000", "#ffffff", "#ffff00", "#00ffff", "#ff0000", "#0000ff", "#777777", "#1c8a8a"]


@pytest.mark.parametrize("dark", [False, True])
def test_chip_text_reaches_contrast_for_any_color(dark: bool):
    """F21: the chip and header text keeps 4.5:1 (WCAG AA) on its own tint, on every
    background it can sit on, for the default colors and for extreme configured
    ones; the configured color only gives the hue."""
    cfg = config.Config()
    colors = [cfg.color(k.key, dark) for k in BranchKind] + EXTREME_COLORS
    for color in colors:
        for alpha in (_CHIP_ALPHA[dark], _HEADER_ALPHA[dark]):
            text = rgb(text_color(color, alpha, dark))
            for background in surfaces(color, alpha, dark):
                assert contrast(text, background) >= MIN_CONTRAST, (color, alpha)


def test_chip_text_keeps_a_readable_color_unchanged():
    """A configured color that already reads well on its tint is used as is."""
    assert text_color("#000000", 0.14, dark=False) == "#000000"
    assert text_color("#ffffff", 0.22, dark=True) == "#ffffff"


@pytest.mark.parametrize("dark", [False, True])
def test_theme_text_readable_on_strongest_tint(dark: bool):
    """Tinted surfaces keep the theme's text color: at the strongest allowed tint and
    with extreme palette colors it still reaches 4.5:1 (why TINT_MAX exists)."""
    loaded, _ = config.parse(f"[colors]\ntint = {config.TINT_MAX}\n")
    for color in EXTREME_COLORS + list(config.DEFAULT_GROUP_PALETTE.values()):
        assert theme_text_contrast(color, loaded.tint(dark), dark) >= MIN_CONTRAST, color


def test_tint_classes_for_branches_groups_and_strip():
    """The CSS has a tint class per branch kind and per group palette color (also for
    names that are not valid CSS identifiers), the strip in the current branch's
    color, and a warning rule that wins over any tint."""
    cfg, _ = config.parse('[colors.groups]\n"my group ✓" = "#123456"\nwork = "#abcdef"\n')
    for dark in (False, True):
        css = branch_css(cfg, dark)
        alpha = cfg.tint(dark)
        for kind in BranchKind:
            r, g, b = rgb(cfg.color(kind.key, dark))
            assert f".{tint_css_class(kind)} {{ background-color: rgba({r}, {g}, {b}, {alpha}); }}" in css
        assert f".{group_css_class('my group ✓')} {{ background-color: rgba(18, 52, 86, {alpha}); }}" in css
        assert f".{group_css_class('work')} {{" in css
        assert f".gitcc-strip {{ background-color: {cfg.color('current', dark)}; }}" in css
        assert css.index(".gitcc-tinted.gitcc-warning") > css.index(f".{tint_css_class(BranchKind.REMOTE)}")
    assert re.fullmatch(r"[a-z0-9-]+", group_css_class("my group ✓"))
    assert group_css_class("a") != group_css_class("b")


def test_strip_in_group_mode():
    """Group mode must not be missed (owner, 2026-12-09: an action there touches every
    project): the strip under the header bar takes the group's own color, solid, and
    is twice as tall; each palette entry has its class (a valid CSS name, whatever the
    name), written after the current branch's strip so it wins."""
    from gitcc.widgets.branch_css import STRIP_GROUP, strip_css_class
    cfg, _ = config.parse('[colors.groups]\n"my group ✓" = "#123456"\n')
    for dark in (False, True):
        css = branch_css(cfg, dark)
        rule = f".gitcc-strip.{strip_css_class('my group ✓')} {{ background-color: #123456; }}"
        assert rule in css
        assert css.index(rule) > css.index(f".gitcc-strip {{ background-color: {cfg.color('current', dark)}; }}")
        assert f".gitcc-strip.{STRIP_GROUP} {{ min-height: 6px; }}" in css
    assert re.fullmatch(r"[a-z0-9-]+", strip_css_class("my group ✓"))
    assert strip_css_class("my group ✓") != group_css_class("my group ✓")


def test_page_tints_by_direction():
    """Commit and Push are told apart at a glance (owner, 2026-12-08): the Commit page
    is tinted in the current branch's color, the Push page in the remote's; inside a
    tinted page the panels are neutral and every tinted surface (the group-colored
    statement, a warning) is painted opaque on the window's background, so it never
    becomes a tint on a tint (its contrast checks hold); `tint = 0` tints no page."""
    from gitcc.widgets.branch_css import PAGE, TINTED, page_css_class
    cfg, _ = config.parse('[colors.groups]\nwork = "#abcdef"\n')
    for dark in (False, True):
        css = branch_css(cfg, dark)
        alpha = cfg.tint(dark)
        for kind in (BranchKind.CURRENT, BranchKind.REMOTE):
            r, g, b = rgb(cfg.color(kind.key, dark))
            page = page_css_class(kind)
            assert f".{page} {{ background-color: rgba({r}, {g}, {b}, {alpha}); }}" in css
            assert f".{page} frame:not(.{TINTED})" in css
        assert page_css_class(BranchKind.CURRENT) != page_css_class(BranchKind.REMOTE)
        assert (f".{PAGE} .{group_css_class('work')} {{ background-color: mix(@window_bg_color, #abcdef, "
                f"{alpha}); }}") in css
        # The opaque rules come after the plain tints and the warning rule, so they win.
        assert css.index(f".{PAGE} .{group_css_class('work')}") > css.index(f".{group_css_class('work')} {{")
        assert css.index(f".{PAGE} .{TINTED}.gitcc-warning") > css.index(f".{PAGE} .{group_css_class('work')}")
    assert "gitcc-page" not in branch_css(config.parse("[colors]\ntint = 0\n")[0], dark=False)


@pytest.mark.parametrize("text, ok", [
    ("[sidebar]\nwidth = 220\n", True),
    ("[sidebar]\nwidth = 600\n", True),
    ("[sidebar]\nwidth = 219\n", False),
    ("[sidebar]\nwidth = 601\n", False),
    ('[sidebar]\nwidth = "wide"\n', False),
])
def test_sidebar_width_validation(text: str, ok: bool):
    """sidebar.width is a whole number of pixels from 220 to 600; anything else falls
    back to the default 420 (150 % of the first width, owner 2026-12-01) and is
    reported, never crashes."""
    loaded, problems = config.parse(text)
    assert (problems == []) is ok
    if not ok:
        assert [p.key for p in problems] == ["sidebar.width"]
        assert loaded["sidebar.width"] == 420
    assert config.Config()["sidebar.width"] == 420


def test_sidebar_overlay_threshold_follows_its_width():
    """The pages keep their measured minimum width (plus a margin) next to the
    sidebar, else the window cuts off its right edge with the window buttons (seen by
    the owner when 820 was assumed); before the first measurement the safe default
    applies; never below the narrow layout's 820."""
    assert layout.PAGES_MIN >= 1021  # what the content asked for on 2026-12-01
    assert layout.overlay_below(420) >= 420 + 1021
    assert layout.overlay_below(420, 900) == 420 + 900 + layout.PAGES_MARGIN
    assert layout.overlay_below(420, 300) == 420 + layout.PAGES_FLOOR
    assert layout.overlay_below(600, 900) - layout.overlay_below(280, 900) == 320


def test_default_window_fits_the_monitor():
    """D4: 1280×860 by default; a side that does not fit the monitor becomes 90 % of
    it; a size that fits is kept; never below the minimum."""
    size = (SETTINGS_DEFAULTS["window_width"], SETTINGS_DEFAULTS["window_height"])
    assert size == layout.DEFAULT_WINDOW == (1280, 860)
    assert layout.fit_window(*size, None) == (1280, 860)
    assert layout.fit_window(*size, (1920, 1080)) == (1280, 860)
    assert layout.fit_window(*size, (1366, 768)) == (1280, 691)
    assert layout.fit_window(*size, (1024, 600)) == (921, 540)
    assert layout.fit_window(2000, 1500, (500, 400)) == layout.MIN_WINDOW


def test_wide_dialog_fits_its_window():
    """A wide confirmation (owner, 2026-12-09: Delete branch… read too little) is
    WIDE_DIALOG px, but never wider than its window less a margin: in a narrow window
    a fixed width would push the dialog's buttons off screen."""
    assert layout.wide_dialog_width(0) == layout.WIDE_DIALOG  # window not measured yet
    assert layout.wide_dialog_width(1280) == layout.WIDE_DIALOG
    assert layout.wide_dialog_width(600) == 600 - layout.DIALOG_MARGIN
    assert layout.wide_dialog_width(20) == 0


def test_rgb_accepts_short_colors():
    """"#17d" is valid in the file, so the tint must handle it."""
    assert rgb("#17d") == (0x11, 0x77, 0xdd)
    assert rgb("#1c71d8") == (0x1c, 0x71, 0xd8)


def test_every_kind_has_its_own_icon():
    """Color is never the only signal: each kind has a distinct icon."""
    assert len({kind.icon for kind in BranchKind}) == len(BranchKind)


def test_history_keeps_configured_lines():
    """console.history_keep_lines decides how much output history.jsonl keeps."""
    config.set_current(config.parse("[console]\nhistory_keep_lines = 2\n")[0])
    record = CommandRecord(argv=["git", "fetch"], cwd="/x", category=Category.ACTION,
                           output=[("stderr", f"line {i}") for i in range(10)])
    output = record_to_dict(record)["output"]
    assert [text for _s, text in output] == ["line 0", "line 1", "… 6 lines omitted …", "line 8", "line 9"]


def test_history_rotates_at_configured_size(tmp_path: Path):
    """console.history_max_mb decides when history.jsonl moves to history.1.jsonl."""
    config.set_current(config.parse("[console]\nhistory_max_mb = 1\n")[0])
    history = CommandHistory(tmp_path / "history.jsonl")
    history.path.write_text("x" * (1024 * 1024 + 1))
    history.append(CommandRecord(argv=["git", "fetch"], cwd="/x", category=Category.ACTION))
    assert (tmp_path / "history.1.jsonl").exists()
    assert len(history.load()) == 1


def test_default_remote_name_comes_from_config():
    """The suggested remote name follows repositories.default_remote."""
    assert suggest_remote_name([]) == "origin"
    config.set_current(config.parse('[repositories]\ndefault_remote = "home"\n')[0])
    assert suggest_remote_name([]) == "home"
    assert suggest_remote_name(["home"]) == "nas"


@pytest.mark.parametrize("dark", [False, True])
def test_file_kind_colors(dark: bool):
    """File rows by work left (owner, 2026-12-08): colors warm to cool along the
    work, configurable light and dark ([colors.file_kinds], overridable): every
    change to work on one hot color, every staged change one green, new files,
    conflicts and the rest their own; the CSS gives a row a tint of its color,
    strongest to work on, calmer once staged, faintest for the rest, and the legend
    square the color itself; the theme's text stays readable (4.5:1) on every row
    tint of the default colors, even at the strongest configurable tint."""
    from gitcc.widgets.branch_css import FILE_ROW, SWATCH, file_css_class, tier_alpha
    from gitcc.widgets.commit_filter import COLOR_KEYS, FILE_COLORS, Tier, palette_key
    assert palette_key("todo-modified") == palette_key("todo-deleted") == "to_work_on"
    assert palette_key("done-added") == palette_key("done-modified") == "ready"
    assert palette_key("todo-untracked") == "untracked" and palette_key("rest-ignored") == "ignored"
    assert {palette_key(key) for key in COLOR_KEYS} == set(FILE_COLORS)
    cfg, problems = config.parse('[colors.file_kinds]\nuntracked = { light = "#00aa00", dark = "#00ff00" }\n')
    assert problems == []
    assert cfg.color("file_kinds.untracked", dark) == ("#00ff00" if dark else "#00aa00")
    css = branch_css(cfg, dark)
    alpha = cfg.tint(dark)
    # The colored part of a row is its own padded box from the icon on (the tree's
    # indentation stays uncolored, owner 2026-12-08).
    assert f".{FILE_ROW} {{ padding: 2px 6px; }}" in css
    assert tier_alpha(alpha, Tier.TODO) > tier_alpha(alpha, Tier.DONE) > tier_alpha(alpha, Tier.REST) > 0
    for key in COLOR_KEYS:
        tier = Tier(key.split("-", 1)[0])
        color = cfg.color(f"file_kinds.{palette_key(key)}", dark)
        r, g, b = rgb(color)
        assert f".{file_css_class(key)} {{ background-color: rgba({r}, {g}, {b}, {tier_alpha(alpha, tier)});" in css
        assert f".{SWATCH}.{file_css_class(key)} {{ background-color: {color}; }}" in css
    strongest, _ = config.parse(f"[colors]\ntint = {config.TINT_MAX}\n")
    for key in COLOR_KEYS:
        tier = Tier(key.split("-", 1)[0])
        color = strongest.color(f"file_kinds.{palette_key(key)}", dark)
        assert theme_text_contrast(color, tier_alpha(strongest.tint(dark), tier), dark) >= MIN_CONTRAST, key


def test_defaults_of_2026_12_08(tmp_path: Path):
    """Owner's defaults (2026-12-08): the console open at every start and folders
    collapsed in every tree, so neither is remembered: the old keys are dropped when
    settings.json is read (they listed folder names of the user's repositories);
    every tree starts collapsed (no automatic expanding). "Show queries" starts off
    (owner, 2026-12-09: the actions got lost among the refresh queries)."""
    import json

    from gitcc.settings import Settings
    assert config.DEFAULTS["console.show_queries"] is False
    assert "console_expanded" not in SETTINGS_DEFAULTS and "expanded_folders" not in SETTINGS_DEFAULTS
    file = tmp_path / "settings.json"
    file.write_text(json.dumps({"expanded_folders": {"/r": ["secret-plans/"]}, "console_expanded": False,
                                "sidebar_shown": False, "future_key": 1}))
    settings = Settings(file)
    settings.save()
    saved = json.loads(file.read_text())
    assert "expanded_folders" not in saved and "console_expanded" not in saved
    assert saved["sidebar_shown"] is False and saved["future_key"] == 1  # the rest kept
    widgets = Path(layout.__file__).parent
    tree = (widgets / "change_tree_view.py").read_text(encoding="utf-8")
    assert "expand_new_folders" not in tree and "_expand_all_once" not in tree
    assert "    def reset(self) -> None:" in tree


@pytest.mark.parametrize("dark", [False, True])
def test_group_pills_by_what_they_have_to_sync(dark: bool):
    """The group's project pills (owner, 2026-12-08): red with commits to push, light
    blue with commits to pull, half and half on a diagonal with both, nothing when
    in sync; a warning pill keeps the warning color; the colors configurable
    ([colors.sync]) and the theme's text readable (4.5:1) on both tints."""
    from gitcc.widgets.branch_css import SYNC_ALPHA, sync_css_class
    from gitcc.widgets.summaries import ProjectSync
    assert ProjectSync("app", "↑2 ↓0", ahead=2).sync == "ahead"
    assert ProjectSync("app", "↑0 ↓3", behind=3).sync == "behind"
    assert ProjectSync("app", "↑2 ↓3", ahead=2, behind=3).sync == "both"
    assert ProjectSync("app", "↑0 ↓0").sync is None
    assert ProjectSync("app", "on develop", warning=True, ahead=1).sync is None
    cfg, problems = config.parse('[colors.sync]\nahead = { light = "#aa0000", dark = "#ff0000" }\n')
    assert problems == []
    css = branch_css(cfg, dark)
    r, g, b = rgb("#ff0000" if dark else "#aa0000")
    ahead = f"rgba({r}, {g}, {b}, {SYNC_ALPHA[dark]})"
    assert f".gitcc-pill.{sync_css_class('ahead')} {{ background-color: {ahead}; }}" in css
    assert f"linear-gradient(135deg, {ahead} 50%," in css
    defaults = config.Config()
    for kind in ("ahead", "behind"):
        color = defaults.color(f"sync.{kind}", dark)
        assert theme_text_contrast(color, SYNC_ALPHA[dark], dark) >= MIN_CONTRAST, kind


@pytest.mark.parametrize("dark", [False, True])
def test_delete_rows_colored_by_distance(dark: bool):
    """Delete branch… rows (owner, 2026-12-09): orange with commits only on the
    branch (also when it is behind too: the case to look at), green when it is the
    same commit, light blue when merged but the other has more; the remote branch
    row the same (in sync = green). The words stay; the colors configurable
    ([colors.distance]); the theme's text readable (4.5:1) on each tint."""
    from gitcc.git.models import DeletePlan
    from gitcc.widgets.branch_css import DISTANCES, SYNC_ALPHA, distance_css_class
    from gitcc.widgets import summaries
    assert summaries.distance_tone(2, 0) == summaries.distance_tone(2, 5) == "ahead"
    assert summaries.distance_tone(0, 0) == "merged"
    assert summaries.distance_tone(0, 3) == "behind"
    rows = summaries.distance_rows((("main", 0, 0), ("develop", 0, 4), ("release", 1, 1)))
    assert [css for _n, _w, css in rows] == [distance_css_class(t) for t in ("merged", "behind", "ahead")]
    assert rows[1][:2] == ("develop", "↑0 only here · ↓4 only there · fully merged")  # words kept
    assert summaries.distance_rows((("main", 0, 0),), "protected branch")[0][:2] == (
        "main: ↑0 only here · ↓0 only there · fully merged", "protected branch")
    tip = "a" * 40
    plan = DeletePlan("f", tip, "origin/f", (), False, False, upstream_oid=tip)
    assert summaries.upstream_row(plan) == ("origin/f: in sync", "remote branch", distance_css_class("merged"))
    ahead = DeletePlan("f", tip, "origin/f", (), False, False, upstream_oid="b" * 40, upstream_ahead=1)
    assert summaries.upstream_row(ahead)[2] == distance_css_class("ahead")
    cfg, problems = config.parse('[colors.distance]\nahead = { light = "#aa5500", dark = "#ffaa00" }\n')
    assert problems == []
    r, g, b = rgb("#ffaa00" if dark else "#aa5500")
    assert f"row.{distance_css_class('ahead')} {{ background-color: rgba({r}, {g}, {b}, {SYNC_ALPHA[dark]}); }}" \
        in branch_css(cfg, dark)
    defaults = config.Config()
    for tone in DISTANCES:
        color = defaults.color(f"distance.{tone}", dark)
        assert theme_text_contrast(color, SYNC_ALPHA[dark], dark) >= MIN_CONTRAST, tone


@pytest.mark.parametrize("dark", [False, True])
def test_author_colors(dark: bool):
    """Commit authors in their own color (owner, 2026-12-08): the same name always
    gets the same one (also after a restart: CRC-32, not Python's hash; spaces and
    case do not matter); 8 per mode, configurable ([colors.authors]); each made
    readable (4.5:1) wherever a name can stand, a tinted page and panel included,
    even at the strongest tint; no author color is a branch color."""
    from gitcc.widgets.branch_css import AUTHOR_COLORS, author_backgrounds, author_color, author_css_class
    assert author_css_class("Anna Rossi") == author_css_class(" anna rossi ") == author_css_class("Anna Rossi")
    assert author_css_class("Anna Rossi").startswith("gitcc-author-")
    assert len({author_css_class(n) for n in ("Anna", "Bob", "Carla", "Dario", "Elena", "Franco")}) > 1
    cfg = config.Config()
    assert len(cfg.authors(dark)) == AUTHOR_COLORS
    branch_colors = {cfg.color(kind.key, dark) for kind in BranchKind}
    assert not set(cfg.authors(dark)) & branch_colors
    strongest, _ = config.parse(f"[colors]\ntint = {config.TINT_MAX}\n")
    for settings in (cfg, strongest):
        for i in range(AUTHOR_COLORS):
            color = rgb(author_color(settings, dark, i))
            assert min(contrast(color, bg) for bg in author_backgrounds(settings, dark)) >= MIN_CONTRAST
    css = branch_css(cfg, dark)
    assert f".gitcc-author-0 {{ color: {author_color(cfg, dark, 0)}; }}" in css
    custom, problems = config.parse('[colors.authors]\nlight = ["#111111"]\n')
    assert problems  # exactly 8, else the default stays


@pytest.mark.parametrize("dark", [False, True])
def test_diff_colors(dark: bool):
    """The diff pane (owner, 2026-12-08): removed and added lines on a light tint
    of [colors.diff] (overridable, light and dark), changed words on a stronger
    one; the theme's text stays readable (4.5:1) on both, the word's tint counted
    on top of the line's."""
    from gitcc.widgets.branch_css import DIFF_ALPHA, diff_tints, word_alpha
    cfg, problems = config.parse('[colors.diff]\nadded = { light = "#00aa00", dark = "#00ff00" }\n')
    assert problems == []
    tints = diff_tints(cfg, dark)
    assert tints["added"] == ("#00ff00" if dark else "#00aa00", DIFF_ALPHA["line"][dark])
    assert tints["added-word"][1] == DIFF_ALPHA["word"][dark]
    assert set(tints) == {"added", "removed", "added-word", "removed-word"}
    defaults = config.Config()
    for kind in ("added", "removed"):
        color = defaults.color(f"diff.{kind}", dark)
        assert theme_text_contrast(color, DIFF_ALPHA["line"][dark], dark) >= MIN_CONTRAST, kind
        assert theme_text_contrast(color, word_alpha(dark), dark) >= MIN_CONTRAST, kind
