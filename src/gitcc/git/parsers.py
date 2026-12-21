"""Pure parsing functions for git output (no I/O). See CLAUDE.md §5.

Every function takes the raw output of exactly one git command (the command is
documented next to it) and returns model objects. Paths are decoded with
`surrogateescape`, so non-UTF-8 file names survive a round trip back to git.
"""

from __future__ import annotations

import re

from .models import (
    BranchHeader,
    CommitInfo,
    CompareCommit,
    ConfigValue,
    FileChange,
    LocalBranch,
    LogEntry,
    RemoteBranch,
    RemoteHeads,
    RemoteInfo,
    StatusResult,
)

FIELD_SEP = "\x1f"  # used in --format strings as %x1f


def decode(data: bytes) -> str:
    return data.decode("utf-8", "surrogateescape")


def without_comments(text: str) -> str:
    """A message git prepared (MERGE_MSG) without its comment lines ("# Conflicts:",
    "#\tfile"), trailing spaces and surrounding blank lines; `git commit -F` would
    keep them (its cleanup strips comments only when an editor is used)."""
    lines = [line.rstrip() for line in text.splitlines() if not line.startswith("#")]
    return "\n".join(lines).strip("\n")


def split_nul(data: bytes) -> list[str]:
    """The non-empty entries of NUL-separated output (paths of `-z` listings)."""
    return [p for p in decode(data).split("\0") if p]


# ---------------------------------------------------------------------------
# git status --porcelain=v2 -z --branch --untracked-files=all
# ---------------------------------------------------------------------------


def parse_status_v2(data: bytes) -> StatusResult:
    tokens = decode(data).split("\0")
    oid: str | None = None
    head: str | None = None
    upstream: str | None = None
    ahead: int | None = None
    behind: int | None = None
    changes: list[FileChange] = []

    i = 0
    while i < len(tokens):
        entry = tokens[i]
        i += 1
        if not entry:
            continue
        kind = entry[0]
        if kind == "#":
            key, _, value = entry[2:].partition(" ")
            if key == "branch.oid":
                oid = None if value == "(initial)" else value
            elif key == "branch.head":
                head = None if value == "(detached)" else value
            elif key == "branch.upstream":
                upstream = value
            elif key == "branch.ab":
                a, b = value.split(" ")
                ahead, behind = int(a[1:]), int(b[1:])
        elif kind == "1":
            # 1 XY sub mH mI mW hH hI path
            fields = entry.split(" ", 8)
            xy = fields[1]
            changes.append(FileChange(fields[8], xy[0], xy[1], "ordinary"))
        elif kind == "2":
            # 2 XY sub mH mI mW hH hI Xscore path, then origPath as next token
            fields = entry.split(" ", 9)
            xy = fields[1]
            orig = tokens[i] if i < len(tokens) else None
            i += 1
            changes.append(FileChange(fields[9], xy[0], xy[1], "renamed", orig))
        elif kind == "u":
            # u XY sub m1 m2 m3 mW h1 h2 h3 path
            fields = entry.split(" ", 10)
            xy = fields[1]
            changes.append(FileChange(fields[10], xy[0], xy[1], "unmerged"))
        elif kind == "?":
            changes.append(FileChange(entry[2:], "?", "?", "untracked"))
        elif kind == "!":
            changes.append(FileChange(entry[2:], "!", "!", "ignored"))

    header = BranchHeader(oid, head, upstream, ahead, behind)
    return StatusResult(header, tuple(changes))


# ---------------------------------------------------------------------------
# Commit page filters: ignored and unchanged files (full spec §9, M20)
# ---------------------------------------------------------------------------

GITLINK_MODE = "160000"  # a submodule's entry in the index


def parse_ls_files_tagged(data: bytes) -> list[tuple[str, str, str]]:
    """git ls-files -z -s -v: (tag, mode, path) per tracked path, once (a conflicted
    path has one entry per stage). Records "H 100644 <id> 0\\t<path>"; tag H = cached,
    S = skip-worktree, lowercase = assume-unchanged."""
    seen: dict[str, tuple[str, str, str]] = {}
    for record in decode(data).split("\0"):
        if not record or "\t" not in record:
            continue
        info, path = record.split("\t", 1)
        fields = info.split(" ")
        if len(fields) < 2:
            continue
        seen.setdefault(path, (fields[0], fields[1], path))
    return list(seen.values())


_RULE = re.compile(r"(.*?):(\d+):(.*)")  # the first ":<line>:" ends the source
_C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


