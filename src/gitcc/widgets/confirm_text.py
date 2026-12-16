"""The summary shown before a commit and a push (owner, 2026-12-15: "you are pushing
7 .py files, 3 .md files from develop to nas/develop at …, proceed?"). Pure: no
GTK, no git. The dialog is widgets/confirm_dialog.py. A merge's summary is the
"Merge…" window since M31 (widgets/merge_choice.py).

One summary per action, always: what goes where, the files by type (the pills of
the Push page), and the warnings that used to be dialogs of their own for the same
action (push to another branch, several push URLs), so there is one dialog, not a
chain. Dialogs that warn of a danger stay apart and come first (sensitive files, a
push URL changed: CLAUDE.md §3).

With a warning the dialog's default answer is Cancel; without one, Enter proceeds.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from gitcc.git.models import FileChange, RepoState
from gitcc.git.push_plan import PushPlan
from gitcc.git.sensitive import sensitive_paths
from gitcc.widgets.branch_css import BranchKind
from gitcc.widgets.summaries import identity_scope, join_names, plural


@dataclass(frozen=True)
class Ref:
    """A branch or remote branch inside a line, drawn as the pages draw it: a chip in
    its kind's color with its icon (owner, 2026-12-15)."""
    name: str
    kind: BranchKind


@dataclass(frozen=True)
class Line:
    """One "label: text" row ("As: Mario Rossi <m@x.it> (repo config)"); `parts`,
    when set, are the same words with the branches as chips (`text` stays the
    words, for screen readers and tests)."""
    label: str
    text: str
    mono: bool = False
    parts: tuple[str | Ref, ...] = ()


def _chips(label: str, *parts: str | Ref) -> Line:
    """A line with chips: ("From", "local branch", Ref("develop", CURRENT))."""
    words = " ".join(p.name if isinstance(p, Ref) else p for p in parts)
    return Line(label, words.replace(" ,", ","), parts=parts)


@dataclass(frozen=True)
class Summary:
    heading: str
    action: str  # the button: "Commit", "Push", "Merge"
    files: tuple[FileChange, ...] = ()  # counted by type in the pills
    lines: tuple[Line, ...] = ()
    warnings: tuple[str, ...] = ()  # each with the warning icon
    notes: tuple[str, ...] = ()  # plain remarks
    lists: tuple[tuple[str, tuple[str, ...]], ...] = field(default=())  # (title, items), every item shown

    @property
    def proceed_by_default(self) -> bool:
        """Enter proceeds only when nothing is warned about."""
        return not self.warnings


def _who(state: RepoState) -> str:
    name, email = state.identity.name, state.identity.email
    if name is None or email is None:
        return "not set"
    return f"{name.value} <{email.value}> ({identity_scope(name, email)})"


def commit_summary(state: RepoState, message: str, amend: bool, last: tuple[str, str] | None,
                   patterns: list[str] | None) -> Summary:
    """Before "Commit n files" (owner, 2026-12-15). `last`: (short id, summary) of the
    commit an amend replaces; `patterns`: safety.sensitive_patterns (None: off).

    The sensitive files check covers every staged file here, also those ticked one
    by one (staging checks folders only, §4.4): this is the last moment before the
    content is in the history."""
    staged = tuple(c for c in state.status.changes if c.has_staged) + tuple(state.staged_hidden)
    head = state.head
    where = f"on a detached HEAD at {(head.oid or '')[:7]}" if head.detached else f"to {head.head}"
    files = plural(len(staged), "file")
    subject = message.strip().splitlines()[0] if message.strip() else ""
    lines = [Line("As", _who(state)), Line("Message", subject)]
    if not head.detached:
        lines.insert(0, _chips("Branch", "current branch", Ref(head.head or "", BranchKind.CURRENT)))
    warnings: list[str] = []
    notes: list[str] = []
    lists: list[tuple[str, tuple[str, ...]]] = []
    if amend:
        heading = f"Amend the last commit {where}?"
        if last is not None:
            lines.insert(0, Line("Replaces", f"{last[0]} {last[1]} (not pushed yet)"))
        notes.append(f"The last commit is replaced by one with its changes and {files} added "
                     "and this message; nothing else is added to the history."
                     if staged else "The last commit is replaced by one with this message; no file is added.")
    else:
        heading = f"Commit {files} {where}?"
    if head.detached:
        warnings.append("Not on a branch: the commit will not be on any branch. Switch to a branch first "
                        "to keep it.")
    risky = sensitive_paths([c.path for c in staged], patterns) if patterns is not None else []
    if risky:
        warnings.append(f"{plural(len(risky), 'file')} may hold passwords or keys (safety.sensitive_patterns): "
                        "once committed, the content is in the history, also if a later commit deletes it.")
        lists.append(("May hold secrets", tuple(risky)))
    # Changed in the work tree and not staged (a partly staged file too), or new.
    left = sum(1 for c in state.status.changes
               if (c.kind in ("ordinary", "renamed", "copied") and c.worktree != ".") or c.kind == "untracked")
    if left:
        notes.append(f"{plural(left, 'file')} with changes not staged {'stays' if left == 1 else 'stay'} "
                     "out of this commit.")
    return Summary(heading, "Amend" if amend else "Commit", staged, tuple(lines), tuple(warnings),
                   tuple(notes), tuple(lists))


