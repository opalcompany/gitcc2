"""The summary before a commit, a push and a merge (owner, 2026-12-15): what goes
where, files by type, identity, and the warnings that used to be dialogs of their
own. No display needed: the texts are pure (widgets/confirm_text.py)."""

from __future__ import annotations

from dataclasses import replace

from conftest import SRC, method_body
from gitcc.git.models import BranchHeader, ConfigValue, FileChange, Identity, StatusResult
from gitcc.widgets.confirm_text import commit_summary, push_summary
from test_push_plan import state

PATTERNS = [".env", "*.pem", "id_rsa"]


def with_changes(*changes: FileChange, head: str | None = "feature", identity: Identity | None = None):
    base = state(head=head)
    header = BranchHeader("abc1234", head, "origin/feature" if head else None)
    ident = identity or Identity(ConfigValue("Mario Rossi", "local", "file:.git/config"),
                                 ConfigValue("mario@example.com", "local", "file:.git/config"))
    return replace(base, status=StatusResult(header, tuple(changes)), identity=ident)


def staged(path: str, letter: str = "M") -> FileChange:
    return FileChange(path, letter, ".", "ordinary")


def test_commit_summary_says_what_where_and_who():
    """The summary names the branch, counts the staged files (the pills get exactly
    them), and says who the commit is from and with which message, so a commit as
    the wrong identity (a client's repository) is seen before it is made."""
    s = with_changes(staged("a.py"), staged("b.py"), staged("README.md", "A"),
                     FileChange("c.py", ".", "M", "ordinary"))
    summary = commit_summary(s, "Fix login\n\nlonger text", False, None, PATTERNS)
    assert summary.heading == "Commit 3 files to feature?"
    assert [c.path for c in summary.files] == ["a.py", "b.py", "README.md"]
    lines = {line.label: line.text for line in summary.lines}
    assert lines["As"] == "Mario Rossi <mario@example.com> (repo config)"
    assert lines["Message"] == "Fix login"
    assert summary.action == "Commit" and summary.proceed_by_default
    assert summary.notes == ("1 file with changes not staged stays out of this commit.",)


def test_commit_summary_checks_every_staged_file_for_secrets():
    """Staging checks folders only (a file ticked alone is not checked, §4.4): the
    commit summary checks every staged file, lists them, and then Enter no longer
    commits (Cancel is the default)."""
    s = with_changes(staged("app.py"), staged("config/.env", "A"), staged("certs/server.pem", "A"))
    summary = commit_summary(s, "Add config", False, None, PATTERNS)
    assert summary.warnings and "2 files may hold passwords or keys" in summary.warnings[0]
    assert summary.lists == (("May hold secrets", ("certs/server.pem", "config/.env")),)
    assert not summary.proceed_by_default
    assert commit_summary(s, "x", False, None, None).warnings == ()  # safety.warn_sensitive off


def test_amend_says_which_commit_it_replaces():
    """"Amend last commit" replaces the last commit (owner, 2026-12-15: not obvious):
    the summary names it and says nothing else is added to the history."""
    s = with_changes(staged("a.py"))
    summary = commit_summary(s, "Fix login, again", True, ("abc1234", "Fix login"), PATTERNS)
    assert summary.heading == "Amend the last commit to feature?" and summary.action == "Amend"
    assert summary.lines[0].label == "Replaces" and summary.lines[0].text == "abc1234 Fix login (not pushed yet)"
    assert "replaced by one with its changes and 1 file added" in summary.notes[0]
    only_message = commit_summary(with_changes(), "Better words", True, ("abc1234", "Fix"), PATTERNS)
    assert "no file is added" in only_message.notes[0]


def test_detached_commit_is_warned_about():
    """On a detached HEAD the commit is on no branch: said as a warning, so Enter
    does not commit."""
    summary = commit_summary(with_changes(staged("a.py"), head=None), "x", False, None, PATTERNS)
    assert summary.heading.startswith("Commit 1 file on a detached HEAD at abc1234")
    assert summary.warnings and not summary.proceed_by_default


def _plan(**kw):
    from gitcc.git.push_plan import plan_push
    return replace(plan_push(state()), **kw)


