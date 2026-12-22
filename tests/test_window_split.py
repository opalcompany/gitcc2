"""Splitting window.py into mixins (refactoring R4, owner 2026-12-14): MainWindow is
put together from window.py and the mixins in gitcc/win/, which share the window's
attributes. No display needed: these read the source."""

from __future__ import annotations

import ast
from collections import Counter

from conftest import SRC, method_body, window_mixin_files


def _methods(tree: ast.AST) -> list[str]:
    return [node.name for cls in ast.walk(tree) if isinstance(cls, ast.ClassDef)
            for node in cls.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]


def _self_attributes(tree: ast.AST, ctx: type) -> set[str]:
    return {node.attr for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and isinstance(node.ctx, ctx)
            and isinstance(node.value, ast.Name) and node.value.id == "self" and node.attr.startswith("_")}


def test_every_window_attribute_exists():
    """A mixin uses the window's attributes without defining them: a name mistyped
    or left behind by a move (`self._push_pgae`) would fail only when that action is
    clicked, and no test opens the window. So every `self._x` read in window.py or
    gitcc/win/ is a method of one of them or is set in window.py, where all of the
    window's state is created (R4 plan §2)."""
    trees = {path.name: ast.parse(path.read_text(encoding="utf-8")) for path in window_mixin_files()}
    defined = _self_attributes(trees["window.py"], ast.Store)
    defined |= {name for tree in trees.values() for name in _methods(tree)}
    missing = {f"{name}: self.{attr}" for name, tree in trees.items()
               for attr in _self_attributes(tree, ast.Load) - defined}
    assert sorted(missing) == []


def test_no_method_is_defined_twice():
    """Two mixins defining the same method would not fail: Python silently takes the
    first one in MainWindow's bases, and the other never runs (a confirmation could be
    the one skipped). Every method of window.py and gitcc/win/ has one definition."""
    names = Counter(name for path in window_mixin_files()
                    for name in _methods(ast.parse(path.read_text(encoding="utf-8")))
                    if name != "__init__")
    assert [name for name, count in names.items() if count > 1] == []


def test_console_status_only_shows_the_switches():
    """The console bar's buttons (widgets/console_status.py) show whether https and
    Hooks and LFS are on; turning them on is decided only in win/trust.py, behind its
    confirmations (CLAUDE.md §3). A shortcut there, past the dialog, would open the
    network or run programs the user never agreed to."""
    status = (SRC / "widgets" / "console_status.py").read_text(encoding="utf-8")
    for call in ("set_https_allowed(", "set_enabled_hooks(", "set_trusted(", "enabled_hooks =",
                 "trusted_fingerprint =", '"allow_https"'):
        assert call not in status, call
    trust = (SRC / "win" / "trust.py").read_text(encoding="utf-8")
    assert "set_https_allowed(on)" in trust and "set_enabled_hooks(" in trust and "set_trusted(" in trust


def test_the_context_band_is_built_in_one_place():
    """The band's parts (branch bar, group bar, identity box) are created only by
    widgets/context_band.py, and the window places the band in its content, never
    among the toolbar's top bars (a wrapping part there got the height of its
    narrowest layout, owner 2026-12-08). Milestone 29 reshapes the band there alone."""
    for path in window_mixin_files():
        text = path.read_text(encoding="utf-8")
        for part in ("BranchBar(", "GroupBar(", "IdentityBox("):
            assert part not in text, f"{path.name}: {part}"
    band = (SRC / "widgets" / "context_band.py").read_text(encoding="utf-8")
    assert all(part in band for part in ("BranchBar()", "GroupBar()", "IdentityBox()"))
    window = (SRC / "window.py").read_text(encoding="utf-8")
    assert "self._context_band = ContextBand()" in window and "content.append(self._context_band)" in window


def test_the_pages_are_wired_in_one_place():
    """Every page is created and connected in MainWindow._build_pages, so milestone 27
    (Commit and Files joined into Workspace) changes one method, not signal handlers
    spread over the window's files."""
    pages = method_body("_build_pages")
    for page in ("= WorkspacePage()", "= PushPage()", "= GroupPushPage()", "= BranchesPage()",
                 "= RepositoryPage()", "= PipelinesPage()", "= InitPage()"):
        assert page in pages, page
        for path in window_mixin_files():
            assert path.read_text(encoding="utf-8").count(page) == (path.name == "window.py"), (path.name, page)


def test_method_body_reads_one_whole_method():
    """The source scans find a method wherever it lives after the split; the helper
    must return the whole method and nothing of the next one."""
    body = method_body("_run")
    assert "may_start" in body and "def _waiting_pages" not in body
