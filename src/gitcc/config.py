"""User preferences in config.toml, in gitcc's data folder (datadir.py). See
CLAUDE.md §4.12.

The defaults live here (SCHEMA); the file only overrides them, so a missing file, a
partial file or a missing key is fine. Validation never raises: an invalid value
falls back to its default and an unknown key is ignored, and both are reported as
`Problem`s for the window to show.

Every module reads its preferences through `current()` at the moment it needs them,
so "Reload configuration" (`reload()`) applies without restarting. App-managed state
(window size, recent repositories, expanded folders) is in settings.py instead.

No GTK here: the tests run without a display.
"""

from __future__ import annotations

import json
import os
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gitcc import datadir

_COLOR = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})")
_REMOTE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")  # same rule as init_ops.check_remote_name
_BRANCH_FORBIDDEN = re.compile(r"[\s~^:?*\[\\]|\.\.|@\{|//")

Check = Callable[[Any], str | None]  # returns why the value is invalid, or None


def _color(value: Any) -> str | None:
    if isinstance(value, str) and _COLOR.fullmatch(value):
        return None
    return 'expected a color like "#1c71d8"'


COMMIT_MARKS = 8  # tab colors linking a commit across the two lists (M25)


def _commit_marks(value: Any) -> str | None:
    if isinstance(value, list) and len(value) == COMMIT_MARKS and all(_color(c) is None for c in value):
        return None
    return f'expected a list of {COMMIT_MARKS} colors like ["#1a5fb4", …]'


def _integer(minimum: int) -> Check:
    def check(value: Any) -> str | None:
        # bool is a subclass of int in Python, but `true` is not a number in TOML.
        if type(value) is not int:
            return "expected a whole number"
        if value < minimum:
            return f"must be at least {minimum}"
        return None

    return check


def _integer_range(minimum: int, maximum: int) -> Check:
    at_least = _integer(minimum)

    def check(value: Any) -> str | None:
        error = at_least(value)
        if error is None and value > maximum:
            return f"must be at most {maximum}"
        return error

    return check


def _boolean(value: Any) -> str | None:
    return None if isinstance(value, bool) else "expected true or false"


