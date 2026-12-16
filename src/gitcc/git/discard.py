"""What "Discard changes…" will do to a file or folder. See CLAUDE.md §4.4.

Pure logic on status entries, so the confirmation can name exactly what happens:
- tracked changes go back to the last commit (`git restore --source=HEAD --staged
  --worktree`), exactly the files listed, never the folder: a file changed after
  the list was made stays as it is (security review 2026-12-14, H2);
- files added since the last commit (staged as new) are deleted by that restore,
  so they are listed separately;
- untracked files are only deleted if the user ticks the option
  (`git clean -f -- <files>`), never ignored files (no -x).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .models import FileChange


@dataclass
class DiscardPlan:
    restore_paths: list[str] = field(default_factory=list)  # the files git restore gets, one by one
    restored: list[str] = field(default_factory=list)  # files going back to HEAD
    deleted_new: list[str] = field(default_factory=list)  # added since HEAD: deleted
    untracked: list[str] = field(default_factory=list)  # deleted only if ticked

    @property
    def empty(self) -> bool:
        return not (self.restored or self.deleted_new or self.untracked)


def _inside(path: str, target: str, is_folder: bool) -> bool:
    if not is_folder:
        return path == target
    return not target or path.startswith(f"{target.rstrip('/')}/")


def plan_discard(changes: tuple[FileChange, ...] | list[FileChange], target: str,
                 is_folder: bool) -> DiscardPlan:
    """`target`: the file, or the folder ("" = the whole repository)."""
    plan = DiscardPlan()
    extra_paths: list[str] = []
    for change in changes:
        if change.kind == "ignored" or not _inside(change.path, target, is_folder):
            continue
        if change.is_untracked:
            plan.untracked.append(change.path)
        elif change.index == "A":
            plan.deleted_new.append(change.path)
        else:
            plan.restored.append(change.path)
            # A rename's old path is outside the selection only by name: restore
            # it too, or its deletion would stay behind.
            if change.orig_path and not _inside(change.orig_path, target, is_folder):
                extra_paths.append(change.orig_path)
    if plan.restored or plan.deleted_new:
        plan.restore_paths = [*plan.restored, *plan.deleted_new, *extra_paths]
    return plan


def restore_args(pathspec_file: str) -> list[str]:
    """`git restore` of the files listed NUL-separated in `pathspec_file` (any name
    survives, no argv length limit; GIT_LITERAL_PATHSPECS: no magic)."""
    return ["restore", "--source=HEAD", "--staged", "--worktree", f"--pathspec-from-file={pathspec_file}",
            "--pathspec-file-nul"]


def clean_args(files: list[str]) -> list[str]:
    """Only the listed files: -f without -d/-x never touches folders or ignored files."""
    return ["clean", "-f", "--", *files]
