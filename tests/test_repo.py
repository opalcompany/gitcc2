"""Integration tests for gitcc.git.repo, runner and history on temporary repositories."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from conftest import commit_file, git
from gitcc.git.history import CommandHistory
from gitcc.git.merge import Strategy
from gitcc.git.models import Category, CommandRecord, Operation
from gitcc.git.repo import NotARepositoryError, NotFastForwardError, Repo
from gitcc.git.push_plan import plan_push
from gitcc.git.runner import GitError, GitResult, GitRunner, display_command, redact
from gitcc.git.sync import fetch_remote
from gitcc.widgets.change_tree import CheckState, build_tree


def run(coro):
    return asyncio.run(coro)


async def open_repo(path: Path) -> Repo:
    repo = await Repo.open(GitRunner(), path)
    await repo.refresh()
    return repo


def test_open_and_state(setup):
    async def scenario():
        sub = setup.alice / "docs"
        sub.mkdir()
        repo = await open_repo(sub)  # opening from a subfolder finds the root
        state = repo.state
        assert repo.root == setup.alice
        assert state.head.head == "main" and state.upstream == "origin/main"
        assert state.compare_ref == "origin/main"
        assert (state.compare_ahead, state.compare_behind) == (0, 0)
        assert state.identity.name.value == "Alice"
        assert state.identity.email.scope == "local"
        assert state.remote("origin").fetch_url == str(setup.remote)
        assert state.operation is Operation.NONE

    run(scenario())


def test_open_rejects_non_repositories(setup, tmp_path):
    with pytest.raises(NotARepositoryError):
        run(Repo.open(GitRunner(), tmp_path / "missing"))
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(NotARepositoryError):
        run(Repo.open(GitRunner(), plain))
    with pytest.raises(NotARepositoryError, match="bare"):
        run(Repo.open(GitRunner(), setup.remote))


def test_fetch_updates_behind_and_freshness(setup):
    commit_file(setup.bob, "bob.txt", "from bob\n", "Bob's change")
    git(setup.bob, "push", "-q", "origin", "main")

    async def scenario():
        repo = await open_repo(setup.alice)
        assert repo.state.last_fetch is None or repo.state.compare_behind == 0
        await repo.fetch("origin")
        state = await repo.refresh()
        assert state.compare_behind == 1 and state.compare_ahead == 0
        assert state.last_fetch is not None

    run(scenario())


def test_stage_and_unstage_folder(setup):
    (setup.alice / "src/sub").mkdir(parents=True)
    (setup.alice / "src/a.py").write_text("a\n")
    (setup.alice / "src/sub/b.py").write_text("b\n")

    async def scenario():
        repo = await open_repo(setup.alice)
        root = build_tree(repo.state.status.changes)
        assert root.folders["src"].check_state is CheckState.UNCHECKED

        await repo.stage([root.folders["src"].pathspec()])
        state = await repo.refresh()
        assert build_tree(state.status.changes).folders["src"].check_state is CheckState.CHECKED
        # Same result as `git add -- src/` in a terminal:
        assert git(setup.alice, "diff", "--cached", "--name-only").split() == [
            "src/a.py",
            "src/sub/b.py",
        ]

        await repo.unstage(["src/"])
        state = await repo.refresh()
        assert all(c.is_untracked for c in state.status.changes)

    run(scenario())


def test_stage_uses_literal_paths(setup):
    """Against a real repository: file names are passed to git literally, never
    as glob patterns (GIT_LITERAL_PATHSPECS in the runner). With glob matching,
    staging a file called "[ab].py" would also stage "a.py" -- and the same bug
    in Discard would throw away changes the user never selected.
    """
    (setup.alice / "[ab].py").write_text("x\n")
    (setup.alice / "a.py").write_text("a\n")

    async def scenario():
        repo = await open_repo(setup.alice)
        await repo.stage(["[ab].py"])
        assert git(setup.alice, "diff", "--cached", "--name-only").split() == ["[ab].py"]

    run(scenario())


def test_unstage_folder_with_rename_from_outside(setup):
    """Against a real repository: a file moved into a folder with `git mv` shows
    as a staged rename. Unticking the folder must unstage both halves (new path
    and old path outside the folder), leaving the index exactly as before the
    move, as `git restore --staged` on both paths would in a terminal.
    """
    (setup.alice / "docs").mkdir()
    git(setup.alice, "mv", "README.md", "docs/README.md")

    async def scenario():
        repo = await open_repo(setup.alice)
        docs = build_tree(repo.state.status.changes).folders["docs"]
        assert docs.check_state is CheckState.CHECKED
        await repo.unstage(docs.unstage_paths())
        # Both halves of the rename are unstaged, nothing is left in the index.
        assert git(setup.alice, "diff", "--cached", "--name-only") == ""

    run(scenario())


def test_diff_staged_unstaged_and_untracked(setup):
    """The diff pane's data: for one file, the staged and the unstaged change
    come back separately; for a folder, untracked files inside it are added to the
    unstaged part as all-added (they have no diff of their own in `git diff`).
    """
    readme = setup.alice / "README.md"
    readme.write_text("hello\nstaged line\n")
    git(setup.alice, "add", "--", "README.md")
    readme.write_text("hello\nstaged line\nunstaged line\n")
    (setup.alice / "notes").mkdir()
    (setup.alice / "notes/todo.txt").write_text("new file\n")

    async def scenario():
        repo = await open_repo(setup.alice)
        staged, unstaged = await repo.diff(["README.md"], [])
        assert "+staged line" in staged and "unstaged line" not in staged
        assert "+unstaged line" in unstaged and "+staged line" not in unstaged

        staged, unstaged = await repo.diff(["notes/"], ["notes/todo.txt"])
        assert staged == ""
        assert "+new file" in unstaged and "notes/todo.txt" in unstaged

    run(scenario())


def test_diff_on_unborn_branch(tmp_path):
    """In a brand-new repository (no commits yet) there is no HEAD to compare
    with; the staged diff must still work and show the staged file as new,
    because that is exactly when a user makes the first commit.
    """
    repo_dir = tmp_path / "fresh"
    git(tmp_path, "init", "-q", str(repo_dir))
    (repo_dir / "a.txt").write_text("first\n")
    git(repo_dir, "add", "--", "a.txt")

    async def scenario():
        repo = await open_repo(repo_dir)
        assert repo.state.head.unborn and repo.state.head_pushed is None
        staged, _ = await repo.diff(["a.txt"], [])
        assert "+first" in staged

    run(scenario())


def test_commit_and_amend(setup):
    """Committing from the app: the message (with a body) ends up in the commit
    exactly as typed; it is passed through a temp file (`-F`), so the console
    shows only the file name and the file is deleted afterwards. Amend replaces
    the last commit instead of adding one. `head_pushed` (which hides Amend for
    pushed commits) is false for a new local commit and true once pushed.
    """
    (setup.alice / "a.txt").write_text("a\n")
    git(setup.alice, "add", "--", "a.txt")

    async def scenario():
        repo = await open_repo(setup.alice)
        assert repo.state.head_pushed is True  # the initial commit is on origin/main
        records: list[CommandRecord] = []
        repo.runner.connect("command-finished", lambda _r, rec: records.append(rec))

        await repo.commit("Add a\n\nLonger explanation.")
        assert git(setup.alice, "log", "-1", "--format=%B").strip() == "Add a\n\nLonger explanation."
        commit_argv = next(r.argv for r in records if "commit" in r.argv)
        tmp = Path(commit_argv[commit_argv.index("-F") + 1])
        assert not tmp.exists() and "Longer" not in " ".join(commit_argv)
        state = await repo.refresh()
        assert state.head_pushed is False

        count = git(setup.alice, "rev-list", "--count", "HEAD")
        assert await repo.last_commit_message() == "Add a\n\nLonger explanation."
        await repo.commit("Add a (reworded)", amend=True)
        assert git(setup.alice, "rev-list", "--count", "HEAD") == count
        assert git(setup.alice, "log", "-1", "--format=%s").strip() == "Add a (reworded)"

        git(setup.alice, "push", "-q", "origin", "main")
        state = await repo.refresh()
        assert state.head_pushed is True

    run(scenario())


def test_detects_merge_in_progress(setup):
    commit_file(setup.bob, "README.md", "bob\n", "Bob edits README")
    git(setup.bob, "push", "-q", "origin", "main")
    commit_file(setup.alice, "README.md", "alice\n", "Alice edits README")
    git(setup.alice, "fetch", "-q")
    with pytest.raises(Exception):
        git(setup.alice, "merge", "origin/main")

    async def scenario():
        repo = await open_repo(setup.alice)
        assert repo.state.operation is Operation.MERGE
        assert any(c.is_conflicted for c in repo.state.status.changes)

    run(scenario())


def test_merge_message_is_offered_after_the_conflicts(setup):
    """After resolving a merge's conflicts the Workspace offers git's own message
    (owner, 2026-12-21: the box was empty, so "Commit merge" stayed off): MERGE_MSG
    read without its comment lines ("# Conflicts:"), which `commit -F` would keep;
    with it the merge completes as a merge commit. None without a merge."""
    from gitcc.git.parsers import without_comments

    assert without_comments("Merge x\n\n# Conflicts:\n#\tREADME.md\n") == "Merge x"
    commit_file(setup.bob, "README.md", "bob\n", "Bob edits README")
    git(setup.bob, "push", "-q", "origin", "main")
    commit_file(setup.alice, "README.md", "alice\n", "Alice edits README")
    git(setup.alice, "fetch", "-q")
    with pytest.raises(Exception):
        git(setup.alice, "merge", "origin/main")
    (setup.alice / "README.md").write_text("both\n")
    git(setup.alice, "add", "--", "README.md")

    async def scenario():
        repo = await open_repo(setup.alice)
        message = await repo.merge_message()
        assert message.startswith("Merge remote-tracking branch 'origin/main'") and "#" not in message
        await repo.commit(message)
        assert await repo.merge_message() is None
        return message

    message = run(scenario())
    assert git(setup.alice, "log", "-1", "--format=%B").strip() == message
    assert len(git(setup.alice, "log", "-1", "--format=%P").split()) == 2


def test_switch_validates_and_reports_errors(setup):
    async def scenario():
        repo = await open_repo(setup.alice)
        with pytest.raises(GitError):
            await repo.switch("no-such-branch")
        with pytest.raises(GitError):
            await repo.switch("bad..name")

    run(scenario())


def test_pull_fast_forwards(setup):
    """Pull brings in the remote's new commits with a fast-forward and reports how
    many; pulling again when up to date runs no merge at all.
    """
    commit_file(setup.bob, "b1.txt", "1\n", "Bob 1")
    commit_file(setup.bob, "b2.txt", "2\n", "Bob 2")
    git(setup.bob, "push", "-q", "origin", "main")

    async def scenario():
        repo = await open_repo(setup.alice)
        assert await repo.pull("origin", "main") == 2
        assert git(setup.alice, "rev-parse", "HEAD") == git(setup.bob, "rev-parse", "HEAD")
        assert await repo.pull("origin", "main") == 0

    run(scenario())


def test_pull_refuses_diverged_branches(setup):
    """When both sides have new commits, Pull must not merge silently (CLAUDE.md
    §4.7): it raises NotFastForwardError so the UI can offer the Merge page, runs
    no merge command, and leaves HEAD and the working tree untouched. The fetch
    still happens, so the Merge page sees the remote's commits.
    """
    commit_file(setup.bob, "README.md", "bob\n", "Bob edits README")
    git(setup.bob, "push", "-q", "origin", "main")
    commit_file(setup.alice, "alice.txt", "a\n", "Alice's change")
    head_before = git(setup.alice, "rev-parse", "HEAD")

    async def scenario():
        repo = await open_repo(setup.alice)
        records: list[CommandRecord] = []
        repo.runner.connect("command-finished", lambda _r, rec: records.append(rec))
        with pytest.raises(NotFastForwardError) as info:
            await repo.pull("origin", "main")
        assert info.value.target == "origin/main"
        assert not any("merge" in r.argv[1:2] for r in records)

    run(scenario())
    assert git(setup.alice, "rev-parse", "HEAD") == head_before
    assert git(setup.alice, "status", "--porcelain") == ""
    assert git(setup.alice, "rev-parse", "origin/main") == git(setup.bob, "rev-parse", "HEAD")


def test_pull_never_autostashes_uncommitted_work(setup):
    """merge.autoStash (a harmless key, or the user's global configuration) must not
    make Pull move an uncommitted edit into a stash gitcc never shows, where a
    conflict on re-applying would leave it (CLAUDE.md §4.2 "never auto-stash";
    security audit 2026-12-21, M1): the fast-forward is refused, the edit stays in
    the file, no stash is made, HEAD does not move.
    """
    commit_file(setup.bob, "README.md", "bob\n", "Bob edits README")
    git(setup.bob, "push", "-q", "origin", "main")
    git(setup.alice, "config", "merge.autoStash", "true")
    (setup.alice / "README.md").write_text("alice's unsaved work\n")
    head_before = git(setup.alice, "rev-parse", "HEAD")

    async def scenario():
        repo = await open_repo(setup.alice)
        with pytest.raises(GitError):
            await repo.pull("origin", "main")

    run(scenario())
    assert git(setup.alice, "rev-parse", "HEAD") == head_before
    assert (setup.alice / "README.md").read_text() == "alice's unsaved work\n"
    assert git(setup.alice, "stash", "list") == ""


def test_push_new_branch_with_upstream(setup):
    """A branch that is not on the remote yet: its outgoing commits are those not
    on any branch of the remote, and `push -u` creates the remote branch and makes
    it the upstream. Afterwards nothing is outgoing any more.
    """
    git(setup.alice, "switch", "-q", "-c", "feature")
    commit_file(setup.alice, "src/a.py", "a\n", "Add a")

    async def scenario():
        repo = await open_repo(setup.alice)
        out = await repo.outgoing("feature", "origin", None)
        assert [c.summary for c in out.commits] == ["Add a"]
        assert [(f.letter, f.path) for f in out.changes.files] == [("A", "src/a.py")]

        await repo.push("feature", "origin", "feature", set_upstream=True)
        state = await repo.refresh()
        assert state.upstream == "origin/feature"
        out = await repo.outgoing("feature", "origin", "origin/feature")
        assert out.commits == () and out.changes is None

    run(scenario())
    assert git(setup.remote, "rev-parse", "feature") == git(setup.alice, "rev-parse", "HEAD")


def test_push_rejected_when_behind_is_never_forced(setup):
    """If the remote has commits the local branch lacks, git rejects the push. The
    app must never force it: the command has no force option and the refspec has
    no leading "+", so the remote keeps Bob's commit, and the error explains to
    pull first.
    """
    commit_file(setup.bob, "bob.txt", "b\n", "Bob's change")
    git(setup.bob, "push", "-q", "origin", "main")
    commit_file(setup.alice, "alice.txt", "a\n", "Alice's change")

    async def scenario():
        repo = await open_repo(setup.alice)
        records: list[CommandRecord] = []
        repo.runner.connect("command-finished", lambda _r, rec: records.append(rec))
        with pytest.raises(GitError) as info:
            await repo.push("main", "origin", "main")
        assert "Pull first" in info.value.explanation
        argv = next(r.argv for r in records if r.argv[1:2] == ["push"])
        assert argv == ["git", "push", "--no-recurse-submodules", "--no-follow-tags",
                        "--end-of-options", "origin",
                        "refs/heads/main:refs/heads/main"]

    run(scenario())
    assert git(setup.remote, "rev-parse", "main") == git(setup.bob, "rev-parse", "HEAD")


def test_push_validates_names(setup):
    """Names passed to push are checked before git runs: an invalid branch name,
    a shorthand such as "@{-1}" (git would expand it to another branch), and a
    remote that is not configured are all refused.
    """
    async def scenario():
        repo = await open_repo(setup.alice)
        with pytest.raises(GitError):
            await repo.push("bad..name", "origin", "main")
        with pytest.raises((GitError, ValueError)):
            await repo.push("@{-1}", "origin", "main")
        with pytest.raises(ValueError):
            await repo.push("main", "--upload-pack=evil", "main")
        with pytest.raises(ValueError):
            await repo.push("main", "nas", "main")

    run(scenario())


def test_outgoing_files_commit_changes_and_diff(setup):
    """The Push page's data for two outgoing commits: the commit list (newest
    first), the combined file list (a new file and a rename), the files of one
    commit only, and the diff of a single file within the outgoing changes.
    """
    commit_file(setup.alice, "src/a.py", "print('a')\n", "Add a")
    (setup.alice / "docs").mkdir()
    git(setup.alice, "mv", "README.md", "docs/README.md")
    git(setup.alice, "commit", "-q", "-m", "Move README")

    async def scenario():
        repo = await open_repo(setup.alice)
        out = await repo.outgoing("main", "origin", "origin/main")
        assert [c.summary for c in out.commits] == ["Move README", "Add a"]
        assert not out.truncated
        files = {f.path: f for f in out.changes.files}
        assert files["src/a.py"].letter == "A"
        assert files["docs/README.md"].letter == "R"
        assert files["docs/README.md"].orig_path == "README.md"

        move = await repo.commit_changes(out.commits[0].oid)
        assert [(f.letter, f.path) for f in move.files] == [("R", "docs/README.md")]

        diff = await repo.diff_changes(out.changes, ["src/a.py"])
        assert "+print('a')" in diff and "README" not in diff

    run(scenario())


def test_outgoing_tree_ignores_a_tag_named_like_the_remote_branch(setup):
    """The Push page's files tree is compared with the remote branch's id from the
    snapshot, never the short name "origin/main" (security review 2026-12-14, (a)):
    a tag "origin/main" (git prefers it to the remote branch) on the first
    outgoing commit would have shown that commit's file as H instead of added."""
    commit_file(setup.alice, "a.py", "a\n", "Add a")
    git(setup.alice, "tag", "origin/main", "HEAD")
    commit_file(setup.alice, "b.py", "b\n", "Add b")

    async def scenario():
        repo = await open_repo(setup.alice)
        return await repo.outgoing("main", "origin", "origin/main")

    out = run(scenario())
    assert [c.summary for c in out.commits] == ["Add b", "Add a"]
    assert sorted((f.letter, f.path) for f in out.changes.files) == [("A", "a.py"), ("A", "b.py")]
    assert out.changes.base == git(setup.alice, "rev-parse", "refs/remotes/origin/main").strip()


