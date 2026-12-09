"""A file's diff or its content, one at a time: the explorer's commit view (M24) and
the Files page (M26: Versions, History, Content). The page reads the diff or the
content through its Repo and hands it here.
"""

from __future__ import annotations

from gi.repository import Gtk

from gitcc.git.models import FileContent
from gitcc.widgets.diff_view import DiffView
from gitcc.widgets.source_view import ContentView


class FilePreview(Gtk.Stack):
    __gtype_name__ = "GitccFilePreview"

    def __init__(self, diff_titles: tuple[str, str] = ("Changes", ""),
                 empty_description: str = "Nothing differs here."):
        super().__init__(vexpand=True, hexpand=True)
        self._diff = DiffView(titles=diff_titles, empty_description=empty_description)
        self._content = ContentView()
        self.add_named(self._diff, "diff")
        self.add_named(self._content, "content")

    def show_diff(self, text: str) -> None:
        self.set_visible_child_name("diff")
        self._diff.scroll_to_top()
        self._diff.set_diff(text, "")

    def show_diff_message(self, title: str, description: str = "") -> None:
        self.set_visible_child_name("diff")
        self._diff.show_message(title, description)

    def show_content(self, content: FileContent) -> None:
        """The stored text, or why it is not shown (binary, larger than diff.max_chars)."""
        self.set_visible_child_name("content")
        if content.text is None:
            kind = "A binary file" if content.binary else "Too large to show here"
            self._content.show_message(kind, f"{content.path} · {content.size // 1024} KiB")
        else:
            self._content.show_text(content.path, content.text)

    def show_content_message(self, title: str, description: str = "") -> None:
        self.set_visible_child_name("content")
        self._content.show_message(title, description)
