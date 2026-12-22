"""One block of a pipeline (M37): line 1 the dropdowns (action, way, branches,
remote), line 2 a generous description in plain words (owner, 2026-12-21), a
problem line in the warning color when the step cannot run, a "service" tag.
Tinted by direction like the pages (§4.11): a push in the remote's color, a
merge or commit in the color of the branch it changes (current teal, other
local blue). The view is rebuilt by the page after every change; it reports
changes through callbacks and never runs git.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace

from gi.repository import Adw, Gtk, Pango

from gitcc.git.pipelines import (
    FROM_REMOTE,
    Action,
    Block,
    Context,
    Way,
    remote_branch_choices,
    with_action,
    with_way,
)
from gitcc.widgets import layout, pipeline_text as words
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.branch_style import BranchChip, accessible_label, branch_dropdown, set_tint
from gitcc.widgets.confirm_text import Ref
from gitcc.widgets.merge_choice import after_picture, now_picture
from gitcc.widgets.merge_drawing import MergePictures
from gitcc.widgets.pipeline_run import DryRun
from gitcc.widgets.summaries import plural
from gitcc.widgets.type_pills import fill_type_pills, type_pills_box
from gitcc.widgets.wrap_box import WrapBox

CHOOSE = "Choose…"
ACTIONS = tuple(words.ACTION_LABELS)
WAYS = tuple(words.WAY_LABELS)

# How a block looks in the run (page): before any run, done, the one to run next,
# waiting for its conflicts, a later one.
DRAFT, DONE, NEXT, WAITING, LATER = "draft", "done", "next", "waiting", "later"
_STATUS = {
    DONE: ("object-select-symbolic", "Done"),
    NEXT: ("media-playback-start-symbolic", "Next"),
    WAITING: ("dialog-warning-symbolic", "Waiting: resolve the conflicts, commit, come back"),
}


def _strings(dropdown: Gtk.DropDown, options: Sequence[str], selected: str,
             on_pick: Callable[[str], None]) -> Gtk.DropDown:
    """Fill `dropdown` with CHOOSE plus `options`, select `selected`, then report
    every new choice (connected after the selection: building it reports nothing)."""
    labels = [CHOOSE, *options] if selected not in options else list(options)
    model = dropdown.get_model()
    model.splice(0, model.get_n_items(), labels)
    dropdown.set_selected(labels.index(selected) if selected in labels else 0)
    dropdown.connect("notify::selected", lambda d, _p: (
        labels[d.get_selected()] != CHOOSE and on_pick(labels[d.get_selected()])))
    return dropdown


def _plain(options: Sequence[str], selected: str, on_pick: Callable[[str], None], label: str) -> Gtk.DropDown:
    dropdown = Gtk.DropDown(model=Gtk.StringList())
    accessible_label(dropdown, label)
    return _strings(dropdown, options, selected, on_pick)


def _branches(options: Sequence[str], selected: str, on_pick: Callable[[str], None], label: str,
              current: str, remote: bool = False) -> Gtk.DropDown:
    """A searchable branch dropdown showing the chosen branch as a chip of its kind."""
    kind = BranchKind.REMOTE if remote else (BranchKind.CURRENT if selected == current else BranchKind.LOCAL)
    dropdown, _model = branch_dropdown(kind, lambda text: text != CHOOSE)
    accessible_label(dropdown, label)
    return _strings(dropdown, options, selected, on_pick)


def _word(text: str) -> Gtk.Label:
    return Gtk.Label(label=text, css_classes=["dim-label"])


class BlockView(Gtk.Frame):
    """`on_change(block)` with the edited block; `on_move(-1 | +1)`, `on_remove()`."""

    __gtype_name__ = "GitccPipelineBlock"

    def __init__(self, number: int, block: Block, *, ctx: Context, current: str, locals_: Sequence[str],
                 service: bool, problem: str | None, editable: bool, status: str,
                 on_change: Callable[[Block], None], on_move: Callable[[int], None],
                 on_remove: Callable[[], None], first: bool, last: bool,
                 dry: DryRun | None = None, preview: bool = False, message: str | None = None,
                 message_note: str = "", on_message: Callable[[str], None] | None = None,
                 on_run: Callable[[str], None] | None = None, on_dry_again: Callable[[], None] | None = None,
                 folded: bool = False, on_fold: Callable[[bool], None] | None = None):
        """`dry` with `preview`: step 1 of a draft, read on the repository as it
        is now (its drawing; no Run…). `message`: the text of the new commit's box
        (None: no box); `on_run` gets the box's text as it is when Run… is
        clicked. `folded` (owner, 2026-12-22: blocks must fold): only line 1,
        the warnings and Run… show; `on_fold(folded)` when the user toggles it."""
        super().__init__(margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN)
        self._block, self._ctx, self._current = block, ctx, current
        self._locals, self._editable, self._on_change = tuple(locals_), editable, on_change
        self._message_view: Gtk.TextView | None = None
        self._on_fold = on_fold
        set_tint(self, words.tint_kind(block, current))
        if status == LATER:
            self.add_css_class("dim-label")  # future steps faded

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER, margin_start=layout.GAP,
                      margin_end=layout.GAP, margin_top=layout.GAP, margin_bottom=layout.GAP)
        self.set_child(box)

        top = Gtk.Box(spacing=layout.GAP)
        self._fold_button = Gtk.Button(css_classes=["flat", "circular"], valign=Gtk.Align.START)
        self._fold_button.connect("clicked", lambda _b: self._toggle())
        top.append(self._fold_button)
        top.append(Gtk.Label(label=str(number), css_classes=["title-3"], valign=Gtk.Align.START,
                             tooltip_text=f"Step {number}"))
        line = WrapBox(spacing=layout.INNER, hexpand=True)
        for part in self._line(block):
            part.set_sensitive(editable and part.get_sensitive())
            line.append(part)
        top.append(line)
        if service:
            tag = Gtk.Label(label="service", css_classes=["gitcc-pill", "caption"], valign=Gtk.Align.START,
                            tooltip_text="A service step: it realigns branches after this pipeline's own work")
            top.append(tag)
        if status in _STATUS:
            icon, text = _STATUS[status]
            mark = Gtk.Box(spacing=4, valign=Gtk.Align.START,
                           css_classes=["warning"] if status == WAITING else ["accent"] if status == NEXT else [])
            mark.append(Gtk.Image(icon_name=icon))
            mark.append(Gtk.Label(label=text, css_classes=["caption-heading"]))
            top.append(mark)
        if editable:
            top.append(self._edit_buttons(on_move, on_remove, first, last))
        box.append(top)

        facts = dry.facts if dry is not None else None
        told = words.describe_parts(block, current, facts)
        if told.conflicts:
            # Owner, 2026-12-21: "write it big"; the step can still run. Shown folded too.
            box.append(_note(told.conflicts, "dialog-error-symbolic", ["error", "title-4"]))
        # What folds: the description, the dry run's drawing and lists, the message.
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER)
        body.append(description_view(told))
        if dry is not None:
            if preview:
                body.append(Gtk.Label(label="Preview on the repository as it is now: Start… fetches and checks "
                                            "it again.", xalign=0, wrap=True, css_classes=["caption", "dim-label"]))
            for part in _dry_parts(dry):
                body.append(part)
        if message is not None and on_message is not None:
            message_box, self._message_view = _message_box(message, message_note, on_message)
            body.append(message_box)
        self._body = Gtk.Revealer(child=body, transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN)
        box.append(self._body)
        problem = problem or (dry.problem if dry is not None else None)
        if problem:
            box.append(_note(problem, "dialog-warning-symbolic", ["warning"]))  # shown folded too
        self.set_folded(folded, animate=False)
        if on_run is not None:
            box.append(self._run_row(dry, problem, lambda: on_run(self.message_text()), on_dry_again))

    @property
    def folded(self) -> bool:
        return not self._body.get_reveal_child()

    def set_folded(self, folded: bool, animate: bool = True) -> None:
        """Fold or unfold (Fold all / Unfold all call it without rebuilding)."""
        duration = self._body.get_transition_duration()
        if not animate:
            self._body.set_transition_duration(0)
        self._body.set_reveal_child(not folded)
        self._body.set_transition_duration(duration)
        text = "Unfold this step" if folded else "Fold this step"
        self._fold_button.set_icon_name("pan-end-symbolic" if folded else "pan-down-symbolic")
        self._fold_button.set_tooltip_text(text)
        accessible_label(self._fold_button, text)

    def _toggle(self) -> None:
        self.set_folded(not self.folded)
        if self._on_fold is not None:
            self._on_fold(self.folded)

    def message_text(self) -> str:
        """What the message box holds now ("" without a box)."""
        if self._message_view is None:
            return ""
        buffer = self._message_view.get_buffer()
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)

    @staticmethod
    def _run_row(dry: DryRun | None, problem: str | None, on_run: Callable[[], None],
                 on_dry_again: Callable[[], None] | None) -> Gtk.Widget:
        """The next step's dry run and its buttons: "Dry run again", "Run…"."""
        row = Gtk.Box(spacing=layout.GAP)
        if dry is None:
            state = Gtk.Box(spacing=layout.INNER, hexpand=True)
            state.append(Gtk.Spinner(spinning=True))
            state.append(Gtk.Label(label="Dry run…", css_classes=["dim-label"]))
        else:
            # Neutral, never success green (§4.6: a dry run only predicts).
            text = "Dry run: it cannot run as it is." if problem else "Dry run: ready."
            if dry.facts.conflicts and not problem:
                text = "Dry run: it can run, with conflicts to resolve."
            state = Gtk.Label(label=text, xalign=0, hexpand=True, css_classes=["dim-label"])
        row.append(state)
        if on_dry_again is not None:
            again = Gtk.Button(label="Dry run again", css_classes=["flat"], sensitive=dry is not None)
            again.connect("clicked", lambda _b: on_dry_again())
            row.append(again)
        run = Gtk.Button(label="Run…", css_classes=["suggested-action"],
                         sensitive=dry is not None and not problem)
        run.connect("clicked", lambda _b: on_run())
        row.append(run)
        return row

    # -- line 1 ---------------------------------------------------------------------

    def _changed(self, block: Block) -> None:
        if block != self._block:
            self._on_change(block)

    def _set(self, **values) -> None:
        self._changed(replace(self._block, **values))

    def _line(self, block: Block) -> list[Gtk.Widget]:
        ctx, cur, b = self._ctx, self._current, block
        action = _plain([words.ACTION_LABELS[a] for a in ACTIONS], words.ACTION_LABELS[b.action],
                        lambda label: self._changed(with_action(
                            next(a for a in ACTIONS if words.ACTION_LABELS[a] == label), ctx, cur)),
                        "Action")
        parts: list[Gtk.Widget] = [action]
        if b.action is Action.MERGE:
            labels = [words.WAY_LABELS[w][0] for w in WAYS]
            way = _plain(labels, words.WAY_LABELS[b.way][0] if b.way else CHOOSE,
                         lambda label: self._changed(with_way(b, WAYS[labels.index(label)], ctx, cur)),
                         "How to merge")
            if b.way is not None:
                way.set_tooltip_text(words.WAY_LABELS[b.way][1])
            parts.append(way)
            if b.way in FROM_REMOTE:
                parts += [_word("from"), *self._remote_parts(b, b.target)]
                if b.way is Way.PULL:
                    parts += [_word("into"), self._local(b.target, "target", "The branch that receives")]
                else:
                    parts += [_word("replacing"), self._local(b.target, "target", "The branch overwritten")]
            elif b.way is not None:
                parts += [_word("from"), self._local(b.source, "source", "The branch to merge"),
                          _word("back into" if b.way is Way.BACK else "into"),
                          self._local(b.target, "target", "The branch that receives")]
        elif b.action is Action.SWITCH:
            parts += [_word("to"), self._local(b.target, "target", "The branch to switch to")]
        elif b.action is Action.COMMIT:
            parts += [_word("on"), self._local(b.target, "target", "The branch to commit on")]
        elif b.action is Action.PUSH:
            parts += [self._local(b.source, "source", "The branch to push"), _word("to"),
                      *self._remote_parts(b, b.source)]
        elif b.action is Action.NEW_BRANCH:
            parts += [self._name_entry(b), _word("from"), self._local(b.source, "source", "Where it starts")]
            switch = Gtk.CheckButton(label="and switch to it", active=b.switch)
            switch.connect("toggled", lambda c: self._set(switch=c.get_active()))
            parts.append(switch)
        else:
            parts.append(self._local(b.target, "target", "The branch to delete"))
            remote = Gtk.CheckButton(label="and its remote branch (its upstream)", active=b.with_remote,
                                     tooltip_text="Only when the two are in sync and the branch is not "
                                                  "protected: the rules of Delete branch…")
            remote.connect("toggled", lambda c: self._set(with_remote=c.get_active()))
            parts.append(remote)
        return parts

    def _local(self, selected: str, field: str, label: str) -> Gtk.DropDown:
        return _branches(self._locals, selected, lambda name: self._set(**{field: name}), label, self._current)

    def _remote_parts(self, b: Block, local: str) -> list[Gtk.Widget]:
        def pick_remote(name: str) -> None:
            # The local branch's upstream when it is on that remote, else the same name.
            upstream = self._ctx.upstreams.get(local)
            self._set(remote=name, remote_branch=upstream[1] if upstream and upstream[0] == name else local)

        remote = _plain(sorted(self._ctx.remotes), b.remote, pick_remote, "Remote")
        names = remote_branch_choices(self._ctx, b.remote, local if b.action is Action.PUSH else "")
        branch = _branches(names, b.remote_branch, lambda name: self._set(remote_branch=name),
                           "The remote branch", self._current, remote=True)
        branch.set_sensitive(bool(b.remote))
        return [remote, _word("/"), branch]

    def _name_entry(self, b: Block) -> Gtk.Entry:
        entry = Gtk.Entry(text=b.target, placeholder_text="new branch name", width_chars=18)
        accessible_label(entry, "The new branch's name")
        entry.connect("activate", lambda e: self._set(target=e.get_text().strip()))
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", lambda _c: self._set(target=entry.get_text().strip()))
        entry.add_controller(focus)
        return entry

    def _edit_buttons(self, on_move: Callable[[int], None], on_remove: Callable[[], None],
                      first: bool, last: bool) -> Gtk.Widget:
        buttons = Gtk.Box(spacing=2, valign=Gtk.Align.START)
        for icon, text, sensitive, callback in (
                ("go-up-symbolic", "Move up", not first, lambda: on_move(-1)),
                ("go-down-symbolic", "Move down", not last, lambda: on_move(1)),
                ("user-trash-symbolic", "Remove this step", True, on_remove)):
            button = Gtk.Button(icon_name=icon, tooltip_text=text, sensitive=sensitive, css_classes=["flat"])
            accessible_label(button, text)
            button.connect("clicked", lambda _b, c=callback: c())
            buttons.append(button)
        return buttons


