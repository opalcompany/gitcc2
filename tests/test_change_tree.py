"""Unit tests for the change tree model: incremental sync and staging paths."""

from __future__ import annotations

from gi.repository import Gio

from gitcc.git.models import FileChange
from gitcc.widgets.change_tree import CheckState, TreeItem, build_tree, diff_paths, files_under, sync_store


def modified(path: str) -> FileChange:
    return FileChange(path, ".", "M", "ordinary")


def staged(path: str) -> FileChange:
    return FileChange(path, "M", ".", "ordinary")


def untracked(path: str) -> FileChange:
    return FileChange(path, "?", "?", "untracked")


def flat(store: Gio.ListStore) -> list[str]:
    paths = []
    for i in range(store.get_n_items()):
        item = store.get_item(i)
        paths.append(item.path)
        if item.children is not None:
            paths += flat(item.children)
    return paths


def test_sync_reuses_items_and_changes_only_what_differs():
    """Guards the "no collapsing trees" rule (CLAUDE.md §4.10).

    A refresh must keep the same row objects for paths that are still changed (so
    GTK keeps their expansion and selection), only remove/insert the rows that
    really changed, and only redraw rows whose state differs. If sync_store
    rebuilt the model, the tree would collapse and jump on every window focus.
    """
    store = Gio.ListStore(item_type=TreeItem)
    sync_store(store, build_tree([modified("src/a.py"), modified("src/b.py"), untracked("docs/x.md")]).children)
    assert flat(store) == ["docs", "docs/x.md", "src", "src/a.py", "src/b.py"]

    src = store.get_item(1)
    a = src.children.get_item(0)
    events: list[tuple[int, int, int]] = []
    src.children.connect("items-changed", lambda _s, pos, rem, add: events.append((pos, rem, add)))
    redraws: list[str] = []
    a.connect("changed", lambda item: redraws.append(item.path))

    sync_store(store, build_tree([staged("src/a.py"), modified("src/c.py")]).children)
    assert flat(store) == ["src", "src/a.py", "src/c.py"]
    # Same objects: the rows keep their expansion and selection.
    assert store.get_item(0) is src and src.children.get_item(0) is a
    assert a.check_state is CheckState.CHECKED and redraws == ["src/a.py"]
    assert events == [(1, 1, 0), (1, 0, 1)]  # b removed, c inserted; a untouched

    # Same status again: nothing is touched.
    sync_store(store, build_tree([staged("src/a.py"), modified("src/c.py")]).children)
    assert redraws == ["src/a.py"] and len(events) == 2


def test_sync_handles_reordering_and_file_folder_swap():
    """Checks that the incremental sync still ends with exactly the right rows in
    the right order (folders first, case-insensitive names) in awkward cases: a
    file whose name only changes case, and a path that was a file and becomes a
    folder. These are the cases where an in-place update could leave duplicate or
    stale rows behind.
    """
    store = Gio.ListStore(item_type=TreeItem)
    sync_store(store, build_tree([modified("b.txt"), modified("a.txt"), modified("x")]).children)
    assert flat(store) == ["a.txt", "b.txt", "x"]
    # "x" becomes a folder: a different row, folders first.
    sync_store(store, build_tree([modified("a.txt"), modified("x/y.txt"), modified("B.txt")]).children)
    assert flat(store) == ["x", "x/y.txt", "a.txt", "B.txt"]
    assert store.get_item(0).is_folder


def test_dirty_item_redraws_even_if_unchanged():
    """When the user clicks a checkbox but git refuses (e.g. index.lock exists),
    the status after the refresh is the same as before, so normally nothing would
    be redrawn and the checkbox would keep showing the wrong state. A row marked
    dirty by the click must be redrawn on the next refresh anyway.
    """
    store = Gio.ListStore(item_type=TreeItem)
    tree = build_tree([modified("a.txt")])
    sync_store(store, tree.children)
    item = store.get_item(0)
    redraws = []
    item.connect("changed", lambda *_: redraws.append(1))
    item.dirty = True  # user clicked, git refused: the checkbox must go back
    sync_store(store, tree.children)
    assert redraws == [1] and not item.dirty


def test_stage_and_unstage_paths():
    """Checks which paths a checkbox click passes to git. Staging a folder uses
    the folder itself; unstaging a folder or file must also include the old path
    of a staged rename that comes from elsewhere, otherwise the deletion of the
    old file would stay staged. Untracked files need no extra paths.
    """
    rename = FileChange("new/x.py", "R", ".", "renamed", "old/x.py")
    inside = FileChange("new/y.py", "R", ".", "renamed", "new/old_y.py")
    root = build_tree([rename, inside, untracked("new/z.py")])
    folder = root.folders["new"]
    assert folder.stage_paths() == ["new/"]
    assert folder.unstage_paths() == ["new/", "old/x.py"]  # old path outside the folder
    assert folder.files["x.py"].unstage_paths() == ["new/x.py", "old/x.py"]
    assert folder.files["z.py"].unstage_paths() == ["new/z.py"]
    assert [f.path for f in root.iter_folders()] == ["new"]


def test_files_under_a_row_and_their_diff_paths():
    """Every diff pane (Commit, Push, explorer, Files) asks for the same files when a
    row is selected: the file itself, or everything inside the folder (the root, "",
    holds them all), never a file whose name only starts like the folder's; a
    rename's old path goes to git too, so it shows as a rename."""
    files = [modified("src/a.py"), modified("src/b/c.py"), modified("srcx/d.py"),
             FileChange("src/new.py", "R", ".", "renamed", "lib/old.py")]
    under = files_under(files, "src", True)
    assert [f.path for f in under] == ["src/a.py", "src/b/c.py", "src/new.py"]
    assert [f.path for f in files_under(files, "src/a.py", False)] == ["src/a.py"]
    assert len(files_under(files, "", True)) == 4
    assert diff_paths(under) == ["lib/old.py", "src/a.py", "src/b/c.py", "src/new.py"]


