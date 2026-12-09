"""Unit tests for gitcc.git.parsers on captured git output."""

from gitcc.git import parsers
from gitcc.widgets.change_tree import CheckState, build_tree


def test_status_header_and_entries():
    data = (
        b"# branch.oid 1234567890abcdef\0"
        b"# branch.head main\0"
        b"# branch.upstream origin/main\0"
        b"# branch.ab +3 -2\0"
        b"1 M. N... 100644 100644 100644 aaa bbb src/auth/login.py\0"
        b"1 .M N... 100644 100644 100644 aaa bbb src/main.py\0"
        b"1 MM N... 100644 100644 100644 aaa bbb docs/a file.md\0"
        b"2 R. N... 100644 100644 100644 aaa bbb R100 new name.txt\0old name.txt\0"
        b"u UU N... 100644 100644 100644 100644 a b c conflict.txt\0"
        b"? tests/new_test.py\0"
    )
    result = parsers.parse_status_v2(data)
    h = result.header
    assert (h.head, h.upstream, h.ahead, h.behind) == ("main", "origin/main", 3, 2)
    assert not h.detached and not h.unborn

    by_path = {c.path: c for c in result.changes}
    assert by_path["src/auth/login.py"].has_staged
    assert not by_path["src/auth/login.py"].has_unstaged
    assert by_path["src/main.py"].has_unstaged
    assert by_path["docs/a file.md"].has_staged and by_path["docs/a file.md"].has_unstaged
    assert by_path["new name.txt"].orig_path == "old name.txt"
    assert by_path["new name.txt"].letter == "R"
    assert by_path["conflict.txt"].is_conflicted
    assert by_path["tests/new_test.py"].is_untracked


def test_status_detached_and_unborn():
    detached = parsers.parse_status_v2(b"# branch.oid abc\0# branch.head (detached)\0")
    assert detached.header.detached
    unborn = parsers.parse_status_v2(b"# branch.oid (initial)\0# branch.head main\0")
    assert unborn.header.unborn and unborn.header.head == "main"


def test_branches():
    local = parsers.parse_local_branches(
        "refs/heads/main\0refs/remotes/origin/main\0*\nrefs/heads/feature\0\0 \n"
        "refs/heads/origin/main\0\0 \n")
    assert local[0].name == "main" and local[0].is_head and local[0].upstream == "origin/main"
    assert local[1].upstream is None and not local[1].is_head
    # Full names: never git's "heads/origin/main" for a name shared with a remote branch.
    assert local[2].name == "origin/main"

    remote = parsers.parse_remote_branches(
        "refs/remotes/origin/HEAD\0refs/remotes/origin/main\n"
        "refs/remotes/origin/main\0\n"
        "refs/remotes/nas/feature/login\0\n"
    )
    assert [b.name for b in remote] == ["origin/main", "nas/feature/login"]
    assert remote[1].remote == "nas" and remote[1].branch == "feature/login"


def test_ahead_behind_config_remotes():
    assert parsers.parse_ahead_behind("3\t2\n") == (3, 2)

    value = parsers.parse_config_value("local\tfile:.git/config\tMario Rossi\n")
    assert (value.value, value.scope, value.origin) == ("Mario Rossi", "local", "file:.git/config")
    assert parsers.parse_config_value("") is None

    remotes = parsers.parse_remotes(
        "origin\tgit@github.com:acme/p.git (fetch)\n"
        "origin\tgit@github.com:acme/p.git (push)\n"
        "origin\t/mnt/nas/git/p.git (push)\n"
    )
    assert remotes[0].fetch_url == "git@github.com:acme/p.git"
    assert remotes[0].push_urls == ("git@github.com:acme/p.git", "/mnt/nas/git/p.git")


def test_log_and_ls_remote():
    data = b"aaaa\x1faa\x1fFix bug\x1fAlice\x1f1700000000\0bbbb\x1fbb\x1fAdd x\x1fBob\x1f1700000100\0"
    entries = parsers.parse_log(data)
    assert [e.summary for e in entries] == ["Fix bug", "Add x"]
    assert entries[1].timestamp == 1700000100

    heads = parsers.parse_ls_remote_symref(
        "ref: refs/heads/main\tHEAD\nabc\tHEAD\nabc\trefs/heads/main\ndef\trefs/heads/dev\ndef\trefs/tags/v1\n"
    )
    assert heads.default_branch == "main" and heads.branches == ("main", "dev")
    assert parsers.parse_ls_remote_symref("").branches == ()


def test_name_status_with_renames_and_spaces():
    """The Push page's file list: `git diff --name-status -z` output with a rename
    (score plus old and new path), a copy, and a file name with a space. A wrong
    token count here would shift every following record and mislabel files.
    """
    data = b"M\0src/a.py\0R087\0old name.txt\0docs/new name.txt\0C100\0x.py\0y.py\0D\0gone.txt\0A\0b c.txt\0"
    changes = parsers.parse_name_status(data)
    assert [(c.letter, c.path, c.orig_path) for c in changes] == [
        ("M", "src/a.py", None),
        ("R", "docs/new name.txt", "old name.txt"),
        ("C", "y.py", "x.py"),
        ("D", "gone.txt", None),
        ("A", "b c.txt", None),
    ]
    assert changes[1].kind == "renamed" and changes[2].kind == "copied"
    assert parsers.parse_name_status(b"") == ()
    # The tree groups them into folders like status entries.
    assert build_tree(changes).folders["docs"].file_count == 1


def test_split_nul_keeps_unusual_names():
    """NUL-separated path lists (-z) keep spaces, newlines and non-UTF-8 bytes in a
    name and drop only the empty entries (the trailing NUL)."""
    data = b"a b.txt\0line\nbreak\0\xff.bin\0\0"
    assert parsers.split_nul(data) == ["a b.txt", "line\nbreak", "\udcff.bin"]
    assert parsers.split_nul(b"") == []


def test_change_tree_check_states():
    data = (
        b"1 M. N... 100644 100644 100644 a b src/auth/login.py\0"
        b"1 A. N... 000000 100644 100644 a b src/auth/session.py\0"
        b"1 .M N... 100644 100644 100644 a b src/main.py\0"
        b"? tests/test_x.py\0"
    )
    root = build_tree(parsers.parse_status_v2(data).changes)
    src = root.folders["src"]
    assert src.folders["auth"].check_state is CheckState.CHECKED
    assert src.check_state is CheckState.PARTIAL
    assert root.folders["tests"].check_state is CheckState.UNCHECKED
    assert src.file_count == 3
    assert src.folders["auth"].pathspec() == "src/auth/"
    assert [c.name for c in src.children] == ["auth", "main.py"]