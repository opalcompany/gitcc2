"""The context band in one row (milestone 29): the remote's warning line, the
remote branch dropdown next to the remote chip, and source scans of the band's
widgets. No display needed."""

from __future__ import annotations

from dataclasses import replace

from conftest import SRC, method_body
from gitcc.git.models import RemoteInfo
from gitcc.widgets.band_text import remote_branch_choices, remote_warning, shown_remote
from test_push_plan import state

NAS = RemoteInfo("nas", "/srv/nas/p.git", ())


def _widget(name: str) -> str:
    return (SRC / "widgets" / name).read_text(encoding="utf-8")


def two_remotes(**kw):
    base = state(remote_branches=("origin/main", "origin/feature", "nas/feature", "nas/old"),
                 remotes=(RemoteInfo("origin", "git@host:p.git", ()), NAS), **kw)
    return replace(base, selected_remote="origin")


def test_warning_for_a_blocked_protocol_names_the_remote():
    """The remote box's warning moves to a line under the band (CLAUDE.md §3: seen,
    never only in a popover); with the chip and box gone it must name the remote
    itself, and say what to do in the tooltip."""
    warning = remote_warning(RemoteInfo("origin", "http://host/p.git", ()))
    assert warning.line == "origin: protocol not allowed: http://"
    assert warning.advice


def test_warning_for_credentials_also_in_a_push_url():
    """Credentials in a push URL only (the fetch URL clean) are still warned about,
    and the line never shows the credentials themselves."""
    warning = remote_warning(RemoteInfo("nas", "git@host:p.git", ("ssh://me:s3cr3tX@host/p.git",)))
    assert warning.line == "nas: this URL contains credentials"
    assert "s3cr3tX" not in warning.line and "s3cr3tX" not in warning.advice


def test_warning_for_a_misleading_scp_url():
    """`a:b@c:path` connects to `a` (milestone 24 audit, C1): said in plain words,
    without repeating the URL."""
    warning = remote_warning(RemoteInfo("origin", "a:b@c:path", ()))
    assert warning.line == "origin: misleading URL, Git would connect to another computer"


def test_no_warning_for_clean_urls_or_no_remote():
    """No line under the band when nothing is wrong (a warning seen every day would
    stop being read)."""
    assert remote_warning(RemoteInfo("origin", "git@host:p.git", ())) is None
    assert remote_warning(None) is None


def test_branch_dropdown_lists_only_the_selected_remote():
    """[☁ origin ▾] [feature ▾]: the dropdown beside the chip holds that remote's
    branches by short name; choosing one gives the window the full name, so the
    remote is never guessed from a short name."""
    choices = remote_branch_choices(two_remotes())
    assert choices.labels == ("main", "feature")
    assert choices.names == ("origin/main", "origin/feature")
    assert choices.names[choices.selected] == "origin/feature"
    assert not choices.placeholders


def test_branch_not_on_the_remote_yet_is_said_not_preselected():
    """The selected remote without the current branch: a first row says so ("a push
    creates it"), selected, rather than preselecting a branch nobody chose (a push
    there could go to the wrong branch)."""
    choices = remote_branch_choices(replace(two_remotes(compare_ref=None), selected_remote="nas"))
    assert choices.labels == ("feature not there yet", "feature", "old")
    assert choices.selected == 0 and choices.names[0] is None
    assert choices.placeholders == {"feature not there yet"}
    detached = replace(two_remotes(head=None, compare_ref=None), selected_remote="nas")
    assert remote_branch_choices(detached).labels[0] == "(none selected)"


def test_branch_dropdown_without_remote_or_branches():
    """No remote selected, or a remote with no branches yet (just added, never
    fetched): one placeholder row, never an empty dropdown."""
    assert remote_branch_choices(state(remotes=(), remote_branches=(), compare_ref=None)).labels == ("(no remote)",)
    empty = replace(state(head=None, remote_branches=(), compare_ref=None), selected_remote="origin")
    assert remote_branch_choices(empty).labels == ("(no remote branches)",)