def _folder(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return "expected a folder path"
    if not Path(value).expanduser().is_absolute():
        return 'expected an absolute path or one starting with "~/"'
    return None


def _branch_name(value: Any) -> str | None:
    """A rough local check; the Init page still validates with git check-ref-format."""
    if (not isinstance(value, str) or not value or value.startswith(("-", "/", "."))
            or value.endswith(("/", ".", ".lock")) or _BRANCH_FORBIDDEN.search(value)):
        return "expected a branch name"
    return None


def _branch_names(value: Any) -> str | None:
    if isinstance(value, list) and all(_branch_name(name) is None for name in value):
        return None
    return 'expected a list of branch names like ["main", "develop"]'


def _remote_name(value: Any) -> str | None:
    if isinstance(value, str) and _REMOTE_NAME.fullmatch(value):
        return None
    return "expected a remote name (letters, digits, '.', '_' or '-')"


def _patterns(value: Any) -> str | None:
    if isinstance(value, list) and all(isinstance(p, str) and p.strip() for p in value):
        return None
    return 'expected a list of file name patterns like [".env", "*.pem"]'


# The only transport that can be enabled on top of https, ssh and local folders
# (CLAUDE.md §3): the unencrypted git:// daemon, sometimes used on a LAN.
EXTRA_PROTOCOLS = ("git",)


def _extra_protocols(value: Any) -> str | None:
    if not isinstance(value, list) or not all(isinstance(p, str) for p in value):
        return 'expected a list, e.g. [] or ["git"]'
    if "http" in value:
        return "plain http cannot be enabled (unencrypted): use https or SSH"
    if "https" in value:
        return "https is turned on in the app (\"https\" in the console bar), not here"
    unknown = [p for p in value if p not in EXTRA_PROTOCOLS]
    if unknown:
        return f'only "git" can be enabled, not {", ".join(json.dumps(p) for p in unknown)}'
    return None


# Palette for repository groups (CLAUDE.md §4.13): name -> color of the dot. Unlike
# the other options this table has free keys: the user adds, removes or recolors
# entries, and a table in the file replaces the whole default palette.
GROUP_PALETTE_KEY = "colors.groups"
FALLBACK_GROUP_COLOR = "slate"
DEFAULT_GROUP_PALETTE: dict[str, str] = {
    "blue": "#3584e4",
    "green": "#33d17a",
    "yellow": "#f6d32d",
    "orange": "#ff7800",
    "red": "#e01b24",
    "purple": "#9141ac",
    "brown": "#986a44",
    "slate": "#77767b",
}


def _parse_palette(value: Any, problems: list[Problem]) -> dict[str, str]:
    """Valid entries of a [colors.groups] table; invalid ones are reported and left
    out. Without any valid entry the default palette is used."""
    if not isinstance(value, dict):
        problems.append(Problem(GROUP_PALETTE_KEY, "expected a section with keys; using the defaults"))
        return dict(DEFAULT_GROUP_PALETTE)
    palette = {}
    for name, color in value.items():
        error = _color(color)
        if error:
            problems.append(Problem(f"{GROUP_PALETTE_KEY}.{name}", f"{error}; color left out"))
        else:
            palette[name] = color
    if not palette:
        problems.append(Problem(GROUP_PALETTE_KEY, "no valid colors; using the default palette"))
        return dict(DEFAULT_GROUP_PALETTE)
    return palette


def _palette_check(value: Any) -> str | None:
    """Only for SCHEMA's shape: the table is validated by _parse_palette."""
    return None


TINT_MAX = 15
DARK_TINT_FACTOR = 1.6  # dark backgrounds need more color to show the same tint

# Dotted key -> (default, check). The order is the order of the template below.
SCHEMA: dict[str, tuple[Any, Check]] = {
    # Percent of a branch, remote or group color behind what stands for it (milestone
    # 22); ×1.6 in dark mode. At most TINT_MAX, so the theme's text stays readable.
    "colors.tint": (10, _integer_range(0, TINT_MAX)),
    "colors.current.light": ("#1c8a8a", _color),
    "colors.current.dark": ("#5fd3cf", _color),
    "colors.local.light": ("#1c71d8", _color),
    "colors.local.dark": ("#78aeed", _color),
    "colors.remote.light": ("#813d9c", _color),
    "colors.remote.dark": ("#dc8add", _color),
    "colors.console.dim.light": ("#77767b", _color),
    "colors.console.dim.dark": ("#9a9996", _color),
    "colors.console.success.light": ("#1c7d48", _color),
    "colors.console.success.dark": ("#8ff0a4", _color),
    "colors.console.error.light": ("#c01c28", _color),
    "colors.console.error.dark": ("#ff7b63", _color),
    # Tabs of the commit lists (M25): at least 3:1 on the panels of their mode.
    "colors.commit_marks.light": (["#1a5fb4", "#c64600", "#2a7d46", "#a51d2d",
                                   "#613583", "#0e7c86", "#865e3c", "#b5359e"], _commit_marks),
    "colors.commit_marks.dark": (["#99c1f1", "#ffa348", "#57e389", "#ff8a80",
                                  "#c397d8", "#5fd3cf", "#cdab8f", "#f8e45c"], _commit_marks),
    # Commit authors (owner, 2026-12-08): the same color for the same name, in every
    # commit list; no teal, blue or purple (branches). Made readable on the panels
    # by branch_css.author_color.
    "colors.authors.light": (["#a51d2d", "#c64600", "#1f7a4d", "#865e3c",
                              "#b5359e", "#4f6d7a", "#6b7a00", "#8a6d00"], _commit_marks),
    "colors.authors.dark": (["#ff7b63", "#ffa348", "#57e389", "#cdab8f",
                             "#f08bdc", "#8fb0c0", "#c4d55c", "#f5c211"], _commit_marks),
    # Rows of the Commit and Files pages, warm to cool along the work (owner,
    # 2026-12-08): a tint behind each row, strong for the files still to work on,
    # calm once staged, faint for the rest; a square of it on the filter's
    # checkbox. No teal, blue or purple (branches, remotes).
    "colors.file_kinds.to_work_on.light": ("#e04f0b", _color),
    "colors.file_kinds.to_work_on.dark": ("#ff8a50", _color),
    "colors.file_kinds.untracked.light": ("#c88800", _color),
    "colors.file_kinds.untracked.dark": ("#f5c211", _color),
    "colors.file_kinds.conflicts.light": ("#a51d2d", _color),
    "colors.file_kinds.conflicts.dark": ("#ff7b63", _color),
    "colors.file_kinds.ready.light": ("#26a269", _color),
    "colors.file_kinds.ready.dark": ("#57e389", _color),
    "colors.file_kinds.unchanged.light": ("#865e3c", _color),
    "colors.file_kinds.unchanged.dark": ("#cdab8f", _color),
    "colors.file_kinds.ignored.light": ("#77767b", _color),
    "colors.file_kinds.ignored.dark": ("#9a9996", _color),
    # Ignored by info/exclude (exl) and by the global excludes file (exg): greys
    # beside ign's, lighter and darker (owner, 2026-12-19).
    "colors.file_kinds.excluded_local.light": ("#9a9996", _color),
    "colors.file_kinds.excluded_local.dark": ("#c0bfbc", _color),
    "colors.file_kinds.excluded_global.light": ("#5e5c64", _color),
    "colors.file_kinds.excluded_global.dark": ("#77767b", _color),
    "colors.file_kinds.removed.light": ("#4f6d7a", _color),
    "colors.file_kinds.removed.dark": ("#8fb0c0", _color),
    # The group's project pills (owner, 2026-12-08): a tint of `ahead` with commits
    # to push, of `behind` with commits to pull, half and half (diagonal) with both.
    "colors.sync.ahead.light": ("#e01b24", _color),
    "colors.sync.ahead.dark": ("#ff7b63", _color),
    "colors.sync.behind.light": ("#0f9bd7", _color),
    "colors.sync.behind.dark": ("#62c5f5", _color),
    # Delete branch… rows (owner, 2026-12-09): a branch against a protected branch or
    # its upstream: `merged` (same commit), `behind` (merged, the other has more),
    # `ahead` (commits only here).
    "colors.distance.merged.light": ("#26a269", _color),
    "colors.distance.merged.dark": ("#57e389", _color),
    "colors.distance.behind.light": ("#0f9bd7", _color),
    "colors.distance.behind.dark": ("#62c5f5", _color),
    "colors.distance.ahead.light": ("#e66100", _color),
    "colors.distance.ahead.dark": ("#ffa348", _color),
    # The diff pane (owner, 2026-12-08): a light tint behind removed and added
    # lines, a stronger one behind the words that changed (branch_css.DIFF_ALPHA).
    "colors.diff.added.light": ("#2ec27e", _color),
    "colors.diff.added.dark": ("#33d17a", _color),
    "colors.diff.removed.light": ("#e01b24", _color),
    "colors.diff.removed.dark": ("#ff7b63", _color),
    # The board behind the Pipelines page's overview cards (owner, 2026-12-22:
    # "a different background, black I'd suggest"); the cards are opaque on it.
    "colors.pipelines.board.light": ("#1e1e1e", _color),
    "colors.pipelines.board.dark": ("#000000", _color),
    GROUP_PALETTE_KEY: (DEFAULT_GROUP_PALETTE, _palette_check),
    "sidebar.width": (420, _integer_range(220, 600)),
    "fetch.warning_hours": (24, _integer(1)),
    "console.show_queries": (False, _boolean),  # owner, 2026-12-09: off, the actions stand out
    "console.max_records": (2000, _integer(1)),
    "console.history_max_mb": (5, _integer(1)),
    "console.history_keep_lines": (100, _integer(1)),
    "diff.max_chars": (2_000_000, _integer(1)),
    "repositories.recent_max": (10, _integer(1)),
    "repositories.projects_folder": ("~/Projects", _folder),
    "repositories.default_branch": ("main", _branch_name),
    "repositories.default_remote": ("origin", _remote_name),
    "repositories.idle_days": (90, _integer(1)),  # Repository page (M35, owner 2026-12-19)
    # A pipeline's Push step compares with an older fetch: fetch again first (M37).
    "pipelines.fetch_max_minutes": (15, _integer(1)),
    "safety.stale_lock_minutes": (10, _integer(0)),
    "safety.warn_sensitive": (True, _boolean),
    "safety.sensitive_patterns": ([
        ".env", ".env.*", "*.env",
        "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "*.ppk",
        "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore",
        "*.kdbx", ".netrc", ".npmrc", ".pypirc", ".git-credentials",
        "credentials.json", "*secret*", "*.tfstate",
    ], _patterns),
    # Merging into one of these always asks first (Branches page); never deleted.
    "safety.protected_branches": (["main", "master", "develop"], _branch_names),
    "security.extra_protocols": ([], _extra_protocols),
}

DEFAULTS: dict[str, Any] = {key: default for key, (default, _check) in SCHEMA.items()}

# Every table that may contain keys: "colors", "colors.console", "colors.console.dim", ...
_TABLES = {key.rsplit(".", i)[0] for key in SCHEMA for i in range(1, key.count(".") + 1)}

# Written on first start (plain text, so the comments survive). Must parse to DEFAULTS.
TEMPLATE = """\
# gitcc configuration. Edit, then use Menu → Reload configuration.
# Remove a line to go back to its default.

[colors]
tint = 10               # percent of a color behind what stands for a branch,
                        # remote or group, and behind the Commit and Push pages
                        # (0 = none, at most 15; ×1.6 in dark mode)

# Branch colors: one value per light/dark mode. gitcc derives the
# chip background (a light tint) and a readable text color from each one.
[colors.current]       # the branch you are on
light = "#1c8a8a"
dark  = "#5fd3cf"

[colors.local]          # other local branches
light = "#1c71d8"
dark  = "#78aeed"

[colors.remote]         # remote branches (origin/..., nas/...)
light = "#813d9c"
dark  = "#dc8add"

[colors.console]
dim     = { light = "#77767b", dark = "#9a9996" }
success = { light = "#1c7d48", dark = "#8ff0a4" }
error   = { light = "#c01c28", dark = "#ff7b63" }

# Colored tabs on the Branches page and in the explorer: the same color on
# the same commit in both lists. Exactly 8 colors per mode, used in turn.
[colors.commit_marks]
light = ["#1a5fb4", "#c64600", "#2a7d46", "#a51d2d", "#613583", "#0e7c86", "#865e3c", "#b5359e"]
dark  = ["#99c1f1", "#ffa348", "#57e389", "#ff8a80", "#c397d8", "#5fd3cf", "#cdab8f", "#f8e45c"]

# Commit authors in every commit list: the same color for the same name (darkened
# or lightened as needed to stay readable). Exactly 8 colors per mode.
[colors.authors]
light = ["#a51d2d", "#c64600", "#1f7a4d", "#865e3c", "#b5359e", "#4f6d7a", "#6b7a00", "#8a6d00"]
dark  = ["#ff7b63", "#ffa348", "#57e389", "#cdab8f", "#f08bdc", "#8fb0c0", "#c4d55c", "#f5c211"]

# Files on the Commit and Files pages, warm to cool along the work: a tint of the
# color (colors.tint) behind each row, strong while the file is still to work on,
# calm once staged, faint for the rest; and a square of it next to its checkbox.
[colors.file_kinds]
to_work_on = { light = "#e04f0b", dark = "#ff8a50" }  # M D not staged yet
untracked  = { light = "#c88800", dark = "#f5c211" }  # ? new, not tracked yet
conflicts  = { light = "#a51d2d", dark = "#ff7b63" }  # U
ready      = { light = "#26a269", dark = "#57e389" }  # M A D R staged: ready to commit
unchanged = { light = "#865e3c", dark = "#cdab8f" }   # =
excluded_local  = { light = "#9a9996", dark = "#c0bfbc" }   # exl .git/info/exclude
ignored   = { light = "#77767b", dark = "#9a9996" }   # ign .gitignore
excluded_global = { light = "#5e5c64", dark = "#77767b" }   # exg global excludes file
removed   = { light = "#4f6d7a", dark = "#8fb0c0" }   # × deleted earlier (Files page)

# The project pills of a linked group: a tint of `ahead` with commits to push,
# of `behind` with commits to pull, half and half (a diagonal) with both.
[colors.sync]
ahead  = { light = "#e01b24", dark = "#ff7b63" }
behind = { light = "#0f9bd7", dark = "#62c5f5" }

# Delete branch… rows: the branch against each protected branch and its remote
# branch. merged: the same commit; behind: merged, the other has more; ahead:
# commits only on the branch.
[colors.distance]
merged = { light = "#26a269", dark = "#57e389" }
behind = { light = "#0f9bd7", dark = "#62c5f5" }
ahead  = { light = "#e66100", dark = "#ffa348" }

# The diff pane: a light tint of these behind removed and added lines, a
# stronger one behind the words that changed.
[colors.diff]
added   = { light = "#2ec27e", dark = "#33d17a" }
removed = { light = "#e01b24", dark = "#ff7b63" }

# The overview of the Pipelines page: the board behind its cards.
[colors.pipelines]
board = { light = "#1e1e1e", dark = "#000000" }

# Palette for repository groups: name = color of the dot.
# Groups refer to these names; add, remove or recolor entries freely.
[colors.groups]
blue   = "#3584e4"
green  = "#33d17a"
yellow = "#f6d32d"
orange = "#ff7800"
red    = "#e01b24"
purple = "#9141ac"
brown  = "#986a44"
slate  = "#77767b"

[sidebar]
width = 420             # width of the repositories sidebar in px (220–600); in a
                        # window too narrow for it and the pages it opens as an overlay

[fetch]
warning_hours = 24     # "fetched … ago" turns into a warning after this

[console]
show_queries       = false   # initial state of "Show queries" (queries are
                             # still recorded, only hidden)
max_records        = 2000    # commands kept in the console view
history_max_mb     = 5       # rotate history.jsonl above this size
history_keep_lines = 100     # first and last output lines saved per command

[diff]
max_chars = 2000000     # larger diffs show a placeholder instead

[repositories]
recent_max      = 10
projects_folder = "~/Projects"  # default folder for Clone and New repository
default_branch  = "main"        # used when git's init.defaultBranch is unset
default_remote  = "origin"
idle_days       = 90            # Repository page: a branch without commits for longer is "idle"

[pipelines]
fetch_max_minutes = 15    # a Push step compared with an older fetch asks to fetch again first

[safety]
stale_lock_minutes = 10   # when to mention that a lock file may be left over
warn_sensitive     = true # warn before staging a folder with files that may hold secrets
sensitive_patterns = [
  ".env", ".env.*", "*.env",
  "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "*.ppk",
  "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore",
  "*.kdbx", ".netrc", ".npmrc", ".pypirc", ".git-credentials",
  "credentials.json", "*secret*", "*.tfstate",
]
protected_branches = ["main", "master", "develop"]  # merging into them always asks;
                                                    # they are never deleted from gitcc

[security]
extra_protocols = []      # only accepted value: "git" (unencrypted git:// daemon on a LAN);
                          # https is turned on in the app: "https" in the console bar
"""


@dataclass(frozen=True)
class Problem:
    key: str  # dotted key, or "config.toml" for the whole file
    message: str

    def __str__(self) -> str:
        return f"{self.key}: {self.message}"


class Config:
    """Validated values, every key of SCHEMA present."""

    def __init__(self, values: dict[str, Any] | None = None):
        self._values = dict(DEFAULTS)
        self._values.update(values or {})

    def __getitem__(self, key: str) -> Any:
        return self._values[key]

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Config) and self._values == other._values

    def color(self, name: str, dark: bool) -> str:
        """`name`: "current", "local", "remote", "console.dim", "file_kinds.untracked", ..."""
        return self._values[f"colors.{name}.{'dark' if dark else 'light'}"]

    def tint(self, dark: bool) -> float:
        """Alpha (0–1) of a color used as a tinted surface, for the light/dark mode."""
        percent = self._values["colors.tint"] * (DARK_TINT_FACTOR if dark else 1)
        return round(percent / 100, 3)

    def authors(self, dark: bool) -> list[str]:
        """The author colors of the commit lists for the mode (owner, 2026-12-08)."""
        return list(self._values[f"colors.authors.{'dark' if dark else 'light'}"])

    def commit_marks(self, dark: bool) -> list[str]:
        """The COMMIT_MARKS tab colors of the commit lists (M25) for the mode."""
        return list(self._values[f"colors.commit_marks.{'dark' if dark else 'light'}"])

    def group_palette(self) -> dict[str, str]:
        """Repository group palette: name -> "#rrggbb", in the order of the file."""
        return dict(self._values[GROUP_PALETTE_KEY])

    def group_color(self, name: str) -> str:
        """Color of a palette name; an unknown name gets `slate` (or its default)."""
        palette = self._values[GROUP_PALETTE_KEY]
        return palette.get(name) or palette.get(FALLBACK_GROUP_COLOR) \
            or DEFAULT_GROUP_PALETTE[FALLBACK_GROUP_COLOR]

    def projects_folder(self) -> Path:
        return Path(self._values["repositories.projects_folder"]).expanduser()

    def sensitive_patterns(self) -> tuple[str, ...] | None:
        """The sensitive files patterns while the check is on (`safety.warn_sensitive`),
        else None: the folder staging, push and Push page checks read it here, so they
        can never disagree (CLAUDE.md §4.4, §4.5)."""
        if not self._values["safety.warn_sensitive"]:
            return None
        return tuple(self._values["safety.sensitive_patterns"])


