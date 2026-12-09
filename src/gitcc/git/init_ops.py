"""Clone and "New repository" (a local repository, its remote, and the link between
them). See CLAUDE.md §4.8.

Pure helpers (validation, names, command lists, clone progress) are unit-tested; the
async operations run them through the GitRunner. The command lists are the single
source for both the page's "Will run" preview and what actually runs.

These commands run without an open Repo, so they take the runner and explicit
working directories.
"""

from __future__ import annotations

import enum
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from gitcc import config

from . import parsers, urls
from .models import Category, Identity, RemoteHeads
from .runner import GitRunner
from .trust import hooks_off_env

A = Category.ACTION
NEUTRAL_CWD = Path("/")  # outside any repository: global/system config only

# ---------------------------------------------------------------------------
# Validation and names (pure)
# ---------------------------------------------------------------------------

_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*)://")
_HELPER = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*::")
_SCP = re.compile(r"^[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:\S+$")
_REMOTE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def check_remote_url(url: str) -> str | None:
    """Why `url` is not accepted, or None (CLAUDE.md §3).

    Allowed: ssh://, scp-style user@host:path, absolute local paths (also ~/...),
    https:// only if turned on (urls.https_allowed), and git:// only if enabled in
    `security.extra_protocols`.
    Everything else is refused, in particular transport helpers such as ext:: and
    fd::, which can run commands. Credentials are refused too (urls.credentials_problem):
    git would store them in clear text in .git/config.
    """
    url = url.strip()
    if not url:
        return "Enter a URL or a folder path."
    if url.startswith("-"):
        return "A URL cannot start with '-'."
    if _HELPER.match(url):
        return "Transport helpers such as ext:: or fd:: are not allowed."
    if any(ch.isspace() for ch in url) and not url.startswith(("/", "~")):
        return "A URL cannot contain spaces."
    scheme = _SCHEME.match(url)
    if scheme:
        name = scheme.group(1).lower()
        if name == "http":
            return "Unencrypted http:// is not allowed: use https:// or SSH."
        if name == "git" and "git" not in urls.extra_protocols():
            return urls.blocked_message("git")
        if name == "https" and not urls.https_allowed():
            return urls.blocked_message("https")
        if name not in ("https", "ssh", "git"):
            return "Only https://, ssh://, user@host:path and local folders are allowed."
        if len(url) <= len(scheme.group(0)):
            return "The URL has no host."
        return urls.credentials_problem(url)
    if url.startswith(("/", "~/")) or url == "~":
        return None
    problem = urls.credentials_problem(url)
    if problem:
        return problem
    if urls.ambiguous_host(url) is not None:  # milestone 24 audit, C1
        return urls.blocked_message(urls.AMBIGUOUS)
    if _SCP.match(url):
        return None
    return "Use https://…, ssh://…, user@host:path or an absolute folder path."


def normalize_remote_url(url: str) -> str:
    """Strip blanks; expand ~ in local paths (git does not)."""
    url = url.strip()
    if url.startswith("~"):
        return str(Path(url).expanduser())
    return url


def check_remote_name(name: str) -> str | None:
    if not _REMOTE_NAME.match(name):
        return "Use letters, digits, '.', '_' or '-' for the remote name."
    return None


def check_identity(name: str, email: str) -> str | None:
    """Why `name` / `email` cannot be the author of commits, or None. Git writes them
    into every commit as `Name <email>`: no line breaks, no angle brackets."""
    name, email = name.strip(), email.strip()
    if not name or not email:
        return "Enter both a name and an email."
    for label, value in (("name", name), ("email", email)):
        if any(c in value for c in "\n\r\0<>"):
            return f"The {label} cannot contain line breaks or angle brackets (< >)."
    if "@" not in email:
        return "The email needs an @ (for example name@example.com)."
    return None


def folder_name_from_url(url: str) -> str:
    """`.../website.git` -> `website`, `git@host:acme/app` -> `app`."""
    tail = re.split(r"[/:]", url.strip().rstrip("/"))[-1]
    return tail.removesuffix(".git")


def bare_dir_name(name: str) -> str:
    """Bare repositories conventionally end in .git: `notes` -> `notes.git`."""
    name = name.strip()
    return name if not name or name.endswith(".git") else f"{name}.git"


def suggest_remote_name(existing: list[str] | set[str]) -> str:
    """`repositories.default_remote` (origin) if free, else nas, nas2, ..."""
    default = config.current()["repositories.default_remote"]
    if default not in existing:
        return default
    for candidate in ("nas", *(f"nas{i}" for i in range(2, 100))):
        if candidate not in existing:
            return candidate
    return "backup"


