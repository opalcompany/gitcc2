"""Unit tests for gitcc.git.push_plan: where a push goes and when it is refused."""

from __future__ import annotations

from pathlib import Path

from gitcc.git.models import (
    BranchHeader,
    Identity,
    Operation,
    RemoteBranch,
    RemoteInfo,
    RepoState,
    StatusResult,
)
from gitcc.git.push_plan import new_destinations, plan_push, push_args

ORIGIN = RemoteInfo("origin", "https://user:token@example.com/p.git", ())


def state(
    head: str | None = "feature",
    oid: str | None = "abc1234",
    upstream: str | None = "origin/feature",
    remote_branches: tuple[str, ...] = ("origin/main", "origin/feature"),
    compare_ref: str | None = "origin/feature",
    behind: int | None = 0,
    remotes: tuple[RemoteInfo, ...] = (ORIGIN,),
    operation: Operation = Operation.NONE,
) -> RepoState:
    branches = tuple(
        RemoteBranch(name, *name.split("/", 1)) for name in remote_branches
    )
    return RepoState(
        root=Path("/repo"),
        status=StatusResult(BranchHeader(oid, head, upstream), ()),
        local_branches=(),
        remote_branches=branches,
        remotes=remotes,
        identity=Identity(None, None),
        operation=operation,
        last_fetch=None,
        compare_ref=compare_ref,
        compare_ahead=0,
        compare_behind=behind,
    )


def test_push_to_tracked_upstream():
    """The everyday case: the selected remote branch is the upstream. No
    confirmation, no -u, and the URL shown on the page has its credentials hidden.
    """
    plan = plan_push(state(behind=2))
    assert plan.target == "origin/feature" and plan.tracked and plan.exists
    assert not plan.needs_confirmation and not plan.set_upstream
    assert plan.behind == 2
    assert plan.url == "https://***@example.com/p.git"
    assert plan.urls == ("https://***@example.com/p.git",)
    assert plan.args() == ["push", "--no-recurse-submodules", "--no-follow-tags", "--end-of-options",
                           "origin",
                           "refs/heads/feature:refs/heads/feature"]


def test_push_to_other_branch_needs_confirmation():
    """Pushing into an existing remote branch that is not the upstream must be
    confirmed (CLAUDE.md §3), and must not silently change the upstream with -u.
    """
    plan = plan_push(state(compare_ref="origin/main"))
    assert plan.target == "origin/main" and not plan.tracked
    assert plan.needs_confirmation and not plan.set_upstream
    assert plan.args() == ["push", "--no-recurse-submodules", "--no-follow-tags", "--end-of-options",
                           "origin",
                           "refs/heads/feature:refs/heads/main"]


def test_new_branch_gets_upstream():
    """A branch with no upstream and no remote branch selected goes to a new
    branch with the same name on origin, pushed with -u so it becomes the upstream.
    No confirmation: nothing existing on the remote is touched.
    """
    nas = RemoteInfo("nas", "/mnt/nas/p.git", ())
    plan = plan_push(state(upstream=None, compare_ref=None, remote_branches=("origin/main",),
                           remotes=(nas, ORIGIN)))
    assert plan.target == "origin/feature" and not plan.exists
    assert plan.set_upstream and not plan.needs_confirmation
    assert plan.args() == ["push", "-u", "--no-recurse-submodules", "--no-follow-tags", "--end-of-options",
                           "origin",
                           "refs/heads/feature:refs/heads/feature"]


def test_upstream_deleted_on_remote():
    """The upstream's remote branch was deleted (and pruned): the push recreates
    it on the same remote, which is still the upstream, so no -u is needed.
    """
    nas = RemoteInfo("nas", "/mnt/nas/p.git", ())
    plan = plan_push(state(upstream="nas/feature", compare_ref=None, remote_branches=(),
                           remotes=(ORIGIN, nas)))
    assert plan.target == "nas/feature" and plan.tracked and not plan.exists
    assert not plan.set_upstream and not plan.needs_confirmation


def test_preferred_remote_after_bare_init():
    """"Push my-project to it" after creating a bare repository: the push goes to a
    new branch on that remote even though the branch bar shows origin, and the
    existing upstream (origin) is not replaced (no -u).
    """
    nas = RemoteInfo("nas", "/mnt/nas/p.git", ())
    plan = plan_push(state(behind=3, remotes=(ORIGIN, nas)), prefer_remote="nas")
    assert plan.target == "nas/feature" and not plan.exists
    assert not plan.set_upstream and not plan.needs_confirmation
    assert plan.behind == 0  # the behind count belongs to origin/feature
    assert plan.url == "/mnt/nas/p.git"


