"""Commit page filters (full spec §9 "Commit page filters", M20, approved by the owner
2026-12-04): name patterns, kinds, ignored files with their rule, unchanged files,
"Stage anyway", staging with a filter, and the owner's rule that no file is ever
invisible."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from conftest import commit_file, git
from gitcc.git import parsers
from gitcc.git.models import FileChange
from gitcc.git.repo import Repo
from gitcc.git.runner import GitRunner
from gitcc.git.sensitive import plan_folder_staging
from gitcc.widgets.change_tree import CheckState, build_tree, file_style
from gitcc.widgets.commit_filter import (
    Filter,
    Kind,
    counts,
    kind_of,
    name_matches,
    parse_patterns,
    showing_line,
)


def run(coro):
    return asyncio.run(coro)


async def open_repo(path: Path) -> Repo:
    repo = await Repo.open(GitRunner(), path)
    await repo.refresh()
    return repo


def change(path: str, x: str = ".", y: str = "M", kind: str = "ordinary") -> FileChange:
    return FileChange(path, x, y, kind)


ALL_KINDS = frozenset(Kind)


# ---------------------------------------------------------------------------
# Pure rules
# ---------------------------------------------------------------------------


def test_name_patterns():
    """Globs match the file name or the whole path, case-insensitive; "dir/" takes a
    folder at any depth; "!x" excludes; plain text is a part of the path; spaces and
    commas separate patterns; no pattern shows everything."""
    inc, exc = parse_patterns("*.java, src/  !test/")
    assert (inc, exc) == (("*.java", "src/"), ("test/",))
    assert name_matches("app/Login.JAVA", inc, exc)
    assert name_matches("src/readme.md", inc, exc)
    assert name_matches("a/src/x.txt", inc, exc)
    assert not name_matches("app/test/LoginTest.java", inc, exc)
    assert not name_matches("pom.xml", inc, exc)
    assert name_matches("src/auth/login.py", ("login",), ())
    assert name_matches("anything", (), ())
    assert not name_matches("x/secret.env", (), ("*.env",))


def test_kinds_and_conflicts():
    """Every file is in exactly one kind; conflicts are always shown, whatever the
    toggles; the change boxes narrow to staged or not staged parts (a partly staged
    file is in both)."""
    from gitcc.widgets.commit_filter import Tier, color_key
    modified = change("a", ".", "M")
    staged = change("b", "M", ".")
    partly = change("c", "M", "M")
    untracked = FileChange("d", "?", "?", "untracked")
    ignored = FileChange("e", "!", "!", "ignored")
    unchanged = FileChange("f", ".", ".", "unchanged")
    conflict = FileChange("g", "U", "U", "unmerged")
    assert [kind_of(c) for c in (modified, untracked, ignored, unchanged, conflict)] == [
        Kind.CHANGES, Kind.UNTRACKED, Kind.IGNORED, Kind.UNCHANGED, Kind.CHANGES]
    default = Filter()
    assert default.shows(modified) and default.shows(untracked)
    assert not default.shows(ignored) and not default.shows(unchanged)
    nothing = Filter(kinds=frozenset())
    assert nothing.shows(conflict) and not nothing.shows(modified)
    only_staged = Filter(changes=frozenset({color_key(Tier.DONE, "modified")}))
    assert [only_staged.shows(c) for c in (modified, staged, partly)] == [False, True, True]
    not_staged = Filter(changes=frozenset({color_key(Tier.TODO, "modified")}))
    assert [not_staged.shows(c) for c in (modified, staged, partly)] == [True, False, True]


def test_page_starts_with_to_work_on_only():
    """The Workspace page starts with only "To work on" ticked (owner, 2026-12-15):
    unstaged changes, deletions and new files are what needs doing; staged files
    are in "Will be committed" (never filtered), the rest one click away. A
    conflict is shown anyway (it blocks the commit), and a partly staged file too
    (it still has work in it)."""
    from gitcc.widgets.commit_filter import BOXES, box_on
    start = Filter()
    assert [box.key for box in BOXES if box_on(start, box)] == ["todo-modified", "todo-deleted", "todo-untracked"]
    assert start.shows(change("a", ".", "M")) and start.shows(change("b", ".", "D"))
    assert start.shows(FileChange("n", "?", "?", "untracked"))
    assert start.shows(change("p", "M", "M"))  # partly staged
    assert start.shows(FileChange("g", "U", "U", "unmerged"))
    assert not start.shows(change("s", "M", ".")) and not start.shows(change("r", "A", "."))


def test_counts_and_showing_line():
    """The toggles count the files the name filter lets through, per kind; the
    line says how many are shown of how many, and nothing when all are shown."""
    files = [change("a.java"), change("b.py"), FileChange("c.java", "?", "?", "untracked")]
    f = Filter(text="*.java", kinds=ALL_KINDS)
    assert counts(files, f)[Kind.CHANGES] == 1 and counts(files, f)[Kind.UNTRACKED] == 1
    assert showing_line(2, 3, "*.java") == "Showing 2 of 3 · *.java"
    assert showing_line(3, 3, "") == ""
    assert f.hides_changes(files) and not Filter().hides_changes(files)


def test_folder_staging_with_filter_takes_only_shown_files():
    """With "*.java" on, ticking a folder stages only its .java files (an explicit
    list), and the sensitive check looks only at those."""
    changes = [change("src/A.java"), change("src/b.py"), FileChange("src/.env", "?", "?", "untracked"),
               FileChange("src/C.java", "?", "?", "untracked")]
    f = Filter(text="*.java")
    plan = plan_folder_staging(changes, ["src/"], [".env"], f.shows)
    assert plan.everything == ("src/A.java", "src/C.java")
    assert plan.risky == ()
    assert plan_folder_staging(changes, ["src/"], [".env"]).risky == ("src/.env",)


def test_tree_states_and_styles():
    """Ignored and unchanged files have no checkbox and do not change their folder's
    state; a folder holding only those has none either. Each state has its look."""
    root = build_tree([change("src/a.py", "M", "."), FileChange("src/b.log", "!", "!", "ignored"),
                       FileChange("lib/x.jar", "!", "!", "ignored"), FileChange("lib/y", ".", ".", "unchanged")])
    assert root.folders["src"].check_state is CheckState.CHECKED
    assert root.folders["lib"].check_state is CheckState.NONE
    assert root.folders["src"].files["b.log"].check_state is CheckState.NONE
    assert [file_style(c) for c in (change("a", "A", "."), change("b", ".", "D"), change("c"),
                                    FileChange("d", "!", "!", "ignored"), FileChange("e", ".", ".", "unchanged"),
                                    FileChange("f", ".", ".", "unchanged", unwatched=True),
                                    FileChange("g", "U", "U", "unmerged"))] == [
        "added", "deleted", "modified", "ignored", "unchanged", "unwatched", "unmerged"]


def test_parsers_for_ls_files_and_check_ignore():
    """ls-files -s -v: tag, mode and path, a conflicted path once; check-ignore -v -n
    (no -z: git refuses it without --stdin): one line per path given, matched by
    position, so a quoted unusual name still finds its rule; "::" = not ignored."""
    data = (b"H 100644 aaaa 0\tsrc/a b.py\0h 100644 bbbb 0\tlocal.cfg\0S 100644 cccc 0\tsparse.txt\0"
            b"M 100644 dddd 1\tc.txt\0M 100644 eeee 2\tc.txt\0H 160000 ffff 0\tsub\0")
    assert parsers.parse_ls_files_tagged(data) == [
        ("H", "100644", "src/a b.py"), ("h", "100644", "local.cfg"), ("S", "100644", "sparse.txt"),
        ("M", "100644", "c.txt"), ("H", "160000", "sub")]
    out = b'.gitignore:7:*.jar\tlib/x.jar\n::\tkeep.txt\n.gitignore:2:*.log\t"tab\\there.log"\n'
    rules = parsers.parse_check_ignore(out, ["lib/x.jar", "keep.txt", "tab\there.log"])
    assert rules == {"lib/x.jar": (".gitignore", "7", "*.jar"), "tab\there.log": (".gitignore", "2", "*.log")}


# ---------------------------------------------------------------------------
# Against real repositories
# ---------------------------------------------------------------------------


def _messy(alice: Path) -> None:
    """One file of every kind: unchanged, modified, staged new, untracked, ignored by
    a pattern, inside an ignored folder, and one git is told not to look at."""
    commit_file(alice, ".gitignore", "*.log\nbuild/\n", "Ignore rules")
    commit_file(alice, "sub/keep.txt", "k\n", "Keep")
    commit_file(alice, "mod.txt", "1\n", "Mod")
    commit_file(alice, "hidden.txt", "1\n", "Hidden")
    (alice / "mod.txt").write_text("2\n")
    (alice / "staged.txt").write_text("s\n")
    git(alice, "add", "--", "staged.txt")
    (alice / "untracked.txt").write_text("u\n")
    (alice / "app.log").write_text("l\n")
    (alice / "build").mkdir()
    (alice / "build" / "out.bin").write_text("b\n")
    git(alice, "update-index", "--assume-unchanged", "--", "hidden.txt")
    (alice / "hidden.txt").write_text("changed, but git does not look\n")


def test_no_file_is_ever_invisible(setup):
    """The owner's rule: with every kind on and no name filter, every file of the
    work tree is shown, exactly once (changes, untracked, ignored, unchanged are
    disjoint and cover everything)."""
    _messy(setup.alice)

    async def scenario():
        repo = await open_repo(setup.alice)
        return [c.path for c in repo.state.status.changes] + \
            [c.path for c in await repo.ignored_files()] + [c.path for c in await repo.unchanged_files()]

    shown = run(scenario())
    on_disk = set()
    for folder, dirs, files in os.walk(setup.alice):
        dirs[:] = [d for d in dirs if d != ".git"]
        for name in files:
            on_disk.add(str(Path(folder, name).relative_to(setup.alice)))
    assert sorted(p for p in shown if p in on_disk) == sorted(on_disk)
    assert len(shown) == len(set(shown))


def test_ignored_files_with_their_rule(setup):
    """Each ignored file says which rule ignores it and where that rule is; files of
    an ignored folder are listed; a folder with too many files is one entry."""
    _messy(setup.alice)

    async def scenario():
        repo = await open_repo(setup.alice)
        return await repo.ignored_files(), await repo.ignored_files(folder_limit=0)

    listed, collapsed = run(scenario())
    by_path = {c.path: c for c in listed}
    assert by_path["app.log"].note == "ignored by .gitignore:1 *.log"
    assert by_path["app.log"].source == str(setup.alice / ".gitignore")
    assert "build/" in by_path["build/out.bin"].note
    assert all(c.kind == "ignored" for c in listed)
    folder = {c.path: c for c in collapsed}["build/"]
    assert "ignored folder with 1 file," in folder.note


def test_ignored_files_say_where_their_rule_is(setup):
    """Owner, 2026-12-19: a file excluded only for oneself must not look like one
    the whole team ignores. A rule of .git/info/exclude gives "exl", a .gitignore
    "ign", the global excludes file (here the default ~/.config/git/ignore) "exg";
    a file both a .gitignore and the global file match is "ign" (git names the
    .gitignore rule: ignored for everyone). Each lands in its own box."""
    from gitcc.widgets.commit_filter import ignored_key
    _messy(setup.alice)
    (setup.alice / ".git" / "info" / "exclude").write_text("mine.txt\n")
    global_ignore = Path(os.environ["XDG_CONFIG_HOME"]) / "git" / "ignore"
    global_ignore.parent.mkdir(parents=True, exist_ok=True)
    global_ignore.write_text("*.swp\n*.log\n")
    for name in ("mine.txt", "notes.swp"):
        (setup.alice / name).write_text("x\n")

    async def scenario():
        repo = await open_repo(setup.alice)
        return await repo.ignored_files()

    by_path = {c.path: c for c in run(scenario())}
    assert [(p, by_path[p].code) for p in ("mine.txt", "app.log", "notes.swp")] == [
        ("mine.txt", "exl"), ("app.log", "ign"), ("notes.swp", "exg")]
    assert by_path["notes.swp"].note.startswith(f"ignored by {global_ignore}:1")
    assert [ignored_key(by_path[p]) for p in ("mine.txt", "app.log", "notes.swp")] == [
        "rest-excluded_local", "rest-ignored", "rest-excluded_global"]


def test_ignore_scope_by_rule_file(tmp_path: Path):
    """Where a rule file is decides the box: the repository's info/exclude (also
    through a symbolic link to it), a .gitignore anywhere in the work tree, and
    everything else (a global file, even one named ~/.gitignore, or a file inside
    .git) counts as the user's own, every repository."""
    from gitcc.git.ignore import ignore_scope
    root = tmp_path / "repo"
    exclude = root / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True)
    exclude.write_text("")
    (root / "linked").symlink_to(root / ".git")
    assert ignore_scope(exclude, root, exclude) == "local"
    assert ignore_scope(root / "linked" / "info" / "exclude", root, exclude) == "local"
    assert ignore_scope(root / ".gitignore", root, exclude) == "shared"
    assert ignore_scope(root / "a" / "b" / ".gitignore", root, exclude) == "shared"
    assert ignore_scope(tmp_path / ".gitignore", root, exclude) == "global"
    assert ignore_scope(tmp_path / ".config" / "git" / "ignore", root, exclude) == "global"
    assert ignore_scope(root / ".git" / ".gitignore", root, exclude) == "global"