def c_unquote(text: str) -> tuple[str, int]:
    """Git's C-style quoting ("we\\"ird/.gitignore", octal escapes for bytes): the
    plain text and the index just after the closing quote. `text` starts with '"'."""
    out = bytearray()
    i = 1
    while i < len(text) and text[i] != '"':
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            nxt = text[i + 1]
            if nxt in _C_ESCAPES:
                out.append(_C_ESCAPES[nxt])
                i += 2
                continue
            if text[i + 1:i + 4].isdigit():
                out.append(int(text[i + 1:i + 4], 8) & 0xFF)
                i += 4
                continue
        out += ch.encode("utf-8", "surrogateescape")
        i += 1
    return out.decode("utf-8", "surrogateescape"), i + 1


def _parse_rule(rule: str) -> tuple[str, str, str] | None:
    """"<source>:<line>:<pattern>" (the source quoted when unusual) or None."""
    if rule.startswith('"'):
        source, end = c_unquote(rule)
        line, sep, pattern = rule[end + 1:].partition(":") if rule[end:end + 1] == ":" else ("", "", "")
        return (source, line, pattern) if sep and line.isdigit() else None
    match = _RULE.fullmatch(rule)
    return (match.group(1), match.group(2), match.group(3)) if match else None


def parse_check_ignore(data: bytes, paths: list[str]) -> dict[str, tuple[str, str, str]]:
    """git check-ignore -v -n (no -z: git allows it only with --stdin, and gitcc never
    feeds stdin): one line per path given, in the same order,
    "<source>:<line>:<pattern>\\t<path>", or "::\\t<path>" when not ignored. Matched by
    position with `paths`, so git's quoting of unusual names does not matter.
    Returns path -> (source, line number, pattern) for the ignored ones. A matching
    "!pattern" re-includes the path: not ignored (milestone 24 audit)."""
    lines = decode(data).split("\n")
    result: dict[str, tuple[str, str, str]] = {}
    for path, line in zip(paths, lines):
        rule = line.rsplit("\t", 1)[0] if "\t" in line else ""
        parsed = _parse_rule(rule)
        if parsed is not None and not parsed[2].startswith("!"):
            result[path] = parsed
    return result


# ---------------------------------------------------------------------------
# Branches
# ---------------------------------------------------------------------------

# git for-each-ref has no -z option (git 2.43); ref names cannot contain newlines
# or NUL, so newline-separated records with %00 field separators are safe.
# Full ref names, shortened here: git's own `:short` turns a local branch called
# "origin/main" into "heads/origin/main" (and its upstream into "remotes/origin/main")
# when a remote branch of the same name exists.
LOCAL_BRANCH_FORMAT = "%(refname)%00%(upstream)%00%(HEAD)"
REMOTE_BRANCH_FORMAT = "%(refname)%00%(symref)"


def _short_ref(ref: str) -> str:
    """refs/heads/x -> x, refs/remotes/origin/x -> origin/x; anything else unchanged."""
    for prefix in ("refs/heads/", "refs/remotes/"):
        if ref.startswith(prefix):
            return ref[len(prefix):]
    return ref


def parse_local_branches(text: str) -> tuple[LocalBranch, ...]:
    """git for-each-ref --format=LOCAL_BRANCH_FORMAT refs/heads"""
    result = []
    for line in text.splitlines():
        if not line:
            continue
        name, upstream, head = line.split("\0")
        result.append(LocalBranch(_short_ref(name), _short_ref(upstream) or None, head == "*"))
    return tuple(result)


def parse_remote_branches(text: str) -> tuple[RemoteBranch, ...]:
    """git for-each-ref --format=REMOTE_BRANCH_FORMAT refs/remotes

    Symbolic refs such as refs/remotes/origin/HEAD are skipped.
    """
    result = []
    for line in text.splitlines():
        if not line:
            continue
        refname, symref = line.split("\0")
        if symref or not refname.startswith("refs/remotes/"):
            continue
        short = refname.removeprefix("refs/remotes/")
        remote, _, branch = short.partition("/")
        if branch and branch != "HEAD":
            result.append(RemoteBranch(short, remote, branch))
    return tuple(result)


def parse_ahead_behind(text: str) -> tuple[int, int]:
    """git rev-list --left-right --count <local>...<remote>  ->  (ahead, behind)"""
    left, right = text.split()
    return int(left), int(right)


