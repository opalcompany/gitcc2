"""Startup self-check: dependencies and versions, before the window is built.
See CLAUDE.md §4.14.

If something is missing or too old, one clear message names the component, the
version found, the version needed and the install command for this platform, and
gitcc exits, instead of failing later with a confusing error (e.g. a raw git error
from `merge-tree --write-tree` on Apple's Git, which is older than 2.40).

The message always goes to the terminal; it is also shown in a small GTK window
when GTK itself can be loaded. If libadwaita or GTK cannot be loaded at all, the
terminal is the only place for it.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass

from gitcc import system

MIN_GIT = (2, 40)
MIN_GTK = (4, 14)
MIN_ADW = (1, 5)

# (GI namespace, version, component name for messages, minimum shown to the user)
LIBRARIES = (
    ("Gtk", "4.0", "GTK", "4.14"),
    ("Adw", "1", "libadwaita", "1.5"),
    ("GtkSource", "5", "GtkSourceView", "5"),
)


@dataclass(frozen=True)
class Failure:
    component: str
    found: str  # e.g. "2.39.5", "not installed"
    needed: str  # e.g. "2.40 or newer"
    hint: str  # install command / advice for this platform

    def __str__(self) -> str:
        return f"{self.component}: found {self.found}, needed {self.needed}.\n    {self.hint}"


def _shown(version: tuple[int, ...]) -> str:
    return ".".join(str(n) for n in version)


def parse_git_version(text: str) -> tuple[int, ...] | None:
    """"git version 2.43.0" -> (2, 43, 0); also "git version 2.39.5 (Apple Git-154)"."""
    match = re.search(r"git version (\d+)\.(\d+)(?:\.(\d+))?", text)
    if not match:
        return None
    return tuple(int(n) for n in match.groups() if n is not None)


def check_git_version(text: str | None, system_name: str | None = None) -> Failure | None:
    """`text`: output of `git --version`, None if git could not be run."""
    needed = f"{_shown(MIN_GIT)} or newer"
    hint = system.install_hint("git", system_name)
    if text is None:
        return Failure("Git", "not installed (no git in PATH)", needed, hint)
    version = parse_git_version(text)
    if version is None:
        return Failure("Git", f"an unknown version ({text.strip()!r})", needed, hint)
    if version[:2] < MIN_GIT:
        return Failure("Git", _shown(version), needed, hint)
    return None


def check_library_versions(gtk: tuple[int, int], adw: tuple[int, int],
                           system_name: str | None = None) -> list[Failure]:
    """GTK and libadwaita versions as reported by their version functions."""
    failures = []
    for component, found, minimum in (("GTK", gtk, MIN_GTK), ("libadwaita", adw, MIN_ADW)):
        if found < minimum:
            failures.append(Failure(component, _shown(found), f"{_shown(minimum)} or newer",
                                    system.install_hint(component, system_name)))
    return failures


def git_version_output() -> str | None:
    """`git --version`, run like every other git call: argument list, no terminal,
    stdin from /dev/null, cleaned environment, git by its absolute path found in
    PATH's absolute folders only (system.find_git; security review 2026-12-14, (b)).
    None if git cannot be started."""
    try:
        from gitcc.git.runner import clean_environment
        env = clean_environment(os.environ)
    except ImportError:  # PyGObject missing: already reported; `git --version` is harmless
        env = {k: v for k, v in os.environ.items() if k != "PATH"}
        if path := system.absolute_path(os.environ.get("PATH", "")):
            env["PATH"] = path
    git = system.find_git(env.get("PATH", ""))
    if git is None:
        return None
    try:
        result = subprocess.run(
            [git, "--version"], capture_output=True, text=True, timeout=15,
            stdin=subprocess.DEVNULL, env={**env, "LC_ALL": "C"},
            **system.subprocess_options(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def load_libraries() -> tuple[list[Failure], bool]:
    """Select and load GTK 4, libadwaita 1 and GtkSourceView 5 (gi.require_version),
    then check their versions. Returns (failures, gtk_usable): with gtk_usable
    False no GTK window can show the message."""
    # macOS: Homebrew's typelibs found without the README's manual export
    # (owner, 2026-12-19: easier to try); before gi reads the variable.
    if (typelibs := system.homebrew_typelib_path()) is not None:
        os.environ["GI_TYPELIB_PATH"] = typelibs
    try:
        import gi
    except ImportError:
        return [Failure("PyGObject", "not installed", "3.50 or newer",
                        "Run `uv sync` in the project folder.")], False
    failures = []
    for namespace, version, component, minimum in LIBRARIES:
        try:
            gi.require_version(namespace, version)
        except ValueError:
            failures.append(Failure(component, "not installed", f"{minimum} or newer",
                                    system.install_hint(component)))
    if failures:
        gtk_usable = not any(f.component in ("GTK", "libadwaita") for f in failures)
        return failures, gtk_usable
    try:
        from gi.repository import Adw, Gtk, GtkSource  # noqa: F401
    except ImportError as exc:
        return [Failure("GTK libraries", f"a loading error ({exc})", "a working installation",
                        system.install_hint("libadwaita"))], False
    gtk = (Gtk.get_major_version(), Gtk.get_minor_version())
    adw = (Adw.get_major_version(), Adw.get_minor_version())
    return check_library_versions(gtk, adw), True


def run(git_output: Callable[[], str | None] = git_version_output) -> bool:
    """True when everything is fine; otherwise reports and returns False."""
    if system.platform() == system.OTHER:
        _report([Failure("Operating system", system.platform_name(), "Linux or macOS",
                         system.WINDOWS_HINT)], False)
        return False
    failures, gtk_usable = load_libraries()
    git = check_git_version(git_output())
    if git is not None:
        failures.append(git)
    if failures:
        _report(failures, gtk_usable)
        return False
    return True


# -- `gitcc --check` (owner, 2026-12-19: let others try gitcc on their system) -------
#
# Everything the start checks, printed without opening a window, so a tester can
# paste it: versions and the kind of system only, never a path, a user or a
# repository name.


def library_versions() -> list[tuple[str, str]]:
    """(component, version) of PyGObject and of the GTK libraries that load (after
    load_libraries selected them); a library that does not load is left out (its
    failure says why)."""
    try:
        import gi
    except ImportError:
        return []
    versions = [("PyGObject", getattr(gi, "__version__", "unknown"))]
    for namespace, version, component, _minimum in LIBRARIES:
        try:
            gi.require_version(namespace, version)
            module = _library(namespace)
        except (ValueError, ImportError):
            continue
        parts = [getattr(module, f"get_{part}_version", None) for part in ("major", "minor", "micro")]
        versions.append((component, ".".join(str(f()) for f in parts) if all(parts) else version))
    return versions


def _library(namespace: str):
    """The loaded GI module of LIBRARIES' `namespace` (plain imports: the source
    scans refuse dynamic ones)."""
    if namespace == "Gtk":
        from gi.repository import Gtk
        return Gtk
    if namespace == "Adw":
        from gi.repository import Adw
        return Adw
    from gi.repository import GtkSource
    return GtkSource


def report_lines(facts: list[tuple[str, str]], versions: list[tuple[str, str]],
                 failures: list[Failure]) -> list[str]:
    """The `--check` report: the facts ("System", "Display"…), each version with ✓
    or ✗, then every failure with its fix, then the verdict."""
    failed = {f.component for f in failures}
    lines = [f"{name}: {value}" for name, value in facts]
    lines += [f"{name}: {value} {'✗' if name in failed else '✓'}" for name, value in versions]
    if failures:
        lines += ["", "Missing or too old:"] + [f"• {f}" for f in failures]
    else:
        lines += ["", "Everything gitcc needs is there: start it with `uv run gitcc`."]
    return lines


def check_command(git_output: Callable[[], str | None] = git_version_output) -> int:
    """`gitcc --check`: print the report; 0 when gitcc can start, else 1."""
    from gitcc import VERSION

    facts = [("gitcc", VERSION), ("Python", sys.version.split()[0]),
             ("System", system.system_description()), ("Display", system.display_description())]
    if system.platform() == system.OTHER:
        failures = [Failure("Operating system", system.platform_name(), "Linux or macOS", system.WINDOWS_HINT)]
        print("\n".join(report_lines(facts, [], failures)))
        return 1
    failures, _gtk_usable = load_libraries()
    text = git_output()
    version = parse_git_version(text) if text else None
    versions = [("Git", _shown(version))] if version else []
    git = check_git_version(text)
    if git is not None:
        failures.append(git)
    print("\n".join(report_lines(facts, versions + library_versions(), failures)))
    return 1 if failures else 0


def _message(failures: list[Failure]) -> str:
    lines = "\n".join(f"• {f}" for f in failures)
    return f"gitcc cannot start: some components are missing or too old.\n\n{lines}"


def _report(failures: list[Failure], gtk_usable: bool) -> None:
    message = _message(failures)
    print(message, file=sys.stderr)
    if gtk_usable:
        try:
            _show_window(message)
        except Exception:  # noqa: BLE001 - the terminal message is already out
            pass


def _show_window(message: str) -> None:
    """A plain GTK window (no libadwaita API, which may be the problem)."""
    from gi.repository import Gio, Gtk

    if not Gtk.init_check():  # no display (e.g. ssh): the terminal message is enough
        return
    app = Gtk.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)

    def activate(app: Gtk.Application) -> None:
        window = Gtk.ApplicationWindow(application=app, title="gitcc cannot start",
                                       default_width=560)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=18,
                      margin_bottom=18, margin_start=18, margin_end=18)
        label = Gtk.Label(label=message, wrap=True, selectable=True, xalign=0)
        box.append(label)
        close = Gtk.Button(label="Close", halign=Gtk.Align.END)
        close.connect("clicked", lambda *_: window.close())
        box.append(close)
        window.set_child(box)
        window.present()

    app.connect("activate", activate)
    app.run([])
