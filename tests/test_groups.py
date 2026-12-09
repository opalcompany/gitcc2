"""Repository groups (CLAUDE.md §4.13): the model in gitcc.groups, on a real
settings.json in a temp dir. No display needed."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import git
from gitcc import config
from gitcc.groups import UNGROUPED, RepoGroups, is_work_tree
from gitcc.settings import Settings

A, B, C = "/repos/a", "/repos/b", "/repos/c"


def everything_exists(_path: str) -> bool:
    return True


def make(tmp_path: Path, **values) -> tuple[RepoGroups, Settings]:
    settings = Settings(tmp_path / "settings.json")
    settings.update(**values)
    return RepoGroups(settings), settings


def titles(groups: RepoGroups, query="") -> list[tuple[str, list[str]]]:
    return [(s.title, [e.path for e in s.entries])
            for s in groups.sections(query, exists=everything_exists)]


def test_sections_order_and_known_repositories(tmp_path):
    """Groups first (in their order), then Ungrouped (known, in no group); no Recent
    section (owner, 2026-12-08: it only confused), and nothing is lost without it:
    a recently opened repository is known, so it is in its group or in Ungrouped.
    Empty groups stay visible so repositories can be added to them.
    """
    groups, _ = make(tmp_path, recent_repos=[A])
    for path in (A, B, C):
        groups.remember(path)
    work = groups.new_group("Work")
    groups.new_group("Empty")
    groups.move_repo(B, work.id)
    assert titles(groups) == [("Work", [B]), ("Empty", []), ("Ungrouped", [A, C])]
    assert all(s.title != "Recent" for s in groups.sections(exists=everything_exists))


def test_first_start_seeds_known_from_recent(tmp_path):
    """Without a known_repos key (settings written before groups existed), the
    recent repositories are the known ones, so Ungrouped is not empty."""
    groups, _ = make(tmp_path, recent_repos=[A, B])
    assert groups.known() == [A, B]
    groups.remember(C)
    assert groups.known() == [A, B, C]


def test_repository_in_at_most_one_group(tmp_path):
    """Moving a repository into a group takes it out of its previous one; "No
    group" makes it ungrouped but keeps it in the list."""
    groups, _ = make(tmp_path, recent_repos=[])
    work, home = groups.new_group("Work"), groups.new_group("Personal")
    groups.move_repo(A, work.id)
    groups.move_repo(A, home.id)
    assert groups.group(work.id).repos == () and groups.group(home.id).repos == (A,)
    groups.move_repo(A, None)
    assert groups.group_of(A) is None and A in groups.known()
    with pytest.raises(ValueError):
        groups.move_repo(A, "no-such-group")


def test_manage_groups(tmp_path):
    """Rename, recolor, reorder and delete. Names must be non-empty and unique
    (ignoring case); deleting a group makes its repositories ungrouped."""
    groups, _ = make(tmp_path, recent_repos=[])
    work, nas = groups.new_group("Work"), groups.new_group("NAS")
    assert work.color != nas.color  # a free palette color for each new group
    groups.rename(work.id, "  Job  ")
    assert groups.group(work.id).name == "Job"
    for bad in ("", "   ", "nas"):
        with pytest.raises(ValueError):
            groups.rename(work.id, bad)
    groups.recolor(nas.id, "red")
    assert groups.group(nas.id).color == "red"
    groups.move_group(nas.id, -1)
    assert [g.name for g in groups.groups()] == ["NAS", "Job"]
    groups.move_group(nas.id, -1)  # already first: nothing happens
    assert [g.name for g in groups.groups()] == ["NAS", "Job"]
    groups.move_repo(A, nas.id)
    groups.delete_group(nas.id)
    assert [g.name for g in groups.groups()] == ["Job"]
    assert groups.group_of(A) is None and A in groups.known()


def test_forget_and_locate(tmp_path):
    """Remove from list forgets a repository everywhere in gitcc (group, known,
    recent, last opened). Locate puts the new path in the old one's place, in its
    group and in the lists."""
    groups, settings = make(tmp_path, recent_repos=[A, B], last_repo=A)
    work = groups.new_group("Work")
    groups.move_repo(A, work.id)
    groups.move_repo(B, work.id)
    groups.locate(B, C)
    assert groups.group(work.id).repos == (A, C)
    assert settings.get("recent_repos") == [A, C]
    groups.forget(A)
    assert groups.group(work.id).repos == (C,)
    assert A not in groups.known() and settings.get("recent_repos") == [C]
    assert settings.get("last_repo") is None


def test_search_and_collapse(tmp_path):
    """The search matches name or path and drops sections without matches; while
    searching nothing is collapsed. The collapse state is remembered."""
    groups, _ = make(tmp_path, recent_repos=[])
    work = groups.new_group("Work")
    groups.move_repo("/work/website", work.id)
    groups.remember("/home/me/notes")
    groups.set_collapsed(work.id, True)
    groups.set_collapsed(UNGROUPED, True)
    sections = groups.sections(exists=everything_exists)
    assert [s.collapsed for s in sections] == [True, True]
    assert titles(groups, query="NOTES") == [("Ungrouped", ["/home/me/notes"])]
    assert all(not s.collapsed for s in groups.sections("web", exists=everything_exists))
    groups.set_collapsed(work.id, False)
    assert not groups.collapsed(work.id) and groups.collapsed(UNGROUPED)


