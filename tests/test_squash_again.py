"""Squash again from a branch that keeps its own commits (M34, owner 2026-12-16):
develop_local has 1–4, packed into develop as A; develop is merged back into
develop_local (M); then 5–8. The next pack must stand for 5–8 only, while 1–4
stay on develop_local."""

from __future__ import annotations

import asyncio
from pathlib import Path

from conftest import SRC, commit_file, git, method_body
from gitcc.git.models import BranchComparison, CompareCommit
from gitcc.git.repo import Repo
from gitcc.git.runner import GitRunner
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.merge_choice import (
    Choice,
    MergeInput,
    Then,
    group_view,
    options,
    pack_message,
    packed,
    practice,
    table_rows,
)


def run(coro):
    return asyncio.run(coro)


def rev(repo: Path, name: str) -> str:
    return git(repo, "rev-parse", name).strip()


def squashed_once(alice: Path) -> dict[str, str]:
    """The owner's flow, by hand: 1–4 on develop_local, packed into develop (A),
    someone else's commit on develop (X), develop merged back (M), then 5–8.
    Returns the ids by name; develop_local is checked out."""
    ids = {}
    git(alice, "branch", "develop", "main")
    git(alice, "switch", "-q", "-c", "develop_local", "main")
    for n in range(1, 5):
        commit_file(alice, f"c{n}.txt", f"{n}\n", f"Work {n}")
        ids[str(n)] = rev(alice, "HEAD")
    git(alice, "switch", "-q", "develop")
    git(alice, "merge", "-q", "--squash", "develop_local")
    git(alice, "commit", "-q", "-m", "A")
    commit_file(alice, "other.txt", "x\n", "Someone else's work")
    git(alice, "switch", "-q", "develop_local")
    git(alice, "merge", "-q", "--no-edit", "develop")
    ids["M"] = rev(alice, "HEAD")
    for n in range(5, 9):
        commit_file(alice, f"c{n}.txt", f"{n}\n", f"Work {n}")
        ids[str(n)] = rev(alice, "HEAD")
    return ids


def test_git_squashes_only_the_new_work_after_a_merge_back(setup):
    """The premise of M34, checked with git itself: after develop was merged back
    into develop_local, `merge --squash develop_local` on develop stages only what
    5–8 changed (1–4 came with A, the other commit is develop's own)."""
    alice = setup.alice
    squashed_once(alice)
    git(alice, "switch", "-q", "develop")
    git(alice, "merge", "-q", "--squash", "develop_local")
    staged = sorted(git(alice, "diff", "--cached", "--name-only").split())
    assert staged == ["c5.txt", "c6.txt", "c7.txt", "c8.txt"]


def test_comparison_knows_the_merge_back_and_the_earlier_commits(setup):
    """Repo.compare marks the merge that brought develop into develop_local and the
    commits from before it (1–4): a pack does not count them, though they are
    still only on develop_local (the lists keep showing them)."""
    alice = setup.alice
    ids = squashed_once(alice)

    async def main():
        repo = await Repo.open(GitRunner(), alice)
        await repo.refresh()
        return await repo.compare("develop_local", target="develop")

    c = run(main())
    assert c.brought_in == {ids["M"]}
    assert c.earlier == frozenset(ids[str(n)] for n in range(1, 5))
    assert {e.oid for e in c.source_commits} >= set(c.earlier)  # still listed as only on develop_local
    assert [e.summary for e in packed(c)] == [f"Work {n}" for n in range(8, 4, -1)]


def test_no_merge_back_nothing_left_out(setup):
    """A branch never merged back from the destination (the usual case, also when
    the destination moved on): every own commit counts for a pack."""
    alice = setup.alice
    git(alice, "branch", "develop", "main")
    git(alice, "switch", "-q", "develop")
    commit_file(alice, "d.txt", "d\n", "Develop work")
    git(alice, "switch", "-q", "-c", "topic", "main")
    commit_file(alice, "t.txt", "t\n", "Topic work")

    async def main():
        repo = await Repo.open(GitRunner(), alice)
        await repo.refresh()
        return await repo.compare("topic", target="develop")

    c = run(main())
    assert c.brought_in == frozenset() and c.earlier == frozenset()
    assert len(packed(c)) == 1


def _commit(oid: str, summary: str, when: int, parents=("p",)) -> CompareCommit:
    return CompareCommit(oid, oid[:7], summary, "Alice", when, parents=parents, committed=when)


