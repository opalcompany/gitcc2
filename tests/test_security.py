"""Security tests (CLAUDE.md §3).

Milestone 11: environment cleanup, no external diff programs, option injection
through remote names, URL and remote validation in the git layer, and which remote
the Fetch button contacts.
Milestone 14: protocol whitelist, no credentials in typed URLs, sensitive files
warning, core.fsmonitor programs, and the data-flow guarantee (source scans, push
tests against git's push settings, re-checks right before pushing)."""

from __future__ import annotations

import asyncio
import re
import stat
from pathlib import Path

import pytest

from conftest import commit_file, git
from gitcc import config
from gitcc.git import init_ops, urls
from gitcc.git.models import Category, FileChange, RemoteInfo
from gitcc.git.push_plan import plan_push, push_args
from gitcc.git.repo import PushChangedError, Repo
from gitcc.git.runner import GitError, GitRunner, clean_environment, redact
from gitcc.git.sensitive import sensitive_files, stage_candidates
from gitcc.git.sync import blocked_remote, fetch_all_args, fetch_args, fetch_remote
from gitcc.git.urls import (
    blocked_protocol,
    credentials_problem,
    has_credentials,
    protocol_options,
    url_protocol,
)
from test_push_plan import ORIGIN, state

SRC = Path(__file__).resolve().parent.parent / "src" / "gitcc"

NAS = RemoteInfo("nas", "/mnt/nas/p.git", ())
# A remote name that git would read as an option if it came before --end-of-options.
EVIL = "--upload-pack=x"


def run(coro):
    return asyncio.run(coro)


async def open_repo(path: Path, runner: GitRunner | None = None) -> Repo:
    repo = await Repo.open(runner or GitRunner(), path)
    await repo.refresh()
    return repo


@pytest.fixture(autouse=True)
def restore_config():
    """Tests that change the configuration must not leak it into other tests."""
    saved = config.current()
    yield
    config.set_current(saved)


def started_commands(runner: GitRunner) -> list[list[str]]:
    """Collects the argv (without "git") of every command the runner starts."""
    commands: list[list[str]] = []
    runner.connect("command-started", lambda _r, record: commands.append(record.argv[1:]))
    return commands


def add_evil_remote(repo: Path, url: Path) -> None:
    """A remote called "--upload-pack=x", written straight into .git/config (as a
    hostile clone or a careless script could)."""
    with (repo / ".git/config").open("a") as fh:
        fh.write(f'[remote "{EVIL}"]\n\turl = {url}\n\tfetch = +refs/heads/*:refs/remotes/{EVIL}/*\n')


# -- environment cleanup ------------------------------------------------------------


def test_path_keeps_only_absolute_folders():
    """An empty or relative PATH entry (`PATH=$PATH:`, "bin", an unexpanded "~/bin")
    means a folder relative to where git runs, the repository's root: dropped from
    the environment git gets (security review 2026-12-14, (b)). Nothing left: no
    PATH at all (git's own default), never an empty one (= the current folder)."""
    from gitcc import system
    assert system.absolute_path("/usr/bin::bin:~/bin:.:/opt/git/bin:") == "/usr/bin:/opt/git/bin"
    assert clean_environment({"PATH": ":/usr/bin:."}) == {"PATH": "/usr/bin"}
    assert clean_environment({"PATH": "::.:bin", "HOME": "/h"}) == {"HOME": "/h"}
    assert system.find_git("") is None and system.find_git(".:bin") is None


def test_git_file_in_the_repository_never_runs(setup, monkeypatch):
    """A file called `git` at a cloned repository's root, with an empty entry first
    in PATH: gitcc starts git by its absolute path, found in PATH's absolute
    folders only, so the planted file never runs (security review 2026-12-14, (b));
    with no absolute folder holding git, every command fails as "not found" (exit
    127) instead of looking in the current folder."""
    marker = setup.alice.parent / "planted-git-ran"
    planted = setup.alice / "git"
    planted.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 0\n")
    planted.chmod(planted.stat().st_mode | stat.S_IXUSR)
    import os
    monkeypatch.setenv("PATH", ":" + os.environ.get("PATH", ""))
    runner = GitRunner()
    assert runner._git is not None and Path(runner._git).is_absolute()
    assert Path(runner._git) != planted
    run(runner.run(["status", "--porcelain"], cwd=setup.alice))
    monkeypatch.setenv("PATH", ":.:bin")
    lost = GitRunner()
    result = run(lost.run(["status", "--porcelain"], cwd=setup.alice, check=False))
    assert lost._git is None and result.returncode == 127
    assert not marker.exists()


