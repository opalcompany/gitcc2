"""The default remote branch (milestone 30, owner 2026-12-13): git's upstream, made
visible and changeable ("Make default"); the Push page says when the branch is on
other remotes too; its push URLs on one line. No display needed."""

from __future__ import annotations

from dataclasses import replace

from conftest import SRC, method_body
from gitcc.git.models import RemoteInfo
from gitcc.git.push_plan import plan_push
from gitcc.widgets import upstream_text
from test_push_plan import state

NAS = RemoteInfo("nas", "/srv/nas/p.git", ())
ORIGIN = RemoteInfo("origin", "git@host:p.git", ())


def two_remotes(**kw):
    """feature on origin (the upstream) and on nas."""
    kw.setdefault("remote_branches", ("origin/main", "origin/feature", "nas/feature"))
    return replace(state(remotes=(ORIGIN, NAS), **kw), selected_remote="origin")


def _widget(name: str) -> str:
    return (SRC / "widgets" / name).read_text(encoding="utf-8")


def test_default_is_the_upstream_and_marked_on_its_remote():
    """The default is git's upstream, nothing of gitcc's own (it would differ from
    git in a terminal): its remote is marked, the same branch elsewhere is offered
    as "Make default", the default itself never is."""
    s = two_remotes()
    assert upstream_text.default_ref(s) == "origin/feature"
    marks = upstream_text.remote_marks(s)
    assert marks["origin"] == upstream_text.RemoteMark(default=True, make_default=None)
    assert marks["nas"] == upstream_text.RemoteMark(default=False, make_default="nas/feature")
    assert upstream_text.default_note(s) == "default: upstream of feature"


def test_no_offer_without_the_branch_or_when_detached():
    """"Make default" only for a remote branch that exists (setting a missing one as
    upstream would fail) and only with a current branch (detached: nothing to set it
    on, no default at all)."""
    without = two_remotes(remote_branches=("origin/feature",))
    assert upstream_text.remote_marks(without)["nas"].make_default is None
    assert not upstream_text.can_make_default(without, "nas/feature")
    detached = two_remotes(head=None)
    assert upstream_text.remote_marks(detached) == {}
    assert upstream_text.default_ref(detached) is None
    assert not upstream_text.can_make_default(detached, "nas/feature")
    assert not upstream_text.can_make_default(two_remotes(), "origin/feature")  # already the default
    assert upstream_text.can_make_default(two_remotes(), "nas/feature")


def test_badge_says_default_or_not_in_words():
    """The band's badge said "tracked" / "not tracked", which did not tell that the
    push goes somewhere else than git's default (owner's case: develop on two
    remotes, the push going to the one not meant). Now: "default" or "not the
    default", the tooltip naming the default."""
    s = two_remotes()
    label, tooltip, warning = upstream_text.badge(s, "origin/feature")
    assert label == "default" and not warning and "origin/feature" in tooltip
    label, tooltip, warning = upstream_text.badge(s, "nas/feature")
    assert label == "not the default" and warning and "The default of feature is origin/feature." in tooltip
    _, tooltip, _ = upstream_text.badge(two_remotes(upstream=None), "nas/feature")
    assert "no default remote branch" in tooltip


def test_make_default_says_what_changes():
    """The confirmation says in words that git in a terminal changes too and what the
    default was, so the user knows it is not a gitcc-only choice."""
    texts = upstream_text.make_default_texts(two_remotes(), "nas/feature")
    assert "From now on gitcc and git push feature to nas/feature by default" in texts.body
    assert "Today the default is origin/feature." in texts.body
    assert texts.heading == "Make nas/feature the default?"
    assert "nas/feature" in texts.toast
    none_before = upstream_text.make_default_texts(two_remotes(upstream=None), "nas/feature")
    assert "Today feature has no default." in none_before.body


def test_push_page_says_the_branch_is_also_on_other_remotes():
    """With the branch on several remotes the Push page names the others ("feature
    is also on nas"), so the target is a choice seen, not a default missed (a
    medium finding: a message that can lead to a wrong action)."""
    s = two_remotes()
    plan = plan_push(s)
    assert plan.remote == "origin"
    others = upstream_text.also_on(s, plan.local, plan.remote)
    assert others == ("nas",)
    assert upstream_text.also_on_text("feature", others) == "feature is also on nas"
    assert upstream_text.also_on(state(), "feature", "origin") == ()
    assert upstream_text.also_on_text("feature", ("nas", "backup")) == "feature is also on nas and backup"


def test_make_default_is_confirmed_then_sets_the_upstream():
    """Every "Make default" (band, chip, Push page) goes through one window method
    that confirms in words before `git branch --set-upstream-to`; the band's button
    no longer sets the upstream without asking, and group mode is left alone."""
    body = method_body("_make_default")
    assert "dialogs.confirm(" in body and "repo.set_upstream(ref)" in body
    assert body.index("dialogs.confirm(") < body.index("self._run(make())")
    assert "self._group is not None" in body
    window = (SRC / "window.py").read_text(encoding="utf-8")
    assert '"set-upstream-requested", lambda _b, ref: self._make_default(ref)' in window
    assert 'add("make-default", lambda _a, p: self._make_default(p.get_string())' in window
    for name in ("remote_chip.py", "remote_picker.py"):
        assert '"win.make-default"' in _widget(name), name


def test_push_urls_on_one_line_never_hidden():
    """The Push page's URL frame is one line ("Pushes to: ☁ origin · url ▾"), several
    URLs side by side in a WrapBox that wraps instead of hiding: every push URL stays
    visible (CLAUDE.md §3), none ellipsized, each from the plan (already redacted)."""
    page = _widget("push_page.py")
    fill = page.split("def _fill_urls")[1].split("\n    def ")[0]
    assert "for url in urls or" in fill and "ellipsize" not in fill
    assert "self._fill_urls(plan.remote, plan.urls)" in page
    assert "self._urls = WrapBox(" in page
    # Owner, 2026-12-15: the sentence and the URLs on one row, the URLs on the right;
    # stacked at the left in a narrow window, still all of them.
    assert page.index("self._title_row.append(self._title)") < page.index("self._title_row.append(urls)")
    assert "halign=Gtk.Align.END" in page.split("urls = Gtk.Box(")[1].split(")")[0]
    narrow = page.split("def set_narrow")[1].split("\n    def ")[0]
    assert "self._title_row.set_orientation(Gtk.Orientation.VERTICAL if narrow" in narrow
