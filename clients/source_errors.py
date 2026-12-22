"""Shared source-installation failures for imported and directly executed CLIs."""

from __future__ import annotations

import re
import sys
from pathlib import Path


class Refused(Exception):
    """An actionable failure, without a traceback."""


COMMIT = re.compile(r"[0-9a-f]{40}")
LAUNCHER_END = 'source_runtime.py" --root "$root" "$@"\n'  # of every installer so far


def source_commit(root: Path) -> str | None:
    """The commit `source/` stands on, or None when its files do not say it plainly."""
    git = root / "source/.git"
    head = (git / "HEAD").read_text(encoding="utf-8").strip()
    if head.startswith("ref: "):
        ref = head.removeprefix("ref: ")
        try:
            head = (git / ref).read_text(encoding="utf-8").strip()
        except FileNotFoundError:  # `git gc` puts the branches together in one file
            packed = (git / "packed-refs").read_text(encoding="utf-8")
            head = next((x[:40] for x in packed.splitlines() if x[41:] == ref), "")
    return head if COMMIT.fullmatch(head) else None


def half_updated(root: Path) -> bool:
    """CL-915. The launcher says what is installed: `unfinished` from before the first change until
    the end, or a commit, which must be the one of `source/`. Without that line an older installer
    finished, if the launcher is whole. What cannot be read never blocks: only a sure sign does.
    """
    try:
        launcher = (root / "crewhub").read_text(encoding="utf-8")
        found = re.search(r"^# installed: (.*)$", launcher, re.MULTILINE)
        if not found:
            return not launcher.endswith(LAUNCHER_END)  # empty, or cut off by a full disk
        if COMMIT.fullmatch(found[1]):
            return source_commit(root) not in (None, found[1])
        return found[1] == "unfinished"
    except (OSError, ValueError):
        return False


def refuse_half_update(root: Path, *, service: bool = False) -> None:
    if not half_updated(root):
        return
    stop = option = ""
    if service:  # launchd keeps it trying, and the installer refuses beside it. Not through the
        # launcher: that can be the broken part.
        runner = f'"{sys.executable}" "{root}/source/clients/source_runtime.py" --root "{root}"'
        stop, option = f"{runner} service stop && ", " --service"
    raise Refused(
        "an update stopped halfway. Nothing was started and your data was not opened. "
        "Run the installer again:\n"
        f'    {stop}bash "{root}/source/scripts/install-source.sh" --dir "{root}"{option}\n'
        "If that cannot be done now (no network), this copies the database first and then "
        "tries to start what is there:\n"
        f'    "{root}/crewhub" start --after-backup'
    )
