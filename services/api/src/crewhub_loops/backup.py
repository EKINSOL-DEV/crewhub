"""SQLite online backup: `python -m crewhub_loops.backup` writes `<state>/backup/crewhub-<UTC>.db`.

Keeps the newest 7 of this database, and two of each other one: a database that was made anew never
pushes out the copies with the work in it. Uses the sqlite3 backup API, so it is consistent while
the API writes (WAL).
The copy is written under a temporary name, integrity-checked, then renamed; a failed run leaves
no partial file that counts as a backup.
"""

import os
import re
import sqlite3
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from crewhub_loops import checked_copy
from crewhub_loops.settings import Settings

KEEP = 7
_NAME_RE = re.compile(r"^crewhub-\d{8}T\d{6}Z\.db$")


def _births(folder: Path) -> list[tuple[Path, str | None]]:
    """The copies of this program with the database each is of, the oldest first."""
    found = sorted(p for p in folder.iterdir() if _NAME_RE.match(p.name))
    return [(p, checked_copy.born(p)) for p in found]


def backup(
    db_path: Path, backup_dir: Path, *, keep: int = KEEP, now: datetime | None = None
) -> Path:
    """Copy `db_path` into `backup_dir`, prune to the newest `keep` backups, return the new file."""
    if not db_path.is_file():
        raise FileNotFoundError(f"database not found: {db_path}")
    # Nothing readable by others at any moment: private directory, private temp file, private umask
    # for SQLite's own side files (-journal).
    old_umask = os.umask(0o077)
    try:
        backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        backup_dir.chmod(0o700)
        stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
        final = backup_dir / f"crewhub-{stamp}.db"
        # mkstemp creates the file exclusively, 0600, with a unique name, before SQLite opens it.
        fd, tmp_name = tempfile.mkstemp(prefix=f".crewhub-{stamp}.", suffix=".tmp", dir=backup_dir)
        os.close(fd)
        tmp = Path(tmp_name)
        src = dst = None
        try:
            src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)
            dst = sqlite3.connect(tmp)
            src.backup(dst)
            result = dst.execute("PRAGMA integrity_check").fetchone()[0]
            if result != "ok":
                raise sqlite3.DatabaseError(f"integrity_check failed on the backup: {result}")
            # A single-file, non-WAL copy restores by plain file copy.
            dst.execute("PRAGMA journal_mode = DELETE")
        except BaseException:
            for conn in (dst, src):
                if conn is not None:
                    conn.close()
            tmp.unlink(missing_ok=True)
            raise
        dst.close()
        src.close()
        tmp.chmod(0o600)
        tmp.replace(final)
    finally:
        os.umask(old_umask)
    for old in checked_copy.spare(_births(backup_dir), checked_copy.born(final), keep):
        if old != final:  # (the clock went back: it has the oldest name)
            old.unlink()
    return final


def main() -> int:
    settings = Settings()
    try:
        path = backup(settings.db_path, settings.state_dir / "backup")
    except (OSError, sqlite3.Error) as exc:
        print(f"backup failed: {exc}", file=sys.stderr)
        return 1
    print(f"backup ok: {path}")
    others = checked_copy.about_others(_births(path.parent), checked_copy.born(path))
    if others:
        print(f"backup: {others}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
