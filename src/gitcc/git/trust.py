"""Programs that a repository's own configuration makes git run, and hooks. See
CLAUDE.md §3 ("Programs from the repository's own configuration", "Hooks").

A repository someone else prepared (an archive, a copied folder: not a clone) can
carry a .git/config that names programs. Git runs them on its own: clean filters on
every `git status`, merge drivers in the merge preview, an SSH command on fetch and
push. Any of them could read the files and send them anywhere.

Until the user trusts the repository, gitcc turns every such setting off on each
command it runs: neutral values passed as GIT_CONFIG_COUNT / GIT_CONFIG_KEY_<n> /
GIT_CONFIG_VALUE_<n> (not `-c key=value`: git splits `-c` at the first '=', and a
subsection such as `filter "a=b"` may contain one), and an empty GIT_PROXY_COMMAND
(the only way to turn off a configured core.gitProxy). Settings that have no neutral
value (a certificate authority or a proxy for https) block fetch, pull and push
instead. Trust is stored as a fingerprint of exactly these settings: if they change,
the repository is untrusted again.

Every repository setting that is neither handled here nor on the short list of
harmless keys (_HARMLESS) is `unknown`: gitcc cannot turn it off, so it is reported
and blocks fetch, pull and push until trusted. A new Git version or another tool can
add settings that run programs: they end up here instead of slipping through.

Hooks are a separate, explicit choice: `core.hooksPath=/dev/null` on every command,
in every repository, unless the user turned hooks on for that repository; the choice
holds for exactly the hooks (and Git LFS servers, which its pre-push hook uploads to)
seen then (`hooks_fingerprint`).

Only the repository's own scopes count (local, worktree, and files they include):
the user's global and system configuration is the user's own (its hooks, too, run
only where hooks are turned on).

Pure functions (no I/O, no GTK) except `list_hooks`, which reads the hooks folder.
"""

from __future__ import annotations

import hashlib
import os
import shlex
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .urls import allowed_transports, redact

REPO_SCOPES = ("local", "worktree")

# Where hooks go when they are turned off: no file "/dev/null/<hook>" can exist.
NO_HOOKS = "/dev/null"

# (section, variable) -> value that turns the program off. Section and variable
# names are lower case (as git prints them); any subsection is kept as written.
_NEUTRAL = {
    ("filter", "clean"): "",  # an empty filter command means "no filter"
    ("filter", "smudge"): "",
    ("filter", "process"): "",
    ("merge", "driver"): "false",  # a failing driver: the merge reports a conflict
    ("diff", "command"): "",  # also covered by --no-ext-diff
    ("diff", "textconv"): "",  # also covered by --no-textconv
    ("diff", "external"): "",
    ("core", "sshcommand"): "ssh",
    ("core", "askpass"): "",
    ("core", "alternaterefscommand"): "",
    ("credential", "helper"): "",  # an empty value clears the list of helpers
    ("gpg", "program"): "gpg",
    ("remote", "uploadpack"): "git-upload-pack",
    ("remote", "receivepack"): "git-receive-pack",
    ("http", "sslverify"): "true",  # not a program, but turns off https certificate checks
    # Git LFS programs (run by a global LFS filter too): custom transfer agents and
    # extensions. Empty: no agent, so the transfer fails instead of running it.
    ("lfs", "path"): "",  # lfs.customtransfer.<name>.path
    ("lfs", "standalonetransferagent"): "",
    ("lfs", "clean"): "",  # lfs.extension.<name>.clean
    ("lfs", "smudge"): "",
}
# gpg.<format>.program: the default program of each signature format.
_GPG_FORMATS = {"openpgp": "gpg", "x509": "gpgsm", "ssh": "ssh-keygen"}
_GPG_KEY_COMMAND = ("gpg", "defaultkeycommand")  # gpg.ssh.defaultKeyCommand

# No neutral value exists (a `-c` cannot restore "the system's certificate store" or
# "the proxy from the environment"), so while untrusted they block fetch, pull and
# push: with a certificate authority of their choice and a proxy (or a forced
# address), whoever prepared the repository could read a push to the URL shown.
_BLOCK_NETWORK = {
    ("http", "sslcainfo"),
    ("http", "sslcapath"),
    ("http", "proxy"),
    ("http", "curloptresolve"),
    ("remote", "proxy"),
    # A remote helper (`vcs = ext` runs the "URL" as a command): the URL check of
    # Repo sees a harmless path while git starts the helper. Repo also refuses
    # remotes with a helper when trusted (gitcc uses only SSH, https and folders).
    ("remote", "vcs"),
}

