"""Runs the system git, asynchronously. See CLAUDE.md §3 and §4.9.

Rules enforced here, so no caller can get them wrong:
- argument lists only, never a shell;
- no terminal prompts: stdin is /dev/null, GIT_TERMINAL_PROMPT=0, and the child runs
  in its own session (no controlling terminal), so ssh can never hang on a hidden
  prompt for a passphrase or a host-key confirmation. A key's passphrase comes from
  the user's ssh-agent (SSH_AUTH_SOCK; GNOME's asks in a window of its own), or from
  the system's graphical ssh-askpass, which ssh starts by its built-in path when
  DISPLAY is set and the program is installed (SSH_ASKPASS itself is dropped);
  without either ssh fails with a clear error. An unknown host key always fails
  (accepted once in a terminal);
- read-only queries use GIT_OPTIONAL_LOCKS=0, so background refreshes never take
  locks that would block the user's own git commands in a terminal;
- pathspecs are literal (GIT_LITERAL_PATHSPECS=1): no glob matching on file names;
- protocol whitelist on every call: only https, ssh and local folders (plus git://
  if enabled in the configuration); git refuses every other transport (git://,
  http://, ext::, fd::), whatever URL a .git/config or an insteadOf rewrite holds;
- git gets only the variables it needs from gitcc's own environment (an allowlist):
  nothing can redirect it to another repository, inject configuration, trace what
  it sends or start other programs;
- never recursing into submodules (`submodule.recurse=false`);
- a few settings fixed on every call (FIXED_CONFIG): parsed output, checkout
  protections, no https redirects;
- replace refs are ignored (GIT_NO_REPLACE_OBJECTS), so log and diff show the
  objects a push really sends;
- every command is reported through signals (for the console and the history), with
  credentials in URLs redacted.
"""

from __future__ import annotations

import asyncio
import os
import re
import shlex
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from gi.repository import GObject

from gitcc import system

from .models import Category, CommandRecord
from .urls import blocked_message, protocol_options

GIT = "git"
# User-info runs up to the *last* '@' before the path: git (like curl) accepts
# "https://u:p@ss@host/", and stopping at the first '@' would leave "ss" visible.
_URL_USERINFO = re.compile(r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.-]*://)(?P<userinfo>[^/?#\s]+)@")
# scp-style "a:b@c:path": git connects to "a" (everything before the first ':'), so
# "b" may be a mistyped password and "c" a host that is not the one used. Shown as
# "a:***:path": the real host stays visible, the rest is hidden (milestone 24 audit,
# C1: "evil.com:x@github.com:me/app.git" must never read as github.com). Such a URL is
# never contacted (urls.ambiguous_host). Same last-'@' rule as above.
_SCP_PASSWORD = re.compile(r"(?<![\w.:/@-])(?P<user>[A-Za-z0-9._-]+):(?P<password>[^\s/@]*(?:@[^\s/@]*)*)"
                           r"@(?P<host>[A-Za-z0-9.-]+:)")


def redact(text: str) -> str:
    """Hide credentials in URLs.

    http(s): the whole user-info part (tokens are often passed as user name).
    Other schemes (ssh://git@host): only a password after ':' is hidden.
    scp-style a:b@c:path: everything after the real host "a" ("a:***:path").
    """

    def repl(m: re.Match) -> str:
        scheme, userinfo = m["scheme"], m["userinfo"]
        if scheme.lower().startswith("http"):
            return f"{scheme}***@"
        if ":" in userinfo:
            return f"{scheme}{userinfo.split(':', 1)[0]}:***@"
        return m.group(0)

    text = _URL_USERINFO.sub(repl, text)
    return _SCP_PASSWORD.sub(lambda m: f"{m['user']}:***:", text)


# The only variables of gitcc's own environment that git gets (CLAUDE.md §3): what git
# and ssh need, nothing else. An allowlist, not a list of known dangers: GIT_DIR,
# GIT_CONFIG_*, GIT_ASKPASS, GIT_TRACE*, GIT_SSL_NO_VERIFY, GIT_CURL_VERBOSE,
# http_proxy, SSH_ASKPASS, LD_PRELOAD and whatever a future git or library reads all
# stay out by default.
_KEEP_ENV = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "LANG", "LANGUAGE", "TZ", "TMPDIR",
    "SSH_AUTH_SOCK", "SSH_AGENT_PID",  # the ssh-agent with the user's keys
    # git reads $XDG_CONFIG_HOME/git/config; gpg and agents keep sockets in the runtime dir
    "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR", "XDG_CACHE_HOME", "XDG_DATA_HOME",
    "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM",  # the user's choice (and test isolation)
    "GIT_SSH", "GIT_SSH_COMMAND", "GIT_SSH_VARIANT",  # the user's own ssh setup
    "GNUPGHOME", "DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS",  # signing: pinentry
})
_KEEP_ENV_PATTERN = re.compile(r"LC_[A-Z_]+")


