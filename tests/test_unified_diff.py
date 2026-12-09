"""The diff pane's reading of git's unified diff (owner, 2026-12-08: a clearer
diff view, D1–D3; git.unified_diff). Pure, except the last test, which reads real
git output from a temp repository."""

from __future__ import annotations

from pathlib import Path

from conftest import git

from gitcc.git import unified_diff as ud

SIMPLE = """\
diff --git a/src/app.py b/src/app.py
index 1111111..2222222 100644
--- a/src/app.py
+++ b/src/app.py
@@ -40,4 +40,4 @@ async def refresh(self):
     async def refresh(self):
-        state = await self._read()
+        state = await self._read_state()
         self._apply(state)
         return state
@@ -90,2 +90,3 @@ def push(self):
     x = 1
+    y = 2
     z = 3
"""


def _files(blocks):
    return [b for b in blocks if isinstance(b, ud.FileDiff)]


def test_lines_are_numbered_and_signs_leave_the_text():
    """The old and new line numbers follow git's hunk header line by line, and the
    text keeps only the file's own line (no "+", "-" or " " in front): copying
    from the pane must give the code, and the numbers must match the file."""
    [f] = ud.parse(SIMPLE)
    assert f.path == "src/app.py" and f.status == "modified"
    first, second = f.hunks
    assert [(line.kind, line.old, line.new) for line in first.lines] == [
        (ud.CONTEXT, 40, 40), (ud.REMOVED, 41, None), (ud.ADDED, None, 41),
        (ud.CONTEXT, 42, 42), (ud.CONTEXT, 43, 43)]
    assert first.lines[1].text == "        state = await self._read()"
    assert [(line.old, line.new) for line in second.lines] == [(90, 90), (None, 91), (91, 92)]
    assert (f.added, f.removed) == (2, 1)


def test_titles_replace_gits_header_lines():
    """The file's title says what happened in words with the counts, each hunk's
    title gives the lines of the new version and git's function context: git's
    `diff --git`, `index`, `---`/`+++` and `@@` lines are not shown."""
    blocks = ud.parse(SIMPLE)
    rows = ud.rows(blocks)
    texts = [r.text for r in rows]
    assert texts[0] == "src/app.py · Modified · +2 −1"
    assert texts[1] == "Lines 40–43 · async def refresh(self):"
    assert "Lines 90–92 · def push(self):" in texts
    assert not any(t.startswith(("diff --git", "index ", "--- ", "+++ ", "@@")) for t in texts)
    assert ud.summary(blocks) == "1 file · +2 −1"


def test_a_line_that_looks_like_a_header_stays_in_its_hunk():
    """Hunks are read by their counts: a removed line reading "-- x" (shown by git
    as "--- x") or an added "diff --git …" line is a line of the file, not the
    start of another file."""
    text = ("diff --git a/notes.md b/notes.md\n--- a/notes.md\n+++ b/notes.md\n"
            "@@ -1,2 +1,2 @@\n--- x\n+diff --git a/y b/y\n keep\n")
    [f] = ud.parse(text)
    assert [(line.kind, line.text) for line in f.hunks[0].lines] == [
        (ud.REMOVED, "-- x"), (ud.ADDED, "diff --git a/y b/y"), (ud.CONTEXT, "keep")]


def test_lines_gitcc_adds_become_notes():
    """The text may hold lines gitcc adds itself: "### <project>" (group Push
    page), "commit <id> <summary>" (the H files' patches), "New file …: too large"
    and "… and n more new files" (Commit page), the "too large" placeholder. They
    are shown as notes, never read as lines of a file."""
    text = ("### app\n" + SIMPLE + "commit a1b2c3d Fix the login\n\n"
            "New file big.bin: too large to show (12000 KiB)\n… and 3 more new files\n")
    blocks = ud.parse(text)
    assert blocks[0] == ud.Note(ud.HEADING, "app")
    assert isinstance(blocks[1], ud.FileDiff) and len(blocks[1].hunks) == 2
    assert blocks[2:] == [ud.Note(ud.COMMIT, "a1b2c3d · Fix the login"),
                          ud.Note(ud.NOTE, "New file big.bin: too large to show (12000 KiB)"),
                          ud.Note(ud.NOTE, "… and 3 more new files")]
    placeholder = "Diff too large to show here (3000 KiB). Open the file in an editor instead.\n"
    assert ud.parse(placeholder) == [ud.Note(ud.NOTE, placeholder.strip())]


