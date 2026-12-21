"""Platform layer: every OS-specific decision of gitcc lives here. See CLAUDE.md §4.14.

(Not called platform.py, which would shadow the standard library module.)

Supported: Linux (primary: Ubuntu 24.04+) and macOS (Homebrew). Windows only
through WSL (Linux; owner, 2026-12-19): the process-safety rules of CLAUDE.md §3
rely on POSIX sessions and process groups.
The rest of the app never checks the operating system itself.

Covers:
- starting git in its own session and terminating its whole process group; git
  found by its absolute path, PATH reduced to its absolute folders;
- opening files and folders with GTK's launchers (never xdg-open / open processes);
- OS-specific hints: GVFS paths on Linux, /Volumes on macOS, install commands.

GTK is imported lazily, inside the launcher functions: the git layer imports this
module, and the tests run without a display (and without gi.require_version).
"""

from __future__ import annotations

import os
import platform as _platform
import re
import shutil
import signal
import sys
from collections.abc import Callable
from pathlib import Path

MACOS = "macos"
LINUX = "linux"
OTHER = "other"


def platform() -> str:
    """MACOS, LINUX or OTHER (unsupported, e.g. Windows)."""
    if sys.platform == "darwin":
        return MACOS
    if sys.platform.startswith("linux"):
        return LINUX
    return OTHER


def platform_name() -> str:
    """The system's own name, for messages ("linux", "darwin", "win32")."""
    return sys.platform


# ---------------------------------------------------------------------------
# Processes (same POSIX code on Linux and macOS)
# ---------------------------------------------------------------------------


def subprocess_options() -> dict[str, object]:
    """Extra options for starting git: its own session, so it has no controlling
    terminal (ssh can never wait for a hidden prompt) and its helpers (ssh,
    index-pack) share its process group."""
    return {"start_new_session": True}


def terminate_process_group(pid: int) -> None:
    """Stop git and everything it started (Cancel). Nothing to do if they have
    exited already: Linux reports ESRCH; macOS may report EPERM when only zombies
    are left in the group."""
    try:
        os.killpg(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass


def absolute_path(value: str) -> str:
    """PATH with only its absolute folders (security review 2026-12-14, (b)). An
    empty entry (`PATH=$PATH:`) or a relative one ("bin", "~/bin" unexpanded) means
    the current folder or a folder under it: git runs with the repository's root
    as current folder, so a file called `git` (or `ssh`, which git starts) in a
    cloned repository would run instead of the real one."""
    return os.pathsep.join(p for p in value.split(os.pathsep) if p and os.path.isabs(p))


def find_git(path_value: str) -> str | None:
    """The absolute path of the `git` gitcc starts, searched only in the absolute
    folders of `path_value` (PATH); None when there is none. Never relative to the
    current folder (shutil.which with an empty path finds nothing)."""
    found = shutil.which("git", path=absolute_path(path_value))
    return found if found is not None and os.path.isabs(found) else None


# ---------------------------------------------------------------------------
# Opening files and folders (GTK launchers; portal on Linux, Finder on macOS)
# ---------------------------------------------------------------------------


def open_path(parent, path: Path, on_error: Callable[[str], None] | None = None) -> None:
    """Open a file with its default application, or a folder in the file manager."""
    from gi.repository import Gio, GLib, Gtk

    launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(str(path)))

    def done(launcher, result) -> None:
        try:
            launcher.launch_finish(result)
        except GLib.Error as exc:
            if on_error is not None:
                on_error(f"Cannot open {path}: {exc.message}")

    launcher.launch(parent, None, done)


def show_in_folder(parent, path: Path, on_error: Callable[[str], None] | None = None) -> None:
    """Open the folder that contains `path`, with `path` selected where supported."""
    from gi.repository import Gio, GLib, Gtk

    launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(str(path)))

    def done(launcher, result) -> None:
        try:
            launcher.open_containing_folder_finish(result)
        except GLib.Error as exc:
            if on_error is not None:
                on_error(f"Cannot show {path}: {exc.message}")

    launcher.open_containing_folder(parent, None, done)


# ---------------------------------------------------------------------------
# Hints
# ---------------------------------------------------------------------------


def is_gvfs(path: Path) -> bool:
    """GVFS mounts (/run/user/<uid>/gvfs/...) are slow and unreliable for Git."""
    text = str(path)
    return "/gvfs/" in text or "/.gvfs/" in text


def network_path_warning(path: Path, system: str | None = None, wsl: bool | None = None) -> str | None:
    """A warning for a new repository on a path that is probably a network share,
    or (WSL) on a Windows drive."""
    system = system or platform()
    if system == LINUX and on_windows_drive(path, wsl):
        return WINDOWS_DRIVE_REPOSITORY
    if system == LINUX and is_gvfs(path):
        return ("This is a GVFS path: Git on GVFS can be slow or unreliable. "
                "A real mount (NFS/CIFS, e.g. under /mnt) works better.")
    if system == MACOS and str(path).startswith("/Volumes/"):
        return ("This folder is under /Volumes: if it is a network share, make sure it is "
                "mounted whenever you push to it or clone from it.")
    return None


def is_wsl(proc_version: str | None = None) -> bool:
    """Linux inside Windows' WSL (owner, 2026-12-19: Windows users try gitcc there):
    the kernel's version string names Microsoft."""
    if proc_version is None:
        if platform() != LINUX:
            return False
        try:
            proc_version = Path("/proc/version").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
    return "microsoft" in proc_version.lower()


