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
    assert pack_message(m) == "Work 5"  # one commit: its message (owner, 2026-12-21)
    result = practice(m, _pack(m))
    assert any(line.startswith("Not counted: 4 earlier commits of develop_local") for line in result.lines)
    assert ("Earlier, not counted (4)", tuple(f"{str(n) * 7} Work {n}" for n in range(4, 0, -1))) in result.lists


def test_merge_back_tick_after_a_pack_never_with_delete():
    """After a pack of a local branch, "Then merge develop back into
    develop_local…" (it opens the Merge… window again for that pair); ticking it
    greys the delete and the other way round; after a pack into the branch you
    are on it needs "Then commit"; group mode offers it too since 2026-12-16 (the
    group's Merge… window for that pair)."""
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
    assert table_rows(group, _pack(group))[0].tick(Then.BRING_BACK).why_not is None
    tie = next(o for o in options(m) if o.choice is Choice.TIE)
    assert table_rows(m, tie)[0].tick(Then.BRING_BACK) is None  # only after a pack


def test_merge_back_only_opens_the_merge_window_for_that_pair():
    """"Then merge … back" runs nothing by itself: after the pack (and after the
    commit, or the switch, when those are ticked) the Branches page shows the
    destination on the left and the packed branch as the destination, and its
    Merge… window opens (dry run, summary, the user's choice)."""
    bring = method_body("_bring_back")
    assert "self._branches_page.show_merge(packed_into, source)" in bring
    assert "self._open_merge_window(step, on_skip)" in bring and "merge(" not in bring.replace(
        "show_merge(", "").replace("_open_merge_window(", "")
    # After the commit or the switch: one step after the other (merge_steps).
    assert "self._bring_back(facts.current, facts.source, view)" in method_body("_merge_step")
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


# -- the pack's message: the sum of the messages (owner, 2026-12-21) ------------------


def _packing(*commits: tuple[str, str], messages=True) -> MergeInput:
    """A pack of `commits` ((name, whole message), oldest first) into develop."""
    listed = tuple(_commit((name * 40)[:40], text.split("\n", 1)[0], 100 - i)
                   for i, (name, text) in enumerate(reversed(commits)))
    whole = tuple(((name * 40)[:40], text) for name, text in commits) if messages else ()
    c = BranchComparison("topic", listed[0].oid, listed, (), None, None, messages=whole)
    return MergeInput("develop", "topic", BranchKind.LOCAL, c, None)


def test_pack_message_is_the_sum_of_the_messages_with_a_telling_title():
    """GitHub and `git log --oneline` show only a commit's first line (owner,
    2026-12-21: "Squash…" told nothing): the title says what is inside, every
    title joined however long (owner: "a (+ 5 more)" hid it; as the packs written
    by hand), then every whole message, oldest first, bodies included, nothing
    lost."""
    one = _packing(("a", "Add login\n\nWith a password field."))
    assert pack_message(one) == "Add login\n\nWith a password field."
    two = _packing(("a", "Add login\n\nWith a password field."), ("b", "Fix typo"))
    assert pack_message(two) == "Add login; Fix typo\n\nAdd login\n\nWith a password field.\n\nFix typo"
    long = _packing(*((n, f"A rather long commit title number {n}") for n in "abc"))
    title, rest = pack_message(long).split("\n\n", 1)
    assert title == "; ".join(f"A rather long commit title number {n}" for n in "abc")
    assert rest == "\n\n".join(f"A rather long commit title number {n}" for n in "abc")
    assert pack_message(_packing(("a", "Add login"), messages=False)) == "Add login"  # titles at least


def test_pack_message_never_carries_a_group_commit_line_and_says_each_message_once():
    """A group commit has the same message in every project, ending with
    `Group-Commit: <id>`: in a pack's message it would make Undo take the pack for
    that group commit, and the same text would repeat once per project. The line
    goes, each message is said once (group mode: the projects' commits in one)."""
    text = "Update the API\n\nGroup-Commit: 0123456789abcdef"
    m = _packing(("a", text), ("b", text), ("c", "Docs"))
    message = pack_message(m)
    assert "Group-Commit" not in message
    assert message == "Update the API; Docs\n\nUpdate the API\n\nDocs"
    view = group_view([("app", m.comparison), ("api", m.comparison)], False)
    assert dict(view.messages)[f"app:{'a' * 40}"] == text  # the keys of the group's picture
    grouped = MergeInput("develop", "topic", BranchKind.LOCAL, view, None)
    assert pack_message(grouped) == "Update the API; Docs\n\nUpdate the API\n\nDocs"


def test_comparison_reads_the_whole_messages(setup):
    """Repo.compare reads the source's whole messages (title and body) for the
    pack's suggested message; a body with blank lines stays whole."""
    alice = setup.alice
    git(alice, "switch", "-q", "-c", "topic")
    (alice / "t.txt").write_text("t\n")
    git(alice, "add", "--", "t.txt")
    git(alice, "commit", "-q", "-m", "Add t", "-m", "First paragraph.\n\nSecond paragraph.")
    commit_file(alice, "u.txt", "u\n", "Add u")
    git(alice, "switch", "-q", "main")

    async def main():
        repo = await Repo.open(GitRunner(), alice)
        await repo.refresh()
        return await repo.compare("topic")

    c = run(main())
    m = MergeInput("main", "topic", BranchKind.LOCAL, c, None)
    assert pack_message(m) == ("Add t; Add u\n\nAdd t\n\nFirst paragraph.\n\nSecond paragraph.\n\nAdd u")


def test_pack_message_says_nothing_twice_after_an_earlier_pack_came_back():
    """The owner's case (2026-12-21): develop_local held 1–4, an earlier pack of them
    (made on develop, title "Zoom; Upgrades", their messages as body) and the merge
    back, then new work; develop was set back before that pack, so all of it is
    packed again. The merge commit says no work and goes; the earlier pack repeats
    what is said already (its title is made of titles listed, its body the same
    paragraphs) and goes; the new work stays. Also the "(+ n more)" title form."""
    texts = [("1", "Zoom"), ("2", "Upgrades"), ("p", "Zoom; Upgrades\n\nZoom\n\nUpgrades"),
             ("q", "Zoom (+ 1 more)\n\nZoom\n\nUpgrades"), ("m", "Merge branch 'develop' into develop_local"),
             ("5", "Squash tests\n\nWith a body.")]
    commits = tuple(_commit(name * 40, text.split("\n", 1)[0], 100 - i,
                            parents=("a" * 40, "b" * 40) if name == "m" else ("p",))
                    for i, (name, text) in enumerate(reversed(texts)))
    c = BranchComparison("develop_local", commits[0].oid, commits, (), None, None,
                         messages=tuple((name * 40, text) for name, text in texts))
    m = MergeInput("develop", "develop_local", BranchKind.LOCAL, c, None)
    assert pack_message(m) == "Zoom; Upgrades; Squash tests\n\nZoom\n\nUpgrades\n\nSquash tests\n\nWith a body."
