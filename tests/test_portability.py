"""Portability (CLAUDE.md §4.14): platform layer, startup self-check, and checks on
the sources themselves (no OS checks outside system.py, <Primary> shortcuts).
No display needed; nothing here is specific to Linux or macOS."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from gitcc import selfcheck, system

SRC = Path(__file__).resolve().parent.parent / "src" / "gitcc"
UBUNTU = {"ID": "ubuntu", "ID_LIKE": "debian"}
FEDORA = {"ID": "fedora"}


# -- platform layer --------------------------------------------------------------


def test_terminate_process_group_stops_the_process():
    """Cancel kills git's whole process group (started in its own session); on a
    process that has already exited it does nothing (Linux: ESRCH, macOS: EPERM)."""
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                            stdin=subprocess.DEVNULL, **system.subprocess_options())
    system.terminate_process_group(proc.pid)
    assert proc.wait(timeout=10) != 0
    system.terminate_process_group(proc.pid)  # gone already: no error


def test_network_path_warning_per_platform():
    """GVFS paths warn on Linux; /Volumes paths get a mount reminder on macOS;
    ordinary paths get nothing."""
    gvfs = Path("/run/user/1000/gvfs/smb-share:server=nas,share=git/notes.git")
    assert "GVFS" in system.network_path_warning(gvfs, system.LINUX)
    assert system.network_path_warning(Path("/mnt/nas/notes.git"), system.LINUX) is None
    assert "/Volumes" in system.network_path_warning(Path("/Volumes/nas/notes.git"), system.MACOS)
    assert system.network_path_warning(Path("/Users/me/notes.git"), system.MACOS) is None


def test_install_hints():
    """The message names the install command for the platform: apt on Ubuntu, dnf
    on Fedora, Homebrew on macOS (with the PATH advice for Apple's old Git)."""
    assert system.install_hint("git", system.LINUX, UBUNTU) == "sudo apt install git"
    assert system.install_hint("libadwaita", system.LINUX, FEDORA) == "sudo dnf install libadwaita"
    assert "package manager" in system.install_hint("GTK", system.LINUX, {"ID": "arch"})
    mac = system.install_hint("git", system.MACOS)
    assert mac.startswith("brew install git") and "PATH" in mac
    assert system.install_hint("GtkSourceView", system.MACOS).startswith("brew install gtksourceview5")


# -- self-check ---------------------------------------------------------------------


def test_parse_git_version():
    """Plain, Apple and two-part version strings."""
    assert selfcheck.parse_git_version("git version 2.43.0\n") == (2, 43, 0)
    assert selfcheck.parse_git_version("git version 2.39.5 (Apple Git-154)") == (2, 39, 5)
    assert selfcheck.parse_git_version("git version 2.40") == (2, 40)
    assert selfcheck.parse_git_version("something else") is None


def test_git_version_check():
    """Apple's Git (older than 2.40) is refused with the version found, the version
    needed and the Homebrew command; a missing git is reported too."""
    failure = selfcheck.check_git_version("git version 2.39.5 (Apple Git-154)", system.MACOS)
    assert failure is not None and failure.found == "2.39.5" and "2.40" in failure.needed
    assert "brew install git" in str(failure)
    assert selfcheck.check_git_version("git version 2.40.1", system.MACOS) is None
    assert selfcheck.check_git_version("git version 2.43.0", system.LINUX) is None
    missing = selfcheck.check_git_version(None, system.LINUX)
    assert missing is not None and "not installed" in missing.found


def test_library_version_check():
    """GTK older than 4.14 or libadwaita older than 1.5 are named with both
    versions; the minimum versions pass."""
    failures = selfcheck.check_library_versions((4, 12), (1, 4), system.LINUX)
    assert [(f.component, f.found) for f in failures] == [("GTK", "4.12"), ("libadwaita", "1.4")]
    assert selfcheck.check_library_versions((4, 14), (1, 5), system.LINUX) == []


def test_selfcheck_run_reports_and_stops(monkeypatch, capsys):
    """With a too old git, run() returns False and prints one message naming the
    component, both versions and the install command (no window in tests)."""
    shown = []
    monkeypatch.setattr(selfcheck, "load_libraries", lambda: ([], True))
    monkeypatch.setattr(selfcheck, "_show_window", shown.append)
    assert not selfcheck.run(lambda: "git version 2.39.5 (Apple Git-154)")
    err = capsys.readouterr().err
    assert "Git: found 2.39.5, needed 2.40 or newer" in err
    assert shown and "2.39.5" in shown[0]
    assert selfcheck.run(lambda: "git version 2.43.0")


def test_wsl_is_recognized_and_windows_drives_warned():
    """Windows users try gitcc inside WSL (owner, 2026-12-19): WSL is recognized by
    the kernel's version string; a repository or the data folder on a Windows drive
    (/mnt/c/…) is warned about (slow, and gitcc's private files would not stay
    private there); outside WSL, /mnt/<letter> is just a folder (no warning)."""
    wsl = "Linux version 5.15.153.1-microsoft-standard-WSL2 (root@1c602f52c2e4) (gcc ...)"
    assert system.is_wsl(wsl) and system.is_wsl(wsl.replace("microsoft", "Microsoft"))
    assert not system.is_wsl("Linux version 6.8.0-49-generic (buildd@lcy02-amd64-103) (gcc ...)")
    assert system.on_windows_drive(Path("/mnt/c/Users/me/code/app"), wsl=True)
    assert system.on_windows_drive(Path("/mnt/d"), wsl=True)
    assert not system.on_windows_drive(Path("/mnt/nas/repos/app"), wsl=True)
    assert not system.on_windows_drive(Path("/home/me/app"), wsl=True)
    assert not system.on_windows_drive(Path("/mnt/c/Users/me/code/app"), wsl=False)
    warning = system.network_path_warning(Path("/mnt/c/code/app.git"), system.LINUX, wsl=True)
    assert warning == system.WINDOWS_DRIVE_REPOSITORY and "slower" in warning
    assert system.network_path_warning(Path("/mnt/c/code/app.git"), system.LINUX, wsl=False) is None
    assert "not private" in system.WINDOWS_DRIVE_DATA
    assert "WSL" in system.install_hint("git", system.OTHER)


def test_homebrew_typelibs_found_without_export():
    """On macOS the README's manual GI_TYPELIB_PATH export is done for the user:
    Homebrew's typelib folder (Apple silicon first, then Intel) when the variable
    is not set; a value the user set wins; other systems are left alone. Only
    folders are looked at (`brew` would be a program other than git, §3)."""
    def only(*folders):
        return lambda folder: folder in folders

    arm, intel = "/opt/homebrew/lib/girepository-1.0", "/usr/local/lib/girepository-1.0"
    assert system.homebrew_typelib_path({}, system.MACOS, only(arm, intel)) == arm
    assert system.homebrew_typelib_path({}, system.MACOS, only(intel)) == intel
    assert system.homebrew_typelib_path({}, system.MACOS, only()) is None
    assert system.homebrew_typelib_path({"GI_TYPELIB_PATH": "/x"}, system.MACOS, only(arm)) is None
    assert system.homebrew_typelib_path({}, system.LINUX, only(arm)) is None
    # Never started: no argument list beginning with brew anywhere (the install
    # hints' table and texts may name it).
    started = re.compile(r"\[\s*[\"']brew[\"']\s*,")
    assert [p.name for p in _sources() if started.search(p.read_text(encoding="utf-8"))] == []


def test_check_command_reports_without_a_window(monkeypatch, capsys):
    """`gitcc --check` (owner, 2026-12-19: someone trying gitcc pastes it): every
    version with ✓ or ✗, what is missing with its fix, the verdict, exit code 1 when
    gitcc cannot start; facts are versions and kinds of system only: no user name,
    home folder or path in the report."""
    import os
    monkeypatch.setattr(selfcheck, "load_libraries", lambda: ([], True))
    monkeypatch.setattr(selfcheck, "library_versions", lambda: [("PyGObject", "3.50.0"), ("GTK", "4.14.2")])
    assert selfcheck.check_command(lambda: "git version 2.43.0\n") == 0
    out = capsys.readouterr().out
    assert "Git: 2.43.0 ✓" in out and "GTK: 4.14.2 ✓" in out and "Everything gitcc needs is there" in out
    assert out.startswith("gitcc: ") and "\nPython: " in out and "\nSystem: " in out and "\nDisplay: " in out
    assert os.path.expanduser("~") not in out and str(Path.cwd()) not in out
    assert selfcheck.check_command(lambda: "git version 2.39.5 (Apple Git-154)") == 1
    out = capsys.readouterr().out
    assert "Git: 2.39.5 ✗" in out and "Missing or too old:" in out and "needed 2.40 or newer" in out
    assert selfcheck.check_command(lambda: None) == 1
    assert "Git: found not installed" in capsys.readouterr().out
    lines = selfcheck.report_lines([("gitcc", "0.1.0")], [("GTK", "4.12.0")],
                                   [selfcheck.Failure("GTK", "4.12.0", "4.14 or newer", "sudo apt install x")])
    assert lines[:2] == ["gitcc: 0.1.0", "GTK: 4.12.0 ✗"] and lines[-1].startswith("• GTK: found 4.12.0")


def test_check_is_an_option_of_the_entry_point():
    """`--check` is read before GTK starts (Gtk.Application would refuse an option
    it does not know); anything else still opens the window as before."""
    source = (SRC / "__init__.py").read_text(encoding="utf-8")
    assert 'sys.argv[1:] == ["--check"]' in source and "selfcheck.check_command()" in source
    assert source.index("--check") < source.index("selfcheck.run()")


def test_display_and_system_descriptions():
    """The report says how a window would open, and says plainly when none can (an
    ssh session, WSL without WSLg); the system's name comes from os-release, marked
    (WSL) inside WSL."""
    if system.platform() == system.LINUX:
        assert system.display_description({"WAYLAND_DISPLAY": "wayland-0"}) == "Wayland"
        assert system.display_description({"DISPLAY": ":0"}) == "X11"
        assert system.display_description({}).startswith("none: no window can open here")
        ubuntu = {"PRETTY_NAME": "Ubuntu 24.04.1 LTS", "ID": "ubuntu"}
        assert system.system_description(ubuntu, wsl=True) == "Ubuntu 24.04.1 LTS (WSL)"
        assert system.system_description(ubuntu, wsl=False) == "Ubuntu 24.04.1 LTS"


def test_real_git_is_new_enough():
    """The git the tests (and gitcc) run is the one the self-check accepts; on a
    Mac this fails if Apple's Git comes first in PATH."""
    assert selfcheck.check_git_version(selfcheck.git_version_output()) is None


# -- the sources themselves -------------------------------------------------------------


def _sources() -> list[Path]:
    return sorted(SRC.rglob("*.py"))


def test_no_os_checks_outside_system_py():
    """Acceptance check (CLAUDE.md §8): only system.py decides by operating system."""
    pattern = re.compile(r"sys\.platform|platform\.system\(|os\.name\b|os\.uname\(|darwin|win32")
    offenders = [str(p.relative_to(SRC)) for p in _sources()
                 if p.name != "system.py" and pattern.search(p.read_text(encoding="utf-8"))]
    assert offenders == []


def test_shortcuts_use_primary():
    """Acceptance check (CLAUDE.md §8): shortcuts use <Primary> (Ctrl on Linux,
    ⌘ on macOS), never a hard-coded <Control>."""
    offenders = [str(p.relative_to(SRC)) for p in _sources()
                 if "<Control>" in p.read_text(encoding="utf-8")]
    assert offenders == []


def test_no_external_openers():
    """Files and folders open through GTK's launchers in system.py, never through
    xdg-open / open processes; nothing outside system.py starts them."""
    pattern = re.compile(r"xdg-open|\[\s*[\"']open[\"']|FileLauncher|UriLauncher")
    offenders = [str(p.relative_to(SRC)) for p in _sources()
                 if p.name != "system.py" and pattern.search(p.read_text(encoding="utf-8"))]
    assert offenders == []