# ---------------------------------------------------------------------------
# Remotes and config
# ---------------------------------------------------------------------------


def parse_remotes(text: str) -> tuple[RemoteInfo, ...]:
    """git remote -v

    Lines look like "origin<TAB>git@host:repo.git (fetch)". A remote can have
    several push URLs; order of first appearance is kept.
    """
    fetch: dict[str, str] = {}
    push: dict[str, list[str]] = {}
    order: list[str] = []
    for line in text.splitlines():
        if "\t" not in line:
            continue
        name, rest = line.split("\t", 1)
        url, _, kind = rest.rpartition(" ")
        if name not in order:
            order.append(name)
        if kind == "(fetch)":
            fetch[name] = url
        elif kind == "(push)":
            push.setdefault(name, []).append(url)
    return tuple(
        RemoteInfo(name, fetch.get(name), tuple(push.get(name, ()))) for name in order
    )


def parse_config_value(text: str) -> ConfigValue | None:
    """git config --show-scope --show-origin --get <key>

    Output: "local<TAB>file:.git/config<TAB>Mario Rossi". Empty output means
    the key is not set (git exits with 1 in that case).
    """
    line = text.rstrip("\n")
    if not line:
        return None
    scope, origin, value = line.split("\t", 2)
    return ConfigValue(value, scope, origin)


def parse_config_list(data: bytes) -> tuple[tuple[str, str, str | None], ...]:
    """git config --list --show-scope -z

    Records are "<scope>\\0<key>\\n<value>\\0", or "<scope>\\0<key>\\0" for a key
    written without "=" (a boolean true). Returns (scope, key, value or None);
    git prints section and variable names in lower case, subsections as written.
    """
    tokens = decode(data).split("\0")
    result = []
    for i in range(0, len(tokens) - 1, 2):
        scope, entry = tokens[i], tokens[i + 1]
        key, newline, value = entry.partition("\n")
        result.append((scope, key, value if newline else None))
    return tuple(result)


# ---------------------------------------------------------------------------
# Log
# ---------------------------------------------------------------------------

LOG_FORMAT = "%H%x1f%h%x1f%s%x1f%an%x1f%at"

# Explorer window (M24): one commit, its full message last (it may hold anything but
# NUL, which -z puts after the record).
COMMIT_INFO_FORMAT = "%H%x1f%h%x1f%an%x1f%ae%x1f%at%x1f%P%x1f%B"


def parse_commit_info(data: bytes) -> CommitInfo:
    """git log -1 -z --format=COMMIT_INFO_FORMAT <id> --"""
    record = decode(data).split("\0", 1)[0]
    oid, short, author, email, ts, parents, message = record.split(FIELD_SEP, 6)
    return CommitInfo(oid, short, author, email, int(ts), tuple(parents.split()), message.rstrip("\n"))


def parse_log(data: bytes) -> tuple[LogEntry, ...]:
    """git log -z --format=LOG_FORMAT <range>"""
    result = []
    for record in decode(data).split("\0"):
        record = record.strip("\n")
        if not record:
            continue
        oid, short, summary, author, ts = record.split(FIELD_SEP)
        result.append(LogEntry(oid, short, summary, author, int(ts)))
    return tuple(result)


# Author and committer of each commit a push sends (the push summary, 2026-12-15).
PEOPLE_FORMAT = "%an%x1f%ae%x1f%cn%x1f%ce"


def parse_people(data: bytes) -> tuple[tuple[str, str], ...]:
    """git log -z --format=PEOPLE_FORMAT <range>: every (name, email), authors and
    committers, in order of appearance, once each."""
    seen: dict[tuple[str, str], None] = {}
    for record in decode(data).split("\0"):
        record = record.strip("\n")
        if not record:
            continue
        author, author_email, committer, committer_email = record.split(FIELD_SEP)
        seen.setdefault((author, author_email), None)
        seen.setdefault((committer, committer_email), None)
    return tuple(seen)


# %m is "<" / ">" for the side, or "=" when the same change exists on the other
# side (--cherry-mark); "=" does not tell the side, so the Branches page asks for
# each side separately (--left-only / --right-only). %P: parents (merge commits).
# %ct: the commit date, which orders the lists by time (M25); %at stays the author's.
COMPARE_LOG_FORMAT = "%m%x1f%H%x1f%h%x1f%s%x1f%an%x1f%at%x1f%P%x1f%ct"