def test_clean_environment_removes_redirections():
    """Variables that make git work on another repository, inject configuration or
    run an external diff are dropped; test isolation (GIT_CONFIG_GLOBAL /
    GIT_CONFIG_NOSYSTEM) and the user's SSH settings are kept.
    """
    env = {
        "GIT_DIR": "/x", "GIT_WORK_TREE": "/x", "GIT_INDEX_FILE": "/x",
        "GIT_OBJECT_DIRECTORY": "/x", "GIT_ALTERNATE_OBJECT_DIRECTORIES": "/x",
        "GIT_COMMON_DIR": "/x", "GIT_NAMESPACE": "x", "GIT_CONFIG_PARAMETERS": "'a.b'='c'",
        "GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "a.b", "GIT_CONFIG_VALUE_0": "c",
        "GIT_CONFIG_KEY_1": "d.e", "GIT_CONFIG_VALUE_1": "f", "GIT_EXTERNAL_DIFF": "/bin/x",
        "GIT_ASKPASS": "/bin/x", "GIT_EDITOR": "vi",
        "GIT_ALLOW_PROTOCOL": "ext", "GIT_PROTOCOL_FROM_USER": "0", "GIT_SSL_NO_VERIFY": "1", "GIT_PROXY_COMMAND": "/bin/x",
        "GIT_TEMPLATE_DIR": "/x", "GIT_EXEC_PATH": "/x", "GIT_TRACE": "1",
        "GIT_TRACE_PACKET": "/tmp/x", "GIT_TRACE_CURL": "1", "GIT_TRACE_REDACT": "0",
        "GIT_CONFIG_GLOBAL": "/home/u/.gitconfig", "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_SSH": "/usr/bin/ssh", "GIT_SSH_COMMAND": "ssh -i key", "HOME": "/home/u",
    }
    assert clean_environment(env) == {
        "GIT_CONFIG_GLOBAL": "/home/u/.gitconfig", "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_SSH": "/usr/bin/ssh", "GIT_SSH_COMMAND": "ssh -i key", "HOME": "/home/u",
    }


def test_environment_cannot_redirect_or_reconfigure(setup, monkeypatch):
    """GIT_DIR / GIT_WORK_TREE pointing at another repository, and configuration
    injected through GIT_CONFIG_PARAMETERS or GIT_CONFIG_COUNT, have no effect:
    gitcc still sees alice's repository with alice's identity.
    """
    (setup.bob / "only-in-bob.txt").write_text("x\n")
    # From here on the conftest helper git() would be redirected too: not used below.
    monkeypatch.setenv("GIT_DIR", str(setup.bob / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(setup.bob))
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'user.name'='Mallory'")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "user.email")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "mallory@example.com")

    async def scenario():
        repo = await open_repo(setup.alice)
        assert repo.root == setup.alice
        assert repo.state.identity.name.value == "Alice"
        assert repo.state.identity.email.value == "alice@example.com"
        assert not any(c.path == "only-in-bob.txt" for c in repo.state.status.changes)

    run(scenario())


def test_environment_cannot_reenable_ext_transport(setup, tmp_path, monkeypatch):
    """GIT_ALLOW_PROTOCOL would win over the `-c protocol.*` whitelist: with it
    removed, fetching a remote whose URL is an ext:: command fails and the command
    never runs, both through Repo.fetch (refused before git runs) and when git is
    called directly through the runner (refused by git itself).
    """
    marker = tmp_path / "ext-ran"
    git(setup.alice, "remote", "add", "evil", f"ext::sh -c touch% {marker}")
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "ext:file")
    runner = GitRunner()

    async def scenario():
        repo = await open_repo(setup.alice, runner)
        with pytest.raises(ValueError, match="Protocol not allowed"):
            await repo.fetch("evil")
        with pytest.raises(GitError):
            await runner.run(["fetch", "evil"], cwd=setup.alice, category=Category.ACTION)

    run(scenario())
    assert not marker.exists()


def test_trace_output_never_reaches_console(setup, monkeypatch):
    """GIT_TRACE_PACKET in gitcc's environment would print the transferred packets
    to stderr, hence into the console and history.jsonl: it is removed.
    """
    monkeypatch.setenv("GIT_TRACE_PACKET", "1")
    monkeypatch.setenv("GIT_TRACE", "1")
    runner = GitRunner()
    finished = []
    runner.connect("command-finished", lambda _r, record: finished.append(record))

    async def scenario():
        repo = await open_repo(setup.alice, runner)
        await repo.fetch("origin")

    run(scenario())
    fetch = next(r for r in finished if r.argv[1:2] == ["fetch"])
    assert not any("packet:" in text or "trace:" in text for _s, text in fetch.output)


# -- no external programs for diffs -------------------------------------------------


def test_no_external_diff_or_textconv(setup, tmp_path, monkeypatch):
    """diff.external, a textconv filter from .gitattributes and GIT_EXTERNAL_DIFF
    would each run a user-configured program to render a diff. None of them may
    run for gitcc's diff pane (staged, unstaged, untracked, commit diffs).
    """
    marker = tmp_path / "ran"
    script = tmp_path / "differ.sh"
    script.write_text(f'#!/bin/sh\necho ran >> "{marker}"\nexit 0\n')
    script.chmod(script.stat().st_mode | stat.S_IXUSR)

    alice = setup.alice
    commit_file(alice, "notes.txt", "a\n", "Add notes")
    (alice / "notes.txt").write_text("b\n")
    git(alice, "add", "--", "notes.txt")
    (alice / "notes.txt").write_text("c\n")
    (alice / "new.txt").write_text("new\n")
    (alice / ".gitattributes").write_text("*.txt diff=conv\n")
    git(alice, "config", "diff.external", str(script))
    git(alice, "config", "diff.conv.textconv", str(script))
    # The setup really runs the program for a plain git diff (external diff, then textconv).
    git(alice, "diff")
    git(alice, "diff", "--no-ext-diff")
    assert marker.exists()
    marker.unlink()
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", str(script))

    async def scenario():
        repo = await open_repo(alice)
        staged, unstaged = await repo.diff(["notes.txt"], ["new.txt"])
        assert "+b" in staged and "+c" in unstaged and "+new" in unstaged
        head = (await repo.head_commit())[0]
        changes = await repo.commit_changes(head)
        assert "+a" in await repo.diff_changes(changes, ["notes.txt"])
        assert "+a" in await repo.commit_path_diff(head, "notes.txt")

    run(scenario())
    assert not marker.exists()