# Submodules are out of scope (CLAUDE.md §1): with submodule.recurse set in a
# repository's configuration, switch, merge, restore and cherry-pick would work inside
# the submodules too, with the submodules' own configuration (filters, hooks), which
# the trust check does not read.
NO_SUBMODULE_RECURSION = ("-c", "submodule.recurse=false")

# Settings that gitcc fixes on every call, whatever the repository's or the user's
# configuration says (CLAUDE.md §3, "Fixed settings"):
# - output that gitcc parses or checks: the root commit's files are listed by
#   `git log --name-only` (log.showRoot=false would hide them from the paths a push
#   sends, and from the sensitive files check); no gpg output mixed into log output;
#   messages in UTF-8; no color codes;
# - checkout protections: no path of a tree may write into .git through names that a
#   case-insensitive, HFS+ or NTFS/SMB file system (a NAS share) maps onto it;
# - no https redirect to another host: the URL shown is the URL used;
# - no automatic maintenance: commit, merge and fetch would start `git maintenance
#   run --auto` / `git gc --auto`, which run what the repository's gc settings name
#   (gc.recentObjectsHook, a shell command), outside gitcc's checks and process
#   group (security review 2026-12-14, C1). gitcc never needs it.
FIXED_CONFIG = (
    "-c", "log.showRoot=true",
    "-c", "log.showSignature=false",
    "-c", "i18n.logOutputEncoding=UTF-8",
    "-c", "color.ui=never",
    "-c", "color.diff=never",
    "-c", "color.branch=never",
    "-c", "core.protectHFS=true",
    "-c", "core.protectNTFS=true",
    "-c", "http.followRedirects=false",
    "-c", "gc.auto=0",
    "-c", "maintenance.auto=false",
)


def clean_environment(environ: Mapping[str, str]) -> dict[str, str]:
    """Only the variables of `environ` that git and ssh need (_KEEP_ENV): nothing
    that would make git work on another repository, add configuration, trace what
    it sends, or start other programs. PATH keeps only its absolute folders
    (system.absolute_path: git starts ssh and its helpers through it, with the
    repository's root as current folder); dropped when none is left, so git and
    ssh use their built-in default (absolute folders too), never an empty PATH,
    which means the current folder."""
    env = {
        key: value for key, value in environ.items()
        if key in _KEEP_ENV or _KEEP_ENV_PATTERN.fullmatch(key)
    }
    if "PATH" in env:
        env["PATH"] = system.absolute_path(env["PATH"])
        if not env["PATH"]:
            del env["PATH"]
    return env


def display_command(argv: list[str]) -> str:
    """Shell-quoted, redacted command line as shown in the console."""
    return redact(shlex.join(argv))


@dataclass(frozen=True)
class GitResult:
    argv: list[str]
    returncode: int
    stdout: bytes
    stderr: str

    @property
    def text(self) -> str:
        return self.stdout.decode("utf-8", "surrogateescape")


class GitError(Exception):
    def __init__(self, result: GitResult):
        self.result = result
        message = result.stderr.strip() or f"git exited with code {result.returncode}"
        super().__init__(message)

    @property
    def summary(self) -> str:
        """The most useful single line of git's error output (skips hints)."""
        lines = [line for line in str(self).splitlines() if line.strip()]
        for line in lines:
            if line.startswith(("fatal:", "error:")):
                return line
        return next((line for line in lines if not line.startswith("hint:")), str(self))

    @property
    def is_lock_error(self) -> bool:
        return ".lock" in self.result.stderr and "exists" in self.result.stderr

    @property
    def lock_path(self) -> str | None:
        """The lock file named in "Unable to create '/x/.git/index.lock': File exists."."""
        match = re.search(r"'([^']+\.lock)'", self.result.stderr)
        return match.group(1) if match else None

    @property
    def explanation(self) -> str | None:
        """What went wrong and what to do, in plain words, for common failures."""
        stderr = self.result.stderr
        # The protocol whitelist (CLAUDE.md §3): "fatal: transport 'git' not allowed".
        blocked = re.search(r"transport '([^']+)' not allowed", stderr)
        if blocked:
            return blocked_message(blocked.group(1))
        for needles, text in _EXPLANATIONS:
            if any(needle in stderr for needle in needles):
                return text
        return None


