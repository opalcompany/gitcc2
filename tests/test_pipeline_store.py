"""Where pipelines are kept (M37): one private file per repository in the data
folder, written whole or not at all, read without ever changing a pipeline in
silence."""

from __future__ import annotations

import json
import stat
from pathlib import Path

from gitcc import datadir
from gitcc.git import history
from gitcc.git.pipeline_store import PipelineStore, name_problem, store_path
from gitcc.git.pipelines import Action, Block, Noted, Pipeline, Run, Way

A, B = "a" * 40, "b" * 40

PIPELINE = Pipeline("release", (
    Block(Action.MERGE, Way.PACK, source="develop_local", target="develop"),
    Block(Action.PUSH, source="develop", remote="origin", remote_branch="develop"),
    Block(Action.NEW_BRANCH, target="n", source="develop", switch=True),
    Block(Action.DELETE_BRANCH, target="old", with_remote=True),
), Run((Noted(before=(("develop", A),), after=(("develop", B),), on="develop_local"),)))


def test_round_trip_keeps_blocks_and_the_run(tmp_path: Path):
    """A started run survives closing gitcc (owner: the lock must hold), with the
    ids noted for Undo; every field of every block comes back as it was."""
    store = PipelineStore(tmp_path / "p.json")
    store.save([PIPELINE, Pipeline("empty")])
    assert store.load() == [PIPELINE, Pipeline("empty")] and store.problems == []


def test_a_waiting_merge_keeps_the_source_it_merges(tmp_path: Path):
    """A run waiting on its conflicts survives closing gitcc with the source's id
    the dry run saw (the step is done only by a commit having it as a parent, owner
    2026-12-22); an id that is not a full commit id leaves the pipeline out, and a
    file of an older version (no source id) still loads."""
    path = tmp_path / "p.json"
    waiting = Pipeline("w", PIPELINE.blocks[:1], Run((), Noted(before=(("develop", A),), on="develop",
                                                              source_tip=B)))
    store = PipelineStore(path)
    store.save([waiting])
    assert store.load() == [waiting]
    data = json.loads(path.read_text())
    data["pipelines"][0]["run"]["waiting"]["source_tip"] = "HEAD"
    path.write_text(json.dumps(data))
    assert store.load() == [] and store.problems
    del data["pipelines"][0]["run"]["waiting"]["source_tip"]
    path.write_text(json.dumps(data))
    assert store.load()[0].run.waiting.source_tip == ""


def test_the_file_is_private_and_in_the_data_folder(tmp_path: Path):
    """§3 local files: gitcc writes only in its data folder; the file (branch and
    remote names of the user's clients' repositories) is 0600, its folder 0700;
    two repositories with the same name get different files."""
    path = store_path(tmp_path / "work" / ".git")
    assert path.parent == datadir.folder() / datadir.PIPELINES_FOLDER
    assert path.name.startswith("work-") and path.suffix == ".json"
    assert store_path(tmp_path / "other" / "work" / ".git") != path
    PipelineStore(path).save([PIPELINE])
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert [p.name for p in path.parent.iterdir()] == [path.name]  # no temporary file left


def test_no_url_is_saved_and_no_message_unless_written(tmp_path: Path):
    """Saved are names and ids, never URLs; a commit message only when the user
    wrote one in the step (owner, 2026-12-22), never gitcc's default."""
    path = tmp_path / "p.json"
    PipelineStore(path).save([PIPELINE])
    data = json.loads(path.read_text())
    keys = {k for p in data["pipelines"] for b in p["blocks"] for k in b}
    assert keys <= {"action", "way", "source", "target", "remote", "remote_branch", "switch", "with_remote"}