# -- option injection through remote names --------------------------------------------


def test_remote_named_like_an_option_is_a_name(setup):
    """A remote called "--upload-pack=x" is fetched from, pulled from and pushed to
    as a remote name. Before --end-of-options git would read it as an option (and
    try to run "x" as the upload program).
    """
    add_evil_remote(setup.alice, setup.remote)
    commit_file(setup.bob, "bob.txt", "from bob\n", "Bob's change")
    git(setup.bob, "push", "-q", "origin", "main")

    async def scenario():
        repo = await open_repo(setup.alice)
        await repo.fetch(EVIL)
        assert f"refs/remotes/{EVIL}/main" in git(setup.alice, "for-each-ref", "--format=%(refname)")
        assert await repo.pull(EVIL, "main") == 1
        commit_file(setup.alice, "alice.txt", "from alice\n", "Alice's change")
        await repo.push("main", EVIL, "copy")

    run(scenario())
    assert git(setup.remote, "log", "-1", "--format=%s", "copy").strip() == "Alice's change"


def test_push_sends_no_tags_even_with_follow_tags(setup):
    """With push.followTags in the user's config, git would also push annotated
    tags, which the Push page does not show. Only the branch goes out.
    """
    git(setup.alice, "config", "push.followTags", "true")
    commit_file(setup.alice, "alice.txt", "a\n", "Alice's change")
    git(setup.alice, "tag", "-a", "-m", "Release", "v1")

    async def scenario():
        repo = await open_repo(setup.alice)
        await repo.push("main", "origin", "main")

    run(scenario())
    assert git(setup.remote, "log", "-1", "--format=%s", "main").strip() == "Alice's change"
    assert git(setup.remote, "tag", "--list").strip() == ""


def test_unknown_remote_refused_before_git_runs(setup):
    """fetch / pull / push accept only remotes listed by `git remote`: any other
    name (a URL, an option, a typo) is refused and no network command starts.
    """
    runner = GitRunner()

    async def scenario():
        repo = await open_repo(setup.alice, runner)
        commands = started_commands(runner)
        for bad in ("nope", "--upload-pack=x", str(setup.remote), "ext::sh -c x"):
            with pytest.raises(ValueError):
                await repo.fetch(bad)
            with pytest.raises(ValueError):
                await repo.pull(bad, "main")
            with pytest.raises(ValueError):
                await repo.push("main", bad, "main")
        assert not any(c[:1] in (["fetch"], ["push"], ["merge"]) for c in commands)

    run(scenario())


def test_url_checked_inside_git_layer(setup):
    """ls_remote() and add_remote() check the URL themselves, so a caller that skips
    the form's validation still cannot run a transport helper such as ext::.
    """
    runner = GitRunner()
    commands = started_commands(runner)
    with pytest.raises(ValueError):
        run(init_ops.ls_remote(runner, "ext::sh -c touch% /tmp/pwned"))
    assert commands == []

    async def scenario():
        repo = await open_repo(setup.alice, runner)
        with pytest.raises(ValueError):
            await repo.add_remote("evil", "ext::sh -c touch% /tmp/pwned")
        with pytest.raises(ValueError):
            await repo.add_remote("--evil", str(setup.remote))

    run(scenario())
    assert not any(c[:2] == ["remote", "add"] for c in commands)
    assert git(setup.alice, "remote").split() == ["origin"]


# -- fetch: which remote, which arguments ------------------------------------------


def test_fetch_args():
    """--end-of-options right before the remote, never into submodules; "Fetch all
    remotes" is the only fetch that contacts every remote.
    """
    assert fetch_args(EVIL) == ["fetch", "--prune", "--no-recurse-submodules", "--end-of-options", EVIL]
    assert fetch_args("origin", prune=False) == [
        "fetch", "--no-recurse-submodules", "--end-of-options", "origin"]
    assert fetch_all_args() == ["fetch", "--prune", "--no-recurse-submodules", "--all"]


def test_fetch_remote_choice():
    """The Fetch button contacts the remote of the selected remote branch; without
    one, the only remote, else origin, else nothing (button disabled).
    """
    assert fetch_remote(state(remotes=(NAS, ORIGIN))) == "origin"
    on_nas = state(remotes=(ORIGIN, NAS), remote_branches=("origin/feature", "nas/feature"),
                   compare_ref="nas/feature")
    assert fetch_remote(on_nas) == "nas"
    assert fetch_remote(state(compare_ref=None, remotes=(NAS,))) == "nas"
    assert fetch_remote(state(compare_ref=None, remotes=(NAS, ORIGIN))) == "origin"
    backup = RemoteInfo("backup", "/mnt/b.git", ())
    assert fetch_remote(state(compare_ref=None, remotes=(NAS, backup))) is None
    assert fetch_remote(state(remotes=())) is None
    assert fetch_remote(None) is None


