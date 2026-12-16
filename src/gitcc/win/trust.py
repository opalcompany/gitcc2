"""Programs of the repository's own configuration, Hooks and LFS, https: what is off
until the user turns it on (CLAUDE.md §3). Moved verbatim from window.py
(refactoring R4)."""

from __future__ import annotations

from gi.repository import Adw

from gitcc.git import urls
from gitcc.git.repo import Repo
from gitcc.widgets import dialogs


class TrustMixin:
    """Uses: repo, settings, toast, _update_switches."""

    def _apply_saved_trust(self, repo: Repo) -> None:
        """What the user trusted for this repository (its programs) and turned on (its
        hooks and LFS), from settings.json (CLAUDE.md §3). Every way of opening a
        repository goes through here; without it nothing is trusted."""
        repo.trusted_fingerprint = self.settings.trusted_fingerprint(repo.root)
        repo.enabled_hooks = self.settings.enabled_hooks(repo.root)

    def _on_trust_banner(self) -> None:
        """Review… when the programs are known; Retry when the configuration could not
        be read (a refresh reads it again, and stays fail-closed if it still fails)."""
        if self.repo is None:
            return
        if self.repo.programs.known:
            self._review_programs()
        else:
            self.repo.request_refresh()

    def _review_programs(self) -> None:
        """Show exactly what the repository's own configuration would run; trusting
        stores a fingerprint of exactly these settings (git/trust.py)."""
        repo = self.repo
        if repo is None or repo.programs_trusted or not repo.programs.known:
            return
        programs = repo.programs
        why = ("If someone else prepared this folder, these programs could read your files "
               "and send them anywhere: Git runs them by itself, on every status, commit, "
               "fetch or push. Trust them only if you set them up yourself (for example Git "
               "LFS). If they change, gitcc asks again.")
        if programs.network_blockers:
            why += ("\n\n“blocks network”: certificate authorities and proxies for https and "
                    "remote helpers have no harmless replacement, so fetch, pull and push are "
                    "refused while they are not trusted.")
        if programs.unknown:
            why += ("\n\n“unknown”: gitcc does not know these settings; it cannot turn them off, "
                    "so it refuses every action (staging, commit, switch, fetch, push…) until "
                    "you trust them.")
        if programs.worktree_programs:
            why += ("\n\n“runs a file of the work tree”: gitcc asks again when a setting changes, "
                    "not when the file it runs changes. That file belongs to the branch: a pull, "
                    "merge or switch can replace it, and Git runs the new version unasked. "
                    "Trusting it means trusting everyone who can push to this repository.")
        why += "\n\nHooks and LFS are a separate choice: “Hooks and LFS” in the console bar."
        in_tree = None
        if programs.worktree_sources:
            in_tree = dialogs.stack(
                dialogs.note("Some of these are files of the work tree, which every branch, pull or "
                             "merge can change; Git uses the new version in that same command, "
                             "before gitcc can ask again:", warning=True),
                dialogs.item_list(list(programs.worktree_sources)))
        def trust() -> None:
            if self.repo is repo:
                self.settings.set_trusted(repo.root, programs.fingerprint)
                repo.trusted_fingerprint = programs.fingerprint
                repo.request_refresh()

        dialogs.confirm(
            self, "Programs of this repository",
            ("The configuration inside this repository names programs Git would run by "
             "itself. gitcc keeps them off until you trust them."),
            ("trust", "Trust and run them"), trust,
            dialogs.item_list(programs.describe()), in_tree, dialogs.explanation(why),
            cancel_label="Keep them off")

    def _review_hooks(self) -> None:
        """Hooks are off in every repository unless turned on here, for exactly the
        hooks (and Git LFS servers) listed (git/trust.py, CLAUDE.md §3 "Hooks")."""
        repo = self.repo
        if repo is None:
            return
        programs = repo.programs
        if not repo.programs_trusted:
            self.toast("Review the programs of this repository first (banner above): "
                       "while they are off, hooks stay off too.")
            return
        found = programs.describe_hooks()
        listing = (dialogs.item_list(found) if found else
                   dialogs.note("This repository has no hooks of its own (your global hooks would run)."))
        in_tree = None
        if programs.worktree_sources:
            in_tree = dialogs.note(
                "The hooks or files they read are in the work tree. Every pull, merge or branch "
                "switch can change them, and Git runs the new version in that same command, "
                "before gitcc notices: turning hooks on here means trusting everyone who can "
                "push to this repository.", warning=True)
        def switch(response: str) -> None:
            if self.repo is not repo:
                return
            fingerprint = programs.hooks_fingerprint if response == "on" else None
            self.settings.set_enabled_hooks(repo.root, fingerprint)
            repo.enabled_hooks = fingerprint
            self._update_switches()
            repo.request_refresh()
            self.toast("Hooks and LFS are on in this repository" if fingerprint
                       else "Hooks and LFS are off in this repository")

        if repo.hooks_enabled:
            dialogs.confirm(
                self, "Hooks and LFS are on",
                ("Git runs these hooks on commit, push, pull and branch switches, and Git "
                 "LFS downloads and uploads its files. If they change, gitcc turns them "
                 "off and tells you."),
                ("off", "Turn them off"), lambda: switch("off"), listing, in_tree,
                appearance=Adw.ResponseAppearance.SUGGESTED, cancel_label="Keep them on")
        else:
            dialogs.confirm(
                self, "Hooks and LFS are off",
                ("gitcc runs no Git hook and no Git LFS transfer unless you turn them on "
                 "for this repository. Turn them on only for hooks and servers you know."),
                ("on", "Turn them on"), lambda: switch("on"), listing, in_tree, dialogs.explanation(
                    "Commits, pushes and pulls run without hooks, also without your global hooks. Git "
                    "LFS stays off the network: no upload, and checkouts get its small pointer files "
                    "instead of the content. A hook is a program: it can read your files and send "
                    "them anywhere; Git LFS sends file contents to its own server. If they change, "
                    "gitcc turns them off again and tells you."),
                cancel_label="Keep them off")

    def _review_https(self) -> None:
        """https is off unless turned on here, for every repository (git/urls.py,
        CLAUDE.md §3 protocol whitelist)."""
        def switch(on: bool) -> None:
            self.settings.set("allow_https", on)
            urls.set_https_allowed(on)
            self._update_switches()
            if self.repo:
                self.repo.request_refresh()  # Fetch / Pull / Push buttons follow
            self.toast("https is allowed" if on else "https is off: SSH and local folders only")

        if urls.https_allowed():
            dialogs.confirm(
                self, "https is on",
                ("Remotes with https:// URLs can be fetched, pulled, pushed and cloned. "
                 "Turning it off leaves SSH and local folders only."),
                ("off", "Turn https off"), lambda: switch(False),
                appearance=Adw.ResponseAppearance.SUGGESTED, cancel_label="Keep it on")
        else:
            dialogs.confirm(
                self, "https is off",
                ("gitcc connects with SSH keys and to local folders only. https brings "
                 "certificate authorities, proxies, redirects and passwords or tokens "
                 "into play, which SSH keys do not need: GitHub, GitLab and Bitbucket all "
                 "offer SSH URLs (git@github.com:owner/repo.git).\n\n"
                 "Turn https on only if a remote has no SSH access. It applies to every "
                 "repository; the checks on certificates and proxies set by a "
                 "repository's own configuration stay."),
                ("on", "Allow https"), lambda: switch(True), cancel_label="Keep it off")