def push_summary(plan: PushPlan, count: int, truncated: bool, files: tuple[FileChange, ...],
                 people: tuple[tuple[str, str], ...] | None, my_email: str | None,
                 also_on: tuple[str, ...]) -> Summary:
    """Before "Push n commits" (owner, 2026-12-15): from which local branch to which
    remote branch at which push URLs (every one, CLAUDE.md §3), the files by type
    (H files included: they are sent), who the commits name. The confirmations of a
    push into another branch and to several URLs are warnings here (same words as
    before), not dialogs of their own. `files`: all outgoing changes as the page
    lists them; `people`: (name, email) of every author and committer
    (Repo.commit_people); `my_email`: the identity's email; `also_on`: other
    remotes holding the same branch (upstream_text.also_on)."""
    commits = f"more than {count} commits" if truncated else plural(count, "commit")
    target = plan.target or ""
    heading = (f"Push {commits} to {target}?" if plan.exists
               else f"Create {target} with {commits}?")
    lines = [_chips("From", "local branch", Ref(plan.local or "", BranchKind.CURRENT)),
             _chips("To", "remote", Ref(target, BranchKind.REMOTE),
                    *(() if plan.exists else ("(a new branch there)",)))]
    urls = plan.urls or ("(no push URL configured)",)
    lines += [Line("At" if i == 0 else "", url, mono=True) for i, url in enumerate(urls)]
    if people:
        lines.append(Line("Commits by", ", ".join(f"{name} <{email}>" for name, email in people)))
    warnings: list[str] = []
    notes: list[str] = []
    if plan.other_branch:
        tracks = f"it tracks {plan.upstream}" if plan.upstream else "it has no upstream"
        warnings.append(f"{target} is not the upstream of {plan.local} ({tracks}).")
    if plan.many_urls:
        warnings.append(f"{plan.remote} has {len(plan.urls)} push URLs. Git sends to them one after the "
                        "other; if one fails, the ones before it already have the commits.")
    if people is None:
        warnings.append("gitcc could not read the names and emails the commits carry; the push publishes them.")
    others = [f"{name} <{email}>" for name, email in people or ()
              if my_email and email.lower() != my_email.lower()]
    if others:
        warnings.append(f"The commits carry {'another email' if len(others) == 1 else 'other emails'} than "
                        f"yours ({my_email}): {', '.join(others)}. The push publishes "
                        f"{'it' if len(others) == 1 else 'them'} on {plan.remote}.")
    if plan.behind:
        warnings.append(f"{target} has {plural(plan.behind, 'commit')} you do not have: Git will refuse the "
                        "push until you pull.")
    history = sum(1 for f in files if f.kind == "history")
    if history:
        notes.append(f"{plural(history, 'file')} marked H {'is' if history == 1 else 'are'} not in the final "
                     "state but inside the commits: the push sends them too.")
    if plan.set_upstream:
        notes.append(f"After the push, {target} becomes the upstream of {plan.local}.")
    if also_on:
        notes.append(f"{plan.local} is also on {join_names(list(also_on))}: this push goes to {plan.remote} only.")
    return Summary(heading, "Push", files, tuple(lines), tuple(warnings), tuple(notes))