def test_merge_checks_the_branch_and_the_work_tree_again(setup):
    """A single-repository merge reads the status again right before running
    (security review 2026-12-14, (d)): a switch made in a terminal after the page
    was shown, or a file edited since the dry run, refuses it with nothing changed,
    instead of merging into another branch or over uncommitted work."""
    git(setup.alice, "switch", "-q", "-c", "topic")
    commit_file(setup.alice, "topic.txt", "t\n", "Topic work")
    git(setup.alice, "switch", "-q", "main")
    git(setup.alice, "branch", "other", "main")
    head = git(setup.alice, "rev-parse", "main").strip()

    async def scenario():
        repo = await open_repo(setup.alice)
        git(setup.alice, "switch", "-q", "other")
        with pytest.raises(ValueError, match="not main"):
            await repo.merge("topic", Strategy.FAST_FORWARD, "main")
        git(setup.alice, "switch", "-q", "main")
        (setup.alice / "README.md").write_text("edited after the dry run\n")
        with pytest.raises(ValueError, match="uncommitted changes"):
            await repo.merge("topic", Strategy.FAST_FORWARD, "main")

    run(scenario())
    assert git(setup.alice, "rev-parse", "main").strip() == head
    assert git(setup.alice, "rev-parse", "other").strip() == head
    assert (setup.alice / "README.md").read_text() == "edited after the dry run\n"


