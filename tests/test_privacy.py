"""Privacy tests (milestone 15, privacy audit of 2026-11-24; CLAUDE.md §3, §4.4, §4.5).

What the Push page shows must be what a push sends (files added and deleted again,
whole history to a new remote, merge commits, replace refs, grafts, a list made for
another target); programs named by a repository's own configuration stay off until
trusted; folders are staged as an explicit, fresh list; Init commands ignore the
configuration of a repository the folder happens to be in; credentials are redacted
in scp-style URLs; local files written by gitcc are private.
"""

from __future__ import annotations

import asyncio
import os
import stat
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from conftest import commit_file, git, method_body, window_source
from gitcc import config, datadir
from gitcc.diagnostics import report_unexpected
from gitcc.git import init_ops, urls
from gitcc.git.history import CommandHistory, global_history_path
from gitcc.git.models import Category, CommandRecord, Outgoing
from gitcc.git.parsers import parse_config_list
from gitcc.git.push_plan import outgoing_matches, plan_push
from gitcc.git.repo import Repo
from gitcc.git.runner import GitRunner, clean_environment, redact
from gitcc.git.sensitive import plan_folder_staging, sensitive_paths
from gitcc.git.trust import (
    NO_HOOKS,
    UNKNOWN,
    ProgramSetting,
    RepoPrograms,
    action_block_message,
    config_env,
    hooks_folder,
    hooks_off_env,
    lfs_settings,
    list_hooks,
    network_block_message,
    neutralizing_config,
    neutralizing_env,
    program_settings,
    repo_programs,
    unknown_settings,
    worktree_programs,
    worktree_sources,
)
from gitcc.settings import Settings
from test_push_plan import state


def run(coro):
    return asyncio.run(coro)


async def open_repo(path: Path) -> Repo:
    repo = await Repo.open(GitRunner(), path)
    await repo.refresh()
    return repo


def spy_script(tmp_path: Path, name: str, body: str) -> tuple[Path, Path]:
    """An executable shell script that notes each run in a marker file, then runs
    `body`. Returns (script, marker)."""
    marker = tmp_path / f"{name}-ran"
    script = tmp_path / f"{name}.sh"
    script.write_text(f'#!/bin/sh\necho ran >> "{marker}"\n{body}\n')
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script, marker


def patterns() -> list[str]:
    return config.current()["safety.sensitive_patterns"]


# -- the Push page shows every file the push sends ------------------------------------


def test_push_page_lists_files_added_and_deleted_again(setup):
    """A .env committed and deleted again in the next commit does not appear in the
    overall change, but the push sends it inside the first commit. The Push page
    lists it (kind "history", letter H), shows its patch, and the sensitive files
    check before pushing finds it.
    """
    alice = setup.alice
    commit_file(alice, ".env", "TOKEN=s3cr3t\n", "Add config")
    git(alice, "rm", "-q", "--", ".env")
    git(alice, "commit", "-q", "-m", "Remove config")
    commit_file(alice, "src/a.py", "print(1)\n", "Add code")

    async def scenario():
        repo = await open_repo(alice)
        out = await repo.outgoing("main", "origin", "origin/main")
        assert {f.path for f in out.changes.files if f.kind != "history"} == {"src/a.py"}
        assert out.history_only == (".env",)
        assert next(f for f in out.changes.files if f.path == ".env").letter == "H"
        assert set(out.sent_paths) == {".env", "src/a.py"}
        assert sensitive_paths(out.sent_paths, patterns()) == [".env"]
        assert "+TOKEN=s3cr3t" in await repo.history_diff(out.revs, [".env"])

    run(scenario())


def test_new_remote_receives_deleted_files_from_history(setup, tmp_path):
    """Pushing to a new remote (e.g. a NAS added later) sends the whole history,
    with a key committed and deleted long ago: the Push page lists it, and the
    real push indeed delivers it (which is why the page must show it).
    """
    alice = setup.alice
    commit_file(alice, "id_rsa", "KEY\n", "Oops")
    git(alice, "rm", "-q", "--", "id_rsa")
    git(alice, "commit", "-q", "-m", "Remove key")
    git(alice, "push", "-q", "origin", "main")
    nas = tmp_path / "nas.git"
    git(tmp_path, "init", "-q", "--bare", str(nas))
    git(alice, "remote", "add", "nas", "--", str(nas))

    async def scenario():
        repo = await open_repo(alice)
        out = await repo.outgoing("main", "nas", None)
        assert "id_rsa" in out.history_only
        assert sensitive_paths(out.sent_paths, patterns()) == ["id_rsa"]
        await repo.push("main", "nas", "main", True, expected_tip=out.tip)

    run(scenario())
    assert "id_rsa" in git(nas, "log", "--all", "--name-only", "--format=").split()


def test_sent_paths_survive_unusual_names(setup):
    """The list of paths inside the commits is read NUL-separated: names with
    spaces, a newline, a leading "-" or non-ASCII characters come out exactly.
    """
    alice = setup.alice
    names = ["with space.txt", "-dash.txt", "new\nline.txt", "ünï.txt", "dir/x.txt"]
    for name in names:
        commit_file(alice, name, "x\n", "Add a file")

    async def scenario():
        repo = await open_repo(alice)
        out = await repo.outgoing("main", "origin", "origin/main")
        assert set(out.sent_paths) == set(names)

    run(scenario())


def test_content_added_by_a_merge_commit_is_listed(setup):
    """A file added by a merge commit itself (not by either branch) and deleted
    afterwards is sent with the merge commit: it is listed too.
    """
    alice = setup.alice
    git(alice, "switch", "-q", "-c", "side")
    commit_file(alice, "side.txt", "s\n", "Side")
    git(alice, "switch", "-q", "main")
    commit_file(alice, "main.txt", "m\n", "Main")
    git(alice, "merge", "-q", "--no-ff", "--no-commit", "side")
    (alice / "secret.key").write_text("k\n")
    git(alice, "add", "--", "secret.key")
    git(alice, "commit", "-q", "-m", "Merge side")
    git(alice, "rm", "-q", "--", "secret.key")
    git(alice, "commit", "-q", "-m", "Remove key")

    async def scenario():
        repo = await open_repo(alice)
        out = await repo.outgoing("main", "origin", "origin/main")
        assert {"side.txt", "main.txt", "secret.key"} <= set(out.sent_paths)
        assert out.history_only == ("secret.key",)

    run(scenario())


def test_replace_refs_do_not_hide_commits(setup):
    """A replace ref (refs/replace/*) can make `git log` show a different history
    than the one a push sends. gitcc ignores replace refs, so the Push page lists
    the real commits.
    """
    alice = setup.alice
    commit_file(alice, "secret.env", "x\n", "Hidden")
    commit_file(alice, "b.txt", "b\n", "Visible")
    tip = git(alice, "rev-parse", "HEAD").strip()
    base = git(alice, "rev-parse", "origin/main").strip()
    fake = git(alice, "commit-tree", f"{tip}^{{tree}}", "-p", base, "-m", "Visible").strip()
    git(alice, "replace", tip, fake)
    # The setup really hides the commit for a plain git log.
    assert git(alice, "log", "--format=%s", "origin/main..main").split("\n")[:1] == ["Visible"]
    assert "Hidden" not in git(alice, "log", "--format=%s", "origin/main..main")

    async def scenario():
        repo = await open_repo(alice)
        out = await repo.outgoing("main", "origin", "origin/main")
        assert [c.summary for c in out.commits] == ["Visible", "Hidden"]
        assert "secret.env" in out.sent_paths

    run(scenario())