_WINDOWS_DRIVE = re.compile(r"/mnt/[A-Za-z](/|$)")


def on_windows_drive(path: Path, wsl: bool | None = None) -> bool:
    """In WSL, a folder of a Windows drive (/mnt/c/…): Git is slow there and file
    permissions (gitcc's private 0600 files) are not kept."""
    wsl = is_wsl() if wsl is None else wsl
    return wsl and _WINDOWS_DRIVE.match(str(path)) is not None


WINDOWS_DRIVE_REPOSITORY = ("This repository is on a Windows drive (/mnt/…): Git is much slower there. "
                            "Keep repositories in your WSL home folder (~/…); Windows still reaches "
                            "them in File Explorer under Linux.")
WINDOWS_DRIVE_DATA = ("is on a Windows drive (/mnt/…), which does not keep file permissions: "
                      "gitcc's files there are not private. Choose a folder in your WSL home folder "
                      "with \"Data folder\" in the console bar.")


def homebrew_typelib_path(env: dict[str, str] | None = None, system: str | None = None,
                          exists: Callable[[str], bool] = os.path.isdir) -> str | None:
    """macOS: Homebrew's GObject typelib folder, for GI_TYPELIB_PATH when it is not
    set (the README's manual `export`, done for the user). Only folders are looked
    at; `brew` is never started (CLAUDE.md §3: gitcc starts only git). Apple
    silicon first, then Intel."""
    env = os.environ if env is None else env
    if (system or platform()) != MACOS or env.get("GI_TYPELIB_PATH"):
        return None
    for prefix in ("/opt/homebrew", "/usr/local"):
        folder = f"{prefix}/lib/girepository-1.0"
        if exists(folder):
            return folder
    return None


def system_description(os_release: dict[str, str] | None = None, wsl: bool | None = None) -> str:
    """For `gitcc --check`: "Ubuntu 24.04.1 LTS (WSL)", "macOS 14.5"; no names or
    paths of the user."""
    if platform() == MACOS:
        return f"macOS {_platform.mac_ver()[0] or '(unknown version)'}"
    if platform() == LINUX:
        values = _os_release() if os_release is None else os_release
        name = values.get("PRETTY_NAME") or values.get("NAME") or "Linux"
        return f"{name} (WSL)" if (is_wsl() if wsl is None else wsl) else name
    return platform_name()


def display_description(env: dict[str, str] | None = None) -> str:
    """For `gitcc --check`: how a window would open (Wayland, X11, macOS's own), or
    that it cannot (no display: an ssh session, or WSL without WSLg)."""
    env = os.environ if env is None else env
    if platform() == MACOS:
        return "macOS"
    if env.get("WAYLAND_DISPLAY"):
        return "Wayland"
    if env.get("DISPLAY"):
        return "X11"
    return "none: no window can open here (an ssh session, or WSL without WSLg: Windows 11 has it)"


def _os_release(text: str | None = None) -> dict[str, str]:
    if text is None:
        try:
            text = Path("/etc/os-release").read_text(encoding="utf-8")
        except OSError:
            return {}
    values = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            values[key.strip()] = value.strip().strip('"')
    return values


def _linux_family(os_release: dict[str, str]) -> str:
    ids = {os_release.get("ID", ""), *os_release.get("ID_LIKE", "").split()}
    if ids & {"ubuntu", "debian"}:
        return "debian"
    if ids & {"fedora", "rhel", "centos"}:
        return "fedora"
    return "other"


# Component -> package names per family; None: not packaged that way.
_PACKAGES = {
    "git": {"debian": "git", "fedora": "git", "brew": "git"},
    "GTK": {"debian": "gir1.2-gtk-4.0", "fedora": "gtk4", "brew": "gtk4"},
    "libadwaita": {"debian": "gir1.2-adw-1", "fedora": "libadwaita", "brew": "libadwaita"},
    "GtkSourceView": {"debian": "gir1.2-gtksource-5", "fedora": "gtksourceview5", "brew": "gtksourceview5"},
}


def install_hint(component: str, system: str | None = None, os_release: dict[str, str] | None = None) -> str:
    """How to install or update `component` ("git", "GTK", "libadwaita",
    "GtkSourceView") on this platform."""
    system = system or platform()
    packages = _PACKAGES[component]
    if system == MACOS:
        hint = f"brew install {packages['brew']}"
        if component == "git":
            hint += (". The Git shipped by Apple is older than 2.40: make sure Homebrew's "
                     'Git comes first in PATH (export PATH="$(brew --prefix)/bin:$PATH").')
        else:
            hint += ('. If it is installed but not found, set '
                     'GI_TYPELIB_PATH="$(brew --prefix)/lib/girepository-1.0".')
        return hint
    if system == LINUX:
        family = _linux_family(_os_release() if os_release is None else os_release)
        if family == "debian":
            return f"sudo apt install {packages['debian']}"
        if family == "fedora":
            return f"sudo dnf install {packages['fedora']}"
        return (f"Install {component} with your distribution's package manager "
                f"(Fedora: {packages['fedora']}, Debian/Ubuntu: {packages['debian']}).")
    return WINDOWS_HINT


WINDOWS_HINT = ("This operating system is not supported directly. On Windows, run gitcc "
                "inside WSL (Ubuntu): see \"Windows (WSL)\" in the README.")


def primary_key_label() -> str:
    """How the <Primary> modifier is written in tooltips: Ctrl, or ⌘ on macOS."""
    return "⌘" if platform() == MACOS else "Ctrl"
