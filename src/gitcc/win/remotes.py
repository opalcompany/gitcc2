"""Remotes and identity (CLAUDE.md §4.3): add and remove a remote, the repository's
own name and email, the linked group's identity (rule F). Moved verbatim from
window.py (refactoring R4); milestones 29–30 put the remote chip's actions here."""

from __future__ import annotations

from gi.repository import Adw

from gitcc.git.group_repo import GroupRepo
from gitcc.git.init_ops import (
    check_identity,
    check_remote_name,
    check_remote_url,
    normalize_remote_url,
    suggest_remote_name,
)
from gitcc.git.repo import Repo
from gitcc.git.runner import GitError, redact
from gitcc.widgets import dialogs, summaries


class RemotesMixin:
    """Uses: repo, toast, _run, _group, _groups, _groups_ui, _linked_group."""

    def _confirm_remove_remote(self, name: str) -> None:
        """Remove a remote from the open repository, after a confirmation that says
        what goes away and what stays (CLAUDE.md §3)."""
        state = self.repo.state if self.repo else None
        remote = state.remote(name) if state else None
        if remote is None:
            return
        branches = [b.name for b in state.remote_branches if b.remote == name]
        tracking = [b.name for b in state.local_branches if b.upstream and b.upstream.startswith(f"{name}/")]
        # Credentials in a URL are never shown (CLAUDE.md §3): redacted here too.
        where = redact(remote.fetch_url) if remote.fetch_url else "(no URL)"
        def remove() -> None:
            if self.repo:
                repo = self.repo
                self._run(lambda: self._remove_remote(repo, name))

        dialogs.confirm(
            self, f"Remove remote {name}?",
            (f"This removes the remote {name} from {self.repo.name} (git remote remove {name}). "
             f"Not touched: the repository at {where} and its files, and your local branches "
             "and commits. You can add the remote again later."),
            ("remove", f"Remove {name}"), remove,
            dialogs.titled_list(f"Its remote branches, removed · {len(branches)}", branches) if branches else None,
            dialogs.titled_list(f"Branches that lose their upstream · {len(tracking)}", tracking)
            if tracking else None)

    async def _remove_remote(self, repo: Repo, name: str) -> None:
        await repo.remove_remote(name)
        self.toast(f"Removed remote {name}")

    def _on_add_remote_requested(self, *_args) -> None:
        """No remote configured (CLAUDE.md §4.10): ask for name and URL."""
        if not self.repo:
            return
        existing = {r.name for r in self.repo.state.remotes} if self.repo.state else set()

        def check(texts: list[str]) -> str | None:
            remote_name, url = texts[0].strip(), texts[1]
            return (check_remote_name(remote_name)
                    or (f"A remote named {remote_name} already exists." if remote_name in existing else None)
                    or (check_remote_url(url) if url.strip() else "Enter the URL."))

        def add(_response: str, texts: list[str]) -> None:
            if self.repo:
                remote_name, remote_url = texts[0].strip(), normalize_remote_url(texts[1])
                self._run(lambda: self.repo.add_remote(remote_name, remote_url))

        dialogs.form(self, "Add remote", "Where this repository fetches from and pushes to.",
                     [("Remote name", suggest_remote_name(existing)), ("URL", "")], check,
                     [("add", "Add remote", Adw.ResponseAppearance.SUGGESTED)], add, checked="add")

    def _edit_identity(self) -> None:
        """Name and email for this repository only (CLAUDE.md §4.3): written with
        `git config --local`, never into the global configuration. In group mode:
        the group's identity, for every project (rule F)."""
        if self._group is not None:
            self._edit_group_identity(self._group)
            return
        repo = self.repo
        if repo is None or repo.state is None:
            return
        identity = repo.state.identity
        own = any(v is not None and v.scope in ("local", "worktree") for v in (identity.name, identity.email))
        # "Use global identity": back to the global (or system) identity, or none.
        actions = [("clear", "Use global identity", Adw.ResponseAppearance.DEFAULT)] if own else []
        actions.append(("save", "Save", Adw.ResponseAppearance.SUGGESTED))

        async def save(new_name: str, new_email: str) -> None:
            await repo.set_identity(new_name, new_email)
            self.toast(f"{repo.name}: commits now by {new_name.strip()} <{new_email.strip()}>")

        async def clear() -> None:
            await repo.clear_identity()
            self.toast(f"{repo.name}: the global identity applies again")

        def chosen(response: str, texts: list[str]) -> None:
            if self.repo is not repo:
                return
            if response == "save":
                self._run(lambda: save(*texts))
            else:
                self._run(clear)

        dialogs.form(
            self, f"Identity for {repo.name}",
            ("The author of the commits you make in this repository. Saved in this "
             "repository only (.git/config): your global Git configuration does not "
             "change, and commits already made keep their author."),
            [("Name", identity.name.value if identity.name else ""),
             ("Email", identity.email.value if identity.email else "")],
            lambda texts: check_identity(*texts), actions, chosen, checked="save", default="save")

    def _edit_group_identity(self, facade: GroupRepo) -> None:
        """Rule F: one identity for the linked group, stored with the group and written
        into each project's own configuration (`--local`), never the global one."""
        group = self._linked_group()
        if group is None:
            return
        current_name, current_email = group.identity or ("", "")

        def save(_response: str, texts: list[str]) -> None:
            if self._group is facade:
                chosen = (texts[0].strip(), texts[1].strip())
                self._run(lambda: self._save_group_identity(group.id, facade, chosen))

        dialogs.form(
            self, f"Identity for {group.name}",
            ("The author of the commits you make in this group. Saved in each of its "
             "projects (their own .git/config): your global Git configuration does not "
             "change, and commits already made keep their author."),
            [("Name", current_name), ("Email", current_email)], lambda texts: check_identity(*texts),
            [("save", "Save for every project", Adw.ResponseAppearance.SUGGESTED)], save,
            dialogs.titled_list(f"Projects · {len(facade.members)}", [m.label for m in facade.members],
                                monospace=False),
            checked="save", default="save")

    async def _save_group_identity(self, group_id: str, facade: GroupRepo, identity: tuple[str, str]) -> None:
        problem = check_identity(*identity)
        if problem:
            raise ValueError(problem)
        self._groups.set_identity(group_id, identity)
        self._groups_ui.changed()  # _sync_group_mode gives the facade the new identity
        missed = []
        for member in facade.members:
            try:
                await member.repo.set_identity(*identity)
            except (GitError, ValueError):
                missed.append(member.label)
        facade.request_refresh()
        name, email = identity
        if missed:
            # Written again before the next group commit, after the usual warning (F).
            self.toast(f"{facade.name}: commits now by {name} <{email}>; not yet written in "
                       f"{summaries.join_names(missed)}")
        else:
            self.toast(f"{facade.name}: commits now by {name} <{email}> in every project")