def test_unchanged_files_mark_what_git_does_not_look_at(setup):
    """Unchanged lists tracked files without changes, never a changed one; a file
    marked assume-unchanged (or skip-worktree) is flagged: its changes show nowhere."""
    _messy(setup.alice)
    git(setup.alice, "update-index", "--skip-worktree", "--", "sub/keep.txt")

    async def scenario():
        repo = await open_repo(setup.alice)
        return {c.path: c for c in await repo.unchanged_files()}

    files = run(scenario())
    assert "mod.txt" not in files and "staged.txt" not in files
    assert files["README.md"].unwatched is False
    assert files["hidden.txt"].unwatched and "assume-unchanged" in files["hidden.txt"].note
    assert files["sub/keep.txt"].unwatched and "skip-worktree" in files["sub/keep.txt"].note


def test_stage_anyway(setup):
    """"Stage anyway" stages one ignored file with git add -f; it refuses a folder
    and a file that is not ignored."""
    _messy(setup.alice)

    async def scenario():
        repo = await open_repo(setup.alice)
        with pytest.raises(ValueError, match="folder"):
            await repo.stage_ignored("build/")
        with pytest.raises(ValueError, match="not ignored"):
            await repo.stage_ignored("untracked.txt")
        await repo.stage_ignored("app.log")

    run(scenario())
    assert "app.log" in git(setup.alice, "diff", "--cached", "--name-only").split()


