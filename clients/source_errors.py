"""Shared source-installation failures for imported and directly executed CLIs."""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path


class Refused(Exception):
    """An actionable failure, without a traceback."""


COMMIT = re.compile(r"[0-9a-f]{40}")
LAUNCHER_END = 'source_runtime.py" --root "$root" "$@"\n'  # its last line, of every installer so far


def source_commit(root: Path) -> str | None:
    """The commit `source/` stands on, or None when Git does not say it either."""
    git = root / "source/.git"
    try:
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
        if head.startswith("ref: "):
            head = (git / head.removeprefix("ref: ")).read_text(encoding="utf-8").strip()
        if COMMIT.fullmatch(head):
            return head
    except (OSError, ValueError):
        pass  # packed by `git gc`, or a newer way to store branches: only Git knows it
    try:
        head = subprocess.run(
            ["git", f"--git-dir={git}", "rev-parse", "--verify", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout.strip()
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return head if COMMIT.fullmatch(head) else None


def half_updated(root: Path) -> bool:
    """CL-915. The launcher says what is installed: `unfinished` from before the first change until
    the end, or a commit, which must be the one of `source/`. Without that line an older installer
    finished. An empty or cut-off launcher refuses. What cannot be read never blocks.
    """
    try:
        launcher = (root / "crewhub").read_text(encoding="utf-8")
        if LAUNCHER_END not in launcher + "\n":  # (somebody may have added a line)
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


def way_out(root: Path, *, service: bool = False) -> tuple[str, str]:
    """The command that runs the installer again, and the one that copies the database and starts.
    Not through the launcher: that can be the broken part."""
    own = root / "source/services/api/.venv/bin/python"
    python = own if own.exists() else sys.executable
    runner = shlex.join([str(python), str(root / "source/clients/source_runtime.py")])
    folder = shlex.quote(str(root))
    script = shlex.quote(str(root / "source/scripts/install-source.sh"))
    installer = f"bash {script} --dir {folder}"
    loaded = service or service_plist(root).exists() or (root / ".service-orphan.plist").exists()
    if sys.platform == "darwin" and loaded:
        # launchd keeps it trying, and the installer refuses beside it.
        installer = f"{runner} --root {folder} service stop && {installer} --service"
    return installer, f"{runner} --root {folder} start --after-backup"


def refuse_half_update(root: Path, *, service: bool = False) -> None:
    if not half_updated(root):
        return
    installer, after_backup = way_out(root, service=service)
    raise Refused(
        "an update stopped halfway. Nothing was started and your data was not opened. "
        "Run the installer again:\n"
        f"    {installer}\n"
        "If that cannot be done now (no network), this copies the database first and then "
        "tries to start what is there:\n"
        f"    {after_backup}"
    )
