"""gitcc: a lightweight Git client for GNOME. See CLAUDE.md for the full specification."""

APP_ID = "io.dodo.eggs.gitcc"
APP_NAME = "gitcc"
VERSION = "0.1.0"


def main() -> int:
    """Entry point of the `gitcc` command (see [project.scripts] in pyproject.toml).

    The self-check runs first, before gitcc.main selects the GTK versions at import
    time: a missing or too old dependency gives one clear message (CLAUDE.md §4.14).
    """
    from gitcc import selfcheck

    if not selfcheck.run():
        return 1
    from gitcc.main import main as run

    return run()