def test_diff_without_tracked_paths_shows_only_new_files(setup):
    """A folder that shows only new files (a filter on): its diff never falls back to
    every change of the repository (git diff -- without paths)."""
    _messy(setup.alice)

    async def scenario():
        repo = await open_repo(setup.alice)
        return await repo.diff([], ["untracked.txt"])

    staged, unstaged = run(scenario())
    assert staged == ""
    assert "untracked.txt" in unstaged and "mod.txt" not in unstaged


def test_row_colors_follow_the_filter_kinds():
    """Each file row has the color of the box that shows it (owner, 2026-12-08: one
    box per symbol, grouped by the work left): a change still not fully staged is
    "to work on" in the hue of its work tree letter, a fully staged one "ready to
    commit" in the hue of its index letter (A added, R renamed), new files to work
    on, the rest faint; conflicts, always shown and without a box, to work on in
    their own hue. Every box's key is a row color, and every row color of a file
    above has its box (conflicts excepted)."""
    from gitcc.widgets.commit_filter import BOXES, DELETED_BOX, color_of
    cases = {
        FileChange("a.py", ".", "M", "ordinary"): "todo-modified",
        FileChange("b.py", "A", ".", "ordinary"): "done-added",
        FileChange("c.py", "M", "M", "ordinary"): "todo-modified",
        FileChange("d.py", "M", ".", "ordinary"): "done-modified",
        FileChange("e.py", ".", "D", "ordinary"): "todo-deleted",
        FileChange("f.py", "D", ".", "ordinary"): "done-deleted",
        FileChange("g.py", "R", ".", "renamed", orig_path="x.py"): "done-renamed",
        FileChange("new.txt", "?", "?", "untracked"): "todo-untracked",
        FileChange("build/", "!", "!", "ignored"): "rest-ignored",
        FileChange("mine.txt", "!", "!", "ignored", ignored_by="local"): "rest-excluded_local",
        FileChange("x.swp", "!", "!", "ignored", ignored_by="global"): "rest-excluded_global",
        FileChange("util.py", ".", ".", "unchanged"): "rest-unchanged",
        FileChange("old.py", ".", ".", "removed"): "rest-removed",
        FileChange("merge.py", "U", "U", "unmerged"): "todo-conflicts",
    }
    for change, key in cases.items():
        assert color_of(change) == key, change.path
    keys = {box.key for box in (*BOXES, DELETED_BOX)}
    assert set(cases.values()) - {"todo-conflicts"} == keys


