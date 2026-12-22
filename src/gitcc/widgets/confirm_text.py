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

from dataclasses import dataclass, field, replace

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


def _project_of(path: str) -> tuple[str, str]:
    """("app", "src/a.py") for the group path "app/src/a.py": project labels never
    contain "/" (group_repo.check_labels)."""
    label, _sep, rest = path.partition("/")
    return label, rest


def group_commit_summary(state: RepoState, labels: list[str], message: str, patterns: list[str] | None,
                         mismatched: list[str], identity: tuple[str, str] | None) -> Summary:
    """Before the group commit (owner, 2026-12-16: the group gaps; §4.15, the group
    behaves like one repository): the single commit's summary for every project at
    once, one commit per project. `state`: the group's combined state (paths
    "project/path"); `mismatched`: projects whose identity is not the group's
    (rule F: gitcc writes the group's there first; a warning here, no dialog of its
    own). The sensitive files check covers every staged file of every project,
    matched on the path inside its project, listed as "project/path"."""
    staged = tuple(c for c in state.status.changes if c.has_staged) + tuple(state.staged_hidden)
    counts: dict[str, int] = {}
    for change in staged:
        label = _project_of(change.path)[0]
        counts[label] = counts.get(label, 0) + 1
    projects = [label for label in labels if label in counts]
    where = plural(len(projects), "project")
    branch = state.head.head
    subject = message.strip().splitlines()[0] if message.strip() else ""
    who = f"{identity[0]} <{identity[1]}> (the group's)" if identity else "not set"
    lines = [_chips("Branch", "every project on", Ref(branch or "", BranchKind.CURRENT)) if branch
             else Line("Branch", "the projects are not on one branch"),
             Line("As", who), Line("Message", subject),
             Line("Projects", ", ".join(f"{label} · {plural(counts[label], 'file')}" for label in projects))]
    warnings: list[str] = []
    lists: list[tuple[str, tuple[str, ...]]] = []
    if mismatched:
        them = "it" if len(mismatched) == 1 else "them"
        warnings.append(f"{join_names(mismatched)} {'has' if len(mismatched) == 1 else 'have'} another identity: "
                        f"gitcc writes the group's into {them} (git config --local user.name and user.email; "
                        "your global configuration does not change), then commits.")
    if patterns is not None:
        risky = sorted(c.path for c in staged if sensitive_paths([_project_of(c.path)[1]], patterns))
        if risky:
            warnings.append(f"{plural(len(risky), 'file')} may hold passwords or keys (safety.sensitive_patterns): "
                            "once committed, the content is in the history, also if a later commit deletes it.")
            lists.append(("May hold secrets", tuple(risky)))
    notes = ["One commit per project, the same message, tied together by a Group-Commit line (Undo takes "
             "them all back)."]
    left = sum(1 for c in state.status.changes
               if (c.kind in ("ordinary", "renamed", "copied") and c.worktree != ".") or c.kind == "untracked")
    if left:
        notes.append(f"{plural(left, 'file')} with changes not staged {'stays' if left == 1 else 'stay'} "
                     "out of this commit.")
    return Summary(f"Commit {plural(len(staged), 'file')} in {where}?", f"Commit in {where}", staged,
                   tuple(lines), tuple(warnings), tuple(notes), tuple(lists))