# protocol.<name>.allow from the repository would win over gitcc's
# `-c protocol.allow=never` (git reads the per-protocol key first, from any scope):
# with `protocol.ext.allow=always` an `ext::` remote runs any command. The neutral
# value is "never"; the allowed protocols need none (gitcc's own `-c` for the same
# key comes last and wins).
_PROTOCOL_ALLOW = ("protocol", "allow")

# Where Git LFS sends file contents (also read from .lfsconfig, see Repo). LFS
# uploads in its pre-push hook, so they are part of the hooks choice
# (hooks_fingerprint): turning hooks on also means trusting where they send.
_LFS_ENDPOINTS = {("lfs", "url"), ("lfs", "pushurl"), ("remote", "lfsurl"), ("remote", "lfspushurl")}

# Keys of the repository's own configuration that run no program in the commands
# gitcc uses and send nothing anywhere: section -> variable names ("*": any), for
# any subsection. Written by git itself (init, clone, branch, remote), by git-lfs,
# VS Code (branch.<name>.vscode-merge-base) and GitHub CLI (remote.<name>.gh-resolved),
# or common choices of the user. Everything else, unless handled above, is unknown
# (unknown_settings). Editors, pagers and diff/merge tools are left out on purpose:
# gitcc never needs them, so a repository setting them is worth a look.
_HARMLESS: dict[str, frozenset[str]] = {section: frozenset(names) for section, names in {
    "core": (
        "repositoryformatversion", "filemode", "bare", "logallrefupdates", "ignorecase",
        "precomposeunicode", "symlinks", "autocrlf", "eol", "safecrlf", "checkroundtripencoding",
        "worktree", "sparsecheckout", "sparsecheckoutcone", "untrackedcache", "splitindex",
        "commitgraph", "multipackindex", "compression", "loosecompression", "longpaths", "checkstat",
        "trustctime", "abbrev", "quotepath", "whitespace", "excludesfile", "attributesfile",
        "preloadindex", "fsync", "fsyncmethod", "deltabasecachelimit", "packedgitlimit",
        "packedgitwindowsize", "bigfilethreshold", "sharedrepository", "warnambiguousrefs",
        "hidedotfiles", "fscache",
        "protecthfs", "protectntfs",  # forced true on every call (runner.FIXED_CONFIG)
        "fsmonitor", "fsmonitorhookversion",  # checked separately (Repo._check_fsmonitor)
    ),
    "extensions": ("objectformat", "worktreeconfig", "refstorage", "preciousobjects", "noop"),
    "remote": ("*",),  # except _NOT_HARMLESS; programs and proxies are handled above
    "remotes": ("*",),
    "branch": ("*",),  # except _NOT_HARMLESS
    "submodule": ("*",),  # except _NOT_HARMLESS; gitcc never recurses (CLAUDE.md §3)
    "user": ("*",), "author": ("*",), "committer": ("*",), "init": ("*",), "clone": ("*",),
    "checkout": ("*",), "worktree": ("*",), "sparse": ("*",), "push": ("*",), "alias": ("*",),
    "color": ("*",), "advice": ("*",), "gui": ("*",), "i18n": ("*",), "log": ("*",),
    "format": ("*",), "pretty": ("*",), "column": ("*",), "versionsort": ("*",), "tag": ("*",),
    "index": ("*",), "feature": ("*",),
    # gc, pack, maintenance name by name: gc.recentObjectsHook is a shell command (run
    # by gc and pack-objects), so "*" would let it through unreported (security
    # review 2026-12-14, C1). Automatic gc and maintenance are off on every call
    # (runner.FIXED_CONFIG) anyway; a hook or a key added later is "unknown".
    "gc": ("aggressivedepth", "aggressivewindow", "auto", "autopacklimit", "autodetach",
           "bigpackthreshold", "writecommitgraph", "logexpiry", "packrefs", "cruftpacks",
           "maxcruftsize", "pruneexpire", "worktreepruneexpire", "reflogexpire",
           "reflogexpireunreachable", "rerereresolved", "rerereunresolved"),
    "pack": ("window", "depth", "windowmemory", "compression", "allowpackreuse", "island",
             "islandcore", "deltacachesize", "deltacachelimit", "threads", "indexversion",
             "packsizelimit", "usebitmaps", "usebitmapboundarytraversal", "usesparse",
             "preferbitmaptips", "writebitmaps", "writebitmaphashcache", "writebitmaplookuptable",
             "readreverseindex", "writereverseindex", "usepathwalk"),
    "maintenance": ("auto", "autodetach", "strategy", "enabled", "schedule"),
    "commitgraph": ("*",), "fsck": ("*",), "rerere": ("*",), "notes": ("*",), "stash": ("*",),
    "rebase": ("*",), "am": ("*",), "apply": ("*",), "blame": ("*",), "mailmap": ("*",),
    "safe": ("*",), "trace2": ("*",),  # trace2: read from global/system only anyway
    "fetch": ("prune", "writecommitgraph", "parallel", "output", "showforcedupdates",
              "fsckobjects", "recursesubmodules", "unpacklimit", "negotiationalgorithm", "all"),
    "pull": ("rebase", "ff"),
    "merge": ("conflictstyle", "ff", "renames", "renamelimit", "directoryrenames", "log", "stat",
              "autostash", "verifysignatures", "defaulttoupstream", "renormalize", "branchdesc",
              "name", "recursive"),  # name, recursive: of merge.<driver>
    "diff": ("renames", "renamelimit", "algorithm", "colormoved", "colormovedws", "mnemonicprefix",
             "noprefix", "indentheuristic", "statgraphwidth", "statnamewidth", "submodule",
             "ignoresubmodules", "wserrorhighlight", "context", "interhunkcontext",
             "suppressblankempty", "dirstat", "orderfile", "autorefreshindex", "relative",
             "binary", "xfuncname", "funcname", "cachetextconv", "wordregex"),  # of diff.<driver>
    "status": ("showuntrackedfiles", "relativepaths", "short", "branch", "aheadbehind", "renames",
               "renamelimit", "showstash", "displaycommentprefix"),
    "commit": ("gpgsign", "template", "verbose", "cleanup", "status"),
    "gpg": ("format", "mintrustlevel", "allowedsignersfile", "revocationfile"),
    # Not followredirects: gitcc turns redirects off (runner.FIXED_CONFIG), and a
    # per-URL http.<url>.followRedirects would win over that.
    "http": ("postbuffer", "lowspeedlimit", "lowspeedtime", "version", "maxrequests",
             "sslbackend", "emptyauth", "schannelcheckrevoke"),
    "credential": ("username", "usehttppath"),
    "receive": ("denycurrentbranch", "denynonfastforwards", "denydeletes", "fsckobjects",
                "unpacklimit", "autogc", "updateserverinfo", "shallowupdate"),
    "transfer": ("fsckobjects", "credentialsinurl", "unpacklimit"),
    "filter": ("required",),  # of filter.<driver>; its programs are handled above
    "lfs": ("repositoryformatversion", "access", "locksverify", "contenttype", "fetchinclude",
            "fetchexclude", "concurrenttransfers", "activitytimeout", "dialtimeout", "tlstimeout",
            "keepalive", "setlockablereadonly", "skipdownloaderrors", "allowincompletepush"),
    "include": ("path",), "includeif": ("path",),  # their settings are listed one by one
    "url": ("insteadof", "pushinsteadof"),  # get-url shows the rewritten URL (CLAUDE.md §3)
    "protocol": ("allow",),  # handled above: allowed protocols need nothing
}.items()}
_NOT_HARMLESS = {
    ("remote", "promisor"), ("remote", "partialclonefilter"),  # lazy downloads (partial clone)
    # A mirror fetches into refs/*: with --prune, Fetch would delete local branches.
    ("remote", "mirror"),
    ("remote", "prunetags"),  # --prune would delete local tags
    ("branch", "mergeoptions"),  # options for every merge into the branch
    ("submodule", "update"),  # "!command" for `git submodule update`
}