def test_push_summary_says_from_to_and_every_url():
    """Owner, 2026-12-15: "you are pushing n .py files … from local branch develop to
    remote nas/develop at <address>": local branch, remote branch, every push URL
    (CLAUDE.md §3: the URL shown is the URL used), and the files the page lists (H
    files too: they are sent)."""
    files = (staged("a.py"), staged("b.md", "A"), FileChange("old.key", "A", ".", "history"))
    plan = _plan(urls=("ssh://nas/p.git", "git@github.com:me/p.git"))
    summary = push_summary(plan, 3, False, files, (("Mario", "mario@example.com"),), "mario@example.com", ())
    assert summary.heading == "Push 3 commits to origin/feature?" and summary.action == "Push"
    lines = [(line.label, line.text) for line in summary.lines]
    assert ("From", "local branch feature") in lines and ("To", "remote origin/feature") in lines
    assert ("At", "ssh://nas/p.git") in lines and ("", "git@github.com:me/p.git") in lines
    assert summary.files == files
    assert any("marked H" in note for note in summary.notes)


def test_push_summary_carries_the_old_confirmations_as_warnings():
    """A push into a branch that is not the upstream, or to several push URLs, had a
    dialog of its own: now a warning of the summary, with the same facts, and then
    Enter does not push. An everyday push (tracked, one URL) has none: Enter pushes."""
    assert push_summary(_plan(), 1, False, (), (), None, ()).proceed_by_default
    other = push_summary(_plan(tracked=False, upstream="origin/main"), 1, False, (), (), None, ())
    assert "origin/feature is not the upstream of feature (it tracks origin/main)." in other.warnings
    many = push_summary(_plan(urls=("a:/x", "b:/y")), 1, False, (), (), None, ())
    assert any("origin has 2 push URLs" in w for w in many.warnings) and not many.proceed_by_default
    new = push_summary(_plan(exists=False), 2, False, (), (), None, ())
    assert new.heading == "Create origin/feature with 2 commits?"


def test_push_summary_warns_about_other_emails():
    """A push publishes the names and emails of the commits (owner's clients: a
    private or another client's email must not go out unseen). An email other than
    the identity's is a warning; names unreadable is a warning too, never silence."""
    people = (("Mario", "mario@example.com"), ("Mario", "mario@private.it"))
    summary = push_summary(_plan(), 2, False, (), people, "Mario@Example.com", ())
    assert any("Mario <mario@private.it>" in w and "mario@example.com" not in w.split(":")[-1]
               for w in summary.warnings)
    assert dict((line.label, line.text) for line in summary.lines)["Commits by"] == \
        "Mario <mario@example.com>, Mario <mario@private.it>"
    unread = push_summary(_plan(), 2, False, (), None, "mario@example.com", ())
    assert any("could not read the names" in w for w in unread.warnings)


def test_push_summary_names_the_other_remotes():
    """With the branch on other remotes too (M30), the summary says the push goes to
    this one only, so the second push is not forgotten or assumed."""
    summary = push_summary(_plan(), 1, False, (), (), None, ("nas", "github"))
    assert "feature is also on nas and github: this push goes to origin only." in summary.notes


def test_commit_people_parsed_once_each():
    """Authors and committers, in order, each (name, email) once."""
    from gitcc.git.parsers import parse_people
    data = b"A\x1fa@x\x1fA\x1fa@x\0B\x1fb@x\x1fA\x1fa@x\0"
    assert parse_people(data) == (("A", "a@x"), ("B", "b@x"))


def test_commit_people_reads_the_outgoing_commits(setup):
    """On a real repository: the names and emails of exactly the outgoing commits,
    the author's and a different one set with --author, not those already pushed
    (the initial commit's)."""
    from conftest import commit_file, git
    from test_repo import open_repo, run
    git(setup.alice, "switch", "-q", "-c", "feature")
    commit_file(setup.alice, "a.py", "a\n", "Add a")
    (setup.alice / "b.py").write_text("b\n")
    git(setup.alice, "add", "--", "b.py")
    git(setup.alice, "commit", "-q", "-m", "Add b", "--author", "Alice <alice@private.it>")

    async def scenario():
        repo = await open_repo(setup.alice)
        out = await repo.outgoing("feature", "origin", None)
        return await repo.commit_people(out.revs)

    assert run(scenario()) == (("Alice", "alice@private.it"), ("Alice", "alice@example.com"))


def test_push_goes_through_the_summary():
    """After the sensitive files and new URL dialogs (§3, still apart and first), the
    push summary is shown every time; the push runs only from its action, and Cancel
    releases the page. The summary proceeds by default only without a warning.
    The Push page and a pipeline's Push step (M37) go through the same flow
    (_request_push); the page's list is the one its plan was made from."""
    asked = method_body("_on_push_requested")
    assert "PushRequest(plan, count, page.outgoing, release=lambda: page.set_busy(False)" in asked
    assert "self._request_push(" in asked
    assert "self._summarize_push(req)" in method_body("_confirm_push")
    body = method_body("_summarize_push")
    assert "go = req.go or (lambda: self._run(lambda: self._push(req)))" in body
    assert "show_summary(self, summary, go, on_cancel=req.release)" in body
    assert "finally:\n            req.release()" in method_body("_push")
    dialog = (SRC / "widgets" / "confirm_dialog.py").read_text(encoding="utf-8")
    assert 'default=GO if summary.proceed_by_default else "cancel"' in dialog and "dialogs.choose(" in dialog


