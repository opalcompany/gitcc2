"""Texts and choices of the context band in one row (milestone 29; full spec §9 "M29
The context band in one row"). Pure: no GTK, no git.

- `remote_warning`: a blocked protocol, a misleading URL or credentials in a URL of
  the selected remote. The band shows it on a line of its own under the row, never
  only inside the remote chip's popover (CLAUDE.md §3: it must be seen).
- `remote_branch_choices`: the remote branch dropdown next to the remote chip lists
  only the selected remote's branches, by their short name ("[☁ origin ▾]
  [develop ▾]"); the full name ("origin/develop") is what the window gets.
"""

from __future__ import annotations

from dataclasses import dataclass

from gitcc.git.models import RemoteInfo, RepoState
from gitcc.git.urls import AMBIGUOUS, CREDENTIALS_ADVICE, blocked_message, blocked_protocol, has_credentials
from gitcc.widgets.summaries import plural, sync_kind


def shown_remote(state: RepoState | None) -> RemoteInfo | None:
    """The remote on the chip: the selected one, else the first (as the remote box
    did); None without remotes."""
    if state is None or not state.remotes:
        return None
    return state.remote(state.selected_remote) or state.remotes[0]


@dataclass(frozen=True)
class RemoteWarning:
    line: str  # under the band: "origin: Protocol not allowed: http://"
    advice: str  # tooltip: what to do instead


def remote_warning(remote: RemoteInfo | None) -> RemoteWarning | None:
    """The warning for one remote, read from its URLs before redaction (credentials
    must be detected first); None when every URL is fine."""
    if remote is None:
        return None
    urls = [u for u in (remote.fetch_url, *remote.push_urls) if u]
    protocol = next((p for p in map(blocked_protocol, urls) if p), None)
    if protocol == AMBIGUOUS:
        return RemoteWarning(f"{remote.name}: misleading URL, Git would connect to another computer",
                             blocked_message(protocol))
    if protocol:
        scheme = f"{protocol}://" if protocol in ("git", "http") else protocol
        return RemoteWarning(f"{remote.name}: protocol not allowed: {scheme}", blocked_message(protocol))
    if any(has_credentials(u) for u in urls):
        return RemoteWarning(f"{remote.name}: this URL contains credentials", CREDENTIALS_ADVICE)
    return None


@dataclass(frozen=True)
class SyncPill:
    """The band's ↑n ↓m pill (owner, 2026-12-15: "as the groups' one"): `text`,
    `sync` its color (summaries.sync_kind), `tooltip` the same in words."""
    text: str
    sync: str | None
    tooltip: str


def sync_pill(ahead: int | None, behind: int | None, ref: str | None) -> SyncPill | None:
    """None when there is nothing to compare with (no remote branch chosen)."""
    if ahead is None or behind is None or ref is None:
        return None
    if not ahead and not behind:
        words = f"In step with {ref}"
    else:
        parts = [f"{plural(ahead, 'commit')} to push" if ahead else "",
                 f"{plural(behind, 'commit')} to pull" if behind else ""]
        words = f"{', '.join(p for p in parts if p)}, compared with {ref}"
    return SyncPill(f"↑{ahead} ↓{behind}", sync_kind(ahead, behind), words)


@dataclass(frozen=True)
class BranchChoices:
    """The remote branch dropdown: `names[i]` the full name given to the window
    ("origin/develop", None for a row that is not a branch), `labels[i]` the text
    shown ("develop"), `selected` the index to select."""
    names: tuple[str | None, ...]
    labels: tuple[str, ...]
    selected: int

    @property
    def placeholders(self) -> frozenset[str]:
        """Labels of the rows that are not branches (shown without a chip). Branch
        names contain no spaces, so a placeholder never hides a branch."""
        return frozenset(label for name, label in zip(self.names, self.labels) if name is None)


def remote_branch_choices(state: RepoState) -> BranchChoices:
    """Only the selected remote's branches (the remote is chosen on its chip). No
    branch chosen (`compare_ref` None): a first row says the truth ("develop not
    there yet": a push creates it), never a branch nobody chose."""
    remote = state.selected_remote
    head = state.head.head
    branches = [b for b in state.remote_branches if b.remote == remote] if remote else []
    names: list[str | None] = [b.name for b in branches]
    labels = [b.branch for b in branches]
    if state.compare_ref not in names:
        names.insert(0, None)
        if remote is None:
            labels.insert(0, "(no remote)")
        elif head:  # None when detached
            labels.insert(0, f"{head} not there yet")
        else:
            labels.insert(0, "(none selected)" if branches else "(no remote branches)")
    selected = names.index(state.compare_ref) if state.compare_ref in names else 0
    return BranchChoices(tuple(names), tuple(labels), selected)
