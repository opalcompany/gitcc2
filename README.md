# gitcc

A small, native Git client for GNOME, for everyday work: commit, push, compare and
merge branches, browse files, start repositories, and work on **groups of
repositories as if they were one**. Inspired by the JetBrains commit and push
windows. Python, GTK 4 and libadwaita; Git itself does the work, through the `git`
command you already have.

Runs on Linux, on macOS (Homebrew) and on Windows inside WSL: see [Install](#install).

## What it does

- **Workspace**: a tree of your changes with a checkbox per file and folder (the
  checkbox *is* the staged state), filters by kind and name (it starts with the
  files still to work on), "Will be committed" with the file types at a glance.
  Every row ends with a three-letter code (`mod`, `new`, `del`, `add`, `ren`…;
  `mod+` when only part of a change is staged), and ignored files say where their
  rule is: `exl` only in this copy, `ign` a `.gitignore`, `exg` your global
  excludes file. Next to it, each file's Changes (a clear diff: titles per file
  and hunk, line numbers, changed words highlighted), Content, Versions on other
  branches and remotes ("Use this version…") and History. Ignore… with the exact
  line it writes, Undo last commit. Each list has its own zoom (− 100% +).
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

gitcc needs **Git ≥ 2.40**, **GTK ≥ 4.14**, **libadwaita ≥ 1.5**,
**GtkSourceView 5**, and [uv](https://docs.astral.sh/uv/), which installs Python
3.13 and the Python packages (pinned in `uv.lock`, in a private `.venv` inside the
gitcc folder: nothing is installed system-wide by uv). Four steps on every system:

1. install the libraries and uv (below, for your system);
2. get gitcc and build its Python packages once:

   ```sh
   git clone <this repository> gitcc
   cd gitcc
   uv sync          # the first time builds PyGObject and pycairo: about a minute
   ```

3. check that everything is there, without opening a window:

   ```sh
   uv run gitcc --check
   ```

   It lists every component with ✓ or ✗ and, for what is missing, the command
   that installs it. It shows versions and the kind of system only (no names or
   paths), so you can paste it when asking for help.
4. start it: `uv run gitcc`, or `uv run gitcc /path/to/a/repository`.

### Ubuntu 24.04 or newer (and Debian-based systems with libadwaita ≥ 1.5)

```sh
sudo apt install gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-gtksource-5 librsvg2-common \
    libgirepository-2.0-dev libcairo2-dev pkg-config gcc git
sudo snap install astral-uv --classic
```

Ubuntu 22.04 has libadwaita 1.1, too old: use 24.04 or newer.

### Other Linux

The same libraries under your distribution's names, with libadwaita ≥ 1.5 and
Git ≥ 2.40. Fedora 40 or newer:

```sh
sudo dnf install gtk4 libadwaita gtksourceview5 gobject-introspection-devel \
    cairo-devel pkgconf gcc git
```

uv: from your distribution if it packages it, else from the Snap Store
(`sudo snap install astral-uv --classic`) where snap is available.

### Windows (WSL)

gitcc runs inside **WSL**, the Linux that Windows 11 includes, and its window
appears on the Windows desktop like any other. Inside WSL it is the Ubuntu version,
with the same protections.

1. **Install WSL with Ubuntu 24.04.** In PowerShell as administrator:

   ```powershell
   wsl --install -d Ubuntu-24.04
   ```

   Restart when asked, open "Ubuntu 24.04" from the Start menu and choose a Linux
   user name and password. Windows 11 is needed for windows of Linux programs
   (WSLg); on an older WSL, `wsl --update` first.
2. **Inside the Ubuntu terminal**, the Ubuntu commands above. If
   `sudo snap install astral-uv --classic` says that snap is not running, turn on
   systemd once and restart WSL:

   ```sh
   printf '[boot]\nsystemd=true\n' | sudo tee /etc/wsl.conf
   ```

   then, in PowerShell, `wsl --shutdown`, and open Ubuntu again.
3. **Keep gitcc and your repositories in your Linux home folder** (`~/…`), not under
   `/mnt/c/…`: Git is much slower on the Windows drives, and file permissions
   there are not kept, so gitcc's private files would not stay private (gitcc
   warns about both). Windows still reaches your Linux files in File Explorer,
   under "Linux".
4. **Git and SSH inside WSL are separate from Windows'**: set your identity
   (gitcc asks for it, or `git config --global user.name …`), and create an SSH
   key in WSL (`ssh-keygen -t ed25519`) or copy yours into `~/.ssh` there, with
   `chmod 600` on the private key.
5. Then the four steps above: clone in `~`, `uv sync`, `uv run gitcc --check`,
   `uv run gitcc`.

If `--check` says "Display: none", WSL cannot open windows: update WSL
(`wsl --update` in PowerShell) on Windows 11.

### macOS

Should work, but is not tested regularly: the test suite runs on Linux. Reports
are welcome (with the output of `uv run gitcc --check`).

1. Install [Homebrew](https://brew.sh) if you do not have it, then:

   ```sh
   brew install gtk4 libadwaita gtksourceview5 gobject-introspection cairo pkgconf git \
       adwaita-icon-theme librsvg uv
   ```

2. **Use Homebrew's Git.** The Git shipped by Apple is older than 2.40.
   `git --version` must say 2.40 or newer; if it does not, put Homebrew first in
   `PATH` (Homebrew's installer prints how; usually
   `eval "$(brew shellenv)"` in `~/.zprofile`) and open a new terminal.
3. **Before the first `uv sync`**, so that PyGObject and pycairo find Homebrew's
   libraries while they are built:

   ```sh
   export PKG_CONFIG_PATH="$(brew --prefix)/lib/pkgconfig"
   ```

4. Then the four steps above. gitcc finds Homebrew's GTK type libraries by
   itself (in `/opt/homebrew` or `/usr/local`); only if you installed Homebrew
   elsewhere, set `GI_TYPELIB_PATH="$(brew --prefix)/lib/girepository-1.0"`.

Shortcuts use ⌘ where Linux uses Ctrl. The window keeps GNOME's look.

### If your system cannot run it directly

A virtual machine with **Ubuntu 24.04 Desktop** runs gitcc exactly as on Linux,
following the Ubuntu steps: on a Mac with [UTM](https://mac.getutm.app) (free) or
Parallels, on Windows with Hyper-V or VirtualBox. Your repositories then live in the
virtual machine, or in a folder shared with it.

### When something goes wrong

- `uv run gitcc --check` says what is missing and how to install it.
- `uv sync` fails while building **pycairo** or **PyGObject**: the development
  files are missing (`libcairo2-dev`, `libgirepository-2.0-dev`, `pkg-config`, `gcc`
  on Ubuntu; on macOS, `PKG_CONFIG_PATH` above).
- "Namespace Adw not available" or a libadwaita older than 1.5: the system's
  libadwaita is missing or too old (Ubuntu 22.04: use 24.04).
- When asking for help, paste the output of `uv run gitcc --check`.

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
fetch / pull / push, Ctrl+` console, Ctrl+F search the console, Ctrl++ / Ctrl+− /
Ctrl+0 zoom the list you are in.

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