def test_branches_are_chips_in_the_summaries():
    """Owner, 2026-12-15: branches and remote branches look as on the pages: chips
    in their kind's color (current teal, local blue, remote purple), the words kept
    for screen readers; drawn by the pages' own Sentence. (The merge's summary is
    the "Merge…" window since M31: test_merge_choice.)"""
    from gitcc.widgets.branch_css import BranchKind
    from gitcc.widgets.confirm_text import Ref
    push = push_summary(_plan(), 1, False, (), (), None, ())
    assert push.lines[0].parts == ("local branch", Ref("feature", BranchKind.CURRENT))
    assert push.lines[1].parts == ("remote", Ref("origin/feature", BranchKind.REMOTE))
    commit = commit_summary(with_changes(staged("a.py")), "x", False, None, None)
    assert commit.lines[0].parts == ("current branch", Ref("feature", BranchKind.CURRENT))
    dialog = (SRC / "widgets" / "confirm_dialog.py").read_text(encoding="utf-8")
    assert "Chip(p.name, p.kind) if isinstance(p, Ref) else p" in dialog


def test_merge_goes_through_the_merge_window():
    """Since M31 (2026-12-16) the "Merge…" window is the merge's summary: the page's
    button only asks for it; a merge runs only from a way chosen there, with the
    branch the window showed (Repo.merge refuses if it changed); the overwrite
    keeps its own confirmation listing everything thrown away. Nothing is busy
    until a way is chosen, so Cancel / Esc leave nothing waiting."""
    page = (SRC / "widgets" / "branches_page.py").read_text(encoding="utf-8")
    assert 'self.emit("merge-window-requested")' in page
    # The page no longer defines them (the group view's own signals of those names,
    # connected by the page, stay: group mode keeps Merge ▾ for now).
    assert '"merge-requested": (' not in page and '"overwrite-requested": (' not in page
    chosen = method_body("_on_merge_chosen")
    assert "self._branches_page.begin_action()" in chosen
    assert "self._merge(facts.source, option.strategy, facts.current, message, shown)" in chosen
    assert "(facts.target_oid, facts.comparison.tip)" in chosen  # the ids shown (audit 2026-12-21, M2)
    assert "self._run(lambda: self._confirm_overwrite(facts.source))" in chosen
    opened = method_body("_open_merge_window")
    assert ('window.connect("chosen", lambda w, option: self._on_merge_chosen(w.facts, option, w.message))'
            in opened)
    assert "self._merge_window is not None" in opened  # never two windows


def test_merge_window_closes_when_its_branches_change():
    """The window is fed while open (the dry run may finish later); if the page's
    branches, or group mode, are no longer those it was opened for, it closes with
    a toast rather than show one merge and run another."""
    feed = method_body("_feed_merge_window")
    assert "opened = (window.facts.source, window.facts.current, window.facts.group is not None)" in feed
    assert "(facts.source, facts.current, facts.group is not None) != opened" in feed
    assert "window.close()" in feed and "window.update(facts)" in feed


def test_pull_that_cannot_fast_forward_opens_the_merge_window():
    """A pull that cannot fast-forward never merges by itself (§4.7): it opens the
    Branches page with the remote branch as source and the "Merge…" window for it
    (owner, 2026-12-15), only when the page really selected that branch. The
    header's Pull and the window's Pull way share this path (_pull_branch,
    2026-12-22)."""
    pull = method_body("_pull_branch")
    assert "self._branches_page.show_merge(exc.target)" in pull
    assert "facts.source == exc.target and self._open_merge_window()" in pull


def test_commit_goes_through_the_summary():
    """The Commit button shows the summary first; the commit runs only from its
    action (group mode too since 2026-12-16: test_group_summaries)."""
    window = (SRC / "window.py").read_text(encoding="utf-8")
    assert '"commit-requested", lambda _p, message, amend: self._confirm_commit(message, amend)' in window
    body = method_body("_summarize_commit")
    assert "show_summary(self, summary, lambda: self._run(lambda: self._commit(message, amend)))" in body
