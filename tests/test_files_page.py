"""Files page (full spec §9 "Files page", M26, approved 2026-12-07): step F1, the
file on disk for the Content tab. No display."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from conftest import commit_file, git
from gitcc import config
from gitcc.git.file_versions import (
    DISK,
    HEAD,
    LOCAL,
    REMOTE,
    FileVersion,
    FileVersions,
    parse_ls_tree_blob,
    version_words,
)
from gitcc.git.repo import Repo
from gitcc.git.runner import GitRunner


def run(coro):
    return asyncio.run(coro)


async def open_repo(path: Path) -> Repo:
    repo = await Repo.open(GitRunner(), path)
    await repo.refresh()
    return repo


def test_worktree_content_reads_the_file_on_disk(setup):
    """Content shows the file as it is now, uncommitted changes included, read
    locally (no git command, so no filter of the repository runs); a binary file
    and one above diff.max_chars give only their size."""
    (setup.alice / "README.md").write_text("hello\nedited, not committed\n")
    (setup.alice / "image.bin").write_bytes(b"\x89PNG\0\0data")
    (setup.alice / "big.txt").write_text("x" * 50)
    saved = config.current()
    config.set_current(config.Config({"diff.max_chars": 40}))  # README 28, big.txt 50
    try:
        async def scenario():
            repo = await open_repo(setup.alice)
            return (await repo.worktree_content("README.md"), await repo.worktree_content("image.bin"),
                    await repo.worktree_content("big.txt"))

        text, binary, big = run(scenario())
    finally:
        config.set_current(saved)
    assert text.text == "hello\nedited, not committed\n"
    assert binary.text is None and binary.binary
    assert big.text is None and not big.binary and big.size == 50


def test_worktree_content_stays_in_the_work_tree(setup, tmp_path):
    """A path leaving the work tree is refused, a symbolic link is never followed
    (only its target is named: a link to a file elsewhere does not show that file),
    and a file deleted but not committed says so."""
    secret = tmp_path / "outside.txt"
    secret.write_text("not part of the repository\n")
    os.symlink(secret, setup.alice / "link.txt")
    commit_file(setup.alice, "gone.txt", "soon deleted\n", "Add gone")
    (setup.alice / "gone.txt").unlink()

    async def scenario():
        repo = await open_repo(setup.alice)
        link = await repo.worktree_content("link.txt")
        with pytest.raises(ValueError, match="Not a file of this repository"):
            await repo.worktree_content("../outside.txt")
        with pytest.raises(ValueError, match="deleted, not committed yet"):
            await repo.worktree_content("gone.txt")
        return link

    link = run(scenario())
    assert link.text == f"A symbolic link to {secret}\n"
    assert "not part of the repository" not in link.text


# -- F2: Versions ----------------------------------------------------------------------


def test_ls_tree_blob():
    """The object id of the file on a branch, or None when it is not there (ls-tree
    prints nothing); a tab or space in the file name does not confuse it. A folder
    or a submodule at that path is no version of the file: "Use this version…"
    must never bring back a whole folder in its place (security audit 2026-12-21)."""
    blob = "a" * 40
    assert parse_ls_tree_blob(f"100644 blob {blob}\tmy file.txt\0".encode()) == blob
    assert parse_ls_tree_blob(b"") is None
    assert parse_ls_tree_blob(f"040000 tree {blob}\tmy file.txt\0".encode()) is None
    assert parse_ls_tree_blob(f"160000 commit {blob}\tmy file.txt\0".encode()) is None


def test_version_words_and_rows():
    """Each row says what the file is there, compared with the file on disk first,
    then with the last commit; the "last commit" row is listed only when it differs
    from the file on disk (owner, 2026-12-07: telling the two apart matters)."""
    disk, head = FileVersion("main", DISK, None, "d" * 40), FileVersion("main", HEAD, "HEAD", "h" * 40)
    same_disk = FileVersion("x", LOCAL, "refs/heads/x", "d" * 40)
    same_head = FileVersion("origin/main", REMOTE, "refs/remotes/origin/main", "h" * 40, "origin")
    other = FileVersion("feat", LOCAL, "refs/heads/feat", "f" * 40, commits_there=2)
    absent = FileVersion("old", LOCAL, "refs/heads/old", None)
    versions = FileVersions("a.txt", disk, head, (same_disk, other, absent, same_head))
    words = [version_words(v, versions) for v in versions.rows]
    assert words == ["on disk, your version", "last commit · differs from disk", "same as on disk",
                     "different · 2 commits there", "file not there", "same as your last commit"]
    clean = FileVersions("a.txt", disk, FileVersion("main", HEAD, "HEAD", "d" * 40), ())
    assert [v.kind for v in clean.rows] == [DISK]
    gone = FileVersions("a.txt", FileVersion("main", DISK, None, None), head, ())
    assert version_words(gone.disk, gone) == "deleted on disk, not committed yet"


def test_file_versions_on_every_branch(setup):
    """Versions compares the file by object id on disk (hash-object --no-filters:
    no filter runs, nothing is written), in the last commit, on every other local
    branch and every remote branch; a branch that differs counts its commits changing
    the file that the current branch lacks. Comparing shows the change from that
    version to the file on disk; a short branch name is refused (full refs only)."""
    a = setup.alice
    git(a, "branch", "same")
    git(a, "switch", "-q", "-c", "feature")
    commit_file(a, "README.md", "hello\nfeature 1\n", "Feature 1")
    commit_file(a, "README.md", "hello\nfeature 2\n", "Feature 2")
    git(a, "switch", "-q", "-c", "nofile", "main")
    git(a, "rm", "-q", "README.md")
    git(a, "commit", "-q", "-m", "Remove README")
    git(a, "switch", "-q", "main")
    (a / "README.md").write_text("hello\nmy edit\n")
    objects = sorted(p.name for p in (a / ".git" / "objects").rglob("*") if p.is_file())

    async def scenario():
        repo = await open_repo(a)
        versions = await repo.file_versions("README.md")
        diff = await repo.diff_with_version("refs/heads/feature", "README.md")
        feature = next(v for v in versions.branches if v.name == "feature")
        content = await repo.blob_content(feature.blob, "README.md")
        with pytest.raises(ValueError, match="Not a branch"):
            await repo.diff_with_version("feature", "README.md")
        return versions, diff, content

    versions, diff, content = run(scenario())
    words = {v.name: version_words(v, versions) for v in versions.rows if v.kind not in (DISK, HEAD)}
    assert words == {"feature": "different · 2 commits there", "nofile": "file not there",
                     "same": "same as your last commit", "origin/main": "same as your last commit"}
    assert [v.kind for v in versions.rows][:2] == [DISK, HEAD]  # the edit on disk: both rows
    assert versions.disk.blob == git(a, "hash-object", "README.md").strip()
    assert "-feature 2" in diff and "+my edit" in diff
    assert content.text == "hello\nfeature 2\n"
    assert sorted(p.name for p in (a / ".git" / "objects").rglob("*") if p.is_file()) == objects


# -- F3: History -----------------------------------------------------------------------


def test_parse_history():
    """Each commit of the file's history with both dates (the list is ordered and
    shown by the commit date, M25) and the file's name in that commit; a field or a
    name with a space stays whole."""
    from gitcc.git import parsers
    sep, rs = "\x1f", "\x1e"
    a, b = "a" * 40, "b" * 40
    data = (f"{rs}{a}{sep}aaaaaaa{sep}Edit, again{sep}Anna{sep}100{sep}150{sep}{b}\0\0new name.txt\0"
            f"{rs}{b}{sep}bbbbbbb{sep}First{sep}Bob{sep}50{sep}60{sep}\0\0old.txt\0").encode()
    (first, first_path), (second, second_path) = parsers.parse_history(data)
    assert (first.oid, first.summary, first.timestamp, first.when, first.parents) == (a, "Edit, again", 100, 150, (b,))
    assert (first_path, second_path) == ("new name.txt", "old.txt")
    assert second.parents == ()


def test_file_history_follows_renames_and_names_the_branches(setup):
    """This branch follows the file through a rename (older commits carry its older
    name); All branches lists every branch's commits changing it, each with the
    branches that contain it and whether the current branch has it; two commits are
    compared across the rename."""
    a = setup.alice
    commit_file(a, "README.md", "hello\nedit 1\n", "Edit 1")
    git(a, "mv", "README.md", "DOC.md")
    git(a, "commit", "-q", "-m", "Rename")
    commit_file(a, "DOC.md", "hello\nedit 1\nedit 2\n", "Edit 2")
    git(a, "switch", "-q", "-c", "feature")
    commit_file(a, "DOC.md", "hello\nedit 1\nedit 2\nfeature\n", "Feature edit")
    git(a, "switch", "-q", "main")
    oid = {s: git(a, "log", "--all", "--format=%H", "--fixed-strings", f"--grep={s}").split()[0]
           for s in ("Edit 1", "Edit 2", "Rename", "Feature edit")}

    async def scenario():
        repo = await open_repo(a)
        mine = await repo.file_history("DOC.md", all_branches=False)
        every = await repo.file_history("DOC.md", all_branches=True)
        diff = await repo.diff_between(oid["Edit 1"], oid["Edit 2"], ["README.md", "DOC.md"])
        return mine, every, diff

    mine, every, diff = run(scenario())
    paths = {e.commit.summary: e.path for e in mine.entries}
    assert paths == {"Edit 2": "DOC.md", "Rename": "DOC.md", "Edit 1": "README.md", "Initial commit": "README.md"}
    assert "Feature edit" not in paths
    branches = {e.commit.summary: (set(e.branches), e.on_current) for e in every.entries}
    assert branches["Feature edit"] == ({"feature"}, False)
    assert branches["Edit 2"] == ({"main", "feature"}, True)
    assert "+edit 2" in diff and "DOC.md" in diff


# -- F5: Deleted filter ----------------------------------------------------------------


def test_parse_deletions():
    """Each deleting commit with its ids, commit date and every path it deleted,
    newest first as git listed them; a name with a space stays whole, a record
    without names (nothing to list) gives an empty list, not a crash."""
    from gitcc.git import parsers
    sep, rs = "\x1f", "\x1e"
    a, b = "a" * 40, "b" * 40
    data = (f"{rs}{a}{sep}aaaaaaa{sep}200\0\0dir/with space.txt\0old.txt\0"
            f"{rs}{b}{sep}bbbbbbb{sep}100\0").encode()
    assert parsers.parse_deletions(data) == [
        (a, "aaaaaaa", 200, ["dir/with space.txt", "old.txt"]),
        (b, "bbbbbbb", 100, []),
    ]
    assert parsers.parse_deletions(b"") == []


def test_deleted_files_lists_only_files_gone_now(setup):
    """The Deleted filter lists the files the current branch's history deleted and
    that are not there now, each with its newest deletion; a rename is not a
    deletion, a file created again (staged, or only on disk) is not listed, and a
    deletion made only on another branch is not either. The rows are of the
    Deleted kind and end with "×", the Deleted box's symbol (their note says when)."""
    from gitcc.widgets.commit_filter import Kind, kind_of
    a = setup.alice

    def short(message: str) -> str:
        return git(a, "log", "-1", "--format=%h", "--fixed-strings", f"--grep={message}").strip()

    def delete(path: str, message: str) -> None:
        git(a, "rm", "-q", "--", path)
        git(a, "commit", "-q", "-m", message)

    for path in ("old.txt", "dir/with space.txt", "twice.txt", "back.txt", "staged.txt"):
        commit_file(a, path, f"content of {path}\n", f"Add {path}")
    commit_file(a, "moved.txt", "a file long enough to be found again after its rename\n", "Add moved")
    delete("old.txt", "Delete old")
    delete("dir/with space.txt", "Delete spaced")
    delete("twice.txt", "Delete twice, first")
    commit_file(a, "twice.txt", "back for a while\n", "Twice again")
    delete("twice.txt", "Delete twice, second")
    delete("back.txt", "Delete back")
    (a / "back.txt").write_text("created again, untracked\n")
    delete("staged.txt", "Delete staged")
    (a / "staged.txt").write_text("created again, staged\n")
    git(a, "add", "--", "staged.txt")
    git(a, "mv", "moved.txt", "renamed.txt")
    git(a, "commit", "-q", "-m", "Rename moved")
    git(a, "switch", "-q", "-c", "feature")
    delete("README.md", "Delete readme on feature")
    git(a, "switch", "-q", "main")

    async def scenario():
        repo = await open_repo(a)
        return await repo.deleted_files()

    deleted = run(scenario())
    assert [c.path for c in deleted] == ["dir/with space.txt", "old.txt", "twice.txt"]
    notes = {c.path: c.note for c in deleted}
    assert notes["old.txt"].startswith(f"deleted in {short('Delete old')} on ")
    assert notes["twice.txt"].startswith(f"deleted in {short('Delete twice, second')} on ")
    assert all(kind_of(c) is Kind.DELETED and c.letter == "×" for c in deleted)