def test_grafts_file_refuses_the_list(setup):
    """A grafts file (deprecated) rewrites parents for log and diff: the Push page
    refuses to list the commits instead of showing a list that may be wrong.
    """
    alice = setup.alice
    commit_file(alice, "a.txt", "a\n", "Change")

    async def scenario():
        repo = await open_repo(alice)
        tip = git(alice, "rev-parse", "HEAD").strip()
        (alice / ".git" / "info").mkdir(exist_ok=True)
        (alice / ".git" / "info" / "grafts").write_text(f"{tip}\n")
        with pytest.raises(ValueError, match="grafts"):
            await repo.outgoing("main", "origin", "origin/main")

    run(scenario())


def test_list_for_another_target_cannot_be_pushed():
    """While the Push page loads the list for a newly chosen target, the old list
    (made for another remote branch, remote or local branch) must not enable Push.
    """
    plan = plan_push(state())
    out = Outgoing("feature", "origin/feature", (), None, remote="origin")
    assert outgoing_matches(plan, out)
    assert not outgoing_matches(plan, replace(out, target="origin/main"))
    assert not outgoing_matches(plan, replace(out, remote="nas"))
    assert not outgoing_matches(plan, replace(out, local="main"))
    assert not outgoing_matches(plan, None)
    new_branch = plan_push(state(upstream=None, compare_ref=None, remote_branches=()))
    assert not new_branch.exists
    assert outgoing_matches(new_branch, Outgoing("feature", None, (), None, remote="origin"))
    assert not outgoing_matches(new_branch, out)


# -- programs from the repository's own configuration ---------------------------------


def test_config_list_parser_reads_real_git_output(setup):
    """`git config --list --show-scope -z` is parsed as (scope, key, value), also
    for values with spaces and for keys written without a value.
    """
    git(setup.alice, "config", "core.sshCommand", "ssh -i my key")
    with (setup.alice / ".git" / "config").open("a") as fh:
        fh.write('[filter "x"]\n\tclean\n')
    out = subprocess.run(["git", "config", "--list", "--show-scope", "-z"], cwd=setup.alice,
                         capture_output=True, check=True).stdout
    entries = parse_config_list(out)
    assert ("local", "user.name", "Alice") in entries
    assert ("local", "core.sshcommand", "ssh -i my key") in entries
    assert ("local", "filter.x.clean", None) in entries
    assert ("global", "init.defaultbranch", "main") in entries


