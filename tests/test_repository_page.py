"""The Repository page (M35 S2, full spec §9 "Repository page", owner 2026-12-19):
what each cell says (pure, repository_text), and how the page is wired (placed after
Branches, read-only but Fetch, every step on the page that already does it)."""

from __future__ import annotations

import re
from pathlib import Path

from gitcc import config
from gitcc.git import overview
from gitcc.git.overview import BranchRow, Distance, Overview, Tip, Where
from gitcc.widgets import repository_text as words
from gitcc.widgets.branch_css import branch_css

DAY = overview.SECONDS_PER_DAY
NOW = 1_800_000_000
SRC = Path(__file__).resolve().parent.parent / "src" / "gitcc"
MAIN = "refs/remotes/origin/main"


def tip(ref: str, date: int = NOW, upstream: str = "") -> Tip:
    return Tip(ref, upstream, "a" * 40, date, "Anna", f"work on {ref}")


def local(name: str, upstream: str = "", date: int = NOW) -> Tip:
    return tip(f"refs/heads/{name}", date, upstream)


def remote(name: str, date: int = NOW) -> Tip:
    return tip(f"refs/remotes/origin/{name}", date)


DEVELOP = "refs/remotes/origin/develop"


def test_vs_columns_say_which_way_the_commits_count():
    """A "vs main" / "vs develop" cell (owner, 2026-12-19: one per protected branch):
    ↑ commits not in that branch, ↓ commits it has that this one has not, the words
    naming both sides; colored as the Delete branch… rows (orange with commits only
    here, light blue when fully merged but behind, green when the same commit); the
    branch itself says so (no "↑0 ↓0" that reads like a branch in step); a missing
    count is a dash explained, never a number made up."""
    row = BranchRow(local("feature", "refs/remotes/origin/feature"), remote("feature"),
                    vs=(Distance(4, 7), Distance(0, 3)))
    cell = words.measure_cell(row, 0, MAIN)
    assert cell.text == "↑4 ↓7" and cell.tone == "distance-ahead"
    assert "4 commits not in origin/main" in cell.tooltip and "origin/main has 7 commits" in cell.tooltip
    merged = words.measure_cell(row, 1, DEVELOP)
    assert merged.tone == "distance-behind" and "fully merged into origin/develop" in merged.tooltip
    main = BranchRow(local("main", MAIN), remote("main"), vs=(None, Distance(0, 2)))
    assert words.measure_cell(main, 0, MAIN).text == "itself"
    assert words.measure_cell(BranchRow(local("x"), None), 0, MAIN).text == words.NONE
    same = BranchRow(local("copy"), None, vs=(Distance(0, 0),))
    assert words.measure_cell(same, 0, MAIN).text == "same"
    assert words.measure_cell(same, 0, MAIN).tone == "distance-merged"
    # Both sides are columns since 2026-12-22: the title tells them apart.
    assert words.measure_title(MAIN) == "vs origin/main" and words.measure_title("refs/heads/main") == "vs main"


def test_measures_are_the_default_then_every_protected_branch_on_both_sides():
    """The columns (owner, 2026-12-19; 2026-12-22: the remote branches too): the
    default branch first, then the default's and each protected branch's every side
    that exists, on the remote first then local, never the same branch twice; a
    name that exists nowhere gives no column."""
    tips = [remote("main"), local("main"), remote("develop"), local("feature"), remote("trunk"), local("trunk")]
    protected = ("main", "master", "develop")
    assert overview.measures(tips, "origin", MAIN, protected) == (MAIN, "refs/heads/main", DEVELOP)
    trunk = "refs/remotes/origin/trunk"  # a default that is not protected brings its local side too
    assert overview.measures(tips, "origin", trunk, protected) == (
        trunk, "refs/heads/trunk", MAIN, "refs/heads/main", DEVELOP)
    assert overview.measures([local("main"), local("develop")], None, "refs/heads/main", protected) == (
        "refs/heads/main", "refs/heads/develop")
    assert overview.measures([local("feature")], "origin", None, protected) == ()
    assert BranchRow(local("x"), None, vs=(Distance(1, 0),)).vs_default == Distance(1, 0)


