"""Tests for milestone 7: ignore rules, undo last commit, repository-state handling."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from conftest import commit_file, git
from gitcc.git.ignore import IgnoreWhat, append_line, escape_pattern, ignore_line
from gitcc.git.repo import Repo
from gitcc.git.runner import GitError, GitResult, GitRunner


def run(coro):
    return asyncio.run(coro)


async def open_repo(path: Path) -> Repo:
    repo = await Repo.open(GitRunner(), path)
    await repo.refresh()
    return repo


# -- ignore (pure) ----------------------------------------------------------------


def test_ignore_lines_are_anchored_and_escaped():
    """The line written matches only the chosen path: anchored with "/" and with
    gitignore specials escaped, so "[draft].md" does not also ignore "d.md" and a
    file starting with "#" is not taken for a comment.
    """
    assert ignore_line(IgnoreWhat.FOLDER, "build") == "/build/"
    assert ignore_line(IgnoreWhat.FOLDER, "src/gen/") == "/src/gen/"
    # Escaping "[" is enough: without an opening bracket, "]" is literal.
    assert ignore_line(IgnoreWhat.FILE, "docs/[draft].md") == "/docs/\\[draft].md"
    assert ignore_line(IgnoreWhat.FILE, "#notes!.txt") == "/\\#notes\\!.txt"
    assert ignore_line(IgnoreWhat.EXTENSION, "src/app.min.js") == "*.js"
    assert escape_pattern("a b ") == "a b\\ "
    assert escape_pattern(" x") == "\\ x"
    with pytest.raises(ValueError):
        ignore_line(IgnoreWhat.EXTENSION, "Makefile")


def test_ignore_by_name_anywhere():
    """Ignoring one .venv can ignore them all (owner, 2026-12-08): "every folder
    named …" is the name with a trailing slash and no leading one (git applies it at
    any level, folders only), "everything named …" the bare name; both escaped. The
    dialog offers them after the narrow choice, which stays the default."""
    from gitcc.git.ignore import ignore_choices
    assert ignore_line(IgnoreWhat.ANY_FOLDER, "tools/api/.venv") == ".venv/"
    assert ignore_line(IgnoreWhat.ANY_FOLDER, "node_modules/") == "node_modules/"
    assert ignore_line(IgnoreWhat.ANY_NAME, "src/config.local.py") == "config.local.py"
    assert ignore_line(IgnoreWhat.ANY_NAME, "docs/#todo[1].md") == "\\#todo\\[1].md"
    assert ignore_choices("a/.venv", True) == [IgnoreWhat.FOLDER, IgnoreWhat.ANY_FOLDER]
    assert ignore_choices("a/b.py", False) == [IgnoreWhat.FILE, IgnoreWhat.ANY_NAME, IgnoreWhat.EXTENSION]
    assert ignore_choices("Makefile", False) == [IgnoreWhat.FILE, IgnoreWhat.ANY_NAME]


def test_append_line_only_appends(tmp_path):
    """Append only: a missing final newline is added first, existing lines are
    never rewritten or reordered, and an identical line is not written twice.
    """
    file = tmp_path / ".gitignore"
    file.write_bytes(b"# mine\n*.log")
    assert append_line(file, "/build/") is True
    assert file.read_bytes() == b"# mine\n*.log\n/build/\n"
    assert append_line(file, "/build/") is False
    assert file.read_bytes() == b"# mine\n*.log\n/build/\n"
    created = tmp_path / "info" / "exclude"
    assert append_line(created, "/local/") is True
    assert created.read_text() == "/local/\n"


def test_append_line_never_writes_through_a_symbolic_link(tmp_path):
    """A cloned repository's .gitignore can be a symbolic link to any file of the
    user (~/.bashrc): Ignore… must not append a line there. Refused with the reason,
    the target untouched (found 2026-12-08, Ignore in every project of a group)."""
    outside = tmp_path / "bashrc"
    outside.write_text("export A=1\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".gitignore").symlink_to(outside)
    with pytest.raises(ValueError, match="symbolic link"):
        append_line(repo / ".gitignore", "/build/")
    assert outside.read_text() == "export A=1\n"


def test_append_line_refuses_a_link_put_there_after_the_check(tmp_path, monkeypatch):
    """The link may appear between write_problem's look and the write (a pull, a
    switch, another program): the file is opened without following links
    (O_NOFOLLOW), so even then nothing is written outside the repository (security
    audit 2026-12-21; the check-then-open race of the 2026-12-14 review)."""
    from gitcc.git import ignore

    outside = tmp_path / "bashrc"
    outside.write_text("export A=1\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".gitignore").symlink_to(outside)
    monkeypatch.setattr(ignore, "write_problem", lambda _file: None)  # the look saw a plain file
    with pytest.raises(ValueError, match="symbolic link"):
        append_line(repo / ".gitignore", "/build/")
    assert outside.read_text() == "export A=1\n"


def test_ignore_in_every_project(tmp_path):
    """Ignore… in every project of a linked group (owner, 2026-12-08): the same line
    into each project's file; a project that has it already is skipped and named;
    if any file is refused (a symbolic link), nothing at all is written."""
    from gitcc.git.ignore import append_everywhere
    from gitcc.widgets.summaries import group_ignore_text
    roots = {name: tmp_path / name for name in ("app", "api", "web")}
    for root in roots.values():
        root.mkdir()
    (roots["api"] / ".gitignore").write_text(".venv/\n")
    targets = {name: root / ".gitignore" for name, root in roots.items()}
    result = append_everywhere(targets, ".venv/")
    assert (result.written, result.already, result.failed) == (("app", "web"), ("api",), ())
    assert all(f.read_text() == ".venv/\n" for f in targets.values())
    assert group_ignore_text(".venv/", ".gitignore", result) == (
        "Added .venv/ to .gitignore in 2 projects; 1 project had it already")
    assert group_ignore_text(".venv/", ".gitignore", append_everywhere(targets, ".venv/")) == (
        "Every project's .gitignore had .venv/ already")

    outside = tmp_path / "bashrc"
    outside.write_text("")
    (roots["web"] / ".gitignore").unlink()
    (roots["web"] / ".gitignore").symlink_to(outside)
    with pytest.raises(ValueError, match="Nothing was written. web: .gitignore is a symbolic link"):
        append_everywhere(targets, "*.log")
    assert "*.log" not in (roots["app"] / ".gitignore").read_text() and outside.read_text() == ""


# -- ignore (repository) -------------------------------------------------------------


def test_ignore_tracked_folder_and_stop_tracking(setup):
    """Acceptance check (CLAUDE.md §8): ignoring a tracked folder reports its
    tracked files, "stop tracking" removes them from the index only (they stay
    on disk), and check-ignore confirms the rule that was written. The private
    variant goes to info/exclude.
    """
    commit_file(setup.alice, "build/out.bin", "x\n", "Add build output")

    async def scenario():
        repo = await open_repo(setup.alice)
        assert await repo.tracked_files("build/") == ["build/out.bin"]
        append_line(setup.alice / ".gitignore", ignore_line(IgnoreWhat.FOLDER, "build"))
        await repo.stop_tracking("build/")
        assert await repo.check_ignore("build") == ".gitignore:1:/build/"
        assert repo.exclude_path == setup.alice / ".git" / "info" / "exclude"

    run(scenario())
    assert (setup.alice / "build/out.bin").exists()
    assert git(setup.alice, "diff", "--cached", "--name-status").split() == ["D", "build/out.bin"]


def test_ignore_every_folder_of_a_name_lists_and_untracks_all(setup):
    """"Every folder named .venv" covers the tracked files of every .venv folder, at
    any depth, not only the folder clicked: the dialog lists them all (git matches
    the line itself) and "Also stop tracking" untracks exactly that list, the files
    staying on disk; a file merely named .venv-notes and the narrow "/api/.venv/"
    line's own folder are told apart; check-ignore confirms the new rule elsewhere."""
    a = setup.alice
    for path in ("api/.venv/lib/x.py", "web/tools/.venv/bin/act", ".venv-notes.txt", "api/app.py"):
        commit_file(a, path, "x\n", f"Add {path}")

    async def scenario():
        repo = await open_repo(a)
        narrow = await repo.tracked_matching(ignore_line(IgnoreWhat.FOLDER, "api/.venv"))
        anywhere = await repo.tracked_matching(ignore_line(IgnoreWhat.ANY_FOLDER, "api/.venv"))
        append_line(a / ".gitignore", ignore_line(IgnoreWhat.ANY_FOLDER, "api/.venv"))
        await repo.stop_tracking_files(anywhere)
        rule = await repo.check_ignore("web/tools/.venv/bin/act")
        still = await repo.tracked_files(".")
        return narrow, anywhere, rule, still

    narrow, anywhere, rule, still = run(scenario())
    assert narrow == ["api/.venv/lib/x.py"]
    assert sorted(anywhere) == ["api/.venv/lib/x.py", "web/tools/.venv/bin/act"]
    assert rule == ".gitignore:1:.venv/"
    assert "api/.venv/lib/x.py" not in still and "web/tools/.venv/bin/act" not in still
    assert ".venv-notes.txt" in still and "api/app.py" in still
    assert (a / "web" / "tools" / ".venv" / "bin" / "act").exists()


