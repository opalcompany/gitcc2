"""Fetch: which remote the Fetch button contacts, and the arguments of fetch.
See CLAUDE.md §3, §4.7.

Pure logic (no I/O, no GTK), so the rules are unit-tested. Push arguments are in
push_plan.py, merge arguments (also used by pull) in merge.py.
"""

from __future__ import annotations

from gitcc import config

from .models import RepoState
from .urls import blocked_message, blocked_protocol


def blocked_remote(state: RepoState | None, remote: str | None) -> str | None:
    """Why Fetch / Pull cannot contact `remote` (its fetch URL uses a transport git
    would refuse, e.g. git:// or http://), or None. CLAUDE.md §3."""
    info = state.remote(remote) if state is not None else None
    protocol = blocked_protocol(info.fetch_url) if info is not None else None
    return blocked_message(protocol) if protocol else None


def fetch_args(remote: str, prune: bool = True) -> list[str]:
    """`git fetch` from one remote. --end-of-options: a remote called "--upload-pack=x"
    is read as a name, never as an option; submodules are never fetched (they would
    contact other servers)."""
    return ["fetch", *(["--prune"] if prune else []), "--no-recurse-submodules",
            "--end-of-options", remote]


def fetch_all_args() -> list[str]:
    """Menu → Fetch all remotes."""
    return ["fetch", "--prune", "--no-recurse-submodules", "--all"]


def fetch_remote(state: RepoState | None) -> str | None:
    """The remote the Fetch button contacts: the remote of the selected remote branch,
    else the selected remote (RepoState.selected_remote); without either, the only
    remote, else `repositories.default_remote` (origin) if it exists, else None
    (button disabled)."""
    if state is None or not state.remotes:
        return None
    selected = next((b for b in state.remote_branches if b.name == state.compare_ref), None)
    if selected is not None:
        return selected.remote
    if state.selected_remote and state.remote(state.selected_remote) is not None:
        return state.selected_remote
    names = [r.name for r in state.remotes]
    if len(names) == 1:
        return names[0]
    default = config.current()["repositories.default_remote"]
    return default if default in names else None