def check_new_target(path: Path) -> str | None:
    """A clone or bare repository needs a path that does not exist or is an empty
    folder. Returns why not, or None."""
    if not path.exists():
        return None
    if not path.is_dir():
        return f"{path} exists and is not a folder."
    if any(path.iterdir()):
        return f"{path} is not empty."
    return None


def count_entries(folder: Path) -> int:
    try:
        return sum(1 for _ in folder.iterdir())
    except OSError:
        return 0


# ---------------------------------------------------------------------------
# Command lists (pure; shown as preview, then run)
# ---------------------------------------------------------------------------


def clone_args(url: str, path: Path, branch: str | None, identity: tuple[str, str] | None) -> list[str]:
    """`--config` writes the identity into the new repository right after git
    creates it, before anything is fetched or checked out. Submodules are never
    cloned: they would contact other servers and run their hooks and config."""
    args = ["clone", "--progress", "--no-recurse-submodules"]
    if identity:
        args += ["--config", f"user.name={identity[0]}", "--config", f"user.email={identity[1]}"]
    if branch:
        args += ["--branch", branch]
    return [*args, "--", url, str(path)]


def bare_init_args(branch: str, path: Path) -> list[str]:
    return ["init", "--bare", "-b", branch, "--", str(path)]


def add_remote_args(remote: str, location: str | Path, change_url: bool = False) -> list[str]:
    """Run in the local repository that will push to `location` (a URL or a folder;
    `change_url`: `remote` exists, the user confirmed to point it there)."""
    return ["remote", "set-url" if change_url else "add", remote, "--", str(location)]


# ---------------------------------------------------------------------------
# New repository: local repository ← link → remote (milestone 22, mockup M7b)
# ---------------------------------------------------------------------------


class RemoteKind(enum.Enum):
    NONE = "none"  # no remote for now
    URL = "url"  # an existing repository somewhere (GitHub, a bare one on the NAS)
    BARE = "bare"  # a new bare repository, created here
    PUSH_FOLDER = "push-folder"  # a new working repository that accepts pushes


@dataclass(frozen=True)
class NewRepository:
    """What "New repository" creates. `local` None: only a push target (a new bare
    repository or push folder, as the former Bare form did)."""

    local: Path | None
    initialize: bool  # local is not a Git repository yet: `git init` it
    local_branch: str  # initial branch when initializing
    kind: RemoteKind
    url: str | None = None  # RemoteKind.URL, normalized
    target: Path | None = None  # RemoteKind.BARE / PUSH_FOLDER, absolute
    target_branch: str = ""  # initial branch of a new remote repository
    remote: str | None = None  # the remote's name in the local repository
    change_url: bool = False  # `remote` exists in it; the user confirmed to re-point it
    identity: tuple[str, str] | None = None  # for the local repository only

    @property
    def location(self) -> str | None:
        """What the local repository's remote points to."""
        if self.kind is RemoteKind.URL:
            return self.url
        if self.kind in (RemoteKind.BARE, RemoteKind.PUSH_FOLDER) and self.target is not None:
            return str(self.target)
        return None

    @property
    def links(self) -> bool:
        return self.local is not None and self.kind is not RemoteKind.NONE


@dataclass(frozen=True)
class Step:
    """One git command and the folder it runs in."""
    cwd: Path
    args: list[str]


def new_repository_steps(plan: NewRepository) -> list[Step]:
    """The commands, in order: first the new remote repository (so a failure leaves
    the local folder as it was), then the local one, then the link. The same list is
    shown as "Will run" and then run."""
    steps = []
    if plan.kind is RemoteKind.BARE and plan.target is not None:
        steps.append(Step(NEUTRAL_CWD, bare_init_args(plan.target_branch, plan.target)))
    if plan.kind is RemoteKind.PUSH_FOLDER and plan.target is not None:
        steps += [Step(plan.target, ["init", "-b", plan.target_branch]),
                  Step(plan.target, ["config", "receive.denyCurrentBranch", "updateInstead"])]
    if plan.local is not None:
        if plan.initialize:
            steps.append(Step(plan.local, ["init", "-b", plan.local_branch]))
        if plan.identity:
            # --local --end-of-options: a name starting with "-" is a value, never an
            # option (milestone 24 audit), as in Repo.set_identity.
            steps += [Step(plan.local, ["config", "--local", "--end-of-options", "user.name", plan.identity[0]]),
                      Step(plan.local, ["config", "--local", "--end-of-options", "user.email", plan.identity[1]])]
        if plan.links and plan.remote and plan.location:
            steps.append(Step(plan.local, add_remote_args(plan.remote, plan.location, plan.change_url)))
    return steps


def _nested(a: Path, b: Path) -> bool:
    a, b = a.expanduser().absolute(), b.expanduser().absolute()
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