def test_merge_refuses_when_the_source_moved_since_the_window(setup):
    """The "Merge…" window shows the commits of the source as they were at its dry
    run; a fetch or commit in a terminal before the click would bring in commits
    nobody saw (security audit 2026-12-21, M2). With the ids shown (`expected`) the
    merge refuses, with nothing changed; with the same ids it runs."""
    git(setup.alice, "switch", "-q", "-c", "topic")
    commit_file(setup.alice, "topic.txt", "t\n", "Topic work")
    git(setup.alice, "switch", "-q", "main")
    head = git(setup.alice, "rev-parse", "main").strip()
    shown = git(setup.alice, "rev-parse", "topic").strip()

    async def scenario():
        repo = await open_repo(setup.alice)
        git(setup.alice, "switch", "-q", "topic")
        commit_file(setup.alice, "later.txt", "l\n", "Made after the window opened")
        git(setup.alice, "switch", "-q", "main")
        with pytest.raises(ValueError, match="changed since the dry run"):
            await repo.merge("topic", Strategy.FAST_FORWARD, "main", expected=(head, shown))
        assert git(setup.alice, "rev-parse", "main").strip() == head
        moved = git(setup.alice, "rev-parse", "topic").strip()
        assert await repo.merge("topic", Strategy.FAST_FORWARD, "main", expected=(head, moved)) is True

    run(scenario())