def _dry_parts(dry: DryRun) -> list[Gtk.Widget]:
    """What the next step's dry run read, shown in its block (S3b): a merge's
    "Now → After" drawing (the "Merge…" window's own pair); a push's files by type
    and every commit it sends, as the Push page lists them (the commits shown are
    the commits sent, §3), with the fetch it compares with."""
    parts: list[Gtk.Widget] = []
    m = dry.merge
    if m is not None and dry.option is not None and dry.option.possible:
        target = BranchKind.CURRENT if m.on is None else BranchKind.LOCAL
        pictures = MergePictures(m.source_kind, target, placeholder="")
        pictures.show_now(now_picture(m))
        pictures.show_after(after_picture(m, dry.option.choice))
        parts.append(Gtk.Expander(label="Now → After", expanded=True, child=pictures))
    out = dry.outgoing
    if out is not None:
        files = out.changes.files if out.changes is not None else ()
        if files:
            pills = type_pills_box()
            fill_type_pills(pills, files)  # no tree: the pills only count
            parts.append(pills)
        if out.commits:
            more = " (and older ones)" if out.truncated else ""
            label = f"{plural(len(out.commits), 'commit')} to send{more}"
            lines = Gtk.Label(label="\n".join(f"{c.short}  {c.summary}" for c in out.commits), xalign=0,
                              selectable=True, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                              css_classes=["monospace"])
            parts.append(Gtk.Expander(label=label, child=lines))
    if dry.fetched and out is not None:
        parts.append(Gtk.Label(label=f"Compared with the remote as {dry.fetched}"
                               + (": Run… asks to fetch again first." if dry.stale else "."),
                               xalign=0, wrap=True, css_classes=["caption", "dim-label"]))
    return parts