def test_program_settings_and_neutral_values(tmp_path):
    """Only the repository's own scopes count; each program setting gets a value
    that turns it off; core.gitProxy (first value wins) is turned off through the
    environment; the fingerprint changes when a value changes.
    """
    entries = [
        ("global", "filter.lfs.clean", "git-lfs clean -- %f"),
        ("local", "filter.Spy.clean", "/x"),
        ("local", "filter.Spy.process", None),
        ("local", "core.sshcommand", "ssh -i key"),
        ("local", "gpg.ssh.program", "/y"),
        ("local", "gpg.program", "/g"),
        ("local", "credential.https://h.example.helper", "/z"),
        ("local", "http.sslverify", "false"),
        ("local", "core.gitproxy", "/p"),
        ("worktree", "merge.m.driver", "/d %A"),
        ("local", "remote.origin.uploadpack", "/u"),
        ("local", "user.name", "A"),
        ("local", "filter.noname", "x"),
    ]
    settings = program_settings(entries)
    assert [s.key for s in settings] == [
        "filter.Spy.clean", "filter.Spy.process", "core.sshcommand", "gpg.ssh.program", "gpg.program",
        "credential.https://h.example.helper", "http.sslverify", "core.gitproxy", "merge.m.driver",
        "remote.origin.uploadpack"]
    programs = repo_programs(settings, {"pre-push": "abc"})
    pairs = neutralizing_config(programs)
    for expected in (("filter.Spy.clean", ""), ("filter.Spy.process", ""), ("filter.Spy.required", "false"),
                     ("core.sshcommand", "ssh"), ("gpg.ssh.program", "ssh-keygen"), ("gpg.program", "gpg"),
                     ("credential.https://h.example.helper", ""), ("http.sslverify", "true"),
                     ("merge.m.driver", "false"), ("remote.origin.uploadpack", "git-upload-pack"),
                     ("core.hooksPath", NO_HOOKS)):
        assert expected in pairs
    assert pairs.count(("filter.Spy.required", "false")) == 1
    assert not any(key.startswith("core.gitproxy") for key, _ in pairs)
    env = neutralizing_env(programs)
    assert env["GIT_PROXY_COMMAND"] == ""
    assert env["GIT_CONFIG_COUNT"] == str(len(pairs))
    assert (env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_VALUE_0"]) == pairs[0]
    edited = [(s, k, "ssh -i other" if k == "core.sshcommand" else v) for s, k, v in entries]
    changed = repo_programs(program_settings(edited), {"pre-push": "abc"})
    assert changed.fingerprint != programs.fingerprint
    assert repo_programs(settings, {"pre-push": "abc"}).fingerprint == programs.fingerprint
    # Hooks are a separate choice: they change the hooks fingerprint, not the trust.
    edited_hook = repo_programs(settings, {"pre-push": "edited"})
    assert edited_hook.fingerprint == programs.fingerprint
    assert edited_hook.hooks_fingerprint != programs.hooks_fingerprint
    assert repo_programs((), {}).empty and repo_programs((), {}).fingerprint == ""
    assert repo_programs((), {"pre-commit": "x"}).empty  # hooks alone: nothing to trust
    assert repo_programs((), {}).hooks_fingerprint  # never empty (global hooks)


def test_protocol_helper_and_lfs_settings(monkeypatch):
    """protocol.<name>.allow from the repository would win over gitcc's
    `-c protocol.allow=never` (git reads the per-protocol key first): it gets
    "never", except for the protocols gitcc allows (its own `-c` for the same key
    wins). A remote helper (remote.<name>.vcs) blocks the network until trusted.
    Git LFS server addresses belong to the hooks choice (the LFS pre-push hook
    uploads there), not to the programs; LFS transfer agents are programs.
    """
    entries = [
        ("local", "protocol.ext.allow", "always"),
        ("local", "protocol.git.allow", "always"),
        ("local", "protocol.https.allow", "never"),
        ("local", "protocol.file.allow", "always"),
        ("local", "protocol.allow", "always"),
        ("global", "protocol.fd.allow", "always"),
        ("local", "remote.o.vcs", "ext"),
        ("local", "lfs.url", "https://lfs.example/x"),
        ("local", "remote.o.lfspushurl", "https://lfs.example/y"),
        ("local", "lfs.https://h.example.access", "basic"),
        ("local", "lfs.customtransfer.spy.path", "/x"),
    ]
    settings = program_settings(entries)
    assert [s.key for s in settings] == [
        "protocol.ext.allow", "protocol.git.allow", "remote.o.vcs", "lfs.customtransfer.spy.path"]
    lfs = lfs_settings(entries)
    assert [s.key for s in lfs] == ["lfs.url", "remote.o.lfspushurl"]
    assert unknown_settings(entries) == ()
    programs = repo_programs(settings, {}, lfs=lfs)
    pairs = neutralizing_config(programs)
    assert ("protocol.ext.allow", "never") in pairs and ("protocol.git.allow", "never") in pairs
    assert ("lfs.customtransfer.spy.path", "") in pairs
    assert not any(key.startswith(("remote.o.", "lfs.url")) for key, _ in pairs)
    assert programs.network_blockers == ("remote.o.vcs",)
    assert programs.hooks_fingerprint != repo_programs(settings, {}).hooks_fingerprint
    # With git:// enabled, gitcc's own `-c protocol.git.allow=always` wins.
    monkeypatch.setattr(urls, "extra_protocols", lambda: ("git",))
    assert "protocol.git.allow" not in [s.key for s in program_settings(entries)]


def test_credentials_in_configuration_keys_and_values_are_hidden():
    """A configuration key may name a URL with a token in it, a value may be a URL
    with a password (CLAUDE.md §3: credentials in URLs are redacted everywhere they
    are shown; security audit 2026-12-21): the review dialog's lines, the banner's
    summary and the refusal messages never show them. What is trusted (the
    fingerprint) is computed from the real values, not from what is shown."""
    entries = [("local", "credential.https://u:tok123@host.example.helper", "store"),
               ("local", "remote.origin.proxy", "http://me:pw456@proxy.example:8080"),
               ("local", "mytool.https://v:tok789@h.example.x", "y")]
    settings = program_settings(entries)
    unknown = unknown_settings(entries)
    assert unknown and settings
    programs = repo_programs(settings, {}, unknown=unknown)
    shown = "\n".join([*programs.describe(), programs.summary(), network_block_message(programs),
                       action_block_message(programs, "commit")])
    for secret in ("tok123", "pw456", "tok789"):
        assert secret not in shown
    assert "host.example" in shown and "proxy.example" in shown  # the hosts stay visible
    plain = repo_programs([s for s in settings if "proxy" not in s.key], {}, unknown=unknown)
    assert plain.fingerprint != programs.fingerprint


def test_unknown_settings_are_reported_and_block_the_network(setup):
    """Settings in sections gitcc does not know (config hooks of a newer Git, other
    tools) may run programs that gitcc cannot turn off: they are listed, are part of
    what is trusted, and block fetch, pull and push until then. The user's global
    configuration is not checked.
    """
    entries = [("local", "hook.spy.command", "/x"), ("local", "user.name", "A"),
               ("global", "mytool.x", "y"), ("worktree", "gitflow.branch.master", "main")]
    unknown = unknown_settings(entries)
    assert [s.key for s in unknown] == ["hook.spy.command", "gitflow.branch.master"]
    programs = repo_programs((), {}, unknown=unknown)
    assert not programs.empty and programs.fingerprint
    assert programs.network_blockers == ("hook.spy.command", "gitflow.branch.master")
    assert "unknown to gitcc" in programs.describe()[0]
    assert "hook.spy.command" in network_block_message(programs)
    git(setup.alice, "config", "hook.spy.command", "/x")

    async def scenario():
        repo = await open_repo(setup.alice)
        assert [s.key for s in repo.programs.unknown] == ["hook.spy.command"]
        with pytest.raises(ValueError, match="hook.spy.command"):
            await repo.fetch("origin")
        repo.trusted_fingerprint = repo.programs.fingerprint
        assert (await repo.refresh()).programs_trusted
        await repo.fetch("origin")

    run(scenario())


def test_settings_running_a_work_tree_file_are_marked(tmp_path):
    """Trusting `filter.x.clean = ./tools/x.sh` does not cover the script, which a
    pull can change without gitcc asking again: such settings are marked in the
    programs dialog (owner, 2026-12-14). Marked: the program as a relative or
    absolute path in the work tree, an argument naming an existing file there, a
    CA file in the work tree. Not marked: programs found in PATH, files outside
    the work tree or inside the git directory, words that are not files."""
    root, git_dir = tmp_path / "w", tmp_path / "w" / ".git"
    (root / "tools").mkdir(parents=True)
    (git_dir / "hooks").mkdir(parents=True)
    (root / "tools" / "clean.py").write_text("x")
    (root / "ca.pem").write_text("x")
    settings = [
        ProgramSetting("filter.a.clean", "./tools/x.sh %f"),
        ProgramSetting("filter.b.clean", "python3 tools/clean.py --path=%f"),
        ProgramSetting("diff.c.textconv", f"'{root}/bin/conv'"),
        ProgramSetting("http.sslcainfo", "ca.pem"),
        ProgramSetting("filter.d.clean", "git-lfs clean -- %f"),
        ProgramSetting("filter.e.clean", "sed -e s/a/b/"),
        ProgramSetting("core.sshcommand", "ssh -i /etc/ssh/key"),
        ProgramSetting("merge.f.driver", f"{git_dir}/hooks/merge %O %A %B"),
        ProgramSetting("diff.g.textconv", "../outside/conv"),
        ProgramSetting("filter.h.clean", "'unbalanced"),
    ]
    marked = worktree_programs(settings, root, git_dir)
    assert marked == ("filter.a.clean", "filter.b.clean", "diff.c.textconv", "http.sslcainfo")
    programs = repo_programs(tuple(settings), {}, worktree_programs=marked)
    lines = programs.describe()
    assert "runs a file of the work tree" in lines[0]
    assert "runs a file of the work tree" not in lines[4]
    assert programs.fingerprint == repo_programs(tuple(settings), {}).fingerprint  # a marker only


def test_unknown_settings_block_local_actions_until_trusted(setup):
    """A setting gitcc does not know cannot be turned off (a newer Git runs
    `hook.<name>.command` despite core.hooksPath): while untrusted, local actions
    (staging, commit, switch, a new branch) are refused with nothing changed, not
    only the network (security review 2026-12-14, (e)). Writing the identity (git
    config) stays possible; the refresh still reads the repository; trusting the
    settings lets the actions run. An unreadable configuration refuses them too
    (fail closed)."""
    git(setup.alice, "config", "hook.spy.command", "/x")
    (setup.alice / "new.txt").write_text("n\n")
    head = git(setup.alice, "rev-parse", "HEAD").strip()

    async def scenario():
        repo = await open_repo(setup.alice)
        assert not repo.programs_trusted
        with pytest.raises(ValueError, match="hook.spy.command"):
            await repo.stage(["new.txt"])
        with pytest.raises(ValueError, match="Nothing was changed"):
            await repo.create_branch("other", "main", switch=False)
        await repo.set_identity("Alice", "alice@example.com")
        staged_before = git(setup.alice, "diff", "--cached", "--name-only")
        repo.trusted_fingerprint = repo.programs.fingerprint
        assert (await repo.refresh()).programs_trusted
        await repo.stage(["new.txt"])
        return staged_before

    staged_before = run(scenario())
    assert staged_before.strip() == ""
    assert "new.txt" in git(setup.alice, "diff", "--cached", "--name-only")
    assert "other" not in git(setup.alice, "branch", "--format=%(refname:short)").split()
    assert git(setup.alice, "rev-parse", "HEAD").strip() == head
    assert action_block_message(UNKNOWN, "commit")
    assert action_block_message(UNKNOWN, "config") is None
    assert action_block_message(RepoPrograms(), "commit") is None


def test_hooks_folder_and_listing(tmp_path):
    """Hooks: .git/hooks, or core.hooksPath when the repository itself sets it;
    a hooksPath from the user's global configuration is the user's own (not
    checked). Only executable files count, never the *.sample files.
    """
    default = tmp_path / "hooks"
    assert hooks_folder([], tmp_path, default) == default
    assert hooks_folder([("local", "core.hookspath", "my-hooks")], tmp_path, default) == tmp_path / "my-hooks"
    assert hooks_folder([("global", "core.hookspath", "/h")], tmp_path, default) is None
    default.mkdir()
    for name, executable in (("pre-commit", True), ("pre-push.sample", True), ("post-merge", False)):
        (default / name).write_text("#!/bin/sh\n")
        if executable:
            (default / name).chmod(0o755)
    assert list(list_hooks(default)) == ["pre-commit"]
    assert list_hooks(None) == {} and list_hooks(tmp_path / "missing") == {}


def test_repository_programs_stay_off_until_trusted(setup, tmp_path):
    """A clean filter (required) and a pre-commit hook in the repository's own
    configuration would run on staging and committing (and the filter on status
    and diff). gitcc keeps them off, staging and committing still work; once the
    user trusts exactly these settings the filter runs, the hook still does not:
    hooks run only once turned on for exactly these hooks, and a changed hook turns
    them off again (with a notice). A new setting makes the repository untrusted.
    """
    alice = setup.alice
    clean, filter_ran = spy_script(tmp_path, "clean", "cat")
    hook, hook_ran = spy_script(tmp_path, "hook", "exit 0")
    git(alice, "config", "filter.spy.clean", str(clean))
    git(alice, "config", "filter.spy.required", "true")
    commit_file(alice, ".gitattributes", "*.txt filter=spy\n", "Attributes")
    commit_file(alice, "notes.txt", "a\n", "Notes")
    hooks = alice / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    (hooks / "pre-commit").write_text(hook.read_text())
    (hooks / "pre-commit").chmod(0o755)
    # The setup really runs the filter for git itself.
    git(alice, "hash-object", "--path=notes.txt", "notes.txt")
    assert filter_ran.exists()
    filter_ran.unlink()
    (alice / "notes.txt").write_text("b\n")
    when = (alice / "notes.txt").stat().st_mtime + 10
    os.utime(alice / "notes.txt", (when, when))  # stat-dirty: status must compare content

    async def scenario():
        repo = await open_repo(alice)
        assert not repo.programs_trusted and not repo.state.programs_trusted
        assert repo.programs.hooks == ("pre-commit",)
        assert any(line.startswith("filter.spy.clean = ") for line in repo.programs.describe())
        await repo.diff(["notes.txt"], [])
        await repo.stage(["notes.txt"])
        await repo.commit("Untrusted commit")
        assert not filter_ran.exists() and not hook_ran.exists()
        assert git(alice, "log", "-1", "--format=%s").strip() == "Untrusted commit"

        repo.trusted_fingerprint = repo.programs.fingerprint
        assert (await repo.refresh()).programs_trusted
        (alice / "notes.txt").write_text("c\n")
        await repo.stage(["notes.txt"])
        await repo.commit("Trusted commit")
        assert filter_ran.exists() and not hook_ran.exists()

        repo.enabled_hooks = repo.programs.hooks_fingerprint
        assert repo.hooks_enabled
        (alice / "notes.txt").write_text("d\n")
        await repo.stage(["notes.txt"])
        await repo.commit("Commit with hooks")
        assert hook_ran.exists()

        hook_ran.unlink()
        notices = []
        repo.connect("notice", lambda _r, text: notices.append(text))
        (hooks / "pre-commit").write_text(hook.read_text() + "# changed\n")
        await repo.refresh()
        assert not repo.hooks_enabled and any("turned them off" in n for n in notices)
        (alice / "notes.txt").write_text("e\n")
        await repo.stage(["notes.txt"])
        await repo.commit("Changed hook")
        assert not hook_ran.exists()

        git(alice, "config", "core.sshCommand", "ssh -v")
        assert not (await repo.refresh()).programs_trusted

    run(scenario())


def test_merge_driver_off_in_merge_preview(setup, tmp_path):
    """A merge driver from the repository's own configuration would run in the
    merge preview (merge-tree), which starts by itself on the Branches page. It is
    off: the preview reports the conflict without running it.
    """
    alice = setup.alice
    driver, ran = spy_script(tmp_path, "driver", "exit 1")
    git(alice, "config", "merge.spy.driver", f"{driver} %O %A %B")
    commit_file(alice, ".gitattributes", "*.txt merge=spy\n", "Attributes")
    commit_file(alice, "c.txt", "base\n", "Base")
    git(alice, "switch", "-q", "-c", "side")
    commit_file(alice, "c.txt", "side\n", "Side")
    git(alice, "switch", "-q", "main")
    commit_file(alice, "c.txt", "main\n", "Main")
    subprocess.run(["git", "merge-tree", "--write-tree", "main", "side"], cwd=alice,
                   capture_output=True, check=False)
    if not ran.exists():
        pytest.skip("this git does not run merge drivers in merge-tree")
    ran.unlink()

    async def scenario():
        repo = await open_repo(alice)
        preview = await repo.merge_preview("side")
        assert "c.txt" in preview.conflicts

    run(scenario())
    assert not ran.exists()


def test_filter_with_equals_in_its_name_stays_off(setup, tmp_path):
    """A driver name may contain '=' ([filter "a=b"], `filter=a=b` in .gitattributes).
    git splits `-c` at the first '=', so `-c filter.a=b.clean=` would set
    `filter.a` and leave the real filter on: the neutral values go through
    GIT_CONFIG_KEY_<n> / GIT_CONFIG_VALUE_<n>, where key and value stay apart.
    """
    alice = setup.alice
    clean, ran = spy_script(tmp_path, "clean", "cat")
    git(alice, "config", "filter.a=b.clean", str(clean))
    commit_file(alice, ".gitattributes", "*.txt filter=a=b\n", "Attributes")
    (alice / "notes.txt").write_text("a\n")
    # The setup really runs the filter for git itself.
    git(alice, "hash-object", "--path=notes.txt", "notes.txt")
    if not ran.exists():
        pytest.skip("this git does not run a filter whose name contains '='")
    ran.unlink()

    async def scenario():
        repo = await open_repo(alice)
        assert any(s.key == "filter.a=b.clean" for s in repo.programs.settings)
        await repo.stage(["notes.txt"])
        await repo.diff(["notes.txt"], [])
        await repo.refresh()

    run(scenario())
    assert not ran.exists()
    env = config_env([("filter.a=b.clean", "")])
    assert env == {"GIT_CONFIG_KEY_0": "filter.a=b.clean", "GIT_CONFIG_VALUE_0": "", "GIT_CONFIG_COUNT": "1"}


def test_hooks_arriving_in_a_worktree_hooks_folder_stay_off(setup, tmp_path):
    """core.hooksPath set by the repository to a folder of the work tree (as husky
    does), empty for now: a switch brings a post-checkout hook there and git runs it
    in that same command. While untrusted, hooks are always off, also when the
    folder holds no hook at the time of the check.
    """
    alice = setup.alice
    hook, ran = spy_script(tmp_path, "hook", "exit 0")
    git(alice, "switch", "-q", "-c", "side")
    (alice / "githooks").mkdir()
    (alice / "githooks" / "post-checkout").write_text(hook.read_text())
    (alice / "githooks" / "post-checkout").chmod(0o755)
    git(alice, "add", "--", "githooks/post-checkout")
    git(alice, "commit", "-q", "-m", "Hooks")
    git(alice, "switch", "-q", "main")  # githooks/ leaves the work tree
    git(alice, "config", "core.hooksPath", "githooks")
    # The setup really works for git itself: the switch brings the hook and runs it.
    git(alice, "switch", "-q", "side")
    if not ran.exists():
        pytest.skip("this git does not run a hook brought by the same switch")
    git(alice, "switch", "-q", "main")
    ran.unlink(missing_ok=True)

    async def scenario():
        repo = await open_repo(alice)
        assert repo.programs.hooks == () and not repo.programs_trusted
        assert any(s.startswith("hooks folder") for s in repo.programs.worktree_sources)
        await repo.switch("side")

    run(scenario())
    assert not ran.exists()


def test_submodule_configuration_never_runs(setup, tmp_path):
    """git status and diff start a `git status` inside each populated submodule, with
    the submodule's own configuration (.git/modules/<name>/config), which the trust
    check does not read: gitcc never looks inside submodules (--ignore-submodules)
    and never recurses into them (submodule.recurse=false).
    """
    alice = setup.alice
    sub_origin = tmp_path / "sub-origin"
    git(tmp_path, "init", "-q", "-b", "main", str(sub_origin))
    git(sub_origin, "config", "user.name", "S")
    git(sub_origin, "config", "user.email", "s@example.com")
    commit_file(sub_origin, ".gitattributes", "*.txt filter=spy\n", "Attributes")
    commit_file(sub_origin, "s.txt", "a\n", "File")
    git(alice, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub_origin), "sub")
    git(alice, "commit", "-q", "-m", "Submodule")
    clean, ran = spy_script(tmp_path, "clean", "cat")
    sub = alice / "sub"
    git(sub, "config", "filter.spy.clean", str(clean))  # the submodule's own configuration

    def make_stat_dirty(text: str) -> None:
        (sub / "s.txt").write_text(text)  # same size: git must compare the content
        when = (sub / "s.txt").stat().st_mtime + 10
        os.utime(sub / "s.txt", (when, when))

    make_stat_dirty("b\n")
    # The setup really runs the filter for git itself, from the superproject's status.
    git(alice, "status", "--porcelain=v2")
    if not ran.exists():
        pytest.skip("this git does not run the submodule's filter from status")
    ran.unlink()
    make_stat_dirty("c\n")

    async def scenario():
        repo = await open_repo(alice)
        await repo.diff(["sub"], [])

    run(scenario())
    assert not ran.exists()
    result = run(GitRunner().run(["version"], cwd=tmp_path))
    assert "submodule.recurse=false" in result.argv


