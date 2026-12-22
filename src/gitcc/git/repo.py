"""Repo facade: high-level async operations and atomic state refresh. See CLAUDE.md §6.

Widgets never call git directly: they call methods here and observe the
`state-changed` signal. A refresh gathers everything in parallel and publishes one
consistent RepoState.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import tempfile
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from gi.repository import GObject

from gitcc import config, datadir

from . import modules, overview, parsers
from .branches import (
    COPY_FORMAT,
    FULL_ID,
    author_env,
    cherry_pick_args,
    copy_message,
    parse_copy_source,
    delete_args,
    delete_refused,
    new_branch_args,
    pair_equivalents,
    patch_key,
    remote_delete_refused,
)
from .discard import DiscardPlan, clean_args, restore_args
from .file_versions import (
    DISK,
    HEAD,
    LOCAL,
    REMOTE,
    FileHistory,
    FileVersion,
    FileVersions,
    HistoryEntry,
    UseVersionPlan,
    parse_ls_tree_blob,
    use_version_loss,
)
from .ignore import ignore_scope
from .init_ops import check_identity, check_remote_name, check_remote_url
from .merge import Strategy, default_merge_message, merge_args, merge_blocked, overwrite_refused
from .models import (
    BranchComparison,
    Category,
    ChangeSet,
    CherryPickProgress,
    CommitInfo,
    CommitsBetween,
    CompareCommit,
    CopyPreview,
    DeletePlan,
    FileContent,
    IGNORED_SHARED,
    FileChange,
    Identity,
    LogEntry,
    MergeOutcome,
    MergePreview,
    Operation,
    Outgoing,
    OverwritePlan,
    RepoState,
)
from .push_plan import delete_remote_args, push_args
from .runner import GitError, GitRunner, redact
from .sync import fetch_all_args, fetch_args
from .trust import (
    UNKNOWN,
    action_block_message,
    hooks_folder,
    hooks_off_env,
    include_digests,
    lfs_settings,
    list_hooks,
    network_block_message,
    neutralizing_env,
    program_settings,
    repo_programs,
    unknown_settings,
    worktree_includes,
    worktree_programs,
    worktree_sources,
)
from .urls import blocked_message, blocked_protocol

A = Category.ACTION
# Repo.git(author=): the only variables a command may get on top of gitcc's own.
AUTHOR_KEYS = frozenset({"GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_AUTHOR_DATE"})

# Diff pane limits for untracked files (a folder can contain thousands of them).
MAX_UNTRACKED_DIFFS = 50
MAX_UNTRACKED_BYTES = 1024 * 1024

# The Push page lists at most this many outgoing commits.
MAX_OUTGOING = 1000

# The Branches page shows this many commits of the shared history at first; "Show
# more" asks for more (Repo.compare's `common`).
COMMON_HISTORY = 20
# The shared history is read at least down to the oldest own commit of either side
# (M25: one list by time, no own commit below an unread gap), up to this many.
COMMON_HISTORY_MAX = 500
# "=" commits paired by their patches (M25) only up to this many per side.
MAX_PAIRED = 100
# Files page, History (M26): at most this many commits of one file.
MAX_HISTORY = 500

# Commit page, Ignored filter: an ignored folder with more files than this is one
# entry ("node_modules/ · 48210 files"), not one row per file.
IGNORED_FOLDER_LIMIT = 5000

# Repository page (M35): distances read at the same time, and remembered at most.
DISTANCE_JOBS = 4
DISTANCE_CACHE_MAX = 20_000
# git's prepared merge message (Repo.merge_message): larger is not a message.
MERGE_MSG_MAX = 64 * 1024

_OBJECT_ID = re.compile(r"[0-9a-f]{4,64}")

# On every diff: no user-configured external program (diff.external, textconv
# filters from .gitattributes) ever runs to render or list a diff (CLAUDE.md §3).
NO_EXTERNAL = ("--no-ext-diff", "--no-textconv")

# On status and on diffs that look at the work tree: without it git starts a
# `git status` inside every populated submodule, which reads the submodule's own
# configuration (filters, core.fsmonitor) that the trust check does not cover.
# Submodules are out of scope (CLAUDE.md §1).
NO_SUBMODULES = "--ignore-submodules=all"

# Files in the git dir that reveal an operation in progress (CLAUDE.md §4.10).
_OPERATION_MARKERS = (
    ("rebase-merge", Operation.REBASE),
    ("rebase-apply", Operation.REBASE),
    ("MERGE_HEAD", Operation.MERGE),
    ("CHERRY_PICK_HEAD", Operation.CHERRY_PICK),
    ("REVERT_HEAD", Operation.REVERT),
    ("BISECT_LOG", Operation.BISECT),
)


class NotARepositoryError(Exception):
    pass


class NotFastForwardError(Exception):
    """Pull refused: the local and the remote branch have diverged (CLAUDE.md §4.7).

    Nothing was merged; the UI offers the Branches page (Merge) with `target` as source.
    """

    def __init__(self, target: str):
        self.target = target
        super().__init__(f"Your branch and {target} have diverged: they cannot be fast-forwarded")


class WorktreeMovedError(ValueError):
    """The repository's work tree is no longer the folder gitcc opened (core.worktree
    changed, e.g. through an included configuration file): nothing was run, the
    window closes the repository (CLAUDE.md §4.10)."""


class PushChangedError(ValueError):
    """The push was not run: where it would go (`urls`) or what it would send changed
    since the Push page showed it (CLAUDE.md §3, data-flow guarantee)."""

    def __init__(self, message: str, urls: tuple[str, ...] = (), urls_key: str | None = None):
        self.urls = urls  # the push URLs as they are now (redacted), if they changed
        self.urls_key = urls_key  # and their fingerprint (push_urls_key)
        super().__init__(message)


def push_urls_key(urls: tuple[str, ...]) -> str:
    """A fingerprint of push URLs as git has them, the parts that are shown redacted
    included: the URLs shown are redacted, so comparing only them would miss a change
    in a hidden part (a user name or token; review 2026-12-16, low). Kept in memory
    with the plan, never shown or stored."""
    return hashlib.sha256("\0".join(urls).encode("utf-8", "surrogateescape")).hexdigest()


def _default_compare_ref(header, remotes, names: set[str]) -> str | None:
    """The upstream; without one, <remote>/<same name> if it exists (origin first)."""
    if header.upstream in names:
        return header.upstream
    if header.head is None:
        return None
    order = sorted((r.name for r in remotes), key=lambda name: name != "origin")
    return next((f"{n}/{header.head}" for n in order if f"{n}/{header.head}" in names), None)


def default_remote(header, remotes, compare_ref: str | None) -> str | None:
    """The remote selected by default: the compare ref's, else the upstream's, else
    `repositories.default_remote` (origin), else the first remote, else None."""
    names = [r.name for r in remotes]
    for candidate in (compare_ref, header.upstream):
        remote = next((n for n in names if candidate and candidate.startswith(f"{n}/")), None)
        if remote is not None:
            return remote
    preferred = config.current()["repositories.default_remote"]
    if preferred in names:
        return preferred
    return names[0] if names else None


def remote_ref(name: str) -> str:
    """"origin/main" -> "refs/remotes/origin/main". Always the full name: git resolves
    a short "origin/main" to a tag or a local branch of that name first (a branch
    created by mistake with `git checkout -b origin/main`, a tag fetched from another
    remote), and the Push page, Pull and the ahead/behind counts would then compare
    with the wrong commit."""
    return f"refs/remotes/{name}"


@contextmanager
def _private_tmp(prefix: str, data: bytes) -> Iterator[str]:
    """A temp file holding `data` in the data folder (private, CLAUDE.md §3 "Local
    files"), deleted afterwards: commit messages and lists of paths never go on the
    command line."""
    fd, tmp = tempfile.mkstemp(prefix=prefix, suffix=".txt", dir=datadir.temp_folder())
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        yield tmp
    finally:
        Path(tmp).unlink(missing_ok=True)


def _own_git_dir(root: Path) -> Path | None:
    """The git directory that `root/.git` names: the folder itself, or the target of
    a ".git" file ("gitdir: ..." of linked worktrees and submodules). None when
    there is none, e.g. a work tree set elsewhere with core.worktree."""
    dot_git = root / ".git"
    try:
        if dot_git.is_dir():
            return dot_git.resolve()
        if dot_git.is_file():
            first = dot_git.read_text("utf-8", "replace").splitlines()[:1]
            if first and first[0].startswith("gitdir:"):
                return (root / first[0][len("gitdir:"):].strip()).resolve()
    except OSError:
        pass
    return None


class Repo(GObject.Object):
    __gsignals__ = {
        "state-changed": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        # (message) a background refresh failed, e.g. the folder was deleted
        "refresh-failed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # (message) something changed outside the app that the user should know about
        "notice": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self, runner: GitRunner, root: Path, git_common_dir: Path, paths: dict[str, Path],
                 worktree_elsewhere: Path | None = None):
        super().__init__()
        self.runner = runner
        self.root = root
        self.git_common_dir = git_common_dir
        # The folder the user opened, when the work tree is somewhere else
        # (core.worktree): the window asks before opening (CLAUDE.md §4.10).
        self.worktree_elsewhere = worktree_elsewhere
        self._paths = paths  # name -> absolute path of FETCH_HEAD, MERGE_HEAD, ...
        self.state: RepoState | None = None
        self.compare_ref: str | None = None  # remote branch chosen in the branch bar
        self._compare_head: str | None = None  # local branch compare_ref was chosen for
        # The selected remote (RepoState.selected_remote): one choice for every page.
        self.selected_remote: str | None = None
        self._refreshing = False
        self._refresh_again = False
        self._refresh_task: asyncio.Task | None = None
        self._empty_tree: str | None = None
        # core.fsmonitor naming a program: git would run it on every status, i.e. on
        # every refresh, also for a repository someone else prepared. Off until the
        # first refresh has checked (CLAUDE.md §3); git's built-in daemon (true) stays.
        self._fsmonitor_off = True
        # Programs named by the repository's own configuration, and its hooks
        # (trust.py, CLAUDE.md §3): turned off unless the user trusted exactly
        # these (`trusted_fingerprint`, set by the window from settings.json).
        # Unknown until the first check: nothing is trusted before it.
        self.programs = UNKNOWN
        self.trusted_fingerprint: str | None = None
        # Hooks run only when the user turned them on for this repository, for
        # exactly the hooks (and Git LFS servers) seen then: the hooks fingerprint,
        # set by the window from settings.json (CLAUDE.md §3, "Hooks").
        self.enabled_hooks: str | None = None
        # Set when a check found that git now works on another folder than `root`
        # (_check_worktree): from then on every command is refused.
        self.worktree_moved: str | None = None
        # Repository page (M35): ahead/behind by pair of commit ids; commits never
        # change, so an entry never goes stale (only grows: cleared past a size).
        self._distances: dict[tuple[str, str], tuple[int, int]] = {}
        # The Repository page's modules (M36): trees and their findings never change.
        self._trees: dict[str, tuple[modules.Entry, ...]] = {}
        self._modules: dict[str, frozenset[str]] = {}

    # -- opening ------------------------------------------------------------

    @classmethod
    async def open(cls, runner: GitRunner, path: str | os.PathLike) -> Repo:
        path = Path(path).expanduser()
        if not path.is_dir():
            raise NotARepositoryError(f"Folder not found: {path}")
        names = ["FETCH_HEAD", "info/exclude", "sequencer/todo", "info/grafts", "MERGE_MSG",
                 *(name for name, _ in _OPERATION_MARKERS)]
        args = ["rev-parse", "--is-bare-repository", "--show-toplevel", "--git-common-dir",
                "--absolute-git-dir"]
        for name in names:
            args += ["--git-path", name]
        result = await runner.run(args, cwd=path, check=False)
        lines = result.text.splitlines()
        # In a bare repository git prints "true" and then fails on --show-toplevel.
        if lines[:1] == ["true"]:
            raise NotARepositoryError(f"{path} is a bare repository: there is nothing to commit in it")
        if result.returncode != 0 or len(lines) < 4 + len(names):
            raise NotARepositoryError(f"Not a Git repository: {path}")
        root = Path(lines[1])
        common = (path / lines[2]).resolve()
        git_dir = Path(lines[3])
        paths = {name: (path / p).resolve() for name, p in zip(names, lines[4:])}
        elsewhere = None if _own_git_dir(root) == git_dir.resolve() else path
        return cls(runner, root, common, paths, elsewhere)

    # -- helpers ------------------------------------------------------------

    @property
    def programs_trusted(self) -> bool:
        """The repository's own programs may run: the configuration was read, and it
        names none, or the user trusted exactly these."""
        programs = self.programs
        return programs.known and (programs.empty or programs.fingerprint == self.trusted_fingerprint)

    @property
    def hooks_enabled(self) -> bool:
        """Hooks may run: the user turned them on for exactly the hooks there are
        now, and the repository's programs are trusted (an untrusted repository
        runs no hook)."""
        return (self.programs_trusted and self.enabled_hooks is not None
                and self.enabled_hooks == self.programs.hooks_fingerprint)

    async def git(self, *args: str, category: Category = Category.QUERY, check: bool = True,
                  author: Mapping[str, str] | None = None, **options):
        """`options` go to GitRunner.run (e.g. literal_pathspecs). An action is
        refused while the repository's untrusted configuration has settings gitcc
        cannot turn off, or could not be read (trust.action_block_message).
        `author`: only GIT_AUTHOR_NAME / _EMAIL / _DATE, for a commit-tree that keeps
        a copied commit's author (M38, as `git cherry-pick` does); added to the
        neutralizing environment, never replacing any of it."""
        self._refuse_moved()
        hidden =("-c", "core.fsmonitor=false") if self._fsmonitor_off else ()
        # Through the environment, not `-c` (see trust.py): a key may contain '='.
        env = None
        if category is A and not self.programs_trusted:
            reason = action_block_message(self.programs, args[0] if args else None)
            if reason is not None:
                raise ValueError(reason)
        if not self.programs_trusted:
            env = neutralizing_env(self.programs)  # hooks off too
        elif not self.hooks_enabled:
            env = hooks_off_env()  # also Git LFS's network
        if author:
            if set(author) - AUTHOR_KEYS:
                raise ValueError(f"Not an author setting: {', '.join(sorted(set(author) - AUTHOR_KEYS))}")
            env = {**author, **(env or {})}  # the neutral values always win
        return await self.runner.run(list(args), cwd=self.root, category=category, check=check,
                                     hidden_config=hidden, extra_env=env, **options)

    async def _action(self, *args: str, **options):
        """Run one action command, then refresh, also when it fails."""
        try:
            return await self.git(*args, category=A, **options)
        finally:
            self.request_refresh()

    @staticmethod
    def _check_oid(oid: str) -> None:
        """A full commit id, as git printed it (ids from the UI are never short)."""
        if not FULL_ID.fullmatch(oid):
            raise ValueError(f"Not a full commit id: {oid}")

    @staticmethod
    def _check_short_oid(oid: str) -> None:
        if not _OBJECT_ID.fullmatch(oid):
            raise ValueError(f"Not a commit id: {oid}")

    async def _head_oid(self) -> str:
        """Full id of the current commit."""
        return (await self.git("rev-parse", "--verify", "HEAD^{commit}")).text.strip()

    async def _commit_of(self, ref: str, missing_ok: bool = False) -> str | None:
        """Full id of the commit the full ref `ref` points to; with `missing_ok`, None
        when there is none (else GitError)."""
        quiet = ("-q",) if missing_ok else ()
        result = await self.git("rev-parse", *quiet, "--verify", "--end-of-options", f"{ref}^{{commit}}",
                                check=not missing_ok)
        return result.text.strip() if result.returncode == 0 else None

    async def _remote_names(self) -> list[str]:
        return (await self.git("remote")).text.splitlines()  # one name per line

    async def _log_capped(self, *revs: str, topo: bool = False) -> tuple[tuple[LogEntry, ...], bool]:
        """At most MAX_OUTGOING commits of `revs` (git log arguments), and whether
        there were more."""
        order = ("--topo-order",) if topo else ()
        result = await self.git("log", "-z", *order, f"--format={parsers.LOG_FORMAT}",
                                f"--max-count={MAX_OUTGOING + 1}", *revs, "--")
        entries = parsers.parse_log(result.stdout)
        return entries[:MAX_OUTGOING], len(entries) > MAX_OUTGOING

    async def _recheck(self) -> None:
        """Read the fsmonitor setting and the repository's programs again right
        before a command that runs them (commit, staging, switch, merge, network):
        an included configuration file in the work tree may have changed since the
        last refresh (e.g. by a pull)."""
        await asyncio.gather(self._check_worktree(), self._check_fsmonitor(), self._check_programs())
        self._refuse_moved()

    async def _check_worktree(self) -> None:
        """The work tree is still `root`. Opening asks when it is set elsewhere
        (core.worktree); a later change, e.g. through a configuration file of the work
        tree that a pull changed, would make git list, stage and commit the files of
        another folder (the home folder), so every command is refused from then on.
        Reading it runs nothing."""
        if not self.root.is_dir():
            return  # deleted or unmounted: "Repository not found" (window)
        result = await self.runner.run(["rev-parse", "--show-toplevel"], cwd=self.root, check=False)
        now = result.text.strip()
        if result.returncode != 0 or Path(now) != self.root:
            self.worktree_moved = now or "(none)"

    def _refuse_moved(self) -> None:
        if self.worktree_moved is not None:
            raise WorktreeMovedError(
                f"This repository's configuration now points Git to the files of another folder "
                f"({self.worktree_moved}) instead of {self.root}. gitcc ran nothing there and "
                "closed the repository. Check core.worktree and the included configuration files "
                "in a terminal before opening it again.")

    async def _refuse_untrusted_network(self) -> None:
        """Fetch, pull and push are refused while the repository's own configuration
        sets an https certificate authority or proxy that the user has not trusted,
        or could not be read (trust.py)."""
        await self._recheck()
        if not self.programs_trusted:
            message = network_block_message(self.programs)
            if message:
                raise ValueError(message)

    async def _check_fsmonitor(self) -> None:
        """Keep core.fsmonitor only when it is a boolean (git's built-in daemon, or
        off). A program path is not a boolean: `--type=bool` fails on it, and it is
        disabled for gitcc's commands. Reading the setting runs nothing."""
        self._fsmonitor_off = True
        result = await self.runner.run(["config", "--type=bool", "--get", "core.fsmonitor"],
                                       cwd=self.root, check=False)
        # 0: true/false; 1: not set; anything else (128): not a boolean, i.e. a program.
        self._fsmonitor_off = result.returncode not in (0, 1)

    async def _check_programs(self) -> None:
        """Read which programs the repository's own configuration names, and its
        executable hooks (trust.py). Reading the configuration runs nothing."""
        result, files = await asyncio.gather(
            self.runner.run(["config", "--list", "--show-scope", "-z"], cwd=self.root, check=False),
            self._lfs_config_files(),
        )
        hooks_were_on = self.hooks_enabled
        if result.returncode != 0:
            self.programs = UNKNOWN  # nothing is trusted, hooks stay off, no network
        else:
            entries = parsers.parse_config_list(result.stdout)
            folder = hooks_folder(entries, self.root, self.git_common_dir / "hooks")
            sources = worktree_sources(entries, self.root, self.git_common_dir, folder)
            includes = worktree_includes(entries, self.root, self.git_common_dir)
            settings, unknown = program_settings(entries), unknown_settings(entries)
            self.programs = repo_programs(
                settings, list_hooks(folder), sources, unknown,
                lfs_settings(entries), files, includes=tuple(s for s, _path in includes),
                include_files=include_digests(path for _s, path in includes),
                worktree_programs=worktree_programs((*settings, *unknown), self.root, self.git_common_dir))
        if hooks_were_on and not self.hooks_enabled:
            self.emit("notice", "The hooks or Git LFS servers of this repository changed: gitcc "
                                "turned them off. Check them, then turn them on again with "
                                "\"Hooks and LFS\" in the console bar.")

    async def _lfs_config_files(self) -> tuple[tuple[str, str], ...]:
        """.lfsconfig decides where Git LFS (its pre-push hook) sends file contents. It
        is a file of the work tree, so a pull can change it: its content is part of
        the hooks choice (trust.py). Git LFS reads it from the work tree, else from
        the index, else from HEAD; so does this. Reading it runs nothing."""
        try:
            data = (self.root / ".lfsconfig").read_bytes()
            return ((".lfsconfig", hashlib.sha256(data).hexdigest()),)
        except FileNotFoundError:
            pass
        except OSError:
            return ((".lfsconfig", "unreadable"),)
        for rev, label in ((":.lfsconfig", ".lfsconfig (staged)"), ("HEAD:.lfsconfig", ".lfsconfig (last commit)")):
            # Reading the index starts a core.fsmonitor program: always off here, as
            # this runs alongside the fsmonitor check and cannot wait for it.
            result = await self.runner.run(["rev-parse", "-q", "--verify", rev], cwd=self.root, check=False,
                                           hidden_config=("-c", "core.fsmonitor=false"))
            if result.returncode == 0:
                return ((label, result.text.strip()),)
        return ()

    @property
    def name(self) -> str:
        return self.root.name

    @property
    def exclude_path(self) -> Path:
        """`.git/info/exclude`: ignore rules only for this clone, never committed."""
        return self._paths["info/exclude"]

    def resolve(self, path: str) -> Path:
        """The file or folder on disk for a path of the Commit page (the group
        facade, group_repo.GroupRepo, answers the same question for group paths)."""
        return self.root if path in ("", ".") else self.root / path

    # -- refresh --------------------------------------------------------------

    def request_refresh(self) -> None:
        """Debounced: at most one refresh runs; requests during it cause one more."""
        if self._refreshing:
            self._refresh_again = True
            return
        self._refreshing = True
        self._refresh_task = asyncio.ensure_future(self._refresh_loop())

    async def settled(self) -> None:
        """Wait until no refresh runs or waits (owner, 2026-12-09: an action of the
        window ends when the pages show its result). Never raises: a refresh's
        failure is reported by its own "refresh-failed"."""
        while self._refreshing and self._refresh_task is not None and not self._refresh_task.done():
            await asyncio.wait({self._refresh_task})

    async def _refresh_loop(self) -> None:
        try:
            while True:
                self._refresh_again = False
                try:
                    await self.refresh()
                except (GitError, OSError, WorktreeMovedError) as exc:
                    self.emit("refresh-failed", str(exc))
                    break
                if not self._refresh_again:
                    break
        finally:
            self._refreshing = False

    async def refresh(self) -> RepoState:
        await self._recheck()
        (status_r, local_r, remote_r, remotes_r, name_r, email_r, pushed_r,
         parents_r, cached_r) = await asyncio.gather(
            self.git("status", "--porcelain=v2", "-z", "--branch", "--untracked-files=all", NO_SUBMODULES),
            self.git("for-each-ref", f"--format={parsers.LOCAL_BRANCH_FORMAT}", "refs/heads"),
            self.git("for-each-ref", f"--format={parsers.REMOTE_BRANCH_FORMAT}", "refs/remotes"),
            self.git("remote", "-v"),
            self.git("config", "--show-scope", "--show-origin", "--get", "user.name", check=False),
            self.git("config", "--show-scope", "--show-origin", "--get", "user.email", check=False),
            # Fails on an unborn branch (no HEAD yet): head_pushed is then None.
            self.git("branch", "-r", "--contains", "HEAD", "--format=%(refname)", check=False),
            self.git("rev-parse", "HEAD^@", check=False),  # parents of HEAD (for Undo)
            # Everything staged, submodule references too (status hides them):
            # recorded commits only, never a look inside a submodule (audit M6).
            self.git("diff", "--cached", "--name-status", "-z", "--no-renames", *NO_EXTERNAL,
                     "--ignore-submodules=dirty", "--", check=False),
        )
        status = parsers.parse_status_v2(status_r.stdout)
        shown = {c.path for c in status.changes} | {c.orig_path for c in status.changes if c.orig_path}
        staged_hidden = tuple(
            FileChange(c.path, c.index, ".", "ordinary",
                       note="a reference to another repository's commit (a submodule): gitcc does not "
                            "handle submodules; untick it to unstage it")
            for c in (parsers.parse_name_status(cached_r.stdout) if cached_r.returncode == 0 else ())
            if c.path not in shown)
        remote_branches = parsers.parse_remote_branches(remote_r.text)
        remotes = parsers.parse_remotes(remotes_r.text)

        # The branch bar compares against the chosen remote branch. The choice belongs
        # to the local branch it was made on: after a switch, or when the chosen
        # branch vanished, fall back to the default.
        notice = self._update_selection(status.header, remotes, {b.name for b in remote_branches})
        ahead = behind = None
        if self.compare_ref and not status.header.unborn:
            ab = await self.git(
                "rev-list", "--left-right", "--count", f"HEAD...{remote_ref(self.compare_ref)}", check=False
            )
            if ab.returncode == 0:
                ahead, behind = parsers.parse_ahead_behind(ab.text)

        state = RepoState(
            root=self.root,
            status=status,
            local_branches=parsers.parse_local_branches(local_r.text),
            remote_branches=remote_branches,
            remotes=remotes,
            identity=Identity(
                parsers.parse_config_value(name_r.text),
                parsers.parse_config_value(email_r.text),
            ),
            operation=self._detect_operation(),
            last_fetch=self._mtime(self._paths["FETCH_HEAD"]),
            compare_ref=self.compare_ref,
            selected_remote=self.selected_remote,
            compare_ahead=ahead,
            compare_behind=behind,
            head_pushed=bool(pushed_r.text.strip()) if pushed_r.returncode == 0 else None,
            head_parents=len(parents_r.text.split()) if parents_r.returncode == 0 else None,
            programs=self.programs,
            programs_trusted=self.programs_trusted,
            staged_hidden=staged_hidden,
        )
        self.state = state
        self.emit("state-changed", state)
        if notice:
            self.emit("notice", notice)
        return state

    def _update_selection(self, header, remotes, names: set[str]) -> str | None:
        """The selected remote and its remote branch (one choice for every page).

        - After a branch switch (and on the first refresh) both go back to the
          default: the upstream, else `<remote>/<same name>`; its remote, else the
          upstream's, origin or the first.
        - A chosen remote branch that vanished (deleted, pruned) falls back to the
          default, with a notice (returned).
        - A remote without the branch yet (chosen on purpose) stays selected with no
          remote branch: a push creates it, and once it exists it is the remote branch.
        - A selected remote that was removed falls back to the default remote."""
        notice = None
        remote_names = {r.name for r in remotes}
        if header.head != self._compare_head:
            self.compare_ref = _default_compare_ref(header, remotes, names)
            self.selected_remote = default_remote(header, remotes, self.compare_ref)
            self._compare_head = header.head
        elif self.compare_ref is not None and self.compare_ref not in names:
            vanished = self.compare_ref
            self.compare_ref = _default_compare_ref(header, remotes, names)
            self.selected_remote = default_remote(header, remotes, self.compare_ref)
            instead = f"comparing with {self.compare_ref} instead" if self.compare_ref else "no remote branch selected"
            notice = f"{vanished} no longer exists (deleted on the remote or pruned): {instead}."
        if self.selected_remote not in remote_names:
            self.selected_remote = default_remote(header, remotes, self.compare_ref)
        if self.compare_ref is None and self.selected_remote and header.head:
            mine = f"{self.selected_remote}/{header.head}"
            if mine in names:
                self.compare_ref = mine  # it exists now (e.g. after the first push)
        return notice

    def _detect_operation(self) -> Operation:
        for name, operation in _OPERATION_MARKERS:
            if self._paths[name].exists():
                return operation
        return Operation.NONE

    @staticmethod
    def _mtime(path: Path) -> float | None:
        try:
            return path.stat().st_mtime
        except FileNotFoundError:
            return None

    # -- actions (each followed by a refresh) ---------------------------------

    async def _validate_branch(self, name: str) -> None:
        result = await self.git("check-ref-format", "--branch", name)
        # git expands shorthands such as "@{-1}"; only plain names are accepted.
        if result.text.strip() != name:
            raise ValueError(f"Not a plain branch name: {name}")

    async def _source_ref(self, source: str) -> str:
        """Full ref name of a Branches page source ("develop" or "origin/main"), as the
        repository is now: never a tag, and never the other kind of branch with the
        same name (see remote_ref)."""
        local_r, remote_r = await asyncio.gather(
            self.git("rev-parse", "-q", "--verify", "--end-of-options", f"refs/heads/{source}", check=False),
            self.git("rev-parse", "-q", "--verify", "--end-of-options", remote_ref(source), check=False),
        )
        local, remote = local_r.returncode == 0, remote_r.returncode == 0
        if local and remote:
            raise ValueError(f"A local branch and a remote branch are both called {source}: rename "
                             f"the local one (git branch -m {source} <new name>), then try again.")
        if local:
            return f"refs/heads/{source}"
        if remote:
            return remote_ref(source)
        raise ValueError(f"There is no branch called {source} (any more): refresh, then try again.")

    async def _validate_remote(self, name: str) -> None:
        if name not in await self._remote_names():
            raise ValueError(f"No remote named {name!r} in this repository")

    async def remote_urls(self, remote: str, push: bool = False) -> tuple[str, ...]:
        """Every URL git really uses for `remote` (fetch, or push with `push`), after
        url.*.insteadOf / pushInsteadOf rewrites. Not redacted: redact before showing."""
        await self._validate_remote(remote)
        args = ["remote", "get-url", "--all", *(["--push"] if push else []), "--", remote]
        result = await self.git(*args)
        return tuple(line for line in result.text.splitlines() if line)

    async def push_urls(self, remote: str) -> tuple[str, ...]:
        """The push URLs of `remote`, redacted, as the Push page and the
        confirmation show them."""
        return tuple(redact(u) for u in await self.remote_urls(remote, push=True))

    async def push_urls_and_key(self, remote: str) -> tuple[tuple[str, ...], str]:
        """push_urls, and the fingerprint of the URLs as git has them (push_urls_key),
        which the push compares right before it runs."""
        urls = await self.remote_urls(remote, push=True)
        return tuple(redact(u) for u in urls), push_urls_key(urls)

    @staticmethod
    def _refuse_blocked(urls: tuple[str, ...]) -> None:
        """A remote whose transport is not allowed (git://, http://, ...) is refused
        here with a plain message, before git fails with "transport not allowed"."""
        for url in urls:
            protocol = blocked_protocol(url)
            if protocol:
                raise ValueError(blocked_message(protocol))

    async def _validate_network_remote(self, name: str, push: bool = False) -> tuple[str, ...]:
        """For fetch / pull / push: `name` is a remote of this repository and every URL
        the command would contact uses an allowed transport, and the repository's own
        configuration sets no untrusted https certificate authority or proxy.
        Returns those URLs."""
        await self._refuse_untrusted_network()
        return await self._check_transport(name, push=push)

    async def _refuse_odd_remotes(self, name: str) -> None:
        """Milestone 24 audit. M5: a remote name with "/" ("a" and "a/b") mixes the
        remote branches of two remotes (refs/remotes/a/…), so what a push sends could
        differ from the list shown. M4: git still reads remotes from the old files
        `.git/remotes/<name>` and `.git/branches/<name>`, which the trust check (git
        config) does not see; their fetch rules can rewrite local branches."""
        names = await self._remote_names()
        for odd in [n for n in names if "/" in n and (n == name or n.startswith(f"{name}/"))] or (
                [name] if "/" in name else []):
            raise ValueError(f"The remote name {odd} contains '/': its remote branches cannot be told "
                             "apart from another remote's. Rename it in a terminal (git remote rename "
                             f"{odd} <new name>), then try again. Nothing was sent or received.")
        for folder in ("remotes", "branches"):
            path = self.git_common_dir / folder
            try:
                old = sorted(p.name for p in path.iterdir())
            except OSError:
                continue
            if old:
                raise ValueError(f"This repository defines remotes in the old format (.git/{folder}/"
                                 f"{', '.join(old)}), which gitcc does not check. Move them to normal "
                                 "remotes (git remote add) and delete those files, then try again. "
                                 "Nothing was sent or received.")

    async def _check_transport(self, name: str, push: bool = False) -> tuple[str, ...]:
        """`name` is a remote of this repository, every URL it would contact uses an
        allowed transport, and it names no remote helper. Returns those URLs."""
        await self._refuse_odd_remotes(name)
        urls = await self.remote_urls(name, push=push)
        self._refuse_blocked(urls)
        # remote.<name>.vcs makes git hand the URL to a remote helper (`ext` runs it
        # as a command), whatever the URL looks like: gitcc only uses SSH, https and
        # local folders, also in a trusted repository.
        vcs = await self.git("config", "--get-all", f"remote.{name}.vcs", check=False)
        if vcs.returncode == 0:
            helper = vcs.text.split("\n", 1)[0]
            raise ValueError(f"The remote {name} uses a remote helper (remote.{name}.vcs = {helper}): "
                             "gitcc only uses SSH, https and local folders. Nothing was sent or received.")
        if vcs.returncode != 1:
            raise GitError(vcs)
        return urls

    async def branch_tip(self, branch: str) -> str:
        """Full id of the local branch `branch` (group mode: where a branch it creates
        starts, to undo it safely)."""
        await self._validate_branch(branch)
        return await self._branch_tip(branch)

    async def _branch_tip(self, branch: str) -> str:
        """Full id of the local branch `branch`."""
        return await self._commit_of(f"refs/heads/{branch}")

    async def _is_unborn(self) -> bool:
        result = await self.git("rev-parse", "-q", "--verify", "HEAD", check=False)
        return result.returncode != 0

    async def stage(self, paths: list[str]) -> None:
        """Stage files or whole folders (including untracked files inside)."""
        await self._recheck()
        await self._action("add", "--", *paths)

    async def stage_listed(self, files: list[str]) -> None:
        """Stage exactly `files`, e.g. a folder without the files that may hold
        secrets. GIT_LITERAL_PATHSPECS rules out `:(exclude)` magic, so the list is
        explicit: NUL-separated in a temp file (any name survives, no argv length
        limit), deleted afterwards."""
        if not files:
            return
        await self._recheck()
        try:
            with _private_tmp("gitcc-pathspec-", b"\0".join(os.fsencode(f) for f in files)) as tmp:
                await self.git("add", f"--pathspec-from-file={tmp}", "--pathspec-file-nul", category=A)
        finally:
            self.request_refresh()

    async def unstage(self, paths: list[str]) -> None:
        if self.state and self.state.head.unborn:
            # No HEAD yet: restore --staged has nothing to restore from.
            await self._action("rm", "-r", "--cached", "--quiet", "--", *paths)
        else:
            await self._action("restore", "--staged", "--", *paths)

    async def commit(self, message: str, amend: bool = False) -> None:
        """Commit the index. The message goes through a temp file (`-F`), so it is
        never part of the command line, the console or the history (CLAUDE.md §4.9).
        """
        await self._recheck()
        text = message if message.endswith("\n") else message + "\n"
        try:
            with _private_tmp("gitcc-commit-", text.encode("utf-8")) as tmp:
                await self.git("commit", "-F", tmp, *(["--amend"] if amend else []), category=A)
        finally:
            self.request_refresh()

    async def merge_message(self) -> str | None:
        """The message git prepared for the merge in progress (`MERGE_MSG`: "Merge
        branch 'x' into y", the conflicted files as comments), without the comment
        lines: commit -F keeps them otherwise. None when there is none. Read only,
        a plain file of at most MERGE_MSG_MAX bytes (owner, 2026-12-21: after
        resolving a conflict the Workspace had no message, so "Commit merge" stayed
        off)."""
        path = self._paths["MERGE_MSG"]
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > MERGE_MSG_MAX:
                return None
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        return parsers.without_comments(text) or None

    async def last_commit_message(self) -> str:
        result = await self.git("log", "-1", "--format=%B")
        return result.text.rstrip("\n")

    async def head_commit(self) -> tuple[str, str, str]:
        """(full id, short id, summary) of HEAD, e.g. for the Undo confirmation."""
        result = await self.git("log", "-1", "--format=%H%x1f%h%x1f%s")
        oid, short, summary = result.text.rstrip("\n").split(parsers.FIELD_SEP, 2)
        return oid, short, summary

    async def undo_last_commit(self, expected_oid: str) -> str:
        """`git reset --soft HEAD~1`: the commit disappears, its changes stay staged.
        Returns its message (for the commit box).

        The rules are checked again here, against the repository as it is now
        (the terminal may have changed it since the user clicked): HEAD must still
        be `expected_oid`, unpushed, with exactly one parent, nothing in progress.
        """
        oid, _short, _summary = await self.head_commit()
        if oid != expected_oid:
            raise ValueError("The last commit changed meanwhile; nothing was undone.")
        state = await self.refresh()
        if not state.can_undo_last_commit:
            raise ValueError("This commit cannot be undone: it is pushed, a merge or the first commit, "
                             "or an operation is in progress.")
        message = await self.last_commit_message()
        await self._action("reset", "--soft", "HEAD~1")
        return message

    # -- discard and history ------------------------------------------------------------

    async def discard(self, plan: DiscardPlan, delete_untracked: bool) -> None:
        """Run a confirmed DiscardPlan (see git/discard.py)."""
        await self._recheck()  # restoring files runs smudge filters
        try:
            if plan.restore_paths:
                if await self._is_unborn():
                    raise ValueError("There is no commit yet to go back to: nothing was discarded.")
                listed = b"\0".join(os.fsencode(p) for p in plan.restore_paths)
                with _private_tmp("gitcc-pathspec-", listed) as tmp:
                    await self.git(*restore_args(tmp), category=A)
            if delete_untracked and plan.untracked:
                # In chunks: a folder can hold thousands of new files.
                for i in range(0, len(plan.untracked), 500):
                    await self.git(*clean_args(plan.untracked[i:i + 500]), category=A)
        finally:
            self.request_refresh()

    async def commit_path_diff(self, oid: str, path: str) -> str:
        """What commit `oid` changed in `path` (Files page, History: one commit)."""
        self._check_short_oid(oid)
        base = await self._first_parent(oid)
        result = await self.git("diff", "--no-color", *NO_EXTERNAL, "-M", base, oid, "--", path)
        return result.text

    # -- ignore ---------------------------------------------------------------------

    async def tracked_files(self, path: str) -> list[str]:
        """Files under `path` (file or folder) that Git tracks."""
        result = await self.git("ls-files", "-z", "--", path)
        return parsers.split_nul(result.stdout)

    async def stop_tracking(self, path: str) -> None:
        """`git rm -r --cached`: remove from the index only; the files stay on disk.
        Git may hash the work tree's files (clean filters): programs read again first."""
        await self._recheck()
        await self._action("rm", "-r", "--cached", "--quiet", "--", path)

    async def tracked_matching(self, line: str) -> list[str]:
        """The tracked files a new ignore line would cover, anywhere in the work tree
        (Ignore…: ignoring does not untrack them, so they are listed; "every .venv
        folder" covers more than the folder clicked). Git itself matches the line:
        `ls-files --cached --ignored --exclude=<line>` (only that line, no other
        ignore file)."""
        result = await self.git("ls-files", "-z", "--cached", "--ignored", f"--exclude={line}")
        return parsers.split_nul(result.stdout)

    async def stop_tracking_files(self, files: list[str]) -> None:
        """`git rm --cached` of exactly `files` (the list the Ignore… dialog showed),
        through a NUL-separated temp file as stage_listed; the files stay on disk."""
        if not files:
            return
        await self._recheck()  # as stop_tracking: git may run clean filters
        try:
            with _private_tmp("gitcc-pathspec-", b"\0".join(os.fsencode(f) for f in files)) as tmp:
                await self.git("rm", "--cached", "--quiet", f"--pathspec-from-file={tmp}", "--pathspec-file-nul",
                               category=A)
        finally:
            self.request_refresh()

    async def check_ignore(self, path: str) -> str | None:
        """The rule that ignores `path` ("source:line:pattern"), or None (also when
        the matching rule is a "!pattern" that re-includes it). --no-index: also
        answers for tracked files. check-ignore dies on the "literal" pathspec magic,
        so GIT_LITERAL_PATHSPECS is left out for it (see _ignore_rules)."""
        rule = (await self._ignore_rules([path])).get(path)
        return ":".join(rule) if rule else None

    # -- Commit page filters: ignored and unchanged files (full spec §9, M20) --------

    async def _ignore_rules(self, paths: list[str]) -> dict[str, tuple[str, str, str]]:
        """path -> (file holding the rule, line, pattern), for the paths that are
        ignored. Literal pathspecs off: see check_ignore."""
        rules: dict[str, tuple[str, str, str]] = {}
        for i in range(0, len(paths), 200):
            batch = paths[i:i + 200]
            # -n: one line per path, in order (no -z: git allows it only with --stdin).
            # Without literal pathspecs a name starting with ":" would be read as
            # pathspec magic; ":/:" (from the top, no other magic) keeps it a plain
            # path (milestone 24 audit). Lines are matched by position anyway.
            args = [f":/:{p}" if p.startswith(":") else p for p in batch]
            result = await self.git("check-ignore", "-v", "-n", "--no-index", "--", *args,
                                    check=False, literal_pathspecs=False)
            if result.returncode not in (0, 1):
                raise GitError(result)
            rules.update(parsers.parse_check_ignore(result.stdout, batch))
        return rules

    def _rule_note(self, rule: tuple[str, str, str] | None) -> tuple[str | None, str | None, str]:
        """("ignored by .gitignore:7 *.jar", absolute path of that file, where the
        rule is: models.IGNORED_*)."""
        if rule is None:
            return "ignored", None, IGNORED_SHARED
        source, line, pattern = rule
        path = Path(source) if os.path.isabs(source) else self.root / source
        return (f"ignored by {source}:{line} {pattern}", str(path),
                ignore_scope(path, self.root, self.exclude_path))

    async def ignored_files(self, folder_limit: int = IGNORED_FOLDER_LIMIT) -> tuple[FileChange, ...]:
        """Every ignored file, each with the rule that ignores it. Ignored folders are
        listed file by file, except one with more than `folder_limit` files: then it
        is one entry ("node_modules/") saying how many files it holds."""
        await self._recheck()  # status may run filters: the programs are read again (audit M7)
        status = await self.git("status", "--porcelain=v2", "-z", "--ignored=traditional",
                                "--untracked-files=normal", NO_SUBMODULES)
        entries = [c.path for c in parsers.parse_status_v2(status.stdout).changes if c.kind == "ignored"]
        files: list[str] = []
        big: list[tuple[str, int]] = []
        for entry in entries:
            if not entry.endswith("/"):
                files.append(entry)
                continue
            listed = await self.git("ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", entry)
            inside = parsers.split_nul(listed.stdout)
            if len(inside) > folder_limit:
                big.append((entry, len(inside)))
            else:
                files += inside
        rules = await self._ignore_rules(files + [folder.rstrip("/") for folder, _n in big])
        result = []
        for path in files:
            note, source, scope = self._rule_note(rules.get(path))
            result.append(FileChange(path, "!", "!", "ignored", note=note, source=source, ignored_by=scope))
        for folder, count in big:
            note, source, scope = self._rule_note(rules.get(folder.rstrip("/")) or rules.get(folder))
            result.append(FileChange(folder, "!", "!", "ignored", source=source, ignored_by=scope,
                                     note=f"{note} · ignored folder with {count} file{'s' if count != 1 else ''}, "
                                          "not listed one by one"))
        return tuple(result)

    async def unchanged_files(self) -> tuple[FileChange, ...]:
        """Every tracked file without changes (not in the last status), from the
        index. Marked `unwatched`: files git is told not to look at (assume-unchanged,
        skip-worktree), whose changes show nowhere else; a submodule says so."""
        state = self.state
        changed = set()
        for c in state.status.changes if state else ():
            changed.add(c.path)
            if c.orig_path:
                changed.add(c.orig_path)
        result = await self.git("ls-files", "-z", "-s", "-v")
        files = []
        for tag, mode, path in parsers.parse_ls_files_tagged(result.stdout):
            if path in changed:
                continue
            unwatched = tag == "S" or tag.islower()
            if mode == parsers.GITLINK_MODE:
                note = "submodule: gitcc does not look into it"
            elif tag == "S":
                note = "skip-worktree: Git does not look at this file, its changes are not shown anywhere"
            elif tag.islower():
                note = "assume-unchanged: Git does not look at this file, its changes are not shown anywhere"
            else:
                note = "tracked, no changes"
            files.append(FileChange(path, ".", ".", "unchanged", note=note, unwatched=unwatched))
        return tuple(files)

    async def stage_ignored(self, path: str) -> None:
        """"Stage anyway": `git add -f -- <file>` for one ignored file (never a folder:
        too broad). The rule stays; the file is tracked from now on. The window asks
        first, naming the rule, with the sensitive files check."""
        if path.endswith("/") or self.resolve(path).is_dir():
            raise ValueError(f"{path} is a folder: stage its files one by one, or change the rule.")
        if path not in await self._ignore_rules([path]):
            raise ValueError(f"{path} is not ignored (any more): stage it as usual.")
        await self._recheck()
        await self._action("add", "-f", "--", path)

    async def set_identity(self, name: str, email: str) -> None:
        """user.name / user.email for this repository only (`--local`, .git/config):
        the user's global configuration is never changed (CLAUDE.md §3). Commits
        already made keep their author. --end-of-options: a value is never an option."""
        problem = check_identity(name, email)
        if problem:
            raise ValueError(problem)
        try:
            for key, value in (("user.name", name.strip()), ("user.email", email.strip())):
                await self.git("config", "--local", "--end-of-options", key, value, category=A)
        finally:
            self.request_refresh()

    async def clear_identity(self) -> None:
        """Remove the repository's own user.name / user.email: the global (or system)
        identity applies again, or none. Exit code 5: it was not set."""
        try:
            for key in ("user.name", "user.email"):
                result = await self.git("config", "--local", "--unset-all", key, category=A, check=False)
                if result.returncode not in (0, 5):
                    raise GitError(result)
        finally:
            self.request_refresh()

    async def add_remote(self, name: str, url: str) -> None:
        """The URL rules of CLAUDE.md §3 are checked here too, not only in the dialog."""
        problem = check_remote_name(name) or check_remote_url(url)
        if problem:
            raise ValueError(problem)
        await self._action("remote", "add", name, "--", url)

    async def remove_remote(self, name: str) -> None:
        """`git remote remove`: drops the remote's configuration, its remote-tracking
        branches and the upstream setting of branches that track it. The repository
        it points to is not touched."""
        await self._validate_remote(name)
        if self.compare_ref and self.compare_ref.startswith(f"{name}/"):
            # Removed on purpose: fall back to the default without a "vanished" notice.
            self.compare_ref = None
            self._compare_head = None
        await self._action("remote", "remove", "--", name)

    # -- diffs (queries) --------------------------------------------------------

    async def diff(self, paths: list[str], untracked: list[str]) -> tuple[str, str]:
        """Staged and unstaged diff of `paths` (files or folders).

        Untracked files are appended to the unstaged part as all-added, using
        `git diff --no-index /dev/null <file>` (it also detects binary files).
        Comparing with the work tree runs clean filters: the programs are read again
        first, as they may have changed since the last refresh.
        """
        await self._recheck()
        opts = ["--no-color", *NO_EXTERNAL]
        if not paths:
            # No tracked path asked for (e.g. only new files): `git diff --` without
            # paths would show every change of the repository.
            staged_text, parts = "", [""]
        else:
            staged_r, unstaged_r = await asyncio.gather(
                self.git("diff", "--cached", *opts, NO_SUBMODULES, "--", *paths),
                self.git("diff", *opts, NO_SUBMODULES, "--", *paths),
            )
            staged_text, parts = staged_r.text, [unstaged_r.text]
        for path in untracked[:MAX_UNTRACKED_DIFFS]:
            try:
                size = (self.root / path).stat().st_size
            except OSError:
                continue  # deleted meanwhile
            if size > MAX_UNTRACKED_BYTES:
                parts.append(f"New file {path}: too large to show ({size // 1024} KiB)\n")
                continue
            # Exit code 1 just means "there are differences".
            result = await self.git("diff", "--no-index", *opts, "--", "/dev/null", path, check=False)
            if result.returncode not in (0, 1):
                raise GitError(result)
            parts.append(result.text)
        if len(untracked) > MAX_UNTRACKED_DIFFS:
            parts.append(f"… and {len(untracked) - MAX_UNTRACKED_DIFFS} more new files\n")
        return staged_text, "".join(parts)

    async def switch(self, branch: str) -> None:
        """--no-overwrite-ignore: git refuses rather than replace an ignored file (a
        local .env) that the other branch tracks (security review 2026-12-14, H1)."""
        await self._validate_branch(branch)
        await self._recheck()
        await self._action("switch", "--no-overwrite-ignore", branch)

    async def _ref_exists(self, ref: str) -> bool:
        result = await self.git("rev-parse", "-q", "--verify", "--end-of-options", ref, check=False)
        return result.returncode == 0

    async def _new_branch_name(self, name: str) -> None:
        """A plain branch name that does not exist yet (refused before git runs)."""
        if name.startswith("-"):
            raise ValueError(f"A branch name cannot start with '-': {name}")
        await self._validate_branch(name)
        if await self._ref_exists(f"refs/heads/{name}"):
            raise ValueError(f"A branch called {name} exists already.")

    async def create_branch(self, name: str, start: str, switch: bool = True) -> None:
        """New branch `name` from the **local** branch `start` (milestone 20.1; group
        alignment). The start must be `refs/heads/<start>`: a remote-tracking branch,
        a tag or anything else is refused before git runs. `--no-track`: no upstream
        until the first push (`-u`), whatever branch.autoSetupMerge says. With
        `switch`, the programs are read again first (a switch runs filters and hooks)."""
        await self._new_branch_name(name)
        await self._validate_branch(start)
        if not await self._ref_exists(f"refs/heads/{start}"):
            raise ValueError(f"{start} is not a local branch.")
        if switch:
            await self._recheck()
        await self._action(*new_branch_args(name, start, switch))

    async def new_branch_problem(self, name: str) -> str | None:
        """Why `name` cannot be a new branch, in words, or None (the New branch dialog
        checks while the user types; create_branch checks again)."""
        if not name:
            return "Enter a name for the new branch."
        if name.startswith("-"):
            return "A branch name cannot start with '-'."
        result = await self.git("check-ref-format", "--branch", name, check=False)
        if result.returncode != 0 or result.text.strip() != name:
            return f"Not a valid branch name: {name} (no spaces, '..', '~', '^', ':', '?', '*', '[' or '\\')."
        if await self._ref_exists(f"refs/heads/{name}"):
            return f"A branch called {name} exists already."
        return None

    async def delete_plan(self, name: str) -> DeletePlan:
        """What deleting the local branch `name` would throw away, read now: the
        commits it has that neither the current branch nor its own upstream has
        (`git log <name> --not HEAD <upstream>`). Refused for the current branch, a
        protected one or anything but a local branch (branches.delete_refused)."""
        state = await self.refresh()
        reason = delete_refused(state, name, config.current()["safety.protected_branches"])
        if reason:
            raise ValueError(reason)
        await self._validate_branch(name)
        tip = await self._branch_tip(name)
        upstream_ref, remote, remote_branch, upstream_oid = await self._upstream_of(name)
        head = None if state.head.unborn else await self._head_oid()
        others = [oid for oid in (head, upstream_oid) if oid]
        unique, truncated = await self._log_capped(tip, *(["--not", *others] if others else []))
        # git's -d checks against the upstream when there is one, else HEAD: it would
        # refuse a branch that is only in HEAD; nothing is lost then, -D is needed.
        reference = upstream_oid or head
        merged = False
        if reference:
            check = await self.git("merge-base", "--is-ancestor", tip, reference, check=False)
            if check.returncode not in (0, 1):
                raise GitError(check)
            merged = check.returncode == 0
        # Named as on the remote ("<remote>/<its name there>"): a fetch rule that renames
        # branches must not make the dialog name another branch than the one the
        # command deletes (audit, low).
        if upstream_oid and remote and remote_branch:
            upstream = f"{remote}/{remote_branch}"
        else:
            upstream = upstream_ref.removeprefix("refs/remotes/").removeprefix("refs/heads/") if upstream_oid else None
        plan = DeletePlan(name, tip, upstream, unique, truncated, force=bool(unique) or not merged)
        protected = await self._distance_to_protected(tip, state)
        if upstream_oid is None or remote is None:
            return replace(plan, protected=protected)
        ahead, behind = await self._ahead_behind(tip, upstream_oid)
        plan = replace(plan, remote=remote, remote_branch=remote_branch, upstream_oid=upstream_oid,
                       upstream_ahead=ahead, upstream_behind=behind, protected=protected)
        if not plan.in_sync:
            return plan
        refused = await self._remote_delete_problem(state, remote, remote_branch)
        urls: tuple[str, ...] = ()
        key = None
        if refused is None:
            try:
                raw = await self._validate_network_remote(remote, push=True)
                urls, key = tuple(redact(u) for u in raw), push_urls_key(raw)
            except ValueError as exc:
                refused = str(exc)
        # Lost when both go: commits no other ref has (branches, remote branches, tags).
        lost, _more = await self._log_capped(tip, "--not", f"--exclude=refs/heads/{name}",
                                             f"--exclude={upstream_ref}", "--all")
        return replace(plan, remote_refused=refused, push_urls=urls, push_urls_key=key, lost_if_both=lost)

    async def _upstream_of(self, name: str) -> tuple[str, str | None, str | None, str | None]:
        """Full ref of the local branch's upstream ("" if none), its remote and the
        branch's name on the remote (None for a local upstream), and its id (None if
        it does not exist any more). Remote names may contain '/': git splits them."""
        result = await self.git("for-each-ref", "--format=%(upstream)%00%(upstream:remotename)%00"
                                "%(upstream:remoteref)", f"refs/heads/{name}")
        line = result.text.strip("\n")
        upstream_ref, remote, remote_ref_name = (line.split("\0") + ["", "", ""])[:3] if line else ("", "", "")
        oid = await self._commit_of(upstream_ref, missing_ok=True) if upstream_ref.startswith("refs/") else None
        on_remote = upstream_ref.startswith("refs/remotes/") and remote and remote_ref_name.startswith("refs/heads/")
        return (upstream_ref, remote if on_remote else None,
                remote_ref_name.removeprefix("refs/heads/") if on_remote else None, oid)

    async def _ahead_behind(self, a: str, b: str) -> tuple[int, int]:
        """(commits of `a` not in `b`, commits of `b` not in `a`); ids or full refs."""
        result = await self.git("rev-list", "--left-right", "--count", f"{a}...{b}", "--")
        left, right = result.text.split()
        return int(left), int(right)

    async def _cached_distance(self, a: str, b: str) -> overview.Distance | None:
        """`_ahead_behind` of two commit ids, remembered (commits never change); None
        when git cannot tell (a commit gone meanwhile)."""
        self._check_oid(a)
        self._check_oid(b)
        if (a, b) not in self._distances:
            if len(self._distances) > DISTANCE_CACHE_MAX:
                self._distances.clear()
            try:
                self._distances[(a, b)] = await self._ahead_behind(a, b)
            except (GitError, ValueError):
                return None
        return overview.Distance(*self._distances[(a, b)])

    async def _tree_entries(self, oid: str) -> tuple[modules.Entry, ...]:
        """`git ls-tree -z <oid>` (a commit's root tree, or a tree), remembered by id:
        branches share most folders, each is read once. A query; never the disk."""
        self._check_oid(oid)
        if oid not in self._trees:
            if len(self._trees) > DISTANCE_CACHE_MAX:
                self._trees.clear()
            result = await self.git("ls-tree", "-z", oid)
            self._trees[oid] = modules.parse_tree(result.text)
        return self._trees[oid]

    async def branch_modules(self, commits: Iterable[str]) -> dict[str, frozenset[str]]:
        """The modules (M36, modules.find_modules) of each commit id given (the
        Repository page's rows' newest commits), remembered by commit id; a commit
        git cannot read gives no modules rather than failing the page."""
        result = {}
        for commit in dict.fromkeys(commits):
            if commit not in self._modules:
                if len(self._modules) > DISTANCE_CACHE_MAX:
                    self._modules.clear()
                try:
                    self._modules[commit] = await modules.find_modules(self._tree_entries, commit)
                except (GitError, ValueError):
                    result[commit] = frozenset()
                    continue
            result[commit] = self._modules[commit]
        return result

    async def branch_overview(self) -> overview.Overview:
        """The Repository page's table (M35, owner 2026-12-19): every local branch
        and every branch of the selected remote, paired (overview.pair_rows); each
        row's newest side against the default branch and every protected branch,
        each side that exists, remote and local (overview.measures; owner 2026-12-19
        and 2026-12-22), the local side against its
        upstream (on any remote), and the protected branches that hold it. Queries
        only; distances read at most DISTANCE_JOBS at a time."""
        state = self.state or await self.refresh()
        remote = state.selected_remote
        scopes = ["refs/heads"] + ([f"refs/remotes/{remote}"] if remote else [])
        listed = await self.git("for-each-ref", f"--format={overview.TIP_FORMAT}", *scopes)
        tips = overview.parse_tips(listed.text)
        remote_head = None
        if remote:
            head = await self.git("symbolic-ref", "-q", f"refs/remotes/{remote}/HEAD", check=False)
            remote_head = head.text.strip() if head.returncode == 0 else None
        protected = list(config.current()["safety.protected_branches"])
        default = overview.default_ref(tips, remote, remote_head, protected)
        stands_for = overview.protected_refs(tips, remote, protected)
        merged: dict[str, set[str]] = {}
        for name, ref in stands_for.items():
            result = await self.git("for-each-ref", "--format=%(refname)", f"--merged={ref}", *scopes)
            merged[name] = set(result.text.split("\n")) - {""}
        oid_of = {t.ref: t.oid for t in tips}
        measures = overview.measures(tips, remote, default, protected)
        jobs = asyncio.Semaphore(DISTANCE_JOBS)

        async def counted(row: overview.BranchRow) -> overview.BranchRow:
            async with jobs:
                vs = []
                for measure in measures:  # a branch is never measured against itself
                    vs.append(None if measure in row.refs else
                              await self._cached_distance(row.newest.oid, oid_of[measure]))
                vs_upstream = None
                if row.local is not None and row.local.upstream:
                    upstream = oid_of.get(row.local.upstream) or await self._commit_of(
                        row.local.upstream, missing_ok=True)
                    if upstream:
                        vs_upstream = await self._cached_distance(row.local.oid, upstream)
            return overview.with_counts(row, tuple(vs), vs_upstream,
                                        overview.merged_names(row, merged, stands_for))

        rows = await asyncio.gather(*(counted(row) for row in
                                      overview.pair_rows(tips, remote, state.status.header.head)))
        return overview.Overview(tuple(rows), remote, default, tuple(stands_for), measures)

    async def _distance_to_protected(self, tip: str, state: RepoState) -> tuple[tuple[str, int, int], ...]:
        """How far `tip` is from each protected branch that exists here, local first,
        then on each remote: (name, ahead, behind)."""
        names = list(config.current()["safety.protected_branches"])
        candidates = [(n, f"refs/heads/{n}") for n in names]
        candidates += [(f"{r.name}/{n}", f"refs/remotes/{r.name}/{n}") for r in state.remotes for n in names]
        result = []
        for label, ref in candidates:
            if await self._ref_exists(ref):
                result.append((label, *await self._ahead_behind(tip, ref)))
        return tuple(result)

    async def _remote_delete_problem(self, state: RepoState, remote: str, remote_branch: str) -> str | None:
        head_r = await self.git("symbolic-ref", "-q", f"refs/remotes/{remote}/HEAD", check=False)
        prefix = f"refs/remotes/{remote}/"
        default = head_r.text.strip().removeprefix(prefix) if head_r.returncode == 0 else None
        return remote_delete_refused(state, remote, remote_branch,
                                     config.current()["safety.protected_branches"], default)

    async def delete_branch(self, plan: DeletePlan, with_remote: bool = False,
                            upstream_deleted: bool = False) -> None:
        """`git branch -d`, or `-D` when the plan says so (its commits were shown).
        Refused, with nothing changed, if the branch moved since the plan was made or
        has become the current one.

        `with_remote` (owner, 2026-12-04): its upstream first, only if the plan
        offered it (in sync, not refused) and nothing moved since: the remote branch
        here, the push URLs (as shown), and on the remote itself (--force-with-lease
        with the id shown: git refuses if someone pushed meanwhile). Then the local
        branch with -D: its upstream is gone, and what that loses was shown
        (`lost_if_both`). If the remote deletion fails, the local branch stays.
        `upstream_deleted`: the group deleted the upstream already (delete_upstream)."""
        state = await self._check_delete(plan)
        if with_remote:
            await self._delete_upstream(state, plan)
        await self._action(*delete_args(plan.branch, plan.force or with_remote or upstream_deleted))

    async def delete_upstream(self, plan: DeletePlan, dry_run: bool = False) -> None:
        """Only the upstream of a branch about to be deleted (group mode, 3c: every
        project's remote branch goes first, the local branches after). `dry_run`
        (audit M8): `git push --dry-run` with the same lease, so every project is
        checked against its remote before any remote branch is deleted."""
        state = await self._check_delete(plan)
        await self._delete_upstream(state, plan, dry_run)

    async def _check_delete(self, plan: DeletePlan) -> RepoState:
        self._check_oid(plan.tip_oid)
        state = await self.refresh()
        reason = delete_refused(state, plan.branch, config.current()["safety.protected_branches"])
        if reason:
            raise ValueError(reason)
        if await self._branch_tip(plan.branch) != plan.tip_oid:
            raise ValueError(f"{plan.branch} changed since you were asked (a commit, for example in a "
                             "terminal). Nothing was deleted: check, then try again.")
        # Checked out in another worktree: git would refuse the local deletion after
        # the remote branch is already gone (audit, low). Refused first.
        where = (await self.git("for-each-ref", "--format=%(worktreepath)", f"refs/heads/{plan.branch}")).text.strip()
        if where and Path(where) != self.root:
            raise ValueError(f"{plan.branch} is checked out in another worktree ({where}). Nothing was deleted.")
        return state

    async def restore_branch(self, name: str, oid: str) -> None:
        """Undo a deletion this gitcc just made (group mode, all or nothing): the
        branch again, at the commit it had. Its upstream setting does not come back."""
        self._check_oid(oid)
        await self._new_branch_name(name)
        await self._action("branch", "--no-track", "--end-of-options", name, oid)

    async def remove_new_branch(self, name: str, oid: str) -> None:
        """Undo a branch this gitcc just created (group mode, all or nothing): only if
        it is still at `oid` (where it was created) and not the current branch, so
        nothing of anyone's work goes with it."""
        await self._validate_branch(name)
        if not FULL_ID.fullmatch(oid) or await self._branch_tip(name) != oid:
            raise ValueError(f"{name} moved since it was created: it stays.")
        state = await self.refresh()
        if state.head.head == name:
            raise ValueError(f"{name} is the current branch: it stays.")
        await self._action(*delete_args(name, True))

    async def _delete_upstream(self, state: RepoState, plan: DeletePlan, dry_run: bool = False) -> None:
        if not plan.in_sync or plan.remote_refused is not None or plan.remote is None or plan.remote_branch is None:
            raise ValueError(f"{plan.upstream or 'Its remote branch'} cannot be deleted with {plan.branch}.")
        _ref, remote, remote_branch, oid = await self._upstream_of(plan.branch)
        if (remote, remote_branch, oid) != (plan.remote, plan.remote_branch, plan.tip_oid):
            raise PushChangedError(f"{plan.upstream} changed since you were asked (a fetch, a push, for example "
                                   "in a terminal). Nothing was deleted: check, then try again.")
        refused = await self._remote_delete_problem(state, plan.remote, plan.remote_branch)
        if refused:
            raise ValueError(refused)
        await self._validate_branch(plan.remote_branch)
        raw = await self._validate_network_remote(plan.remote, push=True)
        urls, key = tuple(redact(u) for u in raw), push_urls_key(raw)
        if urls != plan.push_urls or key != plan.push_urls_key:
            raise PushChangedError(f"The push URLs of {plan.remote} changed since they were shown (for example in "
                                   "a terminal). Nothing was deleted. Check where it would go now, then try again.",
                                   urls, key)
        await self._action(*delete_remote_args(plan.remote, plan.remote_branch, plan.tip_oid, dry_run))

    async def track_remote_branch(self, remote_branch: str) -> None:
        """Create the local branch for `remote_branch` ("origin/feature" → "feature"),
        tracking it, and switch to it: a colleague's branch, taken up locally (group
        alignment). Only an existing remote-tracking branch of a known remote."""
        remote, _, name = remote_branch.partition("/")
        state = self.state
        if not name or state is None or state.remote(remote) is None:
            raise ValueError(f"Not a remote branch of this repository: {remote_branch}")
        await self._new_branch_name(name)
        if not await self._ref_exists(remote_ref(remote_branch)):
            raise ValueError(f"{remote_branch} does not exist (fetch first?).")
        await self._recheck()
        await self._action("switch", "--no-overwrite-ignore", "--track", "-c", name, "--end-of-options",
                           remote_ref(remote_branch))

    async def set_upstream(self, remote_branch: str) -> None:
        await self._validate_branch(remote_branch)
        await self._action("branch", f"--set-upstream-to={remote_ref(remote_branch)}")

    async def fetch(self, remote: str, prune: bool = True) -> None:
        """Fetch one remote (the Fetch button: the remote of the selected remote
        branch, see sync.fetch_remote). Only names listed by `git remote` are
        accepted; anything else is refused before git runs. `prune` False: the
        fetch of a pull."""
        await self._validate_network_remote(remote)
        await self._action(*fetch_args(remote, prune=prune))

    async def fetch_all(self) -> None:
        """Menu → Fetch all remotes. Every remote is checked as for a single fetch
        before git runs: one blocked remote refuses the whole command."""
        await self._refuse_untrusted_network()
        for name in await self._remote_names():
            try:
                await self._check_transport(name)
            except ValueError as exc:
                raise ValueError(f"Fetch all remotes: {name}: {exc}") from exc
        await self._action(*fetch_all_args())

    async def pull(self, remote: str, branch: str) -> int:
        """Fetch `remote`, then fast-forward the current branch to `remote/branch`.

        Returns the number of commits brought in. Never merges silently: if the
        branches have diverged, raises NotFastForwardError and changes nothing
        (the fetch has still updated the remote-tracking branches).
        `target` starts with the remote's name, which may start with "-": every
        command that takes it gets --end-of-options.
        """
        await self._validate_network_remote(remote)
        await self._validate_branch(branch)
        target = f"{remote}/{branch}"
        ref = remote_ref(target)  # never a tag or local branch called "origin/main"
        try:
            await self.git(*fetch_args(remote, prune=False), category=A)
            unborn = await self._is_unborn()
            if not unborn:
                # Exit code 1 = HEAD is not an ancestor of target: diverged.
                ff = await self.git("merge-base", "--is-ancestor", "--end-of-options", "HEAD", ref,
                                    check=False)
                if ff.returncode == 1:
                    raise NotFastForwardError(target)
                if ff.returncode != 0:
                    raise GitError(ff)
            count = await self.git("rev-list", "--count", "--end-of-options",
                                   ref if unborn else f"HEAD..{ref}")
            incoming = int(count.text)
            if incoming:
                await self.git(*merge_args(ref, Strategy.FF_ONLY), category=A)
            return incoming
        finally:
            self.request_refresh()

    async def push(
        self,
        local: str,
        remote: str,
        remote_branch: str,
        set_upstream: bool = False,
        *,
        expected_urls: tuple[str, ...] | None = None,
        expected_urls_key: str | None = None,
        expected_tip: str | None = None,
        expected_remote_refs: tuple[tuple[str, str], ...] | None = None,
    ) -> None:
        """Push `local` to `remote_branch` on `remote`; `-u` also makes it the upstream.
        Never forced, always with an explicit remote and full refspec (see
        push_plan.push_args).

        Right before pushing, the push URLs and the branch tip are read again: if
        they differ from what the user saw (`expected_urls`, redacted as shown, and
        `expected_urls_key`, their fingerprint with the hidden parts, push_urls_key;
        `expected_tip`, the commit the Push page listed up to), nothing is pushed
        and PushChangedError says why (CLAUDE.md §3, data-flow guarantee).
        """
        await self._validate_branch(local)
        await self._validate_branch(remote_branch)
        urls = await self._validate_network_remote(remote, push=True)
        now, key = tuple(redact(u) for u in urls), push_urls_key(urls)
        if (expected_urls is not None and now != tuple(expected_urls)) or \
                (expected_urls_key is not None and key != expected_urls_key):
            raise PushChangedError(
                f"The push URLs of {remote} changed since they were shown (for example in a "
                "terminal). Nothing was pushed. Check where it would go now, then push again.",
                now, key,
            )
        if expected_tip is not None and await self._branch_tip(local) != expected_tip:
            raise PushChangedError(
                f"{local} changed since the list of commits was shown (a new commit, for "
                "example from a terminal). Nothing was pushed. Check the list, then push again."
            )
        if expected_remote_refs is not None and await self._remote_refs(remote) != tuple(expected_remote_refs):
            raise PushChangedError(
                f"The branches of {remote} known here changed since the list of commits was shown "
                "(for example a fetch), so the push could send other commits than the ones listed. "
                "Nothing was pushed. Check the list, then push again."
            )
        await self._action(*push_args(local, remote, remote_branch, set_upstream))

    # -- outgoing commits (queries for the Push page) ------------------------------

    async def outgoing(self, local: str, remote: str, target: str | None) -> Outgoing:
        """Commits on `local` that a push to `target` ("origin/main") would send,
        and the files they change.

        With `target` None (branch not on the remote yet), the outgoing commits are
        those not on any branch of `remote`.
        """
        await self._validate_branch(local)
        await self._validate_remote(remote)
        if self._paths["info/grafts"].exists():
            # Grafts (deprecated) rewrite parents for log and diff: the list could
            # differ from what a push really sends.
            raise ValueError(
                "This repository uses a grafts file (.git/info/grafts, deprecated by Git): the "
                "list of commits could differ from what a push really sends. Convert it in a "
                "terminal with `git replace --convert-graft-file`, then open the Push page again.")
        # One snapshot of both sides: everything below is computed from these commits,
        # and the push refuses to run if the branch or the remote's branches have
        # moved since (see push()), e.g. a fetch that rewound origin/main.
        local_tip = await self._branch_tip(local)
        remote_refs = await self._remote_refs(remote)
        if target is not None:
            await self._validate_branch(target)
            target_oid = dict((ref, oid) for oid, ref in remote_refs).get(remote_ref(target))
            if target_oid is None:
                raise ValueError(f"{target} does not exist (any more): refresh, then try again.")
            revs = (f"{target_oid}..{local_tip}",)
        else:
            others = sorted({oid for oid, _ref in remote_refs})
            revs = (local_tip, *(("--not", *others) if others else ()))
        # --topo-order: children before parents, so the first entry is local's tip.
        commits, truncated = await self._log_capped(*revs, topo=True)
        if not commits:
            return Outgoing(local, target, (), None, tip=local_tip, remote=remote, revs=revs,
                            remote_refs=remote_refs)

        tip = commits[0].oid
        # The id from the snapshot, never the short name "origin/main": a tag or a
        # local branch of that name would win (security review 2026-12-14, (a)).
        base = await self._merge_base(target_oid, tip) if target is not None else None
        if base is None:
            # Not on the remote yet (or unrelated histories): start from the parent
            # of the oldest outgoing commit, or from nothing for a root commit.
            base = await self._first_parent(commits[-1].oid)
        files, sent = await asyncio.gather(self._changed_files(base, tip), self._sent_paths(revs))
        # Paths that the commits touch but that do not appear in the overall change
        # (added and deleted again, changed and changed back): they are sent too.
        shown = {f.path for f in files} | {f.orig_path for f in files if f.orig_path}
        files += tuple(FileChange(p, "H", ".", "history") for p in sent if p not in shown)
        # Belt and braces for the sensitive files check: every path in the tree is
        # sent too, whatever `git log` listed.
        sent = tuple(sorted({*sent, *shown}))
        return Outgoing(local, target, commits, ChangeSet(base, tip, files), truncated,
                        tip=local_tip, remote=remote, revs=revs, sent_paths=sent,
                        remote_refs=remote_refs)

    async def _remote_refs(self, remote: str) -> tuple[tuple[str, str], ...]:
        """(object id, full ref name) of every remote-tracking branch of `remote`."""
        result = await self.git("for-each-ref", "--format=%(objectname) %(refname)",
                                f"refs/remotes/{remote}/")
        pairs = (line.split(" ", 1) for line in result.text.splitlines() if " " in line)
        return tuple((oid, ref) for oid, ref in pairs)

    async def _sent_paths(self, revs: tuple[str, ...]) -> tuple[str, ...]:
        """Every path touched by any commit in `revs` (all of them, not only the
        listed ones): what a push of these commits sends. A merge commit counts the
        paths that differ from **every** parent (`--diff-merges=combined`): content
        equal to one parent came with that parent, which is either among `revs` (its
        own commits count it) or already on the remote (nothing new is sent). Merging
        the remote branch into the local one therefore no longer lists all of the
        remote's files as sent (owner, 2026-12-03); a resolution made in the merge
        itself is listed. Renames count as two paths (both are in the history).
        With an empty --format, the output is only paths, each ending in NUL."""
        result = await self.git(
            "log", "-z", "--format=", "--name-only", "--no-renames", *NO_EXTERNAL,
            "--diff-merges=combined", *revs, "--",
        )
        return tuple(sorted(set(parsers.split_nul(result.stdout))))

    async def history_diff(self, revs: tuple[str, ...], paths: list[str]) -> str:
        """The commits in `revs` that touch `paths`, each with its patch: for files
        that are sent inside the commits although the overall change does not show
        them (Push page, kind "history")."""
        result = await self.git(
            "log", "-p", "--no-color", *NO_EXTERNAL, "--diff-merges=first-parent", "--no-renames",
            "--format=commit %h %s", *revs, "--", *paths,
        )
        return result.text

    async def commit_people(self, revs: tuple[str, ...]) -> tuple[tuple[str, str], ...]:
        """Every (name, email) the commits in `revs` carry as author or committer, in
        order, once each: a push publishes them (the push summary, owner
        2026-12-15). Empty without commits."""
        if not revs:
            return ()
        result = await self.git("log", "-z", f"--format={parsers.PEOPLE_FORMAT}", *revs, "--")
        return parsers.parse_people(result.stdout)

    # -- explorer window (M24): read-only, by commit id ----------------------------------

    async def commit_info(self, oid: str) -> CommitInfo:
        """Author, date, parents and full message of one commit."""
        self._check_oid(oid)
        result = await self.git("log", "-1", "-z", f"--format={parsers.COMMIT_INFO_FORMAT}", oid, "--")
        return parsers.parse_commit_info(result.stdout)

    async def tree_files(self, oid: str) -> tuple[str, ...]:
        """Every file of the commit `oid` (Browse), as stored: no work tree involved."""
        self._check_oid(oid)
        result = await self.git("ls-tree", "-r", "-z", "--name-only", "--full-tree", oid)
        return tuple(parsers.split_nul(result.stdout))

    async def file_content(self, oid: str, path: str) -> FileContent:
        """The file `path` as stored in commit `oid`, read with `cat-file blob`: no
        textconv, smudge or other filter of the repository runs. Text up to
        `diff.max_chars`; binary (a NUL byte) or larger: only the size."""
        self._check_oid(oid)
        return await self._stored_content(f"{oid}:{path}", path)

    async def blob_content(self, blob: str, path: str) -> FileContent:
        """A version of `path` by its object id (Files page: a branch's version), read
        like `file_content`."""
        self._check_oid(blob)
        return await self._stored_content(blob, path)

    async def _stored_content(self, spec: str, path: str) -> FileContent:
        size = int((await self.git("cat-file", "-s", spec)).text.strip() or 0)
        if size > config.current()["diff.max_chars"]:
            return FileContent(path, size, None)
        data = (await self.git("cat-file", "blob", spec)).stdout
        if b"\0" in data[:8000]:
            return FileContent(path, size, None, binary=True)
        return FileContent(path, size, parsers.decode(data))

    async def file_versions(self, path: str) -> FileVersions:
        """`path` on disk, in the current branch's last commit and on every other local
        and remote branch, by object id (Files page, Versions; M26): `hash-object
        --no-filters` for the file on disk (no clean filter runs, nothing is written),
        `ls-tree` per branch, and for the branches that differ the commits there
        changing the file that the current branch lacks (`rev-list --count`)."""
        state = self.state
        if state is None:
            raise ValueError("The repository was not read yet.")
        full = self.root / path
        if not path or not Path(os.path.normpath(full)).is_relative_to(self.root):
            raise ValueError(f"Not a file of this repository: {path}")
        link = full.is_symlink()
        disk_blob = None
        if full.is_file() and not link:
            disk_blob = (await self.git("hash-object", "--no-filters", "--", path)).text.strip() or None
        born = state.head.oid is not None
        refs = [(b.name, LOCAL, f"refs/heads/{b.name}", None) for b in state.local_branches if not b.is_head]
        refs += [(r.name, REMOTE, f"refs/remotes/{r.name}", r.remote)
                 for r in sorted(state.remote_branches, key=lambda r: (r.remote, r.branch))]
        lookups = [("HEAD", born)] + [(ref, True) for _name, _kind, ref, _remote in refs]
        results = await asyncio.gather(*(self.git("ls-tree", "-z", "--full-tree", ref, "--", path)
                                         for ref, wanted in lookups if wanted))
        blobs = iter(parse_ls_tree_blob(r.stdout) for r in results)
        head_blob = next(blobs) if born else None
        branch_blobs = list(blobs)
        differing = [i for i, blob in enumerate(branch_blobs) if born and blob is not None
                     and blob not in (disk_blob, head_blob)]
        counts = await asyncio.gather(*(self.git("rev-list", "--count", f"HEAD..{refs[i][2]}", "--", path)
                                        for i in differing))
        there = {i: int(r.text.strip() or 0) for i, r in zip(differing, counts)}
        name = state.head.head or "HEAD"
        return FileVersions(
            path,
            FileVersion(name, DISK, None, disk_blob, link=link),
            FileVersion(name, HEAD, "HEAD", head_blob),
            tuple(FileVersion(n, kind, ref, branch_blobs[i], remote, there.get(i, 0))
                  for i, (n, kind, ref, remote) in enumerate(refs)))

    async def deleted_files(self) -> tuple[FileChange, ...]:
        """Files the current branch's history deleted that are not there now (Files
        page, Deleted filter; M26), each with its newest deletion: "deleted in a1b2c3
        on 2026-09-03". Renames are not deletions (rename detection on); a file created
        again (in the index or on disk) is not listed. Run only while the filter is on."""
        state = self.state
        if state is None or state.head.oid is None:
            return ()
        log, tracked = await asyncio.gather(
            self.git("log", "-z", "-M", "--diff-filter=D", "--name-only", f"--format={parsers.DELETION_FORMAT}",
                     "HEAD", "--"),
            self.git("ls-files", "-z"))
        present = set(parsers.split_nul(tracked.stdout))
        seen: dict[str, FileChange] = {}
        for _oid, short, committed, names in parsers.parse_deletions(log.stdout):
            day = time.strftime("%Y-%m-%d", time.localtime(committed))
            for name in names:
                if name not in seen and name not in present and not os.path.lexists(self.root / name):
                    seen[name] = FileChange(name, ".", ".", "removed", note=f"deleted in {short} on {day}")
        return tuple(seen[name] for name in sorted(seen))

    async def file_history(self, path: str, all_branches: bool) -> FileHistory:
        """The commits that changed `path`, newest first by commit date (Files page,
        History; M26). This branch: `git log --follow` (renames followed: older
        commits carry the older name). All branches: every local and remote branch
        (`--follow` works on one branch only), each commit with the branches that
        contain it, from one `git log <ref> -- <path>` per branch."""
        state = self.state
        if state is None:
            raise ValueError("The repository was not read yet.")
        if not path:
            raise ValueError("No file selected.")
        log = ["log", "-z", "--name-only", f"--format={parsers.HISTORY_FORMAT}", f"--max-count={MAX_HISTORY + 1}"]
        if not all_branches:
            if state.head.oid is None:
                return FileHistory(path, False, ())
            entries = parsers.parse_history((await self.git(*log, "--follow", "HEAD", "--", path)).stdout)
            return FileHistory(path, False, tuple(HistoryEntry(c, p or path) for c, p in entries[:MAX_HISTORY]),
                               len(entries) > MAX_HISTORY)
        refs = [(b.name, f"refs/heads/{b.name}") for b in state.local_branches]
        refs += [(r.name, f"refs/remotes/{r.name}") for r in state.remote_branches]
        if not refs:
            return FileHistory(path, True, ())
        listed, *per_ref = await asyncio.gather(
            self.git(*log, *(ref for _name, ref in refs), "--", path),
            *(self.git("log", "--format=%H", f"--max-count={MAX_HISTORY}", ref, "--", path) for _n, ref in refs))
        contains: dict[str, list[str]] = {}
        for (name, _ref), result in zip(refs, per_ref):
            for oid in result.text.split():
                contains.setdefault(oid, []).append(name)
        current = state.head.head
        entries = parsers.parse_history(listed.stdout)
        return FileHistory(path, True, tuple(
            HistoryEntry(c, p or path, tuple(contains.get(c.oid, ())), current in contains.get(c.oid, ()))
            for c, p in entries[:MAX_HISTORY]), len(entries) > MAX_HISTORY)

    async def diff_between(self, older: str, newer: str, paths: list[str]) -> str:
        """The file from commit `older` to commit `newer` (Files page, History: two
        commits ticked); `paths`: its names in both (a rename in between)."""
        self._check_oid(older)
        self._check_oid(newer)
        result = await self.git("diff", "--no-color", *NO_EXTERNAL, "-M", older, newer, "--", *sorted(set(paths)))
        return result.text

    async def diff_with_version(self, ref: str, path: str) -> str:
        """From the version of `path` on `ref` (a full refname or HEAD) to the file on
        disk (Files page, Versions). Comparing with the work tree runs clean filters:
        the programs are read again first."""
        if ref != "HEAD" and not ref.startswith(("refs/heads/", "refs/remotes/")):
            raise ValueError(f"Not a branch: {ref}")
        await self._recheck()
        result = await self.git("diff", "--no-color", *NO_EXTERNAL, NO_SUBMODULES, ref, "--", path)
        return result.text

    async def worktree_content(self, path: str) -> FileContent:
        """The file `path` as it is on disk now (Files page, Content; M26), read here
        and only shown: no git command, no filter. Rules as `file_content`; a path
        leaving the work tree is refused, a symbolic link is not followed (its target
        is named), a missing file (deleted, not committed yet) says so."""
        full = self.root / path
        if not Path(os.path.normpath(full)).is_relative_to(self.root) or not path:
            raise ValueError(f"Not a file of this repository: {path}")
        if full.is_symlink():
            return FileContent(path, 0, f"A symbolic link to {os.readlink(full)}\n")
        try:
            size = full.stat().st_size
            if not full.is_file():
                raise ValueError(f"{path} is not a file")
            if size > config.current()["diff.max_chars"]:
                return FileContent(path, size, None)
            data = await asyncio.to_thread(full.read_bytes)
        except FileNotFoundError:
            raise ValueError(f"{path} is not on disk (deleted, not committed yet)") from None
        except OSError as exc:
            raise ValueError(f"Cannot read {path}: {exc.strerror or exc}") from None
        if b"\0" in data[:8000]:
            return FileContent(path, size, None, binary=True)
        return FileContent(path, size, parsers.decode(data))

    async def changes_between(self, base: str, target: str) -> ChangeSet:
        """Files that differ from commit `base` to commit `target` (⇄ Other side)."""
        self._check_oid(base)
        self._check_oid(target)
        return ChangeSet(base, target, await self._changed_files(base, target))

    async def use_version_plan(self, source: str, path: str) -> UseVersionPlan:
        """What "Use this version…" would do, read now (security review 2026-12-14,
        (c), (f)): `source` (a full commit id, a full branch ref or HEAD) resolved to
        its commit; the file's id there, refused when the file is not there (a
        History commit that deleted it: restoring would delete the file unasked);
        the file on disk; what replacing it loses for good: uncommitted changes, or
        the whole content of a file never committed (untracked, or ignored: not in
        the status, so asked of the index and the disk)."""
        if path.endswith("/") or not path:
            raise ValueError("One file at a time.")
        full = self.root / path
        if not Path(os.path.normpath(full)).is_relative_to(self.root):
            raise ValueError(f"Not a file of this repository: {path}")
        if source == "HEAD" or source.startswith(("refs/heads/", "refs/remotes/")):
            oid = await self._commit_of(source)
        else:
            oid = source
        self._check_oid(oid)
        state = await self.refresh()
        listed, tracked_r = await asyncio.gather(
            self.git("ls-tree", "-z", "--full-tree", oid, "--", path),
            self.git("ls-files", "-z", "--", path))
        blob = parse_ls_tree_blob(listed.stdout)
        if blob is None:
            raise ValueError(f"{path} is not in commit {oid[:7]} (that commit deleted it, or the file "
                             "had another name): there is no version of it to use.")
        if full.is_symlink():
            disk = f"link:{os.readlink(full)}"
        elif full.is_file():
            disk = (await self.git("hash-object", "--no-filters", "--", path)).text.strip() or None
        else:
            disk = None
        tracked = path in parsers.split_nul(tracked_r.stdout)
        changes = [c for c in state.status.changes if c.path == path]
        loss = use_version_loss(tracked, os.path.lexists(full), any(c.is_tracked_change for c in changes),
                                any(c.is_untracked for c in changes))
        return UseVersionPlan(oid, path, blob, disk, loss)

    async def use_version(self, plan: UseVersionPlan) -> None:
        """"Use this version…" (Files page, M26; the explorer's Copy file moved here):
        the version of the file in the plan's commit replaces the one in the work
        tree and the index (git restore --source --staged --worktree); the source does
        not change. The window asked first with the plan, saying what is lost; the
        commit used is the one resolved then (a branch that moved meanwhile does not
        change it). The plan is read again: if the file on disk or its state changed
        since (saved in an editor meanwhile), nothing is replaced. Checking the file out
        runs its filters: the programs are read again."""
        self._check_oid(plan.source_oid)
        now = await self.use_version_plan(plan.source_oid, plan.path)
        if now != plan:
            raise ValueError(f"Nothing was replaced: {plan.path} changed since you were asked. "
                             "Look at it again, then choose the version again.")
        await self._recheck()
        await self._action("restore", f"--source={plan.source_oid}", "--staged", "--worktree", "--", plan.path)

    async def commit_changes(self, oid: str) -> ChangeSet:
        """Files changed by one commit (merge commits: compared to the first parent)."""
        self._check_short_oid(oid)
        base = await self._first_parent(oid)
        return ChangeSet(base, oid, await self._changed_files(base, oid))

    async def diff_changes(self, changes: ChangeSet, paths: list[str]) -> str:
        """Diff of `paths` (files or folders) within a ChangeSet, for the diff pane.

        Pass both paths of a rename, otherwise git shows it as added or deleted.
        """
        result = await self.git(
            "diff", "--no-color", *NO_EXTERNAL, "-M", changes.base, changes.target, "--", *paths
        )
        return result.text

    async def _changed_files(self, base: str, target: str) -> tuple[FileChange, ...]:
        result = await self.git("diff", "--name-status", "-z", *NO_EXTERNAL, "-M", base, target, "--")
        return parsers.parse_name_status(result.stdout)

    async def _merge_base(self, a: str, b: str) -> str | None:
        """Common ancestor of `a` and `b`; None if the histories are unrelated.
        Pass commit ids or full ref names (or HEAD), never short names (CLAUDE.md §3)."""
        result = await self.git("merge-base", "--end-of-options", a, b, check=False)
        if result.returncode == 1:
            return None
        if result.returncode != 0:
            raise GitError(result)
        return result.text.strip()

    async def _first_parent(self, oid: str) -> str:
        """First parent of a commit, or the empty tree for a root commit."""
        parents = (await self.git("rev-parse", f"{oid}^@")).text.split()
        if parents:
            return parents[0]
        if self._empty_tree is None:
            # Depends on the repository's hash algorithm (SHA-1 or SHA-256).
            result = await self.git("hash-object", "-t", "tree", "/dev/null")
            self._empty_tree = result.text.strip()
        return self._empty_tree

    # -- merge ------------------------------------------------------------------------

    async def merge_preview(self, source: str, target: str | None = None) -> MergePreview:
        """Dry run of merging `source` into HEAD (CLAUDE.md §4.6), or into the local
        branch `target` (M32: a destination that is not checked out). Read-only:
        merge-tree only writes unreferenced objects; working tree, index and refs stay
        as they are. It starts by itself and runs merge drivers: the programs are
        read again first.
        """
        await self._validate_branch(source)
        ref = await self._source_ref(source)
        head = await self._target_ref(target)
        await self._recheck()
        (commits, truncated), diff_r, ff_r, contained_r, tree_r = await asyncio.gather(
            self._log_capped(f"{head}..{ref}", topo=True),
            # Fails for unrelated histories (no merge base); merge-tree reports that.
            self.git("diff", "--name-status", "-z", *NO_EXTERNAL, "-M", f"{head}...{ref}", "--",
                     check=False),
            self.git("merge-base", "--is-ancestor", head, ref, check=False),
            self.git("merge-base", "--is-ancestor", ref, head, check=False),
            self.git("merge-tree", "--write-tree", "--name-only", "--messages", "-z",
                     head, ref, check=False),
        )
        for result in (ff_r, contained_r):
            if result.returncode not in (0, 1):
                raise GitError(result)
        # merge-tree: 0 = clean, 1 = conflicts, anything else = error.
        if tree_r.returncode not in (0, 1):
            raise GitError(tree_r)
        conflicts = parsers.parse_merge_tree_conflicts(tree_r.stdout) if tree_r.returncode == 1 else ()
        return MergePreview(
            source=source,
            commits=commits,
            files=parsers.parse_name_status(diff_r.stdout) if diff_r.returncode == 0 else (),
            up_to_date=contained_r.returncode == 0,
            fast_forward=ff_r.returncode == 0,
            conflicts=conflicts,
            truncated=truncated,
        )

    async def merge_ids(self, source: str) -> tuple[str | None, str | None]:
        """(current branch's id, `source`'s id) now, None where there is none: what
        `merge(expected=)` compares (the group merge checks every project first)."""
        await self._validate_branch(source)
        ref = await self._source_ref(source)
        head, tip = await asyncio.gather(self._commit_of("HEAD", missing_ok=True),
                                         self._commit_of(ref, missing_ok=True))
        return head, tip

    async def merge(self, source: str, strategy: Strategy, branch: str | None = None,
                    message: str | None = None, *, expected: tuple[str, str] | None = None) -> bool:
        """Merge `source` into HEAD. True: done (for squash: changes staged, the user
        commits them). False: stopped with conflicts, which the user resolves.
        `message`: the merge commit's message (MERGE_COMMIT only, M33; through a
        private temporary file, never on the command line); None: git's default.

        Right before running, the status is read again (security review 2026-12-14,
        (d); the group merge did it already): refused, with nothing changed, when
        the current branch is not `branch` (the one the page showed, switched in a
        terminal meanwhile) or a merge cannot start now (merge.merge_blocked:
        uncommitted changes made since the dry run, an operation in progress).
        `expected`: (current branch's id, source's id) the "Merge…" window showed;
        refused when either moved since (a fetch or a commit in a terminal: commits
        nobody saw would come in; security audit 2026-12-21, M2), as merge_into.
        """
        if expected is not None:
            for oid in expected:
                self._check_oid(oid)
        await self._validate_branch(source)
        ref = await self._source_ref(source)
        state = await self.refresh()
        if branch is not None and state.head.head != branch:
            raise ValueError(f"Nothing was merged: the current branch is now "
                             f"{state.head.head or 'a detached HEAD'}, not {branch}. "
                             "Check the Branches page, then merge again.")
        if expected is not None:
            if await self.merge_ids(source) != tuple(expected):
                raise ValueError(f"Nothing was merged: {branch or 'the current branch'} or {source} changed "
                                 "since the dry run (a commit or a fetch, for example in a terminal). "
                                 "Check, then merge again.")
        if state.operation is Operation.MERGE:
            raise ValueError("Nothing was merged: a merge is already in progress. "
                             "Finish or abort it first.")
        reason = merge_blocked(state)
        if reason is not None:
            raise ValueError(f"Nothing was merged: {reason}")
        await self._recheck()
        text = (message or "").strip() if strategy is Strategy.MERGE_COMMIT else ""
        try:
            with _private_tmp("gitcc-merge-", (text + "\n").encode("utf-8")) as tmp:
                args = merge_args(ref, strategy, tmp if text else None)
                result = await self.git(*args, category=A, check=False)
            # Conflicts leave unmerged index entries (a squash has no MERGE_HEAD).
            return result.returncode == 0 or await self._stopped_with_conflicts(result)
        finally:
            self.request_refresh()

    async def merge_outcome(self, before: str) -> MergeOutcome:
        """What the merge that moved HEAD from `before` (full id, read just before it)
        brought: the commits now reachable that were not, without the merge commit,
        and whether a merge commit was made (HEAD has several parents, the first being
        `before`). For the toast after a merge."""
        self._check_oid(before)
        count_r, parents_r = await asyncio.gather(
            self.git("rev-list", "--count", f"{before}..HEAD", "--"),
            self.git("rev-parse", "HEAD^@"),
        )
        parents = parents_r.text.split()
        merge_commit = len(parents) > 1 and parents[0] == before
        count = int(count_r.text.strip() or 0)
        return MergeOutcome(count - (1 if merge_commit else 0), merge_commit)

    async def _target_ref(self, target: str | None) -> str:
        """Full ref name of a merge destination: HEAD for the current branch (None),
        else the local branch `target`, which must exist (M32)."""
        if target is None:
            return "HEAD"
        await self._validate_branch(target)
        ref = f"refs/heads/{target}"
        if await self._commit_of(ref, missing_ok=True) is None:
            raise ValueError(f"There is no local branch called {target} (any more): refresh, then try again.")
        return ref

    async def _checked_out_branches(self) -> tuple[str, ...]:
        """Full ref names of the branches checked out in any worktree of this
        repository (this one included)."""
        result = await self.git("worktree", "list", "--porcelain", "-z")
        return parsers.parse_worktree_branches(result.stdout)

    async def merge_into(self, source: str, target: str, strategy: Strategy, target_oid: str,
                         source_oid: str, message: str | None = None) -> MergeOutcome:
        """Merge `source` into the local branch `target` without switching to it (M32,
        approved 2026-12-16): the work tree, the index and the current branch stay as
        they are. Only what needs no file on disk:

        - FF_ONLY (move forward): `target` must be an ancestor of `source`;
        - MERGE_COMMIT (tie together): `merge-tree --write-tree` must be clean, then
          `commit-tree` with both parents and `message` (M33), else git's own default;
        - SQUASH (pack): the same with `target` as the only parent and `message`.

        Then `git update-ref refs/heads/<target> <new> <target_oid>`: git refuses if
        the branch moved meanwhile. Refused, with nothing changed, when `target` is
        the current branch now, is checked out in another worktree (its files there
        would stay behind), or either id is no longer the one shown (`target_oid`,
        `source_oid`: full ids of the dry run); conflicts are never left half done
        (switch to `target` to resolve them). Returns what `target` got; a squash
        brought no commit of `source` itself (one new commit).
        """
        for oid in (target_oid, source_oid):
            self._check_oid(oid)
        if source == target:
            raise ValueError(f"Nothing was merged: {source} cannot be merged into itself.")
        await self._validate_branch(source)
        ref = await self._source_ref(source)
        target_ref = await self._target_ref(target)
        state = await self.refresh()
        if state.head.head == target:
            raise ValueError(f"Nothing was merged: {target} is the current branch now. "
                             "Check the Branches page, then merge again.")
        if target_ref in await self._checked_out_branches():
            raise ValueError(f"Nothing was merged: {target} is open in another worktree (git worktree list), "
                             "whose files would stay behind. Merge it there.")
        target_now, source_now = await asyncio.gather(self._commit_of(target_ref), self._commit_of(ref))
        if (target_now, source_now) != (target_oid, source_oid):
            raise ValueError(f"Nothing was merged: {target} or {source} changed since the dry run (a commit "
                             "or a fetch, for example in a terminal). Check, then merge again.")
        contained = await self.git("merge-base", "--is-ancestor", source_oid, target_oid, check=False)
        if contained.returncode == 0:
            raise ValueError(f"Nothing was merged: {target} already has every commit of {source}.")
        if contained.returncode != 1:
            raise GitError(contained)
        await self._recheck()  # merge-tree runs merge drivers; commit-tree may sign
        squash = strategy is Strategy.SQUASH
        if strategy is Strategy.FF_ONLY:
            forward = await self.git("merge-base", "--is-ancestor", target_oid, source_oid, check=False)
            if forward.returncode == 1:
                raise ValueError(f"Nothing was merged: {target} has commits of its own, so it cannot just "
                                 "move forward.")
            if forward.returncode != 0:
                raise GitError(forward)
            new, reason = source_oid, f"gitcc: move forward to {source}"
        elif strategy in (Strategy.MERGE_COMMIT, Strategy.SQUASH):
            if not state.identity.complete:
                raise ValueError("Nothing was merged: set your name and email first (the new commit names them).")
            # M33: the merge commit's message as written in the window, else git's own.
            text = ((message or "").strip() if squash else (message or "").strip()
                    or default_merge_message(source, target, ref.startswith("refs/remotes/")))
            if not text:
                raise ValueError("Nothing was merged: write a message for the new commit.")
            tree_r = await self.git("merge-tree", "--write-tree", "--name-only", "--messages", "-z",
                                    target_oid, source_oid, check=False)
            if tree_r.returncode == 1:
                conflicts = parsers.parse_merge_tree_conflicts(tree_r.stdout)
                raise ValueError(f"Nothing was merged: conflicts expected in {', '.join(conflicts)}. Switch to "
                                 f"{target} to merge and resolve them.")
            if tree_r.returncode != 0:
                raise GitError(tree_r)
            tree = parsers.parse_merge_tree_oid(tree_r.stdout)
            parents = ["-p", target_oid] + ([] if squash else ["-p", source_oid])
            with _private_tmp("gitcc-commit-", (text + "\n").encode("utf-8")) as tmp:
                new = (await self.git("commit-tree", *parents, "-F", tmp, tree, category=A)).text.strip()
            self._check_oid(new)
            reason = f"gitcc: {'squash' if squash else 'merge'} {source}"
        else:
            raise ValueError(f"Not a way to merge without switching: {strategy.value}")
        try:
            await self.git("update-ref", "-m", reason, "--end-of-options", target_ref, new, target_oid, category=A)
        finally:
            self.request_refresh()
        if squash:
            return MergeOutcome(0, False)
        count = int((await self.git("rev-list", "--count", f"{target_oid}..{new}", "--")).text.strip() or 0)
        merge_commit = strategy is Strategy.MERGE_COMMIT
        return MergeOutcome(count - (1 if merge_commit else 0), merge_commit)

    async def undo_merge_into(self, target: str, new_oid: str, old_oid: str) -> None:
        """Put the local branch `target` back to `old_oid` after merge_into, only if
        it is still at `new_oid` (git refuses otherwise: a commit made meanwhile is
        never thrown away). Group mode's all or nothing (M32 S4)."""
        for oid in (new_oid, old_oid):
            self._check_oid(oid)
        target_ref = await self._target_ref(target)
        if target_ref in await self._checked_out_branches():
            raise ValueError(f"{target} is checked out now: it was not moved back.")
        try:
            await self.git("update-ref", "-m", f"gitcc: undo merge into {target}", "--end-of-options",
                           target_ref, old_oid, new_oid, category=A)
        finally:
            self.request_refresh()

    async def overwrite_plan(self, source: str) -> OverwritePlan:
        """What overwriting the current branch with its remote branch `source` would
        throw away, read now (refreshed state). Refused for anything but the current
        branch's own remote branch (merge.overwrite_refused)."""
        state = await self.refresh()
        reason = overwrite_refused(state, source, [r.name for r in state.remotes])
        if reason:
            raise ValueError(reason)
        await self._validate_branch(source)
        source_oid = await self._commit_of(remote_ref(source))
        head_oid = await self._head_oid()
        lost, truncated = await self._log_capped(f"{source_oid}..{head_oid}")
        dirty, replaced = await self._overwrite_losses(state, source_oid)
        return OverwritePlan(state.head.head, source, source_oid, head_oid, lost, truncated, dirty, replaced)

    async def _overwrite_losses(self, state: RepoState, source_oid: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """What `reset --hard <source_oid>` would destroy now: uncommitted changes to
        tracked files, and the files on disk that Git does not track, untracked or
        ignored, where the source has a file: reset replaces them. Ignored files are
        not in the status, so the source's paths are compared with the index and the
        disk (security review 2026-12-14, H1: a local ignored .env against a
        committed one was replaced without being listed)."""
        dirty = tuple(c.path for c in state.status.changes if c.is_tracked_change)
        tracked = set(parsers.split_nul((await self.git("ls-files", "-z")).stdout))
        source = parsers.split_nul((await self.git("ls-tree", "-r", "-z", "--name-only", source_oid)).stdout)
        replaced = tuple(p for p in source if p not in tracked and os.path.lexists(self.root / p))
        return dirty, replaced

    async def overwrite(self, plan: OverwritePlan) -> None:
        """Make the current branch exactly its remote branch: `git reset --hard <id>`,
        the id shown in the confirmation. Refused, with nothing changed, if the branch,
        the current commit or the remote branch moved since the plan was made (a
        commit, a fetch in a terminal). Untracked and ignored files stay (never `git
        clean`), except those listed as replaced."""
        for oid in (plan.source_oid, plan.head_oid):
            self._check_oid(oid)
        state = await self.refresh()
        reason = overwrite_refused(state, plan.source, [r.name for r in state.remotes])
        if reason:
            raise ValueError(reason)
        source_now = await self._commit_of(remote_ref(plan.source))
        head_now = await self._head_oid()
        if state.head.head != plan.branch or head_now != plan.head_oid or source_now != plan.source_oid:
            raise ValueError(f"{plan.branch} or {plan.source} changed since you were asked (a commit or "
                             "a fetch, for example in a terminal). Nothing was changed: check, then try again.")
        # Milestone 24 audit, H4: only what the confirmation listed may be lost. A file
        # changed or created since then is not destroyed unseen.
        dirty, replaced = await self._overwrite_losses(state, plan.source_oid)
        new = sorted((set(dirty) - set(plan.dirty)) | (set(replaced) - set(plan.replaced)))
        if new:
            raise ValueError(f"Since you were asked, {len(new)} more file{'s' if len(new) != 1 else ''} would be "
                             f"lost ({', '.join(new[:5])}{', …' if len(new) > 5 else ''}). Nothing was "
                             "changed: look at them, then try again.")
        await self._recheck()  # checking files out runs smudge filters
        await self._action("reset", "--hard", plan.source_oid)

    async def reset_to(self, oid: str, mode: str = "merge") -> None:
        """Undo a group step gitcc just made in this project (owner, 2026-12-04: group
        actions are all or nothing). Never `--hard` (milestone 24 audit, H3): a file
        the user edited meanwhile must not be lost unseen.
        `merge` (a merge, also one stopped on conflicts): `git reset --merge`, which
        undoes what the merge did and refuses rather than touch other changes;
        `keep` (a fast-forward, an overwrite): `git reset --keep`, which keeps
        uncommitted changes and refuses rather than overwrite one. A refusal is
        reported by the caller as "could not go back"."""
        self._check_oid(oid)
        if mode not in ("merge", "keep"):
            raise ValueError(f"Unknown reset mode: {mode}")
        await self._recheck()  # checking files out runs smudge filters
        await self._action("reset", f"--{mode}", oid)

    # -- group fetch and pull (after step 3, owner 2026-12-04) --------------------------

    async def network_problem(self, remote: str) -> str | None:
        """Why fetching `remote` is refused here (untrusted settings, a blocked
        transport, a remote helper, no such remote), or None; nothing is contacted.
        The group checks every project before any of them fetches."""
        try:
            await self._validate_network_remote(remote)
        except ValueError as exc:
            return str(exc)
        return None

    async def commits_between(self, old: str, new: str) -> tuple[tuple[LogEntry, ...], bool]:
        """The commits of `new` that `old` does not have (both full ids), newest
        first, capped (True: more exist): what leaves a branch moved back from
        `new` to `old` (a pipeline's restore point, M37). Reads only."""
        self._check_oid(old)
        self._check_oid(new)
        return await self._log_capped(f"{old}..{new}")

    async def branch_distance(self, local: str, remote: str, branch: str) -> tuple[int, int] | None:
        """(commits of the local branch not on `remote/branch`, commits of it not on
        the local branch), from the remote-tracking branch as of the last fetch;
        None when that remote branch is not there. Full refs only (CLAUDE.md §3).
        Reads only (a pipeline's Push step, M37)."""
        await self._validate_branch(local)
        await self._validate_branch(branch)
        await self._validate_remote(remote)
        oid = await self._commit_of(remote_ref(f"{remote}/{branch}"), missing_ok=True)
        if oid is None:
            return None
        return await self._ahead_behind(await self._branch_tip(local), oid)

    async def pull_status(self, remote: str, branch: str) -> tuple[str, int, str | None]:
        """After a fetch, what pulling `remote/branch` into the current branch means:
        ("missing", 0, None) no such remote branch; ("up to date", 0, id);
        ("fast-forward", n, id); ("diverged", n, id). Reads only."""
        await self._validate_branch(branch)
        oid = await self._commit_of(remote_ref(f"{remote}/{branch}"), missing_ok=True)
        if oid is None:
            return "missing", 0, None
        count = int((await self.git("rev-list", "--count", f"HEAD..{oid}", "--")).text)
        if not count:
            return "up to date", 0, oid
        ff = await self.git("merge-base", "--is-ancestor", "HEAD", oid, check=False)
        if ff.returncode not in (0, 1):
            raise GitError(ff)
        return ("fast-forward" if ff.returncode == 0 else "diverged"), count, oid

    async def fast_forward(self, oid: str, branch: str | None = None, base: str | None = None) -> None:
        """`git merge --ff-only` to the commit the group pull checked (an id: what was
        checked is what is merged). With `branch` and `base`: refused unless the
        current branch is still `branch` at `base` (audit, low: a switch in a terminal
        between the check and the merge must not fast-forward another branch)."""
        self._check_oid(oid)
        if branch is not None:
            state = await self.refresh()
            head_now = await self._head_oid()
            if state.head.head != branch or (base is not None and head_now != base):
                raise ValueError(f"The current branch changed since it was checked (now "
                                 f"{state.head.head or 'a detached HEAD'}): nothing was merged.")
        await self._recheck()
        await self._action(*merge_args(oid, Strategy.FF_ONLY))

    async def abort_merge(self) -> None:
        await self._recheck()  # restoring files runs smudge filters
        await self._action("merge", "--abort")

    # -- branches page: compare and cherry-pick (CLAUDE.md §4.6) ----------------------

    async def recent_history(self, count: int, branch: str | None = None) -> tuple[tuple[CompareCommit, ...], bool]:
        """The newest `count` commits of the current branch (or of the local branch
        `branch`, the merge destination, M32), each with its number of files, and
        whether there are more: the group Branches view shows them for a project
        without the source branch, as context (owner, 2026-12-08: the right list
        always holds every project). Read only; no commits yet: none."""
        if branch is None and await self._is_unborn():
            return (), False
        ref = await self._target_ref(branch)
        result = await self.git(
            "log", "--topo-order", "-z", "--numstat", "--diff-merges=first-parent", *NO_EXTERNAL,
            f"--format={parsers.COMMIT_FILES_FORMAT}", f"--max-count={max(count, 1) + 1}", ref, "--")
        commits = parsers.parse_commits_with_files(result.stdout)
        return tuple(commits[:count]), len(commits) > count

    async def compare(self, source: str, common: int = COMMON_HISTORY,
                      target: str | None = None) -> BranchComparison:
        """The commits only on `source` and only on the current branch since they
        diverged, each with its number of files; the common ancestor, what `source`
        changed since then, and the newest `common` commits both share, at least down
        to the oldest own commit of either side (M25: one list by time), with the "="
        commits paired across the sides.

        With --cherry-mark, "=" marks a commit whose change also exists on the other
        side under another id; "=" does not tell the side, so each side is asked
        for separately (--left-only / --right-only), with the same marking. File
        counts come from --numstat (entries counted, never git's translated text);
        merge commits count against their first parent.

        `target`: a local branch to compare with instead of the current one (M32:
        the merge destination need not be checked out); None: the current branch.
        """
        await self._validate_branch(source)
        ref = await self._source_ref(source)
        head = await self._target_ref(target)
        stats = ["-z", "--numstat", "--diff-merges=first-parent", *NO_EXTERNAL,
                 f"--format={parsers.COMMIT_FILES_FORMAT}"]
        log = ["log", "--left-right", "--cherry-mark", "--topo-order", *stats, f"--max-count={MAX_OUTGOING + 1}"]
        symmetric = f"{ref}...{head}"
        left_r, right_r, tip_r, target_r, messages_r = await asyncio.gather(
            self.git(*log, "--left-only", symmetric, "--"),
            self.git(*log, "--right-only", symmetric, "--"),
            self.git("rev-parse", "--verify", f"{ref}^{{commit}}"),
            self.git("rev-parse", "--verify", f"{head}^{{commit}}"),
            # The source's whole messages, for a pack's suggested message (owner,
            # 2026-12-21); no diff, so no textconv question.
            self.git("log", "-z", f"--format={parsers.MESSAGE_FORMAT}", "--left-only",
                     f"--max-count={MAX_OUTGOING}", symmetric, "--"),
        )
        source_commits = parsers.parse_commits_with_files(left_r.stdout)
        current_commits = parsers.parse_commits_with_files(right_r.stdout)
        tip, target_tip = tip_r.text.strip(), target_r.text.strip()

        base_entry, changes, shared = None, None, ()
        base = await self._merge_base(head, tip)
        if base is not None:
            count = max(common, 0)
            own = [c.when for c in (*source_commits[:MAX_OUTGOING], *current_commits[:MAX_OUTGOING])]
            if own:
                # Shared commits newer than the oldest own one; git's internal date
                # format ("@<seconds> <zone>"), never a localized date.
                since = await self.git("rev-list", "--count", f"--since=@{min(own) + 1} +0000", base, "--")
                count = max(count, min(int(since.text.strip() or 0), COMMON_HISTORY_MAX))
            base_r, shared_r = await asyncio.gather(
                self.git("log", "-1", "-z", f"--format={parsers.LOG_FORMAT}", base, "--"),
                self.git("log", "--topo-order", *stats, f"--max-count={count + 1}", base, "--"),
            )
            base_entry = parsers.parse_log(base_r.stdout)[0]
            shared = parsers.parse_commits_with_files(shared_r.stdout)
            common = count
            changes = ChangeSet(base, tip, await self._changed_files(base, tip))
        pairs = await self._pair_equivalents(source_commits[:MAX_OUTGOING], current_commits[:MAX_OUTGOING])
        brought_in, earlier = frozenset(), frozenset()
        if base is not None and source_commits and len(source_commits) <= MAX_OUTGOING:
            merge, earlier = await self._brought_in(base, tip, source_commits)
            brought_in = frozenset({merge}) if merge else frozenset()
        return BranchComparison(
            source=source,
            tip=tip,
            source_commits=source_commits[:MAX_OUTGOING],
            current_commits=current_commits[:MAX_OUTGOING],
            base=base_entry,
            changes=changes,
            truncated=max(len(source_commits), len(current_commits)) > MAX_OUTGOING,
            common=tuple(replace(c, equivalent=False) for c in shared[:common]),
            common_more=len(shared) > common,
            pairs=pairs,
            target_tip=target_tip,
            brought_in=brought_in,
            earlier=earlier,
            messages=parsers.parse_messages(messages_r.stdout),
        )

    async def _brought_in(self, base: str, tip: str,
                          commits: tuple[CompareCommit, ...]) -> tuple[str | None, frozenset[str]]:
        """M34 (owner, 2026-12-16): was the other branch merged into `tip` after they
        parted? Then their common ancestor `base` is not on tip's first-parent line
        (it came in through that merge), and tip's own commits from before the merge
        are not part of what a pack brings now (develop_local 1–4, squashed into
        develop as A, then develop merged into develop_local: the next pack is 5–8).
        Returns (that merge, the ids of those earlier commits); (None, ∅) otherwise
        or when the lists would be longer than the window shows."""
        cap = f"--max-count={MAX_OUTGOING + 1}"
        chain_r, path_r = await asyncio.gather(
            self.git("rev-list", "--first-parent", "--parents", cap, tip, "--not", base, "--"),
            self.git("rev-list", "--ancestry-path", cap, tip, "--not", base, "--"),
        )
        chain = [line.split() for line in chain_r.text.splitlines() if line.strip()]
        path = [line.strip() for line in path_r.text.splitlines() if line.strip()]
        if not chain or len(chain) > MAX_OUTGOING or len(path) > MAX_OUTGOING:
            return None, frozenset()
        oldest = chain[-1]
        if len(oldest) < 2 or oldest[1] == base:  # base on the first-parent line: never merged in
            return None, frozenset()
        since = set(path)
        merge = next((fields[0] for fields in reversed(chain) if fields[0] in since), None)
        earlier = frozenset(c.oid for c in commits if c.oid not in since)
        if merge is None or not earlier:
            return None, frozenset()
        return merge, earlier

    async def _pair_equivalents(self, left: tuple[CompareCommit, ...],
                                right: tuple[CompareCommit, ...]) -> tuple[tuple[str, str], ...]:
        """Which "=" commit of one side is the same change as which of the other (M25):
        git's --cherry-mark only marks them, so their patches are read (read-only,
        only the changed lines, no external diff or textconv) and compared."""
        sides = [[c.oid for c in commits if c.equivalent and not c.is_merge] for commits in (left, right)]
        if not all(sides) or any(len(oids) > MAX_PAIRED for oids in sides):
            return ()
        oids = [*sides[0], *sides[1]]
        for oid in oids:
            self._check_oid(oid)
        result = await self.git("log", "--no-walk=unsorted", "-p", "-U0", "--no-renames", *NO_EXTERNAL,
                                f"--format={parsers.PATCH_FORMAT}", *oids, "--")
        keys = {oid: patch_key(patch) for oid, patch in parsers.parse_patches(result.text).items()}
        return pair_equivalents({o: keys[o] for o in sides[0] if o in keys},
                                {o: keys[o] for o in sides[1] if o in keys})

    async def _single_parents(self, oids: list[str]) -> dict[str, str]:
        """Parent of each commit in `oids` (full ids). Merge and root commits are
        refused: the dry run and the cherry-pick need exactly one parent."""
        for oid in oids:
            self._check_oid(oid)
        result = await self.git("rev-list", "--no-walk=unsorted", "--parents", *oids, "--")
        parents = parsers.parse_parents(result.text)
        single = {}
        for oid in oids:
            if len(parents.get(oid, ())) != 1:
                raise ValueError(f"Commit {oid[:7]} is a merge commit or the first commit of "
                                 "its history: it cannot be cherry-picked here.")
            single[oid] = parents[oid][0]
        return single

    async def _untracked_in_the_way(self, oids: list[str]) -> list[str]:
        """Files on disk that Git does not track (untracked or ignored) at a path the
        commits `oids` write: git's cherry-pick has no --no-overwrite-ignore and
        replaces an ignored one without a word (a local .env against a committed
        one; security review 2026-12-14, the low left open after H1). Compared with
        the index and the disk, like `_overwrite_losses`. Commits with more than one
        parent (a cherry-pick started in a terminal with -m) are left to git."""
        if not oids:
            return []
        result = await self.git("rev-list", "--no-walk=unsorted", "--parents", *oids, "--")
        parents = parsers.parse_parents(result.text)
        written: set[str] = set()
        for oid in oids:
            if len(parents.get(oid, ())) != 1:
                continue
            diff = await self.git("diff-tree", "-r", "-z", "--name-only", "--no-renames", *NO_EXTERNAL,
                                  parents[oid][0], oid, "--")
            written.update(parsers.split_nul(diff.stdout))
        tracked = set(parsers.split_nul((await self.git("ls-files", "-z")).stdout))
        return sorted(p for p in written if p not in tracked and os.path.lexists(self.root / p))

    async def refuse_untracked_in_the_way(self, oids: list[str]) -> None:
        """ValueError naming every such file, before anything runs (also GroupRepo's
        cherry-pick, for every project before the first one runs)."""
        in_the_way = await self._untracked_in_the_way(oids)
        if in_the_way:
            one = len(in_the_way) == 1
            raise ValueError(
                f"Nothing was copied: {'this file' if one else f'these {len(in_the_way)} files'} on disk "
                f"{'is' if one else 'are'} not tracked by Git (new or ignored, a local .env for example), "
                f"and the commits would replace {'it' if one else 'them'}; Git would do it without asking, "
                f"and {'it' if one else 'they'} could not be recovered. Move or rename "
                f"{'it' if one else 'them'}, then try again: " + ", ".join(in_the_way) + ".")

    async def _waiting_picks(self) -> list[str]:
        """Full ids of the commits a stopped cherry-pick still has to copy
        (sequencer/todo, without the one it stopped at). Ids that are not plain
        hex, or that do not name a commit, are skipped."""
        try:
            todo = parsers.parse_sequencer_todo(self._paths["sequencer/todo"].read_text("utf-8", "replace"))
        except OSError:
            return []
        here = await self.git("rev-parse", "--verify", "-q", "CHERRY_PICK_HEAD", check=False)
        current = here.text.strip() if here.returncode == 0 else None
        waiting = []
        for short in todo:
            if not re.fullmatch(r"[0-9a-f]{4,64}", short):
                continue
            found = await self.git("rev-parse", "--verify", "-q", f"{short}^{{commit}}", check=False)
            oid = found.text.strip()
            if found.returncode == 0 and oid != current:
                waiting.append(oid)
        return waiting

    async def cherry_pick(self, oids: list[str], record_origin: bool) -> bool:
        """`git cherry-pick [-x] <oids>` (oldest first). True: all applied. False:
        stopped with conflicts, which the user resolves (then Continue or Abort).
        Refused, with nothing done, when a file on disk that Git does not track is
        where a commit writes (refuse_untracked_in_the_way)."""
        await self._single_parents(oids)
        await self._recheck()
        await self.refuse_untracked_in_the_way(oids)
        try:
            result = await self.git(*cherry_pick_args(oids, record_origin), category=A, check=False)
            return result.returncode == 0 or await self._stopped_with_conflicts(result)
        finally:
            self.request_refresh()

    # -- M38: the commit window (copy one commit, compare with a branch or a commit) ----

    async def copy_preview(self, oid: str, onto: str) -> CopyPreview:
        """Dry run of copying the commit `oid` onto the local branch `onto` (M38,
        approved 2026-12-22): `merge-tree --merge-base=<its parent> <onto> <oid>`,
        what a cherry-pick would do; nothing but unreachable objects written. Merge and root commits are refused (ValueError), as for
        cherry-pick."""
        parents = await self._single_parents([oid])
        ref = await self._target_ref(onto)
        state = self.state or await self.refresh()
        onto_oid = await self._commit_of(ref)
        files_r = await self.git("diff-tree", "-r", "-z", "--name-only", "--no-renames", *NO_EXTERNAL,
                                 parents[oid], oid, "--")
        files = tuple(parsers.split_nul(files_r.stdout))
        on_current = state.head.head == onto
        contained = await self.git("merge-base", "--is-ancestor", oid, onto_oid, check=False)
        if contained.returncode == 0:
            return CopyPreview(oid, onto, onto_oid, on_current, files, already=True)
        if contained.returncode != 1:
            raise GitError(contained)
        await self._recheck()  # merge-tree runs merge drivers
        result = await self.git("merge-tree", "--write-tree", "--name-only", "--messages", "-z",
                                f"--merge-base={parents[oid]}", onto_oid, oid, check=False)
        if result.returncode == 1:
            return CopyPreview(oid, onto, onto_oid, on_current, files,
                               conflicts=parsers.parse_merge_tree_conflicts(result.stdout))
        if result.returncode != 0:
            raise GitError(result)
        tree = (await self.git("rev-parse", "--verify", f"{onto_oid}^{{tree}}")).text.strip()
        return CopyPreview(oid, onto, onto_oid, on_current, files,
                           empty=parsers.parse_merge_tree_oid(result.stdout) == tree)

    async def copy_commit(self, oid: str, onto: str, onto_oid: str) -> str | None:
        """Copy the commit `oid` onto the local branch `onto` as one new commit, its
        message ending "(cherry picked from commit <id>)" (M38). Refused, with
        nothing changed, when `onto` is no longer at `onto_oid` (the commit the dry
        run saw), already has the commit, an operation is in progress or the
        identity is not set.

        - `onto` is the branch you are on: `git cherry-pick -x` (cherry_pick: files
          Git does not track where it writes are refused first). None: it stopped
          on conflicts, resolved as for any cherry-pick.
        - another local branch: without switching (M32's way): `merge-tree` clean,
          `commit-tree` keeping the commit's author and date (GIT_AUTHOR_* for that
          one command), `update-ref <onto> <new> <onto_oid>` (git refuses if it
          moved). Refused when it would conflict (switch to it to resolve) or
          change nothing, or when `onto` is open in another worktree.

        Returns the new commit's id."""
        self._check_oid(onto_oid)
        parents = await self._single_parents([oid])
        ref = await self._target_ref(onto)
        state = await self.refresh()
        if state.operation is not Operation.NONE:
            raise ValueError(f"Nothing was copied: a {state.operation.value} is in progress. Finish or abort it "
                             "first.")
        if not state.identity.complete:
            raise ValueError("Nothing was copied: set your name and email first (the copy names who made it).")
        if await self._commit_of(ref) != onto_oid:
            raise ValueError(f"Nothing was copied: {onto} changed since the dry run (a commit or a switch, for "
                             "example in a terminal). Check, then copy again.")
        contained = await self.git("merge-base", "--is-ancestor", oid, onto_oid, check=False)
        if contained.returncode == 0:
            raise ValueError(f"Nothing was copied: {onto} already has this commit.")
        if contained.returncode != 1:
            raise GitError(contained)
        if state.head.head == onto:
            if not await self.cherry_pick([oid], record_origin=True):
                return None
            return await self._head_oid()
        if ref in await self._checked_out_branches():
            raise ValueError(f"Nothing was copied: {onto} is open in another worktree (git worktree list), whose "
                             "files would stay behind. Copy it there.")
        await self._recheck()  # merge-tree runs merge drivers; commit-tree may sign
        tree_r = await self.git("merge-tree", "--write-tree", "--name-only", "--messages", "-z",
                                f"--merge-base={parents[oid]}", onto_oid, oid, check=False)
        if tree_r.returncode == 1:
            conflicts = parsers.parse_merge_tree_conflicts(tree_r.stdout)
            raise ValueError(f"Nothing was copied: conflicts expected in {', '.join(conflicts)}. Switch to {onto} "
                             "from the bar at the top to copy it there and resolve them.")
        if tree_r.returncode != 0:
            raise GitError(tree_r)
        tree = parsers.parse_merge_tree_oid(tree_r.stdout)
        if tree == (await self.git("rev-parse", "--verify", f"{onto_oid}^{{tree}}")).text.strip():
            raise ValueError(f"Nothing was copied: {onto} already has the same change.")
        source = await self.git("log", "-1", "-z", "--date=raw", f"--format={COPY_FORMAT}", oid, "--")
        name, email, date, message = parse_copy_source(source.stdout)
        with _private_tmp("gitcc-commit-", copy_message(message, oid).encode("utf-8")) as tmp:
            new = (await self.git("commit-tree", "-p", onto_oid, "-F", tmp, tree, category=A,
                                  author=author_env(name, email, date))).text.strip()
        self._check_oid(new)
        try:
            await self.git("update-ref", "-m", f"gitcc: copy {oid[:7]} onto {onto}", "--end-of-options", ref,
                           new, onto_oid, category=A)
        finally:
            self.request_refresh()
        return new

    async def resolve_commit(self, text: str) -> tuple[str, str]:
        """M38 Compare with…: what the user typed or chose, as (full id, words): a
        local branch ("develop"), a remote branch ("origin/main"), always by its full
        ref name (§3: never a tag of that name), or a commit id (4 to 64 hex
        characters; never revision syntax such as HEAD~2, a range or a:path). A
        branch wins over an id that looks the same ("cafe")."""
        text = text.strip()
        try:
            await self._validate_branch(text)
            ref = await self._source_ref(text)
        except ValueError as exc:
            if "are both called" in str(exc):  # a local and a remote branch: said, never guessed
                raise
            ref = None
        except GitError:
            ref = None
        if ref is not None:
            return await self._commit_of(ref), text
        if re.fullmatch(r"[0-9a-f]{4,64}", text):
            found = await self.git("rev-parse", "-q", "--verify", "--end-of-options", f"{text}^{{commit}}",
                                   check=False)
            if found.returncode == 0:
                oid = found.text.strip()
                self._check_oid(oid)
                return oid, f"commit {oid[:7]}"
        raise ValueError(f"No branch and no commit called {text!r} here.")

    async def find_commits(self, text: str, limit: int = 50) -> tuple[LogEntry, ...]:
        """M38: the commits whose message contains `text` (any case, as written: no
        pattern), on the local branches and the remote branches here, newest first;
        a commit id typed is found too, first."""
        text = text.strip()
        if not text:
            return ()
        found: list[LogEntry] = []
        if re.fullmatch(r"[0-9a-f]{4,64}", text):
            one = await self.git("log", "-1", "-z", f"--format={parsers.LOG_FORMAT}", "--end-of-options",
                                 f"{text}^{{commit}}", "--", check=False)
            if one.returncode == 0:
                found += parsers.parse_log(one.stdout)
        result = await self.git("log", "-z", f"--format={parsers.LOG_FORMAT}", "-i", "--fixed-strings",
                                f"--grep={text}", f"-n{limit}", "--branches", "--remotes", "--")
        seen = {e.oid for e in found}
        found += [e for e in parsers.parse_log(result.stdout) if e.oid not in seen]
        return tuple(found[:limit])

    async def branches_containing(self, oid: str) -> tuple[str, ...]:
        """M38, the commit window's title: the full ref names of the local and remote
        branches that hold the commit `oid` (as of the last fetch for the remote
        ones)."""
        self._check_oid(oid)
        result = await self.git("for-each-ref", "--format=%(refname)", f"--contains={oid}",
                                "refs/heads", "refs/remotes")
        return tuple(ref for ref in result.text.splitlines() if ref and not ref.endswith("/HEAD"))

    async def compare_commits(self, here: str, there: str, limit: int = MAX_OUTGOING) -> CommitsBetween:
        """M38 Compare with…: the commits `here` has that `there` has not, and the
        other way round (full ids), newest first, at most `limit` each. (Not
        `commits_between`: that name is the pipelines' restore point, M37.)"""
        for oid in (here, there):
            self._check_oid(oid)
        mine, theirs = await asyncio.gather(
            self.git("log", "-z", f"--format={parsers.LOG_FORMAT}", f"-n{limit + 1}", f"{there}..{here}", "--"),
            self.git("log", "-z", f"--format={parsers.LOG_FORMAT}", f"-n{limit + 1}", f"{here}..{there}", "--"))
        only_here, only_there = parsers.parse_log(mine.stdout), parsers.parse_log(theirs.stdout)
        return CommitsBetween(tuple(only_here[:limit]), tuple(only_there[:limit]),
                              len(only_here) > limit or len(only_there) > limit)

    async def continue_cherry_pick(self) -> bool:
        """Commit the resolved commit and go on with the next ones. No editor is
        ever opened (core.editor=true keeps the message as it is). False: stopped
        again, at a later commit. The commits still to copy are checked first, as
        at the start: a file created meanwhile where they write is never replaced."""
        await self._recheck()
        await self.refuse_untracked_in_the_way(await self._waiting_picks())
        try:
            result = await self.git("-c", "core.editor=true", "cherry-pick", "--continue",
                                    category=A, check=False)
            return result.returncode == 0 or await self._stopped_with_conflicts(result)
        finally:
            self.request_refresh()

    async def abort_cherry_pick(self) -> None:
        await self._recheck()  # restoring files runs smudge filters
        await self._action("cherry-pick", "--abort")

    async def _stopped_with_conflicts(self, failed) -> bool:
        """After a failed merge or cherry-pick: False if it stopped with conflicts (unmerged
        files, the user resolves them); any other failure raises GitError."""
        unmerged = await self.git("diff", "--name-only", "--diff-filter=U", "-z", *NO_EXTERNAL,
                                  NO_SUBMODULES)
        if unmerged.stdout.strip(b"\0"):
            return False
        raise GitError(failed)

    async def cherry_pick_progress(self) -> CherryPickProgress:
        """The commit a cherry-pick stopped at (CHERRY_PICK_HEAD) and how many are
        still waiting after it (sequencer/todo; absent for a single commit). Works
        whether the app or the terminal started the cherry-pick."""
        current = None
        result = await self.git("log", "-1", "-z", f"--format={parsers.LOG_FORMAT}",
                                "CHERRY_PICK_HEAD", "--", check=False)
        if result.returncode == 0:
            entries = parsers.parse_log(result.stdout)
            current = entries[0] if entries else None
        try:
            todo = parsers.parse_sequencer_todo(self._paths["sequencer/todo"].read_text("utf-8", "replace"))
        except OSError:
            todo = ()
        # The todo list may or may not still name the commit it stopped at.
        if todo and current is not None and current.oid.startswith(todo[0]):
            todo = todo[1:]
        return CherryPickProgress(current, len(todo))

    def set_compare_ref(self, remote_branch: str | None) -> None:
        """A remote branch chosen in the branch bar; its remote becomes the selected
        one. None: no remote branch (the selected remote stays)."""
        if remote_branch != self.compare_ref:
            self.compare_ref = remote_branch
            remotes = self.state.remotes if self.state else ()
            owner = next((r.name for r in remotes
                          if remote_branch and remote_branch.startswith(f"{r.name}/")), None)
            if owner is not None:
                self.selected_remote = owner
            self.request_refresh()

    def select_remote(self, name: str) -> None:
        """A remote chosen on any page (remote box, Push page): its branch with the
        current branch's name becomes the remote branch when it exists; otherwise
        there is none yet, and a push creates it. Every page follows the refresh."""
        state = self.state
        if state is None or state.remote(name) is None or name == self.selected_remote:
            return
        self.selected_remote = name
        mine = f"{name}/{state.head.head}" if state.head.head else None
        self.compare_ref = mine if mine in {b.name for b in state.remote_branches} else None
        self.request_refresh()