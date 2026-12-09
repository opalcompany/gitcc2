"""Ignore… dialog: shows exactly which line will be written to which file.
See CLAUDE.md §4.4.

What: this folder / this file, every folder / everything with its name, anywhere
(owner, 2026-12-08), all files with the same extension.
Where: .gitignore at the repository root (shared, committed) or .git/info/exclude
(only for me). For tracked files it offers "Also stop tracking". The dialog only
collects the choice; the window writes the line and runs git.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from gi.repository import Adw, GLib, Gtk, Pango

from gitcc.git.ignore import IgnoreWhat, ignore_choices, ignore_line
from gitcc.widgets import dialogs


STOP_TRACKING_LABEL = ("Also stop tracking (the files stay on your disk; when others pull this commit, "
                       "Git removes them from theirs)")


def _radio(label: str, group: Gtk.CheckButton | None) -> Gtk.CheckButton:
    button = Gtk.CheckButton(group=group)
    text = Gtk.Label(label=label, xalign=0, wrap=True, use_markup=True)
    button.set_child(text)
    return button


def _heading(text: str) -> Gtk.Label:
    label = Gtk.Label(label=text, xalign=0)
    label.add_css_class("heading")
    return label


def _shown(file: Path, root: Path) -> str:
    try:
        return str(file.relative_to(root))
    except ValueError:
        return str(file)


def show_ignore_dialog(
    parent: Gtk.Widget,
    root: Path,
    path: str,
    is_folder: bool,
    tracked: dict[IgnoreWhat, list[str]],
    exclude: Path,
    on_confirm: Callable[[str, Path, list[str], bool], None],
    everywhere: dict[IgnoreWhat, list[str]] | None = None,
    projects: int = 0,
) -> None:
    """`tracked`: for each choice (`ignore_choices`), the tracked files its line
    covers. `on_confirm(line, file, files_to_untrack, in_every_project)` runs when
    the user clicks Ignore (the list is empty unless "Also stop tracking" was
    ticked). In group mode (owner, 2026-12-08) `everywhere` holds, per choice, the
    tracked files the line covers in every project (group paths, "app/build/x"),
    and a tick "In every project of the group" writes the line into each project's
    file of the same kind; then the files to untrack are group paths."""
    gitignore = root / ".gitignore"
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

    box.append(_heading("What"))
    options: list[tuple[Gtk.CheckButton, IgnoreWhat]] = []
    first: Gtk.CheckButton | None = None
    name = GLib.markup_escape_text(Path(path.rstrip("/")).name)
    for what in ignore_choices(path, is_folder):
        line = GLib.markup_escape_text(ignore_line(what, path))
        label = {
            IgnoreWhat.FOLDER: f"This folder <tt>{line}</tt>",
            IgnoreWhat.FILE: f"This file <tt>{line}</tt>",
            IgnoreWhat.ANY_FOLDER: f"Every folder named <b>{name}</b>, anywhere <tt>{line}</tt>",
            IgnoreWhat.ANY_NAME: f"Everything named <b>{name}</b>, anywhere <tt>{line}</tt>",
            IgnoreWhat.EXTENSION: f"All <tt>{line}</tt> files, anywhere",
        }[what]
        button = _radio(label, first)
        first = first or button
        options.append((button, what))
        box.append(button)
    first.set_active(True)

    box.append(_heading("Where"))
    shared = _radio("Shared with everyone: <tt>.gitignore</tt> at the repository root "
                    "(the change then shows up to commit)", None)
    private = _radio(f"Only for me: <tt>{GLib.markup_escape_text(_shown(exclude, root))}</tt> "
                     "(never committed)", shared)
    shared.set_active(True)
    box.append(shared)
    box.append(private)
    every = Gtk.CheckButton(visible=everywhere is not None)
    every.set_child(Gtk.Label(label=f"In every project of the group ({projects}): the same line in each "
                                    "project's own file", xalign=0, wrap=True))
    box.append(every)

    preview = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True)
    preview.add_css_class("monospace")
    box.append(preview)

    # The tracked files the chosen line covers (every one, F23), redrawn per choice:
    # "every .venv folder" can cover far more than the folder clicked.
    # Not only "files stay on disk": once the commit is pulled elsewhere, Git removes
    # them there (security check 2026-12-08, medium: a message leading to a wrong action).
    stop = Gtk.CheckButton()
    stop.set_child(Gtk.Label(label=STOP_TRACKING_LABEL, xalign=0, wrap=True))
    note = Gtk.Label(xalign=0, wrap=True, css_classes=["warning"])
    files_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    tracked_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    for part in (note, stop, files_box):
        tracked_box.append(part)
    box.append(tracked_box)

    def what_chosen() -> IgnoreWhat:
        return next(w for button, w in options if button.get_active())

    def choice() -> tuple[str, Path]:
        return ignore_line(what_chosen(), path), gitignore if shared.get_active() else exclude

    def covered() -> list[str]:
        source = everywhere if everywhere is not None and every.get_active() else tracked
        return list(source.get(what_chosen(), []))

    def show_tracked() -> None:
        files = covered()
        tracked_box.set_visible(bool(files))
        while (child := files_box.get_first_child()) is not None:
            files_box.remove(child)
        if files:
            n = len(files)
            note.set_label(f"{n} tracked file{'s' if n != 1 else ''} {'are' if n != 1 else 'is'} covered by this "
                           "line. Ignoring does not stop Git from tracking files that are already committed.")
            files_box.append(dialogs.item_list(files))

    def update(*_args) -> None:
        show_tracked()
        line, file = choice()
        if every.get_active():
            kind = ".gitignore at its root" if shared.get_active() else "info/exclude"
            preview.set_label(f"Adds the line\n{line}\nat the end of {kind}, in each of the {projects} projects "
                              "(a project that has it already is skipped)")
            return
        try:
            present = line.encode() in file.read_bytes().splitlines()
        except OSError:
            present = False
        where = _shown(file, root)
        if present:
            preview.set_label(f"{where} already has the line\n{line}\nNothing will be written.")
        else:
            preview.set_label(f"Adds the line\n{line}\nat the end of {where}")

    for button, _what in options:
        button.connect("toggled", update)
    shared.connect("toggled", update)
    every.connect("toggled", update)
    update()

    def ignore() -> None:
        line, file = choice()
        on_confirm(line, file, covered() if stop.get_active() else [], every.get_active())

    dialogs.confirm(parent, f"Ignore {path}{'/' if is_folder else ''}?", "", ("ignore", "Ignore"), ignore, box,
                    appearance=Adw.ResponseAppearance.SUGGESTED, default_action=True)


def show_ignore_files_dialog(
    parent: Gtk.Widget,
    root: Path,
    files: list[str],
    exclude: Path,
    on_confirm: Callable[[list[str], Path], None],
    on_cancel: Callable[[], None],
) -> None:
    """Ignore several files at once (from the sensitive files warning): one anchored
    line per file, into .gitignore or info/exclude. `on_confirm(lines, file)`."""
    gitignore = root / ".gitignore"
    lines = [ignore_line(IgnoreWhat.FILE, f) for f in files]
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    box.append(_heading("Where"))
    shared = _radio("Shared with everyone: <tt>.gitignore</tt> at the repository root "
                    "(the change then shows up to commit)", None)
    private = _radio(f"Only for me: <tt>{GLib.markup_escape_text(_shown(exclude, root))}</tt> "
                     "(never committed)", shared)
    private.set_active(True)  # names of secret files are often private too
    box.append(shared)
    box.append(private)
    preview = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True)
    box.append(preview)
    box.append(dialogs.item_list(lines))  # every line that is added (F23)

    def target() -> Path:
        return gitignore if shared.get_active() else exclude

    def update(*_args) -> None:
        preview.set_label(f"Adds at the end of {_shown(target(), root)} (lines already there are skipped):")

    shared.connect("toggled", update)
    update()

    dialogs.confirm(parent, f"Ignore {len(files)} file{'s' if len(files) != 1 else ''}?", "",
                    ("ignore", "Ignore and stage the rest"), lambda: on_confirm(lines, target()), box,
                    appearance=Adw.ResponseAppearance.SUGGESTED, default_action=True, on_cancel=on_cancel)


def show_ignore_group_files_dialog(
    parent: Gtk.Widget,
    entries: list[str],
    on_confirm: Callable[[bool], None],
    on_cancel: Callable[[], None],
) -> None:
    """Group mode (owner, 2026-12-08): the files of the sensitive files warning,
    each ignored in its own project. `entries`: every line with its project
    ("app: /.env"); `on_confirm(shared)`: True for each project's .gitignore, False
    for its info/exclude (the default, as for one repository)."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    box.append(_heading("Where"))
    shared = _radio("Shared with everyone: <tt>.gitignore</tt> at the root of each project "
                    "(the change then shows up to commit)", None)
    private = _radio("Only for me: <tt>info/exclude</tt> of each project (never committed)", shared)
    private.set_active(True)  # names of secret files are often private too
    box.append(shared)
    box.append(private)
    box.append(Gtk.Label(label="Adds at the end of the file of each project (lines already there are skipped):",
                         xalign=0, wrap=True))
    box.append(dialogs.item_list(entries))  # every line that is added (F23)
    dialogs.confirm(parent, f"Ignore {len(entries)} file{'s' if len(entries) != 1 else ''}?", "",
                    ("ignore", "Ignore and stage the rest"), lambda: on_confirm(shared.get_active()), box,
                    appearance=Adw.ResponseAppearance.SUGGESTED, default_action=True, on_cancel=on_cancel)
