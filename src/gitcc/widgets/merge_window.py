"""The one "Merge…" window (M31 S2, full spec §9 "M31", approved 2026-12-16): the
user chooses by the result and sees it before anything happens.

    Merge [origin/develop] → into [develop]                            (header)
    ┌ choices ─────────────────┐   Now               After: …
    │ ○ Move develop forward   │   ● ○ titles…   →   ● titles…
    │   (fast-forward)         │   ...               ...
    │ ● Keep both histories…   │
    │ ○ Pack … (squash)        │
    │ ○ Throw away … (overwrite)│
    └──────────────────────────┘
    In practice  [12 files: 7 .py …] [✓ No conflicts] [⚠ develop is protected]
                      Commits                  Push
      [origin/develop] unchanged               —
      [develop]        +3 commits, +1 merge    ↑ 4 to origin/develop
                       [message ✎]
      why, in a sentence · every conflict · each project (group mode)
    ▸ Command   ▸ Every commit
                                               [Cancel] [Merge]

M33 (approved 2026-12-16): the summary pills and a table, one row per branch.
Modal over the main window, like the explorer. The window decides nothing and
runs nothing: "chosen" carries the Option, `message` the message; the main
window runs it. One merge, nothing after it (M37 S6, owner 2026-12-22: the
"Then…" ticks went; what follows a merge is a pipeline's step). The texts are
merge_choice's (pure, tested); this file only shows them. Messages typed stay
while the window is open (one per choice), also when the dry run brings new
facts.
"""

from __future__ import annotations

from gi.repository import Adw, GObject, Gtk, Pango

from gitcc.git.runner import display_command
from gitcc.widgets import dialogs, layout
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.branch_style import Chip, Sentence
from gitcc.widgets.branch_style import BranchChip
from gitcc.widgets.merge_choice import (
    BranchRow,
    Choice,
    MergeInput,
    Option,
    Tone,
    after_picture,
    now_picture,
    options,
    practice,
    preselect,
    summary_facts,
    table_rows,
)
from gitcc.widgets.merge_drawing import MergePictures
from gitcc.widgets.summaries import plural
from gitcc.widgets.type_pills import fill_type_pills, type_pills_box
from gitcc.widgets.wrap_box import WrapBox

# A summary pill's look by its tone (icon always; only warnings and errors are
# colored: a dry run's result is never success green, CLAUDE.md §4.6).
TONE_CSS = {Tone.OK: (), Tone.INFO: ("dim-label",), Tone.WARNING: ("warning",), Tone.ERROR: ("error",)}
COLUMNS = ("Commits", "Push")
CELL_CHARS = 30  # a table cell's text wraps beyond this (its natural width), so no column takes the room

CHOICES_WIDTH = 380


def _in_projects(m: MergeInput) -> str:
    """" in 3 projects" in group mode (the mode can't be missed, §4.15), else ""."""
    return f" in {plural(m.group.projects, 'project')}" if m.group is not None else ""


def _fact_pill(text: str, tone: Tone) -> Gtk.Widget:
    """A summary pill: its icon, then the words (M33)."""
    pill = Gtk.Box(spacing=4, css_classes=["gitcc-pill", *TONE_CSS[tone]], valign=Gtk.Align.CENTER)
    pill.append(Gtk.Image(icon_name=tone.value))
    pill.append(Gtk.Label(label=text))
    return pill