def test_deleted_files_on_an_unborn_branch(tmp_path):
    """A repository without commits has no history to read: the Deleted filter
    lists nothing instead of failing on `git log HEAD`."""
    git(tmp_path, "init", "-q", "-b", "main")

    async def scenario():
        repo = await open_repo(tmp_path)
        return await repo.deleted_files()

    assert run(scenario()) == ()


# -- Group mode ------------------------------------------------------------------------


async def open_group(paths: list[Path]):
    from gitcc.git.group_repo import GroupRepo
    group = GroupRepo("Work", "main", ("Alice", "alice@example.com"), [await open_repo(p) for p in paths])
    await group.refresh()
    return group


def test_group_deleted_files_are_group_paths(tmp_path):
    """In group mode the Deleted filter lists each project's deletions under its
    label (the tree's root folders), so a deletion is never shown in, or recovered
    into, another project; a deletion on another branch of a project is not listed."""
    from test_repo_set import make_project
    api, web = make_project(tmp_path, "api"), make_project(tmp_path, "web")
    commit_file(api, "old.py", "old\n", "Add old")
    git(api, "rm", "-q", "--", "old.py")
    git(api, "commit", "-q", "-m", "Delete old")
    git(web, "switch", "-q", "-c", "feature")
    git(web, "rm", "-q", "--", "README.md")
    git(web, "commit", "-q", "-m", "Delete readme on feature")
    git(web, "switch", "-q", "main")

    async def scenario():
        group = await open_group([api, web])
        return group.labels, await group.deleted_files()

    labels, deleted = run(scenario())
    assert labels == ["api", "web"]
    assert [c.path for c in deleted] == ["api/old.py"]


