"""Where a repository's pipelines are kept (M37): `<data>/pipelines/<name>-<key>.json`,
one file per repository (not shared: owner, 2026-12-21, "to reuse a pipeline in
another project I rebuild it"), private like the histories (folder 0700, file
0600, written through a temporary file and renamed: a crash never leaves half a
file). Saved: each pipeline's name, its blocks (actions, ways, branch and remote
names, the commit messages written in the steps: owner, 2026-12-22, one line per
item) and, while started, its run (the ids noted for Undo), so the lock survives
closing gitcc. Never URLs, never gitcc's default messages (made again by each
dry run).

Reading is tolerant but never silent: a pipeline that cannot be read whole is
left out and named in `problems` (a block dropped quietly would change what a
pipeline does); the file is rewritten only by a save.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from gitcc import datadir

from .pipelines import Action, Block, Noted, Pipeline, Run, Way

VERSION = 1
MAX_NAME = 80
MAX_BYTES = 1024 * 1024  # far more than any pipeline: a bigger file is not ours


def store_path(git_common_dir: Path) -> Path:
    return datadir.repository_file(datadir.PIPELINES_FOLDER, git_common_dir, ".json")


def name_problem(name: str, taken: Sequence[str] = ()) -> str | None:
    """A pipeline's name: not empty, one line, at most MAX_NAME characters, not the
    name of another pipeline of the repository."""
    if not name.strip():
        return "Give the pipeline a name."
    if any(ord(c) < 32 or c == "\x7f" for c in name):
        return "A name is one line, without control characters."
    if len(name) > MAX_NAME:
        return f"At most {MAX_NAME} characters."
    if name.strip() in (t.strip() for t in taken):
        return f"There is already a pipeline called \"{name.strip()}\"."
    return None


# -- to and from JSON ------------------------------------------------------------

def _block_to_dict(block: Block) -> dict[str, Any]:
    data: dict[str, Any] = {"action": block.action.value}
    if block.way is not None:
        data["way"] = block.way.value
    for key in ("source", "target", "remote", "remote_branch"):
        if getattr(block, key):
            data[key] = getattr(block, key)
    for key in ("switch", "with_remote"):
        if getattr(block, key):
            data[key] = True
    if block.message:
        # One line of text per item (owner, 2026-12-22: readable by a person too).
        data["message"] = block.message.split("\n")
    return data


def _message(data: dict[str, Any]) -> str:
    value = data.get("message", [])
    if isinstance(value, str):
        return value
    if not (isinstance(value, list) and all(isinstance(line, str) for line in value)):
        raise ValueError("message is not a list of lines")
    return "\n".join(value)


def _ids(pairs: tuple[tuple[str, str | None], ...]) -> list[list[str | None]]:
    return [[branch, oid] for branch, oid in pairs]


def _noted_to_dict(noted: Noted) -> dict[str, Any]:
    data: dict[str, Any] = {"before": _ids(noted.before), "after": _ids(noted.after), "on": noted.on}
    if noted.source_tip:
        data["source_tip"] = noted.source_tip
    return data


def to_dict(p: Pipeline) -> dict[str, Any]:
    data: dict[str, Any] = {"name": p.name, "blocks": [_block_to_dict(b) for b in p.blocks]}
    if p.run is not None:
        run: dict[str, Any] = {"done": [_noted_to_dict(n) for n in p.run.done]}
        if p.run.waiting is not None:
            run["waiting"] = _noted_to_dict(p.run.waiting)
        if p.run.start is not None:
            run["start"] = _noted_to_dict(p.run.start)  # the restore point
        data["run"] = run
    return data


def _text(data: dict[str, Any], key: str) -> str:
    value = data.get(key, "")
    if not isinstance(value, str):
        raise ValueError(f"{key} is not text")
    return value


def _flag(data: dict[str, Any], key: str) -> bool:
    value = data.get(key, False)
    if not isinstance(value, bool):
        raise ValueError(f"{key} is not true or false")
    return value


def _block_from_dict(data: Any) -> Block:
    if not isinstance(data, dict):
        raise ValueError("a step is not an object")
    action = Action(data.get("action"))  # ValueError for an unknown action
    way = Way(data["way"]) if data.get("way") is not None else None
    return Block(action, way, _text(data, "source"), _text(data, "target"), _text(data, "remote"),
                 _text(data, "remote_branch"), _flag(data, "switch"), _flag(data, "with_remote"),
                 _message(data))


def _pairs(value: Any) -> tuple[tuple[str, str | None], ...]:
    if not isinstance(value, list):
        raise ValueError("noted ids are not a list")
    pairs = []
    for item in value:
        if not (isinstance(item, list) and len(item) == 2 and isinstance(item[0], str)
                and (item[1] is None or _is_id(item[1]))):
            raise ValueError("a noted id is not a branch and a commit id")
        pairs.append((item[0], item[1]))
    return tuple(pairs)


def _is_id(value: Any) -> bool:
    """A full commit id as git prints it (SHA-1 or SHA-256), nothing else: the ids
    go back to git for Undo."""
    return (isinstance(value, str) and len(value) in (40, 64)
            and all(c in "0123456789abcdef" for c in value))


def _noted_from_dict(data: Any) -> Noted:
    if not isinstance(data, dict):
        raise ValueError("a run step is not an object")
    source_tip = data.get("source_tip", "")
    if source_tip and not _is_id(source_tip):
        raise ValueError("a noted id is not a commit id")
    return Noted(_pairs(data.get("before", [])), _pairs(data.get("after", [])), _text(data, "on"),
                 source_tip or "")


def from_dict(data: Any) -> Pipeline:
    if not isinstance(data, dict):
        raise ValueError("not an object")
    name = _text(data, "name")
    if name_problem(name):
        raise ValueError("no valid name")
    blocks = data.get("blocks", [])
    if not isinstance(blocks, list):
        raise ValueError("steps are not a list")
    run = None
    if data.get("run") is not None:
        raw = data["run"]
        if not isinstance(raw, dict) or not isinstance(raw.get("done", []), list):
            raise ValueError("the run is not readable")
        done = tuple(_noted_from_dict(n) for n in raw.get("done", []))
        waiting = _noted_from_dict(raw["waiting"]) if raw.get("waiting") is not None else None
        if len(done) > len(blocks) or (waiting is not None and len(done) >= len(blocks)):
            raise ValueError("the run has more steps than the pipeline")
        start = _noted_from_dict(raw["start"]) if raw.get("start") is not None else None
        run = Run(done, waiting, start)
    return Pipeline(name, tuple(_block_from_dict(b) for b in blocks), run)


# -- the file ---------------------------------------------------------------------

class PipelineStore:
    """One repository's pipelines. `load()` fills `problems` with what was left out."""

    def __init__(self, path: Path):
        self.path = path
        self.problems: list[str] = []

    def load(self) -> list[Pipeline]:
        self.problems = []
        try:
            if self.path.stat().st_size > MAX_BYTES:
                self.problems.append(f"{self.path.name} is too big to be gitcc's: not read.")
                return []
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except (OSError, UnicodeDecodeError):
            self.problems.append(f"{self.path.name} could not be read.")
            return []
        try:
            data = json.loads(text)
        except ValueError:
            self.problems.append(f"{self.path.name} is not valid JSON: no pipeline read.")
            return []
        if not isinstance(data, dict) or not isinstance(data.get("pipelines"), list):
            self.problems.append(f"{self.path.name} holds no list of pipelines.")
            return []
        if data.get("version", VERSION) != VERSION:
            self.problems.append(f"{self.path.name} was written by another version of gitcc: not read.")
            return []
        pipelines: list[Pipeline] = []
        for n, raw in enumerate(data["pipelines"], 1):
            try:
                p = from_dict(raw)
            except (ValueError, KeyError, TypeError):
                name = raw.get("name") if isinstance(raw, dict) and isinstance(raw.get("name"), str) else f"#{n}"
                self.problems.append(f"Pipeline \"{name}\" could not be read: left out.")
                continue
            if name_problem(p.name, [q.name for q in pipelines]):
                self.problems.append(f"Pipeline \"{p.name}\" is there twice: the second left out.")
                continue
            pipelines.append(p)
        return pipelines

    def save(self, pipelines: Sequence[Pipeline]) -> None:
        """Atomic and private. An OSError goes to the caller (the page says it)."""
        data = {"version": VERSION, "pipelines": [to_dict(p) for p in pipelines]}
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".pipelines-")  # 0600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, ensure_ascii=False)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
