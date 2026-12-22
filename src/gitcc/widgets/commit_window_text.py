"""M38, the commit window's words (full spec §9 "M38 The commit window", approved
2026-12-22). Pure: no GTK, no git; the window (S3) only shows them.

- The title: the commit (id, summary, author, age) and where it is ("on
  [develop_local] · not in [develop]", the branches as chips).
- Actions: "Copy this commit onto [local branch ▾]…": the branches offered (the
  one you are on first and the default), why the copy is off, the dry run's
  result in words, and the summary before it (CLAUDE.md §3: what goes where,
  files by type, warnings).
- Group mode (owner, 2026-12-22): a commit belongs to one project; the copy acts
  only there, and says so ("only in app").
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from gitcc.git.branches import cherry_pick_blocked
from gitcc.git.models import CopyPreview, FileChange, LogEntry, Operation, RepoState
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.confirm_text import Line, Ref, Summary, _chips, _who
from gitcc.widgets.summaries import plural, protected_note, relative_time

HEADS = "refs/heads/"
REMOTES = "refs/remotes/"

_OPERATIONS = {
    Operation.MERGE: "merge",
    Operation.REBASE: "rebase",
    Operation.CHERRY_PICK: "cherry-pick",
    Operation.REVERT: "revert",
    Operation.BISECT: "bisect",
}


def ref_chip(full: str, current: str | None) -> Ref:
    """The chip of a full ref name: the branch you are on, another local branch, a
    remote branch ("origin/develop"). Never a short name guessed (CLAUDE.md §3)."""
    if full.startswith(HEADS):
        name = full[len(HEADS):]
        return Ref(name, BranchKind.CURRENT if name == current else BranchKind.LOCAL)
    if full.startswith(REMOTES):
        return Ref(full[len(REMOTES):], BranchKind.REMOTE)
    raise ValueError(f"Not a branch: {full}")


def _order(full: str, current: str | None) -> tuple[int, str]:
    """The branch you are on first, then the local branches, then the remote ones."""
    if full == f"{HEADS}{current}":
        return (0, full)
    return (1 if full.startswith(HEADS) else 2, full)


def title_text(commit: LogEntry) -> str:
    """"a1b2c3d  Fix login": the window's title."""
    return f"{commit.short}  {commit.summary}"


def byline(commit: LogEntry, now: float | None = None) -> str:
    """"Anna · 2 h ago" under the title (the author's date, as the lists show)."""
    return f"{commit.author} · {relative_time(commit.timestamp, now)}"


def where_line(holders: Sequence[str], current: str | None, compared: str | None = None) -> Line:
    """"on [develop_local] [origin/develop_local] · not in [develop]": every branch
    that holds the commit (full refs, `Repo.branches_containing`; every one, never
    "and n more"), and `compared` (the other panel's branch, full ref) when it
    does not hold it. "on no branch" for a commit only a search found."""
    chips = [ref_chip(ref, current) for ref in sorted(holders, key=lambda r: _order(r, current))]
    parts: list[str | Ref] = ["on", *chips] if chips else ["on no branch"]
    if compared is not None and compared not in holders:
        parts += ["· not in", ref_chip(compared, current)]
    return _chips("Where", *parts)


@dataclass(frozen=True)
class CompareChoice:
    """One row of Compare with…: a branch's tip (`text`: the name given to
    `Repo.resolve_commit`, `kind`: its chip) or a commit found by the search
    (`oid`)."""
    label: str
    text: str | None = None
    kind: BranchKind | None = None
    oid: str | None = None

    @property
    def is_tip(self) -> bool:
        return self.text is not None


def compare_choices(local: Sequence[str], remote: Sequence[str], current: str | None, typed: str = "",
                    found: Sequence[LogEntry] = (), first: str | None = None) -> tuple[CompareChoice, ...]:
    """The rows of Compare with… (owner, 2026-12-22): the branch tips on top (the
    choice of 99% of the time), `first` (the other panel's branch) leading, then
    the branch you are on, the local and the remote ones; filtered by what was
    typed (any case, part of the name); then the commits the search found by id
    or summary."""
    needle = typed.strip().lower()
    tips = [(name, BranchKind.CURRENT if name == current else BranchKind.LOCAL) for name in local]
    tips += [(name, BranchKind.REMOTE) for name in remote]
    tips = [t for t in tips if needle in t[0].lower()]
    tips.sort(key=lambda t: (t[0] != first, t[1] is not BranchKind.CURRENT, t[1] is BranchKind.REMOTE, t[0]))
    rows = [CompareChoice(f"tip of {name}", name, kind) for name, kind in tips]
    rows += [CompareChoice(f"{c.short}  {c.summary}", oid=c.oid) for c in found]
    return tuple(rows)


def between_title(only_here: int, only_there: int, truncated: bool, name: str) -> str:
    """The folded line under the comparison ("5 commits between"), with what each
    side has in its tooltip words (`between_detail`)."""
    n = only_here + only_there
    if n == 0:
        return f"No commits between: the same history as {name}"
    return f"{'more than ' if truncated else ''}{plural(n, 'commit')} between"


def between_detail(only_here: int, only_there: int, name: str) -> tuple[str, str]:
    """The titles of the two lists inside it."""
    return (f"Only in this commit's history, not in {name} · {only_here}",
            f"Only in {name}, not in this commit's history · {only_there}")


@dataclass(frozen=True)
class OntoChoice:
    name: str  # the local branch
    label: str  # "develop (you are on it)"