def test_blocked_states():
    """States where pushing makes no sense are refused with a reason the page
    shows: detached HEAD, no commits yet, no remote, an operation in progress.
    """
    assert "Not on a branch" in plan_push(state(head=None)).blocked
    assert "No commits yet" in plan_push(state(oid=None)).blocked
    assert "No remote" in plan_push(state(remotes=())).blocked
    assert "merge" in plan_push(state(operation=Operation.MERGE)).blocked
    assert "rebase" in plan_push(state(operation=Operation.REBASE)).blocked
    assert plan_push(None).target is None


def test_push_args_never_force():
    """A branch may legally be called "+x". In a short refspec that would read
    "+x:x", a force push; the full refs keep the "+" inside the name.
    """
    args = push_args("+x", "origin", "+x", set_upstream=False)
    assert args == ["push", "--no-recurse-submodules", "--no-follow-tags", "--end-of-options",
                           "origin",
                    "refs/heads/+x:refs/heads/+x"]
    assert not any(a.startswith("+") or a in ("-f", "--force") for a in args)


def test_several_push_urls_always_confirmed():
    """A remote with several push URLs (e.g. GitHub and a NAS) pushes to all of them
    at once: the push is always confirmed, even to the tracked upstream, and the
    plan carries every URL (credentials hidden) for the page and the dialog.
    """
    both = RemoteInfo("origin", "https://user:token@example.com/p.git",
                      ("https://user:token@example.com/p.git", "/mnt/nas/p.git"))
    plan = plan_push(state(remotes=(both,)))
    assert plan.tracked and not plan.other_branch
    assert plan.many_urls and plan.needs_confirmation
    assert plan.urls == ("https://***@example.com/p.git", "/mnt/nas/p.git")
    assert plan.url is None  # no single URL to show in the header


def test_single_push_url_different_from_fetch():
    """A separate pushurl replaces the fetch URL as the push destination; with only
    one of them no extra confirmation is needed.
    """
    split = RemoteInfo("origin", "https://example.com/p.git", ("git@example.com:p.git",))
    plan = plan_push(state(remotes=(split,)))
    assert plan.urls == ("git@example.com:p.git",) and plan.url == "git@example.com:p.git"
    assert not plan.needs_confirmation


def test_new_push_destinations():
    """Like ssh's known_hosts: a push URL that the last push from gitcc to this
    remote did not have (changed outside gitcc) is a new destination, to be
    confirmed; the first push has nothing to compare; a removed URL is not new.
    """
    gh, nas = "git@github.com:acme/p.git", "/mnt/nas/p.git"
    assert new_destinations(None, (gh,)) == ()
    assert new_destinations([gh], (gh,)) == ()
    assert new_destinations([gh], ("git@evil.example:acme/p.git",)) == ("git@evil.example:acme/p.git",)
    assert new_destinations([gh], (gh, nas)) == (nas,)
    assert new_destinations([gh, nas], (gh,)) == ()


# -- summary by file type (milestone 20, CLAUDE.md §4.5) ---------------------------------


def _changes(*items: tuple[str, str]):
    from gitcc.git.models import FileChange

    return [FileChange(path, letter, ".", "history" if letter == "H" else "ordinary")
            for path, letter in items]


def test_file_type_rules():
    """The last suffix of the file name, lower case; a dotfile without another dot
    is its own type; no suffix (or a trailing dot) is "without extension"; a dot in
    a folder name does not count."""
    from gitcc.git.push_plan import NO_EXTENSION, file_type

    assert file_type("src/a.py") == ".py"
    assert file_type("dist/archive.tar.gz") == ".gz"
    assert file_type("README.MD") == ".md"
    assert file_type(".env") == ".env"
    assert file_type("conf/.gitignore") == ".gitignore"
    assert file_type(".env.local") == ".local"
    assert file_type("Makefile") == NO_EXTENSION
    assert file_type("v1.2/LICENSE") == NO_EXTENSION
    assert file_type("odd.") == NO_EXTENSION