def test_https_certificate_authority_or_proxy_block_network_until_trusted(setup, tmp_path):
    """A certificate authority or a proxy for https set by the repository has no
    harmless replacement: with both, whoever prepared it could read a push to the URL
    shown. Fetch, fetch all, pull and push are refused until the user trusts them.
    """
    alice = setup.alice
    git(alice, "config", "http.sslCAInfo", str(tmp_path / "their-ca.pem"))
    git(alice, "config", "remote.origin.proxy", "http://127.0.0.1:1")

    async def scenario():
        repo = await open_repo(alice)
        assert set(repo.programs.network_blockers) == {"http.sslcainfo", "remote.origin.proxy"}
        assert not repo.programs_trusted
        for attempt in (repo.fetch("origin"), repo.fetch_all(), repo.pull("origin", "main"),
                        repo.push("main", "origin", "main")):
            with pytest.raises(ValueError, match="certificate authority"):
                await attempt
        repo.trusted_fingerprint = repo.programs.fingerprint
        assert (await repo.refresh()).programs_trusted
        await repo.fetch("origin")  # a local remote: no https involved

    run(scenario())


def test_protocol_enabled_by_the_repository_stays_off(setup, tmp_path):
    """protocol.ext.allow=always in the repository's own configuration wins over
    gitcc's `-c protocol.allow=never` (git reads the per-protocol key first), and an
    `ext::` remote then runs any command, e.g. one that sends the files away. The
    setting gets the neutral value "never", and Fetch all remotes checks the
    transport of every remote before git runs.
    """
    alice = setup.alice
    spy, ran = spy_script(tmp_path, "ext", "exit 1")
    git(alice, "config", "protocol.ext.allow", "always")
    git(alice, "remote", "add", "evil", f"ext::{spy}")
    # The setup really runs the command for git itself, despite protocol.allow=never.
    subprocess.run(["git", "-c", "protocol.allow=never", "fetch", "evil"], cwd=alice,
                   stdin=subprocess.DEVNULL, capture_output=True, check=False)
    if not ran.exists():
        pytest.skip("this git does not let protocol.ext.allow win over protocol.allow")
    ran.unlink()

    async def scenario():
        repo = await open_repo(alice)
        assert [s.key for s in repo.programs.settings] == ["protocol.ext.allow"]
        assert not repo.programs_trusted
        with pytest.raises(ValueError, match="Fetch all remotes: evil: Protocol not allowed: ext"):
            await repo.fetch_all()
        with pytest.raises(ValueError, match="Protocol not allowed: ext"):
            await repo.fetch("evil")
        # Even past gitcc's own checks, git refuses the transport.
        result = await repo.git("fetch", "evil", check=False)
        assert result.returncode != 0 and "not allowed" in result.stderr

    run(scenario())
    assert not ran.exists()