# core.gitProxy keeps the *first* value it finds, so a `-c` cannot override it;
# an empty GIT_PROXY_COMMAND in the environment can (CLAUDE.md §3).
_GIT_PROXY = ("core", "gitproxy")
_HOOKS_PATH = ("core", "hookspath")
_INCLUDE_PATH = "path"  # include.path, includeIf.<condition>.path


@dataclass(frozen=True)
class ProgramSetting:
    key: str  # as git prints it: "filter.lfs.clean"
    value: str | None


@dataclass(frozen=True)
class RepoPrograms:
    """What the repository's own configuration would run.

    `known` False: the configuration could not be read (or not yet): nothing is
    trusted, hooks stay off and network commands are refused.
    """

    settings: tuple[ProgramSetting, ...] = ()
    hooks: tuple[str, ...] = ()  # names of executable hooks in the repository's hooks folder
    fingerprint: str = ""  # of settings and unknown: changes whenever one changes
    known: bool = True
    # Hooks folder or included configuration files inside the work tree: a switch,
    # pull or merge can change them, and git uses the new version in that same
    # command, before gitcc can ask again. Shown in the dialogs.
    worktree_sources: tuple[str, ...] = ()
    # Settings that are neither handled nor harmless (_HARMLESS): not turned off.
    unknown: tuple[ProgramSetting, ...] = ()
    # Git LFS servers: settings, and files of the work tree as (label, sha256 or
    # object id), e.g. .lfsconfig. Part of the hooks choice, not of `fingerprint`.
    lfs: tuple[ProgramSetting, ...] = ()
    files: tuple[tuple[str, str], ...] = ()
    # Of the hooks and the LFS servers: turning hooks on holds for exactly these.
    hooks_fingerprint: str = ""
    # Configuration files of the work tree included by the repository's own
    # configuration (worktree_includes), and (path, sha256) of their content: part
    # of `fingerprint`, so any change of the file asks again.
    includes: tuple[ProgramSetting, ...] = ()
    include_files: tuple[tuple[str, str], ...] = ()
    # Keys whose value names a file of the work tree (`filter.x.clean = ./tools/x.sh`,
    # a CA file in the repository): trusting the setting does not cover that file,
    # which a pull or switch can change without gitcc asking again. Marked in the
    # dialog only, not part of `fingerprint` (worktree_programs).
    worktree_programs: tuple[str, ...] = ()

    @property
    def empty(self) -> bool:
        """No setting to trust (hooks are a separate choice)."""
        return not self.settings and not self.unknown and not self.includes

    @property
    def network_blockers(self) -> tuple[str, ...]:
        """Keys that block fetch, pull and push while untrusted (_BLOCK_NETWORK, every
        unknown setting, and includes of work-tree files)."""
        return (tuple(s.key for s in self.settings if _blocks_network(s.key))
                + tuple(s.key for s in self.unknown) + tuple(s.key for s in self.includes))

    def describe(self) -> list[str]:
        """One line per setting, for the review dialog. A setting that runs or reads a
        file of the work tree says so (worktree_programs)."""
        def mark(s: ProgramSetting) -> str:
            return (" (runs a file of the work tree: a pull or switch can change it unasked)"
                    if s.key in self.worktree_programs else "")

        lines = [_line(s) + mark(s) for s in self.settings]
        lines += [_line(s) + " (unknown to gitcc: it cannot turn it off)" + mark(s) for s in self.unknown]
        lines += [_line(s) + " (a file of the work tree: a pull or switch can change it)"
                  for s in self.includes]
        return lines

    def describe_hooks(self) -> list[str]:
        """One line per hook and Git LFS server, for the hooks dialog."""
        lines = [f"hook: {name}" for name in self.hooks]
        lines += [_line(s) + " (Git LFS server)" for s in self.lfs]
        lines += [f"file: {label} (Git LFS server; content {digest[:12]})" for label, digest in self.files]
        return lines

    def summary(self) -> str:
        """Short list for the banner: "filter.lfs.clean, core.sshcommand"."""
        keys = [redact(s.key) for s in (*self.settings, *self.unknown, *self.includes)]
        parts = keys[:3]
        if len(keys) > 3:
            parts.append(f"{len(keys) - 3} more settings")
        return ", ".join(parts)