def test_counts_are_pills_in_two_colored_parts():
    """Owner, 2026-12-22: the ↑↓ pills "more expressive": ↑ in the ahead color and
    ↓ in the behind one, each colored only when it counts (a zero is plain, never a
    colored 0), "= same" / "= in step" green; the numbers always written, the
    tooltip in words (never color alone). "vs" cells use [colors.distance],
    Upstream [colors.sync]."""
    row = BranchRow(local("feature"), None, vs=(Distance(4, 0),), vs_upstream=None)
    assert words.measure_cell(row, 0, MAIN).segments == (("↑4", "distance-ahead"), ("↓0", None))
    both = BranchRow(local("f", "refs/remotes/origin/f"), remote("f"), vs=(Distance(0, 2),),
                     vs_upstream=Distance(1, 3))
    assert words.measure_cell(both, 0, MAIN).segments == (("↑0", None), ("↓2", "distance-behind"))
    assert words.upstream_cell(both).segments == (("↑1", "sync-ahead"), ("↓3", "sync-behind"))
    same = BranchRow(local("copy"), None, vs=(Distance(0, 0),))
    assert words.measure_cell(same, 0, MAIN).segments == (("= same", "distance-merged"),)
    step = BranchRow(local("d", "refs/remotes/origin/d"), remote("d"), vs_upstream=Distance(0, 0))
    assert words.upstream_cell(step).segments == (("= in step", "distance-merged"),)
    assert words.measure_cell(BranchRow(local("x"), None), 0, MAIN).segments == ()  # "–" stays plain


def test_two_colored_parts_keep_the_text_readable():
    """The parts are stronger than a row's tint, so the theme's text must still keep
    4.5:1 on each default color, light and dark; every part has its CSS rule, the
    zero part only dimmed."""
    from gitcc.widgets.branch_css import (MIN_CONTRAST, SEGMENT_ALPHA, SEGMENT_TONES, segment_css_class,
                                          theme_text_contrast)

    cfg = config.current()
    for dark in (False, True):
        css = branch_css(cfg, dark=dark)
        for palette, tones in SEGMENT_TONES.items():
            for tone in tones:
                color = cfg.color(f"{palette}.{tone}", dark)
                assert theme_text_contrast(color, SEGMENT_ALPHA[dark], dark) >= MIN_CONTRAST, (palette, tone, dark)
                assert f".gitcc-segment.{segment_css_class(palette, tone)} {{" in css
        assert ".gitcc-segment.gitcc-segment-zero { opacity: 0.55; }" in css
    page = (SRC / "widgets" / "repository_page.py").read_text(encoding="utf-8")
    assert "part.add_css_class(_segment_class(tone) if tone else SEGMENT_ZERO)" in page


def test_delete_a_branch_button_lists_what_can_go():
    """The Repository page's "Delete a branch… ▾" (owner, 2026-12-22: moved from
    the Branches page): every local branch of every row, filtered or not, never the
    current one (the group's in group mode), never a protected one, never a
    remote-only row; win.delete-branch still asks with its own rules."""
    rows = (BranchRow(local("feature"), remote("feature")), BranchRow(local("develop"), None, current=True),
            BranchRow(local("main"), remote("main")), BranchRow(None, remote("release")),
            BranchRow(local("alpha"), None))
    assert words.deletable_names(rows, ("main", "develop")) == ("alpha", "feature")
    group = _group()
    assert words.deletable_names(group, ("main",), group=True) == ("spike",)


