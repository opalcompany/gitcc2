"""The Pipelines page (M37 S2): what it reads from the repository, when it refuses
to show the pipelines, the editor's choices and defaults, the blocks' tints, and
how the page is wired. Pure rules and source scans: no display."""

from __future__ import annotations

from pathlib import Path

from conftest import SRC, method_body
from gitcc.git.models import (
    BranchHeader,
    FileChange,
    Identity,
    LocalBranch,
    Operation,
    RemoteBranch,
    RemoteInfo,
    RepoState,
    StatusResult,
)
from gitcc.git.pipelines import (
    Action,
    Block,
    Context,
    Way,
    context_of,
    locals_at,
    remote_branch_choices,
    split_remote_ref,
    unsaved_work,
    with_action,
    with_way,
)
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.pipeline_text import blocked, tint_kind, unpushed_note


def state(changes=(), head: str | None = "develop_local", oid: str | None = "a" * 40,
          operation=Operation.NONE, ahead=None) -> RepoState:
    return RepoState(
        root=Path("/repo"),
        status=StatusResult(BranchHeader(oid, head, "nas/develop_local", ahead, 0 if ahead else None),
                            tuple(changes)),
        local_branches=(LocalBranch("develop_local", "nas/develop_local", True),
                        LocalBranch("develop", "origin/develop", False),
                        LocalBranch("spike", None, False),
                        LocalBranch("x", "team/nas/x", False)),
        remote_branches=(RemoteBranch("origin/develop", "origin", "develop"),
                         RemoteBranch("nas/develop_local", "nas", "develop_local"),
                         RemoteBranch("team/nas/x", "team/nas", "x")),
        remotes=(RemoteInfo("origin", None, ()), RemoteInfo("nas", None, ()), RemoteInfo("team/nas", None, ())),
        identity=Identity(None, None), operation=operation, last_fetch=None,
        compare_ref=None, compare_ahead=None, compare_behind=None,
    )


def change(path: str, kind: str = "ordinary") -> FileChange:
    return FileChange(path, ".", "M", kind)


def test_context_reads_branches_remotes_and_upstreams():
    """The checks and suggestions work on what the last refresh read; an upstream
    is split by the longest remote name, so a remote called "team/nas" is not
    taken for "team"."""
    ctx = context_of(state())
    assert ctx.current == "develop_local"
    assert ctx.locals == {"develop_local", "develop", "spike", "x"}
    assert ctx.upstreams == {"develop_local": ("nas", "develop_local"), "develop": ("origin", "develop"),
                             "x": ("team/nas", "x")}
    assert ("origin", "develop") in ctx.remote_branches
    assert split_remote_ref("team/nas/x", ["team", "team/nas"]) == ("team/nas", "x")
    assert split_remote_ref("elsewhere/x", ["origin"]) is None


def test_new_files_count_as_work_not_ignored_ones():
    """Owner, 2026-12-21: "new files count too, absolutely: you don't know how
    many I lost". Untracked files block the pipelines like changed ones; ignored
    and unchanged rows (shown by the Workspace's filters) do not."""
    assert unsaved_work(state([change("new.txt", "untracked")])) == 1
    assert unsaved_work(state([change(".env", "ignored"), change("a.py", "unchanged")])) == 0
    shown = blocked(state([change("new.txt", "untracked")]))
    assert shown.title == "Commit everything first" and "1 file" in shown.description
    assert shown.action == "win.show-commit"


def test_the_page_refuses_what_a_pipeline_cannot_work_on():
    """Everything that can be prevented is prevented: a detached HEAD, a branch
    without commits, an operation in progress; a clean repository on a branch
    shows the pipelines."""
    assert blocked(state()) is None
    assert "detached" in blocked(state(head=None)).title
    assert blocked(state(oid=None)).title == "No commits yet"
    assert "merge is in progress" in blocked(state(operation=Operation.MERGE)).title


