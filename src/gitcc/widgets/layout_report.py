"""Layout bugs of the main window, reported on stderr (owner, 2026-12-08): parts that
make the window wider than the screen, and parts that get less height than they need
(GTK then draws them over what lies below). Types and gitcc's CSS classes only, never
a label's text (diagnostics, CLAUDE.md §3). Split from window.py (refactoring R4).
"""

from __future__ import annotations

from gi.repository import GLib, Gtk

from gitcc import diagnostics
from gitcc.widgets import layout


class LayoutReport:
    def __init__(self, root: Gtk.Widget):
        """`root`: the window's outermost part (its toast overlay)."""
        self._root = root
        self._wide_reported: int | None = None  # report_wide_parts, once per width
        self._squeezed_reported: tuple = ()  # report_squeezed_parts, once per set of paths
        self._squeezed_pending: tuple = ()  # seen once, reported if still there at the next check

    @staticmethod
    def _part_name(widget: Gtk.Widget) -> str:
        """A widget for the layout reports: its type and gitcc's CSS classes, never
        its text (diagnostics, CLAUDE.md §3)."""
        classes = [c for c in widget.get_css_classes() if c.startswith(("gitcc", "branch"))]
        return ".".join([type(widget).__name__, *classes])

    def report_squeezed_parts(self, recheck: bool = False) -> None:
        """A layout bug on stderr (owner, 2026-12-08: in a large group something
        covered the Commit page's files): the paths to the innermost shown parts
        that got less height than they need for their width (GTK then draws them
        over what lies below), once per set of paths. A ScrolledWindow's content
        is never squeezed, so a scrolling part ends a path. (The first version
        compared get_height(), which leaves out border and padding, with
        measure(), which counts them: every padded part looked squeezed.)"""
        paths: list[list[str]] = []

        def walk(widget: Gtk.Widget, path: list[str]) -> bool:
            """True when a squeezed part lies inside `widget`; the innermost ones
            are added to `paths` (the whole chain, sizes on the squeezed parts)."""
            inside = False
            child = widget.get_first_child()
            while child is not None:
                # Like for like: measure() includes margins, border and padding;
                # get_height() has none of them. The border box (compute_bounds)
                # against the need without margins.
                # Private parts of GTK / libadwaita show their GType name ("AdwGizmo"):
                # not ours to fix (the view switcher's dot is 2 px short by design).
                private = type(child).__name__.startswith(("Adw", "Gtk"))
                ok, bounds = (child.compute_bounds(child) if child.get_mapped() and not private
                              else (False, None))
                if ok and bounds.get_width() > 0:
                    height = round(bounds.get_height())
                    for_size = round(bounds.get_width()) + child.get_margin_start() + child.get_margin_end()
                    need = (child.measure(Gtk.Orientation.VERTICAL, for_size)[0]
                            - child.get_margin_top() - child.get_margin_bottom())
                    name = self._part_name(child)
                    if need > height + 1:
                        name += f" (needs {need} px, has {height})"
                    chain = [*path, name]
                    below = not isinstance(child, Gtk.ScrolledWindow) and walk(child, chain)
                    if need > height + 1 and not below and len(paths) < 8:
                        paths.append(chain)
                    inside = inside or below or need > height + 1
                child = child.get_next_sibling()
            return inside

        walk(self._root, [self._part_name(self._root)])
        key = tuple(map(tuple, paths))
        if not paths or key == self._squeezed_reported:
            return
        # Only what is still squeezed 0.7 s later: a part caught in the middle of an
        # update (a dry run line changing its text) is not a layout bug.
        if key != self._squeezed_pending:
            self._squeezed_pending = key
            if not recheck:  # one check again, never a chain of them
                GLib.timeout_add(700, lambda: self._root.get_mapped() and self.report_squeezed_parts(True) and False)
            return
        self._squeezed_reported = key
        diagnostics.report_squeezed_parts(paths)

    def report_wide_parts(self) -> None:
        """A layout bug on stderr (owner, 2026-12-08: a group of 20 projects made the
        window wider than the screen): the paths to the innermost parts whose minimum
        width is above layout.TOO_WIDE, once per width. Types and CSS classes only."""
        def width(widget: Gtk.Widget) -> int:
            return widget.measure(Gtk.Orientation.HORIZONTAL, -1)[0]

        total = width(self._root)
        if total <= layout.TOO_WIDE or total == self._wide_reported:
            return
        self._wide_reported = total
        name = self._part_name
        paths: list[list[str]] = []

        def walk(widget: Gtk.Widget, path: list[str]) -> None:
            wide = []
            child = widget.get_first_child()
            while child is not None:
                if child.get_visible() and width(child) > layout.TOO_WIDE:
                    wide.append(child)
                child = child.get_next_sibling()
            if not wide:
                paths.append(path)
            for child in wide[:3]:
                walk(child, [*path, f"{name(child)} ({width(child)} px)"])

        walk(self._root, [name(self._root)])
        diagnostics.report_wide_parts(total, paths[:8])