def test_upstream_cell_tells_every_case_apart():
    """The Upstream cell never leaves a case to guess: a remote-only row, a branch
    with no upstream, an upstream gone from the remote, in step, and ↑↓ with the
    words to push / to pull naming the upstream (also one on another remote)."""
    assert words.upstream_cell(BranchRow(None, remote("x"))).text == words.NONE
    assert words.upstream_cell(BranchRow(local("spike"), None)).text == "no upstream"
    gone = BranchRow(local("old", "refs/remotes/origin/old"), None)
    assert words.upstream_cell(gone).text == "gone" and "origin/old" in words.upstream_cell(gone).tooltip
    step = BranchRow(local("dev", "refs/remotes/origin/dev"), remote("dev"), vs_upstream=Distance(0, 0))
    assert words.upstream_cell(step).text == "in step"
    other = BranchRow(local("dev", "refs/remotes/nas/dev"), remote("dev"), vs_upstream=Distance(1, 0))
    cell = words.upstream_cell(other)
    assert cell.text == "↑1 ↓0" and cell.tone == "ahead"
    assert cell.tooltip == "1 commit to push, compared with nas/dev"


def test_distance_pills_get_the_delete_branch_colors():
    """The "vs" cells use the Delete branch… rows' colors ([colors.distance]): the
    CSS rules must also reach a pill, not only a row."""
    css = branch_css(config.current(), dark=False)
    assert all(f".gitcc-pill.gitcc-distance-{tone}" in css for tone in ("merged", "behind", "ahead"))


def test_open_last_commit_takes_the_rows_branch():
    """Open last commit… (M38, was Explore…) opens the newest commit of the row's
    local branch, also the current one, else of its remote side; Delete is never
    offered on the current branch nor on a remote-only row."""
    plain = BranchRow(local("feature"), remote("feature"))
    assert words.tip_source(plain) == "feature" and words.deletable(plain) == "feature"
    current = BranchRow(local("develop"), remote("develop"), current=True)
    assert words.tip_source(current) == "develop" and words.deletable(current) is None
    only_remote = BranchRow(None, remote("release"))
    assert words.tip_source(only_remote) == "origin/release" and words.deletable(only_remote) is None


def test_idle_rows_say_how_long():
    """"idle" comes with its words (days and the limit), only past
    repositories.idle_days, measured on the newer side of the row."""
    old = BranchRow(local("old", date=NOW - 120 * DAY), remote("old", date=NOW - 100 * DAY))
    assert words.idle_text(old, NOW, 90) == "Idle: no commit for 100 days (more than 90)"
    assert words.idle_text(old, NOW, 120) is None


def test_header_and_filters_name_the_remote():
    """The header sentence names the remote listed and every branch measured against
    (as chips); without a remote it says so; the "where" choices name the remote."""
    ov = Overview((), "origin", MAIN, ("main", "develop"), (MAIN, DEVELOP))
    assert words.header(ov) == (("words", "Every branch here and on"), ("remote", "origin"),
                                ("words", "measured against"), ("remote-branch", "origin/main"),
                                ("remote-branch", "origin/develop"))
    alone = Overview((), None, "refs/heads/main", ("main",), ("refs/heads/main",))
    assert words.header(alone)[0] == ("words", "Every local branch (no remote)")
    assert words.header(alone)[-1] == ("local-branch", "main")
    assert dict(words.where_choices("nas"))[Where.REMOTE_ONLY] == "Only on nas"
    assert words.showing_text(5, 14) == "Showing 5 of 14" and words.showing_text(3, 3) == ""


def test_row_label_reads_the_whole_row():
    """Screen readers get the row in words: name, where it is, last commit, and the
    tooltips of the counts."""
    row = BranchRow(local("feature", "refs/remotes/origin/feature"), remote("feature"),
                    vs=(Distance(2, 0),), vs_upstream=Distance(0, 0))
    label = words.row_label(row, (MAIN,), NOW, 90)
    assert label.startswith("feature. Also on the remote as origin/feature (its upstream)")
    assert "In step with origin/feature" in label and "2 commits not in origin/main" in label


