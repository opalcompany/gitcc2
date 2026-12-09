"""Repository groups: named, colored labels for known repositories. See CLAUDE.md §4.13.

A group is only a label in gitcc: nothing here touches a repository folder. State is
app-managed, in settings.json:
- `repo_groups`: ordered list of {"id", "name", "color", "repos": [absolute paths]};
  `color` is a palette name from [colors.groups] in config.toml;
- `group_collapsed`: section id -> True for collapsed sections ("ungrouped" is a
  section id too);
- `known_repos`: every repository gitcc knows (opened, added, located) until the user
  removes it from the list; "Ungrouped" shows those that are in no group. The recent
  list is not enough (capped at `repositories.recent_max`), and it is no longer
  shown in the sidebar (owner, 2026-12-08).

Pure logic on top of Settings (no GTK, no git), so it is unit-tested. A repository
belongs to at most one group.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from gitcc import config, snapshots

UNGROUPED = "ungrouped"


@dataclass(frozen=True)
class Group:
    id: str
    name: str
    color: str  # palette name
    repos: tuple[str, ...]
    # Group mode (full spec §9 "Group mode"): linked only when its projects were
    # aligned on `branch`; `identity` (name, email) is the one every project commits
    # with. Settings of gitcc only: nothing in the repositories.
    linked: bool = False
    branch: str | None = None
    identity: tuple[str, str] | None = None


@dataclass(frozen=True)
class RepoEntry:
    path: str
    missing: bool  # folder gone, or no longer a Git work tree

    @property
    def name(self) -> str:
        return Path(self.path).name


@dataclass(frozen=True)
class Section:
    id: str  # group id or UNGROUPED
    title: str
    color: str | None  # palette name, groups only
    entries: tuple[RepoEntry, ...]
    count: int  # repositories in the section (also when collapsed or filtered)
    collapsed: bool

    @property
    def is_group(self) -> bool:
        return self.id != UNGROUPED


def is_work_tree(path: str) -> bool:
    """Cheap check when the list is shown (no git call): the folder exists and has
    a .git directory, or a .git file (linked worktree)."""
    folder = Path(path)
    return folder.is_dir() and (folder / ".git").exists()


def repository_candidates(folder: Path) -> list[Path]:
    """Open group (owner, 2026-12-08): the direct subfolders of `folder` with a .git
    folder or file, by name. One level only (a repository's own subfolders are never
    looked into); hidden folders and symbolic links are skipped (a link can lead
    anywhere). No git here: the caller checks each with git. OSError when `folder`
    cannot be read."""
    found = []
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
                continue
            if os.path.lexists(os.path.join(entry.path, ".git")):
                found.append(Path(entry.path))
    return sorted(found, key=lambda p: (p.name.casefold(), p.name))


def _link_fields(item: dict) -> tuple[bool, str | None, tuple[str, str] | None]:
    """Group mode settings of a stored group; anything malformed means "not linked"
    (a hand-edited file must never make gitcc act on several repositories)."""
    branch = item.get("branch")
    name, email = item.get("identity_name"), item.get("identity_email")
    identity = (name, email) if isinstance(name, str) and isinstance(email, str) and name and email else None
    branch = branch if isinstance(branch, str) and branch else None
    linked = item.get("linked") is True and branch is not None
    return linked, branch, identity


def _with_repos(group: Group, repos: tuple[str, ...]) -> Group:
    """The group with other repositories. A linked group that only loses projects
    stays linked while two or more are left: the others are still aligned (owner,
    2026-12-08: removing one must not mean linking again). One that gains a project
    is no longer linked: the new one was never checked (rule E)."""
    if repos == group.repos:
        return group
    keeps_link = group.linked and set(repos) <= set(group.repos) and len(repos) >= 2
    return replace(group, repos=repos, linked=keeps_link)


def _unlinked(before: Sequence[Group], after: Sequence[Group]) -> list[str]:
    """Names of the groups linked in `before` and no longer in `after`."""
    linked_after = {g.id for g in after if g.linked}
    return [g.name for g in before if g.linked and g.id not in linked_after]


def _normalize(path: str | Path) -> str:
    return str(Path(path).expanduser())


def _matches(path: str, query: str) -> bool:
    query = query.casefold()
    return query in Path(path).name.casefold() or query in path.casefold()


class RepoGroups:
    def __init__(self, settings):
        """`settings`: gitcc.settings.Settings (get / update)."""
        self._settings = settings

    # -- reading --------------------------------------------------------------

    def groups(self) -> list[Group]:
        """The stored groups, cleaned: malformed entries are skipped, and a repository
        listed in two groups stays only in the first."""
        raw = self._settings.get("repo_groups") or []
        seen_ids: set[str] = set()
        seen_repos: set[str] = set()
        groups = []
        for item in raw if isinstance(raw, list) else []:
            if not isinstance(item, dict):
                continue
            gid, name, color = item.get("id"), item.get("name"), item.get("color")
            repos = item.get("repos")
            if not (isinstance(gid, str) and gid and gid not in seen_ids and isinstance(name, str)):
                continue
            if not isinstance(color, str):
                color = config.FALLBACK_GROUP_COLOR
            paths = []
            for path in repos if isinstance(repos, list) else []:
                if isinstance(path, str) and path not in seen_repos:
                    seen_repos.add(path)
                    paths.append(path)
            seen_ids.add(gid)
            groups.append(Group(gid, name, color, tuple(paths), *_link_fields(item)))
        return groups

    def group(self, group_id: str) -> Group | None:
        return next((g for g in self.groups() if g.id == group_id), None)

    def group_of(self, path: str | Path) -> Group | None:
        path = _normalize(path)
        return next((g for g in self.groups() if path in g.repos), None)

    def known(self) -> list[str]:
        """Every known repository: grouped ones, then the others."""
        grouped = [p for g in self.groups() for p in g.repos]
        rest = [p for p in self._known_list() if p not in grouped]
        return grouped + rest

    def collapsed(self, section_id: str) -> bool:
        state = self._settings.get("group_collapsed")
        return bool(state.get(section_id)) if isinstance(state, dict) else False

    def unknown_colors(self, palette: dict[str, str]) -> list[config.Problem]:
        """Groups whose color is not in the palette (they are shown in slate)."""
        return [
            config.Problem(config.GROUP_PALETTE_KEY,
                           f'group "{g.name}" uses "{g.color}", which is not in the palette; '
                           f"shown as {config.FALLBACK_GROUP_COLOR}")
            for g in self.groups() if g.color not in palette
        ]

    def sections(
        self,
        query: str = "",
        exists: Callable[[str], bool] = is_work_tree,
    ) -> list[Section]:
        """Groups in their order, then Ungrouped. No Recent section (owner,
        2026-12-08: it only confused; every opened repository is known, so it is in
        its group or in Ungrouped). With a search `query`, only matching repositories
        are listed, sections without matches are left out, and nothing is collapsed.
        Without one, empty groups stay (so repositories can be added to them)."""
        query = query.strip()
        groups = self.groups()
        grouped = {p for g in groups for p in g.repos}
        ungrouped = [p for p in self._known_list() if p not in grouped]
        cache: dict[str, bool] = {}

        def entries(paths) -> tuple[RepoEntry, ...]:
            listed = [p for p in paths if not query or _matches(p, query)]
            for p in listed:
                if p not in cache:
                    cache[p] = not exists(p)
            return tuple(RepoEntry(p, cache[p]) for p in listed)

        result = []
        for sid, title, color, paths in (
            *((g.id, g.name, g.color, g.repos) for g in groups),
            (UNGROUPED, "Ungrouped", None, ungrouped),
        ):
            listed = entries(paths)
            if query and not listed:
                continue
            if not query and not paths and sid == UNGROUPED:
                continue
            collapsed = False if query else self.collapsed(sid)
            result.append(Section(sid, title, color, listed, len(paths), collapsed))
        return result

    # -- changing -------------------------------------------------------------

    def remember(self, path: str | Path) -> None:
        """A repository was opened, added or created: it is known from now on."""
        path = _normalize(path)
        known = self._known_list()
        if path not in known:
            self._save(known_repos=[*known, path])

    def new_group(self, name: str, color: str | None = None) -> Group:
        name = self._check_name(name)
        groups = self.groups()
        if color is None:
            palette = list(config.current().group_palette())
            used = {g.color for g in groups}
            color = next((c for c in palette if c not in used), palette[0] if palette else
                         config.FALLBACK_GROUP_COLOR)
        group = Group(uuid.uuid4().hex[:12], name, color, ())
        self._save_groups([*groups, group])
        return group

    def name_problem(self, name: str) -> str | None:
        """Why `name` cannot be a new group's name (empty, taken), or None."""
        try:
            self._check_name(name)
        except ValueError as exc:
            return str(exc)
        return None

    def free_name(self, name: str) -> str:
        """`name`, or "name 2", "name 3"… when taken (Open group: the folder's name)."""
        name = " ".join(name.split()) or "Group"
        candidate, n = name, 1
        while self.name_problem(candidate) is not None:
            n += 1
            candidate = f"{name} {n}"
        return candidate

    def new_group_with(self, name: str, paths: Sequence[str | Path]) -> Group:
        """Open group: a new group holding `paths`, each moved out of any other group
        (a linked group it leaves stays linked while two or more are left, as with
        move_repo)."""
        group = self.new_group(name)
        for path in paths:
            self.move_repo(path, group.id)
        return self.group(group.id) or group

    def rename(self, group_id: str, name: str) -> None:
        name = self._check_name(name, except_id=group_id)
        self._replace(group_id, lambda g: replace(g, name=name))

    def recolor(self, group_id: str, color: str) -> None:
        self._replace(group_id, lambda g: replace(g, color=color))

    def move_group(self, group_id: str, delta: int) -> None:
        """delta -1: up, +1: down. At either end nothing changes."""
        groups = self.groups()
        index = next((i for i, g in enumerate(groups) if g.id == group_id), None)
        if index is None or not 0 <= index + delta < len(groups):
            return
        groups.insert(index + delta, groups.pop(index))
        self._save_groups(groups)

    def delete_group(self, group_id: str) -> None:
        """The group's repositories become ungrouped; nothing on disk changes."""
        groups = self.groups()
        gone = next((g for g in groups if g.id == group_id), None)
        if gone is None:
            return
        known = self._known_list()
        known += [p for p in gone.repos if p not in known]
        self._save(repo_groups=self._dump([g for g in groups if g.id != group_id]),
                   known_repos=known)

    def move_repo(self, path: str | Path, group_id: str | None) -> list[str]:
        """Into `group_id` (out of any other group), or into no group (None).
        Returns the names of the groups that are no longer linked (the one joined,
        or the one left with fewer than two projects), for the message."""
        path = _normalize(path)
        before = self.groups()
        groups = []
        for g in before:
            repos = [p for p in g.repos if p != path]
            if g.id == group_id:
                repos.append(path)
            groups.append(_with_repos(g, tuple(repos)))
        if group_id is not None and not any(g.id == group_id for g in groups):
            raise ValueError("That group no longer exists.")
        known = self._known_list()
        self._save(repo_groups=self._dump(groups),
                   known_repos=known if path in known else [*known, path])
        return _unlinked(before, groups)

    def forget(self, path: str | Path) -> list[str]:
        """Remove from the list: out of its group, the known and the recent list.
        The folder is not touched. Returns the groups no longer linked (move_repo)."""
        path = _normalize(path)
        before = self.groups()
        groups = [_with_repos(g, tuple(p for p in g.repos if p != path)) for g in before]
        values: dict[str, Any] = {
            "repo_groups": self._dump(groups),
            "known_repos": [p for p in self._known_list() if p != path],
            "recent_repos": [p for p in self._settings.get("recent_repos") if p != path],
            snapshots.KEY: {p: s for p, s in self._snapshots().items() if p != path},
        }
        if self._settings.get("last_repo") == path:
            values["last_repo"] = None
        self._save(**values)
        return _unlinked(before, groups)

    def locate(self, old: str | Path, new: str | Path) -> None:
        """The repository moved: `new` takes the place of `old` in its group and in
        the lists. If `new` was known already, its old entries are dropped."""
        old, new = _normalize(old), _normalize(new)
        if old == new:
            return

        def swap(paths) -> list[str]:
            out = []
            for p in paths:
                p = new if p == old else p
                if p == new and new in out:
                    continue
                out.append(p)
            return out

        # The group of `old` wins; if `old` had none, `new` keeps its own group.
        target = self.group_of(old)
        groups = []
        for g in self.groups():
            repos = [p for p in g.repos if p != new or target is None or g.id == target.id]
            # The same repository at a new place: a linked group stays linked.
            groups.append(replace(g, repos=tuple(swap(repos))))
        stored = self._snapshots()
        if old in stored:
            stored[new] = stored.pop(old)
        self._save(repo_groups=self._dump(groups),
                   known_repos=swap(self._known_list()),
                   recent_repos=swap(self._settings.get("recent_repos")),
                   **{snapshots.KEY: stored})

    def link(self, group_id: str, branch: str, identity: tuple[str, str] | None) -> None:
        """Mark the group linked on `branch` (call only after every project was
        aligned on it, repo_set.align)."""
        self._replace(group_id, lambda g: replace(g, linked=True, branch=branch, identity=identity))

    def set_identity(self, group_id: str, identity: tuple[str, str]) -> None:
        """The identity every project of the group commits with (rule F, ✎ in the
        identity box in group mode). Stored here only: the caller writes it into each
        project's own configuration."""
        name, email = identity
        if not name.strip() or not email.strip():
            raise ValueError("A group identity needs a name and an email.")
        self._replace(group_id, lambda g: replace(g, identity=(name.strip(), email.strip())))

    def unlink(self, group_id: str) -> None:
        """Back to a plain group (a gitcc setting: nothing in the repositories)."""
        self._replace(group_id, lambda g: replace(g, linked=False))

    def set_collapsed(self, section_id: str, collapsed: bool) -> None:
        state = self._settings.get("group_collapsed")
        state = dict(state) if isinstance(state, dict) else {}
        if collapsed:
            state[section_id] = True
        else:
            state.pop(section_id, None)
        self._save(group_collapsed=state)

    # -- internals --------------------------------------------------------------

    def _known_list(self) -> list[str]:
        known = self._settings.get("known_repos")
        if not isinstance(known, list):
            # First start with groups: everything recent is known.
            known = list(self._settings.get("recent_repos") or [])
        return [p for p in known if isinstance(p, str)]

    def _snapshots(self) -> dict[str, Any]:
        """The stored badge snapshots, as stored (snapshots.py validates them)."""
        stored = self._settings.get(snapshots.KEY)
        return dict(stored) if isinstance(stored, dict) else {}

    def _check_name(self, name: str, except_id: str | None = None) -> str:
        name = " ".join(name.split())
        if not name:
            raise ValueError("Enter a name for the group.")
        if any(g.name.casefold() == name.casefold() and g.id != except_id for g in self.groups()):
            raise ValueError(f'There is already a group called "{name}".')
        return name

    def _replace(self, group_id: str, change: Callable[[Group], Group]) -> None:
        groups = self.groups()
        if not any(g.id == group_id for g in groups):
            raise ValueError("That group no longer exists.")
        self._save_groups([change(g) if g.id == group_id else g for g in groups])

    @staticmethod
    def _dump(groups: list[Group]) -> list[dict[str, Any]]:
        result = []
        for g in groups:
            item: dict[str, Any] = {"id": g.id, "name": g.name, "color": g.color, "repos": list(g.repos)}
            if g.linked:
                item["linked"] = True
            if g.branch:
                item["branch"] = g.branch
            if g.identity:
                item["identity_name"], item["identity_email"] = g.identity
            result.append(item)
        return result

    def _save_groups(self, groups: list[Group]) -> None:
        self._save(repo_groups=self._dump(groups))

    def _save(self, **values: Any) -> None:
        self._settings.update(**values)