def test_missing_repositories(setup, tmp_path):
    """A repository whose folder is gone, or that is no longer a Git work tree, is
    marked missing; a real clone is not."""
    plain = tmp_path / "plain"
    plain.mkdir()
    assert is_work_tree(str(setup.alice))
    assert not is_work_tree(str(plain)) and not is_work_tree(str(tmp_path / "gone"))
    groups, _ = make(tmp_path, recent_repos=[])
    for path in (setup.alice, plain, tmp_path / "gone"):
        groups.remember(path)
    (ungrouped,) = groups.sections()
    assert [e.missing for e in ungrouped.entries] == [False, True, True]


def test_nothing_on_disk_changes(setup, tmp_path):
    """Moving, renaming, recoloring and deleting groups and removing a repository
    from the list only change settings.json, never the repository folders."""
    def snapshot() -> tuple[str, list[str]]:
        files = sorted(str(p.relative_to(setup.alice)) for p in setup.alice.rglob("*"))
        return git(setup.alice, "status", "--porcelain=v2", "--branch"), files

    before = snapshot()
    groups, _ = make(tmp_path, recent_repos=[str(setup.alice)])
    work = groups.new_group("Work")
    groups.move_repo(setup.alice, work.id)
    groups.rename(work.id, "Job")
    groups.recolor(work.id, "green")
    groups.delete_group(work.id)
    groups.forget(setup.alice)
    assert snapshot() == before


def test_malformed_settings_are_tolerated(tmp_path):
    """settings.json is app-managed, but a hand-edited or damaged repo_groups must
    not break the list: bad entries are skipped, a repository listed in two groups
    stays in the first, and a missing color falls back to slate."""
    (tmp_path / "settings.json").write_text(json.dumps({"repo_groups": [
        {"id": "g1", "name": "Work", "color": "blue", "repos": [A, 7]},
        "nonsense",
        {"id": "g2", "name": "Home", "repos": [A, B]},
        {"id": "g1", "name": "Duplicate id", "color": "red", "repos": [C]},
    ]}))
    groups = RepoGroups(Settings(tmp_path / "settings.json"))
    assert [(g.name, g.color, g.repos) for g in groups.groups()] == [
        ("Work", "blue", (A,)), ("Home", config.FALLBACK_GROUP_COLOR, (B,))]


def test_unknown_group_color_is_reported(tmp_path):
    """A group whose color was removed from [colors.groups] is shown in slate and
    reported like any other configuration problem."""
    groups, _ = make(tmp_path, recent_repos=[])
    teal = groups.new_group("Work", color="teal")
    problems = groups.unknown_colors(config.current().group_palette())
    assert [p.key for p in problems] == [config.GROUP_PALETTE_KEY]
    assert "Work" in problems[0].message
    assert config.current().group_color(teal.color) == config.DEFAULT_GROUP_PALETTE["slate"]


def test_open_group_finds_only_direct_subfolder_repositories(tmp_path):
    """Open group (owner, 2026-12-08) looks one level down only: a subfolder with a
    .git folder or file is a candidate; a plain folder, a repository deeper down, a
    hidden folder and a symbolic link (it could lead anywhere, also to a folder
    listed already) are not; the order is by name, ignoring case."""
    from gitcc.groups import repository_candidates
    for name in ("api", "Zeta", ".hidden", "deep/inner"):
        (tmp_path / name).mkdir(parents=True)
        git(tmp_path / name, "init", "-q")
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / ".git").write_text("gitdir: /somewhere/else\n")  # a linked worktree
    (tmp_path / "plain").mkdir()
    (tmp_path / "notes.txt").write_text("not a folder\n")
    (tmp_path / "link").symlink_to(tmp_path / "api", target_is_directory=True)
    assert [p.name for p in repository_candidates(tmp_path)] == ["api", "web", "Zeta"]
    with pytest.raises(OSError):
        repository_candidates(tmp_path / "missing")


def test_open_group_names_and_moves(tmp_path):
    """The new group takes the folder's name, or "name 2", "name 3"… when taken
    (never a second group of the same name); its repositories leave their old group,
    and a linked group left with a single project is no longer linked."""
    groups, _ = make(tmp_path, recent_repos=[])
    work = groups.new_group("Work")
    groups.move_repo(A, work.id)
    groups.move_repo(C, work.id)
    groups.link(work.id, "main", ("Alice", "alice@example.com"))
    assert groups.free_name("Projects") == "Projects"
    assert groups.free_name("work") == "work 2"
    groups.new_group("Work 2")
    assert groups.free_name("Work") == "Work 3"
    assert groups.name_problem("   ") is not None and groups.name_problem("WORK") is not None
    made = groups.new_group_with("Projects", [A, B])
    assert made.repos == (A, B) and made.name == "Projects"
    assert groups.group(work.id).repos == (C,) and not groups.group(work.id).linked
    assert B in groups.known()