def test_a_run_waiting_for_its_conflicts_is_not_blocked_by_them():
    """Owner: conflicts are resolved outside gitcc and the run waits on that
    step: the folder holds the merge being resolved, so neither the operation in
    progress nor the changed files hide the pipeline then."""
    conflicted = state([change("a.py", "unmerged")], operation=Operation.MERGE)
    assert blocked(conflicted) is not None
    assert blocked(conflicted, waiting=True) is None


def test_unpushed_commits_are_a_warning_only():
    """Commits not pushed yet are often what a pack takes: said, never blocking."""
    assert "3 commits not pushed" in unpushed_note(state(ahead=3))
    assert blocked(state(ahead=3)) is None
    assert unpushed_note(state()) == ""


def test_editor_offers_the_branches_that_exist_at_that_step():
    """A block can name a branch an earlier step creates, never one an earlier
    step deletes."""
    ctx = Context("develop_local", frozenset({"develop_local", "develop"}))
    blocks = (Block(Action.NEW_BRANCH, target="next", source="develop"),
              Block(Action.DELETE_BRANCH, target="develop"),
              Block(Action.SWITCH))
    assert locals_at(blocks, 0, ctx) == ("develop", "develop_local")
    assert locals_at(blocks, 2, ctx) == ("develop_local", "next")


def test_push_offers_the_branch_name_the_remote_does_not_have_yet():
    """A push may create the remote branch: the local name comes first among the
    remote's branches when it is not there yet ("not there yet" in the overview)."""
    ctx = context_of(state())
    assert remote_branch_choices(ctx, "nas", "spike") == ("spike", "develop_local")
    assert remote_branch_choices(ctx, "origin", "develop") == ("develop",)


def test_new_blocks_fill_only_the_obvious_names():
    """A commit on the branch you are on, a push of it where it goes by default,
    a new branch from it; the rest chosen by the user, never guessed."""
    ctx = context_of(state())
    assert with_action(Action.COMMIT, ctx, "develop_local") == Block(Action.COMMIT, target="develop_local")
    assert with_action(Action.PUSH, ctx, "develop_local") == Block(
        Action.PUSH, source="develop_local", remote="nas", remote_branch="develop_local")
    assert with_action(Action.MERGE, ctx, "develop_local") == Block(Action.MERGE)
    assert with_action(Action.DELETE_BRANCH, ctx, "develop_local") == Block(Action.DELETE_BRANCH)


def test_changing_the_way_keeps_what_still_makes_sense():
    """Pull and Overwrite take a remote branch (the receiving branch's upstream;
    Overwrite only the branch you are on); back to a local way the remote goes."""
    ctx = context_of(state())
    pack = Block(Action.MERGE, Way.PACK, source="develop_local", target="develop")
    pull = with_way(pack, Way.PULL, ctx, "develop_local")
    assert (pull.target, pull.remote, pull.remote_branch, pull.source) == ("develop", "origin", "develop", "")
    overwrite = with_way(pack, Way.OVERWRITE, ctx, "develop_local")
    assert (overwrite.target, overwrite.remote, overwrite.remote_branch) == ("develop_local", "nas", "develop_local")
    tie = with_way(pull, Way.TIE, ctx, "develop_local")
    assert (tie.way, tie.remote, tie.remote_branch, tie.target) == (Way.TIE, "", "", "develop")


def test_blocks_are_tinted_by_direction():
    """§4.11, the pages' rule: a push toward the remote (purple), a merge or commit
    in the color of the branch it changes (current teal, other local blue)."""
    assert tint_kind(Block(Action.PUSH, source="develop"), "develop_local") is BranchKind.REMOTE
    pack = Block(Action.MERGE, Way.PACK, source="develop_local", target="develop")
    assert tint_kind(pack, "develop_local") is BranchKind.LOCAL
    assert tint_kind(pack, "develop") is BranchKind.CURRENT
    assert tint_kind(Block(Action.SWITCH, target="develop"), "develop_local") is None