def test_fetch_contacts_only_the_given_remote(setup, tmp_path):
    """Fetching origin leaves a second remote untouched; Fetch all remotes updates
    both.
    """
    nas = tmp_path / "nas.git"
    git(tmp_path, "clone", "-q", "--bare", str(setup.remote), str(nas))
    git(setup.alice, "remote", "add", "nas", "--", str(nas))

    def remote_refs() -> set[str]:
        return set(git(setup.alice, "for-each-ref", "--format=%(refname)", "refs/remotes").split())

    async def scenario():
        repo = await open_repo(setup.alice)
        await repo.fetch("origin")
        assert not any(r.startswith("refs/remotes/nas/") for r in remote_refs())
        await repo.fetch_all()
        assert "refs/remotes/nas/main" in remote_refs()

    run(scenario())


# == milestone 14 ===================================================================

# Nothing listens on port 1: a connection attempt fails at once, without a network.
GIT_URL = "git://127.0.0.1:1/x.git"
HTTP_URL = "http://127.0.0.1:1/x.git"


def allow_git_protocol() -> None:
    config.set_current(config.Config({"security.extra_protocols": ["git"]}))


# -- protocol whitelist -------------------------------------------------------------


def test_protocol_options():
    """Every git call gets the whitelist: everything refused except ssh and local
    folders (file only when the user starts the command, never through a submodule);
    https only when turned on, git:// only with the opt-in.
    """
    base = ["-c", "protocol.allow=never", "-c", "protocol.file.allow=user",
            "-c", "protocol.ssh.allow=always"]
    https = ["-c", "protocol.https.allow=always"]
    urls.set_https_allowed(False)
    assert protocol_options(()) == base
    assert protocol_options(("git",)) == [*base, "-c", "protocol.git.allow=always"]
    assert protocol_options() == base  # the default configuration enables nothing more
    urls.set_https_allowed(True)
    assert protocol_options(()) == [*base, *https]
    allow_git_protocol()
    assert protocol_options()[-1] == "protocol.git.allow=always"


def test_https_off_by_default(setup):
    """https is off until the user turns it on (Menu → Allow https…): a typed https
    URL is refused with the plain message, an existing https remote cannot be
    fetched (refused before git runs, and by git itself), and a repository's own
    protocol.https.allow cannot turn it on.
    """
    urls.set_https_allowed(False)
    assert blocked_protocol("https://github.com/a/b.git") == "https"
    assert blocked_protocol("git@github.com:a/b.git") is None
    assert "Protocol not allowed: https" in init_ops.check_remote_url("https://github.com/a/b.git")
    assert init_ops.check_remote_url("git@github.com:a/b.git") is None
    git(setup.alice, "remote", "add", "web", "https://127.0.0.1:1/x.git")
    git(setup.alice, "config", "protocol.https.allow", "always")
    runner = GitRunner()

    async def scenario():
        repo = await open_repo(setup.alice, runner)
        assert "protocol.https.allow" in [s.key for s in repo.programs.settings]
        with pytest.raises(ValueError, match="Protocol not allowed: https"):
            await repo.fetch("web")
        with pytest.raises(GitError) as raised:
            await repo.git("fetch", "web", category=Category.ACTION)
        assert "not allowed" in raised.value.result.stderr

    run(scenario())


def test_environment_is_an_allowlist(monkeypatch):
    """git gets only what it and ssh need from gitcc's environment: HTTP traces,
    proxies, foreign password dialogs, preloaded libraries and anything unknown stay
    out; the ssh-agent, the locale and the user's ssh settings stay. Lazy downloads
    of partial clones are off.
    """
    env = {
        "PATH": "/usr/bin", "HOME": "/home/u", "LC_ALL": "C", "LANG": "C.UTF-8",
        "SSH_AUTH_SOCK": "/run/agent", "GIT_SSH_COMMAND": "ssh -i k",
        "GIT_CURL_VERBOSE": "1", "http_proxy": "http://p:1", "HTTPS_PROXY": "http://p:1",
        "SSH_ASKPASS": "/bin/x", "LD_PRELOAD": "/x.so", "GIT_SSL_CAINFO": "/ca.pem",
        "GIT_LFS_SKIP_SMUDGE": "0", "SOMETHING_NEW": "x",
    }
    assert clean_environment(env) == {
        "PATH": "/usr/bin", "HOME": "/home/u", "LC_ALL": "C", "LANG": "C.UTF-8",
        "SSH_AUTH_SOCK": "/run/agent", "GIT_SSH_COMMAND": "ssh -i k",
    }
    monkeypatch.setenv("GIT_CURL_VERBOSE", "1")
    runner = GitRunner()
    for env in (runner._env_action, runner._env_query):
        assert env["GIT_NO_LAZY_FETCH"] == "1" and "GIT_CURL_VERBOSE" not in env