def _note(text: str, icon: str, classes: list[str]) -> Gtk.Widget:
    row = Gtk.Box(spacing=layout.INNER, css_classes=classes)
    row.append(Gtk.Image(icon_name=icon, valign=Gtk.Align.START))
    row.append(Gtk.Label(label=text, xalign=0, wrap=True, hexpand=True, wrap_mode=Pango.WrapMode.WORD_CHAR))
    return row


def sentence(parts: Sequence[words.Part], *, caption: bool = False, dim: bool = False, hexpand: bool = True,
             max_natural: int | None = None) -> Gtk.Widget:
    """Words and chips that wrap like text (owner, 2026-12-22: every branch and
    remote branch as its chip in its color, §4.11): one piece per word, a chip
    with the punctuation written against it kept together (pipeline_text.atoms);
    counts in bold. The whole sentence is the accessible name."""
    box = WrapBox(spacing=4, row_spacing=2, hexpand=hexpand, max_natural=max_natural)
    extra = (["caption"] if caption else []) + (["dim-label"] if dim else [])
    for atom in words.atoms(parts):
        pieces = [_piece(p, extra) for p in atom]
        if len(pieces) == 1:
            box.append(pieces[0])
        else:
            glued = Gtk.Box(valign=Gtk.Align.CENTER)
            for piece in pieces:
                glued.append(piece)
            box.append(glued)
    accessible_label(box, words.plain(parts))
    return box


