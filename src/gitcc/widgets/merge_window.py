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
                      Commits                  Push                  Afterwards
      [origin/develop] unchanged               —                     —
      [develop]        +3 commits, +1 merge    ↑ 4 to origin/develop ☐ Then open the Push page
                       [message ✎]
      why, in a sentence · every conflict · each project (group mode)
    ▸ Command   ▸ Every commit
                                               [Cancel] [Merge]

M33 (approved 2026-12-16): the summary pills and a table, one row per branch.
Modal over the main window, like the explorer. The window decides nothing and
runs nothing: "chosen" carries the Option, `message` and `then` the message and
the ticks; the main window runs it. The texts are merge_choice's (pure, tested);
this file only shows them. Messages typed and ticks set stay while the window
is open (one per choice), also when the dry run brings new facts.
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
    Then,
    Tick,
    Tone,
    after_picture,
    new_on_top,
    now_picture,
    offered,
    options,
    practice,
    preselect,
    summary_facts,
    table_rows,
)
from gitcc.widgets.merge_drawing import MergeDrawing
from gitcc.widgets.merge_steps import StepView
from gitcc.widgets.summaries import plural
from gitcc.widgets.type_pills import fill_type_pills, type_pills_box
from gitcc.widgets.wrap_box import WrapBox

# A summary pill's look by its tone (icon always; only warnings and errors are
# colored: a dry run's result is never success green, CLAUDE.md §4.6).
TONE_CSS = {Tone.OK: (), Tone.INFO: ("dim-label",), Tone.WARNING: ("warning",), Tone.ERROR: ("error",)}
COLUMNS = ("Commits", "Push", "Afterwards")
CELL_CHARS = 30  # a table cell's text wraps beyond this (its natural width), so no column takes the room

CHOICES_WIDTH = 380


