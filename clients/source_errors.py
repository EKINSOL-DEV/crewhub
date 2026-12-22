"""Shared source-installation failures for imported and directly executed CLIs."""

from __future__ import annotations

import hashlib
import os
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
    finished. An empty or cut-off launcher refuses. What cannot be read never blocks.
    """
    try:
        launcher = (root / "crewhub").read_text(encoding="utf-8")
        if not launcher.endswith(LAUNCHER_END):
            return True
        found = re.search(r"^# installed: (.*)$", launcher, re.MULTILINE)
        if found and COMMIT.fullmatch(found[1]):
            return source_commit(root) not in (None, found[1])
        return bool(found) and found[1] == "unfinished"
    except (OSError, ValueError):
        return False


def service_plist(root: Path) -> Path:
    """Where the macOS service of this installation stands, when it has one."""
    label = "dev.crewhub.source." + hashlib.sha256(os.fsencode(root)).hexdigest()[:16]
    return Path.home().resolve() / "Library/LaunchAgents" / f"{label}.plist"


def refuse_half_update(root: Path, *, service: bool = False) -> None:
    if not half_updated(root):
        return
    # Not through the launcher: that can be the broken part.
    runner = f'"{sys.executable}" "{root}/source/clients/source_runtime.py" --root "{root}"'
    stop = option = ""
    if service or service_plist(root).exists():
        # launchd keeps it trying, and the installer refuses beside it.
        stop, option = f"{runner} service stop && ", " --service"
    raise Refused(
        "an update stopped halfway. Nothing was started and your data was not opened. "
        "Run the installer again:\n"
        f'    {stop}bash "{root}/source/scripts/install-source.sh" --dir "{root}"{option}\n'
        "If that cannot be done now (no network), this copies the database first and then "
        "tries to start what is there:\n"
        f"    {runner} start --after-backup"
    )