def test_outgoing_to_empty_remote_and_root_commit(tmp_path):
    """A new repository whose remote is still empty: every commit is outgoing and
    every file is new, compared against the empty tree (the root commit has no
    parent to compare with).
    """
    remote = tmp_path / "empty.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    work = tmp_path / "work"
    git(tmp_path, "init", "-q", "-b", "main", str(work))
    git(work, "config", "user.name", "Carol")
    git(work, "config", "user.email", "carol@example.com")
    git(work, "remote", "add", "origin", str(remote))
    commit_file(work, "a.txt", "a\n", "First")
    commit_file(work, "b.txt", "b\n", "Second")

    async def scenario():
        repo = await open_repo(work)
        out = await repo.outgoing("main", "origin", None)
        assert [c.summary for c in out.commits] == ["Second", "First"]
        assert sorted((f.letter, f.path) for f in out.changes.files) == [("A", "a.txt"), ("A", "b.txt")]

        root = await repo.commit_changes(out.commits[-1].oid)
        assert [(f.letter, f.path) for f in root.files] == [("A", "a.txt")]

        await repo.push("main", "origin", "main", set_upstream=True)
        assert (await repo.refresh()).upstream == "origin/main"

    run(scenario())


def test_compare_ref_follows_the_local_branch(setup):
    """The remote branch chosen in the branch bar belongs to the local branch it
    was chosen on. After switching branches it falls back to the new branch's
    default; otherwise Pull and Push would target the previous branch's remote
    branch. Without an upstream, <remote>/<same name> is preselected if it exists.
    """
    git(setup.alice, "switch", "-q", "-c", "feature")
    commit_file(setup.alice, "f.txt", "f\n", "Feature")
    git(setup.alice, "push", "-q", "origin", "feature")  # no -u: no upstream
    git(setup.alice, "switch", "-q", "main")

    async def scenario():
        repo = await open_repo(setup.alice)
        assert repo.state.compare_ref == "origin/main"
        repo.set_compare_ref("origin/feature")
        assert (await repo.refresh()).compare_ref == "origin/feature"  # user's choice kept

        await repo.switch("feature")
        state = await repo.refresh()
        assert state.upstream is None
        assert state.compare_ref == "origin/feature"  # same name, not the old choice

        git(setup.alice, "switch", "-q", "-c", "local-only")
        assert (await repo.refresh()).compare_ref is None

    run(scenario())