def new_repository_problem(plan: NewRepository) -> str | None:
    """Why `plan` cannot run, or None. Pure checks only; create_repository adds the
    checks that need git (what the folders are now)."""
    if plan.local is None and plan.kind not in (RemoteKind.BARE, RemoteKind.PUSH_FOLDER):
        return "Choose a local folder, or a new remote repository to create."
    if plan.local is not None:
        if not plan.local.is_absolute():
            return "Use an absolute path for the local folder."
        if plan.local.exists() and not plan.local.is_dir():
            return f"{plan.local} exists and is not a folder."
        if not plan.initialize and plan.kind is RemoteKind.NONE and not plan.identity:
            return "This folder is a Git repository already: choose a remote to connect, or open it."
    if plan.kind is RemoteKind.URL:
        problem = check_remote_url(plan.url or "")
        if problem:
            return problem
    if plan.kind in (RemoteKind.BARE, RemoteKind.PUSH_FOLDER):
        if plan.target is None or not plan.target.is_absolute():
            return "Choose where to create the remote repository (an absolute path)."
        if plan.kind is RemoteKind.BARE:
            problem = check_new_target(plan.target)
            if problem:
                return problem
        elif plan.target.exists() and not plan.target.is_dir():
            return f"{plan.target} exists and is not a folder."
        if plan.local is not None and _nested(plan.local, plan.target):
            # Inside the work tree, the remote's files would be listed, staged and
            # pushed as part of the local repository (and the other way round).
            return "The remote repository and the local folder must not be inside each other."
    if plan.links:
        problem = check_remote_name(plan.remote or "")
        if problem:
            return problem
    return None


class FolderKind(enum.Enum):
    NEW = "new"  # not inside any repository: can be initialized (created if missing)
    REPOSITORY = "repository"  # the top folder of a work tree
    INSIDE = "inside"  # inside a work tree (or a .git folder), not its top
    BARE = "bare"  # a bare repository, or inside one


@dataclass(frozen=True)
class FolderInfo:
    kind: FolderKind
    root: Path | None = None  # the work tree it is in (REPOSITORY, INSIDE)
    branch: str | None = None  # REPOSITORY: current branch (None when detached)
    remotes: tuple[str, ...] = ()  # REPOSITORY: its remote names


async def inspect_folder(runner: GitRunner, folder: Path) -> FolderInfo:
    """What `folder` is now, checked from its nearest existing parent."""
    probe = folder
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    result = await runner.run(
        ["rev-parse", "--is-bare-repository", "--is-inside-work-tree", "--show-toplevel"],
        cwd=probe, check=False)
    lines = result.text.splitlines()
    if lines[:1] == ["true"]:
        return FolderInfo(FolderKind.BARE)
    if lines[:2] == ["false", "false"]:
        return FolderInfo(FolderKind.INSIDE)  # inside a .git folder
    if lines[1:2] != ["true"] or len(lines) < 3:
        return FolderInfo(FolderKind.NEW)
    root = Path(lines[2])
    if not folder.exists() or root != folder.resolve():
        return FolderInfo(FolderKind.INSIDE, root)
    head = await runner.run(["symbolic-ref", "--quiet", "--short", "HEAD"], cwd=root, check=False)
    branch = head.text.strip() if head.returncode == 0 else None
    return FolderInfo(FolderKind.REPOSITORY, root, branch or None, tuple(await remote_names(runner, root)))


# ---------------------------------------------------------------------------
# Clone progress (stderr of `git clone --progress`, LC_ALL=C)
# ---------------------------------------------------------------------------

_PROGRESS = re.compile(r"^(?:remote: )?([A-Za-z ]+):\s+(\d+)% \((\d+)/(\d+)\)")


def parse_progress(line: str) -> tuple[str, float] | None:
    """"Receiving objects:  45% (450/1000), 1.2 MiB | 2 MiB/s" -> ("Receiving objects", 0.45)"""
    match = _PROGRESS.match(line.strip())
    if not match:
        return None
    return match.group(1).strip(), int(match.group(2)) / 100


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------


async def check_branch_name(runner: GitRunner, name: str) -> None:
    """Raises GitError/ValueError if `name` is not a plain valid branch name."""
    result = await runner.run(["check-ref-format", "--branch", name], cwd=NEUTRAL_CWD)
    if result.text.strip() != name:
        raise ValueError(f"Not a plain branch name: {name}")


async def default_branch(runner: GitRunner) -> str:
    """git's init.defaultBranch, else `repositories.default_branch`."""
    result = await runner.run(["config", "--get", "init.defaultBranch"], cwd=NEUTRAL_CWD, check=False)
    return result.text.strip() or config.current()["repositories.default_branch"]