def explain(exc: Exception) -> str:
    """What to tell the user about a failure: the plain-words explanation when there
    is one, else git's most useful line; other errors (gitcc's own refusals) as they
    are. Everywhere, also per project in group mode (CLAUDE.md §4.16, owner
    2026-12-07)."""
    if isinstance(exc, GitError):
        return exc.explanation or exc.summary
    return str(exc)


# Matched on the English messages of ssh (never translated) and git. With another
# locale git's own messages may be translated: then no explanation is found and the
# user sees git's message only, which is still correct.
_EXPLANATIONS: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("Host key verification failed",),
        "The server's SSH host key is not known yet, and gitcc never accepts one "
        "automatically. Connect once from a terminal to check and accept it "
        "(for example: ssh -T git@github.com), then try again.",
    ),
    (
        ("Permission denied (publickey",),
        "The server refused your SSH key. Check that the key is loaded "
        "(ssh-add -l) and added to your account on the server.",
    ),
    (
        ("terminal prompts disabled", "could not read Username", "could not read Password",
         "Authentication failed"),
        "The server asked for a user name and password. gitcc never shows password "
        "prompts: set up a credential helper (for example GNOME Keyring) or use SSH.",
    ),
    (
        ("Could not resolve host", "Could not resolve hostname"),
        "The server could not be found. Check the network connection and the remote URL.",
    ),
    (
        ("(fetch first)", "(non-fast-forward)"),
        "The remote branch has commits that your branch does not have. "
        "Pull first, then push again.",
    ),
    (
        # Also an ignored file: switch and merge run with --no-overwrite-ignore
        # (security review 2026-12-14, H1).
        ("untracked working tree files would be overwritten",),
        "Files on disk that Git does not track (new or ignored files, a local .env for "
        "example) would be replaced by the other version, and they cannot be recovered. "
        "Nothing was changed. Move or rename the files Git lists below, then try again.",
    ),
)