def test_one_remote_selection_for_every_page(setup, tmp_path):
    """The remote is one choice per repository (owner, 2026-12-01): picking a remote
    (remote box, Push page) or a remote branch (branch bar) changes the same
    selection, and Fetch and the push plan follow it. A remote without the branch yet
    stays selected (the push creates the branch there) and its branch is adopted once
    it exists; a removed remote and a branch switch fall back to the default."""
    nas = tmp_path / "nas.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(nas))
    git(setup.alice, "remote", "add", "nas", str(nas))

    async def scenario():
        repo = await open_repo(setup.alice)
        assert (repo.state.selected_remote, repo.state.compare_ref) == ("origin", "origin/main")

        repo.select_remote("nas")
        state = await repo.refresh()
        assert (state.selected_remote, state.compare_ref) == ("nas", None)
        plan = plan_push(state)
        assert (plan.remote, plan.remote_branch, plan.exists) == ("nas", "main", False)
        assert fetch_remote(state) == "nas"

        git(setup.alice, "push", "-q", "nas", "main")  # updates refs/remotes/nas/main
        assert (await repo.refresh()).compare_ref == "nas/main"  # adopted once it exists

        repo.set_compare_ref("origin/main")  # the branch bar: its remote is selected too
        assert (await repo.refresh()).selected_remote == "origin"

        repo.select_remote("nas")
        await repo.refresh()
        git(setup.alice, "remote", "remove", "nas")
        state = await repo.refresh()
        assert (state.selected_remote, state.compare_ref) == ("origin", "origin/main")

        git(setup.alice, "switch", "-q", "-c", "other")
        state = await repo.refresh()
        assert (state.selected_remote, state.compare_ref) == ("origin", None)

    run(scenario())