async def global_identity(runner: GitRunner) -> Identity:
    """Identity that applies to a new repository without repo-level settings."""
    args = ["config", "--show-scope", "--show-origin", "--get"]
    name = await runner.run([*args, "user.name"], cwd=NEUTRAL_CWD, check=False)
    email = await runner.run([*args, "user.email"], cwd=NEUTRAL_CWD, check=False)
    return Identity(parsers.parse_config_value(name.text), parsers.parse_config_value(email.text))


async def ls_remote(runner: GitRunner, url: str) -> RemoteHeads:
    """Test connection: branches and default branch of `url`. Shown in the console
    (action category), because the user asked for it and it uses the network.
    The URL is checked here, not only in the form, so no caller can skip the check."""
    problem = check_remote_url(url)
    if problem:
        raise ValueError(problem)
    # From NEUTRAL_CWD: a repository that the home folder (or any other folder)
    # happens to be, e.g. versioned dotfiles, must not add its configuration.
    result = await runner.run(["ls-remote", "--symref", "--", url], cwd=NEUTRAL_CWD, category=A)
    return parsers.parse_ls_remote_symref(result.text)


async def remote_names(runner: GitRunner, repo: Path) -> list[str]:
    result = await runner.run(["remote"], cwd=repo)
    return result.text.split()


async def clone(
    runner: GitRunner,
    url: str,
    path: Path,
    branch: str | None,
    identity: tuple[str, str] | None,
    on_progress: Callable[[str, float], None] | None = None,
) -> Path:
    """Clone `url` into `path`. On failure or cancel, a folder this call created is
    removed again (never a folder that existed before).
    Runs from NEUTRAL_CWD with an absolute target, so a repository that the parent
    folder belongs to adds no configuration."""
    path = path.expanduser().absolute()
    problem = check_remote_url(url) or check_new_target(path)
    if problem:
        raise ValueError(problem)
    if branch:
        await check_branch_name(runner, branch)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Create the folder here, atomically (fails if it exists), so "created by this
    # call" is a fact, not a check made earlier: if another program created it
    # meanwhile, its files are never removed below. git clones into an empty folder.
    try:
        path.mkdir()
        created = True
    except FileExistsError:
        created = False  # an empty folder that existed before: never removed
        problem = check_new_target(path)
        if problem:
            raise ValueError(problem) from None

    def on_line(stream: str, text: str) -> None:
        progress = parse_progress(text) if stream == "stderr" else None
        if progress and on_progress:
            on_progress(*progress)

    try:
        # Hooks and Git LFS's network off (CLAUDE.md §3, "Hooks"): the clone's checkout
        # would run a post-checkout hook from the user's template or global hooks
        # folder, and a global LFS filter would download from a server .lfsconfig
        # names. In the environment, so nothing is written into the new repository.
        await runner.run(clone_args(url, path, branch, identity), cwd=NEUTRAL_CWD, category=A,
                         on_line=on_line, c_locale=True, extra_env=hooks_off_env())
    except BaseException:
        if created and path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        raise
    return path


async def create_repository(runner: GitRunner, plan: NewRepository) -> Path:
    """Run `plan` (new_repository_steps). Every check is made again here, so no
    caller can skip one: branch names with git, URL and names, and what the folders
    are now. Existing files in the local folder are never touched; a folder inside
    another work tree, or a bare repository, is never initialized. Returns the local
    folder, or the new remote repository when there is none."""
    problem = new_repository_problem(plan)
    if problem:
        raise ValueError(problem)
    if plan.local is not None and plan.initialize:
        await check_branch_name(runner, plan.local_branch)
    if plan.kind in (RemoteKind.BARE, RemoteKind.PUSH_FOLDER):
        await check_branch_name(runner, plan.target_branch)
    if plan.local is not None:
        info = await inspect_folder(runner, plan.local)
        if plan.initialize and info.kind is not FolderKind.NEW:
            where = f" {info.root}" if info.root else ""
            raise ValueError(f"{plan.local} is already inside the Git repository{where}.")
        if not plan.initialize and info.kind is not FolderKind.REPOSITORY:
            raise ValueError(f"{plan.local} is not the top folder of a Git repository.")
    if plan.kind is RemoteKind.PUSH_FOLDER:
        info = await inspect_folder(runner, plan.target)
        if info.kind is not FolderKind.NEW:
            raise ValueError(f"{plan.target} is already a Git repository or inside one.")

    if plan.kind is RemoteKind.BARE:
        plan.target.parent.mkdir(parents=True, exist_ok=True)
    if plan.kind is RemoteKind.PUSH_FOLDER:
        plan.target.mkdir(parents=True, exist_ok=True)
    if plan.local is not None:
        plan.local.mkdir(parents=True, exist_ok=True)
    for step in new_repository_steps(plan):
        await runner.run(step.args, cwd=step.cwd, category=A)
    return plan.local if plan.local is not None else plan.target