FADE_MS = 200  # the After picture cross-fades when the choice changes (none without animations)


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

    def __init__(self, main_window: Gtk.Window, m: MergeInput, step: StepView | None = None):
        super().__init__(modal=True, transient_for=main_window,
                         title=step.heading if step else f"Merge {m.source} into {m.current}{_in_projects(m)}")
        width, height = main_window.get_width(), main_window.get_height()
        self.set_default_size(max(900, int(width * 0.9)), max(600, int(height * 0.9)))
        self._input = m
        # A later step of a merge ("Then merge back", merge_steps; owner 2026-12-16:
        # it looked like the first window coming back): said above everything, and
        # Cancel reads as skipping it. `_chosen`: closed by choosing a way.
        self._step = step
        self._chosen = False
        self._options: dict[Choice, Option] = {}
        self._choice: Choice | None = None
        self._checks: dict[Choice, Gtk.CheckButton] = {}
        self._row_choice: dict[Gtk.ListBoxRow, Choice] = {}
        self._texts: dict[Choice, tuple[Gtk.Label, Gtk.Label]] = {}
        self._after_child = "a"
        self._now_picture = None  # what "Now" shows (its empty rows follow "After")
        self._focused = False
        # M33: one message field per choice (what is typed stays), the ticks set.
        self._messages: dict[Choice, Gtk.TextView] = {}
        self._message_frames: dict[Choice, Gtk.Frame] = {}
        self._then: dict[Then, bool] = {}
        self._needs_message = False  # the choice shown has a message field
        # The ticks the table shows now that can be set: (button, reason, tick).
        self._ticks: dict[Then, tuple[Gtk.CheckButton, Gtk.Label, Tick]] = {}

        header = Adw.HeaderBar()
        self._sentence = Sentence()
        header.set_title_widget(self._sentence)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.GAP,
                       margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                       margin_top=layout.GAP, margin_bottom=layout.GAP)
        if step is not None:
            said = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER)
            said.append(Gtk.Label(label=step.heading, xalign=0, wrap=True, css_classes=["title-2"]))
            said.append(dialogs.step_notes(step))
            body.append(said)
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
        # merging into one you are not on (M32), whatever the ticks say.
        target = BranchKind.CURRENT if self._input.on is None else BranchKind.LOCAL
        self._now = MergeDrawing(kind, target)
        self._after_a, self._after_b = MergeDrawing(kind, target), MergeDrawing(kind, target)
        self._after = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE,
                                transition_duration=FADE_MS, hexpand=True, vhomogeneous=False,
                                interpolate_size=True)
        self._after.add_named(self._after_a, "a")
        self._after.add_named(self._after_b, "b")
        self._placeholder = Gtk.Label(label="Choose what should happen to see the result.", wrap=True,
                                      css_classes=["dim-label"], valign=Gtk.Align.START, xalign=0)
        self._after.add_named(self._placeholder, "none")
        # The titles and the columns' names as high as each other's, so that the rows
        # start at the same height and the same commits sit on the same line.
        self._header_groups = (Gtk.SizeGroup(mode=Gtk.SizeGroupMode.VERTICAL),
                               Gtk.SizeGroup(mode=Gtk.SizeGroupMode.VERTICAL))
        for drawing in (self._now, self._after_a, self._after_b):
            for group, widget in zip(self._header_groups, drawing.header):
                group.add_widget(widget)
        # Pointing at a commit in one picture lights it up in the other.
        self._now.connect("hovered", lambda _d, keys: self._light(keys))
        for drawing in (self._after_a, self._after_b):
            drawing.connect("hovered", lambda _d, keys: self._light(keys))
        box = Gtk.Box(spacing=layout.GAP, hexpand=True)
        box.append(self._now)
        box.append(Gtk.Label(label="→", valign=Gtk.Align.START, margin_top=layout.GAP,
                             css_classes=["title-2", "dim-label"]))
        box.append(self._after)
        return box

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
    def chosen(self) -> bool:
        """Closed by choosing a way (False: cancelled, Esc, or closed; for a later
        step of a merge, merge_steps, that step was skipped)."""
        return self._chosen

    @property
    def message(self) -> str:
        """The message of the commit the choice shown makes, stripped (a pack on the
        branch you are on: for Workspace and "Then commit"); "" without a field."""
        view = self._messages.get(self._choice) if self._needs_message else None
        if view is None:
            return ""
        buffer = view.get_buffer()
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False).strip()

    @property
    def then(self) -> frozenset[Then]:
        """The "Afterwards" ticks set for the choice shown (each opens its own dialog
        after the merge; nothing is pushed or deleted by the window)."""
        option = self._options.get(self._choice) if self._choice else None
        if option is None:
            return frozenset()
        return offered(table_rows(self._input, option), {t for t, on in self._then.items() if on})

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
        self._cancel = Gtk.Button(label=self._step.cancel if self._step else "Cancel")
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
        self._now_picture = now_picture(m)
        self._now.set_picture(self._now_picture)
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
            self._after.set_visible_child_name("none")
            self._now.set_offset(0)
        else:
            self._show_after()
        self._render_practice()

    def _show_after(self) -> None:
        """The "After" picture of the choice shown, with the ticks that will run drawn
        too (owner, 2026-12-16). The hidden one gets the new picture, then fades in."""
        if self._choice is None:
            return
        self._after_child = "b" if self._after_child == "a" else "a"
        target = self._after_a if self._after_child == "a" else self._after_b
        picture = after_picture(self._input, self._choice, self.then)
        target.set_picture(picture)
        self._after.set_visible_child_name(self._after_child)
        # "Now" moves down by the new commits on top of "After": the same commits on
        # the same line (owner, 2026-12-16).
        self._now.set_offset(new_on_top(self._now_picture, picture))

    def _render_practice(self) -> None:
        box = self._practice
        while (child := box.get_first_child()) is not None:
            box.remove(child)
        option = self._options.get(self._choice) if self._choice else None
        self._needs_message = False
        self._ticks = {}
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
        says "—"; a commit made here has its message field; the ticks only say what
        opens afterwards."""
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

            # The three columns share the room alike (owner, 2026-12-16: Commits took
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

            if not row.ticks:
                grid.attach(Gtk.Label(label="—", xalign=0, valign=Gtk.Align.START, hexpand=True,
                                      css_classes=["dim-label"]), 3, index, 1, 1)
            else:
                cell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER,
                               valign=Gtk.Align.START, hexpand=True)
                for tick in row.ticks:
                    cell.append(self._then_tick(tick))
                grid.attach(cell, 3, index, 1, 1)
        self._update_needs()
        return grid

    def _then_tick(self, tick: Tick) -> Gtk.Widget:
        """What to do after the merge; grey with its reason under it when it cannot
        be done now (owner, 2026-12-16: "the option grey, and why"); one that needs
        another tick is grey until that one is on (_update_needs)."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        button = Gtk.CheckButton(child=Gtk.Label(label=tick.label, xalign=0, wrap=True,
                                                 max_width_chars=CELL_CHARS))
        reason = Gtk.Label(xalign=0, wrap=True, max_width_chars=CELL_CHARS, visible=False,
                           css_classes=["caption", "dim-label"])
        box.append(button)
        box.append(reason)
        if tick.why_not is not None:
            button.set_sensitive(False)
            button.set_tooltip_text(tick.why_not)
            reason.set_label(tick.why_not)
            reason.set_visible(True)
        else:
            button.set_active(self._then.get(tick.then, False))
            button.connect("toggled", self._on_tick_toggled, tick.then)
            self._ticks[tick.then] = (button, reason, tick)
        return box

    def _on_tick_toggled(self, button: Gtk.CheckButton, then: Then) -> None:
        self._then[then] = button.get_active()
        self._update_needs()
        self._show_after()  # the ticks are drawn in "After"

    def _update_needs(self) -> None:
        """A tick that needs another one (delete after "Then commit", the Push page
        after "Then switch") is grey with why until that one is on; one that excludes
        another (merge back, delete) is grey while that one is on (Tick.blocked)."""
        on = {then for then in self._ticks if self._then.get(then, False)}
        for button, reason, tick in self._ticks.values():
            why = tick.blocked(on - {tick.then})
            button.set_sensitive(why is None)
            button.set_tooltip_text(why)
            reason.set_label(why or "")
            reason.set_visible(why is not None)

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

    def _light(self, keys) -> None:
        self._now.light_up(keys)
        for drawing in (self._after_a, self._after_b):
            drawing.light_up(keys)

    def _on_action(self, *_args) -> None:
        option = self._options.get(self._choice) if self._choice else None
        if option is None or not option.possible or (self._needs_message and not self.message):
            return
        self._chosen = True  # closed by choosing: not a skipped step
        self.emit("chosen", option)  # the main window reads self.facts and self.message
        self.close()
