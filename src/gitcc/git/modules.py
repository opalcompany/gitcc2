"""Modules: the parts of one repository (M36, full spec §9 "Repository page", owner
2026-12-19). A module is a folder holding a project file (pyproject.toml,
package.json, …), found in each branch's newest commit, never on the disk: the
Repository page shows which branch has which module ("the main reason I need this
page"). Pure apart from the tree reader it is given (Repo._tree_entries).

Rules (owner, 2026-12-19: "two levels to start, then we'll see"):
- folders down to MODULE_DEPTH levels below the root (`api/`, `libs/shared/`);
- the outermost wins: a folder that is a module is not searched further;
- hidden folders (`.github`) and `node_modules` are never searched;
- a project file at the root makes the root a module too, ROOT (owner,
  2026-12-19: a repository with one pom.xml at its root has a module); the
  folders below are still searched (a Maven or npm project of several parts).
"""

from __future__ import annotations

import fnmatch
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

MODULE_DEPTH = 2
MODULE_MARKERS = ("pyproject.toml", "setup.py", "package.json", "pom.xml", "build.gradle", "build.gradle.kts",
                  "Cargo.toml", "go.mod", "*.csproj", "*.sln", "composer.json", "Gemfile", "CMakeLists.txt")
SKIPPED = ("node_modules",)
ROOT = "(root)"  # the repository's top folder as a module; never a folder's name


@dataclass(frozen=True)
class Entry:
    """One line of `git ls-tree -z <tree>`."""

    kind: str  # "blob", "tree", "commit" (a submodule)
    oid: str
    name: str


def parse_tree(text: str) -> tuple[Entry, ...]:
    """`git ls-tree -z`: "<mode> <type> <oid>\\t<name>" records ended by NUL (a name
    may hold any character but NUL)."""
    result = []
    for record in text.split("\0"):
        head, tab, name = record.partition("\t")
        fields = head.split(" ")
        if tab and len(fields) == 3 and name:
            result.append(Entry(fields[1], fields[2], name))
    return tuple(result)


def is_marker(name: str, markers: Iterable[str] = MODULE_MARKERS) -> bool:
    """A project file's name (exact names, or patterns like `*.csproj`)."""
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in markers)


def searched(name: str) -> bool:
    """A folder the search goes into: not hidden, not node_modules."""
    return not name.startswith(".") and name not in SKIPPED


TreeReader = Callable[[str], Awaitable[tuple[Entry, ...]]]


async def find_modules(read: TreeReader, root: str, depth: int = MODULE_DEPTH,
                       markers: Iterable[str] = MODULE_MARKERS) -> frozenset[str]:
    """The module folders ("api", "libs/shared", ROOT) of the tree `root` (a commit
    or tree id); `read(oid)` lists one tree."""
    markers = tuple(markers)
    found: set[str] = set()
    if any(is_marker(e.name, markers) for e in await read(root) if e.kind == "blob"):
        found.add(ROOT)
    level = [("", root)]
    for _ in range(depth):
        below = []
        for path, oid in level:
            for entry in await read(oid):
                if entry.kind != "tree" or not searched(entry.name):
                    continue
                folder = f"{path}{entry.name}"
                if any(is_marker(e.name, markers) for e in await read(entry.oid) if e.kind == "blob"):
                    found.add(folder)
                else:
                    below.append((f"{folder}/", entry.oid))
        level = below
    return frozenset(found)


def module_columns(found: Iterable[frozenset[str]]) -> tuple[str, ...]:
    """Every module found in any branch, by name: one column each."""
    return tuple(sorted(set().union(*found), key=lambda m: (m.lower(), m)))