def test_a_written_message_is_saved_one_line_per_item(tmp_path: Path):
    """Owner, 2026-12-22: the message written in a step survives closing gitcc,
    and the file stays readable by a person (one line of text per item, not one
    string full of \\n); a message that is not text leaves the pipeline out."""
    path = tmp_path / "p.json"
    block = Block(Action.MERGE, Way.PACK, source="develop_local", target="develop",
                  message="Zoom in; filters\n\n- zoom in\n- filters")
    store = PipelineStore(path)
    store.save([Pipeline("m", (block,))])
    data = json.loads(path.read_text())
    assert data["pipelines"][0]["blocks"][0]["message"] == ["Zoom in; filters", "", "- zoom in", "- filters"]
    assert store.load() == [Pipeline("m", (block,))]
    data["pipelines"][0]["blocks"][0]["message"] = [1, 2]
    path.write_text(json.dumps(data))
    assert store.load() == [] and store.problems


def test_a_damaged_pipeline_is_left_out_and_named(tmp_path: Path):
    """A pipeline that cannot be read whole (unknown action, an id that is not a
    commit id) is left out and said: never loaded with a step dropped silently,
    which would change what it does. The others still load."""
    path = tmp_path / "p.json"
    good = {"name": "good", "blocks": [{"action": "switch", "target": "main"}]}
    bad_action = {"name": "bad", "blocks": [{"action": "rebase"}]}
    bad_id = {"name": "odd", "blocks": [{"action": "switch", "target": "x"}],
              "run": {"done": [{"before": [["x", "--force"]], "after": [], "on": ""}]}}
    path.write_text(json.dumps({"version": 1, "pipelines": [good, bad_action, bad_id, good]}))
    store = PipelineStore(path)
    assert [p.name for p in store.load()] == ["good"]
    assert any("\"bad\"" in p for p in store.problems) and any("\"odd\"" in p for p in store.problems)
    assert any("twice" in p for p in store.problems)


def test_unreadable_files_load_nothing_and_say_why(tmp_path: Path):
    """Not JSON, another version, a run longer than the pipeline: nothing guessed."""
    path = tmp_path / "p.json"
    path.write_text("{not json")
    store = PipelineStore(path)
    assert store.load() == [] and "not valid JSON" in store.problems[0]
    path.write_text(json.dumps({"version": 9, "pipelines": []}))
    assert store.load() == [] and "another version" in store.problems[0]
    path.write_text(json.dumps({"version": 1, "pipelines": [
        {"name": "p", "blocks": [], "run": {"done": [{"before": [], "after": [], "on": ""}]}}]}))
    assert store.load() == [] and store.problems
    assert PipelineStore(tmp_path / "missing.json").load() == []


def test_pipeline_names():
    """One line, not empty, not too long, not taken by another pipeline."""
    assert name_problem("") and name_problem("a\nb") and name_problem("x" * 81)
    assert "already" in name_problem("release ", ["release"])
    assert name_problem("release", ["other"]) is None


def test_changing_data_folder_copies_the_pipelines(tmp_path: Path, monkeypatch):
    """The data folder's Change… copies the files of the folder in use (§4.12):
    the pipelines too, still private."""
    monkeypatch.setattr(datadir, "default_folder", lambda: tmp_path / "default")  # never the real data/
    path = store_path(tmp_path / "work" / ".git")
    PipelineStore(path).save([PIPELINE])
    new = tmp_path / "new-data"
    assert datadir.PIPELINES_FOLDER in datadir.choose(new)
    copied = new / datadir.PIPELINES_FOLDER / path.name
    assert copied.is_file() and stat.S_IMODE(copied.stat().st_mode) == 0o600


def test_history_file_name_unchanged_by_the_shared_helper(tmp_path: Path):
    """The history's file name moved to datadir.repository_file (shared with the
    pipelines): it must stay the same, or every history would seem lost."""
    path = history.project_history_path(tmp_path / "work" / ".git")
    assert path.parent == datadir.folder() / datadir.HISTORY_FOLDER
    assert path.stem.startswith("work-") and len(path.stem) == len("work-") + 12 and path.suffix == ".jsonl"
    assert path.stem[5:] == store_path(tmp_path / "work" / ".git").stem[5:]