# -- undo last commit ------------------------------------------------------------------


def test_undo_last_commit(setup):
    """Acceptance check (CLAUDE.md §8): after undo, `git diff --cached` equals the
    undone commit's changes and its message is returned for the commit box.
    """
    (setup.alice / "a.txt").write_text("a\n")
    git(setup.alice, "add", "--", "a.txt")
    git(setup.alice, "commit", "-q", "-m", "Add a\n\nBody text.")
    commit_diff = git(setup.alice, "diff", "HEAD~1", "HEAD")
    oid = git(setup.alice, "rev-parse", "HEAD").strip()

    async def scenario():
        repo = await open_repo(setup.alice)
        assert repo.state.can_undo_last_commit
        assert await repo.undo_last_commit(oid) == "Add a\n\nBody text."

    run(scenario())
    assert git(setup.alice, "diff", "--cached") == commit_diff
    assert git(setup.alice, "log", "-1", "--format=%s").strip() == "Initial commit"


def test_undo_refused_for_pushed_merge_and_root(setup, tmp_path):
    """Acceptance check (CLAUDE.md §8): Undo is never offered for pushed, merge or
    root commits; and a stale request (HEAD moved meanwhile) changes nothing.
    """
    async def scenario():
        repo = await open_repo(setup.alice)
        assert not repo.state.can_undo_last_commit  # the initial commit is pushed

        git(setup.alice, "switch", "-q", "-c", "side")
        commit_file(setup.alice, "s.txt", "s\n", "Side")
        git(setup.alice, "switch", "-q", "main")
        commit_file(setup.alice, "m.txt", "m\n", "Main")
        git(setup.alice, "merge", "-q", "--no-ff", "--no-edit", "side")
        state = await repo.refresh()
        assert state.head_parents == 2 and not state.can_undo_last_commit

        commit_file(setup.alice, "n.txt", "n\n", "Newer")
        with pytest.raises(ValueError, match="changed meanwhile"):
            await repo.undo_last_commit("0" * 40)

        fresh = tmp_path / "fresh"
        git(tmp_path, "init", "-q", str(fresh))
        git(fresh, "config", "user.name", "X")
        git(fresh, "config", "user.email", "x@example.com")
        commit_file(fresh, "f.txt", "f\n", "Root")
        root_repo = await open_repo(fresh)
        assert root_repo.state.head_parents == 0 and not root_repo.state.can_undo_last_commit

    run(scenario())