def _input(**kw) -> MergeInput:
    """On develop_local, pack it into develop (not checked out): 1–4 earlier, M the
    merge back, 5 new."""
    commits = (_commit("5" * 40, "Work 5", 50), _commit("m" * 40, "Merge develop", 40, ("4" * 40, "a" * 40)),
               *(_commit(str(n) * 40, f"Work {n}", n * 10) for n in range(4, 0, -1)))
    c = BranchComparison("develop_local", "5" * 40, commits, (), None, None,
                         brought_in=frozenset({"m" * 40}), earlier=frozenset(str(n) * 40 for n in range(1, 5)))
    return MergeInput("develop", "develop_local", BranchKind.LOCAL, c, None,
                      on=kw.pop("on", "develop_local"), target_oid="d" * 40, **kw)


def _pack(m: MergeInput):
    return next(o for o in options(m) if o.choice is Choice.PACK)


def test_pack_counts_and_message_only_the_new_work():
    """The table, the message and the explanation of a pack say 5 only (not the
    merge back, not 1–4), and say plainly that the earlier ones are not counted,
    each listed: never silently left out."""
    m = _input()
    target = table_rows(m, _pack(m))[1]
    assert target.commits == "+1 new commit with the changes of 1 commit (since develop was last merged into develop_local)"
    assert pack_message(m) == "Squash develop_local into develop\n\n* Work 5"
    result = practice(m, _pack(m))
    assert any(line.startswith("Not counted: 4 earlier commits of develop_local") for line in result.lines)
    assert ("Earlier, not counted (4)", tuple(f"{str(n) * 7} Work {n}" for n in range(4, 0, -1))) in result.lists


def test_merge_back_tick_after_a_pack_never_with_delete():
    """After a pack of a local branch, "Then merge develop back into
    develop_local…" (it opens the Merge… window again for that pair); ticking it
    greys the delete and the other way round; after a pack into the branch you
    are on it needs "Then commit"; in group mode grey with where to do it."""
    from dataclasses import replace
    from gitcc.widgets.merge_choice import GroupFacts, offered

    m = _input()
    source = table_rows(m, _pack(m))[0]
    back = source.tick(Then.BRING_BACK)
    assert back.label == "Then merge develop back into develop_local…" and back.why_not is None
    assert back.blocked({Then.SWITCH_AND_DELETE}) == "Not together with deleting develop_local."
    assert source.tick(Then.SWITCH_AND_DELETE).blocked({Then.BRING_BACK}) == \
        "Not together with merging develop back."
    rows = table_rows(m, _pack(m))
    assert offered(rows, {Then.BRING_BACK}) == {Then.BRING_BACK}
    assert offered(rows, {Then.BRING_BACK, Then.SWITCH_AND_DELETE}) == frozenset()

    here = _input(on=None)
    tick = table_rows(here, _pack(here))[0].tick(Then.BRING_BACK)
    assert tick.needs is Then.COMMIT
    group = replace(m, group=GroupFacts(2, (), ("app", "lib"), ()))
    assert "Branches page" in table_rows(group, _pack(group))[0].tick(Then.BRING_BACK).why_not
    tie = next(o for o in options(m) if o.choice is Choice.TIE)
    assert table_rows(m, tie)[0].tick(Then.BRING_BACK) is None  # only after a pack


def test_merge_back_only_opens_the_merge_window_for_that_pair():
    """"Then merge … back" runs nothing by itself: after the pack (and after the
    commit, or the switch, when those are ticked) the Branches page shows the
    destination on the left and the packed branch as the destination, and its
    Merge… window opens (dry run, summary, the user's choice)."""
    bring = method_body("_bring_back")
    assert "self._branches_page.show_merge(packed_into, source)" in bring
    assert "self._open_merge_window()" in bring and "merge(" not in bring.replace("show_merge(", "").replace(
        "_open_merge_window(", "")
    after = method_body("_after_merge")
    assert "after = lambda: self._bring_back(facts.current, source)" in after
    assert "self._bring_back(facts.current, source)" in after
    assert "self._bring_back(facts.current, facts.source)" in method_body("_switch_after_merge")
    page = (SRC / "widgets" / "branches_page.py").read_text(encoding="utf-8")
    assert "def show_merge(self, source: str, destination: str | None = None) -> None:" in page
    assert "self._choose_destination(destination)" in page


def test_group_view_keeps_each_projects_earlier_commits():
    """Group mode: each project's earlier commits and merge back keep their project
    in the key, so the group's pack leaves out exactly those."""
    m = _input()
    view = group_view([("app", m.comparison)], False)
    assert view.earlier == frozenset(f"app:{str(n) * 40}" for n in range(1, 5))
    assert view.brought_in == {f"app:{'m' * 40}"}
    assert [e.summary for e in packed(view)] == ["app: Work 5"]