def test_page_is_after_branches_and_wired():
    """Workspace · Push · Branches · Pipelines · Repository · Init (owner, 2026-12-19;
    Pipelines after Branches, M37, 2026-12-21); the page
    is hidden without a repository like the others, follows every refresh; a click
    on a row does nothing (owner, 2026-12-19), Open last commit… opens the commit
    window without leaving the page, compared with the default branch (M38); the
    table is a Gtk.ColumnView, so the titles line up with their cells (owner,
    2026-12-19)."""
    window = (SRC / "window.py").read_text(encoding="utf-8")
    order = re.findall(r'add_titled_with_icon\(\s*self\._\w+, "(\w+)"', window)
    assert order == ["workspace", "push", "branches", "pipelines", "repository", "init"]
    assert "self._repository_page.update(state)" in window
    lifecycle = (SRC / "win" / "lifecycle.py").read_text(encoding="utf-8")
    assert "self._page_branches, self._page_pipelines,\n                     self._page_repository" in lifecycle
    assert lifecycle.count("self._repository_page.set_repo(") == 2
    branches = (SRC / "win" / "branches.py").read_text(encoding="utf-8")
    tip = branches.split("async def _open_tip")[1].split("\n    def ")[0]
    assert "CommitWindow(self, repo, commit, compare or None)" in tip and "set_visible_child_name" not in tip
    page = (SRC / "widgets" / "repository_page.py").read_text(encoding="utf-8")
    assert 'self.emit("commit-requested", name, self._compare_name())' in page
    assert "short(self._measures[0]) if self._measures else" in page
    assert "Gtk.ColumnView(" in page and "row-activated" not in page and "single_click_activate" not in page
    assert "branch-requested" not in window + page


def test_modules_scroll_sideways_alone():
    """With many modules the names stay readable (owner, 2026-12-19: "limit the
    scrollbar to the modules"): the modules are a second table on the same rows,
    sharing the vertical scroll (rows level), the branches' table never scrolling
    sideways; every cell as tall as the row so the two tables stay level."""
    page = (SRC / "widgets" / "repository_page.py").read_text(encoding="utf-8")
    assert "vadjustment=self._left.get_vadjustment()" in page
    assert "hscrollbar_policy=Gtk.PolicyType.NEVER" in page
    assert "self._modules_table.append_column(column)" in page and "self._table.insert_column(self._table" not in page
    assert "height_request=_row_height()" in page
    # Always shown (owner, 2026-12-19: the "Modules" box went); with few modules
    # the columns share the width, the table reaching the page's right edge.
    assert 'label="Modules"' not in page
    assert "_pill(words.module_cell(item.row, m, item.found))" in page
    assert "column = _column(name, fill, expand=True)" in page  # modules and projects alike


def test_page_only_reads():
    """Read-only (owner, 2026-12-19): the page calls no Repo method but the two
    readings (branch_overview, branch_modules); its only commands are the window's
    Fetch / Fetch all and the existing Delete branch… (with its own rules and
    dialog)."""
    page = (SRC / "widgets" / "repository_page.py").read_text(encoding="utf-8")
    assert set(re.findall(r"\brepo\.(\w+)\(", page)) == {"branch_overview", "branch_modules"}
    assert set(re.findall(r'"(win\.[\w-]+)', page)) == {"win.fetch", "win.fetch-all", "win.delete-branch",
                                                         "win.refresh", "win.show-commit"}


def _group() -> tuple[overview.GroupBranchRow, ...]:
    """api: develop (local and on origin), release only on origin; web: develop
    only on origin (newer), spike local; docs: nothing but main."""
    api = Overview((BranchRow(local("develop", "refs/remotes/origin/develop", NOW - DAY), remote("develop", NOW - DAY)),
                    BranchRow(None, remote("release", NOW - 200 * DAY))), "origin", None, ())
    web = Overview((BranchRow(None, remote("develop", NOW)), BranchRow(local("spike", date=NOW - 2 * DAY), None)),
                   "origin", None, ())
    docs = Overview((BranchRow(local("main", date=NOW - 3 * DAY), None),), "origin", None, ())
    return overview.group_rows([("api", api), ("web", web), ("docs", docs)], "develop")