def test_group_file_reads_go_to_its_own_project(tmp_path):
    """The Files page in group mode reads a file's versions, history and content in
    the project the tree shows it under (`GroupRepo.member_of`, the page's
    `_target`): two projects with a README.md of their own never show each other's
    versions or commits, and a project's own folder is not a file to read."""
    from test_repo_set import make_project
    api, web = make_project(tmp_path, "api"), make_project(tmp_path, "web")
    commit_file(web, "README.md", "web\nonly in web\n", "Web edit")

    async def scenario():
        group = await open_group([api, web])
        api_repo, api_path = group.member_of("api/README.md")
        web_repo, web_path = group.member_of("web/README.md")
        return (api_repo.root, api_path, web_repo.root, web_path,
                await api_repo.worktree_content(api_path),
                await web_repo.file_history(web_path, all_branches=False),
                await api_repo.file_history(api_path, all_branches=False),
                await web_repo.file_versions(web_path),
                group.member_of("api")[1])

    api_root, api_path, web_root, web_path, content, web_history, api_history, versions, own = run(scenario())
    assert (api_root.resolve(), api_path) == (api.resolve(), "README.md")
    assert (web_root.resolve(), web_path) == (web.resolve(), "README.md")
    assert content.text == "api\n"
    assert [e.commit.summary for e in web_history.entries] == ["Web edit", "Initial commit"]
    assert [e.commit.summary for e in api_history.entries] == ["Initial commit"]
    assert versions.path == "README.md" and versions.disk.blob == versions.head.blob
    assert own == "."