def test_url_protocol_and_blocked():
    """URLs are classified with git's own rules, so the warning in the remote box and
    the disabled Fetch / Pull / Push match what git would do.
    """
    assert url_protocol("https://github.com/a/b.git") == "https"
    for ssh in ("ssh://git@host/x.git", "git@github.com:a/b.git", "host:x.git",
                "git+ssh://host/x", "ssh+git://host/x"):
        assert url_protocol(ssh) == "ssh", ssh
    for local in ("/mnt/nas/x.git", "~/x.git", "file:///tmp/x.git", "./x"):
        assert url_protocol(local) == "file", local
    assert url_protocol(GIT_URL) == "git" and url_protocol(HTTP_URL) == "http"
    assert url_protocol("ext::sh -c x") == "ext" and url_protocol("fd::0") == "fd"

    for ok in ("https://h/x", "git@h:x", "/mnt/x", None, ""):
        assert blocked_protocol(ok, ()) is None, ok
    assert blocked_protocol(GIT_URL, ()) == "git"
    assert blocked_protocol(GIT_URL, ("git",)) is None
    assert blocked_protocol(HTTP_URL, ("git",)) == "http"
    assert blocked_protocol("ext::sh -c x", ("git",)) == "ext"


def test_git_and_http_remotes_refused_with_plain_message(setup):
    """Existing remotes with git:// or http:// (unencrypted) are refused by fetch,
    pull and push before git runs, with the plain "Protocol not allowed" message.
    Called directly, git refuses them too (the whitelist), and that error gets the
    same explanation; Fetch all remotes is refused before git runs too.
    """
    git(setup.alice, "remote", "add", "daemon", GIT_URL)
    git(setup.alice, "remote", "add", "plain", HTTP_URL)
    runner = GitRunner()

    async def scenario():
        repo = await open_repo(setup.alice, runner)
        for remote, scheme in (("daemon", "git://"), ("plain", "http://")):
            with pytest.raises(ValueError, match=f"Protocol not allowed: {scheme}"):
                await repo.fetch(remote)
            with pytest.raises(ValueError, match="Protocol not allowed"):
                await repo.pull(remote, "main")
            with pytest.raises(ValueError, match="Protocol not allowed"):
                await repo.push("main", remote, "main")
            with pytest.raises(GitError) as raised:
                await runner.run(["fetch", remote], cwd=setup.alice, category=Category.ACTION)
            assert "not allowed" in raised.value.result.stderr
            assert raised.value.explanation.startswith(f"Protocol not allowed: {scheme}")
        with pytest.raises(ValueError, match="Fetch all remotes: daemon: Protocol not allowed"):
            await repo.fetch_all()

    run(scenario())


def test_git_protocol_opt_in_reaches_git(setup):
    """With security.extra_protocols = ["git"], a git:// remote is no longer refused:
    git really tries to connect (and fails here only because nothing listens).
    """
    git(setup.alice, "remote", "add", "daemon", GIT_URL)
    assert "Protocol not allowed: git://" in init_ops.check_remote_url(GIT_URL)
    allow_git_protocol()

    async def scenario():
        repo = await open_repo(setup.alice)
        with pytest.raises(GitError) as raised:
            await repo.fetch("daemon")
        assert "not allowed" not in raised.value.result.stderr

    run(scenario())
    assert init_ops.check_remote_url(GIT_URL) is None


def test_blocked_remote_in_ui_logic():
    """Fetch / Pull are disabled and Push is blocked for a remote whose URL uses a
    refused transport, with the explanation instead of a raw git error.
    """
    daemon = RemoteInfo("origin", GIT_URL, ())
    assert "git://" in blocked_remote(state(remotes=(daemon,)), "origin")
    assert blocked_remote(state(), "origin") is None
    assert blocked_remote(None, "origin") is None
    plan = plan_push(state(remotes=(daemon,)))
    assert plan.blocked and "Protocol not allowed: git://" in plan.blocked
    nas = RemoteInfo("origin", "/mnt/nas/p.git", (HTTP_URL,))
    assert "http://" in plan_push(state(remotes=(nas,))).blocked
    assert plan_push(state()).with_urls((GIT_URL,)).blocked
    assert plan_push(state()).with_urls(("/mnt/nas/p.git",)).blocked is None


# -- credentials in URLs ------------------------------------------------------------


def test_credentials_in_typed_urls_refused():
    """git stores a remote URL verbatim in .git/config: a password or an https token
    in it would travel with every copy of the repository. SSH user names are fine.
    """
    for bad in ("https://user:pw@h/r.git", "https://token@h/r.git", "ssh://u:pw@h/r.git",
                "u:pw@host:r.git"):
        problem = init_ops.check_remote_url(bad)
        assert problem is not None and "credential helper" in problem, bad
        assert has_credentials(bad), bad
    for ok in ("ssh://git@h/r.git", "git@h:r.git", "/mnt/nas/git/r.git", "https://h/r.git",
               "ssh://git@host:22/x.git", "/mnt/a@b/r.git"):
        assert init_ops.check_remote_url(ok) is None, ok
        assert credentials_problem(ok) is None, ok