def test_no_newline_at_end_of_file():
    """git's "\\ No newline at end of file" is said in words, without a number,
    and does not end the hunk early."""
    text = ("diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n"
            "-old\n\\ No newline at end of file\n+new\n\\ No newline at end of file\n")
    [f] = ud.parse(text)
    assert [line.kind for line in f.hunks[0].lines] == [ud.REMOVED, ud.NO_NEWLINE, ud.ADDED, ud.NO_NEWLINE]
    rows = ud.rows([f])
    assert [r.text for r in rows if r.style == ud.NO_NEWLINE] == ["No newline at end of file"] * 2
    assert ud.hunk_title(f.hunks[0]) == "Line 1"


def test_file_titles_in_words():
    """Renames, copies, new and deleted files, mode changes and binary files are
    said in words in the file's title."""
    rename = ud.parse("diff --git a/old.py b/new.py\nsimilarity index 92%\nrename from old.py\n"
                      "rename to new.py\n--- a/old.py\n+++ b/new.py\n@@ -1 +1 @@\n-a = 1\n+a = 2\n")[0]
    assert ud.file_title(rename) == "new.py · Renamed from old.py (92% similar) · +1 −1"
    whole = ud.parse("diff --git a/x b/y\nsimilarity index 100%\nrename from x\nrename to y\n")[0]
    assert ud.file_title(whole) == "y · Renamed from x"
    new = ud.parse("diff --git a/logo.png b/logo.png\nnew file mode 100644\nindex 0000000..1234567\n"
                   "Binary files /dev/null and b/logo.png differ\n")[0]
    assert ud.file_title(new) == "logo.png · New file · binary"
    assert ud.rows([new])[1] == ud.Row(ud.NOTE, "A binary file: its contents are not shown.")
    gone = ud.parse("diff --git a/a.txt b/a.txt\ndeleted file mode 100644\n--- a/a.txt\n+++ /dev/null\n"
                    "@@ -1,2 +0,0 @@\n-one\n-two\n")[0]
    assert ud.file_title(gone) == "a.txt · Deleted · +0 −2"
    assert ud.hunk_title(gone.hunks[0]) == "Lines 1–2 of the old version"
    mode = ud.parse("diff --git a/run.sh b/run.sh\nold mode 100644\nnew mode 100755\n")[0]
    assert ud.file_title(mode) == "run.sh · Modified · made executable"


def test_paths_with_other_prefixes_and_quoting():
    """The user's own diff.noPrefix / diff.mnemonicPrefix change git's "a/" "b/";
    unusual names come C-quoted; a name containing " b/" is still read whole."""
    assert ud.parse("diff --git i/x.py w/x.py\n")[0].path == "x.py"
    assert ud.parse("diff --git x.py x.py\n")[0].path == "x.py"
    assert ud.parse('diff --git "a/we\\"ird.txt" "b/we\\"ird.txt"\n')[0].path == 'we"ird.txt'
    assert ud.parse("diff --git a/a b/c.txt b/a b/c.txt\n")[0].path == "a b/c.txt"
    assert ud.parse('diff --git "a/caf\\303\\251.txt" "b/caf\\303\\251.txt"\n')[0].path == "café.txt"


def test_changed_words():
    """Inside a removed / added pair only the words that differ are marked;
    lines too different or too long are left whole (no noise)."""
    a, b = "state = await self._read()", "state = await self._read_state()"
    old, new = ud.changed_words(a, b)
    assert [a[s:e] for s, e in old] == ["_read"]
    assert [b[s:e] for s, e in new] == ["_read_state"]
    assert ud.changed_words("import os", "return [x for x in items if x]") is None
    long = "x = " + "a" * ud.MAX_WORD_LINE
    assert ud.changed_words(long, long + "b") is None


