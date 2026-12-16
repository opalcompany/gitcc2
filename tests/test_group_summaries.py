"""The group gaps (owner, 2026-12-16: "align the functions for groups too"; §4.15:
a linked group behaves like one repository): the summary before the group commit
(with the sensitive files check on every staged file), the group push in the order
and form of a single push, and "Then switch" / "Then merge back" in group mode.
No display needed: the texts are pure (widgets/confirm_text.py); the window's
wiring is read from its source."""

from __future__ import annotations

from conftest import SRC, method_body
from gitcc.git.models import FileChange
from gitcc.widgets.confirm_text import ProjectOut, group_commit_summary, group_push_summary
from test_confirm_summary import PATTERNS, _plan, staged, with_changes


def _group_state(*changes: FileChange, head: str | None = "develop"):
    return with_changes(*changes, head=head)


def test_group_commit_summary_says_what_where_and_who():
    """Like a single commit's summary: the files of every project (the pills count
    them), the group's branch, the group's identity, the message, and how many files
    each project commits, so a commit in the wrong project is seen before it is
    made. The button names the projects (§4.15)."""
    s = _group_state(staged("app/a.py"), staged("app/b.py"), staged("lib/c.md", "A"),
                     FileChange("lib/d.py", ".", "M", "ordinary"))
    summary = group_commit_summary(s, ["app", "lib", "web"], "Fix login\n\nmore", PATTERNS, [],
                                   ("Mario Rossi", "mario@example.com"))
    assert summary.heading == "Commit 3 files in 2 projects?"
    assert summary.action == "Commit in 2 projects"
    assert [c.path for c in summary.files] == ["app/a.py", "app/b.py", "lib/c.md"]
    lines = {line.label: line.text for line in summary.lines}
    assert lines["Branch"] == "every project on develop"
    assert lines["As"] == "Mario Rossi <mario@example.com> (the group's)"
    assert lines["Message"] == "Fix login"
    assert lines["Projects"] == "app · 2 files, lib · 1 file"  # web commits nothing: not listed
    assert summary.proceed_by_default
    assert "1 file with changes not staged stays out of this commit." in summary.notes


def test_group_commit_summary_checks_every_staged_file_for_secrets():
    """Before, a file ticked alone in group mode reached the history unchecked (only
    folder staging was checked): now every staged file of every project is
    checked, by its path inside the project, listed as project/path, and Enter no
    longer commits."""
    s = _group_state(staged("app/main.py"), staged("app/config/.env", "A"), staged("lib/server.pem", "A"))
    summary = group_commit_summary(s, ["app", "lib"], "x", PATTERNS, [], ("M", "m@x"))
    assert "2 files may hold passwords or keys" in summary.warnings[0]
    assert summary.lists == (("May hold secrets", ("app/config/.env", "lib/server.pem")),)
    assert not summary.proceed_by_default
    assert group_commit_summary(s, ["app", "lib"], "x", None, [], ("M", "m@x")).warnings == ()  # check off


def test_group_commit_summary_warns_of_the_identity_it_writes():
    """Rule F: projects whose identity is not the group's get it written first. That
    was a dialog of its own; now a warning of the summary naming them (one dialog,
    not a chain), and then Enter does not commit."""
    s = _group_state(staged("app/a.py"), staged("lib/b.py"))
    summary = group_commit_summary(s, ["app", "lib"], "x", PATTERNS, ["lib"], ("M", "m@x"))
    assert any(w.startswith("lib has another identity: gitcc writes the group's into it") for w in summary.warnings)
    assert not summary.proceed_by_default


def test_group_commit_goes_through_the_summary():
    """The group commit (Commit button and "Then commit") shows the summary first;
    the commit runs only from its action, with the projects the summary warned
    about as already confirmed; any other one (changed meanwhile) or a retry is
    asked again."""
    confirm = method_body("_confirm_commit")
    assert "background.start(self._summarize_group_commit(self._group, message, then, fresh, step))" in confirm
    assert "self._run(lambda: self._commit(" not in confirm  # no commit without the summary
    body = method_body("_summarize_group_commit")
    assert "group_commit_summary(state, group.labels, message, config.current().sensitive_patterns()," in body
    assert "self._group_commit(group, message, confirmed=mismatched), then=then" in body
    assert "on_cancel=skipped, step=step" in body
    commit = method_body("_group_commit")
    assert "if set(mismatched) - set(confirmed) and not await self._confirm_group_identity(" in commit


def _out(label: str, count: int = 2, people=(("Mario", "m@x"),), **plan) -> ProjectOut:
    return ProjectOut(label, _plan(**plan), count, False, (staged("a.py"),), people)