def _line(setting: ProgramSetting) -> str:
    """"key = value" as shown, credentials in URLs hidden: a key may name a URL
    (`credential.https://u:tok@host.helper`), a value may be one (`remote.x.proxy =
    http://u:pw@proxy`); CLAUDE.md §3, security audit 2026-12-21."""
    return redact(f"{setting.key} = {setting.value}" if setting.value is not None else setting.key)


UNKNOWN = RepoPrograms(known=False)


def _split_key(key: str) -> tuple[str, str | None, str]:
    """"filter.My.Driver.clean" -> ("filter", "My.Driver", "clean")."""
    section, _, rest = key.partition(".")
    subsection, dot, name = rest.rpartition(".")
    return section.lower(), (subsection if dot else None), name.lower()


def _blocks_network(key: str) -> bool:
    section, subsection, name = _split_key(key)
    if (section, name) not in _BLOCK_NETWORK:
        return False
    # remote.<name>.proxy needs a subsection; http.[<url>.]* takes both forms.
    return section != "remote" or subsection is not None


def _lfs_endpoint(key: str) -> bool:
    section, subsection, name = _split_key(key)
    if (section, name) not in _LFS_ENDPOINTS:
        return False
    # lfs.url / lfs.pushurl without a subsection; remote.<name>.lfsurl with one.
    return (subsection is None) == (section == "lfs")


