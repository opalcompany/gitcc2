"""M28: the linked group's project rows in the sidebar are the project filter; the
context band's pills are gone (full spec §9 "M28", CLAUDE.md §4.15)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from conftest import method_body
from gitcc.widgets import summaries
from test_push_plan import state

WIDGETS = Path(summaries.__file__).parent


def _text(name: str) -> str:
    return (WIDGETS / name).read_text(encoding="utf-8")


def test_project_rows_carry_the_pills_counts_and_the_filter():
    """Each project's row says what the band's pill said (live ↑n ↓m against
    `<remote>/<group branch>`, the sync color, a warning when off the group's
    branch) and whether the filter shows it: without this the counts would vanish
    with the pills, or a hidden project would look selected."""
    app = replace(state(), compare_ahead=2, compare_behind=1)
    api = replace(state(), compare_ahead=3)
    off = state(head="main")
    members = [("app", "/w/app", app), ("api", "/w/api", api), ("off", "/w/off", off)]
    rows = summaries.project_rows(members, "feature", "origin", None)
    assert list(rows) == ["/w/app", "/w/api", "/w/off"]
    assert all(row.shown for row in rows.values())
    assert rows["/w/app"].sync.text == "↑2 ↓1" and rows["/w/app"].sync.sync == "both"
    assert rows["/w/api"].sync.sync == "ahead"
    assert rows["/w/off"].sync.warning and rows["/w/off"].sync.sync is None
    shown = summaries.project_rows(members, "feature", "origin", {"api"})
    assert [p for p, row in shown.items() if row.shown] == ["/w/api"]


def test_band_has_no_pills_and_the_rows_are_the_filter():
    """The pills left the band (owner, 2026-12-13: they took room on every page);
    the sidebar's rows emit the click with Ctrl, claimed so the list's own
    selection never decides what is shown, and the window applies the pills'
    rules. The band keeps "Showing n of m projects · Show all", seen also with the
    sidebar hidden."""
    bar = _text("group_bar.py")
    for gone in ("gitcc-pill", "next_shown", "_ctrl_held", "projects-changed", "self.shown"):
        assert gone not in bar, gone
    assert 'self.emit("show-all")' in bar and "def set_filter_text" in bar
    rows = _text("repo_list.py")
    assert '"project-clicked": (GObject.SignalFlags.RUN_FIRST, None, (str, bool))' in rows
    assert "gesture.set_state(Gtk.EventSequenceState.CLAIMED)" in rows
    assert "Gdk.ModifierType.CONTROL_MASK" in rows
    assert 'self.emit("projects-show-all")' in rows
    controller = _text("repo_groups_ui.py")
    assert "self._window.project_row_clicked(path, add)" in controller
    assert "project_rows=self._window.project_rows()" in controller
    clicked = method_body("project_row_clicked")
    assert "summaries.next_shown(self._projects_shown, label, labels, add)" in clicked


def test_the_filter_still_never_reaches_the_push_page():
    """Moving the filter to the sidebar keeps it a view only (owner's choice): it
    goes to the pages through the one method that tells the group Push page only
    that a filter is on (the commits shown are the commits sent, CLAUDE.md §3). The
    commit window (M38) opens in one project, the commit's: no filter of its own."""
    body = method_body("_set_projects_shown")
    assert "self._on_projects_shown(shown)" in body and "_group_push_page" not in body
    assert "self._groups_ui.reload()" in body
    assert "self._group.member(project)" in method_body("_on_commit_requested")


def test_the_rows_follow_every_refresh():
    """The counts on the rows are live (not the snapshot badges): the sidebar is
    drawn again when a group refresh changes them, and only then (a reload on
    every refresh would rebuild the list for nothing)."""
    body = method_body("_on_group_state_changed")
    assert "rows = self.project_rows()" in body
    assert "if rows != self._project_rows_seen:" in body and "self._groups_ui.reload()" in body
    assert "self._projects_shown = None" in method_body("_enter_group_mode")


def test_no_project_mode_left_for_a_linked_group():
    """A linked group always opens in group mode (owner, 2026-12-13): the header's
    Group | Project switch and the double click on the title are gone, so no
    leftover path can put a linked group's project in a hidden single mode; the
    only way out is "Open alone", which group mode checks by path."""
    from conftest import window_source
    window = window_source()
    for gone in ("_project_mode", "_mode_switch", "_group_toggle", "_project_toggle", "_syncing_switch",
                 "toggle_group_mode", "set_group_mode", "_on_mode_toggled", "_update_mode_switch"):
        assert gone not in window, gone
    rows = _text("repo_list.py")
    assert "n == 2" not in rows and "Double click" not in rows
    assert "wanted = group is not None and str(self.repo.root) != self._open_alone" in method_body("_sync_group_mode")


def test_open_alone_keeps_the_project_in_its_group():
    """"Open alone" (owner, 2026-12-13) opens the project as a single repository and
    changes nothing stored: the group stays linked with the project in it (no
    settings.json write, no unlink); a click on the group's title brings group mode
    back, and opening any other repository ends it, so it never lingers on a later
    open of the same project."""
    rows = _text("repo_list.py")
    menu = rows[rows.index("def repo_menu("):rows.index("def _group_menu(")]
    assert "if group is not None and group.linked and not missing:" in menu  # linked projects only
    assert '"win.repo-open-alone"' in menu
    body = method_body("open_alone")
    assert "self._open_alone = path" in body and "self.open_repository(path)" in body
    for stored in ("self._groups.link", "self._groups.unlink", "self._groups.move", "self.settings"):
        assert stored not in body, stored
    back = method_body("open_group_mode")
    assert "self._open_alone = None" in back and "self._sync_group_mode()" in back
    assert "self._open_alone = None" in method_body("_open_repository")
    assert '"repo-open-alone"' in _text("repo_groups_ui.py")