def test_group_rows_join_the_projects_by_branch_name():
    """Group mode (owner, 2026-12-19: the projects in the modules' place): one row
    per branch name; a local develop and another project's origin/develop are the
    same branch; the newest commit of any project, with its project; the group's
    branch marked."""
    rows = {r.name: r for r in _group()}
    assert set(rows) == {"develop", "release", "spike", "main"}
    develop = rows["develop"]
    assert [label for label, _r in develop.projects] == ["api", "web"] and develop.current
    assert develop.newest[0] == "web" and develop.has_local and not rows["release"].has_local
    assert rows["release"].row_of("web") is None


def test_group_filters_and_totals():
    """The name filter, the sort, and the sidebar's project filter (a branch none
    of the shown projects has is left out); the totals count the branches in every
    project and the idle ones."""
    rows = _group()
    assert [r.name for r in overview.group_shown_rows(rows)] == ["develop", "spike", "main", "release"]
    assert [r.name for r in overview.group_shown_rows(rows, "DEV")] == ["develop"]
    assert [r.name for r in overview.group_shown_rows(rows, projects={"docs"})] == ["main"]
    by_name = overview.group_shown_rows(rows, sort=overview.Sort.NAME)
    assert [r.name for r in by_name] == ["develop", "main", "release", "spike"]
    assert overview.group_totals_line(rows, 3, NOW, 90) == "4 branches in 3 projects: 4 in some · 1 idle > 90 days"


def test_group_cells_name_the_projects():
    """"in n of m" names the missing projects; a project's cell says ✓ with where
    the branch is in it (local and on the remote, only on the remote), – when the
    project lacks it; Delete only for a branch local somewhere, never the group's
    branch; the header names the group's branch as the current one."""
    rows = {r.name: r for r in _group()}
    labels = ("api", "web", "docs")
    presence = words.presence_cell(rows["develop"], labels)
    assert presence.text == "2 of 3" and presence.tooltip.endswith("not in docs")
    assert words.presence_cell(rows["develop"], ("api", "web")).text == "all 2"
    assert words.project_cell(rows["develop"], "api").tooltip.startswith(
        "api: develop local and on origin/develop")
    assert "only on origin/develop" in words.project_cell(rows["develop"], "web").tooltip
    assert words.project_cell(rows["develop"], "docs").text == words.NONE
    assert words.group_deletable(rows["develop"]) is None and words.group_deletable(rows["spike"]) == "spike"
    assert words.group_deletable(rows["release"]) is None
    assert words.group_header(3, "develop")[-1] == ("current-branch", "develop")


def test_group_mode_is_wired():
    """The window gives the page the group (and takes it back), its project filter
    and its refreshes; the page reads every project, never acts on one."""
    mode = (SRC / "win" / "group_mode.py").read_text(encoding="utf-8")
    assert "self._repository_page.set_group_repo(facade)" in mode
    assert "self._repository_page.set_group_repo(None)" in mode
    assert "self._repository_page.set_projects_shown(shown)" in mode
    page = (SRC / "widgets" / "repository_page.py").read_text(encoding="utf-8")
    assert "await member.repo.branch_overview()" in page


def test_switching_repository_keeps_the_page():
    """Opening another repository from the sidebar keeps the page the user is on
    (owner, 2026-12-19); from Init (nothing open, or one just created) the
    Workspace."""
    from gitcc.widgets import summaries
    for page in ("workspace", "push", "branches", "pipelines", "repository"):
        assert summaries.page_after_open(page) == page
    assert summaries.page_after_open("init") == "workspace" and summaries.page_after_open(None) == "workspace"
    lifecycle = (SRC / "win" / "lifecycle.py").read_text(encoding="utf-8")
    assert 'set_visible_child_name("workspace")\n' not in lifecycle.split("async def _open_repository")[1].split(
        "\n    async def ")[0]