def allowed_protocols() -> set[str]:
    """The transports gitcc allows (urls.protocol_options)."""
    return {*allowed_transports(), "file"}


def _neutral_value(key: str) -> str | None:
    section, subsection, name = _split_key(key)
    if (section, name) == _PROTOCOL_ALLOW:
        if subsection is None or subsection.lower() in allowed_protocols():
            return None  # gitcc's own `-c` for the same key wins
        return "never"
    if (section, name) == ("gpg", "program") and subsection is not None:
        return _GPG_FORMATS.get(subsection.lower(), "gpg")
    if (section, name) == _GPG_KEY_COMMAND and subsection is not None:
        return ""
    if (section, name) in (_GIT_PROXY, _HOOKS_PATH):
        return ""  # handled separately (environment / hooks), but reported
    value = _NEUTRAL.get((section, name))
    if value is None:
        return None
    # Sections that need a subsection (filter.<driver>.clean) or must not have one
    # (core.sshCommand); credential, gpg, http and diff.external take both forms.
    if section in ("filter", "merge", "remote") and subsection is None:
        return None
    if section == "diff" and (name == "external") != (subsection is None):
        return None
    if section == "core" and subsection is not None:
        return None
    if section == "lfs" and name != "standalonetransferagent" and subsection is None:
        return None  # lfs.customtransfer.<name>.path, lfs.extension.<name>.clean
    return value


def _handled(key: str) -> bool:
    return _neutral_value(key) is not None or _blocks_network(key) or _lfs_endpoint(key)


def _harmless(key: str, value: str | None = None) -> bool:
    section, subsection, name = _split_key(key)
    names = _HARMLESS.get(section)
    if names is None or (section, name) in _NOT_HARMLESS:
        return False
    if (section, name) == ("remote", "fetch"):
        return subsection is not None and fetch_refspec_harmless(subsection, value)
    return "*" in names or name in names


def fetch_refspec_harmless(remote: str, refspec: str | None) -> bool:
    """A fetch refspec of `remote` writes only into its own remote-tracking branches
    (refs/remotes/<remote>/...), or nowhere (no destination: FETCH_HEAD only; a
    negative refspec "^..."). Anything else lets Fetch (with --prune) overwrite or
    delete local branches and tags (`+refs/*:refs/*`), or fill another remote's
    branches (`refs/heads/*:refs/remotes/origin/*` in remote "nas"), which the branch
    bar and the Push page compare with."""
    spec = (refspec or "").strip()
    if spec.startswith("^"):
        return True
    _src, colon, dst = spec.removeprefix("+").partition(":")
    if not colon or not dst:
        return True
    return dst.startswith(f"refs/remotes/{remote}/")


def program_settings(entries: Iterable[tuple[str, str, str | None]]) -> tuple[ProgramSetting, ...]:
    """The settings of the repository's own scopes that run programs (or weaken
    https: certificate checks, certificate authorities, proxies; or name a remote
    helper), in config order. `entries`: parsers.parse_config_list."""
    return tuple(
        ProgramSetting(key, value) for scope, key, value in entries
        if scope in REPO_SCOPES and (_neutral_value(key) is not None or _blocks_network(key))
    )


