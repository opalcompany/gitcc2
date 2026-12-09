"""App-managed state in settings.json, in gitcc's data folder (datadir.py). See
CLAUDE.md §6, §4.10.

Only what the app remembers by itself (window, console height, recent
repositories, groups, trust); user preferences are in config.toml (config.py).

Small JSON file, written atomically (temp file + rename). Unknown keys are kept, so
newer versions of the app do not lose data written by older ones and vice versa;
only the keys gitcc itself no longer uses (_OBSOLETE) are dropped.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from gitcc import config, datadir

DEFAULTS: dict[str, Any] = {
    "recent_repos": [],
    "last_repo": None,
    # Default window (milestone 22, D4); widgets/layout.fit_window reduces it on a
    # small monitor.
    "window_width": 1280,
    "window_height": 860,
    "sidebar_shown": True,
    "console_height": 220,
    # Repository groups (groups.py): list of {"id", "name", "color", "repos"}, and
    # section id -> True for collapsed sections. "known_repos" has no default: when
    # missing, groups.py starts from the recent list.
    "repo_groups": [],
    "group_collapsed": {},
    # repo path -> fingerprint of the programs its own configuration names, as the
    # user reviewed and trusted them (git/trust.py, CLAUDE.md §3).
    "trusted_repos": {},
    # repo path -> hooks fingerprint for which the user turned the repository's
    # hooks on (git/trust.py, CLAUDE.md §3 "Hooks"); hooks are off everywhere else.
    "hooks_enabled": {},
    # https off unless the user turned it on (git/urls.py, CLAUDE.md §3).
    "allow_https": False,
    # repo path -> remote name -> the push URLs (redacted) of the last push from gitcc:
    # a new one is confirmed before pushing (push_plan.new_destinations).
    "known_push_urls": {},
    # repo path -> counts gitcc saw when it was last open, for the sidebar badges
    # (snapshots.py): numbers and a time only.
    "repo_snapshots": {},
}

# Kept by older versions, no longer used (owner, 2026-12-08: folders always start
# collapsed, the console always starts open): dropped when the file is read, so the
# folder names inside the user's repositories do not stay in settings.json.
_OBSOLETE = ("expanded_folders", "console_expanded")


class Settings:
    def __init__(self, path: Path | None = None):
        self.path = path or datadir.path("settings.json")
        self._data: dict[str, Any] = dict(DEFAULTS)
        self.save_error: str | None = None
        self.load()

    def load(self) -> None:
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self._data.update({k: v for k, v in loaded.items() if k not in _OBSOLETE})
        except (FileNotFoundError, ValueError):
            pass

    def save(self) -> None:
        # The folder is the user's only (the file is 0600 already: mkstemp): it lists
        # the user's repositories and folder names inside them.
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".settings-")
        except OSError as exc:
            # The data folder cannot be written (e.g. a read-only copy of gitcc):
            # keep working, the console bar shows it (main.py, window.py).
            self.save_error = str(exc)
            return
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self._data, fh, indent=2, ensure_ascii=False)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def get(self, key: str) -> Any:
        return self._data.get(key, DEFAULTS.get(key))

    def set(self, key: str, value: Any) -> None:
        self._data[key] = value
        self.save()

    def update(self, save: bool = True, **values: Any) -> None:
        """Set several values; with save=False they are written on the next save()."""
        self._data.update(values)
        if save:
            self.save()

    # -- recent repositories ------------------------------------------------

    def add_recent(self, path: Path) -> None:
        entry = str(path)
        recent = [p for p in self.get("recent_repos") if p != entry]
        recent.insert(0, entry)
        self._data["recent_repos"] = recent[:config.current()["repositories.recent_max"]]
        self._data["last_repo"] = entry
        self.save()

    # -- trusted repository programs ----------------------------------------

    def _mapping(self, key: str) -> dict[str, Any]:
        value = self.get(key)
        return dict(value) if isinstance(value, dict) else {}

    def _fingerprint(self, key: str, path: Path) -> str | None:
        value = self._mapping(key).get(str(path))
        return value if isinstance(value, str) else None

    def _set_fingerprint(self, key: str, path: Path, fingerprint: str | None) -> None:
        values = self._mapping(key)
        if fingerprint:
            values[str(path)] = fingerprint
        else:
            values.pop(str(path), None)
        self.set(key, values)

    def trusted_fingerprint(self, path: Path) -> str | None:
        return self._fingerprint("trusted_repos", path)

    def set_trusted(self, path: Path, fingerprint: str | None) -> None:
        self._set_fingerprint("trusted_repos", path, fingerprint)

    def enabled_hooks(self, path: Path) -> str | None:
        """The hooks fingerprint for which hooks are on in `path`, or None (off)."""
        return self._fingerprint("hooks_enabled", path)

    def set_enabled_hooks(self, path: Path, fingerprint: str | None) -> None:
        self._set_fingerprint("hooks_enabled", path, fingerprint)

    # -- push destinations seen --------------------------------------------

    def known_push_urls(self, path: Path, remote: str) -> list[str] | None:
        """The push URLs of the last push from gitcc to `remote`, or None."""
        value = self._mapping("known_push_urls").get(str(path))
        urls = value.get(remote) if isinstance(value, dict) else None
        return [u for u in urls if isinstance(u, str)] if isinstance(urls, list) else None

    def set_known_push_urls(self, path: Path, remote: str, urls: tuple[str, ...]) -> None:
        known = self._mapping("known_push_urls")
        per_repo = known.get(str(path))
        per_repo = dict(per_repo) if isinstance(per_repo, dict) else {}
        per_repo[remote] = list(urls)
        known[str(path)] = per_repo
        self.set("known_push_urls", known)

    def remove_recent(self, path: Path) -> None:
        entry = str(path)
        self._data["recent_repos"] = [p for p in self.get("recent_repos") if p != entry]
        if self._data.get("last_repo") == entry:
            self._data["last_repo"] = None
        self.save()