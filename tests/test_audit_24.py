"""Milestone 24 audit (2026-12-04): the critical, high and medium findings, each with
the test that would have caught it (the medium ones as answered by the owner). Severity on the owner's scale (context file §0):
C1 a URL shown with another host than the one git contacts; H1 a push started by a
stale shortcut; H2 group labels routing paths to the wrong project (in
test_group_repo.py); H3 group rollbacks with `reset --hard`; H4 overwrite destroying
changes made after the confirmation."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from conftest import commit_file, git
from gitcc import datadir
from gitcc.git import parsers, urls
from gitcc.git.group_repo import GroupDivergedError, GroupRepo, GroupUndoneError
from gitcc.git.history import (
    CommandHistory,
    adopt_legacy,
    legacy_history_path,
    project_history_path,
    record_to_dict,
)
from gitcc.git.models import Category, CommandRecord, FileChange
from gitcc.git.sensitive import plan_folder_staging
from gitcc.widgets import summaries
from gitcc.git.init_ops import check_remote_url
from gitcc.git.merge import Strategy
from gitcc.git.push_plan import PushPlan, pending_push_ok, plan_push, push_request_key
from gitcc.git.repo import Repo
from gitcc.git.runner import GitRunner, redact
from test_repo_set import make_project

MISLEADING = "evil.com:x@github.com:me/app.git"


def run(coro):
    return asyncio.run(coro)


async def open_repo(path: Path) -> Repo:
    repo = await Repo.open(GitRunner(), path)
    await repo.refresh()
    return repo


# -- C1: the URL shown is the URL used ----------------------------------------------------


def test_misleading_scp_url_is_recognised():
    """"a:b@c:path" makes git connect to "a", not "c": recognised (with the real
    host), refused as a transport, refused when typed, and shown with the real host
    only. Plain scp URLs, ssh:// URLs and local paths are not affected, nor an '@'
    later in the path."""
    assert urls.ambiguous_host(MISLEADING) == "evil.com"
    assert urls.ambiguous_host("me@evil.com:x@github.com:a.git") == "evil.com"
    for fine in ("git@github.com:me/app.git", "ssh://git@host/x.git", "/srv/git/x.git", "~/x.git",
                 "host:dir/name@2.git", "https://host/x.git"):
        assert urls.ambiguous_host(fine) is None, fine
    assert urls.blocked_protocol(MISLEADING) == urls.AMBIGUOUS
    assert "misleading" in urls.blocked_message(urls.AMBIGUOUS)
    assert check_remote_url(MISLEADING) is not None
    assert "github.com" not in redact(MISLEADING) and redact(MISLEADING).startswith("evil.com:")


def test_misleading_url_never_contacted(setup):
    """A remote with such a URL in .git/config (remote.*.url is not a program, so it
    passes the trust check): the Push page is blocked with the explanation, and push
    and fetch are refused before git runs."""
    git(setup.alice, "remote", "set-url", "origin", f"127.0.0.1:x@localhost:{setup.remote}")

    async def scenario():
        repo = await open_repo(setup.alice)
        plan = plan_push(repo.state)
        assert plan.blocked is not None and "misleading" in plan.blocked
        assert not any("localhost" in u for u in plan.urls)
        with pytest.raises(ValueError, match="misleading"):
            await repo.push("main", "origin", "main")
        with pytest.raises(ValueError, match="misleading"):
            await repo.fetch("origin")

    run(scenario())


# -- H1: a shortcut push never starts later by itself ---------------------------------------


def test_pending_shortcut_push_only_for_the_push_it_was_for():
    """Ctrl+Shift+P before the Push page loaded: kept only for exactly that
    repository, branch, remote and remote branch, and never for a blocked plan; a
    later load for anything else (another repository, another target) does not push."""
    plan = PushPlan(local="main", remote="origin", remote_branch="main", exists=True)
    key = push_request_key(Path("/a"), plan)
    assert pending_push_ok(key, Path("/a"), plan)
    assert not pending_push_ok(key, Path("/b"), plan)
    assert not pending_push_ok(key, Path("/a"), PushPlan(local="main", remote="nas", remote_branch="main"))
    assert push_request_key(Path("/a"), PushPlan(local="main", blocked="No remote configured.")) is None
    assert not pending_push_ok(None, Path("/a"), plan)


# -- H3: group rollbacks never use reset --hard ---------------------------------------------


def test_rollback_keeps_changes_made_meanwhile(setup):
    """Undoing a merge (`reset --merge`) or a fast-forward (`--keep`) puts the branch
    back and removes what the merge brought, but a tracked file the user edited
    meanwhile keeps the edit; --hard is refused outright."""
    git(setup.alice, "switch", "-q", "-c", "topic")
    commit_file(setup.alice, "new.txt", "n\n", "Topic")
    git(setup.alice, "switch", "-q", "main")
    before = git(setup.alice, "rev-parse", "HEAD").strip()

    async def scenario():
        repo = await open_repo(setup.alice)
        assert await repo.merge("topic", Strategy.MERGE_COMMIT)
        (setup.alice / "README.md").write_text("edited during the group action\n")
        await repo.reset_to(before, mode="merge")
        with pytest.raises(ValueError):
            await repo.reset_to(before, mode="hard")

    run(scenario())
    assert git(setup.alice, "rev-parse", "HEAD").strip() == before
    assert not (setup.alice / "new.txt").exists()
    assert (setup.alice / "README.md").read_text() == "edited during the group action\n"


def test_group_merge_refused_when_a_project_is_on_another_branch(tmp_path):
    """Audit M1, fixed with H3: a project switched elsewhere in a terminal is never
    merged into a branch the dialog did not name."""
    paths = [make_project(tmp_path, n) for n in ("app", "api")]
    for p in paths:
        git(p, "switch", "-q", "-c", "topic")
        commit_file(p, "t.txt", "t\n", "Topic")
        git(p, "switch", "-q", "main")
    git(paths[1], "switch", "-q", "-c", "elsewhere")
    heads = [git(p, "rev-parse", "HEAD").strip() for p in paths]

    async def scenario():
        repos = [await open_repo(p) for p in paths]
        group = GroupRepo("Work", "main", ("Alice", "alice@example.com"), repos)
        await group.refresh()
        with pytest.raises(ValueError, match="api is on elsewhere"):
            await group.merge("topic", Strategy.FAST_FORWARD)

    run(scenario())
    assert [git(p, "rev-parse", "HEAD").strip() for p in paths] == heads


# -- H4: overwrite never destroys what was not listed ------------------------------------------


def test_overwrite_refused_when_more_would_be_lost_than_listed(setup):
    """The confirmation listed nothing to lose; then a tracked file is edited and an
    untracked file the remote branch also has is created: the overwrite refuses and
    both stay as they are."""
    git(setup.bob, "pull", "-q", "origin", "main")
    commit_file(setup.bob, "remote.txt", "from bob\n", "Bob")
    git(setup.bob, "push", "-q", "origin", "main")
    git(setup.alice, "fetch", "-q")
    commit_file(setup.alice, "mine.txt", "m\n", "Mine")

    async def scenario():
        repo = await open_repo(setup.alice)
        plan = await repo.overwrite_plan("origin/main")
        assert plan.dirty == () and plan.replaced == ()
        (setup.alice / "README.md").write_text("edited after the dialog\n")
        (setup.alice / "remote.txt").write_text("mine, untracked\n")
        with pytest.raises(ValueError, match="more files would be lost"):
            await repo.overwrite(plan)

    run(scenario())
    assert (setup.alice / "README.md").read_text() == "edited after the dialog\n"
    assert (setup.alice / "remote.txt").read_text() == "mine, untracked\n"
    assert (setup.alice / "mine.txt").exists()


# -- medium findings (owner's answers, one menu each) ------------------------------------


def test_history_lives_in_the_data_folder(setup):
    """M3, owner's rule: gitcc writes nothing outside its data folder. A repository's
    history is under <data>/history (two repositories with the same name do not
    share it), temporary files under <data>/tmp; nothing is written in .git."""
    path = project_history_path(setup.alice / ".git")
    assert path.parent == datadir.folder() / "history"
    assert path.name.startswith("alice-")
    assert project_history_path(setup.bob / ".git") != path
    assert datadir.temp_folder() == datadir.folder() / "tmp"

    async def scenario():
        repo = await open_repo(setup.alice)
        (setup.alice / "y.txt").write_text("y\n")
        await repo.stage(["y.txt"])
        await repo.commit("Through a temp file")

    run(scenario())
    assert not (setup.alice / ".git" / "gitcc").exists()
    assert list((datadir.folder() / "tmp").iterdir()) == []


def test_old_history_copied_once_never_through_a_link(setup, tmp_path):
    """M3: an older version's .git/gitcc/history.jsonl is copied once into the data
    folder and left as it is; a .git/gitcc that is a link (a prepared repository) is
    not followed."""
    legacy = legacy_history_path(setup.alice / ".git")
    legacy.parent.mkdir()
    legacy.write_text('{"argv": ["git", "status"], "started": 1}\n')
    history = CommandHistory(project_history_path(setup.alice / ".git"))
    assert adopt_legacy(history, legacy) is True
    assert history.path.read_text() == legacy.read_text()
    assert adopt_legacy(history, legacy) is False  # once

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "history.jsonl").write_text("secret\n")
    (setup.bob / ".git" / "gitcc").symlink_to(elsewhere)
    other = CommandHistory(project_history_path(setup.bob / ".git"))
    assert adopt_legacy(other, legacy_history_path(setup.bob / ".git")) is False
    assert not other.path.exists()


def test_old_remote_files_block_the_network(setup):
    """M4: a remote defined in .git/remotes/<name> (git still reads it; the trust
    check does not see it) refuses fetch and push; an empty .git/branches folder
    (made by old versions of git init) does not."""
    (setup.alice / ".git" / "branches").mkdir(exist_ok=True)

    async def scenario():
        repo = await open_repo(setup.alice)
        await repo.fetch("origin")  # the empty folder is fine
        (setup.alice / ".git" / "remotes").mkdir(exist_ok=True)
        (setup.alice / ".git" / "remotes" / "x").write_text("URL: /tmp/x\nPull: +refs/heads/*:refs/heads/*\n")
        with pytest.raises(ValueError, match="old format"):
            await repo.fetch("origin")
        with pytest.raises(ValueError, match="old format"):
            await repo.push("main", "origin", "main")

    run(scenario())


def test_remote_names_with_slash_block_the_network(setup):
    """M5: remotes "origin" and "origin/x" would mix their remote branches (the push
    could send commits the list does not show): both are refused until renamed.
    Branch names with "/" are fine."""
    git(setup.alice, "remote", "add", "origin/x", str(setup.remote))
    git(setup.alice, "branch", "feature/login")

    async def scenario():
        repo = await open_repo(setup.alice)
        with pytest.raises(ValueError, match="origin/x contains '/'"):
            await repo.fetch("origin")
        with pytest.raises(ValueError, match="origin/x contains '/'"):
            await repo.fetch("origin/x")
        git(setup.alice, "remote", "rename", "origin/x", "nas")
        await repo.fetch("origin")

    run(scenario())


def test_nested_repository_never_staged_with_its_folder(setup):
    """M6: ticking a folder never takes a nested repository (git would record it as a
    submodule), and a submodule reference staged in a terminal is listed in
    staged_hidden ("Will be committed"), which the status does not show."""
    changes = [FileChange("vendor/a.txt", "?", "?", "untracked"), FileChange("vendor/lib/", "?", "?", "untracked")]
    assert plan_folder_staging(changes, ["vendor/"], None).everything == ("vendor/a.txt",)

    nested = setup.alice / "lib"
    git(setup.alice, "init", "-q", "-b", "main", str(nested))
    git(nested, "config", "user.name", "N")
    git(nested, "config", "user.email", "n@example.com")
    commit_file(nested, "n.txt", "n\n", "Nested")
    git(setup.alice, "add", "lib")  # what a terminal (or the old folder checkbox) did

    async def scenario():
        repo = await open_repo(setup.alice)
        return repo.state

    state = run(scenario())
    assert "lib" not in {c.path for c in state.status.changes}
    assert [c.path for c in state.staged_hidden] == ["lib"]


def test_group_remote_deletion_tried_everywhere_first(tmp_path):
    """M8: before any remote branch of the group is deleted, every one is tried with
    push --dry-run and the same lease; one that would be refused (someone pushed)
    means nothing is deleted anywhere."""
    paths = [make_project(tmp_path, n) for n in ("app", "api")]
    for p in paths:
        git(p, "switch", "-q", "-c", "feat")
        git(p, "push", "-q", "-u", "origin", "feat")
        git(p, "switch", "-q", "main")
    other = tmp_path / "api-colleague"
    git(tmp_path, "clone", "-q", "-b", "feat", str(tmp_path / "api.git"), str(other))
    git(other, "config", "user.name", "Bob")
    git(other, "config", "user.email", "bob@example.com")
    commit_file(other, "b.txt", "b\n", "Bob on feat")
    git(other, "push", "-q", "origin", "feat")

    async def scenario():
        repos = [await open_repo(p) for p in paths]
        group = GroupRepo("Work", "main", ("Alice", "alice@example.com"), repos)
        await group.refresh()
        plans, _missing = await group.delete_plans("feat")
        with pytest.raises(ValueError, match="Nothing was deleted: api"):
            await group.delete_branch(plans, with_remote=True)

    run(scenario())
    for p in paths:
        remote = tmp_path / f"{p.name}.git"
        assert "feat" in git(remote, "for-each-ref", "--format=%(refname:short)", "refs/heads").split()
        assert "feat" in git(p, "branch", "--format=%(refname:short)").split()


def test_messages_say_what_really_happened():
    """M9, M10: an overwrite rolled back says which projects lost their listed
    changes; a refusal naming several projects goes to a dialog with one row each
    (a toast would cut it); the group pull names projects without the remote branch
    instead of "up to date in every project"."""
    error = GroupUndoneError("overwrite", "api", "refused", ["app"], [], ["app"])
    assert "lost in app" in str(error) and not str(error).startswith("Nothing was changed")
    heading, body, items = summaries.refusal_dialog("Nothing was pulled: app: on dev, not on main; web: a merge")
    assert heading == "Nothing was pulled" and items == ["app: on dev, not on main", "web: a merge"]
    assert summaries.refusal_dialog("Fetched origin") is None
    assert summaries.refusal_dialog("x" * 200)[1] == "x" * 200
    assert summaries.group_pull_done("origin/main", [("app", 0, "up to date"), ("web", 0, "missing")]) == (
        "Nothing new from origin/main (no origin/main in web)")
    assert summaries.group_pull_done("origin/main", [("app", 2, "fast-forward")]) == "Pulled origin/main: app 2 commits"
    assert summaries.group_pull_done("origin/main", [("app", 0, "up to date")]) == (
        "Already up to date with origin/main in every project")


# -- low findings (one batch, owner 2026-12-04) ------------------------------------------


def test_commit_subjects_never_stored_in_history():
    """§4.9 "never store commit messages": git commit / merge / cherry-pick print the
    subject on their standard output; the stored history keeps only their errors.
    Other commands keep their output."""
    def record(argv):
        return CommandRecord(argv=argv, cwd="/r", category=Category.ACTION, started=1.0, finished=2.0,
                             exit_code=0, output=[("stdout", "[main 1a2b3c4] Secret plan"), ("stderr", "hint")])

    for argv in (["git", "commit", "-F", "/d/tmp/x"], ["git", "-c", "a=b", "merge", "x"], ["git", "cherry-pick", "y"]):
        stored = record_to_dict(record(argv))
        assert "Secret plan" not in str(stored) and ["stderr", "hint"] in stored["output"], argv
    assert ["stdout", "[main 1a2b3c4] Secret plan"] in record_to_dict(record(["git", "status"]))["output"]


def test_check_ignore_rules_parsed_exactly():
    """A "!pattern" re-includes a path (not ignored); a quoted rule file is
    unquoted; a pattern containing ":<digits>:" does not move the split."""
    out = (b'.gitignore:2:!keep.log\tkeep.log\n'
           b'"we\\"ird/.gitignore":3:*.tmp\tx.tmp\n'
           b'.gitignore:4:a:12:b\ta:12:b\n')
    rules = parsers.parse_check_ignore(out, ["keep.log", "x.tmp", "a:12:b"])
    assert "keep.log" not in rules
    assert rules["x.tmp"] == ('we"ird/.gitignore', "3", "*.tmp")
    assert rules["a:12:b"] == (".gitignore", "4", "a:12:b")


def test_ignore_rules_for_odd_names_and_negations(setup):
    """A file named ":memo.log" is checked as that name (not as pathspec magic), and
    a file re-included by "!" is not reported as ignored."""
    commit_file(setup.alice, ".gitignore", "*.log\n!keep.log\n", "Ignore logs")
    (setup.alice / ":memo.log").write_text("m\n")
    (setup.alice / "keep.log").write_text("k\n")

    async def scenario():
        repo = await open_repo(setup.alice)
        return await repo.check_ignore(":memo.log"), await repo.check_ignore("keep.log")

    memo, keep = run(scenario())
    assert memo == ".gitignore:1:*.log"
    assert keep is None


def test_fast_forward_refused_after_a_switch(setup):
    """A group pull checked main at one commit; the project was switched in the
    meantime: the fast-forward is refused instead of moving another branch."""
    git(setup.bob, "pull", "-q", "origin", "main")
    commit_file(setup.bob, "b.txt", "b\n", "Bob")
    git(setup.bob, "push", "-q", "origin", "main")
    git(setup.alice, "fetch", "-q")
    base = git(setup.alice, "rev-parse", "HEAD").strip()
    target = git(setup.alice, "rev-parse", "origin/main").strip()
    git(setup.alice, "switch", "-q", "-c", "other")

    async def scenario():
        repo = await open_repo(setup.alice)
        with pytest.raises(ValueError, match="changed since it was checked"):
            await repo.fast_forward(target, "main", base)

    run(scenario())
    assert git(setup.alice, "rev-parse", "other").strip() == base


def test_delete_refused_when_checked_out_in_another_worktree(setup, tmp_path):
    """A branch open in another worktree is refused before anything is deleted (git
    would refuse the local deletion only after the remote branch was gone)."""
    git(setup.alice, "branch", "feat")
    git(setup.alice, "worktree", "add", "-q", str(tmp_path / "wt"), "feat")

    async def scenario():
        repo = await open_repo(setup.alice)
        plan = await repo.delete_plan("feat")
        with pytest.raises(ValueError, match="another worktree"):
            await repo.delete_branch(plan)

    run(scenario())
    assert "feat" in git(setup.alice, "branch", "--format=%(refname:short)").split()


def test_group_diverged_message_names_the_branches():
    """The group pull's refusal reads as projects where two branches diverged, not
    as a list of peers."""
    text = str(GroupDivergedError("origin/develop", ["app", "api"], "develop"))
    assert text.startswith("Cannot fast-forward in app, api: develop and origin/develop have diverged")