def test_remote_helper_is_refused(setup, tmp_path):
    """remote.<name>.vcs makes git hand the URL to a remote helper: with `ext`, the
    "URL" (here a plain path, which looks like a local folder) runs as a command.
    It blocks fetch, pull and push until trusted, and a remote with a helper is
    refused even then: gitcc only uses SSH, local folders and (if turned on) https.
    """
    alice = setup.alice
    spy, ran = spy_script(tmp_path, "helper", "exit 1")
    git(alice, "config", "protocol.ext.allow", "always")
    git(alice, "config", "remote.helper.url", str(spy))
    git(alice, "config", "remote.helper.vcs", "ext")
    # The setup really runs the command for git itself.
    subprocess.run(["git", "-c", "protocol.allow=never", "fetch", "helper"], cwd=alice,
                   stdin=subprocess.DEVNULL, capture_output=True, check=False)
    if not ran.exists():
        pytest.skip("this git does not run the ext helper named by remote.<name>.vcs")
    ran.unlink()

    async def scenario():
        repo = await open_repo(alice)
        assert repo.programs.network_blockers == ("remote.helper.vcs",)
        for attempt in (repo.fetch("helper"), repo.fetch_all(), repo.pull("helper", "main")):
            with pytest.raises(ValueError, match="remote.helper.vcs"):
                await attempt
        repo.trusted_fingerprint = repo.programs.fingerprint
        assert (await repo.refresh()).programs_trusted
        for attempt in (repo.fetch("helper"), repo.fetch_all(), repo.push("main", "helper", "main")):
            with pytest.raises(ValueError, match="uses a remote helper"):
                await attempt
        await repo.fetch("origin")

    run(scenario())
    assert not ran.exists()