def test_a_refresh_that_changes_nothing_keeps_the_blocks():
    """Owner, 2026-12-21: the action dropdown closed as soon as it opened. gitcc
    refreshes whenever the window becomes active again (opening a dropdown can do
    it), and the page rebuilt every block on each refresh, destroying the open
    dropdown. The page now rebuilds only when what it shows changed."""
    page = (SRC / "widgets" / "pipelines_page.py").read_text(encoding="utf-8")
    render = page.split("def _render_now")[1].split("\n    def ")[0]
    assert render.index("if key == self._last_key:") < render.index("self._fill_blocks(")
    key = page.split("def _shown_key")[1].split("\n    def ")[0]
    for part in ("self._pipelines", "self._selected", "self._blocked()", "context_of(state)", "self._group_mode"):
        assert part in key, part
    # The refusal in the key is the one the page shows (one helper for both).
    assert "self._blocked()" in render and "words.blocked(" in page.split("def _blocked")[1].split("\n    def ")[0]


def test_no_dry_run_is_read_while_the_page_is_hidden():
    """L1 (review 2026-12-22): the page read dry runs (merge-tree, an overwrite's
    plan) after every refresh that changed the branches, also while nobody saw it.
    A hidden page asks none and notes it; shown again, it asks them once."""
    page = (SRC / "widgets" / "pipelines_page.py").read_text(encoding="utf-8")
    blocks = page.split("def _fill_blocks")[1].split("\n    def ")[0]
    hidden = blocks.index("and not self.get_mapped():")
    assert hidden < blocks.index('self.emit("dry-run-requested", *k)')
    assert "self._dry_skipped = True" in blocks[hidden:blocks.index('self.emit("dry-run-requested", *k)')]
    assert 'self.connect("map", lambda *_: self._on_map())' in page
    on_map = page.split("def _on_map")[1].split("\n    def ")[0]
    assert "if self._dry_skipped:" in on_map and "self._last_key = None" in on_map and "self._render()" in on_map


def test_the_strip_of_a_run_starts_where_the_run_started():
    """L4 (review 2026-12-22): a run's comic strip and its steps count the branch
    you are on from where the run started (pipelines.started_on / branch_at), not
    from the branch you are on now."""
    page = (SRC / "widgets" / "pipelines_page.py").read_text(encoding="utf-8")
    blocks = page.split("def _fill_blocks")[1].split("\n    def ")[0]
    assert "replace(ctx, current=started_on(p, ctx.current))" in blocks
    assert "else branch_at(p, i, ctx.current)" in blocks


def test_folded_steps_follow_their_step_when_moved_or_removed():
    """Owner, 2026-12-22: the blocks must fold. A step done starts folded, the
    others open; what the user chose goes with the step when it is moved up or
    down or a step before it is removed (never onto another step)."""
    from gitcc.widgets.pipeline_text import folded_by_default, moved_folds, removed_folds
    assert folded_by_default("done") and not folded_by_default("next") and not folded_by_default("draft")
    assert moved_folds({0: True, 2: False}, 0, 1) == {1: True, 2: False}
    assert moved_folds({0: True, 1: False}, 1, 0) == {0: False, 1: True}
    assert removed_folds({0: True, 1: False, 3: True}, 1) == {0: True, 2: True}


