"""The default remote branch (milestone 30; full spec §9 "M30"). Pure: no GTK, no git.

The default is git's own: the current branch's **upstream** (`branch.<b>.remote` /
`branch.<b>.merge`), the one git uses in a terminal too; gitcc keeps no default of
its own (owner, 2026-12-13: it would differ from git). "Make default" sets the
upstream (`Repo.set_upstream`, `git branch --set-upstream-to`), after saying so in
words.

Why it is shown (owner, 2026-12-13): `develop` on two remotes, one selected by
default, and a push going there unnoticed. The band marks the default, the remote
lists mark it and offer "Make default" for the same branch on another remote, and
the Push page says when the branch is on other remotes too (a medium finding: a
message that can lead to a wrong action).
"""

from __future__ import annotations

from dataclasses import dataclass

from gitcc.git.models import RepoState
from gitcc.widgets.summaries import join_names


def _local(state: RepoState | None) -> str | None:
    """The current branch, None when detached or without a repository."""
    if state is None or state.head.detached:
        return None
    return state.head.head


def default_ref(state: RepoState | None) -> str | None:
    """The default remote branch: the current branch's upstream ("origin/develop"),
    None without one (or detached)."""
    return state.head.upstream if _local(state) else None


def can_make_default(state: RepoState | None, ref: str | None) -> bool:
    """`ref` can become the default: an existing remote branch that is not the
    upstream already, with a current branch to set it on."""
    if ref is None or _local(state) is None or ref == state.head.upstream:
        return False
    return any(b.name == ref for b in state.remote_branches)


@dataclass(frozen=True)
class RemoteMark:
    """What a remote list says next to one remote: `default` it holds the current
    branch's upstream; `make_default` the branch of the same name there, offered as
    "Make default" (None when there is none, or it is the default already)."""
    default: bool = False
    make_default: str | None = None


def remote_marks(state: RepoState | None) -> dict[str, RemoteMark]:
    """Every remote's mark, by name (empty without a current branch)."""
    local = _local(state)
    if local is None:
        return {}
    upstream = state.head.upstream
    names = {b.name for b in state.remote_branches}
    marks = {}
    for remote in state.remotes:
        same = f"{remote.name}/{local}"
        default = bool(upstream and upstream.startswith(f"{remote.name}/"))
        offer = same if same in names and same != upstream else None
        marks[remote.name] = RemoteMark(default, offer)
    return marks


def default_note(state: RepoState | None) -> str:
    """The mark's words: "default: upstream of develop"."""
    local = _local(state)
    return f"default: upstream of {local}" if local else ""


def badge(state: RepoState | None, ref: str | None) -> tuple[str, str, bool]:
    """The band's badge for the selected remote branch: (label, tooltip, warning).
    "default" when it is the upstream, else "not the default" (the push goes
    somewhere git in a terminal would not)."""
    local = _local(state)
    if ref is None:
        return ("", "", False)
    if local and ref == state.head.upstream:
        return ("default", f"{ref} is the upstream of {local}: gitcc and git push {local} there by default.",
                False)
    upstream = state.head.upstream if local else None
    if upstream:
        why = f"The default of {local} is {upstream}."
    elif local:
        why = f"{local} has no default remote branch (no upstream)."
    else:
        why = "No current branch (detached HEAD)."
    return ("not the default", f"{ref} is chosen here for now. {why}", True)


@dataclass(frozen=True)
class MakeDefault:
    heading: str
    body: str
    toast: str


def make_default_texts(state: RepoState, ref: str) -> MakeDefault:
    """The confirmation of "Make default", in words (owner, 2026-12-13)."""
    local = _local(state) or ""
    old = state.head.upstream
    before = f"Today the default is {old}." if old else f"Today {local} has no default."
    return MakeDefault(
        heading=f"Make {ref} the default?",
        body=(f"From now on gitcc and git push {local} to {ref} by default, and pull from it. {before} "
              f"This sets the upstream of {local} in this repository's configuration."),
        toast=f"{ref} is now the default for {local}",
    )


def also_on(state: RepoState | None, local: str | None, remote: str | None) -> tuple[str, ...]:
    """The other remotes that have a branch named `local` (the Push page's header
    line: "develop is also on nas"), in the order of `git remote`."""
    if state is None or not local:
        return ()
    names = {b.name for b in state.remote_branches}
    return tuple(r.name for r in state.remotes if r.name != remote and f"{r.name}/{local}" in names)


def also_on_text(local: str, remotes: tuple[str, ...]) -> str:
    """"develop is also on nas" ("on nas and backup")."""
    return f"{local} is also on {join_names(list(remotes))}" if remotes else ""