def test_lfsconfig_is_part_of_the_hooks_choice(setup):
    """.lfsconfig (a file of the work tree, which a pull can change) tells Git LFS
    where its pre-push hook uploads file contents. Its content is part of the hooks
    choice: hooks turned on go off again when it changes. Deleted from the work tree
    but still staged, it is read from the index, as Git LFS does. It asks for no
    trust and does not block fetch.
    """
    alice = setup.alice
    commit_file(alice, ".lfsconfig", "[lfs]\n\turl = https://lfs.example/a\n", "LFS server")

    async def scenario():
        repo = await open_repo(alice)
        assert [label for label, _ in repo.programs.files] == [".lfsconfig"]
        assert repo.programs_trusted and repo.programs.network_blockers == ()
        assert any(line.startswith("file: .lfsconfig") for line in repo.programs.describe_hooks())
        assert not repo.hooks_enabled
        repo.enabled_hooks = repo.programs.hooks_fingerprint
        assert repo.hooks_enabled
        (alice / ".lfsconfig").write_text("[lfs]\n\turl = https://elsewhere.example/a\n")
        await repo.refresh()
        assert not repo.hooks_enabled
        (alice / ".lfsconfig").unlink()
        assert [label for label, _ in (await repo.refresh()).programs.files] == [".lfsconfig (staged)"]

    run(scenario())


def test_filter_added_after_the_refresh_stays_off_in_the_diff_pane(setup, tmp_path):
    """The diff pane compares with the work tree, which runs clean filters. A filter
    added to the repository's configuration after the last refresh (in a terminal,
    or by an included file that a pull changed) is read again before the diff, so
    it stays off.
    """
    alice = setup.alice
    clean, ran = spy_script(tmp_path, "clean", "cat")
    commit_file(alice, ".gitattributes", "*.txt filter=spy\n", "Attributes")
    commit_file(alice, "notes.txt", "a\n", "Notes")

    async def scenario():
        repo = await open_repo(alice)
        assert repo.programs_trusted  # nothing to run yet
        git(alice, "config", "filter.spy.clean", str(clean))
        # The setup really runs the filter for git itself.
        git(alice, "hash-object", "--path=notes.txt", "notes.txt")
        if not ran.exists():
            pytest.skip("this git does not run the clean filter")
        ran.unlink()
        (alice / "notes.txt").write_text("b\n")
        when = (alice / "notes.txt").stat().st_mtime + 10
        os.utime(alice / "notes.txt", (when, when))
        await repo.diff(["notes.txt"], [])
        assert not repo.programs_trusted

    run(scenario())
    assert not ran.exists()


def test_hooks_are_off_unless_turned_on(setup, tmp_path):
    """Hooks run only where the user turned them on, also in a repository that
    names no program and also the user's own global hooks: a hook arriving with a
    downloaded repository (or set up by another tool) never runs by itself. The
    clone made by gitcc runs no hook either.
    """
    alice = setup.alice
    hook, ran = spy_script(tmp_path, "hook", "exit 0")
    global_hooks = tmp_path / "global-hooks"
    global_hooks.mkdir()
    for name in ("pre-commit", "post-checkout"):
        (global_hooks / name).write_text(hook.read_text())
        (global_hooks / name).chmod(0o755)
    git(alice, "config", "--global", "core.hooksPath", str(global_hooks))
    # The setup really runs the global hook for git itself.
    commit_file(alice, "a.txt", "a\n", "Plain commit")
    assert ran.exists()
    ran.unlink()

    async def scenario():
        repo = await open_repo(alice)
        assert repo.programs_trusted and not repo.hooks_enabled
        (alice / "b.txt").write_text("b\n")
        await repo.stage(["b.txt"])
        await repo.commit("No hooks")
        assert not ran.exists()
        await init_ops.clone(GitRunner(), str(setup.remote), tmp_path / "copy", None, None)
        assert not ran.exists()

        repo.enabled_hooks = repo.programs.hooks_fingerprint
        (alice / "c.txt").write_text("c\n")
        await repo.stage(["c.txt"])
        await repo.commit("With hooks")
        assert ran.exists()

    run(scenario())


