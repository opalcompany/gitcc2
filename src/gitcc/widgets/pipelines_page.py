"""Pipelines page (M37, full spec §9 "M37 Pipelines", approved 2026-12-21): the
repository's saved pipelines, one shown at a time, its blocks one under the
other with a big "+" under the last (owner: "an empty page with a big +; each
time I add one, another appears under it"), suggested blocks faded above the "+".

States (git/pipelines.py): a draft is edited freely; "Start…" asks the window to
fetch the remotes the pipeline names, then locks it (`started`); a started one
changes only by its steps, or by "Abandon this run…" (nothing undone). Every
change is saved at once in the data folder (git/pipeline_store.py), so a started
run survives closing gitcc.

The next step's dry run (step 1's as a preview in a draft), Run…, Undo and the
restore point are asked of the window; the overview at the bottom is a comic
strip (pipeline_story). The page never runs git: the window does.

Shown instead, with the step that solves it: no branch, no commit yet, an
operation in progress, a folder that is not clean (new files included; owner,
2026-12-21), group mode (one repository at a time for now).
"""

from __future__ import annotations

from dataclasses import replace

from gi.repository import Adw, GObject, GLib, Graphene, Gtk

from gitcc.git.models import RepoState
from gitcc.git.pipeline_store import PipelineStore, name_problem, store_path
from gitcc.git.pipelines import (
    Action,
    Block,
    Noted,
    Pipeline,
    PipelineLocked,
    State,
    abandon,
    branch_at,
    check,
    context_of,
    current_at,
    edit,
    is_service,
    locals_at,
    next_step,
    preview_step,
    set_message,
    start,
    start_problem,
    started_on,
    state as state_of,
    step_done,
    step_waiting,
    stop_waiting,
    suggestions,
    undo_last,
    without_messages,
)
from gitcc.git.repo import Repo
from gitcc.widgets import dialogs, layout, pipeline_run, pipeline_text as words
from gitcc.widgets.pipeline_run import DryRun
from gitcc.widgets.branch_style import STATEMENT, accessible_label, set_group_tint
from gitcc.widgets.pipeline_block import DONE, DRAFT, LATER, NEXT, WAITING, BlockView, suggestion_view
from gitcc.widgets.pipeline_overview import PipelineOverview
from gitcc.widgets.pipeline_story import story
from gitcc.widgets.status_stack import StatusStack

ICON = "gitcc-pipeline-symbolic"
HINT = ("Each step runs alone, in order, when you say so. Once started, a pipeline is locked "
        "until its last step, or until you abandon the run.")


def _unique_name(taken: list[str]) -> str:
    n = 1
    while f"Pipeline {n}" in taken:
        n += 1
    return f"Pipeline {n}"