def _snapshot(repo_dir: Path) -> tuple[str, str, str]:
    """Working tree, index and refs, to prove that something changed nothing."""
    return (
        git(repo_dir, "status", "--porcelain=v2", "--untracked-files=all"),
        git(repo_dir, "reflog", "--all"),
        git(repo_dir, "for-each-ref"),
    )


def _diverge(setup) -> None:
    """Bob and Alice both edit README.md (conflict) and add a file each."""
    commit_file(setup.bob, "README.md", "bob\n", "Bob edits README")
    commit_file(setup.bob, "bob.txt", "b\n", "Bob adds a file")
    git(setup.bob, "push", "-q", "origin", "main")
    commit_file(setup.alice, "README.md", "alice\n", "Alice edits README")
    git(setup.alice, "fetch", "-q")


def test_merge_preview_changes_nothing(setup):
    """Acceptance check (CLAUDE.md §8): the merge preview never modifies the
    working tree, index or refs. It reports the incoming commits, the changed
    files, that fast-forward is impossible, and the predicted conflict.
    """
    _diverge(setup)
    (setup.alice / "untracked.txt").write_text("x\n")
    before = _snapshot(setup.alice)

    async def scenario():
        repo = await open_repo(setup.alice)
        preview = await repo.merge_preview("origin/main")
        assert [c.summary for c in preview.commits] == ["Bob adds a file", "Bob edits README"]
        assert sorted(f.path for f in preview.files) == ["README.md", "bob.txt"]
        assert not preview.fast_forward and not preview.up_to_date
        assert preview.conflicts == ("README.md",)

    run(scenario())
    assert _snapshot(setup.alice) == before