def _piece(part: words.Part, extra: list[str]) -> Gtk.Widget:
    if isinstance(part, Ref):
        return BranchChip(part.name, part.kind)
    if isinstance(part, words.Strong):
        return Gtk.Label(label=part.text, valign=Gtk.Align.CENTER, css_classes=["heading", *extra])
    return Gtk.Label(label=part, valign=Gtk.Align.CENTER, css_classes=list(extra))


def description_view(told: words.Description, caption: bool = False) -> Gtk.Widget:
    """A block's description in three parts: what happens; where you are (dim);
    whether it can be undone, with its icon (the warning color when it cannot)."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER)
    box.append(sentence(told.what, caption=caption))
    if told.where:
        box.append(sentence(told.where, caption=caption, dim=True))
    undo = Gtk.Box(spacing=layout.INNER, css_classes=[] if told.undoable else ["warning"])
    undo.append(Gtk.Image(icon_name="edit-undo-symbolic" if told.undoable else "dialog-warning-symbolic",
                          valign=Gtk.Align.START))
    undo.append(Gtk.Label(label=told.undo, xalign=0, wrap=True, hexpand=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                          css_classes=(["caption"] if caption else []) + ([] if not told.undoable else ["dim-label"])))
    box.append(undo)
    return box


def _message_box(text: str, note: str, on_message: Callable[[str], None]) -> tuple[Gtk.Widget, Gtk.TextView]:
    """The new commit's message, editable (owner, 2026-12-21), saved with the
    pipeline as it is typed (owner, 2026-12-22); `note` says where the text comes
    from (gitcc's proposal, or that one comes when the step is next)."""
    view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=layout.INNER, bottom_margin=layout.INNER,
                        left_margin=layout.INNER, right_margin=layout.INNER)
    view.get_buffer().set_text(text)
    view.get_buffer().connect("changed", lambda b: on_message(b.get_text(b.get_start_iter(), b.get_end_iter(), False)))
    accessible_label(view, "The new commit's message")
    scroller = Gtk.ScrolledWindow(child=view, min_content_height=72, max_content_height=160,
                                  propagate_natural_height=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER)
    box.append(Gtk.Label(label="Message of the new commit", xalign=0, css_classes=["heading"]))
    box.append(Gtk.Frame(child=scroller))
    if note:
        box.append(Gtk.Label(label=note, xalign=0, wrap=True, css_classes=["caption", "dim-label"]))
    return box, view


def suggestion_view(block: Block, current: str, service: bool, on_add: Callable[[], None]) -> Gtk.Widget:
    """A suggested block (owner: suggestions are a help, any block can be added):
    faded, its title, "+ Add"."""
    row = Gtk.Box(spacing=layout.GAP, margin_start=layout.GAP, margin_end=layout.INNER,
                  margin_top=layout.INNER, margin_bottom=layout.INNER)
    frame = Gtk.Frame(child=row, margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN)
    text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, css_classes=["dim-label"])
    text.append(Gtk.Label(label="Suggested: " + words.title(block) + (" (service)" if service else ""),
                          xalign=0, wrap=True, css_classes=["heading"]))
    text.append(sentence(words.describe_parts(block, current).what, caption=True))
    row.append(text)
    add = Gtk.Button(valign=Gtk.Align.CENTER, css_classes=["flat"])
    add.set_child(Adw.ButtonContent(icon_name="list-add-symbolic", label="Add"))
    accessible_label(add, f"Add: {words.title(block)}")
    add.connect("clicked", lambda _b: on_add())
    row.append(add)
    return frame
