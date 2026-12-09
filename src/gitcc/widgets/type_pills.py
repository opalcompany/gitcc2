"""File type pills: "12 files: 7 .py · 3 .md · 1 .sh", a click lights up those files
in the tree. Moved from push_page.py when the Commit page became their third user
(owner, 2026-12-09: "I want to know whether I am about to commit five .py files or a
.sh slipped in"); the Push page, the group Push page and the Commit page's "Will be
committed" use it.
"""

from __future__ import annotations

from collections.abc import Callable

from gi.repository import Gtk

from gitcc import config
from gitcc.git.push_plan import DELETED_TYPE, NO_EXTENSION, extension_summary, files_of_type
from gitcc.widgets.branch_css import PILL_ACTIVE
from gitcc.widgets.change_tree_view import ChangeTreeView
from gitcc.widgets.summaries import plural
from gitcc.widgets.wrap_box import WrapBox


def type_pills_box() -> WrapBox:
    """The box the pills go in: wraps onto more lines instead of widening the page
    (and its minimum width)."""
    return WrapBox(spacing=6, row_spacing=4, visible=False, valign=Gtk.Align.START)


def fill_type_pills(box: WrapBox, files, tree: ChangeTreeView | None = None,
                    reveal: Callable[[], None] | None = None) -> None:
    """"12 files: 7 .py · 3 .md · 1 .json · 1 without extension · 2 deleted", for
    exactly the files in the tree (H files included); types that may hold secrets
    in the warning style with its icon (CLAUDE.md §4.5). With `tree` (owner,
    2026-12-08) each pill is a button: a click lights up its files in the tree
    (folders opened), a second click on it clears that; new files (another commit
    chosen) clear it too. `reveal`: called before lighting up, to show a tree that
    may be folded away (the Commit page's "Will be committed")."""
    files = list(files)
    # The pill lit up stays through a refresh with the same files (the page fills
    # the pills again after every refresh); other files clear it.
    key = tuple((f.path, f.index) for f in files)
    previous_key, previous_label = getattr(box, "gitcc_lit", ((), None))
    keep = previous_label if previous_key == key else None
    while (child := box.get_first_child()) is not None:
        box.remove(child)
    if tree is not None:
        tree.highlight(set())
    box.gitcc_lit = (key, None)
    summary = extension_summary(files, config.current().sensitive_patterns())
    if not summary.total and not summary.deleted:
        box.set_visible(False)
        return
    buttons: dict[str, Gtk.Button] = {}
    active: list[str] = []  # the pill lit up, if any

    def clicked(label: str) -> None:
        lit = not active or active[0] != label
        active[:] = [label] if lit else []
        box.gitcc_lit = (key, label if lit else None)
        for name, button in buttons.items():
            (button.add_css_class if lit and name == label else button.remove_css_class)(PILL_ACTIVE)
        if lit and reveal is not None:
            reveal()
        tree.highlight(set(files_of_type(files, label)) if lit else set())

    def clickable(item: Gtk.Widget, label: str, words: str) -> Gtk.Widget:
        if tree is None:
            return item
        tooltip = item.get_tooltip_text()
        item.set_tooltip_text(None)  # the button's says it all
        button = Gtk.Button(child=item, css_classes=["flat", "gitcc-pill-button"],
                            tooltip_text=(f"{tooltip}\n" if tooltip else "")
                            + f"Show the {words} in the tree (click again to clear)")
        button.connect("clicked", lambda *_: clicked(label))
        buttons[label] = button
        return button

    def pill(count: str, text: str, *classes: str) -> Gtk.Widget:
        """One type as a pill: the count in bold, then the extension (owner,
        2026-12-01: the counts must stand out)."""
        item = Gtk.Box(spacing=4, css_classes=["gitcc-pill", *classes])
        item.append(Gtk.Label(label=count, css_classes=["heading", "numeric"]))
        item.append(Gtk.Label(label=text))
        return item

    parts: list[Gtk.Widget] = []
    if summary.total:
        parts.append(Gtk.Label(label=f"{plural(summary.total, 'file')}:", css_classes=["heading"]))
    for kind in summary.types:
        words = f"{kind.label} files" if kind.label != NO_EXTENSION else "files without extension"
        if kind.sensitive:
            item = pill(str(kind.count), kind.label, "warning")
            item.prepend(Gtk.Image(icon_name="dialog-warning-symbolic"))
            item.set_tooltip_text("May hold secrets (safety.sensitive_patterns)")
            parts.append(clickable(item, kind.label, words))
        else:
            parts.append(clickable(pill(str(kind.count), kind.label), kind.label, words))
    if summary.deleted:
        parts.append(clickable(pill(str(summary.deleted), "deleted", "dim-label"), DELETED_TYPE, "deleted files"))
    for part in parts:
        box.append(part)
    box.set_tooltip_text(summary.tooltip())
    box.set_visible(True)
    if keep in buttons:
        clicked(keep)
