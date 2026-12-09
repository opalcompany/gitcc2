"""Texts of the page headers, empty states and dry-run cards (milestone 22, plan step 3:
"totals first", "empty states with a next step"). No display needed."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from gitcc import shortcuts
from gitcc.git import urls
from gitcc.git.models import BranchHeader, FileChange, Operation, StatusResult
from gitcc.widgets import summaries
from test_push_plan import state


def change(path: str, letter: str, kind: str = "ordinary") -> FileChange:
    return FileChange(path, letter, ".", kind)


def test_status_totals_by_kind_conflicts_first():
    """The Commit header says what kind of changes there are (F28), conflicts first
    because they block the commit; nothing at all without changes."""
    changes = [change("a", "M"), change("b", "M"), change("c", "A"), change("d", "?", "untracked"),
               change("e", "U", "unmerged"), change("f", "D")]
    assert summaries.status_totals(changes) == "1 conflicted · 2 modified · 1 added · 1 deleted · 1 untracked"
    assert summaries.status_totals([]) == ""


def test_commit_empty_state_offers_the_next_step():
    """No changes (F8): with unpushed commits, the empty state offers "Review and push"
    (the Push page); without, it only says everything is committed. (Changes hidden
    by the Commit page's filters have their own state there.)"""
    ahead = replace(state(), compare_ahead=3)
    step = summaries.commit_empty_state(ahead)
    assert (step.title, step.button, step.action) == ("Everything is committed", "Review and push", "win.show-push")
    assert "3 commits are not pushed yet" in step.description
    assert summaries.commit_empty_state(replace(state(), compare_ahead=1)).description == "1 commit is not pushed yet."


def test_commit_empty_state_says_the_step_after_committing():
    """Owner, 2026-12-09: with nothing to commit the Commit page (the page seen first)
    says what comes next, so commits to push or to pull are not missed: push first
    (behind too is said, the Push page offers Pull), then Pull, then Add remote…,
    a branch not on the remote yet → Push page; in step → when it was fetched, with
    Fetch. No button while an operation is in progress, on a detached HEAD or on an
    unborn branch (nothing there can help)."""
    def step(s):
        found = summaries.commit_empty_state(s, now=1_000_000)
        return found.description, found.action

    both = replace(state(), compare_ahead=2, compare_behind=1)
    assert step(both) == ("2 commits are not pushed yet. origin/feature has 1 commit to pull too.", "win.show-push")
    assert step(state(behind=3)) == ("origin/feature has 3 commits you do not have yet.", "win.pull")
    assert step(state(remotes=())) == ("The repository has no remote yet: add one to push your commits.",
                                       "win.add-remote")
    new_branch = replace(state(compare_ref=None), selected_remote="origin", compare_ahead=None)
    assert step(new_branch) == ("feature is not on origin yet.", "win.show-push")
    assert step(replace(state(), last_fetch=1_000_000 - 7200)) == ("In step with origin/feature (fetched 2 h ago).",
                                                                  "win.fetch")
    assert step(state()) == ("In step with origin/feature (never fetched).", "win.fetch")
    assert step(state(operation=Operation.MERGE))[1] is None
    assert step(state(head=None))[1] is None  # detached
    unborn = summaries.commit_empty_state(state(oid=None, behind=None))
    assert (unborn.title, unborn.button) == ("No files yet", None)


def test_push_blocked_step_names_the_fix():
    """A blocked push is explained once (F2), with the button that solves it: https
    off → "Turn on https…", no commits → the Commit page, no remote → Add remote; other
    reasons (detached HEAD, an operation in progress) have no button."""
    urls.set_https_allowed(False)  # the suite turns https on (conftest); here it is off, as by default
    https = summaries.push_blocked_step("Protocol not allowed: https.", ("https://host/x.git",))
    assert (https.button, https.action) == ("Turn on https…", "win.https")
    assert summaries.push_blocked_step("No commits yet. Commit first, then push.", ()).action == "win.show-commit"
    assert summaries.push_blocked_step("No remote configured. Add a remote to push.", ()).action == "win.add-remote"
    other = summaries.push_blocked_step("Not on a branch. Switch to a branch to push.", ())
    assert other.button is None and other.description.startswith("Not on a branch")


def test_dry_run_card_texts():
    """The dry-run card (M6) says what comes in and names at most three conflicted
    files."""
    assert summaries.merge_summary(4, False, 5, ()) == ["4 incoming commits · 5 files"]
    assert summaries.merge_summary(1, False, 1, ("a.py",)) == ["1 incoming commit · 1 file", "⚠ a.py"]
    assert summaries.merge_summary(200, True, 9, ("a", "b", "c", "d", "e"))[1] == "⚠ a, b, c and 2 more"
    assert summaries.merge_summary(200, True, 9, ())[0].startswith("more than 200 incoming commits")


def test_failure_title_names_the_action():
    """An error dialog or toast says which action failed (F11), not "The Git command
    failed"; the internal -c options of the real command line are skipped."""
    internal = ["git", "-c", "core.quotepath=false", "-c", "protocol.allow=never"]
    assert summaries.failure_title([*internal, "fetch", "--prune", "--no-recurse-submodules",
                                    "--end-of-options", "origin"]) == "Fetch from origin failed"
    assert summaries.failure_title([*internal, "fetch", "--prune", "--all"]) == "Fetch all remotes failed"
    assert summaries.failure_title([*internal, "push", "--no-follow-tags", "--end-of-options", "nas",
                                    "refs/heads/a:refs/heads/a"]) == "Push to nas failed"
    assert summaries.failure_title([*internal, "switch", "main"]) == "Switch to main failed"
    assert summaries.failure_title([*internal, "commit", "-F", "/tmp/x"]) == "Commit failed"
    assert summaries.failure_title([*internal, "frobnicate"]) == "git frobnicate failed"
    assert summaries.failure_title(["git"]) == "The Git command failed"


def test_security_dialogs_list_every_item():
    """F23: a security decision shows every item it decides on (files, URLs,
    settings), in a scrollable list; the old "… and n more" cut-off is gone from the
    window's dialogs, every widget module (dialogs move there during the refactoring
    R1d, 2026-12-07) and the sensitive files module."""
    import re
    src = Path(summaries.__file__).parents[1]
    cut_off = re.compile(r"… and \{|and \{[^}]*\} more|MAX_LISTED")
    for path in [src / "window.py", src / "git/sensitive.py", *(src / "widgets").glob("*.py")]:
        if path.name == "summaries.py":
            continue  # one-line dry-run summaries name 3 files; their dialogs list every one
        assert not cut_off.search(path.read_text(encoding="utf-8")), path.name


def test_confirmations_default_to_cancel():
    """dialogs.choose (and confirm and ask, built on it): Esc always answers Cancel,
    and Cancel is the default (Enter) unless the caller says the action is harmless and
    undoable (Undo commit); destructive is confirm's default look. A confirmation
    moved into the helpers cannot lose these (refactoring R1d, 2026-12-07)."""
    source = (Path(summaries.__file__).parent / "dialogs.py").read_text(encoding="utf-8")
    chosen = source[source.index("def choose("):source.index("def confirm(")]
    assert 'dialog.set_close_response("cancel")' in chosen
    assert 'default: str = "cancel"' in chosen
    assert "dialog.set_default_response(default)" in chosen
    body = source[source.index("def confirm("):source.index("async def ask(")]
    assert 'default=action_id if default_action else "cancel"' in body
    assert "default_action: bool = False" in body
    assert "appearance: Adw.ResponseAppearance = Adw.ResponseAppearance.DESTRUCTIVE" in body
    asked = source[source.index("async def ask("):source.index("def git_error(")]
    assert "on_cancel=lambda: done(False)" in asked


def test_data_loss_confirmations_use_the_helpers():
    """The confirmations before data can be lost (discard, merge, overwrite, delete
    branch, their group versions, staging an ignored file) go through dialogs.confirm
    / choose, so Cancel stays their default and Esc answer, and none of them makes the
    action the default (refactoring R1d step 2b round 2, 2026-12-07)."""
    import re
    source = (Path(summaries.__file__).parents[1] / "window.py").read_text(encoding="utf-8")
    for name in ("_on_discard_requested", "_on_stage_ignored_requested", "_on_merge_requested",
                 "_confirm_overwrite", "_on_group_merge_requested", "_confirm_group_overwrite",
                 "_confirm_delete_branch", "_confirm_group_delete"):
        start = re.search(rf"\n    (async )?def {name}\(", source).start()
        end = re.search(r"\n    (async )?def ", source[start + 1:]).start() + start + 1
        body = source[start:end]
        assert "Adw.AlertDialog(" not in body, name
        assert "dialogs.confirm(" in body or "dialogs.choose(" in body, name
        assert "default_action" not in body and "default=" not in body, name


def test_delete_branch_dialogs_are_wide():
    """The Delete branch… confirmations (one repository and group) list commits,
    push URLs and commands: in the narrow default dialog the owner could read too
    little to decide (2026-12-09), so they ask dialogs.choose for the wide layout."""
    import re
    source = (Path(summaries.__file__).parents[1] / "window.py").read_text(encoding="utf-8")
    for name in ("_confirm_delete_branch", "_confirm_group_delete"):
        start = re.search(rf"\n    (async )?def {name}\(", source).start()
        end = re.search(r"\n    (async )?def ", source[start + 1:]).start() + start + 1
        assert "wide=True" in source[start:end], name


def test_delete_a_branch_is_not_in_the_current_branch_header():
    """Delete a branch… sat as a ⋮ in the current branch's panel header, which read
    as "delete the current branch" (owner, 2026-12-09; gitcc never deletes it). It is
    now a button of its own in the row under the panels, in both Branches views, and
    the right panel's header holds no delete menu."""
    root = Path(summaries.__file__).parent
    for name in ("branches_page.py", "group_branches_view.py"):
        source = (root / name).read_text(encoding="utf-8")
        assert "options.append(self._delete_menu)" in source, name
        assert "self._right.add_header_widget(self._delete_menu" not in source, name
        assert "_right_menu" not in source, name
        assert 'append_submenu("Delete branch"' not in source, name


def test_group_delete_rows_summarize_and_flag_what_matters():
    """The group Delete branch dialog folds each project into one line (owner,
    2026-12-09). The line must still say the upstream's state, what is lost and how
    many protected branches have it; a project losing commits or with a new push URL
    is flagged, so the dialog opens it (a fold must never hide lost work or a new
    destination)."""
    from gitcc.git.models import DeletePlan, LogEntry
    tip = "a" * 40
    lost = (LogEntry("b" * 40, "bbbbbbb", "wip", "Ann", 0),)
    plan = DeletePlan("feature", tip, "origin/feature", (), False, False, remote="origin",
                      remote_branch="feature", upstream_oid=tip,
                      protected=(("main", 0, 3), ("develop", 2, 0)), push_urls=("git@h:r.git",))
    text, attention = summaries.delete_project_summary(plan, 0, True)
    assert text == "origin/feature in sync · nothing lost · merged into 1 of 2 protected branches · 1 push URL"
    assert not attention
    assert summaries.delete_project_summary(plan, 1, True) == (
        "origin/feature in sync · nothing lost · merged into 1 of 2 protected branches · 1 push URL (1 new)", True)
    assert summaries.delete_project_summary(plan, 1, False)[1] is False  # no remote deletion: URL not used
    behind = replace(plan, upstream_oid="c" * 40, upstream_ahead=1, upstream_behind=2, unique=lost, protected=())
    text, attention = summaries.delete_project_summary(behind, 0, False)
    assert text == "origin/feature not in sync (↑1 ↓2) · 1 commit only here, lost"
    assert attention
    alone = replace(plan, upstream=None, upstream_oid=None, protected=())
    assert summaries.delete_project_summary(alone, 0, False) == ("no remote branch · nothing lost", False)


def test_group_delete_dialog_folds_projects_but_opens_the_flagged_ones():
    """The folded project rows of the group Delete branch dialog start open where
    the summary flags them (commits lost, new push URL): never hidden behind a
    click (§3: a new destination is confirmed; work lost is shown first)."""
    import re
    source = (Path(summaries.__file__).parents[1] / "window.py").read_text(encoding="utf-8")
    start = re.search(r"\n    async def _confirm_group_delete\(", source).start()
    body = source[start:re.search(r"\n    (async )?def ", source[start + 1:]).start() + start + 1]
    assert "summaries.delete_project_summary(" in body
    assert "dialogs.folded_list(" in body and "expanded=attention" in body


def test_security_confirmations_use_the_helpers():
    """The §3 confirmations (files from another folder, programs, Hooks and LFS, https,
    sensitive files when staging a folder and when pushing, new push URLs, push to
    another branch or several URLs, group push) go through dialogs.confirm / choose /
    ask, so Esc always keeps things as they are. Only the group push makes its action
    the default, and only when nothing needs attention (as before the refactoring R1d
    step 2b round 2, 2026-12-07); the switches keep their "Keep them off" wording."""
    import re
    source = (Path(summaries.__file__).parents[1] / "window.py").read_text(encoding="utf-8")

    def method(name: str) -> str:
        start = re.search(rf"\n    (async )?def {name}\(", source).start()
        return source[start:re.search(r"\n    (async )?def ", source[start + 1:]).start() + start + 1]

    for name in ("_confirm_worktree_elsewhere", "_review_programs", "_review_hooks", "_review_https",
                 "_stage_folders", "_on_push_requested", "_check_destinations", "_confirm_push",
                 "_on_group_push_requested"):
        body = method(name)
        assert "Adw.AlertDialog(" not in body, name
        assert re.search(r"dialogs\.(confirm|choose|ask)\(", body), name
        assert "default=" not in body, name
        if name == "_on_group_push_requested":
            assert "default_action=not attention" in body
        else:
            assert "default_action" not in body, name
    assert 'cancel_label="Keep them off"' in method("_review_programs")
    assert 'cancel_label="Keep them off"' in method("_review_hooks")
    assert 'cancel_label="Keep it off"' in method("_review_https")


def test_group_undone_says_what_went_back():
    """After a group action that failed in one project (merge, overwrite, the group
    cherry-pick of explorer step B3), the main window and the explorer say the same
    thing: nothing changed and which projects went back; uncommitted changes lost
    where they were listed; or the projects that could not go back, to be checked."""
    from gitcc.git.group_repo import GroupUndoneError
    clean = GroupUndoneError("cherry-pick", "api", "an untracked file would be overwritten.", ["app"], [])
    heading, body, items = summaries.group_undone(clean)
    assert heading == "Nothing was changed: the cherry-pick failed in api"
    assert body == "an untracked file would be overwritten. Every project went back to where it was."
    assert items == [("app", "went back")]
    lost = GroupUndoneError("overwrite", "api", "refused", ["app"], [], lost=["app"])
    assert "lost in app" in summaries.group_undone(lost)[1]
    stuck = GroupUndoneError("merge", "api", "refused", [], ["app could not go back (locked)"])
    heading, _body, items = summaries.group_undone(stuck)
    assert heading.endswith("not everything could be undone") and items == [("app could not go back (locked)",
                                                                             "check it")]


def test_files_page_parts_come_from_one_module():
    """Files page step F0 (owner 2026-12-07: extract, never copy): the filter bar
    (kind toggles with their counts, the staged menu, "Showing n of m · Clear") is
    widgets/filter_bar.py, the diff / content preview widgets/file_preview.py, the
    Expand / Collapse all buttons ChangeTreeView.expand_buttons; the Commit page and
    the explorer use them instead of their own copies."""
    src = Path(summaries.__file__).parent
    for path in src.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        if path.name != "filter_bar.py":
            assert "Tracked files with changes" not in text and "Staged only" not in text, path.name
        if path.name != "file_preview.py":
            assert "Too large to show here" not in text, path.name
        if path.name != "change_tree_view.py":
            assert '"Collapse all"' not in text, path.name


def test_type_pills_come_from_one_module_also_on_the_commit_page():
    """The file type pills (counts by type, a click lights up the files) are
    widgets/type_pills.py, used by the Push page, the group Push page and, since
    2026-12-09 (owner: "five .py files, or did a .sh slip in?"), the Commit page's
    "Will be committed" with its own list; no page keeps a copy."""
    src = Path(summaries.__file__).parent
    for path in src.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        if path.name != "type_pills.py":
            assert "def fill_type_pills" not in text and "more type" not in text, path.name
    for name in ("push_page.py", "group_push_page.py", "commit_page.py"):
        assert "from gitcc.widgets.type_pills import fill_type_pills" in (src / name).read_text(encoding="utf-8")
    commit = (src / "commit_page.py").read_text(encoding="utf-8")
    assert "fill_type_pills(self._staged_types, staged, self._staged_tree" in commit


def test_dry_run_lines_and_project_chips_come_from_one_module():
    """Every dry run (merge, group merge, Pick commits, group cherry-pick) is shown by
    widgets/dry_run_line.py, so only its icon carries a color and the wording is the
    same everywhere; the project chips of group mode come from widgets/project_chips.py
    (explorer step B reuses both; owner 2026-12-07: extract, never copy)."""
    src = Path(summaries.__file__).parents[1]
    for path in [src / "window.py", *(src / "widgets").glob("*.py")]:
        text = path.read_text(encoding="utf-8")
        if path.name != "dry_run_line.py":
            assert "dry run failed:" not in text and "badge.value" not in text, path.name
        if path.name != "project_chips.py":
            assert '"Projects:"' not in text, path.name


def test_repeated_dialog_lines_have_one_wording():
    """The reflog line (delete branch, overwrite, their group versions) and the
    protected branch warning (merge, group merge, cherry-pick) say the same thing in
    the same words everywhere, and are written only in summaries.py; folders are chosen
    with one helper (refactoring R1d step 3, 2026-12-07)."""
    assert summaries.reflog_note() == ("Removed commits can still be found for a while in Git's reflog "
                                       "(git reflog), from a terminal.")
    assert "each project's reflog (git reflog)" in summaries.reflog_note(group=True)
    assert summaries.protected_note("main") == "main is a protected branch (safety.protected_branches)."
    src = Path(summaries.__file__).parents[1]
    for path in [src / "window.py", *(src / "widgets").glob("*.py")]:
        text = path.read_text(encoding="utf-8")
        if path.name != "summaries.py":
            assert "can still be found for a while" not in text, path.name
            assert "is a protected branch (safety.protected_branches)." not in text, path.name
        if path.name != "dialogs.py":
            assert "Gtk.FileDialog(" not in text, path.name


def test_window_dialogs_and_toasts_come_from_one_place():
    """Every dialog of the main window and the widget modules is built by
    widgets/dialogs.py (Cancel the Esc answer, lists never cut off) and every toast of
    the main window by MainWindow.toast, which escapes the text: a branch or file name
    with "&" or "<" is shown as it is, never read as markup. Forms (Add remote,
    identity, group name) keep their action off while the input is invalid
    (refactoring R1d steps 2b and 3, 2026-12-07)."""
    src = Path(summaries.__file__).parents[1]
    window = (src / "window.py").read_text(encoding="utf-8")
    for path in [src / "window.py", *(src / "widgets").glob("*.py")]:
        if path.name != "dialogs.py":  # R1d step 3: the widget modules too
            assert "Adw.AlertDialog(" not in path.read_text(encoding="utf-8"), path.name
    assert window.count("Adw.Toast(") == 1
    assert "Adw.Toast(title=GLib.markup_escape_text(message)" in window
    source = (src / "widgets" / "dialogs.py").read_text(encoding="utf-8")
    form = source[source.index("def form("):source.index("async def ask(")]
    assert "choose(" in form
    assert "dialog.set_response_enabled(checked, text is None)" in form
    assert "on_changed()" in form  # checked once before the first keystroke
    # Enter in a field chooses only an action that is the default and allowed now.
    assert "if default == checked:" in form
    assert "if dialog.get_response_enabled(checked):" in form


def test_commit_rows_come_from_one_module():
    """Every commit list (Push page, group Push page, Branches panels, explorer, path
    history) builds its rows with widgets/commit_rows.py: a row class defined again
    in a page would drift (another tooltip, no project label) and pages would import
    each other (refactoring R1c, 2026-12-07)."""
    import re
    widgets = Path(summaries.__file__).parent
    defined = [p.name for p in widgets.glob("*.py")
               if re.search(r"^class \w*CommitRow\(", p.read_text(encoding="utf-8"), re.M)]
    assert defined == ["commit_rows.py"]
    for path in widgets.glob("*.py"):
        assert "push_page import CommitRow" not in path.read_text(encoding="utf-8"), path.name


def test_context_menus_open_one_way():
    """Context menus (console, file trees, Push page) are opened by one helper,
    widgets/menus.popup_menu_at: the same look (no arrow, at the pointer) and the
    popover always removed after closing, wherever a menu is added later
    (refactoring R1c, 2026-12-07)."""
    src = Path(summaries.__file__).parents[1]
    users = sorted(str(p.relative_to(src)) for p in src.rglob("*.py")
                   if "set_pointing_to(" in p.read_text(encoding="utf-8"))
    assert users == ["widgets/menus.py"]


def test_status_messages_and_spinners_come_from_one_widget():
    """Pages show their messages and loading spinners through StatusStack: the
    description is always escaped (a path or a git message with "<" or "&" once
    broke the history dialog's markup), a pending spinner never replaces a message
    shown meanwhile, and the 300 ms delay (F7) is defined once (refactoring R1c,
    2026-12-07)."""
    import re
    widgets = Path(summaries.__file__).parent
    texts = {p.name: p.read_text(encoding="utf-8") for p in widgets.glob("*.py")}
    assert [n for n, t in texts.items() if re.search(r"^LOADING_DELAY_MS = ", t, re.M)] == ["status_stack.py"]
    for name in ("push_page.py", "group_push_page.py", "branches_page.py", "versions_list.py", "history_list.py"):
        assert "StatusStack(" in texts[name] and "Adw.StatusPage(" not in texts[name], name
    source = texts["status_stack.py"]
    show_message = source[source.index("def show_message"):source.index("def focus_button")]
    # Escaping happens in set_status (checked by the next test for every description).
    assert "self.stop_loading()" in show_message and "set_status(self._message" in show_message


def test_status_texts_are_escaped_and_source_views_follow_one_scheme():
    """Every status page description goes through status_stack.set_status (escaped:
    a path, an ignore rule or a git message with "<" or "&" would break the markup
    and hide the text), and the light/dark source scheme is handled once, in
    widgets/source_view.py, for the diff pane and the explorer's file view
    (refactoring R1c, 2026-12-07)."""
    src = Path(summaries.__file__).parents[1]
    for path in [src / "window.py", *(src / "widgets").glob("*.py")]:
        text = path.read_text(encoding="utf-8")
        for line in text.splitlines():
            if ".set_description(" in line:
                assert "markup_escape_text" in line, f"{path.name}: {line.strip()}"
        if path.name != "source_view.py":
            assert "StyleSchemeManager" not in text, path.name


def test_one_line_warnings_use_one_widget():
    """A one-line warning (detached HEAD on the Commit page; protected branch and
    fast-forward hint on the Branches page, also in group mode) is a WarningLine:
    always the warning icon with its words, never color alone (§4.11), and hidden
    whenever it has nothing to say (refactoring R1c, 2026-12-07)."""
    src = Path(summaries.__file__).parent
    for name in ("commit_page.py", "branches_page.py", "group_branches_view.py"):
        text = (src / name).read_text(encoding="utf-8")
        assert "WarningLine(" in text and 'Gtk.Box(spacing=6, visible=False, css_classes=["warning"])' not in text, name
    line = (src / "warning_line.py").read_text(encoding="utf-8")
    assert "dialog-warning-symbolic" in line and "self.set_visible(bool(text))" in line


def test_membership_messages_say_what_happened_to_the_link():
    """Moving or removing a repository says what it did to linked groups (owner,
    2026-12-08; the old toasts never said a group was unlinked): the linked group
    left stays linked, or not with fewer than two projects; a linked group joined
    needs Link… again (the new project was never aligned)."""
    assert summaries.moved_text("api", None, "Work", True, []) == "api is no longer in Work; Work stays linked"
    assert summaries.moved_text("api", None, "Work", True, ["Work"]) == (
        "api is no longer in Work; Work is no longer linked: fewer than two projects are left")
    assert summaries.moved_text("api", "Home", "Work", False, ["Home"]) == (
        "Moved api to Home; Home is no longer linked: Link… aligns the new project first")
    assert summaries.moved_text("api", "Home", None, False, []) == "Moved api to Home"
    assert summaries.moved_text("api", None, None, False, []) == "api is no longer in a group"
    assert summaries.added_text("web", "Work", ["Work"]) == (
        "Added web to Work; Work is no longer linked: Link… aligns the new project first")
    assert summaries.added_text("web", None, []) == "Added web"
    assert summaries.link_note("Work", False, []) == ""


def test_project_filter_from_the_pills():
    """The pills of the context band filter the pages by project (owner,
    2026-12-08): a click shows only that project, a click on the only one shown
    shows all again, Ctrl+click adds or removes one; never nothing (removing the
    last shows all); the band says how many are shown."""
    labels = ["app", "api", "web"]
    assert summaries.next_shown(None, "api", labels, add=False) == {"api"}
    assert summaries.next_shown({"api"}, "api", labels, add=False) is None
    assert summaries.next_shown({"api"}, "web", labels, add=False) == {"web"}
    assert summaries.next_shown({"api"}, "web", labels, add=True) == {"api", "web"}
    assert summaries.next_shown({"api", "web"}, "web", labels, add=True) == {"api"}
    assert summaries.next_shown({"api"}, "api", labels, add=True) is None
    assert summaries.next_shown(None, "app", labels, add=True) == {"api", "web"}
    assert summaries.next_shown({"api", "web"}, "app", labels, add=True) is None  # all again
    assert summaries.project_filter_text({"api", "web"}, labels) == "Showing 2 of 3 projects"
    assert summaries.project_filter_text(None, labels) == ""


def test_one_project_filter_never_on_the_push_page():
    """The pills of the context band are the one project filter (owner,
    2026-12-08): the Branches and Files pages have no project list of their own;
    the Commit page's folder ticks take only the projects shown (stage_filter); the
    group Push page is never narrowed (the commits shown are the commits sent,
    CLAUDE.md §3) and says so while the filter is on."""
    src = Path(summaries.__file__).parent
    for name in ("group_branches_view.py", "files_page.py"):
        assert "ProjectChips" not in (src / name).read_text(encoding="utf-8"), name
    commit = (src / "commit_page.py").read_text(encoding="utf-8")
    assert "return self._visible" in commit
    assert "return self._in_projects(change.path) and self._filter.shows(change)" in commit
    push = (src / "group_push_page.py").read_text(encoding="utf-8")
    assert "set_projects_shown" not in push and "summaries.PUSH_NOT_FILTERED" in push
    window = (src.parent / "window.py").read_text(encoding="utf-8")
    start = window.index("def _on_projects_shown")
    body = window[start:window.index("\n    def ", start + 1)]
    assert "self._group_push_page.set_project_filter_on(shown is not None)" in body
    assert "_group_push_page.set_projects_shown" not in body


def test_group_push_badge_counts_every_project():
    """In group mode the Push and Pull badges count every project against the
    group's remote branch (owner, 2026-12-08: they followed the open project only,
    so a group with commits to push showed nothing); a project whose branch is not
    on the remote yet makes the Push badge say "new"; a project off the group's
    branch or without the remote is not counted (its pill warns)."""
    app = replace(state(), compare_ahead=2, compare_behind=1)
    api = replace(state(), compare_ahead=3)
    web = state(remote_branches=("origin/main",), compare_ref=None)  # feature not on origin yet
    off = replace(state(head="main"), compare_ahead=9)
    totals = summaries.group_sync_totals([("app", app), ("api", api), ("web", web), ("off", off)],
                                         "feature", "origin")
    assert (totals.ahead, totals.behind) == (5, 1)
    assert (totals.ahead_in, totals.behind_in, totals.not_there) == (("app", "api"), ("app",), ("web",))
    assert totals.push_badge == "5"
    assert totals.push_words == "5 commits to push in app and api; web: the branch is not on the remote yet"
    assert totals.pull_words == "1 commit to pull in app"
    only_new = summaries.group_sync_totals([("web", web)], "feature", "origin")
    assert only_new.push_badge == "new" and only_new.ahead == 0
    assert summaries.group_sync_totals([("app", app)], "feature", None).push_badge == ""


def test_group_branch_is_chosen_in_the_context_band():
    """In group mode the context band's branch is a dropdown, as in one repository
    (owner, 2026-12-08: it could be changed only on the Branches page): it offers
    every branch, the same list as the Branches page's (switch_choices: those not
    local everywhere with their note), and goes through the window's one switch
    path (all or nothing, the plan asked first when a branch is taken or created);
    after a Cancel or a refusal both dropdowns go back to the group's branch."""
    src = Path(summaries.__file__).parent
    bar = (src / "group_bar.py").read_text(encoding="utf-8")
    assert "branch_dropdown(BranchKind.CURRENT)" in bar and "switch_choices(members, group.branch)" in bar
    view = (src / "group_branches_view.py").read_text(encoding="utf-8")
    assert "switch_choices(members, branch)" in view and "not offered on the right" not in view
    for text in (bar, view):
        assert "noted_factory(" in text
    assert 'self.emit("switch-requested", name)' in bar and 'action_name="win.new-branch"' in bar
    window = (src.parent / "window.py").read_text(encoding="utf-8")
    assert 'self._group_bar.connect("switch-requested", self._on_group_switch_requested)' in window
    start = window.index("def _group_dropdowns_back")
    body = window[start:window.index("\n    def ", start + 1)]
    assert "self._branches_page.update_group()" in body and "self._update_context_band()" in body


def test_project_chips_wrap():
    """The project chips (explorer) wrap onto more lines: in one row a large group
    asked the window for thousands of pixels and the window went wild (owner,
    2026-12-08: "AdwToastOverlay exceeds GitccMainWindow width")."""
    text = (Path(summaries.__file__).parent / "project_chips.py").read_text(encoding="utf-8")
    assert "self._flow = WrapBox(" in text and "self._flow.append(button)" in text
    assert "self.append(button)" not in text


def test_group_push_cards_in_a_grid_urls_whole():
    """The group Push page's project cards in fixed rows and columns (owner,
    2026-12-08: one under the other took the whole page; side by side at their own
    widths did not please): equal cells, as many columns as fit, stretched to fill
    the row. In a card the push URLs start at its left edge, under the project and
    its status, using its whole width; nothing is cut with "…": every push URL is
    shown whole (CLAUDE.md §3, the URL shown is the URL used)."""
    from gitcc.widgets.layout import grid_cells
    assert grid_cells(300, 1000, 6) == (3, 329)  # 3 × 329 + 2 × 6 = 999
    assert grid_cells(300, 250, 6) == (1, 250)  # narrower than a cell: one column
    assert grid_cells(0, 500, 6) == (1, 500)
    page = (Path(summaries.__file__).parent / "group_push_page.py").read_text(encoding="utf-8")
    assert "self._rows = WrapBox(spacing=layout.INNER, row_spacing=layout.INNER, grid=True)" in page
    start = page.index("def _project_row")
    body = page[start:page.index("\n    def ", start + 1)]
    assert "ellipsize" not in body and "wrap_mode=Pango.WrapMode.WORD_CHAR" in body
    assert 'row.append(Gtk.Label(label=f"{caption}' in body  # the card's own column, not the status'


def test_wrapping_rows_and_no_flowbox():
    """Rows that wrap (pills of the context band, explorer chips, file types on the
    Push pages) use WrapBox, never Gtk.FlowBox: it gave its last row less height than
    its children needed and drew them over the identity box ("FlowBoxChild (needs
    32 px, has 6)", owner 2026-12-08). WrapBox measures and lays out with the same
    rule: in order, a new row when the next item does not fit, an item wider than a
    row on a row of its own."""
    from gitcc.widgets.layout import wrap_rows
    assert wrap_rows([40, 40, 40], 130, 6) == [[0, 1], [2]]
    assert wrap_rows([40, 40, 40], 132, 6) == [[0, 1, 2]]
    assert wrap_rows([200, 30], 100, 6) == [[0], [1]]
    assert wrap_rows([], 100, 6) == []
    src = Path(summaries.__file__).parents[1]
    for path in [src / "window.py", *(src / "widgets").glob("*.py")]:
        assert "Gtk.FlowBox(" not in path.read_text(encoding="utf-8"), path.name


def test_wrapping_parts_are_not_toolbar_top_bars():
    """The context band (group pills, warnings that wrap) and the banners sit in the
    window's content above the pages, never among Adw.ToolbarView's top bars: there
    a wrapping part got the height it needs at its narrowest (one pill per line),
    and a group of 20 projects left an empty band over half the page (owner,
    2026-12-08). Top bars hold only header bars and the 3 px strip."""
    src = Path(summaries.__file__).parents[1]
    window = (src / "window.py").read_text(encoding="utf-8")
    for part in ("self._context_band", "self._banner", "self._trust_banner"):
        assert f"add_top_bar({part})" not in window, part
        assert f"content.append({part})" in window, part
    for path in [src / "window.py", *(src / "widgets").glob("*.py")]:
        for line in path.read_text(encoding="utf-8").splitlines():
            if "add_top_bar(" in line:
                assert any(ok in line for ok in ("HeaderBar", "header", "bar)", "self._strip")), \
                    f"{path.name}: {line.strip()}"


def test_background_work_is_held_until_done():
    """A load or preview started from the UI is held until it ends: asyncio keeps
    only a weak reference to a task, and a collected one would leave a page without
    its result. Every UI module starts work through widgets.background.start, never
    with a bare ensure_future (code review, 2026-12-07)."""
    import asyncio
    import gc
    from gitcc.widgets import background

    async def scenario():
        gate = asyncio.Event()
        finished = []

        async def work():
            await gate.wait()
            finished.append(True)

        background.start(work())  # the caller keeps nothing
        gc.collect()
        assert background.running() == 1
        gate.set()
        for _ in range(3):
            await asyncio.sleep(0)
        assert finished == [True] and background.running() == 0

    asyncio.run(scenario())
    src = Path(summaries.__file__).parents[1]
    bare = sorted(str(p.relative_to(src)) for p in [src / "window.py", *(src / "widgets").glob("*.py")]
                  if "ensure_future(" in p.read_text(encoding="utf-8") and p.name != "background.py")
    assert bare == []


def test_shortcuts_are_one_list():
    """The shortcuts window and the registered accelerators come from one list
    (F17), so they cannot drift apart; every accelerator uses <Primary>, never
    <Control> (Ctrl on Linux, ⌘ on macOS), and no key is given to two actions; the
    pages keep the switcher's order."""
    accels = shortcuts.accelerators()
    assert accels["win.page::commit"] == ["<Alt>1"] and accels["win.pull"] == ["<Primary><Shift>l"]
    # The Files page (M26, owner 2026-12-07): Alt+4, Init moves to Alt+5.
    assert accels["win.page::files"] == ["<Alt>4"] and accels["win.page::init"] == ["<Alt>5"]
    assert accels["win.shortcuts"] == ["<Primary>question"]
    every = [a for s in shortcuts.SHORTCUTS for a in s.accels]
    assert len(every) == len(set(every))
    assert not any("<Control>" in a or "<Ctrl>" in a for a in every)
    shown = {s.title for _group, items in shortcuts.groups() for s in items}
    assert {"Fetch", "Pull", "Push…", "Keyboard shortcuts"} <= shown


def test_push_after_commit_only_when_done():
    """After a commit the window goes on to the Push page when nothing is in progress
    and there is something to push; changes left uncommitted do not keep it on the
    Commit page (owner: they can be committed later)."""
    ahead = replace(state(), compare_ahead=2)
    assert summaries.push_after_commit(ahead)
    more_work = replace(ahead, status=replace(ahead.status, changes=(change("a.py", "M"),
                                                                     change("new.txt", "?", "untracked"))))
    assert summaries.push_after_commit(more_work)
    assert not summaries.push_after_commit(replace(state(), compare_ahead=0))  # nothing to push
    assert not summaries.push_after_commit(replace(ahead, operation=Operation.MERGE))
    assert not summaries.push_after_commit(state(remotes=()))  # no remote
    assert not summaries.push_after_commit(None)
    # A branch the remote does not have yet: the Push page creates it.
    new_branch = replace(state(upstream=None, compare_ref=None, remote_branches=("origin/main",)), compare_ahead=None)
    assert summaries.push_after_commit(new_branch)


def test_branches_message_next_steps():
    """Why the Branches page cannot compare, with the step that helps (F8): no
    commits → Go to Commit, nothing to compare → Fetch; detached HEAD and terminal
    operations have no button; a normal branch with sources has no message."""
    unborn = replace(state(), status=StatusResult(BranchHeader(None, "main"), ()))
    assert summaries.branches_message(unborn, True).action == "win.show-commit"
    detached = replace(state(), status=StatusResult(BranchHeader("abc", None), ()))
    assert summaries.branches_message(detached, True).button is None
    rebase = summaries.branches_message(state(operation=Operation.REBASE), True)
    assert rebase.title == "A rebase is in progress" and rebase.button is None
    assert summaries.branches_message(state(), False).action == "win.fetch"
    assert summaries.branches_message(state(), True) is None
    assert summaries.branches_message(None, True).title == "No repository open"


def test_group_commit_texts_per_project():
    """Group mode (M16): totals per project, never summed, with "–" for a project
    without changes; the line under the message names every project the commit goes
    to before it happens; the button counts files and projects. The totals are one
    item per project, so the page wraps between projects, never inside one (a
    single line of 20 projects made the window wider than the screen)."""
    by_project = {"app": [change("app/a.py", "M"), change("app/b.py", "M")],
                  "api": [change("api/c.py", "A")],
                  "site": []}
    assert summaries.group_totals(by_project) == ["app 2 modified", "api 1 added", "site –"]
    # One wrapping label: the only plain spaces are after each "·" between projects.
    line = summaries.group_totals_line(by_project)
    nb = summaries.NO_BREAK
    assert line == f"app{nb}2{nb}modified{nb}{nb}·   api{nb}1{nb}added{nb}{nb}·   site{nb}–"
    assert line.count(" ") == 2 * 3  # the three after each of the two "·"
    assert summaries.staged_projects(by_project) == ["app", "api"]
    assert summaries.group_commit_line(["app", "api"], "Group-Commit") == (
        "Commits in app and api, each ending with the same line Group-Commit: <id>")
    assert summaries.group_commit_line(["app"], "Group-Commit").startswith("Commits in app only")
    assert summaries.group_commit_line([], "Group-Commit") == ""
    assert summaries.group_commit_button(3, 2) == "Commit 3 files in 2 projects"
    assert summaries.join_names(["a", "b", "c"]) == "a, b and c"


def test_group_sync_counts_per_project():
    """The context band in group mode (M15) shows ↑↓ per project against the group's
    remote branch, never summed; a project off the group's branch, or without the
    remote, is a warning with its reason; a branch not on the remote yet says so."""
    from test_push_plan import state as project_state
    members = [
        ("app", replace(project_state(), compare_ahead=2)),
        ("api", project_state(remote_branches=("origin/main",), compare_ref=None)),
        ("web", project_state(head="main")),
        ("doc", project_state(remotes=())),
        ("new", None),
    ]
    items = summaries.group_sync(members, "feature", "origin")
    assert [(i.label, i.text, i.warning) for i in items] == [
        ("app", "↑2 ↓0", False),
        ("api", "not on origin yet", False),
        ("web", "on main", True),
        ("doc", "no origin", True),
        ("new", "not read yet", False),
    ]
    assert summaries.group_sync([("app", project_state())], "feature", None)[0].warning


def test_group_remote_takes_one_line_and_hides_credentials():
    """The remote box in group mode stays one line with any number of projects (owner,
    2026-12-03); every URL is in the popover list, redacted (CLAUDE.md §3); a project
    with a blocked protocol or credentials is named in the warning."""
    from gitcc.git.models import RemoteInfo
    projects = [(f"p{i}", RemoteInfo("origin", f"git@host:acme/p{i}.git", ())) for i in range(10)]
    projects[3] = ("p3", RemoteInfo("origin", "ssh://bob:secret@host/p3.git", ()))
    projects[7] = ("p7", None)
    summary = summaries.group_remote_summary(projects, "origin")
    assert summary.line == "10 projects · 1 without origin"
    assert len(summary.urls) == 10 and not any("secret" in u for u in summary.urls)
    assert summary.warning == "Credentials in the URL of p3"
    blocked = summaries.group_remote_summary([("a", RemoteInfo("origin", "http://host/a.git", ()))], "origin")
    assert blocked.warning == "Protocol not allowed in a" and blocked.advice


def test_stop_tracking_says_what_happens_to_others():
    """"Also stop tracking (files stay on disk)" was true only for you: once the
    commit is pulled elsewhere, Git deletes those files there, and "every folder
    named …" can cover many (security check 2026-12-08, medium: a message that can
    lead to a wrong action). The dialog's tick says both."""
    source = (Path(summaries.__file__).parent / "ignore_dialog.py").read_text(encoding="utf-8")
    assert "the files stay on your disk; when others pull this commit" in source
    assert "Git removes them from theirs" in source
    assert "(files stay on disk)" not in source