def test_folder_rows_take_the_most_important_kind_inside():
    """Folders are colored too, or they fall behind their files (owner,
    2026-12-08): a folder has the color of the most important kind among the files
    shown under it, at any depth (to work on before ready to commit before the
    rest; conflicts first), so a collapsed folder still shows where the work is; a
    file keeps its own color; the row is redrawn when the color changes. A
    collapsed folder also says what it holds by code ("1 mod · 1 new · 1 nch")."""
    unchanged = FileChange("docs/guide.md", ".", ".", "unchanged")
    ignored = FileChange("build/", "!", "!", "ignored")
    files = [modified("src/app.py"), untracked("src/tools/deep/new.py"), unchanged,
             FileChange("src/util.py", ".", ".", "unchanged"), ignored, staged("etc/conf.py"),
             FileChange("lib/merge.py", "U", "U", "unmerged"), FileChange("lib/x.py", ".", "M", "ordinary")]
    root = build_tree(files)
    assert root.folders["src"].color == "todo-modified"
    assert root.folders["etc"].color == "done-modified"
    assert root.folders["src"].letter_summary == "1 mod · 1 new · 1 nch"
    assert root.folders["lib"].letter_summary == "1 cnf · 1 mod"
    assert root.folders["src"].folders["tools"].color == "todo-untracked"
    assert root.folders["docs"].color == "rest-unchanged"
    assert root.folders["lib"].color == "todo-conflicts"
    assert root.files["build"].change is ignored
    store = Gio.ListStore(item_type=TreeItem)
    sync_store(store, root.children)
    items = {store.get_item(i).path: store.get_item(i) for i in range(store.get_n_items())}
    assert items["src"].color == "todo-modified" and items["build/"].color == "rest-ignored"
    assert items["src"].summary == "1 mod · 1 new · 1 nch" and items["build/"].summary == ""
    tools = items["src"].children
    assert {tools.get_item(i).path: tools.get_item(i).color for i in range(tools.get_n_items())} == {
        "src/tools": "todo-untracked", "src/app.py": "todo-modified", "src/util.py": "rest-unchanged"}
    redrawn = []
    items["docs"].connect("changed", lambda *_: redrawn.append(True))
    items["docs"].update(build_tree([untracked("docs/new.md"), unchanged]).folders["docs"])
    assert items["docs"].color == "todo-untracked" and redrawn


def test_file_colors_end_at_the_same_place():
    """File rows' color ends at three quarters of the tree's visible width, the
    same place at any depth, folders' at the end of the row (owner, 2026-12-08:
    folders stand out, files read as their contents); never a negative margin."""
    from gitcc.widgets.change_tree import FILE_COLOR_SHARE, file_color_gap
    assert FILE_COLOR_SHARE == 0.75
    assert file_color_gap(400) == 100 and file_color_gap(401) == 100
    assert file_color_gap(0) == 0 and file_color_gap(-5) == 0


def test_rows_end_with_three_letter_codes():
    """Rows end with a three-letter code, not git's one letter (owner, 2026-12-19:
    clearer). Protects against a letter without its code (a row would show a bare
    "M" or "×" next to "mod"), two meanings sharing one code, and a partly staged
    file looking fully staged: it gets "+" and says in its tooltip that only the
    staged part is committed. Folder summaries count by code, "mod+" after "mod"."""
    from gitcc.git.models import CODES
    from gitcc.widgets.change_tree import LETTER_ORDER, _tooltip
    assert set(LETTER_ORDER) == set(CODES)
    assert all(len(code) == 3 and code.isalpha() for code in CODES.values())
    assert len(set(CODES.values())) == len(CODES)
    cases = {
        FileChange("a", ".", "M", "ordinary"): "mod", FileChange("b", "M", ".", "ordinary"): "mod",
        FileChange("c", "M", "M", "ordinary"): "mod+", FileChange("d", "A", "M", "ordinary"): "add+",
        FileChange("e", "R", "M", "renamed", "old"): "ren+", FileChange("f", "D", ".", "ordinary"): "del",
        FileChange("g", ".", "T", "ordinary"): "typ", FileChange("h", "U", "U", "unmerged"): "cnf",
        FileChange("i", "?", "?", "untracked"): "new", FileChange("j", "!", "!", "ignored"): "ign",
        FileChange("k", ".", ".", "unchanged"): "nch",
        FileChange("l", ".", ".", "unchanged", unwatched=True): "skp",
        FileChange("m", ".", ".", "removed"): "der", FileChange("n", "A", ".", "history"): "trn",
    }
    for change, code in cases.items():
        assert change.code == code, change.path
    root = build_tree([modified("src/a.py"), FileChange("src/b.py", "M", "M", "ordinary"),
                       untracked("src/c.py"), modified("src/d.py")])
    assert root.folders["src"].letter_summary == "2 mod · 1 mod+ · 1 new"
    partly = root.folders["src"].files["b.py"]
    assert "only the staged part goes into the commit" in _tooltip(partly)
    renamed = build_tree([FileChange("e.py", "R", "M", "renamed", "old.py")]).files["e.py"]
    assert "renamed from old.py" in _tooltip(renamed) and "partly staged" in _tooltip(renamed)
    assert "partly" not in _tooltip(root.folders["src"].files["a.py"])
