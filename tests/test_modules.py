"""Modules of one repository (M36, full spec §9 "Repository page", owner 2026-12-19):
found in each branch's newest commit (never the disk), two levels deep, the
outermost folder with a project file winning; which branch has which module is
the reason for the page."""

from __future__ import annotations

import asyncio
from pathlib import Path

from conftest import commit_file, git
from gitcc.git import modules
from gitcc.git.modules import Entry
from gitcc.git.overview import BranchRow, Tip
from gitcc.git.repo import Repo
from gitcc.git.runner import GitRunner
from gitcc.widgets import repository_text as words


def run(coro):
    return asyncio.run(coro)


def fake_reader(trees: dict[str, list[tuple[str, str]]]):
    """`trees`: folder path ("" = root) -> [(kind, name)]; a tree's id is its path."""
    async def read(oid: str) -> tuple[Entry, ...]:
        path = "" if oid == "ROOT" else oid
        prefix = f"{path}/" if path else ""
        return tuple(Entry(kind, f"{prefix}{name}" if kind == "tree" else f"blob:{prefix}{name}", name)
                     for kind, name in trees.get(path, []))
    return read


def test_parse_tree_keeps_odd_names():
    """ls-tree -z records: a name with spaces or a tab is kept whole; a submodule
    (commit) is an entry of its own kind, never searched."""
    oid = "a" * 40
    # "\x00", never "\0" before a digit: "\0040000" would be the octal escape "\004".
    text = (f"100644 blob {oid}\tpyproject.toml\x00040000 tree {oid}\tmy folder\x00"
            f"160000 commit {oid}\tvendor/lib\x00100644 blob {oid}\ttab\there\x00")
    entries = modules.parse_tree(text)
    assert [(e.kind, e.name) for e in entries] == [("blob", "pyproject.toml"), ("tree", "my folder"),
                                                    ("commit", "vendor/lib"), ("blob", "tab\there")]


def test_modules_two_levels_outermost_first():
    """Two levels (owner, 2026-12-19); a module is not searched further (api/sub is
    part of api); the root's own project file makes the root a module too (owner,
    2026-12-19: one pom.xml at the root is a module), the folders below still
    searched; hidden folders and node_modules are never modules; a project file
    three levels down is not looked for (yet)."""
    trees = {
        "": [("blob", "pyproject.toml"), ("tree", "api"), ("tree", "web"), ("tree", "libs"),
             ("tree", ".github"), ("tree", "node_modules"), ("tree", "docs")],
        "api": [("blob", "pyproject.toml"), ("tree", "sub")],
        "api/sub": [("blob", "package.json")],
        "web": [("blob", "package.json"), ("tree", "node_modules")],
        "libs": [("tree", "shared"), ("tree", "deep"), ("tree", "App")],
        "libs/shared": [("blob", "pyproject.toml")],
        "libs/App": [("blob", "App.csproj")],
        "libs/deep": [("tree", "x")],
        "libs/deep/x": [("blob", "pyproject.toml")],
        ".github": [("blob", "package.json")],
        "node_modules": [("blob", "package.json")],
        "docs": [("blob", "index.md")],
    }
    found = run(modules.find_modules(fake_reader(trees), "ROOT"))
    assert found == {modules.ROOT, "api", "web", "libs/shared", "libs/App"}
    assert run(modules.find_modules(fake_reader(trees), "ROOT", depth=1)) == {modules.ROOT, "api", "web"}
    alone = {"": [("blob", "pom.xml"), ("tree", "src")], "src": [("tree", "main")]}
    assert run(modules.find_modules(fake_reader(alone), "ROOT")) == {modules.ROOT}
    assert modules.module_columns([frozenset({"api", modules.ROOT})]) == (modules.ROOT, "api")


def test_module_columns_are_every_module_of_any_branch():
    """A module only one branch has still gets its column (the point: which branch
    has it); by name, case-insensitive."""
    assert modules.module_columns([frozenset({"web", "api"}), frozenset({"Docs"}), frozenset()]) == (
        "api", "Docs", "web")


def test_module_cell_says_yes_or_no():
    """✓ / – per branch (owner, 2026-12-19: yes or no for now), measured on the
    row's newer side, with the words; "…" while the branch is being read."""
    oid = "b" * 40
    row = BranchRow(Tip("refs/heads/feature", "", oid, 0, "Anna", "x"), None)
    assert words.module_cell(row, "api", {oid: frozenset({"api"})}).text == "✓"
    cell = words.module_cell(row, "web", {oid: frozenset({"api"})})
    assert cell.text == words.NONE and cell.tooltip == "web is not in feature"
    assert words.module_cell(row, "api", None).text == "…"
    assert "2 modules found" in words.modules_line(("api", "web"), 2, modules.MODULE_MARKERS)
    assert words.modules_line((), 2, modules.MODULE_MARKERS).startswith("No module found")


def test_branch_modules_on_a_real_repository(tmp_path: Path):
    """Each branch's newest commit has its own modules (web only on feature), read
    from Git's trees, not the work tree (a folder on the disk only is no module);
    a second reading asks git nothing (trees and findings remembered)."""
    work = tmp_path / "work"
    git(tmp_path, "init", "-q", "-b", "main", str(work))
    git(work, "config", "user.name", "Anna")
    git(work, "config", "user.email", "anna@example.com")
    commit_file(work, "api/pyproject.toml", "[project]\n", "API")
    git(work, "switch", "-q", "-c", "feature")
    commit_file(work, "web/package.json", "{}\n", "Web")
    git(work, "switch", "-q", "main")
    (work / "local" / "x").mkdir(parents=True)
    (work / "local" / "pyproject.toml").write_text("")  # untracked: not a module

    async def scenario():
        repo = await Repo.open(GitRunner(), work)
        await repo.refresh()
        main = (await repo.git("rev-parse", "refs/heads/main")).text.strip()
        feature = (await repo.git("rev-parse", "refs/heads/feature")).text.strip()
        first = await repo.branch_modules([main, feature])
        read = len(repo._trees)

        async def refused(*_args, **_kw):
            raise AssertionError("git was asked again")

        repo.git = refused
        second = await repo.branch_modules([feature, main])
        return main, feature, first, second, read

    main, feature, first, second, read = run(scenario())
    assert first[main] == {"api"} and first[feature] == {"api", "web"}
    assert second == first and read > 0
