# gitcc

A small, native Git client for GNOME, for everyday work: commit, push, compare and
merge branches, browse files, start repositories, and work on **groups of
repositories as if they were one**. Inspired by the JetBrains commit and push
windows. Python, GTK 4 and libadwaita; Git itself does the work, through the `git`
command you already have.

## What it does

- **Workspace**: a tree of your changes with a checkbox per file and folder (the
  checkbox *is* the staged state), filters by kind and name (it starts with the
  files still to work on), "Will be committed" with the file types at a glance.
  Next to it, each file's Changes (a clear diff: titles per file and hunk, line
  numbers, changed words highlighted), Content, Versions on other branches and
  remotes ("Use this version…") and History. Ignore… with the exact line it writes,
  Undo last commit.
- **Push**: exactly the commits and files that will be sent, every push URL, file
  types at a glance (click one to see its files), sensitive files flagged before
  anything leaves. The default remote branch is Git's upstream, and "Make default…"
  changes it.
- **Branches**: two branches side by side, commits in one list by time, shared
  history linked by colored tabs, an explorer window to browse and compare commit
  by commit, Pick commits (cherry-pick) with a dry run first, new / delete branch.
- **Merge…**: one window where you choose by the result, each way drawn before
  anything happens: move forward, keep both histories, pack into one commit
  (squash), or take the remote branch. A dry run says whether conflicts are
  expected. You can merge into a branch you are not on without touching your
  files. Then, if you tick them, the next steps follow one by one, each numbered
  ("Step 2 of 3"): commit the pack, switch, delete the source, open the Push page,
  or merge back after a pack so the next pack counts only new work.
- **A summary before every commit, push and merge**: what goes where, the files by
  type, who you are, every push URL, and warnings first (then Enter cancels).
- **Init**: clone, or create a repository with a remote (a bare repository on a NAS,
  a folder that accepts pushes, or an existing URL), showing every command first.
- **Groups**: repositories in named, colored groups in the sidebar. A **linked
  group** works like one repository: one branch, one commit across projects, one
  push, one merge, all or nothing, with the same summaries and steps. The group's
  rows in the sidebar show each project's commits to push and pull, and a click
  narrows the pages to the projects you pick; "Open alone" opens one project by
  itself.
- **Command console**: every git command gitcc runs, with its output, kept as a
  per-repository history.

Always visible, as one sentence at the top: the identity you commit with, the
current branch, and the remote branch you compare with and push to.

## Your files stay on your machine

The content of your files leaves the computer **only when you push**, only to the
push URLs shown on the Push page, and only the commits and branch shown there. To
keep that true:

- gitcc reaches the network only for commands you start: fetch, pull, push, clone,
  "Test connection". No background fetch, no telemetry, no update check.
- **https is off by default** (turn it on from the console bar); `http://` is always
  refused; SSH and local paths work out of the box. Credentials in URLs are refused
  when typed and hidden wherever a URL is shown.
- **Hooks and Git LFS are off** in every repository until you turn them on.
- Settings in a repository's own configuration that run programs (filters, diff
  drivers, `core.sshCommand`, credential helpers…) stay off until you review them and
  trust that repository. Until then, settings that could send data elsewhere block
  fetch, pull and push.
- A push URL gitcc has not pushed to before is confirmed first; if anything changes
  between what you saw and the push (a URL, also a hidden part of it, the commits,
  the remote branch), nothing is pushed. Never a force push.
- Files on disk that Git does not track, like an ignored local `.env`, are never
  replaced without being listed first: switching, merging, overwriting and picking
  commits either list them or refuse.
- gitcc writes only in its own data folder (private) and where you ask it to (your
  repositories, `.gitignore`); it never changes your global Git configuration.
- SSH keys stay yours: gitcc never runs `ssh-add` and never asks for a passphrase.
  If your key has one, your ssh-agent (or the system's ssh-askpass) asks, as for
  `git push` in a terminal.

## Install

You need **Git ≥ 2.40**, **GTK ≥ 4.14**, **libadwaita ≥ 1.5**, **GtkSourceView 5**,
and [uv](https://docs.astral.sh/uv/) (it installs Python 3.13 and the Python
packages, pinned in `uv.lock`). gitcc checks the versions at start and says what to
install if something is missing.

### Ubuntu 24.04 or newer

```sh
sudo apt install gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-gtksource-5 librsvg2-common \
    libgirepository-2.0-dev libcairo2-dev pkg-config gcc git
sudo snap install astral-uv --classic
```

### Other Linux

The same libraries under your distribution's names (Fedora: `gtk4 libadwaita
gtksourceview5 gobject-introspection-devel cairo-devel pkgconf gcc git`), with
libadwaita ≥ 1.5 and Git ≥ 2.40.

### macOS

Should work, but is not tested regularly: the test suite runs on Linux. Reports
are welcome.

```sh
brew install gtk4 libadwaita gtksourceview5 gobject-introspection cairo pkgconf git \
    adwaita-icon-theme librsvg uv
```

Apple's Git is older than 2.40: put Homebrew's first in `PATH`. If building PyGObject
does not find Homebrew's libraries, or the typelibs are not found at start:

```sh
export PKG_CONFIG_PATH="$(brew --prefix)/lib/pkgconfig"
export GI_TYPELIB_PATH="$(brew --prefix)/lib/girepository-1.0"
```

### Windows

Not supported.

## Run

```sh
git clone <this repository> gitcc
cd gitcc
uv sync
uv run gitcc              # or: uv run gitcc /path/to/a/repository
```

The first `uv sync` builds PyGObject and pycairo, which takes a minute.

## Configuration

Preferences are in `config.toml` in gitcc's **data folder** (by default `data` next
to `src`; the console bar shows it and can move it). The file is written on first
start with every option and a comment; *Menu → Reload configuration* applies changes
without a restart. Among the options: colors (branches, groups, file kinds, diff,
commit authors, commits to push and pull), the warning about sensitive file names,
protected branches, the projects folder, the default branch name.

App state (window size, groups, trusted repositories, known push URLs) is in
`settings.json` next to it; command histories in `history/`. All of it is private to
your user.

## Keyboard

Ctrl+? shows every shortcut (⌘ instead of Ctrl on macOS). A few: Alt+1…4 pages
(Workspace, Push, Branches, Init), Ctrl+O open repository, Ctrl+Shift+O open a
folder's repositories as a group, Ctrl+K search repositories, F9 sidebar, Ctrl+R
refresh, Ctrl+L write the commit message, Ctrl+Enter commit, Ctrl+Shift+F / L / P
fetch / pull / push, Ctrl+` console, Ctrl+F search the console.

## Development

```sh
uv run pytest
```

The tests cover the logic (git handling, parsing, dry runs, groups, configuration,
the security rules) against temporary repositories; they need no display and no
network. The last lines say when the run started and ended.

## License
Copyright © 2026 OPAL S.r.L.

gitcc is free software: you can redistribute it and/or modify it under the terms
of the GNU General Public License as published by the Free Software Foundation,
either version 3 of the License, or (at your option) any later version.

gitcc is distributed in the hope that it will be useful, but WITHOUT ANY
WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
PARTICULAR PURPOSE. See the [LICENSE](LICENSE) file for details.

Author: Carlo Caligaris. Contact: <c2.7182@gmail.com>.