def test_file_panel_tabs_say_why_they_do_not_apply():
    """The file panel (M27 W2): a tab that cannot show anything is insensitive with
    its reason, never an empty or misleading view. A folder has only Changes (where
    there is a Changes tab); an untracked file has no versions and no history, so
    the panel shows another tab; the tab chosen comes back with the next file it
    fits."""
    from types import SimpleNamespace

    from gitcc.git.models import FileChange
    from gitcc.widgets.file_tabs import (
        CHANGES, CONTENT, FOLDER_REASON, HISTORY, UNTRACKED_REASON, VERSIONS, shown_tab, tab_problems)
    workspace = (CHANGES, CONTENT, VERSIONS, HISTORY)
    folder = SimpleNamespace(is_folder=True, change=None)
    new = SimpleNamespace(is_folder=False, change=FileChange("n.py", "?", "?", "untracked"))
    tracked = SimpleNamespace(is_folder=False, change=FileChange("a.py", ".", "M", "ordinary"))
    assert tab_problems(folder, True) == {CONTENT: FOLDER_REASON, VERSIONS: FOLDER_REASON, HISTORY: FOLDER_REASON}
    assert tab_problems(folder, False) == {}  # the Files page: each tab says "select a file"
    assert tab_problems(new, True) == {VERSIONS: UNTRACKED_REASON, HISTORY: UNTRACKED_REASON}
    assert tab_problems(tracked, True) == {} and tab_problems(None, True) == {}
    assert shown_tab(HISTORY, workspace, tab_problems(folder, True)) == CHANGES
    assert shown_tab(HISTORY, workspace[1:], tab_problems(new, False)) == CONTENT
    assert shown_tab(HISTORY, workspace, tab_problems(tracked, True)) == HISTORY