def test_group_push_summary_says_from_to_and_every_url_per_project():
    """Like a single push's summary for every project: the branch, each project's
    remote branch and every push URL (§3: the URL shown is the URL used), the files
    of every project by type (project/path), the projects not pushed."""
    summary = group_push_summary([_out("app", urls=("ssh://nas/app.git",)),
                                  _out("lib", 1, urls=("ssh://nas/lib.git", "git@github.com:me/lib.git"))],
                                 [("web", "nothing to push")], "m@x")
    assert summary.heading == "Push 3 commits in 2 projects?" and summary.action == "Push to 2 projects"
    lines = [(line.label, line.text) for line in summary.lines]
    assert ("From", "local branch feature in every project") in lines
    assert ("app", "feature → origin/feature · 2 commits") in lines
    assert ("At", "ssh://nas/app.git") in lines
    assert ("At", "ssh://nas/lib.git") in lines and ("", "git@github.com:me/lib.git") in lines
    assert [f.path for f in summary.files] == ["app/a.py", "lib/a.py"]
    assert summary.lists == (("Not pushed", ("web: nothing to push",)),)


def test_group_push_summary_warns_per_project():
    """The warnings of a single push, naming the project: several push URLs, a target
    that is not the upstream, names that could not be read, an email other than the
    group's; then Enter does not push. An everyday group push has none."""
    assert group_push_summary([_out("app"), _out("lib")], [], "m@x").proceed_by_default
    summary = group_push_summary([_out("app", urls=("a:/x", "b:/y")),
                                  _out("lib", tracked=False, upstream="origin/main"),
                                  _out("web", people=None),
                                  _out("doc", people=(("Mario", "mario@private.it"),))], [], "m@x")
    assert any(w.startswith("app: origin has 2 push URLs") for w in summary.warnings)
    assert "lib: origin/feature is not the upstream of feature (it tracks origin/main)." in summary.warnings
    assert any(w.startswith("web: gitcc could not read the names") for w in summary.warnings)
    assert any("Mario <mario@private.it>" in w for w in summary.warnings)
    assert not summary.proceed_by_default


def test_group_push_checks_secrets_then_new_urls_then_the_summary():
    """The group push in the order of a single push (§3): the sensitive files check
    on every path any project sends (H files marked), then new push URLs of any
    project, then the summary; each Cancel releases the page. GroupRepo.push still
    checks each project again right before its push."""
    first = method_body("_on_group_push_requested")
    assert "sensitive_paths(item.plan.sent_paths, patterns)" in first
    assert "self._check_group_destinations(group, items)" in first
    assert first.count("on_cancel=lambda: self._group_push_page.set_busy(False)") == 1
    second = method_body("_check_group_destinations")
    assert "new_destinations(known, plan.urls)" in second and "self._confirm_group_push(group, items)" in second
    summary = method_body("_summarize_group_push")
    assert "commit_people(out.revs)" in summary and "group_push_summary(projects, skipped," in summary
    assert "self._run(lambda: self._group_push(group, items))" in summary
    assert "on_cancel=lambda: self._group_push_page.set_busy(False)" in summary


def test_group_mode_switches_after_a_merge_like_one_repository():
    """"Then switch" in group mode: every project read again, the group still on the
    branch the window saw and nothing uncommitted anywhere, the destination a branch
    of every project; then the group switch (all or nothing), whose result decides
    whether the next step runs."""
    after = method_body("_switch_after_merge")
    assert "return await self._group_switch_after_merge(self._group, facts)" in after
    group = method_body("_group_switch_after_merge")
    assert "await group.refresh()" in group and "group_branches.uncommitted(members)" in group
    assert "if group.branch != facts.on or dirty:" in group
    assert "return await self._group_switch(group, facts.current)" in group
    switch = method_body("_group_switch")
    assert "            return False\n" in switch and "\n        return True\n" in switch


def test_group_mode_merges_back_through_the_group_window():
    """"Then merge back" in group mode: the group's Branches view gets the pair
    (destination first, then the source) and the group's Merge… window opens as a
    step, like for one repository."""
    bring = method_body("_bring_back")
    assert "if self.repo is None and self._group is None:" in bring
    page = (SRC / "widgets" / "branches_page.py").read_text(encoding="utf-8")
    show = page[page.index("def show_merge("):page.index("def set_busy(")]
    assert "self._group_view.show_merge(source, destination)" in show
    view = (SRC / "widgets" / "group_branches_view.py").read_text(encoding="utf-8")
    group_show = view[view.index("def show_merge("):view.index("def update(")]
    assert group_show.index("self._choose_destination(destination)") < group_show.index("self._source.set_selected(")


def test_group_ticks_are_no_longer_grey_for_group_mode():
    """The two "In group mode: …" reasons are gone from merge_choice: the group does
    what one repository does."""
    choice = (SRC / "widgets" / "merge_choice.py").read_text(encoding="utf-8")
    assert "In group mode: switch the group" not in choice
    assert "In group mode: on the Branches page" not in choice