def test_each_box_names_the_symbols_its_rows_end_with():
    """A box's label shows, in parentheses, the symbol its rows end with (owner,
    2026-12-08), so the two read together: every row a box shows ends with exactly
    that symbol; unchanged rows end with "nch", files deleted earlier with "der"
    (three-letter codes since 2026-12-19). The boxes come in three tiers, to work on
    first, and each has a tooltip in plain words (the owner asked what M A D R mean)."""
    from gitcc.widgets.commit_filter import BOXES, DELETED_BOX, Tier, color_of
    rows = [FileChange("a", ".", "M", "ordinary"), FileChange("b", ".", "D", "ordinary"),
            FileChange("c", "?", "?", "untracked"), FileChange("d", "M", ".", "ordinary"),
            FileChange("e", "A", ".", "ordinary"), FileChange("f", "D", ".", "ordinary"),
            FileChange("g", "R", ".", "renamed", orig_path="x"), FileChange("h", ".", ".", "unchanged"),
            FileChange("i1", "!", "!", "ignored", ignored_by="local"), FileChange("i2", "!", "!", "ignored"),
            FileChange("i3", "!", "!", "ignored", ignored_by="global"), FileChange("j", ".", ".", "removed")]
    boxes = (*BOXES, DELETED_BOX)
    assert len(rows) == len(boxes)
    assert [color_of(c) for c in rows] == [box.key for box in boxes]
    for box, change in zip(boxes, rows):
        assert change.code == box.symbol, box.key
        assert box.text == f"{box.label} ({box.symbol})" and box.tooltip
    assert [box.tier for box in boxes] == [Tier.TODO] * 3 + [Tier.DONE] * 4 + [Tier.REST] * 5
    assert [box.symbol for box in boxes[8:11]] == ["exl", "ign", "exg"]  # the owner's order
    assert FileChange("k", ".", ".", "unchanged", unwatched=True).code == "skp"
    assert "skp instead of nch" in boxes[7].tooltip