def lfs_settings(entries: Iterable[tuple[str, str, str | None]]) -> tuple[ProgramSetting, ...]:
    """The Git LFS servers set by the repository's own scopes, in config order."""
    return tuple(
        ProgramSetting(key, value) for scope, key, value in entries
        if scope in REPO_SCOPES and _lfs_endpoint(key)
    )


def unknown_settings(entries: Iterable[tuple[str, str, str | None]]) -> tuple[ProgramSetting, ...]:
    """The settings of the repository's own scopes that are neither handled here nor
    harmless (_HARMLESS), in config order."""
    return tuple(
        ProgramSetting(key, value) for scope, key, value in entries
        if scope in REPO_SCOPES and not _handled(key) and not _harmless(key, value)
    )


def hooks_folder(entries: Iterable[tuple[str, str, str | None]], root: Path,
                 default: Path) -> Path | None:
    """The hooks folder to check: `default` (<git-common-dir>/hooks), or
    core.hooksPath when the repository itself sets it. None when core.hooksPath
    comes from the user's own global or system configuration: those hooks are the
    user's."""
    last = None
    for scope, key, value in entries:
        if key.lower() == "core.hookspath":
            last = (scope, value)
    if last is None:
        return default
    scope, value = last
    if scope not in REPO_SCOPES:
        return None
    path = Path(os.path.expanduser(value or ""))
    return path if path.is_absolute() else root / path


def _inside(path: Path, folder: Path) -> bool:
    path, folder = Path(os.path.normpath(path)), Path(os.path.normpath(folder))
    return path == folder or folder in path.parents


def _in_work_tree(path: Path, root: Path, git_dir: Path) -> bool:
    """`path` lies inside the work tree `root`, and not inside the git directory."""
    return _inside(path, root) and not (_inside(git_dir, root) and _inside(path, git_dir))


def worktree_programs(settings: Iterable[ProgramSetting], root: Path, git_dir: Path) -> tuple[str, ...]:
    """The keys of `settings` whose value names a file inside the work tree `root`
    (not inside the git directory): what git runs or reads then belongs to the
    branch checked out, and trusting the setting does not cover a later version of
    the file. Best effort over the value's words (shell quoting, `--opt=path`):
    the program itself (first word) counts when it is a path; another word counts
    when it is an absolute path inside the work tree, or a relative one that exists
    there (git runs these commands from the work tree's top). A marker only: never
    a reason to trust or refuse anything."""
    found = []
    for setting in settings:
        if not setting.value:
            continue
        try:
            words = shlex.split(setting.value)
        except ValueError:
            words = setting.value.split()
        for i, word in enumerate(words):
            word = word.split("=", 1)[1] if word.startswith("-") and "=" in word else word
            if not word or word.startswith("-") or "://" in word:
                continue
            word = os.path.expanduser(word)
            try:
                if os.path.isabs(word):
                    path = Path(os.path.normpath(word))
                elif (i == 0 and "/" in word) or (root / word).exists():
                    path = Path(os.path.normpath(root / word))
                else:
                    continue
            except (OSError, ValueError):  # a name too long, a NUL: not a file
                continue
            if _in_work_tree(path, root, git_dir) and path != root:
                found.append(setting.key)
                break
    return tuple(dict.fromkeys(found))


def worktree_includes(entries: Iterable[tuple[str, str, str | None]], root: Path,
                      git_dir: Path) -> tuple[tuple[ProgramSetting, Path], ...]:
    """The include.path / includeIf.<condition>.path settings of the repository's
    own configuration that name a file inside the work tree `root`, with that file.
    Included paths are relative to the including file, here taken as the
    repository's config in `git_dir` (best effort for includes nested in included
    files).

    Such a file belongs to the branch checked out: a pull or switch can put any
    setting into it, also ones gitcc considers harmless in .git/config (e.g.
    core.worktree). So the include itself is a setting to review, and the file's
    content is part of what the user trusts (include_digests)."""
    found = []
    for scope, key, value in entries:
        section, _subsection, name = _split_key(key)
        if scope not in REPO_SCOPES or section not in ("include", "includeif") or name != _INCLUDE_PATH:
            continue
        path = Path(os.path.expanduser(value or ""))
        path = Path(os.path.normpath(path if path.is_absolute() else git_dir / path))
        if _in_work_tree(path, root, git_dir):
            found.append((ProgramSetting(key, value), path))
    return tuple(found)