# -- repository states -----------------------------------------------------------------


def test_vanished_remote_branch_notice(setup):
    """CLAUDE.md §4.10: when the selected remote branch disappears (deleted on the
    remote and pruned), the app falls back to the default and says why.
    """
    git(setup.alice, "push", "-q", "origin", "main:topic")
    git(setup.alice, "fetch", "-q")

    async def scenario():
        repo = await open_repo(setup.alice)
        notices: list[str] = []
        repo.connect("notice", lambda _r, message: notices.append(message))
        repo.set_compare_ref("origin/topic")
        await repo.refresh()
        git(setup.bob, "push", "-q", "origin", "--delete", "topic")
        await repo.fetch("origin")
        state = await repo.refresh()
        assert state.compare_ref == "origin/main"
        assert notices and "origin/topic no longer exists" in notices[-1]

    run(scenario())


def test_lock_error_detected_and_lock_kept(setup):
    """CLAUDE.md §4.10: a command failing on index.lock is recognized (the app then
    offers Retry and shows the lock path) and the lock file is never deleted.
    """
    lock = setup.alice / ".git" / "index.lock"
    lock.write_text("")
    (setup.alice / "a.txt").write_text("a\n")

    async def scenario():
        repo = await open_repo(setup.alice)
        with pytest.raises(GitError) as info:
            await repo.stage(["a.txt"])
        assert info.value.is_lock_error
        assert info.value.lock_path == str(lock)

    run(scenario())
    assert lock.exists()
    error = GitError(GitResult([], 128, b"", "fatal: Unable to create '/r/.git/index.lock': File exists."))
    assert error.lock_path == "/r/.git/index.lock"


def test_remove_remote(setup):
    """Removing a remote drops its remote branches and the upstream of branches
    tracking it, but never touches the repository it points to. A compare branch
    on that remote falls back without a misleading "no longer exists" notice, and
    an unknown name is refused.
    """
    async def scenario():
        repo = await open_repo(setup.alice)
        notices: list[str] = []
        repo.connect("notice", lambda _r, message: notices.append(message))
        with pytest.raises(ValueError):
            await repo.remove_remote("nas")
        await repo.remove_remote("origin")
        state = await repo.refresh()
        assert state.remotes == () and state.remote_branches == ()
        assert state.upstream is None and state.compare_ref is None
        assert notices == []

    run(scenario())
    assert git(setup.remote, "rev-parse", "main")  # the remote repository is intact


def test_add_remote(tmp_path):
    """"Add remote…" for a repository without one (CLAUDE.md §4.10)."""
    work = tmp_path / "work"
    git(tmp_path, "init", "-q", str(work))

    async def scenario():
        repo = await open_repo(work)
        assert repo.state.remotes == ()
        await repo.add_remote("origin", "/mnt/nas/work.git")
        state = await repo.refresh()
        assert state.remote("origin").fetch_url == "/mnt/nas/work.git"

    run(scenario())