def test_runs_of_removed_and_added_lines_are_paired_in_order():
    """Two removed lines followed by two added ones: the first with the first,
    the second with the second; an extra added line stays unmarked."""
    text = ("diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,3 @@\n"
            "-name = 'old'\n-size = 10\n+name = 'new'\n+size = 12\n+color = 'red'\n")
    lines = ud.parse(text)[0].hunks[0].lines
    assert [line.text[s:e] for line in lines for s, e in line.words] == ["old", "10", "new", "12"]
    assert lines[4].words == ()


def test_line_breaks_inside_a_line_stay_one_row():
    """GTK ends a line at a CR or U+2029 too: they must not split a row, or the
    line numbers on the left would drift from the text. A trailing CR (Windows
    line ends) is dropped."""
    text = ("diff --git a/w.txt b/w.txt\n--- a/w.txt\n+++ b/w.txt\n@@ -1,2 +1,2 @@\n"
            f"-a\rb\r\n+a{ud.PARAGRAPH_SEPARATOR}b\r\n same\r\n")
    rows = ud.rows(ud.parse(text))
    body = "\n".join(r.text for r in rows)
    assert "\r" not in body and ud.PARAGRAPH_SEPARATOR not in body
    assert [r.text for r in rows[2:]] == [f"a{ud.CR_SHOWN}b", f"a{ud.REPLACEMENT}b", "same"]


def test_gutter_numbers_and_signs():
    """The column on the left: old and new numbers aligned, then the sign; titles
    and notes get an empty column."""
    rows = ud.rows(ud.parse(SIMPLE))
    width = ud.number_width(rows)
    assert width == 2
    labels = [ud.gutter(r, width) for r in rows]
    assert labels[0] == labels[1] == ""
    assert labels[2:5] == ["40 40  ", "41    -", "   41 +"]


def test_real_git_output(tmp_path: Path):
    """git's own output (the options gitcc uses: --no-color --no-ext-diff
    --no-textconv -M) with a rename, a mode change, a binary file and an unusual
    name is read into the right files, paths and titles."""
    repo = tmp_path / "r"
    git(tmp_path, "init", "-q", str(repo))
    git(repo, "config", "user.name", "T")
    git(repo, "config", "user.email", "t@example.com")
    lines = [f"line {i}\n" for i in range(1, 21)]
    (repo / "old name.py").write_text("".join(lines))
    (repo / "run.sh").write_text("echo hi\n")
    (repo / "logo.bin").write_bytes(b"\0\1\2")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "start")
    git(repo, "mv", "old name.py", "new name.py")
    lines[9] = "line ten\n"
    (repo / "new name.py").write_text("".join(lines))
    (repo / "logo.bin").write_bytes(b"\0\1\3")
    (repo / 'we"ird.txt').write_text("x\n")
    git(repo, "add", "-A")
    # After `add -A`, which would take the mode from disk again (not executable).
    git(repo, "update-index", "--chmod=+x", "run.sh")
    text = git(repo, "-c", "core.quotepath=false", "diff", "--cached", "--no-color",
               "--no-ext-diff", "--no-textconv", "-M")
    files = {f.path: f for f in _files(ud.parse(text))}
    assert set(files) == {"new name.py", "run.sh", "logo.bin", 'we"ird.txt'}
    renamed = files["new name.py"]
    assert (renamed.status, renamed.old_path) == ("renamed", "old name.py")
    assert (renamed.added, renamed.removed) == (1, 1)
    [hunk] = renamed.hunks
    assert [(line.old, line.new) for line in hunk.lines if line.kind != ud.CONTEXT] == [(10, None), (None, 10)]
    assert "made executable" in ud.file_title(files["run.sh"])
    assert files["logo.bin"].binary
    assert files['we"ird.txt'].status == "added"