def test_extension_summary_counts_the_list_shown():
    """Counted by type, most frequent first, then by name; deleted files apart; H
    files (sent inside the commits) counted like the others."""
    from gitcc.git.push_plan import extension_summary

    summary = extension_summary(_changes(
        ("a.py", "M"), ("b.py", "A"), ("c.PY", "H"), ("README.md", "M"), ("x.json", "A"),
        ("Makefile", "M"), ("old.py", "D"), ("gone.txt", "D"),
    ))
    assert summary.total == 6 and summary.deleted == 2
    assert [(t.label, t.count) for t in summary.types] == [
        (".py", 3), (".json", 1), (".md", 1), ("without extension", 1)]
    assert "2 deleted" in summary.tooltip()


def test_type_pill_lights_up_exactly_its_files():
    """A click on a type pill of the Push pages lights up its files in the tree
    (owner, 2026-12-08): exactly the files the pill counts (same rule as the
    summary: case-insensitive type, deleted files apart, H files included), and the
    "deleted" pill the deleted ones. Both pages pass their tree to the pills."""
    from pathlib import Path

    from gitcc.git.push_plan import DELETED_TYPE, NO_EXTENSION, extension_summary, files_of_type

    files = _changes(("src/a.py", "M"), ("b.PY", "H"), ("README.md", "M"), ("Makefile", "M"),
                     ("old.py", "D"), ("docs/gone.txt", "D"))
    assert files_of_type(files, ".py") == ["src/a.py", "b.PY"]
    assert files_of_type(files, NO_EXTENSION) == ["Makefile"]
    assert files_of_type(files, DELETED_TYPE) == ["old.py", "docs/gone.txt"]
    summary = extension_summary(files)
    assert all(len(files_of_type(files, t.label)) == t.count for t in summary.types)
    widgets = Path(__file__).parents[1] / "src" / "gitcc" / "widgets"
    for name in ("push_page.py", "group_push_page.py"):
        assert "fill_type_pills(self._types, files, self._tree)" in (widgets / name).read_text(encoding="utf-8")


def test_extension_summary_shows_every_type_and_marks_sensitive_ones():
    """Every type is shown, the rarest too (owner, 2026-12-09: the one .sh that
    slipped in among many .py files is exactly the one to see; a "+ n more types"
    hid it, and could hide a lone .pem), most frequent first, all in the tooltip;
    types matching the sensitive patterns are marked."""
    from gitcc.git.push_plan import extension_summary

    many = _changes(*((f"f{i}.py", "A") for i in range(5)), *((f"f.e{i}", "A") for i in range(10)),
                    ("run.sh", "A"), ("k.pem", "A"), (".env", "H"), ("id_rsa", "A"))
    summary = extension_summary(many, ["*.pem", ".env", "id_rsa", "*secret*"])
    labels = [t.label for t in summary.types]
    assert labels[0] == ".py" and {".sh", ".pem", ".env", "without extension"} <= set(labels)
    assert len(labels) == 15 and not hasattr(summary, "more")  # .py, 10 .eN, .sh, .pem, .env, none
    assert all(f"1 {label}" in summary.tooltip() for label in (".sh", ".pem"))
    sensitive = {t.label for t in summary.types if t.sensitive}
    assert sensitive == {".pem", ".env"}  # "without extension" is never a sensitive type
    assert "(may hold secrets)" in summary.tooltip()
    assert not any(t.sensitive for t in extension_summary(many, None).types)


def test_push_page_drops_a_list_still_loading_for_the_previous_repository():
    """Switching repository keeps the page (2026-12-19): a list of outgoing commits
    still loading for the previous repository must not land under the new one with
    its commits and push URLs, and its plan must not stay (security audit
    2026-12-21). set_repo makes the running load stale (its token) and drops the
    plan."""
    import ast

    path = Path(__file__).parents[1] / "src" / "gitcc" / "widgets" / "push_page.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    body = next(ast.get_source_segment(path.read_text(encoding="utf-8"), node) for node in ast.walk(tree)
                if isinstance(node, ast.FunctionDef) and node.name == "set_repo")
    assert "self._load_token += 1" in body
    assert "self._plan = PushPlan(blocked=" in body
    load = next(ast.get_source_segment(path.read_text(encoding="utf-8"), node) for node in ast.walk(tree)
                if isinstance(node, ast.AsyncFunctionDef) and node.name == "_load_outgoing")
    assert load.count("if token == self._load_token:") == 2  # both endings check it