class PipelinesPage(Gtk.Box):
    __gtype_name__ = "GitccPipelinesPage"
    __gsignals__ = {
        # Start… confirmed: the window fetches the remotes, then calls started(name).
        "start-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "toast": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # S3a: the next step's dry run (the window calls set_dry_run), Run… with the
        # message written in the step, a step waiting on its conflicts to check.
        "dry-run-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, int)),
        "run-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, int, str)),
        "waiting-check-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # S4: Undo last step… (the window confirms, undoes, then calls step_undone).
        "undo-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # The restore point: Back to before the run… (the window confirms and runs it).
        "restore-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._repo: Repo | None = None
        self._state: RepoState | None = None
        self._store: PipelineStore | None = None
        self._pipelines: list[Pipeline] = []
        self._selected = 0
        self._group_mode = False
        self._filling = False  # the dropdown of names is being refilled: not a choice
        self._render_source = 0
        self._last_key: tuple | None = None  # what the page shows now (_shown_key)
        # The next step's dry run, by (pipeline, step); forgotten when the repository
        # as shown changes (a refresh with other branches, another step next).
        self._dry: dict[tuple[str, int], DryRun] = {}
        self._dry_asked: set[tuple[str, int]] = set()
        self._dry_base: tuple | None = None
        self._dry_version = 0
        self._dry_skipped = False  # a dry run was not asked because the page was hidden
        self.connect("map", lambda *_: self._on_map())
        # Steps folded or unfolded by the user, per pipeline name and step index
        # (owner, 2026-12-22); the rest follows words.folded_by_default.
        self._folds: dict[str, dict[int, bool]] = {}
        self._stack = StatusStack(self._build_body(), ICON)
        self.append(self._stack)

    # =========================================================================
    # Construction
    # =========================================================================

    def _build_body(self) -> Gtk.Widget:
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        statement = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER,
                            margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                            margin_top=layout.GAP, css_classes=[STATEMENT])
        self._statement = statement
        row = Gtk.Box(spacing=layout.INNER)
        row.append(Gtk.Label(label="Pipeline", css_classes=["heading"]))
        self._names = Gtk.DropDown(model=Gtk.StringList())
        accessible_label(self._names, "The pipeline shown")
        self._names.connect("notify::selected", lambda *_: self._on_name_chosen())
        row.append(self._names)
        def button(label: str, tooltip: str, handler) -> Gtk.Button:
            widget = Gtk.Button(label=label, tooltip_text=tooltip, css_classes=["flat"])
            widget.connect("clicked", lambda _b: handler())
            row.append(widget)
            return widget

        button("New…", "A new pipeline of this repository", self._new)
        self._rename_button = button("Rename…", "Rename this pipeline", self._rename)
        self._delete_button = button("Delete…", "Delete this pipeline", self._delete)
        self._fold_all_button = button("Fold all", "Show only the first line of every step",
                                       lambda: self._fold_all(True))
        self._unfold_all_button = button("Unfold all", "Show every step whole", lambda: self._fold_all(False))
        self._state_label = Gtk.Label(xalign=1, hexpand=True, css_classes=["heading"])
        row.append(self._state_label)
        statement.append(row)
        statement.append(Gtk.Label(label=HINT, xalign=0, wrap=True, css_classes=["dim-label"]))
        self._unpushed = Gtk.Label(xalign=0, wrap=True, visible=False, css_classes=["warning"])
        statement.append(self._unpushed)
        body.append(statement)

        self._blocks = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.GAP,
                               margin_top=layout.GAP, margin_bottom=layout.GAP)
        self._scroller = Gtk.ScrolledWindow(child=self._blocks, vexpand=True,
                                            hscrollbar_policy=Gtk.PolicyType.NEVER)
        body.append(self._scroller)
        # S5: the pipeline's own picture, under the blocks (a column per step).
        self._overview = PipelineOverview()
        self._overview.connect("column-clicked", lambda _o, index: self._scroll_to(index))
        body.append(self._overview)
        self._views: list[BlockView] = []

        bottom = Gtk.Box(spacing=layout.GAP, margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                         margin_top=layout.INNER, margin_bottom=layout.GAP)
        self._bottom_note = Gtk.Label(xalign=0, wrap=True, hexpand=True, css_classes=["dim-label"])
        bottom.append(self._bottom_note)
        self._undo_button = Gtk.Button(label="Undo last step…",
                                       tooltip_text="Put back what the last step done changed, where possible")
        self._undo_button.connect("clicked", lambda *_: self._current and self.emit("undo-requested",
                                                                                   self._current.name))
        bottom.append(self._undo_button)
        self._restore_button = Gtk.Button(label="Back to before the run…",
                                          tooltip_text="Every branch of this pipeline back where it was at Start "
                                                       "(pushes stay on the remote)")
        self._restore_button.connect("clicked", lambda *_: self._current and self.emit("restore-requested",
                                                                                         self._current.name))
        bottom.append(self._restore_button)
        self._abandon_button = Gtk.Button(label="Abandon this run…", css_classes=["destructive-action"])
        self._abandon_button.connect("clicked", lambda *_: self._abandon())
        bottom.append(self._abandon_button)
        self._start_button = Gtk.Button(label="Start…", css_classes=["suggested-action"])
        self._start_button.connect("clicked", lambda *_: self._start())
        bottom.append(self._start_button)
        body.append(bottom)
        return body

    # =========================================================================
    # Window API
    # =========================================================================

    def set_repo(self, repo: Repo | None) -> None:
        """Another repository: its own pipelines (never shared between repositories)."""
        self._repo, self._state = repo, None
        self._store = PipelineStore(store_path(repo.git_common_dir)) if repo is not None else None
        self._pipelines = self._store.load() if self._store is not None else []
        self._selected = 0
        self._folds = {}  # another repository: its steps start as the defaults say
        if self._store is not None and self._store.problems:
            self.emit("toast", " ".join(self._store.problems))
        self._render()

    def update(self, state: RepoState | None) -> None:
        self._state = state
        self._render()

    def set_group(self, palette_name: str | None) -> None:
        set_group_tint(self._statement, palette_name)

    def set_in_group(self, on: bool) -> None:
        """A linked group is open: one repository at a time for now (a message)."""
        self._group_mode = on
        self._render()

    def set_narrow(self, _narrow: bool) -> None:
        """The blocks wrap their line by themselves (WrapBox)."""

    def focus_default(self) -> bool:
        self._stack.focus_button()
        return False

    def pipeline(self, name: str) -> Pipeline | None:
        return next((p for p in self._pipelines if p.name == name), None)

    def started(self, name: str, at: Noted | None = None) -> None:
        """The window fetched the pipeline's remotes and noted the restore point
        (`at`): lock it (step 1 next)."""
        p = self.pipeline(name)
        if p is None or state_of(p) is State.STARTED:
            return
        self._forget_run_texts(name)
        self._replace(p, start(p, at))
        self.emit("toast", f"\"{name}\" started: step 1 is next")

    def set_dry_run(self, name: str, index: int, dry: DryRun) -> None:
        """A step's dry run; its default message shows in the step's box while the
        user has written none (never saved: made again by each dry run)."""
        self._dry[(name, index)] = dry
        self._dry_asked.discard((name, index))
        self._dry_version += 1
        self._render()

    def step_done(self, name: str, noted: Noted) -> None:
        p = self.pipeline(name)
        if p is not None and next_step(p) is not None:
            self._replace(p, step_done(p, noted))

    def step_waiting(self, name: str, noted: Noted) -> None:
        p = self.pipeline(name)
        if p is not None and next_step(p) is not None:
            self._replace(p, step_waiting(p, noted))

    def step_undone(self, name: str, message: str = "") -> None:
        """The window undid the last step done: it is the next one again; an undone
        commit's message goes back into its step."""
        p = self.pipeline(name)
        if p is None or p.run is None or not p.run.done:
            return
        back, _block, _noted = undo_last(p)
        index = len(back.run.done)
        self._dry.pop((name, index), None)
        if message:
            back = set_message(back, index, message)
        self._replace(p, back)

    def restored(self, name: str) -> None:
        """The window put every branch back where the run started: a draft again."""
        p = self.pipeline(name)
        if p is not None and p.run is not None:
            self._forget_run_texts(name)
            self._replace(p, abandon(p))

    def stop_waiting(self, name: str) -> None:
        p = self.pipeline(name)
        if p is not None:
            self._replace(p, stop_waiting(p))

    def _forget_run_texts(self, name: str) -> None:
        """The dry runs read for `name` (the messages written stay in its steps)."""
        for key in [k for k in self._dry if k[0] == name]:
            del self._dry[key]
        self._dry_asked = {k for k in self._dry_asked if k[0] != name}

    # =========================================================================
    # Rendering
    # =========================================================================

    @property
    def _current(self) -> Pipeline | None:
        return self._pipelines[self._selected] if 0 <= self._selected < len(self._pipelines) else None

    def _render(self) -> None:
        """Rebuilt after the current event: a dropdown that changed a block must not
        be destroyed inside its own signal."""
        if not self._render_source:
            self._render_source = GLib.idle_add(self._render_now)

    def _blocked(self) -> words.Blocked | None:
        """The page's refusal for the pipeline shown: a run waiting on its conflicts
        is exempt; a run whose next step is a Commit accepts the staged files it
        commits (pipeline_run.run_allowances)."""
        waiting, commit_next = pipeline_run.run_allowances(self._current)
        return words.blocked(self._state, waiting, commit_next)

    def _shown_key(self) -> tuple:
        """Everything the page shows. A refresh that changes none of it (gitcc
        refreshes whenever the window becomes active again, and opening a dropdown
        can make it so) must not rebuild the blocks: that destroyed the dropdown
        being opened, which closed at once (owner, 2026-12-21)."""
        state = self._state
        # Without the messages: typing one must not rebuild the box typed in.
        return (self._repo.root if self._repo else None, self._group_mode, self._selected,
                tuple(without_messages(p) for p in self._pipelines), self._blocked(),
                words.unpushed_note(state), context_of(state) if state is not None else None,
                state.head.oid if state is not None else None)

    def _on_map(self) -> None:
        """The page is shown: the dry runs skipped while it was hidden are asked
        now (the blocks are built again once, with them on their way)."""
        if self._dry_skipped:
            self._dry_skipped = False
            self._last_key = None
            self._render()

    def _render_now(self) -> bool:
        self._render_source = 0
        base = self._shown_key()
        if base != self._dry_base:
            # The repository or the pipelines as shown changed: every dry run is
            # read again (Run… reads it again anyway, on the state as it is then).
            self._dry_base = base
            self._dry.clear()
            self._dry_asked.clear()
            self._check_waiting()
        key = (base, self._dry_version)
        if key == self._last_key:
            return GLib.SOURCE_REMOVE
        self._last_key = key
        if self._repo is None:
            return GLib.SOURCE_REMOVE
        if self._group_mode:
            self._stack.show_message("One repository at a time",
                                     "Pipelines work on one repository for now: open a project alone "
                                     "(its menu in the sidebar, Open alone).")
            return GLib.SOURCE_REMOVE
        p = self._current
        blocked = self._blocked()
        if blocked is not None:
            self._stack.show_message(blocked.title, blocked.description, blocked.button, blocked.action)
            return GLib.SOURCE_REMOVE
        if self._state is None:
            return GLib.SOURCE_REMOVE
        self._stack.show_body()
        self._fill_names()
        note = words.unpushed_note(self._state)
        self._unpushed.set_label(note)
        self._unpushed.set_visible(bool(note))
        self._fill_blocks(p)
        self._fill_bottom(p)
        return GLib.SOURCE_REMOVE

    def _fill_names(self) -> None:
        self._filling = True
        model = self._names.get_model()
        model.splice(0, model.get_n_items(), [p.name for p in self._pipelines])
        self._names.set_selected(self._selected if self._pipelines else Gtk.INVALID_LIST_POSITION)
        self._filling = False
        self._names.set_sensitive(bool(self._pipelines))
        for button in (self._rename_button, self._delete_button):
            button.set_sensitive(self._current is not None)
        for button in (self._fold_all_button, self._unfold_all_button):
            button.set_sensitive(self._current is not None and bool(self._current.blocks))

    def _fill_blocks(self, p: Pipeline | None) -> None:
        while (child := self._blocks.get_first_child()) is not None:
            self._blocks.remove(child)
        self._views = []
        ctx = context_of(self._state)
        if p is None:
            self._state_label.set_label("")
            self._overview.show(None, ())
            self._blocks.append(self._plus("Your first pipeline", self._first_pipeline))
            return
        statuses: list[str] = []
        st = state_of(p)
        done = len(p.run.done) if p.run else 0
        waiting = p.run is not None and p.run.waiting is not None
        self._state_label.set_label(words.state_words(done, len(p.blocks), st is not State.DRAFT, waiting))
        editable = st is not State.STARTED
        problems = check(p.blocks, ctx) if editable else (None,) * len(p.blocks)
        preview = preview_step(p)
        for i, block in enumerate(p.blocks):
            if st is State.DRAFT:
                status = DRAFT
            elif i < done:
                status = DONE
            elif i == done:
                status = WAITING if waiting else NEXT
            else:
                status = LATER
            # Started: a step done says the branch you were on then (L4, review
            # 2026-12-22); the steps done changed the repository, so the branch you
            # are on is the real one from the next step on (pipelines.branch_at).
            cur = current_at(p.blocks, i, ctx.current) if editable else branch_at(p, i, ctx.current)
            key = (p.name, i)
            dry = None
            run: dict = {}
            if status == NEXT or (editable and i == preview and problems[i] is None):
                # The next step; in a draft, step 1 as a preview (owner, 2026-12-22).
                dry = self._dry.get(key)
                if dry is None and key not in self._dry_asked and not self.get_mapped():
                    # L1 (review 2026-12-22): never read a dry run for a page nobody
                    # sees (each refresh changing the branches would read it again);
                    # asked when the page is shown (_on_map).
                    self._dry_skipped = True
                elif dry is None and key not in self._dry_asked:
                    self._dry_asked.add(key)
                    GLib.idle_add(lambda k=key: self.emit("dry-run-requested", *k) and False)
                run = dict(dry=dry, preview=status != NEXT)
                if status == NEXT:
                    run.update(on_run=lambda text, k=key: self._run_step(*k, text),
                               on_dry_again=lambda k=key: self._dry_again(*k))
            # Every step that makes a commit, except one done in a run still going.
            if (editable or status != DONE) and pipeline_run.makes_commit(block, cur):
                run.update(self._message_args(block, dry, i))
            folds = self._folds.setdefault(p.name, {})
            run.update(folded=folds.get(i, words.folded_by_default(status)),
                       on_fold=lambda folded, f=folds, i=i: f.__setitem__(i, folded))
            view = BlockView(
                i + 1, block, ctx=ctx, current=cur, locals_=locals_at(p.blocks, i, ctx),
                service=is_service(p.blocks, i, ctx.current), problem=problems[i], editable=editable,
                status=status, first=i == 0, last=i == len(p.blocks) - 1,
                on_change=lambda b, i=i: self._edit_block(i, b),
                on_move=lambda delta, i=i: self._move_block(i, delta),
                on_remove=lambda i=i: self._remove_block(i), **run)
            # Pointing at a block lights its column of the overview up.
            hover = Gtk.EventControllerMotion()
            hover.connect("enter", lambda *_a, i=i: self._overview.light(i))
            hover.connect("leave", lambda *_a: self._overview.light(None))
            view.add_controller(hover)
            self._views.append(view)
            self._blocks.append(view)
            statuses.append(status)
        # The strip starts from the repository as it is now ("not there yet"); a run
        # from the branch you were on at Start (L4, review 2026-12-22: a done step's
        # chips were colored by the branch you are on now).
        told = story(p.blocks, ctx if editable else replace(ctx, current=started_on(p, ctx.current)))
        self._overview.show(told, statuses)
        if not editable:
            return
        end = current_at(p.blocks, len(p.blocks), ctx.current)
        for block in suggestions(p.blocks, ctx):
            blocks = (*p.blocks, block)
            self._blocks.append(suggestion_view(block, end, is_service(blocks, len(p.blocks), ctx.current),
                                                lambda b=block: self._add_block(b)))
        self._blocks.append(self._plus("Add a step", lambda: self._add_block(Block(Action.MERGE))))

    def _message_args(self, block: Block, dry: DryRun | None, index: int) -> dict:
        """The message box of a step that makes a commit (owner, 2026-12-22: also in
        a draft, saved with the pipeline): the user's text, else gitcc's proposal
        from the step's dry run, else empty until the step is next."""
        if block.message:
            note = "Your message, kept with the pipeline; it is used once, then the step proposes one again."
        elif dry is not None and dry.message:
            note = "gitcc's proposal: change it freely; what you write is kept with the pipeline."
        else:
            note = "Write it now, or leave it empty: gitcc proposes one when this is the next step."
        return dict(message=block.message or (dry.message if dry is not None else ""), message_note=note,
                    on_message=lambda text, i=index: self._set_message(i, text))

    def _set_message(self, index: int, text: str) -> None:
        """Saved as it is typed, without rebuilding the blocks (the box keeps its
        cursor); the page's drawing does not depend on it (_shown_key)."""
        p = self._current
        if p is None or not 0 <= index < len(p.blocks) or p.blocks[index].message == text:
            return
        self._pipelines[self._selected] = set_message(p, index, text)
        self._save()

    def _scroll_to(self, index: int) -> None:
        """A click on a column of the overview: its block at the top."""
        if not 0 <= index < len(self._views):
            return
        ok, point = self._views[index].compute_point(self._blocks, Graphene.Point())
        if ok:
            self._scroller.get_vadjustment().set_value(point.y)

    def _plus(self, text: str, on_click) -> Gtk.Widget:
        """The big "+" box under the last block."""
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=layout.INNER,
                          margin_top=layout.GAP, margin_bottom=layout.GAP)
        content.append(Gtk.Image(icon_name="list-add-symbolic", pixel_size=32))
        content.append(Gtk.Label(label=text, css_classes=["dim-label"]))
        button = Gtk.Button(child=content, margin_start=layout.PAGE_MARGIN, margin_end=layout.PAGE_MARGIN,
                            css_classes=["card"])
        accessible_label(button, text)
        button.connect("clicked", lambda _b: on_click())
        return button

    def _fill_bottom(self, p: Pipeline | None) -> None:
        st = state_of(p) if p is not None else None
        self._start_button.set_visible(p is not None and st is not State.STARTED)
        self._abandon_button.set_visible(st is State.STARTED)
        # The last step done, started or just finished; not while a merge waits.
        self._undo_button.set_visible(p is not None and p.run is not None and bool(p.run.done)
                                      and p.run.waiting is None)
        # The restore point: a run started by this version, with a step done.
        self._restore_button.set_visible(self._undo_button.get_visible() and p.run.start is not None)
        if p is None:
            self._bottom_note.set_label("")
            return
        if st is State.STARTED:
            waiting = p.run.waiting is not None
            self._bottom_note.set_label(
                "Waiting: resolve the conflicts outside gitcc and commit (or abort the merge); this page "
                "notices it by itself." if waiting else
                "Run… the next step when you are ready; each one asks once before it runs.")
            return
        problem = start_problem(p, context_of(self._state))
        self._start_button.set_sensitive(problem is None)
        if problem is not None:
            self._bottom_note.set_label(problem)
        elif st is State.FINISHED:
            self._bottom_note.set_label("Finished: every step is done. Start… runs it again from step 1.")
        else:
            remotes = sorted({b.remote for b in p.blocks if b.remote})
            self._bottom_note.set_label(
                f"Start… fetches {', '.join(remotes)} first, then locks the pipeline." if remotes
                else "Start… locks the pipeline; then its steps run one at a time.")

    # =========================================================================
    # Changes (every one saved at once)
    # =========================================================================

    def _save(self) -> None:
        if self._store is None:
            return
        try:
            self._store.save(self._pipelines)
        except OSError as exc:
            self.emit("toast", f"Pipelines could not be saved: {exc.strerror or 'the data folder is not writable'}")

    def _replace(self, old: Pipeline, new: Pipeline) -> None:
        if old not in self._pipelines:  # changed meanwhile (a dialog was open): nothing to do
            self._render()
            return
        self._pipelines[self._pipelines.index(old)] = new
        self._save()
        self._render()

    def _set_blocks(self, blocks: list[Block]) -> None:
        p = self._current
        if p is None:
            return
        try:
            self._replace(p, edit(p, blocks))
        except PipelineLocked as exc:
            self.emit("toast", str(exc))
            self._render()

    def _edit_block(self, index: int, block: Block) -> None:
        blocks = list(self._current.blocks)
        blocks[index] = block
        self._set_blocks(blocks)

    def _move_block(self, index: int, delta: int) -> None:
        blocks = list(self._current.blocks)
        other = index + delta
        if 0 <= other < len(blocks):
            blocks[index], blocks[other] = blocks[other], blocks[index]
            name = self._current.name
            self._folds[name] = words.moved_folds(self._folds.get(name, {}), index, other)
            self._set_blocks(blocks)

    def _remove_block(self, index: int) -> None:
        blocks = list(self._current.blocks)
        del blocks[index]
        name = self._current.name
        self._folds[name] = words.removed_folds(self._folds.get(name, {}), index)
        self._set_blocks(blocks)

    def _fold_all(self, folded: bool) -> None:
        """Fold all / Unfold all: every step of the pipeline shown, without
        rebuilding the blocks (a message being written keeps its cursor)."""
        p = self._current
        if p is None:
            return
        self._folds[p.name] = {i: folded for i in range(len(p.blocks))}
        for view in self._views:
            view.set_folded(folded)

    def _add_block(self, block: Block) -> None:
        self._set_blocks([*self._current.blocks, block])

    def _first_pipeline(self) -> None:
        """The empty page's "+": a pipeline with one step to choose (named
        "Pipeline 1"; Rename… gives it its own name)."""
        self._pipelines.append(Pipeline(_unique_name([p.name for p in self._pipelines]), (Block(Action.MERGE),)))
        self._selected = len(self._pipelines) - 1
        self._save()
        self._render()

    def _on_name_chosen(self) -> None:
        if self._filling:
            return
        selected = self._names.get_selected()
        if selected != Gtk.INVALID_LIST_POSITION and selected != self._selected:
            self._selected = selected
            self._render()

    # -- New, Rename, Delete ----------------------------------------------------------

    def _new(self) -> None:
        taken = [p.name for p in self._pipelines]

        def create(_response: str, texts: list[str]) -> None:
            self._pipelines.append(Pipeline(texts[0].strip()))
            self._selected = len(self._pipelines) - 1
            self._save()
            self._render()

        dialogs.form(self, "New pipeline", "A pipeline of this repository only.",
                     [("Name", _unique_name(taken))], lambda texts: name_problem(texts[0], taken),
                     [("create", "Create", Adw.ResponseAppearance.SUGGESTED)], create,
                     checked="create", default="create")

    def _rename(self) -> None:
        p = self._current
        if p is None:
            return
        taken = [q.name for q in self._pipelines if q is not p]

        def rename(_response: str, texts: list[str]) -> None:
            if self._current is p:
                new = texts[0].strip()
                if p.name in self._folds:
                    self._folds[new] = self._folds.pop(p.name)
                self._replace(p, replace(p, name=new))

        dialogs.form(self, "Rename pipeline", f"\"{p.name}\" gets a new name; its steps stay as they are.",
                     [("Name", p.name)], lambda texts: name_problem(texts[0], taken),
                     [("rename", "Rename", Adw.ResponseAppearance.SUGGESTED)], rename,
                     checked="rename", default="rename")

    def _delete(self) -> None:
        p = self._current
        if p is None:
            return
        running = state_of(p) is State.STARTED

        def delete() -> None:
            if p in self._pipelines:
                self._pipelines.remove(p)
                self._folds.pop(p.name, None)
                self._selected = max(0, min(self._selected, len(self._pipelines) - 1))
                self._save()
                self._render()

        dialogs.confirm(self, f"Delete \"{p.name}\"?",
                        f"Its {len(p.blocks)} steps are forgotten. Nothing changes in the repository"
                        + (": the steps already done stay done." if running else "."),
                        ("delete", "Delete"), delete)

    # -- Running (the window runs git) ---------------------------------------------

    def _run_step(self, name: str, index: int, message: str) -> None:
        """Run…, with the message box's text as it is now ("" for a step without one)."""
        self.emit("run-requested", name, index, message)

    def _dry_again(self, name: str, index: int) -> None:
        self._dry.pop((name, index), None)
        self._dry_asked.add((name, index))
        self._dry_version += 1
        self._render()
        self.emit("dry-run-requested", name, index)

    def _check_waiting(self) -> None:
        """After a refresh that changed something: a step waiting on its conflicts
        may be committed or aborted now (the window looks)."""
        for p in self._pipelines:
            if p.run is not None and p.run.waiting is not None:
                GLib.idle_add(lambda n=p.name: self.emit("waiting-check-requested", n) and False)

    # -- Start, Abandon ---------------------------------------------------------------

    def _start(self) -> None:
        p = self._current
        if p is None or self._state is None or start_problem(p, context_of(self._state)) is not None:
            return
        remotes = sorted({b.remote for b in p.blocks if b.remote})
        fetch = (f"gitcc fetches {', '.join(remotes)} first, so every step compares with what the "
                 "remotes have now. " if remotes else "")
        dialogs.confirm(self, f"Start \"{p.name}\"?",
                        fetch + "Then the pipeline is locked: its steps run one at a time, in order, and "
                        "it can be changed again only when it is finished or its run is abandoned.",
                        ("start", "Start"), lambda: self.emit("start-requested", p.name),
                        appearance=Adw.ResponseAppearance.SUGGESTED, default_action=True)

    def _abandon(self) -> None:
        p = self._current
        if p is None or state_of(p) is not State.STARTED:
            return
        done = len(p.run.done)
        kept = (f"Steps 1–{done} stay done" if done > 1 else "Step 1 stays done" if done == 1
                else "No step has run")
        dialogs.confirm(self, f"Abandon the run of \"{p.name}\"?",
                        f"{kept}: nothing is undone. The pipeline becomes a draft again, and can be "
                        "changed and started from step 1.",
                        ("abandon", "Abandon the run"),
                        lambda: (self._forget_run_texts(p.name), self._replace(p, abandon(p))))