def config_path() -> Path:
    """In gitcc's data folder (datadir.py), never in ~/.config."""
    return datadir.path("config.toml")


def _shown(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)  # TOML-like: "text", 24, true


def _walk(table: dict, prefix: str, values: dict[str, Any], problems: list[Problem]) -> None:
    for name, value in table.items():
        key = f"{prefix}{name}"
        if key == GROUP_PALETTE_KEY:
            values[key] = _parse_palette(value, problems)
        elif key in SCHEMA:
            default, check = SCHEMA[key]
            error = check(value)
            if error:
                problems.append(Problem(key, f"{error}; using the default {_shown(default)}"))
            else:
                values[key] = value
        elif key in _TABLES:
            if isinstance(value, dict):
                _walk(value, f"{key}.", values, problems)
            else:
                problems.append(Problem(key, "expected a section with keys; using the defaults"))
        else:
            problems.append(Problem(key, "unknown key (a typo?), ignored"))


def parse(text: str) -> tuple[Config, list[Problem]]:
    """Never raises: invalid values fall back to their defaults and are reported."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        return Config(), [Problem("config.toml", f"not valid TOML ({exc}); using all defaults")]
    values: dict[str, Any] = {}
    problems: list[Problem] = []
    _walk(data, "", values, problems)
    return Config(values), problems


def load(path: Path) -> tuple[Config, list[Problem]]:
    """A missing file means all defaults, without a problem."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Config(), []
    except (OSError, UnicodeDecodeError) as exc:
        return Config(), [Problem("config.toml", f"cannot be read ({exc}); using all defaults")]
    return parse(text)


def write_template(path: Path) -> bool:
    """Write the commented template if there is no file yet (never overwrites).
    Returns True if it was written."""
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # 0600: only the user reads it (O_EXCL: never overwrites).
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(TEMPLATE)
    except FileExistsError:
        return False
    except OSError as exc:
        print(f"gitcc: cannot write {path}: {exc}")
        return False
    return True


_current = Config()


def current() -> Config:
    """The configuration in effect (defaults until `reload()` is called)."""
    return _current


def set_current(config: Config) -> None:
    global _current
    _current = config


def reload(path: Path | None = None) -> list[Problem]:
    """Load the file into `current()`; returns the problems found."""
    config, problems = load(path or config_path())
    set_current(config)
    return problems
