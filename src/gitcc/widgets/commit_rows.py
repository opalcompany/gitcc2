"""Commit rows shared by every commit list: the Push page (one repository and group),
the Branches page panels, the commit window's "commits between" and the path history.
See CLAUDE.md §4.5, §4.6.

One row: [check] [mark] [project] short id | summary / meta line [›]. Callers choose
the parts; the row keeps `oid`, `commit` and `project` for their handlers.
"""

from __future__ import annotations

from gi.repository import Gtk, Pango

from gitcc.git.models import LogEntry
from gitcc.widgets.branch_css import author_css_class
from gitcc.widgets.commit_tab import CommitTab
from gitcc.widgets.summaries import relative_time
from gitcc.widgets.timeline import Tab

# The project column of group mode (owner, 2026-12-08: a little wider): every row
# the same width, so the ids line up; longer labels end in "…" (full in the tooltip).
PROJECT_CHARS = 20


class CommitRow(Gtk.ListBoxRow):
    __gtype_name__ = "GitccCommitRow"

    def __init__(self, commit: LogEntry, *, meta: str | None = None, mark: str | None = None,
                 project: str | None = None, dimmed: bool = False, selectable: bool = True,
                 activatable: bool = True, chevron: bool = False, check: Gtk.Widget | None = None,
                 tooltip: str | None = None, tab: Tab | None = None, tab_space: bool = False,
                 tab_start: bool = False, day_change: str | None = None, trailing: Gtk.Widget | None = None,
                 author: str | None = None):
        """`meta`: the second line (default "author · 2 h ago"); `author`: the name
        in front of it in the author's own color (the default meta has it; owner,
        2026-12-08: the same color for the same author). `mark`: "●", "=",
        "○" in front. `project`: group mode, the project the commit belongs to.
        `chevron`: a "›" saying a click opens the commit (the commit window). `check`: a
        checkbox (or a placeholder of the same width) in front. `tooltip`: default
        the full id and the summary. `tab`: the colored tab linking the commit across
        two lists (M25), the row's full height, at its right end (`tab_start`: at its
        start, mirrored: the right panel); never dimmed. `tab_space`: an empty space
        of its width instead, so the rows of a list stay aligned. `day_change`: the
        first commit of a new day ("3 days earlier · 4 Dec"): a thin line on top and
        the words at the end of the second line, inside the row, so every row of a
        list keeps the same height (owner, 2026-12-07). `trailing`: a widget before
        the "›" (the Files page's History: the chips of the branches with the commit)."""
        super().__init__(selectable=selectable, activatable=activatable)
        self.oid: str | None = commit.oid
        self.commit = commit
        self.project = project
        tabbed = tab is not None or tab_space
        # With a tab the row's padding moves inside, so the tab spans the whole height.
        pad = 0 if tabbed else 4
        inner = 4 if tabbed else 0
        box = Gtk.Box(spacing=10, margin_top=pad, margin_bottom=pad)
        if tabbed and tab_start:
            box.append(CommitTab(tab, mirrored=True))
            self.add_css_class("gitcc-tab-start")  # the tab reaches the row's left edge
        if check is not None:
            check.set_margin_top(inner)
            box.append(check)
        content = Gtk.Box(spacing=10, hexpand=True, margin_top=inner, margin_bottom=inner)
        if mark is not None:
            content.append(Gtk.Label(label=mark, width_chars=1, valign=Gtk.Align.START))
        if project is not None:
            content.append(Gtk.Label(label=project, valign=Gtk.Align.START, css_classes=["caption-heading"],
                                     xalign=0, width_chars=PROJECT_CHARS, max_width_chars=PROJECT_CHARS,
                                     ellipsize=Pango.EllipsizeMode.END, tooltip_text=project))
        content.append(Gtk.Label(label=commit.short, valign=Gtk.Align.START,
                                 css_classes=["monospace", "dim-label"]))
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        text.append(Gtk.Label(label=commit.summary, xalign=0, ellipsize=Pango.EllipsizeMode.END))
        if meta is None:
            author, meta = commit.author, relative_time(commit.timestamp)
        second = Gtk.Box(spacing=10)
        line = Gtk.Box(hexpand=True)
        if author:
            # Not dimmed: its color stays readable (branch_css.author_color).
            line.append(Gtk.Label(label=author, css_classes=["caption", author_css_class(author)]))
            meta = f" · {meta}" if meta else ""
        line.append(Gtk.Label(label=meta, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END,
                              css_classes=["caption", "dim-label"]))
        second.append(line)
        if day_change:
            second.append(Gtk.Label(label=day_change, css_classes=["caption-heading", "dim-label"]))
            self.add_css_class("gitcc-day-change")
        text.append(second)
        content.append(text)
        if dimmed:
            content.add_css_class("dim-label")
        box.append(content)
        if trailing is not None:
            trailing.set_valign(Gtk.Align.CENTER)
            box.append(trailing)
        if chevron:
            box.append(Gtk.Label(label="›", valign=Gtk.Align.CENTER, css_classes=["dim-label"]))
        if tabbed and not tab_start:
            box.append(CommitTab(tab))
            self.add_css_class("gitcc-tab-end")  # the tab reaches the row's right edge
        self.set_tooltip_text(tooltip if tooltip is not None else f"{commit.oid}\n{commit.summary}")
        self.set_child(box)


class AllChangesRow(Gtk.ListBoxRow):
    """The first row of the Push page's list: every outgoing change at once."""

    __gtype_name__ = "GitccAllChangesRow"

    def __init__(self, total: int, truncated: bool = False):
        super().__init__()
        self.oid: str | None = None
        self.commit = None
        self.project = None
        box = Gtk.Box(spacing=10, margin_top=4, margin_bottom=4)
        box.append(Gtk.Image(icon_name="view-list-symbolic"))
        box.append(Gtk.Label(label="All outgoing changes", xalign=0, hexpand=True))
        box.append(Gtk.Label(label=f"{total}+" if truncated else str(total), css_classes=["dim-label", "numeric"]))
        self.set_child(box)


def separator_row(text: str, tooltip: str | None = None) -> Gtk.ListBoxRow:
    """A caption line in a commit list ("No common history: …")."""
    label = Gtk.Label(label=text, xalign=0, margin_top=8, margin_bottom=4, margin_start=6,
                      css_classes=["caption-heading", "dim-label"], tooltip_text=tooltip)
    return Gtk.ListBoxRow(child=label, selectable=False, activatable=False)