def test_merge_preview_clean_fast_forward_and_up_to_date(setup):
    """No conflicts and fast-forward possible when only the source has new
    commits; "up to date" when the source has nothing new.
    """
    commit_file(setup.bob, "bob.txt", "b\n", "Bob adds a file")
    git(setup.bob, "push", "-q", "origin", "main")
    git(setup.alice, "fetch", "-q")

    async def scenario():
        repo = await open_repo(setup.alice)
        preview = await repo.merge_preview("origin/main")
        assert preview.fast_forward and preview.conflicts == () and not preview.up_to_date

        git(setup.alice, "branch", "old", "HEAD")
        preview = await repo.merge_preview("old")
        assert preview.up_to_date and preview.commits == ()

    run(scenario())


def test_merge_commit_and_squash(setup):
    """A clean merge with the "Merge commit" strategy creates a commit with two
    parents even when fast-forward is possible; "Squash" creates no commit and
    leaves the incoming changes staged for the Commit page.
    """
    git(setup.alice, "switch", "-q", "-c", "topic")
    commit_file(setup.alice, "topic.txt", "t\n", "Topic work")
    git(setup.alice, "switch", "-q", "main")

    async def scenario():
        repo = await open_repo(setup.alice)
        git(setup.alice, "branch", "main-copy", "main")
        assert await repo.merge("topic", Strategy.MERGE_COMMIT) is True
        assert len(git(setup.alice, "rev-list", "--parents", "-n1", "HEAD").split()) == 3

        git(setup.alice, "switch", "-q", "main-copy")
        head = git(setup.alice, "rev-parse", "HEAD")
        assert await repo.merge("topic", Strategy.SQUASH) is True
        assert git(setup.alice, "rev-parse", "HEAD") == head
        assert git(setup.alice, "diff", "--cached", "--name-only").split() == ["topic.txt"]

    run(scenario())


def test_merge_conflict_then_abort(setup):
    """A real merge that hits a conflict reports it (no exception) and leaves the
    repository in the "merge in progress" state with the conflicted file listed;
    Abort merge restores the branch exactly as before. Fast-forward only on
    diverged branches fails without changing anything.
    """
    _diverge(setup)
    head = git(setup.alice, "rev-parse", "HEAD")

    async def scenario():
        repo = await open_repo(setup.alice)
        with pytest.raises(GitError):
            await repo.merge("origin/main", Strategy.FF_ONLY)
        assert git(setup.alice, "rev-parse", "HEAD") == head

        assert await repo.merge("origin/main", Strategy.MERGE_COMMIT) is False
        state = await repo.refresh()
        assert state.operation is Operation.MERGE
        assert [c.path for c in state.status.changes if c.is_conflicted] == ["README.md"]

        await repo.abort_merge()
        state = await repo.refresh()
        assert state.operation is Operation.NONE

    run(scenario())
    assert git(setup.alice, "rev-parse", "HEAD") == head
    assert git(setup.alice, "status", "--porcelain") == ""


def test_error_explanations():
    """Common failures get a plain-words explanation; in particular an unknown SSH
    host key tells the user to verify it from a terminal (the app never accepts
    it). Unrecognized errors get none, so only git's own message is shown.
    """
    def error(stderr: str) -> GitError:
        return GitError(GitResult(["git", "fetch"], 128, b"", stderr))

    host = error("Host key verification failed.\nfatal: Could not read from remote repository.")
    assert "ssh -T" in host.explanation
    assert "SSH key" in error("git@github.com: Permission denied (publickey).").explanation
    assert "credential helper" in error(
        "fatal: could not read Username for 'https://github.com': terminal prompts disabled"
    ).explanation
    assert error("fatal: something else").explanation is None


