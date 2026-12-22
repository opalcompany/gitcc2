"""M38 S2: the commit window's words (widgets/commit_window_text.py, pure; full
spec §9 "M38 The commit window")."""

from __future__ import annotations

from pathlib import Path

from gitcc.git.models import (
    BranchHeader,
    ConfigValue,
    CopyPreview,
    FileChange,
    Identity,
    LogEntry,
    Operation,
    RepoState,
    StatusResult,
)
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.commit_window_text import (
    between_detail,
    between_title,
    byline,
    compare_choices,
    copy_done,
    copy_refused,
    copy_summary,
    dry_run_verdict,
    onto_choices,
    ref_chip,
    title_text,
    where_line,
)
from gitcc.widgets.confirm_text import Ref

OID = "a1b2c3d" + "0" * 33
FIX = LogEntry(OID, "a1b2c3d", "Fix login", "Anna", 1_000_000)
LOCAL = ("main", "develop", "develop_local")


def state(head="main", changes=(), operation=Operation.NONE, identity=True) -> RepoState:
    who = ConfigValue("Alice", "local", "file:.git/config")
    return RepoState(
        root=Path("/repo"),
        status=StatusResult(BranchHeader("b" * 40, head), tuple(changes)),
        local_branches=(), remote_branches=(), remotes=(),
        identity=Identity(who, who) if identity else Identity(None, None),
        operation=operation, last_fetch=None,
        compare_ref=None, compare_ahead=None, compare_behind=None,
    )


def preview(onto="develop", on_current=False, files=("src/a.py", "README.md"), **kw) -> CopyPreview:
    return CopyPreview(OID, onto, "c" * 40, on_current, tuple(files), **kw)


def test_the_title_names_the_commit_and_where_it_is_with_chips():
    """The window's title says the commit (id, summary, author, age) and every
    branch holding it as a chip in its kind's color, the one you are on first,
    then local, then remote; the other panel's branch is said only when it lacks
    the commit ("not in"), never guessed from a short name."""
    assert title_text(FIX) == "a1b2c3d  Fix login"
    assert byline(FIX, now=1_000_000 + 7200) == "Anna · 2 h ago"
    line = where_line(["refs/remotes/origin/develop_local", "refs/heads/develop_local", "refs/heads/main"],
                      current="main", compared="refs/heads/develop")
    assert line.parts == ("on", Ref("main", BranchKind.CURRENT), Ref("develop_local", BranchKind.LOCAL),
                          Ref("origin/develop_local", BranchKind.REMOTE), "· not in",
                          Ref("develop", BranchKind.LOCAL))
    assert line.text == "on main develop_local origin/develop_local · not in develop"
    held = where_line(["refs/heads/develop"], current="main", compared="refs/heads/develop")
    assert "not in" not in held.text
    assert where_line([], current="main").text == "on no branch"
    assert ref_chip("refs/remotes/nas/x", None) == Ref("nas/x", BranchKind.REMOTE)


def test_a_short_name_is_never_taken_for_a_branch():
    """Only full ref names become chips (CLAUDE.md §3: `origin/main` could be a
    local branch or a tag)."""
    for bad in ("origin/main", "main", "refs/tags/v1"):
        try:
            ref_chip(bad, "main")
        except ValueError:
            continue
        raise AssertionError(bad)


def test_the_branch_you_are_on_is_the_first_and_default_destination():
    """Copy onto [▾] offers every local branch, the one you are on first and said
    ("you are on it"); without a current branch (detached) they are by name."""
    choices = onto_choices(LOCAL, "develop_local")
    assert [c.name for c in choices] == ["develop_local", "develop", "main"]
    assert choices[0].label == "develop_local (you are on it)" and choices[1].label == "develop"
    assert [c.name for c in onto_choices(LOCAL, None)] == ["develop", "develop_local", "main"]