def include_digests(paths: Iterable[Path]) -> tuple[tuple[str, str], ...]:
    """(path, sha256 of the content) of each included file of the work tree;
    "missing" or "unreadable" when it cannot be read."""
    digests = []
    for path in paths:
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        except FileNotFoundError:
            digest = "missing"
        except OSError:
            digest = "unreadable"
        digests.append((str(path), digest))
    return tuple(digests)


def worktree_sources(entries: Iterable[tuple[str, str, str | None]], root: Path, git_dir: Path,
                     hooks: Path | None) -> tuple[str, ...]:
    """The hooks folder and the configuration files included by the repository's
    own configuration that lie inside the work tree `root` (see
    RepoPrograms.worktree_sources)."""
    found = []
    if hooks is not None and _in_work_tree(hooks, root, git_dir):
        found.append(f"hooks folder {hooks}")
    entries = list(entries)
    found += [f"configuration file {path}" for _s, path in worktree_includes(entries, root, git_dir)]
    return tuple(found)


def list_hooks(folder: Path | None) -> dict[str, str]:
    """Executable hooks in `folder` (the *.sample files git creates are not
    executable and are skipped anyway): name -> sha256 of the content."""
    if folder is None:
        return {}
    hooks = {}
    try:
        entries = sorted(folder.iterdir())
    except OSError:
        return {}
    for entry in entries:
        if entry.name.endswith(".sample") or not entry.is_file() or not os.access(entry, os.X_OK):
            continue
        try:
            hooks[entry.name] = hashlib.sha256(entry.read_bytes()).hexdigest()
        except OSError:
            hooks[entry.name] = "unreadable"
    return hooks


def _pairs(settings: Iterable[ProgramSetting]) -> list[tuple[str, str | None]]:
    return [(s.key, s.value) for s in settings]


def _digest(*parts: Iterable[tuple[str, str | None]]) -> str:
    digest = hashlib.sha256()
    for i, part in enumerate(parts):
        digest.update(bytes([i + 1]))
        for key, value in part:
            digest.update(f"{key}\0{value}\0".encode("utf-8", "surrogateescape"))
    return digest.hexdigest()


def repo_programs(settings: tuple[ProgramSetting, ...], hooks: dict[str, str],
                  sources: tuple[str, ...] = (), unknown: tuple[ProgramSetting, ...] = (),
                  lfs: tuple[ProgramSetting, ...] = (),
                  files: tuple[tuple[str, str], ...] = (),
                  includes: tuple[ProgramSetting, ...] = (),
                  include_files: tuple[tuple[str, str], ...] = (),
                  worktree_programs: tuple[str, ...] = ()) -> RepoPrograms:
    if not settings and not unknown and not includes:
        fingerprint = ""
    elif not includes:
        fingerprint = _digest(_pairs(settings), _pairs(unknown))  # as before includes counted
    else:
        fingerprint = _digest(_pairs(settings), _pairs(unknown), _pairs(includes), include_files)
    # Never empty: turning hooks on with no hook of the repository still means the
    # user's global hooks; a hook added later changes it.
    hooks_fingerprint = _digest(sorted(hooks.items()), _pairs(lfs), files)
    return RepoPrograms(settings, tuple(sorted(hooks)), fingerprint, worktree_sources=sources,
                        unknown=unknown, lfs=lfs, files=files, hooks_fingerprint=hooks_fingerprint,
                        includes=includes, include_files=include_files,
                        worktree_programs=worktree_programs)


# Git LFS is the one program git starts that talks to the network by itself, with its
# own http client (git's protocol whitelist does not cover it), to a server that
# .lfsconfig in the work tree may choose. With hooks off it neither uploads (pre-push
# hook) nor downloads: checkouts write the small pointer files instead of the
# content. The clean filter keeps working, so staging still stores pointers, never
# the big files themselves.
LFS_OFF = {"GIT_LFS_SKIP_SMUDGE": "1"}


def hooks_off_env() -> dict[str, str]:
    """The environment of a command where hooks (and Git LFS's network) are off."""
    return {**config_env(hooks_off_config()), **LFS_OFF}


def hooks_off_config() -> tuple[tuple[str, str], ...]:
    """Hooks off: on every command, unless the user turned hooks on for the
    repository. Also with no hook today: a hooks folder in the work tree can receive
    one from the very command (switch, pull, merge) that would run it. It also
    covers the user's global hooks folder."""
    return (("core.hooksPath", NO_HOOKS),)