# The same fields after a record separator (%x1e): with --numstat the file entries
# follow each header, so the records are cut at the separator, not at NUL.
COMMIT_FILES_FORMAT = "%x1e" + COMPARE_LOG_FORMAT
_RECORD_SEP = "\x1e"


def _is_numstat_entry(token: str) -> bool:
    """"12\\t3\\tpath", "-\\t-\\tbinary", or "1\\t0\\t" before a rename's two paths."""
    parts = token.split("\t", 2)
    return len(parts) == 3 and all(p == "-" or p.isdigit() for p in parts[:2])


def parse_commits_with_files(data: bytes) -> tuple[CompareCommit, ...]:
    """git log -z --numstat --diff-merges=first-parent --format=COMMIT_FILES_FORMAT …

    Each record starts with the separator, then the header fields; its file entries
    follow, NUL-terminated ("added<TAB>deleted<TAB>path", a rename as
    "added<TAB>deleted<TAB>" and two more path fields). Counting the entries gives the
    number of files, without reading git's translated "3 files changed" text."""
    result = []
    for record in decode(data).split(_RECORD_SEP):
        if not record.strip("\0\n"):
            continue
        cut = min((i for i in (record.find("\n"), record.find("\0")) if i >= 0), default=len(record))
        header, rest = record[:cut], record[cut:]
        mark, oid, short, summary, author, ts, parents, committed = header.split(FIELD_SEP)
        files = sum(1 for token in rest.split("\0") if _is_numstat_entry(token.strip("\n")))
        result.append(CompareCommit(oid, short, summary, author, int(ts),
                                    tuple(parents.split()), mark == "=", files, int(committed)))
    return tuple(result)


# A commit's id and its whole message (owner, 2026-12-21: a pack's suggested message
# is the sum of the messages it packs); with -z each record ends with NUL, which a
# message cannot hold.
MESSAGE_FORMAT = "%H%x1f%B"


def parse_messages(data: bytes) -> tuple[tuple[str, str], ...]:
    """git log -z --format=MESSAGE_FORMAT …: (id, message without its trailing
    newlines). Text only: bytes that are not UTF-8 become U+FFFD (it goes into a
    text field)."""
    result = []
    for record in data.decode("utf-8", "replace").split("\0"):
        oid, sep, message = record.lstrip("\n").partition(FIELD_SEP)
        if sep and oid:
            result.append((oid, message.rstrip("\n")))
    return tuple(result)


# The history of one file (Files page, History; M26): a record separator, the commit's
# fields (both dates: the list is ordered and shown by the commit date, M25), then with
# --name-only -z the file's name in that commit (--follow: its older names too).
HISTORY_FORMAT = "%x1e%H%x1f%h%x1f%s%x1f%an%x1f%at%x1f%ct%x1f%P"


def parse_history(data: bytes) -> list[tuple[CompareCommit, str]]:
    """git log -z --name-only --format=HISTORY_FORMAT … -- <path>: each commit with
    the path the file had in it (the first name listed; "" if none)."""
    result = []
    for record in decode(data).split(_RECORD_SEP):
        if not record.strip("\0\n"):
            continue
        cut = min((i for i in (record.find("\n"), record.find("\0")) if i >= 0), default=len(record))
        header, rest = record[:cut], record[cut:]
        oid, short, summary, author, ts, committed, parents = header.split(FIELD_SEP)
        names = [name for name in (token.strip("\n") for token in rest.split("\0")) if name]
        commit = CompareCommit(oid, short, summary, author, int(ts), tuple(parents.split()), False, None,
                               int(committed))
        result.append((commit, names[0] if names else ""))
    return result


# The deletions of the current branch's history (Files page, Deleted filter; M26): a
# record separator, the commit, then with --name-only -z the files it deleted.
DELETION_FORMAT = "%x1e%H%x1f%h%x1f%ct"


def parse_deletions(data: bytes) -> list[tuple[str, str, int, list[str]]]:
    """git log -z --diff-filter=D --name-only --format=DELETION_FORMAT: (full id,
    short id, commit date, deleted paths), newest first."""
    result = []
    for record in decode(data).split(_RECORD_SEP):
        if not record.strip("\0\n"):
            continue
        cut = min((i for i in (record.find("\n"), record.find("\0")) if i >= 0), default=len(record))
        oid, short, committed = record[:cut].split(FIELD_SEP)
        names = [name for name in (token.strip("\n") for token in record[cut:].split("\0")) if name]
        result.append((oid, short, int(committed), names))
    return result