def test_credentials_refused_in_git_layer(setup):
    """add_remote() and ls_remote() refuse URLs with credentials themselves, so no
    caller can store a token in .git/config by skipping the form.
    """
    runner = GitRunner()
    commands = started_commands(runner)
    with pytest.raises(ValueError, match="credential"):
        run(init_ops.ls_remote(runner, "https://token@127.0.0.1:1/x.git"))

    async def scenario():
        repo = await open_repo(setup.alice, runner)
        with pytest.raises(ValueError, match="credential"):
            await repo.add_remote("leak", "https://user:secret@127.0.0.1:1/x.git")

    run(scenario())
    assert not any(c[:1] == ["ls-remote"] or c[:2] == ["remote", "add"] for c in commands)
    assert "secret" not in (setup.alice / ".git/config").read_text()


def test_redact_password_containing_at():
    """git accepts "https://u:p@ss@host/": the user-info runs to the last '@'. No
    part of such a password may stay visible in the console or the history.
    """
    assert redact("https://u:p@ss@host/r.git") == "https://***@host/r.git"
    assert (redact("fatal: 'https://u:p@ss@host/r.git/' not found")
            == "fatal: 'https://***@host/r.git/' not found")
    assert redact("ssh://me:p@ss@host/x.git") == "ssh://me:***@host/x.git"
    assert redact("https://host/a@b") == "https://host/a@b"  # '@' in the path only


# -- sensitive files warning ----------------------------------------------------------


def test_sensitive_files_matching():
    """Only untracked files under the staged folder are checked, by name or path,
    case-insensitively; "Stage without these" stages every other change there.
    """
    changes = [
        FileChange(".env", "?", "?", "untracked"),
        FileChange("src/a.py", "?", "?", "untracked"),
        FileChange("src/keys/ID_RSA", "?", "?", "untracked"),
        FileChange("src/old.pem", ".", "M", "ordinary"),  # tracked: already in history
        FileChange("docs/x.md", ".", "M", "ordinary"),
    ]
    patterns = config.DEFAULTS["safety.sensitive_patterns"]
    assert sensitive_files(changes, ["."], patterns) == [".env", "src/keys/ID_RSA"]
    assert sensitive_files(changes, ["src/"], patterns) == ["src/keys/ID_RSA"]
    assert sensitive_files(changes, ["docs/"], patterns) == []
    assert stage_candidates(changes, ["src/"], ["src/keys/ID_RSA"]) == ["src/a.py", "src/old.pem"]


def test_stage_without_sensitive_files(setup):
    """A folder with .env and source files: the warning finds .env, and "Stage
    without these" stages every other file through the pathspec file, also names
    with spaces, a newline and a leading "-", and never .env.
    """
    alice = setup.alice
    names = ["src/a.py", "src/with space.py", "src/-dash.py", "src/new\nline.py"]
    for name in [".env", *names]:
        (alice / name).parent.mkdir(parents=True, exist_ok=True)
        (alice / name).write_text("x\n")

    async def scenario():
        repo = await open_repo(alice)
        changes = repo.state.status.changes
        risky = sensitive_files(changes, ["."], config.current()["safety.sensitive_patterns"])
        assert risky == [".env"]
        await repo.stage_listed(stage_candidates(changes, ["."], risky))

    run(scenario())
    staged = set(git(alice, "diff", "--cached", "--name-only", "-z").split("\0")) - {""}
    assert staged == set(names)


# -- core.fsmonitor programs ----------------------------------------------------------


def test_fsmonitor_program_never_runs(setup, tmp_path):
    """A core.fsmonitor naming a program (e.g. in the .git/config of a repository
    someone else prepared) would run on every status, i.e. on every refresh. gitcc
    turns it off for its own commands, without showing that in the console.
    """
    marker = tmp_path / "fsmonitor-ran"
    script = tmp_path / "hook.sh"
    script.write_text(f'#!/bin/sh\necho ran >> "{marker}"\nexit 1\n')
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    git(setup.alice, "config", "core.fsmonitor", str(script))
    (setup.alice / "README.md").write_text("changed\n")
    git(setup.alice, "status")  # the setup really runs it for a plain status
    assert marker.exists()
    marker.unlink()
    runner = GitRunner()
    commands = started_commands(runner)

    async def scenario():
        repo = await open_repo(setup.alice, runner)
        assert any(c.path == "README.md" for c in repo.state.status.changes)
        await repo.diff(["README.md"], [])
        await repo.stage(["README.md"])

    run(scenario())
    assert not marker.exists()
    assert not any("core.fsmonitor=false" in " ".join(c) for c in commands)


def test_fsmonitor_boolean_is_kept(setup):
    """core.fsmonitor unset or a boolean (git's built-in daemon) is left as it is:
    only a program path is turned off.
    """
    async def scenario():
        repo = await open_repo(setup.alice)
        assert repo._fsmonitor_off is False
        git(setup.alice, "config", "core.fsmonitor", "false")
        await repo.refresh()
        assert repo._fsmonitor_off is False
        git(setup.alice, "config", "core.fsmonitor", "/some/program")
        await repo.refresh()
        assert repo._fsmonitor_off is True

    run(scenario())


# -- data-flow guarantee: source scans ------------------------------------------------

_NETWORK_IMPORT = re.compile(
    r"^\s*(?:import|from)\s+(?:socket|ssl|http|urllib|ftplib|smtplib|requests|httpx|aiohttp)\b",
    re.MULTILINE)