def test_copy_is_off_with_its_reason():
    """Copy onto… is off, with plain words, for a first commit, a merge commit, a
    branch that has the commit, a branch gone, an operation in progress and a
    missing identity; never silently."""
    ok = state()
    assert copy_refused(1, "develop", ["refs/heads/main"], ok, LOCAL) is None
    assert "first commit" in copy_refused(0, "develop", [], ok, LOCAL)
    assert "merge commit" in copy_refused(2, "develop", [], ok, LOCAL)
    assert "has this commit already" in copy_refused(1, "develop", ["refs/heads/develop"], ok, LOCAL)
    assert "no longer a local branch" in copy_refused(1, "gone", [], ok, LOCAL)
    assert "Choose" in copy_refused(1, None, [], ok, LOCAL)
    assert "rebase is in progress" in copy_refused(1, "develop", [], state(operation=Operation.REBASE), LOCAL)
    assert "name and email" in copy_refused(1, "develop", [], state(identity=False), LOCAL)


def test_uncommitted_changes_stop_only_the_copy_onto_the_branch_you_are_on():
    """Onto the branch you are on the copy is a cherry-pick and needs a clean work
    tree (the same rule as every cherry-pick); onto another branch no file is
    touched, so uncommitted changes do not stop it."""
    dirty = state(changes=[FileChange("a.txt", ".", "M", "ordinary")])
    assert "uncommitted changes" in copy_refused(1, "main", [], dirty, LOCAL)
    assert copy_refused(1, "develop", [], dirty, LOCAL) is None


def test_the_dry_run_in_words():
    """The dry run's result: clean (neutral, with the files), conflicts onto the
    branch you are on (a warning, the copy may go on and stops there), conflicts
    onto another branch (refused, "switch to it from the bar at the top"), and a
    change already there (nothing to copy)."""
    clean = dry_run_verdict(preview())
    assert clean.can_copy and not clean.warning and clean.text == "Dry run: applies cleanly · 2 files"
    here = dry_run_verdict(preview("main", True, conflicts=("a.txt",)))
    assert here.can_copy and here.warning and "Continue or Abort" in here.text
    there = dry_run_verdict(preview(conflicts=("a.txt", "b.txt")))
    assert not there.can_copy and "switch to develop from the bar at the top" in there.text
    assert "2 files" in there.text
    assert not dry_run_verdict(preview(empty=True)).can_copy
    assert not dry_run_verdict(preview(already=True)).can_copy


def test_the_summary_before_the_copy_says_what_goes_where():
    """The summary before the copy (CLAUDE.md §3, a summary before every commit):
    the commit, onto which branch as a chip, its author kept, the identity making
    it, the files by type, that you stay where you are with your files untouched;
    Enter copies when nothing is warned about."""
    s = copy_summary(FIX, preview(), state(), current="main")
    assert s.heading == "Copy a1b2c3d onto develop?" and s.action == "Copy"
    assert [f.path for f in s.files] == ["src/a.py", "README.md"]
    labels = {line.label: line for line in s.lines}
    assert labels["Onto"].parts == ("local branch", Ref("develop", BranchKind.LOCAL))
    assert labels["Author"].text == "Anna (kept, with the date)"
    assert labels["As"].text.startswith("Alice <Alice>")
    assert any("You stay on main; your files are not touched" in n for n in s.notes)
    assert any("cherry picked from commit a1b2c3d" in n for n in s.notes)
    assert s.proceed_by_default


def test_the_summary_warns_for_a_protected_branch_and_conflicts():
    """Copying onto a protected branch, or with conflicts that will stop the
    cherry-pick, is a warning: Cancel becomes the default; the conflicting files
    are listed, every one."""
    s = copy_summary(FIX, preview("main", True, conflicts=("a.txt", "b.txt")), state(), current="main",
                     protected=("main", "develop"))
    assert len(s.warnings) == 2 and not s.proceed_by_default
    assert ("Would conflict", ("a.txt", "b.txt")) in s.lists
    assert s.lines[1].parts[-1] == Ref("main", BranchKind.CURRENT)
    assert any("the branch you are on; its files change" in n for n in s.notes)