# The patches of the "=" commits, to pair them across the two sides (M25): a record
# separator and the full id, then the patch (-U0: only the changed lines).
PATCH_FORMAT = "%x1e%H"


def parse_patches(text: str) -> dict[str, str]:
    """git log --no-walk=unsorted -p -U0 --format=PATCH_FORMAT <ids>: id → patch."""
    result = {}
    for record in text.split(_RECORD_SEP):
        oid, _newline, patch = record.partition("\n")
        if oid.strip():
            result[oid.strip()] = patch
    return result


def parse_parents(text: str) -> dict[str, tuple[str, ...]]:
    """git rev-list --no-walk=unsorted --parents <commit>...

    One line per commit: "<oid> <parent> <parent>..." (no parent: root commit).
    """
    result = {}
    for line in text.splitlines():
        oid, *parents = line.split()
        result[oid] = tuple(parents)
    return result


def parse_sequencer_todo(text: str) -> tuple[str, ...]:
    """`.git/sequencer/todo` of a cherry-pick of several commits: the abbreviated
    ids of the "pick <id> <subject>" lines, in order (comments skipped)."""
    result = []
    for line in text.splitlines():
        words = line.split()
        if len(words) >= 2 and words[0] in ("pick", "p"):
            result.append(words[1])
    return tuple(result)


# ---------------------------------------------------------------------------
# git diff --name-status -z <base> <target>
# ---------------------------------------------------------------------------


def parse_name_status(data: bytes) -> tuple[FileChange, ...]:
    """Records are "<status>\\0<path>\\0"; renames and copies carry a similarity
    score and two paths: "R087\\0<old>\\0<new>\\0".

    The status letter goes into `index`, so the change tree shows it like a
    staged change.
    """
    tokens = decode(data).split("\0")
    result = []
    i = 0
    while i < len(tokens):
        status = tokens[i]
        i += 1
        if not status:
            continue
        letter = status[0]
        if letter in "RC":
            old, new = tokens[i], tokens[i + 1]
            i += 2
            kind = "renamed" if letter == "R" else "copied"
            result.append(FileChange(new, letter, ".", kind, old))
        else:
            result.append(FileChange(tokens[i], letter, ".", "ordinary"))
            i += 1
    return tuple(result)


# ---------------------------------------------------------------------------
# git merge-tree --write-tree --name-only --messages -z <a> <b>
# ---------------------------------------------------------------------------


def parse_merge_tree_conflicts(data: bytes) -> tuple[str, ...]:
    """Conflicted paths from merge-tree output (exit code 1).

    Layout: "<tree oid>\\0", then one "<path>\\0" per conflicted file (--name-only
    lists each path once), then an empty field "\\0" before the informational
    messages, which are not parsed (they are localized text).
    """
    tokens = decode(data).split("\0")
    paths: list[str] = []
    for token in tokens[1:]:
        if not token:
            break
        if token not in paths:
            paths.append(token)
    return tuple(paths)


def parse_merge_tree_oid(data: bytes) -> str:
    """The resulting tree id: the first field of merge-tree's -z output."""
    return decode(data).split("\0", 1)[0].strip()


# ---------------------------------------------------------------------------
# git worktree list --porcelain -z
# ---------------------------------------------------------------------------


def parse_worktree_branches(data: bytes) -> tuple[str, ...]:
    """The branches checked out in any worktree, as full ref names. Each line is
    NUL-terminated ("worktree <path>", "HEAD <id>", "branch refs/heads/x",
    "detached", …), records end with an empty field; a path line always starts
    with "worktree ", so a path can never be read as a branch line."""
    return tuple(token[len("branch "):] for token in decode(data).split("\0") if token.startswith("branch "))


# ---------------------------------------------------------------------------
# ls-remote
# ---------------------------------------------------------------------------


def parse_ls_remote_symref(text: str) -> RemoteHeads:
    """git ls-remote --symref <url>

    "ref: refs/heads/main<TAB>HEAD" gives the default branch; lines ending in
    refs/heads/<name> give the branches. An empty output means an empty remote.
    """
    default = None
    branches = []
    for line in text.splitlines():
        if line.startswith("ref: "):
            target, _, name = line[5:].partition("\t")
            if name == "HEAD":
                default = target.removeprefix("refs/heads/")
            continue
        _, _, ref = line.partition("\t")
        if ref.startswith("refs/heads/"):
            branches.append(ref.removeprefix("refs/heads/"))
    return RemoteHeads(default, tuple(branches))