def test_file_panel_is_the_one_copy():
    """Extract, never copy (owner, 2026-12-07): the file's tabs, their lists and its
    actions live in widgets/file_panel.py; the Workspace page uses it (M27 W3, the
    Changes tab on) and keeps no copy."""
    src = Path(__file__).resolve().parent.parent / "src" / "gitcc" / "widgets"
    for name in ("_load_versions", "_load_history", "_on_open_commit", "_show_compare", "= VersionsList()"):
        holders = [p.name for p in src.glob("*.py") if name in p.read_text(encoding="utf-8")]
        assert holders == ["file_panel.py"], (name, holders)
    assert "FilePanel(changes=True)" in (src / "workspace_page.py").read_text(encoding="utf-8")


def test_workspace_is_one_page_for_every_file():
    """M27 (owner, 2026-12-13): the Commit and Files pages are one, Workspace; no
    page is left behind that a shortcut or a "Show in…" could still open. The
    switcher is Workspace · Push · Branches · Pipelines · Repository · Init on
    Alt+1…6 (M35, M37);
    every "Show in Workspace" lands there with the file revealed; Deleted earlier
    is a box of its filters; "Show history" opens the History tab, never another
    page."""
    from gitcc import shortcuts
    root = Path(__file__).resolve().parent.parent / "src" / "gitcc"
    accels = shortcuts.accelerators()
    assert [accels[f"win.page::{p}"] for p in ("workspace", "push", "branches", "pipelines", "repository",
                                               "init")] == [
        ["<Alt>1"], ["<Alt>2"], ["<Alt>3"], ["<Alt>4"], ["<Alt>5"], ["<Alt>6"]]
    assert "win.page::commit" not in accels and "win.page::files" not in accels
    every = "\n".join(p.read_text(encoding="utf-8") for p in root.rglob("*.py"))
    for old in ('set_visible_child_name("commit")', 'set_visible_child_name("files")', "_files_page",
                "_commit_page", "FilesPage(", "CommitPage("):
        assert old not in every, old
    page = (root / "widgets" / "workspace_page.py").read_text(encoding="utf-8")
    assert "BOXES_HERE = (*BOXES, DELETED_BOX)" in page and '("Show history", "history")' in page
    assert "self._panel.set_tab(HISTORY)" in page
    show = (root / "win" / "commit.py").read_text(encoding="utf-8")
    assert 'set_visible_child_name("workspace")\n        self._workspace_page.reveal(path)' in show
