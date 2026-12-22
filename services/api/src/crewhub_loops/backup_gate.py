"""CL-536 slice 1: no migration without a fresh, verified backup (the SERVICE profile only).

The container road keeps its own pre-deploy snapshot (docs/deploy.md) and is not touched by this
module. In the service profile (`CHL_SERVICE_PROFILE=1`) the migrator refuses to run a pending
migration unless `CHL_BACKUP_PROOF_FILE` names a proof the launcher made a moment ago, after it
made and verified the archive. The proof is a small JSON file next to the archive:

    {"v": 1, "schema": <user_version of the database when the archive was made>,
     "archive": "<file name beside the proof>", "size": <bytes of the archive>,
     "sha256": "<64 hex of the archive>", "created": "<UTC, YYYY-MM-DDTHH:MM:SSZ>"}

It must be a private regular file of this user (0600 or tighter, one link, no link followed, at
most 4 KiB), not older than 15 minutes, for exactly the schema the database is at now, and the
archive it names must exist beside it AND be exactly what the proof says: its size and its
sha256 are computed here and compared. It is consumed (removed) after the migrations succeed: one
proof, one run. A fresh database (schema 0) has nothing to back up and needs none.
"""

import hashlib
import json
import os
import re
import sqlite3
import stat
import time
from datetime import UTC, datetime
from pathlib import Path

from crewhub_loops.db.migrate import MIGRATIONS_DIR, current_version, discover, migrate_fresh_aware
from crewhub_loops.migration_copy import BackupGateRefused as BackupGateRefused
from crewhub_loops.migration_copy import make, wanted
from crewhub_loops.settings import Settings

PROOF_MAX_AGE_S = 15 * 60
PROOF_MAX_BYTES = 4096
SHA_RE = re.compile(r"[0-9a-f]{64}")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def _refuse(why: str) -> BackupGateRefused:
    return BackupGateRefused(
        f"migrations: REFUSED: the database needs a migration and {why}. No backup, no"
        " migration: start the service with `crewhub service start` (it makes the backup first)."
        " Nothing was changed."
    )


def check(settings: Settings, have: int, known: int, *, now: float | None = None) -> None:
    """Raise `BackupGateRefused` unless no migration is pending or the proof is good. Only the
    service profile is held to it."""
    if not settings.service_profile or have == 0 or have >= known:
        return
    path = settings.backup_proof_file
    if path == Path():
        raise _refuse("no backup proof was given (CHL_BACKUP_PROOF_FILE)")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        raise _refuse("the backup proof file cannot be opened") from None
    try:
        st = os.fstat(fd)
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.getuid()
            or st.st_nlink != 1
            or st.st_mode & 0o077
        ):
            raise _refuse("the backup proof is not a private file of this user")
        if st.st_size > PROOF_MAX_BYTES:
            raise _refuse("the backup proof is too large")
        raw = os.read(fd, PROOF_MAX_BYTES + 1)
    finally:
        os.close(fd)
    try:
        rec = json.loads(raw.decode("utf-8"))
        ok = (
            rec["v"] == 1
            and isinstance(rec["schema"], int)
            and isinstance(rec["size"], int)
            and SHA_RE.fullmatch(rec["sha256"]) is not None
            and NAME_RE.fullmatch(rec["archive"]) is not None
        )
        created = (
            datetime.strptime(rec["created"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()
        )
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        raise _refuse("the backup proof is not in the expected form") from None
    if not ok:
        raise _refuse("the backup proof is not in the expected form")
    if rec["schema"] != have:
        raise _refuse(
            f"the backup proof is for schema {rec['schema']} but the database is at schema {have}"
        )
    age = (time.time() if now is None else now) - created
    if age > PROOF_MAX_AGE_S or age < -60:
        raise _refuse("the backup proof is not fresh (older than 15 minutes)")
    _verify_archive(path.parent / rec["archive"], rec["size"], rec["sha256"])


def _verify_archive(archive: Path, size: int, sha256: str) -> None:
    """The archive is what the proof says: a plain file of exactly this size and digest."""
    try:
        fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        raise _refuse("the archive the backup proof names is missing") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size == 0 or st.st_size != size:
            raise _refuse("the archive is not the plain file of the size the backup proof names")
        digest = hashlib.sha256()
        while chunk := os.read(fd, 1 << 20):
            digest.update(chunk)
    finally:
        os.close(fd)
    if digest.hexdigest() != sha256:
        raise _refuse("the archive does not match the backup proof (its sha256 differs)")


def migrate(
    conn: sqlite3.Connection,
    settings: Settings,
    directory: Path = MIGRATIONS_DIR,
    *,
    damaged_ok: bool = False,
) -> int:
    """`migrate_fresh_aware` behind the gate: the one call for the places that open the database.
    CL-926: outside the service profile an existing database is copied first (`migration_copy`)."""
    have, known = current_version(conn), len(discover(directory))
    check(settings, have, known)
    database = conn.execute("PRAGMA database_list").fetchone()[2]  # empty: in memory

    def copy(start: int, end: int) -> None:
        folder = settings.state_dir / "backup"
        make(Path(database), folder, f"migration-{start}-to-{end}", damaged_ok)

    before = copy if have and database and wanted(settings) else None
    version = migrate_fresh_aware(conn, directory, before)
    if settings.service_profile and have < known and settings.backup_proof_file != Path():
        try:
            settings.backup_proof_file.unlink()  # one proof, one run
        except OSError:
            pass
    return version
