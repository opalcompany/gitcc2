"""Parts of confirmation dialogs (milestone 22, finding F23, mockup M9).

A decision dialog shows a short body, then **every** item it decides on (files, push
URLs, settings, hooks) in a scrollable list, then the long explanation folded in an
expander: the decision and its items come first. Never "… and n more" in a
security decision (test_summaries.py scans for it).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from gitcc.widgets import layout
from gitcc.widgets.merge_steps import StepView

LIST_HEIGHT = 240  # the list scrolls above this

# text, or (text, note shown dimmed on the right), or (text, note, CSS class of the
# row: a tint whose meaning the text says too, e.g. branch_css.distance_css_class)
Item = str | tuple[str, str] | tuple[str, str, str]


def item_list(items: Sequence[Item], monospace: bool = True) -> Gtk.Widget:
    """Every item, one per row, in a boxed list that scrolls above LIST_HEIGHT.
    Texts are selectable (paths and URLs can be copied) and never markup."""
    rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
    for item in items:
        text, note, tone = (item + ("",))[:3] if isinstance(item, tuple) else (item, "", "")
        row = Gtk.Box(spacing=12, margin_start=12, margin_end=12, margin_top=6, margin_bottom=6)
        label = Gtk.Label(label=text, xalign=0, hexpand=True, wrap=True, selectable=True,
                          wrap_mode=Pango.WrapMode.WORD_CHAR)
        if monospace:
            label.add_css_class("monospace")
        row.append(label)
        if note:
            row.append(Gtk.Label(label=note, valign=Gtk.Align.START, css_classes=["caption", "dim-label"]))
        rows.append(Gtk.ListBoxRow(child=row, activatable=False, css_classes=[tone] if tone else []))
    return Gtk.ScrolledWindow(child=rows, hscrollbar_policy=Gtk.PolicyType.NEVER,
                              propagate_natural_height=True, max_content_height=LIST_HEIGHT)


def check_list(items: Sequence[tuple[Item, bool]]) -> tuple[Gtk.Widget, list[Gtk.CheckButton]]:
    """Every item with a tick (its start value), as `item_list`: the widget and the
    ticks in the order of `items` (Open group: the repositories to take)."""
    rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
    buttons = []
    for item, active in items:
        text, note = item if isinstance(item, tuple) else (item, "")
        button = Gtk.CheckButton(active=active, hexpand=True)
        button.set_child(Gtk.Label(label=text, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR))
        row = Gtk.Box(spacing=12, margin_start=12, margin_end=12, margin_top=6, margin_bottom=6)
        row.append(button)
        if note:
            row.append(Gtk.Label(label=note, valign=Gtk.Align.CENTER, wrap=True, xalign=1,
                                 css_classes=["caption", "dim-label"]))
        rows.append(Gtk.ListBoxRow(child=row, activatable=False))
        buttons.append(button)
    return Gtk.ScrolledWindow(child=rows, hscrollbar_policy=Gtk.PolicyType.NEVER,
                              propagate_natural_height=True, max_content_height=LIST_HEIGHT), buttons


def titled(title: str, child: Gtk.Widget) -> Gtk.Widget:
    """A list (or any part) under its heading."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    box.append(Gtk.Label(label=title, xalign=0, wrap=True, css_classes=["heading"]))
    box.append(child)
    return box


def titled_list(title: str, items: Sequence[Item], monospace: bool = True) -> Gtk.Widget:
    return titled(title, item_list(items, monospace))


def folded_list(title: str, summary: str, items: Sequence[Item], expanded: bool = False,
                warning: bool = False, monospace: bool = True) -> Gtk.Widget:
    """A list under a row that opens it (group Delete branch, owner 2026-12-09: one
    row per project): `title` and the one-line `summary` say what the list holds;
    every item is in the list, nothing left out. A row that needs attention
    (`warning`, with its icon) should start `expanded`."""
    head = Gtk.Box(spacing=6)
    if warning:
        head.append(Gtk.Image(icon_name="dialog-warning-symbolic", valign=Gtk.Align.START,
                              css_classes=["warning"]))
    texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    texts.append(Gtk.Label(label=title, xalign=0, wrap=True, css_classes=["heading"]))
    texts.append(Gtk.Label(label=summary, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                           css_classes=["caption", "warning" if warning else "dim-label"]))
    head.append(texts)
    expander = Gtk.Expander(label_widget=head, expanded=expanded, child=item_list(items, monospace))
    expander.update_property([Gtk.AccessibleProperty.LABEL], [f"{title}: {summary}"])
    return expander


def explanation(text: str, title: str = "Why this matters") -> Gtk.Widget:
    """The long explanation, folded under the list."""
    label = Gtk.Label(label=text, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                      margin_top=6)
    return Gtk.Expander(label=title, child=label)


def note(text: str, warning: bool = False) -> Gtk.Widget:
    """A line under the list; a warning gets its icon (never color alone)."""
    box = Gtk.Box(spacing=6)
    if warning:
        box.add_css_class("warning")
        box.append(Gtk.Image(icon_name="dialog-warning-symbolic", valign=Gtk.Align.START))
    box.append(Gtk.Label(label=text, xalign=0, wrap=True, hexpand=True, wrap_mode=Pango.WrapMode.WORD_CHAR))
    return box


