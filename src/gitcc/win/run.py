"""Running the window's actions and saying how they ended: one action at a time
(CLAUDE.md §4.10, widgets/action_gate.py), the strip and the spinner, errors in plain
words or with Details, lock files, toasts; the command history of each action.
Moved verbatim from window.py (refactoring R4)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from pathlib import Path

from gi.repository import Adw, GLib

from gitcc import config
from gitcc.diagnostics import report_unexpected
from gitcc.git.group_repo import GroupUndoneError
from gitcc.git.history import CommandHistory, project_history_path
from gitcc.git.models import Category, CommandRecord
from gitcc.git.runner import GitError
from gitcc.widgets import background, dialogs, summaries
from gitcc.widgets.action_gate import SETTLE_MAX_S, SHOW_AFTER_MS, WAIT_TEXT, ActionKind


class RunMixin:
    """Uses: repo, _toasts, _console, _gate, _busy_timer, _busy_shown, _staging_tail,
    _outcome, _owner_pages, _running_actions, _spinner, _strip, _group, _group_repos,
    _history, _global_history, _push_page, _group_push_page, _branches_page,
    _commit_target, _group_dropdowns_back, _show_group_undone, _append_history."""

    # =========================================================================
    # Console, history
    # =========================================================================

    def _on_command_started(self, _runner, record: CommandRecord) -> None:
        if record.category is Category.ACTION:
            self._running_actions += 1
            self._update_spinner()

    def _update_spinner(self) -> None:
        # The whole action while the strip shows it (no flicker between its
        # commands); else any git action (e.g. a clone on the Init page).
        busy = self._busy_shown or self._running_actions > 0
        self._spinner.set_visible(busy)
        self._spinner.set_spinning(busy)

    def _on_command_finished(self, _runner, record: CommandRecord) -> None:
        # Only actions are persisted: queries run on every refresh and would push
        # the user's real commands out of the history.
        if record.category is Category.ACTION:
            self._running_actions = max(0, self._running_actions - 1)
            self._update_spinner()
            # The open repository's history; a group project's own history for commands
            # run in it (group mode); else (Init page) the global history.
            cwd = Path(record.cwd)
            if self.repo is not None and cwd.is_relative_to(self.repo.root):
                history = self._history
            else:
                project = next((r for root, r in self._group_repos.items() if cwd.is_relative_to(root)), None)
                history = (CommandHistory(project_history_path(project.git_common_dir)) if project
                           else self._global_history)
            self._append_history(history, [record])

    # =========================================================================
    # Helpers
    # =========================================================================

    def toast(self, message: str, button: str | None = None, action: str | None = None,
              on_click: Callable[[], object] | None = None, timeout: int | None = None) -> None:
        """A result, said in a toast (the text is never markup). With `button`: it
        stays 10 s and its button runs the window action `action` ("win.page::workspace"
        with a target) or `on_click`."""
        toast = Adw.Toast(title=GLib.markup_escape_text(message), timeout=timeout or (10 if button else 5))
        if button:
            toast.set_button_label(button)
            if action:
                toast.set_detailed_action_name(action)
            if on_click is not None:
                toast.connect("button-clicked", lambda *_: on_click())
        self._toasts.add_toast(toast)

    def _show_error(self, title: str, explanation: str | None, git_message: str) -> None:
        """A git error in full, with "Show in console" (dialogs.git_error)."""
        dialogs.git_error(self, title, explanation, git_message,
                          on_console=lambda: self._console.set_property("expanded", True))

    def _report_git_error(self, exc: GitError) -> None:
        """A git error from a page that runs its own tasks (Init): shown as every other
        one, with plain words at once or a toast with Details."""
        title = summaries.failure_title(exc.result.argv)
        if exc.explanation:
            self._show_error(title, exc.explanation, str(exc))
        else:
            self._toast_error(title, None, str(exc))

    def _toast_error(self, title: str, explanation: str | None, git_message: str) -> None:
        """A failure without plain words for it: a toast that names the action, with
        Details for git's whole message (instead of 5 seconds of its first line)."""
        self.toast(title, "Details", on_click=lambda: self._show_error(title, explanation, git_message), timeout=8)

    def _run(self, work, kind: ActionKind = ActionKind.ACTION, then: Callable[[], None] | None = None) -> None:
        """Run a coroutine from a signal handler; report its errors.

        `work` is a coroutine, or a function returning one: then a lock error
        offers "Retry", which runs it again. `then`: called after the action ended,
        only if it returned a true value (M33: the merge window's "Then…" ticks).
        One action at a time (owner,
        2026-12-09; widgets/action_gate.py): while one runs, another is refused
        with a toast (never queued: it could act on a state the user has not
        seen); ticks (`STAGING`) run one after the other.
        """
        if not self._gate.may_start(kind):
            if not callable(work):
                work.close()  # never started: no "never awaited" warning
            self._release_refused_pages()
            self.toast(WAIT_TEXT)
            if (target := self._commit_target()) is not None:
                target.request_refresh()  # ticks and dropdowns go back to how things are
            if self._group is not None:
                self._group_dropdowns_back()
            return
        retry = work if callable(work) else None
        if not self._gate.busy:
            self._owner_pages = {name for name, busy, _release in self._waiting_pages() if busy}
        self._gate.start(kind)
        self._busy_changed()
        task = background.start(self._whole_action(work() if retry else work, kind))  # held until done
        task.add_done_callback(lambda t: self._task_done(t, retry, kind, then))

    def _waiting_pages(self) -> tuple:
        """(name, busy, release) of the pages that turn themselves busy on a click and
        wait for the window to release them (Push, group Push, Branches, group
        Branches)."""
        branches = self._branches_page
        return (("push", self._push_page.busy, lambda: self._push_page.set_busy(False)),
                ("group push", self._group_push_page.busy, lambda: self._group_push_page.set_busy(False)),
                ("branches", branches.busy, lambda: branches.set_busy(False)),
                ("group branches", branches.group_busy, lambda: branches.set_group_busy(False)))

    def _release_refused_pages(self) -> None:
        """A refused click must not leave its page waiting: release the pages that
        turned busy after the running action began (its own page stays as it is)."""
        for name, busy, release in self._waiting_pages():
            if busy and name not in self._owner_pages:
                release()

    async def _whole_action(self, coro, kind: ActionKind):
        """The action, then the refreshes it asked for: it ends when the pages show
        its result. Ticks wait for the tick before them (one `git add` at a time)."""
        try:
            if kind is ActionKind.STAGING:
                before, mine = self._staging_tail, asyncio.get_running_loop().create_future()
                self._staging_tail = mine
                try:
                    if before is not None:
                        await asyncio.wait({before})
                    return await coro
                finally:
                    mine.set_result(None)
                    if self._staging_tail is mine:
                        self._staging_tail = None
            return await coro
        finally:
            if kind is not ActionKind.QUIET:
                await self._settled()

    async def _settled(self) -> None:
        """Every refresh of the open repository, the group and its projects done; at
        most SETTLE_MAX_S, so refreshes that keep asking for more can never leave
        gitcc refusing every click."""
        async def every() -> None:
            targets = [t for t in (self.repo, self._group, *self._group_repos.values()) if t is not None]
            for target in dict.fromkeys(targets):  # once each, in order
                await target.settled()
        try:
            await asyncio.wait_for(every(), SETTLE_MAX_S)
        except TimeoutError:
            pass  # the refreshes go on; the pages follow when they end

    def _busy_changed(self) -> None:
        """The strip's band and the spinner after SHOW_AFTER_MS of work (quick
        actions do not flicker); stopped as soon as nothing runs."""
        if self._gate.busy:
            if not self._busy_shown and not self._busy_timer:
                self._busy_timer = GLib.timeout_add(SHOW_AFTER_MS, self._show_busy)
            return
        if self._busy_timer:
            GLib.source_remove(self._busy_timer)
            self._busy_timer = 0
        if self._busy_shown:
            self._busy_shown = False
            self._strip.stop_band()
            self._update_spinner()

    def _show_busy(self) -> bool:
        self._busy_timer = 0
        if self._gate.busy:
            self._busy_shown = True
            self._strip.start_band()
            self._update_spinner()
        return GLib.SOURCE_REMOVE

    def _mark_outcome(self, outcome: str) -> None:
        """For actions that report their own failure ("Nothing was pushed") or that
        reached the remote: "failed" or "pushed" (the strip's end, _end_action)."""
        self._outcome = outcome

    def _end_action(self, kind: ActionKind, failed: bool) -> None:
        """The gate counts the action out; the strip says how it ended: a flash in
        the warning color on failure, a sweep after a band that was shown or after
        a push (in the remote's color)."""
        shown = self._busy_shown
        self._gate.finish(kind)
        self._busy_changed()
        if kind is ActionKind.QUIET:
            return  # gitcc's own checks: their problems are reported where they occur
        if kind is ActionKind.STAGING:
            if failed:
                self._strip.fail()
            return
        outcome, self._outcome = self._outcome, None
        if failed or outcome == "failed":
            self._strip.fail()
        elif outcome == "pushed":
            self._strip.arrive(toward_remote=True)
        elif shown and not self._gate.busy:
            self._strip.arrive()

    def _task_done(self, task: asyncio.Future, retry=None, kind: ActionKind = ActionKind.ACTION,
                   then: Callable[[], None] | None = None) -> None:
        failed = task.cancelled() or task.exception() is not None
        self._end_action(kind, failed)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is None:
            # M33: what was ticked to follow ("Then open the Push page", "Then
            # delete <source>…"), only when the action says it fully succeeded,
            # once the gate is free (a dialog of its own may start another action).
            if then is not None and task.result():
                then()
            return
        if isinstance(exc, GitError):
            title = summaries.failure_title(exc.result.argv)
            if exc.is_lock_error:
                self._show_lock_error(exc, retry)
            elif exc.explanation:
                # Plain words exist: the user has to act on it, show it at once.
                self._show_error(title, exc.explanation, str(exc))
            else:
                self._toast_error(title, None, str(exc))
        elif isinstance(exc, GroupUndoneError):
            self._show_group_undone(exc)  # a group action undone: say where and what
        elif isinstance(exc, ValueError):
            # Validation messages are written for the user; one naming several
            # projects, or a long one, in a dialog (audit M10: a toast cuts it).
            parts = summaries.refusal_dialog(str(exc))
            if parts is None:
                self.toast(str(exc))
            else:
                heading, body, items = parts
                dialogs.inform(self, heading, body, dialogs.item_list(items, monospace=False) if items else None)
        else:
            report_unexpected(exc)
            self.toast(f"Unexpected error: {exc}")

    def _show_lock_error(self, exc: GitError, retry) -> None:
        """CLAUDE.md §4.10: explain, offer Retry, never delete the lock file. An old
        lock (> safety.stale_lock_minutes) is probably left over from a crash: show
        where it is."""
        body = "Another Git process is using this repository. Wait for it to finish, then retry."
        path = exc.lock_path
        if path:
            try:
                age = time.time() - Path(path).stat().st_mtime
            except OSError:
                age = 0
            if age > config.current()["safety.stale_lock_minutes"] * 60:
                body += (f"\n\nThe lock file {path} is {int(age // 60)} minutes old. If no Git "
                         "process is running (also check terminals and editors), it was left "
                         "behind by a crash and you can delete it yourself.")
        if retry is None:
            dialogs.inform(self, "Repository is busy", body)
        else:
            dialogs.confirm(self, "Repository is busy", body, ("retry", "Retry"), lambda: self._run(retry),
                            appearance=Adw.ResponseAppearance.SUGGESTED, default_action=True,
                            cancel_label="Close")