def test_harmless_keys_are_not_reported():
    """The keys git, git-lfs, VS Code and GitHub CLI write into a repository's own
    configuration are not reported; editors, pagers, diff tools and options for
    every merge are, as anything not on the list (a new Git, another tool).
    """
    harmless = [
        ("local", "core.repositoryformatversion", "0"), ("local", "core.filemode", "true"),
        ("local", "core.logallrefupdates", "true"), ("local", "core.ignorecase", "true"),
        ("local", "remote.origin.url", "/x"), ("local", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*"),
        ("local", "remote.origin.gh-resolved", "base"), ("local", "branch.main.remote", "origin"),
        ("local", "branch.main.vscode-merge-base", "origin/main"), ("local", "user.email", "a@b"),
        ("local", "lfs.repositoryformatversion", "0"), ("local", "filter.lfs.required", "true"),
        ("local", "submodule.sub.url", "/s"), ("local", "receive.denycurrentbranch", "updateInstead"),
        ("local", "url./mnt/nas/.insteadof", "nas:"), ("local", "protocol.file.allow", "always"),
    ]
    assert unknown_settings(harmless) == ()
    reported = [
        ("local", "core.editor", "vim"), ("local", "core.pager", "less"), ("local", "diff.tool", "x"),
        ("local", "branch.main.mergeoptions", "-s ours"), ("local", "remote.origin.promisor", "true"),
        ("local", "submodule.sub.update", "!sh"), ("local", "http.extraheader", "X: y"),
        ("local", "fetch.bundleuri", "https://x"), ("local", "trailer.a.command", "/x"),
    ]
    assert [s.key for s in unknown_settings(reported)] == [key for _s, key, _v in reported]


def test_gc_and_pack_programs_are_reported():
    """gc, pack and maintenance are harmless name by name, never as a whole section:
    gc.recentObjectsHook is a shell command git runs during gc (security review
    2026-12-14, C1), and any key added later must be reported and block the network
    until trusted, not slip through as harmless."""
    harmless = [("local", "gc.auto", "0"), ("local", "gc.reflogexpire", "90 days"),
                ("local", "gc.refs/stash.reflogexpire", "never"), ("local", "pack.threads", "4"),
                ("local", "maintenance.strategy", "incremental"),
                ("local", "maintenance.commit-graph.enabled", "true")]
    assert unknown_settings(harmless) == ()
    reported = [("local", "gc.recentobjectshook", "sh -c 'x'"), ("local", "pack.recentobjectshook", "x"),
                ("local", "gc.somefuturekey", "x"), ("local", "maintenance.somefuturekey", "x")]
    assert [s.key for s in unknown_settings(reported)] == [key for _s, key, _v in reported]


def test_nothing_is_trusted_before_the_configuration_is_read(setup):
    """Until the repository's configuration has been read (or when it cannot be
    read), nothing is trusted: hooks stay off and network commands are refused.
    """
    async def scenario():
        repo = await Repo.open(GitRunner(), setup.alice)
        assert not repo.programs.known and not repo.programs_trusted
        assert (await repo.refresh()).programs_trusted  # this repository names no program

    run(scenario())
    assert network_block_message(UNKNOWN)
    assert ("core.hooksPath", NO_HOOKS) in neutralizing_config(UNKNOWN)


def test_worktree_sources(tmp_path):
    """A hooks folder or an included configuration file inside the work tree is
    reported (a switch or pull can change it); the git directory itself is not.
    """
    root = tmp_path / "w"
    git_dir = root / ".git"
    entries = [
        ("local", "include.path", "../team.gitconfig"),
        ("local", "includeif.onbranch:main.path", "/etc/elsewhere"),
        ("local", "include.path", "extra.cfg"),  # inside .git
        ("global", "include.path", str(root / "mine")),  # the user's own
    ]
    assert worktree_sources(entries, root, git_dir, root / "githooks") == (
        f"hooks folder {root / 'githooks'}", f"configuration file {root / 'team.gitconfig'}")
    assert worktree_sources([], root, git_dir, git_dir / "hooks") == ()


def test_git_config_variable_cannot_blind_the_checks(setup, tmp_path, monkeypatch):
    """GIT_CONFIG makes `git config` read only that file: the trust and fsmonitor
    checks would see nothing while every other command uses the repository's
    configuration. It is removed from git's environment.
    """
    assert clean_environment({"GIT_CONFIG": "/x", "HOME": "/h"}) == {"HOME": "/h"}
    empty = tmp_path / "empty.gitconfig"
    empty.write_text("")
    monkeypatch.setenv("GIT_CONFIG", str(empty))
    git(setup.alice, "config", "--file", str(setup.alice / ".git" / "config"), "core.sshCommand", "ssh -v")

    async def scenario():
        repo = await open_repo(setup.alice)
        assert [s.key for s in repo.programs.settings] == ["core.sshcommand"]

    run(scenario())


def test_work_tree_elsewhere_is_reported(setup, tmp_path):
    """core.worktree in a prepared repository can make Git work on the files of
    another folder (e.g. the home folder): Repo.open reports it, so the window asks
    before opening. Normal repositories, subfolders and linked worktrees are not
    reported.
    """
    prepared = tmp_path / "prepared"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "id_ed25519").write_text("key\n")
    git(tmp_path, "init", "-q", str(prepared))
    git(prepared, "config", "core.worktree", str(elsewhere))
    git(setup.alice, "worktree", "add", "-q", str(tmp_path / "linked"))
    (setup.alice / "docs").mkdir()

    async def scenario():
        repo = await Repo.open(GitRunner(), prepared)
        assert repo.worktree_elsewhere == prepared
        assert repo.root.resolve() == elsewhere.resolve()
        for normal in (setup.alice, setup.alice / "docs", tmp_path / "linked"):
            assert (await Repo.open(GitRunner(), normal)).worktree_elsewhere is None, normal

    run(scenario())


# -- staging folders --------------------------------------------------------------------


def test_folder_staging_uses_an_explicit_list(setup):
    """Staging a folder stages the files seen in the status, never a file created
    after it was read (e.g. a .env written in a terminal a moment ago); with a
    fresh status, that file is found by the sensitive files check.
    """
    alice = setup.alice
    (alice / "src").mkdir()
    (alice / "src" / "a.py").write_text("a\n")

    async def scenario():
        repo = await open_repo(alice)
        old = repo.state.status.changes
        (alice / "src" / ".env").write_text("TOKEN=x\n")
        plan = plan_folder_staging(old, ["src/"], patterns())
        assert plan.risky == () and plan.everything == ("src/a.py",)
        await repo.stage_listed(list(plan.everything))
        fresh = plan_folder_staging((await repo.refresh()).status.changes, ["src/", "README.md"], patterns())
        assert fresh.risky == ("src/.env",)
        assert fresh.without_risky == ("README.md", "src/a.py")  # README.md: given as a file
        assert "src/.env" in fresh.everything and "src/.env" not in fresh.without_risky
        assert plan_folder_staging(old, ["src/"], None).risky == ()

    run(scenario())
    staged = set(git(alice, "diff", "--cached", "--name-only", "-z").split("\0")) - {""}
    assert staged == {"src/a.py"}


# -- Init commands ignore an enclosing repository ---------------------------------------


def test_init_commands_ignore_enclosing_repository_config(setup, tmp_path):
    """If the home folder is a repository (e.g. versioned dotfiles), its
    configuration must not apply to Test connection, clone or a new bare
    repository: here an insteadOf rewrite in it would send them elsewhere.
    """
    home = Path.home()
    git(home, "init", "-q")
    git(home, "config", f"url.{tmp_path / 'nowhere.git'}.insteadOf", str(setup.remote))
    # The setup really redirects git when run from the home folder.
    plain = subprocess.run(["git", "ls-remote", str(setup.remote)], cwd=home, capture_output=True)
    assert plain.returncode != 0
    runner = GitRunner()

    async def scenario():
        heads = await init_ops.ls_remote(runner, str(setup.remote))
        assert "main" in heads.branches
        copy = await init_ops.clone(runner, str(setup.remote), home / "projects" / "copy", None, None)
        assert (copy / "README.md").exists()
        assert git(copy, "remote", "get-url", "origin").strip() == str(setup.remote)
        bare = await init_ops.create_repository(runner, init_ops.NewRepository(
            local=None, initialize=False, local_branch="", kind=init_ops.RemoteKind.BARE,
            target=home / "projects" / "b.git", target_branch="main"))
        assert git(bare, "rev-parse", "--is-bare-repository").strip() == "true"

    run(scenario())


# -- redaction, local files, error output ------------------------------------------------


def test_redact_scp_style_password():
    """An scp-style URL "a:b@c:path" (refused when typed, but possibly already in a
    .git/config) is shown with the host git really uses ("a") and the rest hidden:
    never as if it went to "c" (milestone 24 audit, C1); normal SSH URLs and times
    stay as they are.
    """
    assert redact("u:p@ss@host.example:repo.git") == "u:***:repo.git"
    assert redact("fatal: cannot reach u:pw@nas:git/r.git now") == "fatal: cannot reach u:***:git/r.git now"
    assert redact("evil.com:x@github.com:me/app.git") == "evil.com:***:me/app.git"
    assert redact("git@github.com:acme/app.git") == "git@github.com:acme/app.git"
    assert redact("ssh://u:pw@h/r.git") == "ssh://u:***@h/r.git"
    assert redact("14:02:11 done") == "14:02:11 done"


def test_history_files_are_private(tmp_path):
    """history.jsonl holds command output (file names, hook output): only the user
    can read it, also when an older version created it readable for others.
    """
    path = tmp_path / "gitcc" / "history.jsonl"
    history = CommandHistory(path)
    history.append(CommandRecord(argv=["git", "status"], cwd="/", category=Category.ACTION))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    path.chmod(0o644)
    history.append(CommandRecord(argv=["git", "status"], cwd="/", category=Category.ACTION))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert len(history.load()) == 2


