"""Shared source-installation failures for imported and directly executed CLIs."""

from __future__ import annotations

import re
from pathlib import Path


class Refused(Exception):
    """An actionable failure, without a traceback."""


COMMIT = re.compile(r"[0-9a-f]{40}")


def source_commit(root: Path) -> str | None:
    """The commit `source/` stands on, or None when its files do not say it plainly."""
    git = root / "source/.git"
    head = (git / "HEAD").read_text(encoding="utf-8").strip()
    if head.startswith("ref: refs/heads/"):
        head = (git / head.removeprefix("ref: ")).read_text(encoding="utf-8").strip()
    return head if COMMIT.fullmatch(head) else None


def half_updated(root: Path) -> bool:
    """CL-915. The installer writes `unfinished` before it changes anything, and the installed
    commit as its very last step. Half updated is: that word, or a `source/` that stands on another
    commit than the installed one. Whatever cannot be read counts as whole: only a sure sign blocks.
    """
    mark, launcher = root / ".crewhub-source-install", root / "crewhub"
    try:
        installed = mark.read_text(encoding="utf-8").strip()
        if installed == "unfinished":
            # An older installer does not know the word and leaves it, but every installer ends
            # with the launcher: a launcher newer than the mark means that one finished.
            return not (
                launcher.exists() and launcher.stat().st_mtime_ns > mark.stat().st_mtime_ns
            )
        if COMMIT.fullmatch(installed):
            return source_commit(root) not in (None, installed)
    except (OSError, ValueError):
        pass
    return False  # empty: made by an older installer


def refuse_half_update(root: Path, *, service: bool = False) -> None:
    if not half_updated(root):
        return
    option = " --service" if service else ""
    raise Refused(
        "an update stopped halfway. Nothing was started and your data was not opened. "
        "Run the installer again:\n"
        f'    bash "{root}/source/scripts/install-source.sh" --dir "{root}"{option}\n'
        "If that cannot be done now (no network), this copies the database first and then "
        "tries to start what is there:\n"
        f'    "{root}/crewhub" start --after-backup'
    )
