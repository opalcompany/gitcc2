"""Switching a linked group to a branch some projects lack (owner, 2026-12-08).

Every project's step is listed (GroupRepo.switch_plan): switch, take the remote
branch, or create the branch; where it is created, a dropdown per project asks from
which of its local branches (default: its current one, which changes no file).
Uncommitted changes are named. The window runs GroupRepo.switch with the choices:
all or nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from gi.repository import Adw, Gtk, Pango

from gitcc.git.repo_set import AlignAction, AlignStep
from gitcc.widgets import dialogs, summaries
from gitcc.widgets.branch_style import branch_dropdown


def ask_group_switch(parent: Gtk.Widget, branch: str, plan: Sequence[tuple[str, AlignStep]],
                     locals_of: Mapping[str, Sequence[str]], dirty: Sequence[tuple[str, int]],
                     on_confirm: Callable[[dict[str, str]], None], on_cancel: Callable[[], None]) -> None:
    """`plan`: (project, step); `locals_of`: each project's local branches (the
    dropdown's choices); `on_confirm(starts)`: project -> start of the branch where
    it is created."""
    rows = Gtk.Grid(column_spacing=12, row_spacing=6)
    choices: dict[str, tuple[Gtk.DropDown, list[str]]] = {}
    for row, (label, step) in enumerate((label, step) for label, step in plan
                                        if step.action is not AlignAction.NOTHING):
        rows.attach(Gtk.Label(label=label, xalign=0, css_classes=["heading"]), 0, row, 1, 1)
        if step.action is AlignAction.CREATE:
            names = list(locals_of.get(label, ()))
            box = Gtk.Box(spacing=6)
            box.append(Gtk.Label(label=f"create {branch} from", xalign=0))
            dropdown, model = branch_dropdown()
            model.splice(0, 0, names)
            if step.start in names:
                dropdown.set_selected(names.index(step.start))
            dropdown.set_tooltip_text("From your current branch no file changes; from another one Git "
                                      "checks its files out")
            box.append(dropdown)
            rows.attach(box, 1, row, 1, 1)
            choices[label] = (dropdown, names)
        else:
            rows.attach(Gtk.Label(label=step.describe(branch), xalign=0, wrap=True,
                                  wrap_mode=Pango.WrapMode.WORD_CHAR), 1, row, 1, 1)

    def starts() -> dict[str, str]:
        chosen = {}
        for label, (dropdown, names) in choices.items():
            index = dropdown.get_selected()
            if 0 <= index < len(names):
                chosen[label] = names[index]
        return chosen

    created = summaries.plural(len(choices), "project")
    body = (f"{branch} is not a local branch in every project. Each project does what its line says; "
            f"if Git refuses in one, the others go back and the branches created are removed. "
            f"Nothing is pushed.") if any(s.action is not AlignAction.SWITCH and s.action is not AlignAction.NOTHING
                                          for _l, s in plan) else \
        "Git carries the uncommitted changes over to the other branch, or refuses; if it refuses in one " \
        "project, nothing is switched."
    dialogs.confirm(
        parent, f"Switch every project to {branch}?", body,
        ("switch", f"Switch to {branch}"), lambda: on_confirm(starts()),
        dialogs.titled("Every project", rows),
        dialogs.note(f"Choose where {branch} starts in the {created} where it is created.") if choices else None,
        dialogs.titled_list("Uncommitted changes", [(label, summaries.plural(n, "change")) for label, n in dirty],
                            monospace=False) if dirty else None,
        appearance=Adw.ResponseAppearance.SUGGESTED, on_cancel=on_cancel)
