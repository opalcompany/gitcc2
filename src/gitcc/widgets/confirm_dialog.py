"""The summary dialog before a commit, a push and a merge (owner, 2026-12-15): the
heading says what happens, then the files by type (the Push page's pills), the
"label: text" lines (who, from, to, at which URLs), the warnings with their icon,
every item of each list, and the remarks. The texts are widgets/confirm_text.py.

Wide (long URLs and commit lines), Cancel on Esc; Enter proceeds only when there
is no warning (`Summary.proceed_by_default`).
"""

from __future__ import annotations

from collections.abc import Callable

from gi.repository import Adw, Gtk, Pango

from gitcc.widgets import dialogs, layout
from gitcc.widgets.branch_style import Chip, Sentence, accessible_label
from gitcc.widgets.confirm_text import Line, Ref, Summary
from gitcc.widgets.merge_steps import StepView
from gitcc.widgets.type_pills import fill_type_pills, type_pills_box

GO = "go"  # the response id of the action


def line_widget(line: Line) -> Gtk.Widget:
    """The text of one line: its words, or with `parts` the branches as chips (owner,
    2026-12-15). Also the commit window's "on [x] · not in [y]" (M38)."""
    if line.parts:
        text = Sentence(hexpand=True)
        text.set_parts([Chip(p.name, p.kind) if isinstance(p, Ref) else p for p in line.parts], heading=False)
        accessible_label(text, line.text)
        return text
    # Never ellipsized: a URL or a name cut short would hide where things go.
    return Gtk.Label(label=line.text, xalign=0, hexpand=True, selectable=True, wrap=True,
                     wrap_mode=Pango.WrapMode.WORD_CHAR, css_classes=["monospace"] if line.mono else [])


def _lines(lines: tuple[Line, ...]) -> Gtk.Widget:
    grid = Gtk.Grid(column_spacing=layout.GAP, row_spacing=layout.INNER)
    for row, line in enumerate(lines):
        grid.attach(Gtk.Label(label=line.label, xalign=0, valign=Gtk.Align.START,
                              css_classes=["dim-label"]), 0, row, 1, 1)
        grid.attach(line_widget(line), 1, row, 1, 1)
    return grid


def show_summary(parent: Gtk.Widget, summary: Summary, on_confirm: Callable[[], object],
                 on_cancel: Callable[[], object] | None = None,
                 step: StepView | None = None) -> Adw.AlertDialog:
    """`step`: one step of a pipeline (merge_steps.StepView, dialogs.choose)."""
    parts: list[Gtk.Widget] = []
    if summary.files:
        pills = type_pills_box()
        fill_type_pills(pills, summary.files)  # no tree: the pills only count
        parts.append(pills)
    if summary.lines:
        parts.append(_lines(summary.lines))
    parts += [dialogs.note(text, warning=True) for text in summary.warnings]
    parts += [dialogs.titled_list(f"{title} · {len(items)}", list(items)) for title, items in summary.lists]
    parts += [dialogs.note(text) for text in summary.notes]
    return dialogs.choose(
        parent, summary.heading, "", [(GO, summary.action, Adw.ResponseAppearance.SUGGESTED)],
        lambda _id: on_confirm(), *parts,
        default=GO if summary.proceed_by_default else "cancel", on_cancel=on_cancel, wide=True, step=step)