def test_explain_prefers_plain_words():
    """Every place that reports a failure uses one function: the plain-words
    explanation when there is one (owner, 2026-12-07: clear to someone who never
    used git, also per project in group mode), else git's most useful line, and
    gitcc's own refusals as they are."""
    from gitcc.git.runner import explain

    def error(stderr: str) -> GitError:
        return GitError(GitResult(["git", "fetch"], 128, b"", stderr))

    denied = error("git@host: Permission denied (publickey).\nfatal: Could not read from remote repository.")
    assert explain(denied) == denied.explanation
    assert explain(error("hint: try this\nfatal: something else\n")) == "fatal: something else"
    assert explain(ValueError("Nothing was merged: b is on other.")) == "Nothing was merged: b is on other."


def test_runner_reports_actions_and_redacts(setup):
    runner = GitRunner()
    finished: list[CommandRecord] = []
    runner.connect("command-finished", lambda _r, rec: finished.append(rec))

    async def scenario():
        await runner.run(["status"], cwd=setup.alice)
        await runner.run(["fetch", "origin"], cwd=setup.alice, category=Category.ACTION)

    run(scenario())
    assert [r.category for r in finished] == [Category.QUERY, Category.ACTION]
    assert finished[1].argv[:2] == ["git", "fetch"] and finished[1].exit_code == 0

    assert redact("https://user:token@github.com/x.git") == "https://***@github.com/x.git"
    assert redact("https://ghp_abc@github.com/x.git") == "https://***@github.com/x.git"
    assert redact("ssh://git@host/x.git") == "ssh://git@host/x.git"
    assert redact("ssh://me:secret@host/x.git") == "ssh://me:***@host/x.git"
    assert display_command(["git", "clone", "https://a:b@h/r.git"]) == "git clone https://***@h/r.git"


def test_history_roundtrip_and_truncation(tmp_path):
    history = CommandHistory(tmp_path / "gitcc" / "history.jsonl")
    record = CommandRecord(argv=["git", "push"], cwd="/x", category=Category.ACTION)
    record.output = [("stderr", f"line {i}") for i in range(500)]
    record.exit_code, record.finished = 0, record.started + 1.5
    history.append(record)

    loaded = history.load()
    assert len(loaded) == 1 and loaded[0].argv == ["git", "push"]
    assert len(loaded[0].output) == 201  # first 100 + marker + last 100
    assert loaded[0].duration == pytest.approx(1.5)

    history.clear()
    assert history.load() == []

# -- identity for this repository (CLAUDE.md §4.3) ---------------------------------------


def test_check_identity():
    """Name and email go into every commit as `Name <email>`: both are needed, no line
    breaks or angle brackets, and the email has an @."""
    from gitcc.git.init_ops import check_identity

    assert check_identity("Mario Rossi", "mario@example.com") is None
    assert check_identity("  ", "mario@example.com")
    assert check_identity("Mario", "")
    assert check_identity("Mario\nRossi", "mario@example.com")
    assert check_identity("Mario", "<mario@example.com>")
    assert check_identity("Mario", "mario.example.com")


def test_set_and_clear_identity_only_in_the_repository(setup):
    """The identity set from gitcc goes into the repository's own configuration
    (scope local), never into the global one; a value starting with "-" is a value,
    not an option. "Use global identity" removes it again, and the global one applies.
    """
    alice = setup.alice
    git(alice, "config", "--global", "user.name", "Global Name")
    git(alice, "config", "--global", "user.email", "global@example.com")

    async def scenario():
        repo = await open_repo(alice)
        await repo.set_identity("-Mario Rossi", " mario@example.com ")
        state = await repo.refresh()
        assert state.identity.name.value == "-Mario Rossi" and state.identity.name.scope == "local"
        assert state.identity.email.value == "mario@example.com"
        with pytest.raises(ValueError):
            await repo.set_identity("Mario", "no-at-sign")
        await repo.clear_identity()
        await repo.clear_identity()  # not set any more: still fine
        state = await repo.refresh()
        assert state.identity.name.value == "Global Name" and state.identity.name.scope == "global"

    run(scenario())
    assert git(alice, "config", "--global", "--get", "user.name").strip() == "Global Name"