def test_staged_and_not_staged_boxes():
    """The boxes and the filter agree both ways (ticking a set of boxes and reading
    them back gives the same set; the changed files' kind is on while any of their
    boxes is); with only "staged M" ticked a not staged change is hidden and a partly
    staged one shown (it is in both of its boxes, and counted in both); New counts
    always, Ignored / Unchanged / Deleted earlier only once read."""
    from dataclasses import replace

    from gitcc.widgets.commit_filter import BOXES, DELETED_BOX, box_counts, box_on, filter_of
    boxes = (*BOXES, DELETED_BOX)
    for ticked in ({"todo-modified", "rest-unchanged"}, {"done-added"}, set(), {b.key for b in boxes}):
        f = filter_of(Filter(), boxes, ticked)
        assert {b.key for b in boxes if box_on(f, b)} == ticked
        assert (Kind.CHANGES in f.kinds) == any(k.startswith(("todo-modified", "todo-deleted", "done-"))
                                                for k in ticked)
    only_staged_m = filter_of(Filter(), boxes, {"done-modified"})
    staged_file = FileChange("a.py", "M", ".", "ordinary")
    unstaged_file = FileChange("b.py", ".", "M", "ordinary")
    partly = FileChange("c.py", "M", "M", "ordinary")
    assert only_staged_m.shows(staged_file) and only_staged_m.shows(partly)
    assert not only_staged_m.shows(unstaged_file)
    files = [staged_file, unstaged_file, partly, FileChange("n.txt", "?", "?", "untracked"),
             FileChange("u.py", ".", ".", "unchanged")]
    number = box_counts(files, Filter(), read=set())
    assert (number["done-modified"], number["todo-modified"], number["todo-untracked"]) == (2, 2, 1)
    assert number["rest-unchanged"] is None and number["rest-ignored"] is None
    assert box_counts(files, Filter(), read={Kind.UNCHANGED})["rest-unchanged"] == 1
    assert box_counts(files, replace(Filter(), text="a.py"), read=set())["done-modified"] == 1