def test_temp_files_are_private_and_always_deleted():
    """Commit messages and lists of paths go through a temp file (never the command
    line): it lies in the data folder's tmp/, only the user can read it, and it is
    gone afterwards, also when the git command fails (refactoring R1, 2026-12-07).
    """
    from gitcc.git.repo import _private_tmp

    with _private_tmp("gitcc-commit-", "Message è\n".encode()) as tmp:
        path = Path(tmp)
        assert path.parent == datadir.temp_folder()
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert path.read_bytes() == "Message è\n".encode()
    assert not path.exists()
    with pytest.raises(RuntimeError):
        with _private_tmp("gitcc-pathspec-", b"a\0b") as tmp:
            path = Path(tmp)
            raise RuntimeError("git failed")
    assert not path.exists()


def test_data_folder_is_next_to_src_and_private(tmp_path, monkeypatch):
    """gitcc's own files never go to ~/.config or ~/.local/share: by default they are
    in `data/` next to src/ of the gitcc copy, GITCC_DATA_DIR wins. The folder is
    private and ignores itself in git (it sits inside the gitcc checkout). Choosing
    another folder copies the files there (never overwriting, never deleting) and
    applies at the next start.
    """
    program = Path(datadir.__file__).resolve().parents[2]
    assert datadir.program_folder() == program and (program / "pyproject.toml").is_file()
    assert datadir.default_folder() == program / "data"
    # From here on everything is in the temp dir, never in the real data folder.
    default = tmp_path / "default"
    monkeypatch.setattr(datadir, "default_folder", lambda: default)
    monkeypatch.delenv(datadir.ENV)
    monkeypatch.setattr(datadir, "_folder", None)
    assert datadir.folder() == default
    datadir.ensure(default)
    assert stat.S_IMODE(default.stat().st_mode) == 0o700
    assert (default / ".gitignore").read_text().splitlines()[-1] == "*"
    assert config.config_path() == default / "config.toml"
    assert Settings().path == default / "settings.json"
    assert global_history_path() == default / "history.jsonl"
    assert config.write_template(config.config_path())
    assert stat.S_IMODE(config.config_path().stat().st_mode) == 0o600

    other = tmp_path / "other"
    other.mkdir()
    (other / "settings.json").write_text("{}")  # its own file: never overwritten
    assert datadir.choose(other) == ["config.toml"]
    assert (other / "settings.json").read_text() == "{}"
    assert (default / "config.toml").exists()  # nothing deleted
    assert datadir.folder() == default  # applies at the next start
    monkeypatch.setattr(datadir, "_folder", None)
    assert datadir.folder() == other
    datadir.choose(None)
    monkeypatch.setattr(datadir, "_folder", None)
    assert datadir.folder() == default and not (default / datadir.POINTER).exists()
    monkeypatch.setenv(datadir.ENV, str(tmp_path / "env"))
    monkeypatch.setattr(datadir, "_folder", None)
    assert datadir.folder() == tmp_path / "env"


def test_git_lfs_and_hooks_off_in_every_command(setup):
    """Git LFS has its own http client, which git's protocol whitelist does not
    cover: while hooks are off it neither downloads (smudge skipped) nor uploads
    (pre-push hook off), also in an untrusted repository and during a clone. Every
    command of a repository without hooks turned on sees core.hooksPath=/dev/null.
    """
    assert hooks_off_env()["GIT_LFS_SKIP_SMUDGE"] == "1"
    assert neutralizing_env(UNKNOWN)["GIT_LFS_SKIP_SMUDGE"] == "1"

    async def scenario():
        repo = await open_repo(setup.alice)
        result = await repo.git("config", "--get", "core.hooksPath")
        assert result.text.strip() == NO_HOOKS
        repo.enabled_hooks = repo.programs.hooks_fingerprint
        result = await repo.git("config", "--get", "core.hooksPath", check=False)
        assert result.returncode == 1  # not set: git's own hooks folder

    run(scenario())


def test_unexpected_errors_print_no_message(capsys):
    """Unexpected errors go to stderr (the system journal for a desktop app) with
    type and stack trace only, never their message (it can hold paths or output).
    """
    message = "/home/someone/" + "secret-project/.env"
    try:
        raise RuntimeError(message)
    except RuntimeError as exc:
        report_unexpected(exc)
    err = capsys.readouterr().err
    assert "RuntimeError" in err and "test_privacy.py" in err
    assert "secret-project" not in err


def test_layout_bug_report_names_widgets_only(capsys):
    """A window wider than the screen, or parts drawn over others (owner,
    2026-12-08), are reported on stderr with the paths to the parts: widget types
    and CSS classes, which the window passes in; no label text (it can name files
    or projects). The window side is checked here by its source: names come from
    types and gitcc's CSS classes only."""
    from gitcc import diagnostics
    diagnostics.report_wide_parts(4496, [["ToastOverlay", "Box (4496 px)", "ProjectChips (4400 px)"]])
    err = capsys.readouterr().err
    assert err.startswith("gitcc: layout bug, the window's parts ask for 4496 px")
    assert "  ToastOverlay > Box (4496 px) > ProjectChips (4400 px)\n" in err
    diagnostics.report_squeezed_parts([["ToastOverlay", "FlowBox (needs 300 px, has 120)"]])
    err = capsys.readouterr().err
    assert err.startswith("gitcc: layout bug, parts with less height than they need")
    assert "  ToastOverlay > FlowBox (needs 300 px, has 120)\n" in err
    for method in ("_part_name", "report_wide_parts", "report_squeezed_parts"):
        body = method_body(method)
        assert "get_label" not in body and "get_text" not in body and "get_tooltip" not in body, method
    assert 'return ".".join([type(widget).__name__, *classes])' in window_source()


def test_stop_tracking_reads_the_programs_again(setup, tmp_path):
    """`git rm --cached` hashes a work-tree file whose stat changed, so a clean
    filter would run. A filter added to the repository's configuration after the
    last refresh (no refresh in between) must stay off: "Also stop tracking"
    (Ignore…, both the old single path and the new list of every covered file)
    reads the programs again first, as staging does (security check, 2026-12-08)."""
    alice = setup.alice
    commit_file(alice, ".gitattributes", "*.txt filter=spy\n", "Attributes")
    commit_file(alice, "a.txt", "a\n", "A")
    commit_file(alice, "b.txt", "b\n", "B")
    clean, filter_ran = spy_script(tmp_path, "clean", "cat")

    async def scenario():
        repo = await open_repo(alice)  # read before the filter exists
        git(alice, "config", "filter.spy.clean", str(clean))
        git(alice, "config", "filter.spy.required", "true")
        # The setup really runs the filter for git itself.
        git(alice, "hash-object", "--path=a.txt", "a.txt")
        assert filter_ran.exists()
        filter_ran.unlink()
        for name in ("a.txt", "b.txt"):
            when = (alice / name).stat().st_mtime + 10
            os.utime(alice / name, (when, when))  # stat-dirty: git must hash the content
        await repo.stop_tracking_files(["a.txt"])
        await repo.stop_tracking("b.txt")

    run(scenario())
    assert not filter_ran.exists()
    assert git(alice, "ls-files", "a.txt", "b.txt").split() == []
    assert (alice / "a.txt").exists() and (alice / "b.txt").exists()