def push_summary(plan: PushPlan, count: int, truncated: bool, files: tuple[FileChange, ...],
                 people: tuple[tuple[str, str], ...] | None, my_email: str | None,
                 also_on: tuple[str, ...], on: str | None = None) -> Summary:
    """Before "Push n commits" (owner, 2026-12-15): from which local branch to which
    remote branch at which push URLs (every one, CLAUDE.md §3), the files by type
    (H files included: they are sent), who the commits name. The confirmations of a
    push into another branch and to several URLs are warnings here (same words as
    before), not dialogs of their own. `files`: all outgoing changes as the page
    lists them; `people`: (name, email) of every author and committer
    (Repo.commit_people); `my_email`: the identity's email; `also_on`: other
    remotes holding the same branch (upstream_text.also_on). `on`: the branch you
    are on, when the push is of another one (a pipeline's Push step, M37): its
    chip in the local color, and a line saying so."""
    commits = f"more than {count} commits" if truncated else plural(count, "commit")
    target = plan.target or ""
    heading = (f"Push {commits} to {target}?" if plan.exists
               else f"Create {target} with {commits}?")
    elsewhere = on is not None and on != plan.local
    kind = BranchKind.LOCAL if elsewhere else BranchKind.CURRENT
    lines = [_chips("From", "local branch", Ref(plan.local or "", kind)),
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
    if elsewhere:
        notes.append(f"{plan.local} is not the branch you are on ({on}); no file in your folder changes.")
    history = sum(1 for f in files if f.kind == "history")
    if history:
        notes.append(f"{plural(history, 'file')} marked H {'is' if history == 1 else 'are'} not in the final "
                     "state but inside the commits: the push sends them too.")
    if plan.set_upstream:
        notes.append(f"After the push, {target} becomes the upstream of {plan.local}.")
    if also_on:
        notes.append(f"{plan.local} is also on {join_names(list(also_on))}: this push goes to {plan.remote} only.")
    return Summary(heading, "Push", files, tuple(lines), tuple(warnings), tuple(notes))


@dataclass(frozen=True)
class ProjectOut:
    """One project of a group push, as its summary needs it: the plan (branch, target,
    every push URL), the outgoing commits counted, their files (paths inside the
    project) and the (name, email) they carry (None: could not be read)."""
    label: str
    plan: PushPlan
    count: int
    truncated: bool
    files: tuple[FileChange, ...]
    people: tuple[tuple[str, str], ...] | None


def group_push_summary(projects: list[ProjectOut], skipped: list[tuple[str, str]],
                       my_email: str | None) -> Summary:
    """Before the group push (owner, 2026-12-16: the group gaps; §4.15, like one
    repository): push_summary for every project at once. The files of every project
    by type ("project/path"), each project's branch → remote branch with every push
    URL (CLAUDE.md §3), who the commits name; a target that is not the upstream,
    several push URLs, names that cannot be read, emails other than the identity's
    and a remote branch ahead are warnings naming the project. The sensitive files
    and new push URLs come first, as dialogs of their own (as for one repository).
    `skipped`: (project, why) of those not pushed."""
    total = sum(p.count for p in projects)
    commits = f"more than {total} commits" if any(p.truncated for p in projects) else plural(total, "commit")
    where = plural(len(projects), "project")
    files = tuple(replace(f, path=f"{p.label}/{f.path}", orig_path=f"{p.label}/{f.orig_path}" if f.orig_path else None)
                  for p in projects for f in p.files)
    lines: list[Line] = []
    locals_ = {p.plan.local for p in projects}
    if len(locals_) == 1:
        lines.append(_chips("From", "local branch", Ref(next(iter(locals_)) or "", BranchKind.CURRENT),
                            "in every project"))
    warnings: list[str] = []
    notes = ["One push per project, never forced. Each is checked again right before it runs (push URLs, branch "
             "tip, remote branches): a project that changed is not pushed, the others go on."]
    people: list[tuple[str, str]] = []
    for p in projects:
        plan, target = p.plan, p.plan.target or ""
        count = f"more than {p.count} commits" if p.truncated else plural(p.count, "commit")
        lines.append(_chips(p.label, Ref(plan.local or "", BranchKind.CURRENT), "→", Ref(target, BranchKind.REMOTE),
                            *(() if plan.exists else ("(a new branch there)",)), f"· {count}"))
        urls = plan.urls or ("(no push URL configured)",)
        lines += [Line("At" if i == 0 else "", url, mono=True) for i, url in enumerate(urls)]
        if plan.other_branch:
            tracks = f"it tracks {plan.upstream}" if plan.upstream else "it has no upstream"
            warnings.append(f"{p.label}: {target} is not the upstream of {plan.local} ({tracks}).")
        if plan.many_urls:
            warnings.append(f"{p.label}: {plan.remote} has {len(plan.urls)} push URLs. Git sends to them one after "
                            "the other; if one fails, the ones before it already have the commits.")
        if plan.behind:
            warnings.append(f"{p.label}: {target} has {plural(plan.behind, 'commit')} you do not have: Git will "
                            "refuse that push until you pull.")
        if p.people is None:
            warnings.append(f"{p.label}: gitcc could not read the names and emails the commits carry; the push "
                            "publishes them.")
        people += [who for who in p.people or () if who not in people]
        history = sum(1 for f in p.files if f.kind == "history")
        if history:
            notes.append(f"{p.label}: {plural(history, 'file')} marked H {'is' if history == 1 else 'are'} not in "
                         "the final state but inside the commits: the push sends them too.")
        if plan.set_upstream:
            notes.append(f"{p.label}: after the push, {target} becomes the upstream of {plan.local}.")
    if people:
        lines.append(Line("Commits by", ", ".join(f"{name} <{email}>" for name, email in people)))
    others = [f"{name} <{email}>" for name, email in people if my_email and email.lower() != my_email.lower()]
    if others:
        warnings.append(f"The commits carry {'another email' if len(others) == 1 else 'other emails'} than the "
                        f"group's ({my_email}): {', '.join(others)}. The push publishes "
                        f"{'it' if len(others) == 1 else 'them'}.")
    lists = (("Not pushed", tuple(f"{label}: {why}" for label, why in skipped)),) if skipped else ()
    return Summary(f"Push {commits} in {where}?", f"Push to {where}", files, tuple(lines), tuple(warnings),
                   tuple(notes), lists)