# Also GLib/GTK ways to reach the network or other programs without importing a
# network library: GVFS URIs (http, sftp, smb), name resolution, proxies, D-Bus,
# handing a URI to the desktop, and dynamic imports that would hide an import.
_NETWORK_GI = re.compile(
    r"Gio\.Socket|\bSoup\b|\bWebKit\b|new_for_uri|new_for_commandline_arg|\bparse_name\b"
    r"|Gio\.Resolver|Gio\.NetworkMonitor"
    r"|Gio\.Proxy|Gio\.Tls|Gio\.DBus|UriLauncher|launch_default_for_uri|launch_uris|show_uri"
    r"|\bctypes\b|\bimportlib\b|__import__|\beval\(|\bexec\(")
_PROCESS = re.compile(
    r"\bsubprocess\b|create_subprocess_|\bos\.(?:system|popen|exec\w*|spawn\w*|posix_spawn\w*|fork\w*)\b"
    r"|\bfrom\s+os\s+import\b|GLib\.spawn|\bspawn_(?:async|sync|command_line)"
    r"|\bAppInfo\b|DesktopAppInfo|Gio\.Subprocess|\bpty\b|\bmultiprocessing\b")
_PROCESS_ALLOWED = {"git/runner.py", "selfcheck.py", "system.py"}


def _sources() -> list[tuple[str, str]]:
    files = sorted(SRC.rglob("*.py"))
    assert files, SRC
    return [(f.relative_to(SRC).as_posix(), f.read_text(encoding="utf-8")) for f in files]


def test_no_network_library():
    """Only git talks to the network: no module of gitcc imports a network library,
    or uses GLib/GTK APIs that reach the network or other programs (GVFS URIs,
    D-Bus, URI launchers), or dynamic imports (CLAUDE.md §3, data-flow guarantee).
    """
    offenders = [name for name, text in _sources()
                 if _NETWORK_IMPORT.search(text) or _NETWORK_GI.search(text)]
    assert offenders == []


def test_source_scans_catch_indirect_ways():
    """The scans also catch the less obvious ways to start a program or reach the
    network: GLib's spawn functions, desktop application launchers, forkpty, names
    imported from os, GIO file names that accept URIs (GVFS), eval/exec; and they do
    not flag gitcc's own names (parse_name_status, create_subprocess_exec).
    """
    for text in ("GLib.spawn_async(argv)", "spawn_command_line_async('x')", "Gio.AppInfo.create_from_commandline",
                 "Gio.DesktopAppInfo.new('x')", "os.forkpty()", "from os import system"):
        assert _PROCESS.search(text), text
    for text in ("Gio.File.new_for_commandline_arg(a)", "Gio.File.parse_name(a)", "eval(code)", "exec(code)"):
        assert _NETWORK_GI.search(text), text
    assert not _NETWORK_GI.search("parsers.parse_name_status(out)")
    assert not _NETWORK_GI.search("asyncio.create_subprocess_exec(*argv)")


def test_processes_only_in_runner_selfcheck_and_platform_layer():
    """Only the git runner, the startup self-check (git --version) and the platform
    layer start processes, so every git call goes through the runner's rules.
    """
    offenders = [name for name, text in _sources()
                 if name not in _PROCESS_ALLOWED and _PROCESS.search(text)]
    assert offenders == []


# -- data-flow guarantee: push --------------------------------------------------------


def test_push_args_always_explicit():
    """Every push names the remote and a full refspec, after --end-of-options, so
    push.default, remote.pushDefault, pushRemote and remote.<name>.push never choose
    what goes where.
    """
    for upstream in (False, True):
        args = push_args("feature", "origin", "main", upstream)
        assert args[0] == "push"
        assert args[-3:] == ["--end-of-options", "origin", "refs/heads/feature:refs/heads/main"]
        assert "--no-follow-tags" in args and "--no-recurse-submodules" in args
        assert "--force" not in args and "-f" not in args


def test_push_sends_only_the_shown_branch(setup):
    """Whatever git's push settings say (push.default=matching, a remote.origin.push
    refspec for every branch, branch.main.pushRemote, remote.pushDefault,
    push.followTags), a push of main sends main to origin: no other branch, no tag,
    nothing to another remote. The command really run has the explicit remote and
    refspec.
    """
    alice = setup.alice
    other = alice.parent / "other.git"
    git(alice.parent, "init", "-q", "--bare", str(other))
    git(alice, "remote", "add", "other", "--", str(other))
    git(alice, "branch", "side")
    git(alice, "push", "-q", "origin", "side")  # so "matching" would push it
    commit_file(alice, "a.txt", "a\n", "On main")
    git(alice, "switch", "-q", "side")
    commit_file(alice, "s.txt", "s\n", "On side")
    git(alice, "switch", "-q", "main")
    git(alice, "tag", "-a", "-m", "Release", "v1")
    for key, value in (("push.default", "matching"), ("push.followTags", "true"),
                       ("remote.origin.push", "refs/heads/*:refs/heads/*"),
                       ("branch.main.pushRemote", "other"), ("remote.pushDefault", "other")):
        git(alice, "config", key, value)
    side_before = git(setup.remote, "rev-parse", "side")
    runner = GitRunner()
    commands = started_commands(runner)

    async def scenario():
        repo = await open_repo(alice, runner)
        await repo.push("main", "origin", "main")

    run(scenario())
    assert git(setup.remote, "log", "-1", "--format=%s", "main").strip() == "On main"
    assert git(setup.remote, "rev-parse", "side") == side_before
    assert git(setup.remote, "tag", "--list").strip() == ""
    assert git(other, "for-each-ref").strip() == ""
    pushes = [c for c in commands if c[:1] == ["push"]]
    assert pushes == [push_args("main", "origin", "main", False)]