def step_notes(step: StepView) -> Gtk.Widget:
    """A later step of a merge (merge_steps): what is done already, in the accent
    color with its check mark, then why this step (the "Merge…" window and every
    dialog that `choose` shows with `step`)."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    box.append(Gtk.Label(label=step.done, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                         css_classes=["accent"]))
    if step.why:
        box.append(Gtk.Label(label=step.why, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR))
    return box


def stack(*parts: Gtk.Widget | None) -> Gtk.Widget:
    """The parts, top to bottom, for Adw.AlertDialog.set_extra_child."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    for part in parts:
        if part is not None:
            box.append(part)
    return box


def inform(parent: Gtk.Widget, heading: str, body: str, *parts: Gtk.Widget | None) -> Adw.AlertDialog:
    """A dialog that only tells (a result, a refusal): heading, body, the `parts`
    under it (lists, git's message), one Close button."""
    dialog = Adw.AlertDialog(heading=heading, body=body)
    shown = [p for p in parts if p is not None]
    if shown:
        dialog.set_extra_child(shown[0] if len(shown) == 1 else stack(*shown))
    dialog.add_response("close", "Close")
    dialog.present(parent)
    return dialog


Action = tuple[str, str, Adw.ResponseAppearance]  # response id, label, look


def choose(parent: Gtk.Widget, heading: str, body: str, actions: Sequence[Action],
           on_choice: Callable[[str], object], *parts: Gtk.Widget | None,
           default: str = "cancel", on_cancel: Callable[[], object] | None = None,
           cancel_label: str = "Cancel", wide: bool = False,
           step: StepView | None = None) -> Adw.AlertDialog:
    """Cancel, then the `actions` in their order. Cancel is the close response (Esc)
    and the default unless `default` names an action. `on_choice` gets the chosen
    action's id; `on_cancel` runs for every other answer (Cancel, Esc).
    `cancel_label` words Cancel as what it keeps ("Keep them off"). `wide`: the
    parts get layout.WIDE_DIALOG px (less in a narrow window), for long lines such
    as commits and commands (libadwaita 1.5 has no prefer-wide-layout).
    `step`: a later step of a merge (merge_steps, owner 2026-12-16): "Step n of m"
    as heading, the dialog's own heading opens the body, what is done comes first,
    Cancel reads "Skip this step" or "Stop here"."""
    if step is not None:
        body = f"{heading}\n{body}" if body else heading
        heading, cancel_label = step.heading, step.cancel
        parts = (step_notes(step), *parts)
    dialog = Adw.AlertDialog(heading=heading, body=body)
    shown = [p for p in parts if p is not None]
    if shown:
        extra = shown[0] if len(shown) == 1 else stack(*shown)
        if wide:
            root = parent.get_root()
            extra.set_size_request(layout.wide_dialog_width(root.get_width() if root else 0), -1)
        dialog.set_extra_child(extra)
    dialog.add_response("cancel", cancel_label)
    for action_id, label, appearance in actions:
        dialog.add_response(action_id, label)
        if appearance is not Adw.ResponseAppearance.DEFAULT:
            dialog.set_response_appearance(action_id, appearance)
    dialog.set_default_response(default)
    dialog.set_close_response("cancel")
    ids = {action_id for action_id, _label, _look in actions}

    def on_response(_d, response: str) -> None:
        if response in ids:
            on_choice(response)
        elif on_cancel is not None:
            on_cancel()

    dialog.connect("response", on_response)
    dialog.present(parent)
    return dialog


def confirm(parent: Gtk.Widget, heading: str, body: str, action: tuple[str, str],
            on_confirm: Callable[[], object], *parts: Gtk.Widget | None,
            appearance: Adw.ResponseAppearance = Adw.ResponseAppearance.DESTRUCTIVE,
            default_action: bool = False, on_cancel: Callable[[], object] | None = None,
            cancel_label: str = "Cancel") -> Adw.AlertDialog:
    """Cancel or one action (`action` = (response id, label)). Cancel is the default
    and the close response (Esc) unless `default_action` (a harmless, undoable action
    such as Undo commit). `appearance` DEFAULT: a plain button. `on_cancel` runs for
    every answer but the action (Cancel, Esc)."""
    action_id, label = action
    return choose(parent, heading, body, [(action_id, label, appearance)], lambda _id: on_confirm(), *parts,
                  default=action_id if default_action else "cancel", on_cancel=on_cancel,
                  cancel_label=cancel_label)