class GitRunner(GObject.Object):
    """Executes git commands and announces them for the console and history."""

    __gsignals__ = {
        # (CommandRecord)
        "command-started": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        # (CommandRecord, stream "stdout"/"stderr", text)
        "command-output": (GObject.SignalFlags.RUN_FIRST, None, (object, str, str)),
        # (CommandRecord)
        "command-finished": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
    }

    def __init__(self) -> None:
        super().__init__()
        base = clean_environment(os.environ)
        base["GIT_TERMINAL_PROMPT"] = "0"
        # Paths come from git output, never typed patterns: a file called "[ab].py"
        # must not also match "a.py" when it is staged or discarded.
        base["GIT_LITERAL_PATHSPECS"] = "1"
        # Replace refs (refs/replace/*) change what log and diff show, but a push
        # sends the real objects: the Push page must list what really goes out.
        base["GIT_NO_REPLACE_OBJECTS"] = "1"
        # Partial clones: no download of missing objects behind the user's back
        # (git >= 2.44; older versions ignore it, see the residual risks in CLAUDE.md §3).
        base["GIT_NO_LAZY_FETCH"] = "1"
        self._env_action = base
        self._env_query = {**base, "GIT_OPTIONAL_LOCKS": "0"}
        # git by its absolute path, found in PATH's absolute folders only (security
        # review 2026-12-14, (b)): never a `git` file of the folder git runs in.
        # None: every command fails as "git not found" (exit 127).
        self._git = system.find_git(base.get("PATH", ""))

    async def run(
        self,
        args: list[str],
        *,
        cwd: str | os.PathLike,
        category: Category = Category.QUERY,
        check: bool = True,
        on_line: Callable[[str, str], None] | None = None,
        c_locale: bool = False,
        literal_pathspecs: bool = True,
        hidden_config: tuple[str, ...] = (),
        extra_env: Mapping[str, str] | None = None,
    ) -> GitResult:
        """Run `git <args>` in `cwd` and return its result.

        Queries: stdout is collected silently (it can be large, e.g. status).
        Actions: stdout and stderr are streamed to the console line by line, and to
        `on_line(stream, text)` if given (e.g. clone progress).
        `c_locale`: LC_ALL=C, only for commands whose human-readable output is parsed.
        `literal_pathspecs` False: for the few commands that refuse the "literal"
        pathspec magic and take plain paths anyway (check-ignore).
        `hidden_config`: more internal `-c` options, not shown in the console
        (e.g. Repo's `core.fsmonitor=false`).
        `extra_env`: internal environment overrides (e.g. an empty GIT_PROXY_COMMAND
        for an untrusted repository, see trust.py).
        Cancelling the awaiting task terminates git and everything it started.
        Raises GitError when `check` is true and git exits with non-zero.
        """
        # Read at every call, so "Reload configuration" applies to the protocols too.
        argv = [self._git or GIT, "-c", "core.quotepath=false", *NO_SUBMODULE_RECURSION, *FIXED_CONFIG,
                *protocol_options(), *hidden_config, *args]
        shown = [GIT, *args]  # internal -c options are not interesting to the user
        record = CommandRecord(
            argv=shlex.split(display_command(shown)),
            cwd=str(cwd),
            category=category,
        )
        self.emit("command-started", record)

        env = self._env_query if category is Category.QUERY else self._env_action
        if c_locale:
            env = {**env, "LC_ALL": "C"}
        if not literal_pathspecs:
            env = {k: v for k, v in env.items() if k != "GIT_LITERAL_PATHSPECS"}
        if extra_env:
            env = {**env, **extra_env}
        try:
            if self._git is None:  # never "git" looked up relative to cwd
                raise FileNotFoundError("git was not found in the folders of PATH")
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=os.fspath(cwd),
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **system.subprocess_options(),  # own session, no controlling terminal
            )
        except OSError as exc:  # git missing, cwd vanished, ...
            result = GitResult(argv, 127, b"", str(exc))
            self._finish(record, result)
            if check:
                raise GitError(result) from exc
            return result

        stream_stdout = category is Category.ACTION
        out_task = asyncio.create_task(self._read(proc.stdout, record, "stdout", stream_stdout, on_line))
        err_task = asyncio.create_task(self._read(proc.stderr, record, "stderr", True, on_line))
        try:
            stdout, stderr = await asyncio.gather(out_task, err_task)
            returncode = await proc.wait()
        except asyncio.CancelledError:
            # The user cancelled (e.g. a clone). git runs in its own session, so its
            # process group also holds the helpers it started (ssh, index-pack).
            system.terminate_process_group(proc.pid)
            out_task.cancel()
            err_task.cancel()
            await proc.wait()
            self._emit_line(record, "stderr", b"Cancelled by the user")
            self._finish(record, GitResult(argv, proc.returncode, b"", "Cancelled by the user"))
            raise

        result = GitResult(argv, returncode, stdout, redact(stderr.decode("utf-8", "replace")))
        self._finish(record, result)
        if check and returncode != 0:
            raise GitError(result)
        return result

    async def _read(
        self,
        stream: asyncio.StreamReader,
        record: CommandRecord,
        name: str,
        emit: bool,
        on_line: Callable[[str, str], None] | None = None,
    ) -> bytes:
        """Read a pipe to the end; optionally emit complete lines as they arrive.

        Git progress output uses carriage returns, so both '\\r' and '\\n' end a line.
        """
        chunks: list[bytes] = []
        pending = b""
        while chunk := await stream.read(4096):
            chunks.append(chunk)
            if not emit:
                continue
            pending += chunk
            *lines, pending = re.split(rb"[\r\n]", pending)
            for line in lines:
                if line.strip():
                    self._emit_line(record, name, line, on_line)
        if emit and pending.strip():
            self._emit_line(record, name, pending, on_line)
        return b"".join(chunks)

    def _emit_line(
        self,
        record: CommandRecord,
        stream: str,
        line: bytes,
        on_line: Callable[[str, str], None] | None = None,
    ) -> None:
        text = redact(line.decode("utf-8", "replace"))
        record.output.append((stream, text))
        self.emit("command-output", record, stream, text)
        if on_line is not None:
            on_line(stream, text)

    def _finish(self, record: CommandRecord, result: GitResult) -> None:
        record.finished = time.time()
        record.exit_code = result.returncode
        self.emit("command-finished", record)