def test_push_aborted_when_push_urls_changed(setup, tmp_path):
    """The push URLs are read again right before pushing: if they differ from what
    the Push page showed (here changed "in a terminal" meanwhile), nothing is pushed
    anywhere and the error carries the new list.
    """
    elsewhere = tmp_path / "elsewhere.git"
    git(tmp_path, "init", "-q", "--bare", str(elsewhere))
    commit_file(setup.alice, "a.txt", "a\n", "Alice's change")
    before = git(setup.remote, "rev-parse", "main")

    async def scenario():
        repo = await open_repo(setup.alice)
        shown = await repo.push_urls("origin")
        assert shown == (str(setup.remote),)
        git(setup.alice, "remote", "set-url", "--push", "origin", str(elsewhere))
        with pytest.raises(PushChangedError) as raised:
            await repo.push("main", "origin", "main", expected_urls=shown)
        assert raised.value.urls == (str(elsewhere),)

    run(scenario())
    assert git(setup.remote, "rev-parse", "main") == before
    assert git(elsewhere, "for-each-ref").strip() == ""


def test_push_aborted_when_only_a_hidden_part_of_the_url_changed(setup):
    """The URLs shown are redacted, so a change only in a hidden part (here the
    password of an ssh URL) looks the same on screen: the push compares a
    fingerprint of the URLs as git has them too (review 2026-12-16, low), and
    nothing is pushed. The fingerprint carries none of the hidden text. The
    server is never contacted (127.0.0.1:1)."""
    async def scenario():
        repo = await open_repo(setup.alice)
        git(setup.alice, "remote", "set-url", "--push", "origin", "ssh://me:first@127.0.0.1:1/p.git")
        shown, key = await repo.push_urls_and_key("origin")
        git(setup.alice, "remote", "set-url", "--push", "origin", "ssh://me:second@127.0.0.1:1/p.git")
        assert await repo.push_urls("origin") == shown  # the screen cannot tell them apart
        with pytest.raises(PushChangedError) as raised:
            await repo.push("main", "origin", "main", expected_urls=shown, expected_urls_key=key)
        assert raised.value.urls == shown and raised.value.urls_key not in (None, key)
        assert "first" not in key and "second" not in raised.value.urls_key

    run(scenario())


def test_push_url_fingerprint_travels_with_the_plan():
    """The Push pages read the URLs with their fingerprint and the plan carries it
    to the push (single and group), and Delete local and remote compares it too."""
    assert plan_push(state()).with_urls(("/mnt/nas/p.git",), "k").urls_key == "k"
    sources = dict(_sources())
    assert "repo.push_urls_and_key(plan.remote)" in sources["widgets/push_page.py"]
    assert "repo.push_urls_and_key(plan.remote)" in sources["git/group_push.py"]
    assert "expected_urls_key=plan.urls_key" in sources["win/push.py"]
    assert "expected_urls_key=plan.urls_key" in sources["git/group_repo.py"]
    assert "key != plan.push_urls_key" in sources["git/repo.py"]


def test_push_aborted_when_branch_moved(setup):
    """Only the commits the Push page listed go out: if the branch got a new commit
    after the list was made (e.g. from a terminal), the push does not run.
    """
    commit_file(setup.alice, "a.txt", "a\n", "Shown")
    before = git(setup.remote, "rev-parse", "main")

    async def scenario():
        repo = await open_repo(setup.alice)
        outgoing = await repo.outgoing("main", "origin", "origin/main")
        assert [c.summary for c in outgoing.commits] == ["Shown"]
        commit_file(setup.alice, "b.txt", "b\n", "Not shown")
        with pytest.raises(PushChangedError):
            await repo.push("main", "origin", "main", expected_tip=outgoing.tip)
        assert git(setup.remote, "rev-parse", "main") == before
        fresh = await repo.outgoing("main", "origin", "origin/main")
        await repo.push("main", "origin", "main", expected_urls=await repo.push_urls("origin"),
                        expected_tip=fresh.tip)

    run(scenario())
    assert git(setup.remote, "log", "-1", "--format=%s", "main").strip() == "Not shown"


def test_push_urls_show_insteadof_rewrites(setup, tmp_path):
    """The Push page shows the URL git really uses: a pushInsteadOf rewrite in the
    user's config is applied (git remote get-url --push --all).
    """
    mirror = tmp_path / "mirror.git"
    git(tmp_path, "clone", "-q", "--bare", str(setup.remote), str(mirror))
    git(setup.alice, "config", f"url.{mirror}.pushInsteadOf", str(setup.remote))

    async def scenario():
        repo = await open_repo(setup.alice)
        assert await repo.push_urls("origin") == (str(mirror),)

    run(scenario())