def neutralizing_config(programs: RepoPrograms) -> tuple[tuple[str, str], ...]:
    """(key, value) pairs that turn every listed program off, and the hooks."""
    pairs: list[tuple[str, str]] = []
    for setting in programs.settings:
        section, subsection, name = _split_key(setting.key)
        if (section, name) in (_GIT_PROXY, _HOOKS_PATH) or _blocks_network(setting.key):
            continue
        pairs.append((setting.key, _neutral_value(setting.key)))
        if section == "filter":
            # A required filter that does nothing would make git fail.
            pairs.append((f"filter.{subsection}.required", "false"))
    pairs += hooks_off_config()
    unique: list[tuple[str, str]] = []
    for pair in pairs:
        if pair not in unique:
            unique.append(pair)
    return tuple(unique)


def config_env(pairs: Iterable[tuple[str, str]]) -> dict[str, str]:
    """GIT_CONFIG_COUNT / GIT_CONFIG_KEY_<n> / GIT_CONFIG_VALUE_<n> for `pairs`:
    key and value stay separate, whatever characters the key holds."""
    env: dict[str, str] = {}
    pairs = list(pairs)
    for i, (key, value) in enumerate(pairs):
        env[f"GIT_CONFIG_KEY_{i}"] = key
        env[f"GIT_CONFIG_VALUE_{i}"] = value
    if pairs:
        env["GIT_CONFIG_COUNT"] = str(len(pairs))
    return env


def neutralizing_env(programs: RepoPrograms) -> dict[str, str]:
    """The environment of a command in an untrusted repository: the neutral values
    (config_env), and an empty GIT_PROXY_COMMAND that turns core.gitProxy off."""
    env = {**config_env(neutralizing_config(programs)), **LFS_OFF}
    if any(_split_key(s.key)[0::2] == _GIT_PROXY for s in programs.settings):
        env["GIT_PROXY_COMMAND"] = ""
    return env


def network_block_message(programs: RepoPrograms) -> str | None:
    """Why fetch, pull and push are refused in an untrusted repository, or None."""
    if not programs.known:
        return ("gitcc could not read this repository's configuration, so it cannot tell "
                "which programs it would run. Nothing was sent or received.")
    keys = programs.network_blockers
    if not keys:
        return None
    return (f"This repository's own configuration sets {redact(', '.join(keys))} (a certificate "
            "authority or a proxy for https, a remote helper, settings gitcc does not "
            "know, or a configuration file of the work tree that a pull can change): with "
            "them, what is sent could be read on the way or go somewhere else. "
            "Review them with \"Review…\" in the banner, or remove them in a terminal, then "
            "try again. Nothing was sent or received.")


# Actions that run no program whatever the configuration says: writing the
# repository's own configuration (identity), which is how the user fixes it.
_ACTIONS_WITHOUT_PROGRAMS = frozenset({"config"})


def action_block_message(programs: RepoPrograms, subcommand: str | None) -> str | None:
    """Why a local action (commit, staging, switch, merge, discard, branch, …) is
    refused in an untrusted repository, or None (security review 2026-12-14, (e)).
    Settings gitcc does not know cannot be turned off (a newer Git's hooks from the
    configuration, `hook.<name>.command`, would run despite core.hooksPath), and an
    unreadable configuration tells nothing: fail closed, as for the network. Known
    programs are turned off by neutral values and do not block. Writing the
    configuration (`subcommand` "config") stays possible. The refresh's queries
    still run: without them nothing could be shown (residual risk, CLAUDE.md §3)."""
    if subcommand in _ACTIONS_WITHOUT_PROGRAMS:
        return None
    if not programs.known:
        return ("gitcc could not read this repository's configuration, so it cannot tell "
                "which programs this action would run. Nothing was changed. Check the "
                "configuration in a terminal (git config --list --show-scope), then try again.")
    if not programs.unknown:
        return None
    keys = redact(", ".join(s.key for s in programs.unknown))
    return (f"This repository's own configuration sets {keys}: settings gitcc does not know, "
            "so it cannot turn them off, and they may run programs during this action. "
            "Review them with \"Review…\" in the banner (trust them if you know where they "
            "come from), or remove them in a terminal, then try again. Nothing was changed.")