def test_chip_shows_the_selected_remote_else_the_first():
    """The chip names the remote every page uses (the one selection); before one is
    selected, the first remote, as the remote box did; nothing without remotes."""
    assert shown_remote(replace(two_remotes(), selected_remote="nas")).name == "nas"
    assert shown_remote(replace(two_remotes(), selected_remote=None)).name == "origin"
    assert shown_remote(state(remotes=())) is None and shown_remote(None) is None


def test_band_is_one_row_identity_first_warning_seen():
    """M29 (owner, 2026-12-13): identity left, branches center, in one row; the
    remote's warning on a line of the band itself, never only in the chip's popover
    (CLAUDE.md §3), in group mode too; two rows in a narrow window."""
    band = _widget("context_band.py")
    assert band.index("self._identity.append(self.identity_box)") < band.index("self._row.append(self._identity)")
    assert band.index("self._row.append(self._identity)") < band.index("self._row.append(self.branch_bar)")
    assert "inner.append(self._warning)" in band
    assert "remote_warning(shown_remote(state))" in band and "remote.warning" in band
    assert "self._row.set_orientation(Gtk.Orientation.VERTICAL if on" in band
    # The identity box holds the identity only: no URL or remote left there.
    identity = _widget("identity_box.py")
    for gone in ("fetch_url", "push_urls", "remote_picker", "win.remove-remote"):
        assert gone not in identity, gone


def test_remote_chip_shows_and_copies_only_redacted_urls():
    """Credentials in URLs are never shown or copied (CLAUDE.md §3): every URL the
    chip's popover shows passes through redact(), and Copy copies the text shown."""
    chip = _widget("remote_chip.py")
    assert "redact(other.fetch_url)" in chip and "redact(remote.fetch_url)" in chip
    assert "[redact(u) for u in remote.push_urls]" in chip
    assert "get_clipboard().set(url)" in chip and "remote.fetch_url)" not in chip.split("def _url_row")[1]
    # Every push URL is listed, each with its own row.
    assert "for url in pushes:" in chip


def test_band_takes_the_visible_pages_background():
    """The band has no shade of its own (owner, 2026-12-15: one background less, less
    confusion): it takes the tint of the page shown (Workspace current branch, Push
    remote, none on Branches and Init), set on every page change and once at start,
    before any change was signalled."""
    style = (SRC / "widgets" / "branch_style.py").read_text(encoding="utf-8")
    bars_css = style.split("BARS_CSS = ")[1].split('"""\n')[1]
    assert "box-shadow" in bars_css and "background" not in bars_css
    follow = style.split("def follow_page_tint")[1].split("\ndef ")[0]
    assert "for other in PAGE_KINDS:" in follow and "widget.remove_css_class(PAGE)" in follow
    body = method_body("_tint_band")
    assert '{"workspace": BranchKind.CURRENT, "push": BranchKind.REMOTE}' in body
    assert "branch_style.follow_page_tint(self._context_band, kind)" in body
    assert "self._tint_band()" in method_body("_on_page_changed")
    # The first call needs both the stack and the band: the pages are built first
    # (_build_pages), the band later in _build_ui; a call inside _build_pages ran
    # before the band existed (AttributeError at start, 2026-12-15).
    build = method_body("_build_ui")
    for part in ("self._build_pages()", "self._context_band = ContextBand()", "self._tint_band()"):
        assert part in build, part
    built, band = build.index("self._build_pages()"), build.index("self._context_band = ContextBand()")
    assert built < band < build.index("self._tint_band()")
    assert "_tint_band" not in method_body("_build_pages")


def test_sync_pill_colors_and_words():
    """The band's ↑n ↓m is a pill colored as the groups' (owner, 2026-12-15): red
    with commits to push, light blue to pull, split with both, neutral in step; the
    numbers stay and the tooltip says it in words (never color alone). No pill
    without a remote branch to compare with."""
    from gitcc.widgets.band_text import sync_pill
    assert sync_pill(2, 0, "origin/dev").sync == "ahead"
    assert sync_pill(0, 3, "origin/dev").sync == "behind"
    both = sync_pill(2, 1, "origin/dev")
    assert (both.text, both.sync) == ("↑2 ↓1", "both")
    assert both.tooltip == "2 commits to push, 1 commit to pull, compared with origin/dev"
    level = sync_pill(0, 0, "origin/dev")
    assert level.sync is None and level.tooltip == "In step with origin/dev"
    assert sync_pill(None, None, None) is None and sync_pill(1, 0, None) is None