class MergeWindow(Adw.Window):
    __gtype_name__ = "GitccMergeWindow"

    __gsignals__ = {
        "chosen": (GObject.SignalFlags.RUN_FIRST, None, (object,)),  # the Option to run
    }

    def __init__(self, main_window: Gtk.Window, m: MergeInput):
        super().__init__(modal=True, transient_for=main_window,
                         title=f"Merge {m.source} into {m.current}{_in_projects(m)}")
        width, height = main_window.get_width(), main_window.get_height()
        self.set_default_size(max(900, int(width * 0.9)), max(600, int(height * 0.9)))
        self._input = m
        self._options: dict[Choice, Option] = {}
        self._choice: Choice | None = None
        self._checks: dict[Choice, Gtk.CheckButton] = {}
        self._row_choice: dict[Gtk.ListBoxRow, Choice] = {}
        self._texts: dict[Choice, tuple[Gtk.Label, Gtk.Label]] = {}
        self._focused = False
        # M33: one message field per choice (what is typed stays).
        self._messages: dict[Choice, Gtk.TextView] = {}
        self._message_frames: dict[Choice, Gtk.Frame] = {}
        self._needs_message = False  # the choice shown has a message field

        header = Adw.HeaderBar()
        self._sentence = Sentence()
        header.set_title_widget(self._sentence)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.GAP,
                       margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                       margin_top=layout.GAP, margin_bottom=layout.GAP)
        top = Gtk.Box(spacing=layout.PAGE_MARGIN)
        top.append(self._build_choices())
        top.append(self._build_pictures())
        body.append(top)
        self._practice = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER)
        body.append(self._practice)
        self._commits = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        body.append(self._commits)

        scroller = Gtk.ScrolledWindow(child=body, hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content.append(scroller)
        content.append(self._build_buttons())
        toolbar = Adw.ToolbarView(content=content)
        toolbar.add_top_bar(header)
        self.set_content(toolbar)

        escape = Gtk.ShortcutController()
        escape.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string("Escape"),
                                             Gtk.NamedAction.new("window.close")))
        self.add_controller(escape)
        self.update(m)

    # -- construction ---------------------------------------------------------------

    def _build_choices(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER, width_request=CHOICES_WIDTH)
        box.append(Gtk.Label(label="What should happen?", xalign=0, css_classes=["heading"]))
        rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        group: Gtk.CheckButton | None = None
        for choice in Choice:
            check = Gtk.CheckButton(valign=Gtk.Align.START)
            if group is None:
                group = check
            else:
                check.set_group(group)
            check.connect("toggled", self._on_toggled, choice)
            self._checks[choice] = check
            title = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
            details = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, css_classes=["caption"])
            self._texts[choice] = (title, details)
            texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
            texts.append(title)
            texts.append(details)
            row_box = Gtk.Box(spacing=layout.GAP, margin_start=layout.GAP, margin_end=layout.GAP,
                              margin_top=layout.INNER + 2, margin_bottom=layout.INNER + 2)
            row_box.append(check)
            row_box.append(texts)
            row = Gtk.ListBoxRow(child=row_box)
            self._row_choice[row] = choice
            rows.append(row)
        # A click (or Enter) on a row picks its choice. Never re-emit the row's
        # "activate" here: GTK answers it with "row-activated" again, an endless
        # loop that crashed gitcc (owner, 2026-12-16).
        rows.connect("row-activated", self._on_row_activated)
        box.append(rows)
        return box

    def _on_row_activated(self, _list: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        check = self._checks.get(self._row_choice.get(row))
        if check is not None and check.get_sensitive():
            check.set_active(True)

    def _build_pictures(self) -> Gtk.Widget:
        kind = self._input.source_kind
        # The destination's color: the current branch's, or a local branch's when
        # merging into one you are not on (M32).
        target = BranchKind.CURRENT if self._input.on is None else BranchKind.LOCAL
        # "Now → After", the same pair as a pipeline's merge block (M37).
        self._pictures = MergePictures(kind, target)
        return self._pictures

    def _message_field(self, choice: Choice, prefill: str) -> Gtk.Widget:
        """The message of the commit this choice makes (M33: the merge commit, or a
        pack made here), in the table's Commits cell. One per choice, made once with
        the suggestion: what the user types stays while the window is open."""
        frame = self._message_frames.get(choice)
        if frame is None:
            view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=6, bottom_margin=6,
                                left_margin=6, right_margin=6, accepts_tab=False)
            view.update_property([Gtk.AccessibleProperty.LABEL], ["Message of the new commit"])
            view.get_buffer().set_text(prefill)
            view.get_buffer().connect("changed", lambda *_: self._update_action())
            self._messages[choice] = view
            frame = Gtk.Frame(child=Gtk.ScrolledWindow(child=view, min_content_height=72, hexpand=True,
                                                       hscrollbar_policy=Gtk.PolicyType.NEVER))
            self._message_frames[choice] = frame
        parent = frame.get_parent()
        if parent is not None:  # the previous table, being replaced
            parent.remove(frame)
        return frame

    @property
    def message(self) -> str:
        """The message of the commit the choice shown makes, stripped (a pack on the
        branch you are on: for Workspace); "" without a field."""
        view = self._messages.get(self._choice) if self._needs_message else None
        if view is None:
            return ""
        buffer = view.get_buffer()
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False).strip()

    def _update_action(self) -> None:
        option = self._options.get(self._choice) if self._choice else None
        ready = option is not None and option.possible and not (self._needs_message and not self.message)
        self._action.set_sensitive(ready)
        if option is not None and option.possible and not ready:
            self._reason.set_label("Write the message of the new commit.")
        elif option is not None and option.possible:
            self._reason.set_label("")

    def _build_buttons(self) -> Gtk.Widget:
        bar = Gtk.Box(spacing=layout.GAP, margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                      margin_top=layout.GAP, margin_bottom=layout.GAP)
        self._reason = Gtk.Label(xalign=0, hexpand=True, wrap=True, css_classes=["dim-label"])
        bar.append(self._reason)
        self._cancel = Gtk.Button(label="Cancel")
        self._cancel.connect("clicked", lambda *_: self.close())
        bar.append(self._cancel)
        self._action = Gtk.Button(label="Merge")
        self._action.connect("clicked", self._on_action)
        bar.append(self._action)
        return bar

    # -- state ----------------------------------------------------------------------

    @property
    def facts(self) -> MergeInput:
        """What the window shows now (and what a chosen way runs with)."""
        return self._input

    def update(self, m: MergeInput) -> None:
        """New facts (the dry run finished, a refresh): the texts and pictures again;
        the user's choice stays while it is still possible. The same facts again
        change nothing (the page reports after every redraw)."""
        if m == self._input and self._options:
            return
        self._input = m
        opts = options(m)
        self._options = {o.choice: o for o in opts}
        # M32: a destination you are not on is a local branch, in its color.
        target_kind = BranchKind.LOCAL if m.on is not None else BranchKind.CURRENT
        self._sentence.set_parts(["Merge", Chip(m.source, m.source_kind), "→ into",
                                  Chip(m.current, target_kind), _in_projects(m)])
        for option in opts:
            title, details = self._texts[option.choice]
            title.set_label(f"{option.title} ({option.technical})")
            title.set_css_classes(["heading"] if option.possible else ["heading", "dim-label"])
            words = [option.does, option.history] if option.possible else [option.why_not or "", option.history]
            details.set_label("\n".join(w for w in words if w))
            details.set_css_classes(["caption"] if option.possible else ["caption", "dim-label"])
            self._checks[option.choice].set_sensitive(option.possible)
        choice = self._choice
        if choice is None or not self._options[choice].possible:
            choice = preselect(opts)
        self._pictures.show_now(now_picture(m))
        self._choose(choice, force=True)
        self._fill_commits()

    def _choose(self, choice: Choice | None, force: bool = False) -> None:
        if choice == self._choice and not force:
            return
        self._choice = choice
        for each, check in self._checks.items():
            if each is choice and not check.get_active():
                check.set_active(True)
        if choice is None:
            for check in self._checks.values():
                check.set_active(False)
            self._pictures.show_after(None)
        else:
            self._show_after()
        self._render_practice()

    def _show_after(self) -> None:
        """The "After" picture of the choice shown. The hidden one gets the new
        picture, then fades in."""
        if self._choice is None:
            return
        self._pictures.show_after(after_picture(self._input, self._choice))

    def _render_practice(self) -> None:
        box = self._practice
        while (child := box.get_first_child()) is not None:
            box.remove(child)
        option = self._options.get(self._choice) if self._choice else None
        self._needs_message = False
        if option is None:
            self._reason.set_label(next((o.why_not for o in self._options.values() if o.why_not), "")
                                   if not any(o.possible for o in self._options.values()) else "")
            self._action.set_sensitive(False)
            self._action.set_label("Merge")
            self._set_tone(False, False)
            return
        m = self._input
        # -- the summary line: file types, then the facts, each with its icon
        heading = Gtk.Box(spacing=layout.GAP)
        heading.append(Gtk.Label(label="In practice", xalign=0, css_classes=["heading"], valign=Gtk.Align.START))
        line = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER, hexpand=True)
        if option.choice is not Choice.OVERWRITE and m.preview is not None and m.preview.files:
            pills = type_pills_box()
            fill_type_pills(pills, m.preview.files)
            line.append(pills)
        facts = summary_facts(m, option)
        if facts:
            wrap = WrapBox(spacing=6, row_spacing=4)
            for fact in facts:
                wrap.append(_fact_pill(fact.text, fact.tone))
            line.append(wrap)
        heading.append(line)
        box.append(heading)

        # -- the table: one row per branch
        box.append(self._table(option, table_rows(m, option)))

        # -- why, in a sentence; every item
        result = practice(m, option)
        for text in result.lines:
            box.append(Gtk.Label(label=text, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                                 css_classes=["caption"]))
        for title, items in result.lists:
            box.append(dialogs.titled_list(title, items))
        # -- the exact command(s), folded (M32: several without switching)
        commands = option.commands or ((option.command,) if option.command else ())
        if commands:
            where = "   in each project" if m.group is not None else ""
            text = "\n".join(display_command(list(command)) for command in commands)
            label = Gtk.Label(label=text + where, xalign=0, selectable=True, wrap=True,
                              wrap_mode=Pango.WrapMode.CHAR, css_classes=["monospace", "caption"])
            box.append(Gtk.Expander(label="Command" if len(commands) == 1 else f"Commands ({len(commands)})",
                                    child=label))
        self._reason.set_label("" if option.possible else option.why_not or "")
        self._action.set_label(option.button)
        self._update_action()
        warned = any(f.tone in (Tone.WARNING, Tone.ERROR) for f in facts)
        self._set_tone(option.destructive or option.risky, warned)

    def _table(self, option: Option, rows: tuple[BranchRow, ...]) -> Gtk.Widget:
        """From and to, with what happens to each (M33). A cell that does not apply
        says "—"; a commit made here has its message field."""
        grid = Gtk.Grid(column_spacing=layout.PAGE_MARGIN, row_spacing=layout.GAP,
                        css_classes=["gitcc-merge-table"])
        for column, title in enumerate(COLUMNS, start=1):
            header = Gtk.Label(label=title, xalign=0, css_classes=["caption-heading", "dim-label"])
            grid.attach(header, column, 0, 1, 1)
        for index, row in enumerate(rows, start=1):
            name = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.START)
            name.append(BranchChip(row.branch, row.kind))
            name.append(Gtk.Label(label=row.role, xalign=0, css_classes=["caption", "dim-label"]))
            grid.attach(name, 0, index, 1, 1)

            # The columns share the room alike (owner, 2026-12-16: Commits took
            # it all): each expands, each text wraps at its own width.
            commits = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER, hexpand=True,
                              valign=Gtk.Align.START)
            text = Gtk.Label(label=row.commits, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                             max_width_chars=CELL_CHARS)
            if row.lost:  # never color alone: struck through, and said
                attrs = Pango.AttrList()
                attrs.insert(Pango.attr_strikethrough_new(True))
                text.set_attributes(attrs)
                text.add_css_class("error")
                text.update_property([Gtk.AccessibleProperty.LABEL], [f"{row.commits} (lost)"])
            elif row.role == "to":
                text.add_css_class("heading")
            commits.append(text)
            if row.message is not None:
                self._needs_message = True
                commits.append(self._message_field(option.choice, row.message))
            if row.note:
                commits.append(Gtk.Label(label=row.note, xalign=0, wrap=True, max_width_chars=CELL_CHARS,
                                         css_classes=["caption", "dim-label"]))
            grid.attach(commits, 1, index, 1, 1)

            push = Gtk.Label(label=row.push, xalign=0, wrap=True, max_width_chars=CELL_CHARS, hexpand=True,
                             valign=Gtk.Align.START, css_classes=[] if row.push.startswith("↑") else ["dim-label"])
            grid.attach(push, 2, index, 1, 1)
        return grid

    def _set_tone(self, danger: bool, warned: bool) -> None:
        """Red for what throws work away or stops on conflicts; with any warning,
        Enter cancels (as the summaries do, CLAUDE.md §3)."""
        for css in ("suggested-action", "destructive-action"):
            self._action.remove_css_class(css)
        self._action.add_css_class("destructive-action" if danger else "suggested-action")
        default = self._cancel if (warned or danger or not self._action.get_sensitive()) else self._action
        self.set_default_widget(default)
        if not self._focused:  # only when the window opens: never take the focus off a choice
            self._focused = True
            default.grab_focus()

    def _fill_commits(self) -> None:
        """Every commit of both sides, below the pictures (they draw only the newest)."""
        box = self._commits
        while (child := box.get_first_child()) is not None:
            box.remove(child)
        c = self._input.comparison
        if c is None or not (c.source_commits or c.current_commits):
            return
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.GAP, margin_top=layout.INNER)
        for name, commits in ((self._input.source, c.source_commits), (self._input.current, c.current_commits)):
            if commits:
                inner.append(dialogs.titled_list(f"Only on {name} ({len(commits)})",
                                                 [f"{e.short} {e.summary}" for e in commits]))
        box.append(Gtk.Expander(label="Every commit", child=inner))

    # -- input ----------------------------------------------------------------------

    def _on_toggled(self, check: Gtk.CheckButton, choice: Choice) -> None:
        if check.get_active() and choice != self._choice:
            self._choose(choice)

    def _on_action(self, *_args) -> None:
        option = self._options.get(self._choice) if self._choice else None
        if option is None or not option.possible or (self._needs_message and not self.message):
            return
        self.emit("chosen", option)  # the main window reads self.facts and self.message
        self.close()