def test_blocks_fold_without_a_rebuild_and_keep_the_warnings_shown():
    """Folding shows only line 1 of a step; a problem, predicted conflicts and
    Run… stay visible (a blocked step is never hidden: §4.16). Fold all / Unfold
    all act on the blocks shown without rebuilding them (a message being typed
    keeps its cursor); the choices are not stored."""
    block = (SRC / "widgets" / "pipeline_block.py").read_text(encoding="utf-8")
    init = block.split("def __init__")[1].split("\n    def ")[0]
    assert init.index("told.conflicts, \"dialog-error-symbolic\"") < init.index("self._body = Gtk.Revealer(")
    assert init.index("self._body = Gtk.Revealer(") < init.index("_note(problem, \"dialog-warning-symbolic\"")
    assert init.index("box.append(self._body)") < init.index("box.append(self._run_row(")
    assert "body.append(description_view(told))" in init and "body.append(message_box)" in init
    page = (SRC / "widgets" / "pipelines_page.py").read_text(encoding="utf-8")
    fold_all = page.split("def _fold_all")[1].split("\n    def ")[0]
    assert "view.set_folded(folded)" in fold_all and "_render" not in fold_all and "_save" not in fold_all


def test_the_overview_cards_are_one_size_on_a_dark_board():
    """Owner, 2026-12-22: "cards all of one size, on a different background, black
    I'd suggest". One size group makes every card as big as the biggest; the
    board's color is in the configuration (black by default, §4.12); the cards
    are opaque on it, so their tint keeps the contrast it has elsewhere; the ▶
    between them is black or white, whichever reads on the board."""
    from gitcc import config
    from gitcc.widgets import branch_css
    overview = (SRC / "widgets" / "pipeline_overview.py").read_text(encoding="utf-8")
    assert "Gtk.SizeGroup(mode=Gtk.SizeGroupMode.BOTH)" in overview and "same.add_widget(widget)" in overview
    assert "css_classes=[BOARD]" in overview and "css_classes=[BOARD_CARD]" in overview
    assert config.DEFAULTS["colors.pipelines.board.dark"] == "#000000"
    assert branch_css.board_word_color("#000000") == "#ffffff"
    assert branch_css.board_word_color("#f6f5f4") == "#000000"
    css = branch_css.branch_css(config.Config(dict(config.DEFAULTS)), dark=True)
    assert ".gitcc-board { background-color: #000000;" in css
    assert ".gitcc-board .gitcc-board-card.gitcc-tint-remote { background-color: mix(@window_bg_color," in css


def test_typing_a_message_saves_it_without_rebuilding_the_blocks():
    """Owner, 2026-12-22: the message is kept with the pipeline. Saved as it is
    typed, but the blocks are not rebuilt (that destroyed the box being typed in,
    as it closed the dropdowns, 2026-12-21): the page's key leaves the messages
    out. Run… takes the box's text as it is at the click, not a copy kept apart."""
    page = (SRC / "widgets" / "pipelines_page.py").read_text(encoding="utf-8")
    setter = page.split("def _set_message")[1].split("\n    def ")[0]
    assert "self._save()" in setter and "_render" not in setter and "_replace" not in setter
    key = page.split("def _shown_key")[1].split("\n    def ")[0]
    assert "without_messages(p) for p in self._pipelines" in key
    assert "self._messages" not in page
    block = (SRC / "widgets" / "pipeline_block.py").read_text(encoding="utf-8")
    assert "lambda: on_run(self.message_text())" in block


def test_the_page_never_runs_git_and_start_fetches_first():
    """The page and its blocks only show and edit (widgets never call git, §6);
    Start… goes through the window, which fetches every remote the pipeline names
    before locking it (owner: a fetch is forced before the first action), inside
    the one-action gate (_run)."""
    for name in ("pipelines_page.py", "pipeline_block.py", "pipeline_text.py", "pipeline_story.py",
                 "pipeline_overview.py"):
        text = (SRC / "widgets" / name).read_text(encoding="utf-8")
        for call in ("await ", ".fetch(", "runner", "subprocess"):
            assert call not in text, (name, call)
    start = method_body("_start_pipeline")
    # The restore point is read after the fetch, before the run is locked.
    assert (start.index("await repo.fetch(") < start.index("named_locals(")
            < start.index("self._pipelines_page.started("))
    assert "self._run(self._start_pipeline(name))" in method_body("_build_pages")