def test_band_reads_as_a_sentence():
    """Owner, 2026-12-15: words between the band's parts ("Committing as [identity]
    on [develop ▾] [+ New branch] [↑2 ↓1] compared with [☁ origin ▾] [develop ▾]"),
    "New branch" as a chip in the local branch color with its words instead of a
    lone "+", and the counts in the groups' sync pill, one color rule for both."""
    bar = _widget("branch_bar.py")
    assert bar.index('_word("on")') < bar.index("self._row1.append(self._local)")
    assert 'chip.append(Gtk.Label(label=label))' in bar and 'css_classes=["branch-chip", kind.css_class]' in bar
    # At the right (owner, 2026-12-15): New branch (local blue), ↑↓, Fetch (remote
    # purple), freshness, in this order; at the left when the window is narrow.
    right = [bar.index(part) for part in (
        '_chip_button("list-add-symbolic", "New branch", BranchKind.LOCAL,',
        "self._row3.append(self._ab_pill)",
        '_chip_button("gitcc-fetch-symbolic", "Fetch", BranchKind.REMOTE, "win.fetch"',
        "self._row3.append(self._fetch_button)")]
    assert right == sorted(right)
    assert '"win.new-branch", "New branch… (from a local branch)"' in bar
    assert "self._row3.set_halign(Gtk.Align.START if narrow else Gtk.Align.END)" in bar
    assert 'self._arrow = _word("compared with remote")' in bar and 'label="→"' not in bar
    # "[☁ origin ▾] / [develop ▾]" reads as origin/develop; the remote chip a
    # button with its arrow like the branch dropdowns (owner, 2026-12-15).
    assert bar.index("self._row2.append(self.remote_chip)") < bar.index("self._row2.append(self._slash)") \
        < bar.index("self._row2.append(self._remote)")
    assert "always_show_arrow=True" in _widget("remote_chip.py")
    assert "sync_css_class(self._ab_sync)" in bar
    assert 'Gtk.Label(label="Committing as"' in _widget("context_band.py")
    summaries = _widget("summaries.py")
    assert "return sync_kind(self.ahead, self.behind)" in summaries  # the group rows: same rule


def test_workspace_has_no_header_and_loses_nothing():
    """The Workspace page's "Committing to [branch] 6 changed · 2 staged" header went
    (owner, 2026-12-15: the band's sentence says it). What it said lives on: the
    tree's title counts every change (never filtered) with the totals by status in
    its tooltip, and a detached HEAD's commit warning is in the banner, so a commit
    that will be on no branch is still said before it is made."""
    page = _widget("workspace_page.py")
    # The header's code, not the comment that says why it went.
    for gone in ('"Committing to"', "STATEMENT", "self._header_box", "WarningLine("):
        assert gone not in page, gone
    body = page.split("def _update_heading")[1].split("\n    def ")[0]
    assert 'f"Changes · {n}"' in body and "summaries.status_totals(changes)" in body
    window = (SRC / "window.py").read_text(encoding="utf-8")
    assert "a commit will not be on " in window and "any branch. Switch to a branch to commit" in window
    group_mode = (SRC / "win" / "group_mode.py").read_text(encoding="utf-8")
    assert ("for page in (self._push_page, self._branches_page, self._repository_page, self._pipelines_page):"
            in group_mode)


def test_group_band_names_the_projects_in_its_warning():
    """Group mode: the chip holds every project's URL and the warning line names the
    projects (summaries.group_remote_summary), so a blocked URL in one project of
    twenty is seen without opening anything."""
    body = method_body("_update_context_band")
    assert "summaries.group_remote_summary(projects, remote)" in body
    assert "self._context_band.update_group(" in body and "self._context_band.update(state)" in body
