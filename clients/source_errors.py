"""Shared source-installation failures for imported and directly executed CLIs."""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shlex
import sqlite3
import subprocess
import sys
from pathlib import Path


class Refused(Exception):
    """An actionable failure, without a traceback."""


COMMIT = re.compile(r"[0-9a-f]{40}")
PROGRAM_NOTE = "crewhub-commit"  # in `.venv`: install-source.sh writes it
LAUNCHER_END = 'source_runtime.py" --root "$root" "$@"'  # its last line, of every installer so far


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
        if LAUNCHER_END not in launcher:  # (somebody may have added a line)
            return True
        found = re.search(r"^# installed: (.*)$", launcher, re.MULTILINE)
        if found and COMMIT.fullmatch(found[1]):
            return source_commit(root) not in (None, found[1])
        return bool(found) and found[1] == "unfinished"
    except (OSError, ValueError):
        return False


def installed_commit(root: Path) -> str | None:
    """The commit the program itself (`.venv`) was built from. The installer takes this note away
    before it changes the program and writes it after, so without one nobody knows."""
    note = root / "source/services/api/.venv" / PROGRAM_NOTE
    try:
        said = note.read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None
    return said if COMMIT.fullmatch(said) else None


def refuse_newer_plugins(root: Path) -> None:
    """CL-919. `start --after-backup` in the middle of an update: `source/plugins` is the new
    version already, the program may not be. Then no migration of a plugin may wait there: the
    program would run it, and the version it belongs to would not be the one that runs."""
    if not half_updated(root):
        return
    program = installed_commit(root)
    if program and program == source_commit(root):
        return
    folders: dict[str, int] = {}
    for file in (root / "source/plugins").glob("*/migrations/*.sql"):
        folders[file.parts[-3]] = folders.get(file.parts[-3], 0) + 1
    database = root / "data/state/crewhub.db"
    if not folders or not database.exists():
        return
    try:
        with contextlib.closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as db:
            table = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'plugin_schema'"
            applied = (
                dict(db.execute("SELECT plugin_id, version FROM plugin_schema"))
                if db.execute(table).fetchone()
                else {}
            )
    except sqlite3.Error as exc:
        raise Refused(f"the database could not be read: {exc}. Nothing was started") from exc
    newer = sorted(name for name, count in folders.items() if count > applied.get(name, 0))
    if not newer:
        return
    git = f"git -C {shlex.quote(str(root / 'source'))}"
    launcher = root / "crewhub"
    text = launcher.read_text(encoding="utf-8", errors="replace") if launcher.exists() else ""
    old = re.search(r"^# installed: ([0-9a-f]{40})$", text, re.MULTILINE)
    back = (
        f"    {git} checkout {old[1]}\n"
        if old
        else f"    {git} reflog\n  lists the commits; check the one you had out with `git checkout`.\n"
    )
    raise Refused(
        "`source/` is newer than the installed program, and these plugins would change the "
        f"database for the newer one: {', '.join(newer)}. Nothing was started and your data was "
        "not changed.\n"
        f"- Go on: run the installer again:\n    {way_out(root)[0]}\n"
        f"- Or go back to the version you had, also without a network:\n{back}"
        f"  Then try again:\n    {way_out(root)[1]}"
    )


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