def onto_choices(local: Sequence[str], current: str | None) -> tuple[OntoChoice, ...]:
    """The destinations of "Copy this commit onto [▾]": every local branch (a commit
    is never written into, a remote branch would be a push); the one you are on
    first, the default."""
    names = sorted(local, key=lambda n: (n != current, n))
    return tuple(OntoChoice(n, f"{n} (you are on it)" if n == current else n) for n in names)


def copy_refused(parents: int, onto: str | None, holders: Sequence[str], state: RepoState,
                 local: Sequence[str]) -> str | None:
    """Why "Copy onto…" is off, in plain words; None when it may be tried (the dry
    run says the rest). `parents`: the commit's parents; `holders`: the full refs
    holding it; `local`: the local branch names now.

    Onto the branch you are on the copy is a cherry-pick: the work tree must be
    clean, as for every cherry-pick (`branches.cherry_pick_blocked`, reused).
    Onto another branch no file is touched: only an operation in progress and a
    missing identity stop it."""
    if parents == 0:
        return "This is the first commit of the history: it holds the whole project, there is nothing to copy."
    if parents > 1:
        return ("This is a merge commit: it joins two histories and cannot be copied alone. "
                "Merge its branch instead (Merge… on the Branches page).")
    if not onto:
        return "Choose the local branch to copy it onto."
    if onto not in local:
        return f"{onto} is no longer a local branch."
    if f"{HEADS}{onto}" in holders:
        return f"{onto} has this commit already: nothing to copy."
    if onto == state.head.head and not state.head.detached:
        return cherry_pick_blocked(state)
    if state.operation is not Operation.NONE:
        return (f"A {_OPERATIONS[state.operation]} is in progress: finish or abort it first "
                "(the banner at the top says how).")
    if not state.identity.complete:
        return "Your name and email are not set: the copy is a new commit made by you. Set them at the top left."
    return None


@dataclass(frozen=True)
class Verdict:
    """The dry run's result: the words, whether the copy may go on, whether it is a
    warning (neutral otherwise: never success green, as for a merge, §4.6)."""
    text: str
    can_copy: bool
    warning: bool = False


def dry_run_verdict(preview: CopyPreview) -> Verdict:
    """The dry run in words. Onto the branch you are on, conflicts stop the copy for
    you to resolve them (a cherry-pick, as today); onto another branch they refuse
    it (no file is touched there, §4.6 "without switching")."""
    onto = preview.onto
    files = plural(len(preview.files), "file")
    if preview.already:
        return Verdict(f"{onto} has this commit already: nothing to copy.", False)
    if preview.empty:
        return Verdict(f"{onto} has the same change already: the copy would change nothing.", False)
    if preview.conflicts:
        conflicts = plural(len(preview.conflicts), "file")
        if preview.on_current:
            return Verdict(f"Conflicts in {conflicts}: the copy stops there and you resolve them, "
                           "then Continue or Abort.", True, warning=True)
        return Verdict(f"Conflicts in {conflicts}: switch to {onto} from the bar at the top "
                       "to copy it there and resolve them.", False, warning=True)
    return Verdict(f"Dry run: applies cleanly · {files}", True)


def copy_summary(commit: LogEntry, preview: CopyPreview, state: RepoState, current: str | None,
                 protected: Sequence[str] = (), project: str | None = None) -> Summary:
    """The summary before the copy (CLAUDE.md §3: a summary before every commit; the
    copy is one): which commit, onto which branch, its author kept, made by you,
    files by type, where you stay. `project`: group mode, the commit's project,
    the only one touched (owner, 2026-12-22)."""
    onto = preview.onto
    kind = BranchKind.CURRENT if preview.on_current else BranchKind.LOCAL
    lines = [
        Line("Commit", f"{commit.short} {commit.summary}"),
        _chips("Onto", "local branch", Ref(onto, kind)),
        Line("Author", f"{commit.author} (kept, with the date)"),
        Line("As", _who(state)),
    ]
    if project is not None:
        lines.insert(0, Line("Project", project))
    warnings: list[str] = []
    notes: list[str] = []
    lists: list[tuple[str, tuple[str, ...]]] = []
    if onto in protected:
        warnings.append(protected_note(onto))
    if preview.conflicts:
        warnings.append(f"{plural(len(preview.conflicts), 'file')} would conflict: the copy stops there "
                        "and you resolve them, then Continue or Abort.")
        lists.append(("Would conflict", preview.conflicts))
    if preview.on_current:
        notes.append(f"The copy is a new commit on {onto}, the branch you are on; its files change.")
    elif current:
        notes.append(f"You stay on {current}; your files are not touched: only {onto} moves.")
    else:
        notes.append(f"Your files are not touched: only {onto} moves.")
    notes.append(f'The message ends with "(cherry picked from commit {commit.short}…)".')
    if project is not None:
        notes.append(f"Only in {project}: the other projects of the group are not touched.")
    where = f" in {project}" if project is not None else ""
    files = tuple(FileChange(path, "M", ".", "ordinary") for path in preview.files)
    return Summary(f"Copy {commit.short} onto {onto}{where}?", "Copy", files, tuple(lines),
                   tuple(warnings), tuple(notes), tuple(lists))


def copy_done(commit: LogEntry, onto: str, on_current: bool, project: str | None = None) -> str:
    """The toast after the copy."""
    where = f" in {project}" if project is not None else ""
    if on_current:
        return f"Copied {commit.short} onto {onto}{where}, the branch you are on"
    return f"Copied {commit.short} onto {onto}{where}; you stay where you were"