def form(parent: Gtk.Widget, heading: str, body: str, fields: Sequence[tuple[str, str]],
         check: Callable[[list[str]], str | None], actions: Sequence[Action],
         on_choice: Callable[[str, list[str]], object], *parts: Gtk.Widget | None,
         checked: str, default: str = "cancel", toggles: Sequence[Gtk.CheckButton] = ()) -> Adw.AlertDialog:
    """A short form (`choose` with entries): one entry row per field (title, text),
    the problem under them, then `parts`. `check` gets the texts on every change (and
    on every change of `toggles`, ticks inside `parts`) and returns the problem or
    None; while there is one, the `checked` action is off.
    `on_choice` gets the action's id and the texts as they are then. The first field
    has the focus; when `checked` is the default, Enter in a field chooses it."""
    group = Adw.PreferencesGroup()
    rows = [Adw.EntryRow(title=title, text=text) for title, text in fields]
    for row in rows:
        group.add(row)
    problem = Gtk.Label(xalign=0, wrap=True, css_classes=["error"])

    def texts() -> list[str]:
        return [row.get_text() for row in rows]

    dialog = choose(parent, heading, body, actions, lambda response: on_choice(response, texts()),
                    stack(group, problem, *parts), default=default)

    def on_changed(*_args) -> None:
        text = check(texts())
        problem.set_label(text or "")
        dialog.set_response_enabled(checked, text is None)

    def on_activated(_row) -> None:
        if dialog.get_response_enabled(checked):
            dialog.force_close()
            on_choice(checked, texts())

    for row in rows:
        row.connect("changed", on_changed)
        if default == checked:
            row.connect("entry-activated", on_activated)
    for toggle in toggles:
        toggle.connect("toggled", on_changed)
    on_changed()
    if rows:
        rows[0].grab_focus()
    return dialog


async def ask(parent: Gtk.Widget, heading: str, body: str, action: tuple[str, str], *parts: Gtk.Widget | None,
              appearance: Adw.ResponseAppearance = Adw.ResponseAppearance.DESTRUCTIVE,
              default_action: bool = False) -> bool:
    """`confirm` for a step in the middle of an action: True when the user chose the
    action, False for Cancel or Esc."""
    answer = asyncio.get_running_loop().create_future()

    def done(value: bool) -> None:
        if not answer.done():
            answer.set_result(value)

    confirm(parent, heading, body, action, lambda: done(True), *parts,
            appearance=appearance, default_action=default_action, on_cancel=lambda: done(False))
    return await answer


def git_error(parent: Gtk.Widget, heading: str, explanation: str | None, git_message: str,
              on_console: Callable[[], None] | None = None) -> Adw.AlertDialog:
    """A git error in full (F10, F11, M9): the action that failed as heading, plain
    words first, git's whole message in a scrollable box; "Show in console" when the
    console can be reached (`on_console`)."""
    dialog = Adw.AlertDialog(heading=heading, body=explanation or "Git stopped with this message:")
    dialog.set_extra_child(monospace_text(git_message))
    if on_console is not None:
        dialog.add_response("console", "Show in console")
    dialog.add_response("close", "Close")
    dialog.set_default_response("close")
    dialog.set_close_response("close")
    if on_console is not None:
        dialog.connect("response", lambda _d, r: r == "console" and on_console())
    dialog.present(parent)
    return dialog


def project_results(parent: Gtk.Widget, heading: str, body: str, items: Sequence[Item],
                    on_retry: Callable[[], None]) -> Adw.AlertDialog:
    """A group action that did not finish everywhere: every project's result, Close
    and "Retry failed" (the default)."""
    dialog = Adw.AlertDialog(heading=heading, body=body)
    dialog.set_extra_child(titled_list("Result per project", items, monospace=False))
    dialog.add_response("close", "Close")
    dialog.add_response("retry", "Retry failed")
    dialog.set_response_appearance("retry", Adw.ResponseAppearance.SUGGESTED)
    dialog.set_default_response("retry")
    dialog.set_close_response("close")
    dialog.connect("response", lambda _d, r: r == "retry" and on_retry())
    dialog.present(parent)
    return dialog


def choose_folder(widget: Gtk.Widget, title: str, initial: Path | None,
                  callback: Callable[[Path], object]) -> None:
    """The system's folder chooser, starting in `initial` when it exists; `callback`
    gets the chosen folder, nothing happens on cancel."""
    dialog = Gtk.FileDialog(title=title, modal=True)
    if initial is not None and initial.is_dir():
        dialog.set_initial_folder(Gio.File.new_for_path(str(initial)))

    def done(dlg: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            folder = dlg.select_folder_finish(result)
        except GLib.Error:
            return  # cancelled
        if folder and folder.get_path():
            callback(Path(folder.get_path()))

    dialog.select_folder(widget.get_root(), None, done)


def monospace_text(text: str) -> Gtk.Widget:
    """A long message (git's output) in a scrollable, selectable monospace box."""
    label = Gtk.Label(label=text, xalign=0, yalign=0, wrap=True, selectable=True,
                      wrap_mode=Pango.WrapMode.WORD_CHAR, css_classes=["monospace"],
                      margin_start=8, margin_end=8, margin_top=6, margin_bottom=6)
    scroller = Gtk.ScrolledWindow(child=label, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                  propagate_natural_height=True, max_content_height=LIST_HEIGHT)
    return Gtk.Frame(child=scroller)