def test_ignored_boxes_split_one_kind():
    """The three ignored boxes (exl · ign · exg, owner 2026-12-19) work like the
    changed files' boxes: each shows only its own files, the kind is on while any is
    ticked (one reading of the ignored files serves all three), they read back as
    ticked, count apart, and unticking all three gives the very filter of the start
    (no "Clear" for a view that did not change)."""
    from gitcc.widgets.commit_filter import BOXES, box_counts, box_on, filter_of
    local = FileChange("mine.txt", "!", "!", "ignored", ignored_by="local")
    shared = FileChange("app.log", "!", "!", "ignored")
    mine_everywhere = FileChange("x.swp", "!", "!", "ignored", ignored_by="global")
    only_local = filter_of(Filter(), BOXES, {"todo-modified", "todo-deleted", "todo-untracked",
                                             "rest-excluded_local"})
    assert Kind.IGNORED in only_local.kinds
    assert [only_local.shows(c) for c in (local, shared, mine_everywhere)] == [True, False, False]
    assert {b.key for b in BOXES if box_on(only_local, b) and b.kind is Kind.IGNORED} == {"rest-excluded_local"}
    two = filter_of(Filter(), BOXES, {"rest-ignored", "rest-excluded_global"})
    assert [two.shows(c) for c in (local, shared, mine_everywhere)] == [False, True, True]
    none = filter_of(only_local, BOXES, {"todo-modified", "todo-deleted", "todo-untracked"})
    assert none == Filter() and not none.shows(local)
    files = [local, shared, shared, mine_everywhere]
    number = box_counts(files, Filter(), read={Kind.IGNORED})
    assert (number["rest-excluded_local"], number["rest-ignored"], number["rest-excluded_global"]) == (1, 2, 1)
    assert box_counts(files, Filter(), read=set())["rest-excluded_local"] is None


def test_closed_filters_summarize_the_ticked_boxes():
    """The Filters grid starts closed (owner, 2026-12-09): its one line must still
    say what is shown, so the summary lists every ticked box with files, in the
    grid's order, and leaves out unticked boxes (their files are hidden, said by
    "Showing n of m"), empty ones and kinds not read; the words name count, symbol
    and state for screen readers."""
    from gitcc.widgets.commit_filter import BOXES, box_counts, filter_of, ticked_counts, ticked_words
    files = [FileChange("a.py", "M", ".", "ordinary"), FileChange("b.py", ".", "M", "ordinary"),
             FileChange("c.py", ".", "M", "ordinary"), FileChange("n.txt", "?", "?", "untracked"),
             FileChange("u.py", ".", ".", "unchanged")]
    number = box_counts(files, Filter(), read={Kind.UNCHANGED})
    staged_too = filter_of(Filter(), BOXES, {"todo-modified", "todo-untracked", "done-modified"})
    items = ticked_counts(BOXES, staged_too, number)
    assert [(box.key, n) for box, n in items] == [("todo-modified", 2), ("todo-untracked", 1),
                                                   ("done-modified", 1)]
    assert ticked_words(items) == ("2 Modified (mod), to work on; 1 New (new), to work on; "
                                   "1 Modified (mod), ready to commit")
    # The page's start: "To work on" only (owner, 2026-12-15).
    assert [(box.key, n) for box, n in ticked_counts(BOXES, Filter(), number)] == [
        ("todo-modified", 2), ("todo-untracked", 1)]
    with_unchanged = filter_of(Filter(), BOXES, {"rest-unchanged"})
    assert [(box.key, n) for box, n in ticked_counts(BOXES, with_unchanged, number)] == [("rest-unchanged", 1)]
    not_read = box_counts(files, Filter(), read=set())
    assert ticked_counts(BOXES, with_unchanged, not_read) == []
    assert ticked_words([]) == "No files in the ticked boxes"


def test_all_files_switch_shows_everything_and_gives_the_ticks_back():
    """The Filters line's overall switch (M27, owner 2026-12-14): on, every box is
    ticked, so with no name filter no file of the work tree is hidden (unchanged,
    ignored and deleted earlier too); off, exactly the boxes ticked before come back,
    not the defaults; the name filter typed meanwhile stays. Without a "before"
    (every box ticked by hand), off goes back to the page's start."""
    from gitcc.widgets.commit_filter import BOXES, DELETED_BOX, all_files, filter_of, shows_every_kind
    boxes = (*BOXES, DELETED_BOX)
    before = filter_of(Filter(text="src/"), boxes, {"todo-modified", "rest-ignored"})
    everything = all_files(before, boxes, True, before, Filter())
    assert shows_every_kind(everything, boxes) and not shows_every_kind(before, boxes)
    assert everything.kinds == ALL_KINDS and everything.text == "src/"
    for f in (change("a.py"), change("b.py", "A", "."), change("n", "?", "?", "untracked"),
              change("i", ".", ".", "ignored"), change("u", ".", ".", "unchanged"),
              change("d", ".", ".", "removed")):
        assert everything.by_kind(f), f
    typed = Filter(text="*.py", kinds=everything.kinds, changes=everything.changes)
    back = all_files(typed, boxes, False, before, Filter())
    assert (back.kinds, back.changes, back.text) == (before.kinds, before.changes, "*.py")
    assert all_files(typed, boxes, False, None, Filter()) == Filter(text="*.py")