def test_in_a_group_the_copy_says_it_acts_only_in_its_project():
    """Group mode (owner, 2026-12-22): a commit belongs to one project and the copy
    acts only there, an exception to "the group behaves like one repository",
    said in the heading, the lines, the notes and the toast."""
    s = copy_summary(FIX, preview(), state(), current="main", project="app")
    assert s.heading == "Copy a1b2c3d onto develop in app?"
    assert s.lines[0].label == "Project" and s.lines[0].text == "app"
    assert any(n.startswith("Only in app") for n in s.notes)
    assert copy_done(FIX, "develop", False, "app") == "Copied a1b2c3d onto develop in app; you stay where you were"
    assert copy_done(FIX, "main", True) == "Copied a1b2c3d onto main, the branch you are on"


def test_compare_with_offers_the_branch_tips_first():
    """Compare with… (owner, 2026-12-22): the branch tips on top, the one the
    window was opened for first (the other panel's branch), then the branch you
    are on, local, remote; typing filters them (any case); the commits the
    search found come after, by id and summary."""
    rows = compare_choices(["main", "develop", "feature"], ["origin/develop", "origin/main"], "main",
                           first="develop")
    assert [r.label for r in rows] == ["tip of develop", "tip of main", "tip of feature", "tip of origin/develop",
                                       "tip of origin/main"]
    assert rows[0].kind is BranchKind.LOCAL and rows[1].kind is BranchKind.CURRENT
    assert rows[3].kind is BranchKind.REMOTE and all(r.is_tip for r in rows)
    typed = compare_choices(["main", "develop"], ["origin/develop"], "main", "DEV", found=[FIX])
    assert [r.label for r in typed] == ["tip of develop", "tip of origin/develop", "a1b2c3d  Fix login"]
    assert typed[-1].oid == OID and not typed[-1].is_tip and typed[0].text == "develop"


def test_the_commits_between_are_counted_in_words():
    """The folded line under the comparison counts the commits between, both
    ways, says "more than" when the lists were cut, and says when the history is
    the same."""
    assert between_title(3, 2, False, "develop") == "5 commits between"
    assert between_title(50, 1, True, "develop") == "more than 51 commits between"
    assert between_title(0, 0, False, "develop") == "No commits between: the same history as develop"
    here, there = between_detail(3, 2, "develop")
    assert here.endswith("not in develop · 3") and there.startswith("Only in develop") and there.endswith("· 2")


def _window_method(name: str) -> str:
    """The window's method, read as text: tests never load GTK (no display, no
    gi.require_version)."""
    import ast
    import gitcc.widgets.commit_window_text as words
    source = (Path(words.__file__).parent / "commit_window.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "CommitWindow")
    node = next(n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)
    return ast.get_source_segment(source, node)


def test_the_window_copies_only_after_a_fresh_dry_run_and_the_summary():
    """The copy (CLAUDE.md §3: a summary before every commit): right before it the
    repository is read again, the refusals and the dry run made again, then the
    summary; the copy itself runs only from the summary's answer, with the id of
    the destination that dry run saw (git refuses if it moved)."""
    confirm = _window_method("_confirm_copy")
    order = ["self._repo.refresh()", "self._refusal()", "copy_preview(", "dry_run_verdict(", "show_summary("]
    positions = [confirm.index(part) for part in order]
    assert positions == sorted(positions)
    assert "copy_commit" not in confirm and "lambda: self._run(self._copy(preview))" in confirm
    copy = _window_method("_copy")
    assert "copy_commit(self.commit.oid, preview.onto, preview.onto_oid)" in copy
    assert "self._project" in confirm  # group mode: the summary says "only in <project>"
