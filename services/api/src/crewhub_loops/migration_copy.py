"""CL-926: a checked copy of the database before a migration changes it.

Something will migrate (the program, or a plugin that already has tables here), so copy. The copy
is made inside the write lock of the migration (`db/migrate.py`, `before`), so nobody writes between
the two. The signed service, the desktop app and a deploy that makes its own backup do without it.

An update has ended when the server has started, plugins included. Until then its first copy never
goes, however often a start fails; a start that fails again replaces only its own later copy. So a
series of failures takes the room of two copies, and one more for every other plugin that failed.
At the end the one from before the update becomes `kept-before-...`; the newest two of those stay.
"""

import logging
import re
import shlex
import shutil
import sqlite3
import sys
import time
from collections.abc import Iterable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from crewhub_loops import checked_copy
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import current_version, discover
from crewhub_loops.owner_lock import OwnerLock
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.settings import Settings

log = logging.getLogger(__name__)

MARGIN = 200 << 20
BUILD = 500 << 20  # what the installer itself may use between its check and the first start
KEEP = 2
OURS = re.compile(
    r"before-(?:migration-(\d+)-to-\d+|plugins-at-(\d+)-(.+))-(\d{8}T\d{6}Z)\.db", re.ASCII
)
WAY_BACK = (
    "The way back: check out the version you had and run the installer again (with Docker:"
    ' "Go back to the version you had" in docs/compose.md).'
)
HOW_DAMAGED = (
    "`crewhub start --migrate-damaged` (the macOS service: `crewhub service restart"
    " --migrate-damaged`; with Docker: the command in docs/compose.md)"
)
RISK = (
    "what is damaged can get lost for good, or the migration can fail; a copy of the damaged"
    " database is kept"
)
DAMAGED = (
    "migrations: REFUSED: your database was damaged already, before this update. Nothing was"
    f" changed. {WAY_BACK} To migrate it all the same, once: {HOW_DAMAGED}. The risk: {RISK}."
)


class BackupGateRefused(RuntimeError):  # noqa: N818 (the name the design uses)
    """A migration is pending and there is no good backup: the server does not start."""


def wanted(settings: Settings) -> bool:
    return settings.migration_copy == "on" and not settings.service_profile


def plugins_to_migrate(conn: sqlite3.Connection, directory: Path) -> list[tuple[str, Path]]:
    """The plugins with tables here whose folder brings more migrations than were applied. A
    folder the start refuses is the start's to name: nothing of it migrates."""
    from crewhub_loops.plugins import loader  # noqa: PLC0415 - only when there is a database
    from crewhub_loops.plugins.check import read_kept  # noqa: PLC0415

    removed, kept = read_kept(conn)
    if not kept:
        return []
    try:
        found, _left_out = loader.judge(directory, removed, kept)
        applied = dict(conn.execute("SELECT plugin_id, version FROM plugin_schema").fetchall())
        return [
            (m.id, folder)
            for folder, m in found
            if len(discover(folder / "migrations")) > applied.get(m.id, sys.maxsize)
        ]
    except (PluginError, ValueError):
        return []


def is_pending(conn: sqlite3.Connection, plugins: Path) -> bool:
    have = current_version(conn)
    return 0 < have and (have < len(discover()) or bool(plugins_to_migrate(conn, plugins)))


def refuse_without_room(database: Path, folder: Path, *, extra: int = 0) -> int:
    """The size of the database in bytes, or a refusal."""
    wal = database.with_name(database.name + "-wal")
    data = database.stat().st_size + (wal.stat().st_size if wal.exists() else 0)
    need, free = 2 * data + MARGIN + extra, shutil.disk_usage(folder).free
    if free < need:
        raise BackupGateRefused(
            f"migrations: REFUSED: not enough room for a copy of the database: {need >> 20} MB"
            f" needed, {free >> 20} MB free in {folder}. Nothing was changed. Make room and start"
            f" again. {WAY_BACK}"
        )
    return data


def make(database: Path, folder: Path, what: str, damaged_ok: bool = False) -> Path:
    """The checked copy `before-<what>-<UTC>.db`. The caller holds the write lock of `database`."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    (folder / checked_copy.TMP).unlink(missing_ok=True)  # half a copy would take the room it needs
    size = refuse_without_room(database, folder)
    shown = f"{size / 1e9:.1f} GB" if size >= 1e9 else f"{size / 1e6:.1f} MB"
    log.info("migrations: copying the database first, %s; this can take minutes", shown)
    began = time.monotonic()
    name = f"before-{what}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.db"
    try:
        final = checked_copy.copy(
            database, folder / name, if_damaged=folder / f"damaged-{name}" if damaged_ok else None
        )
    except checked_copy.Damaged:
        raise BackupGateRefused(DAMAGED) from None
    except checked_copy.CopyFailed:
        raise BackupGateRefused(
            "migrations: REFUSED: the copy of the database is not good, the database itself is."
            " Nothing was changed. Start again; when it happens again, look at the disk."
        ) from None
    if final.name != name:
        log.warning("migrations: the database was damaged already. The risk: %s", RISK)
    seconds = time.monotonic() - began
    log.info("migrations: the database is copied and checked in %.0f s: %s", seconds, final)
    made = _unfinished(folder)
    if mine := made.pop(final, None):  # (a damaged one replaces nothing)
        first = min(made, key=made.__getitem__, default=None)
        _remove(p for p, step in made.items() if step[::2] == mine[::2] and p != first)
    return final


Step = tuple[int, str, str]  # the schema it was made of, the time, the plugin ("": the program)


def _unfinished(folder: Path) -> dict[Path, Step]:
    """The copies of an update that has not ended. The smallest is the first one made."""
    found = {p: OURS.fullmatch(p.name) for p in folder.glob("before-*.db")}
    return {p: (int(m[1] or m[2]), m[4], m[3] or "") for p, m in found.items() if m}


def _from_before(folder: Path) -> Path | None:
    """The copy from before the update that has not ended: of the first step, the newest. (Somebody
    can have put the first one back, worked on, and tried the update again.)"""
    made = _unfinished(folder)
    if not made:
        return None
    first = min(made.values())
    return max((p for p in made if made[p][::2] == first[::2]), key=made.__getitem__)


def _remove(copies: Iterable[Path]) -> None:
    for old in copies:
        try:
            old.unlink()
        except OSError as exc:  # the next time tries again
            log.warning("migrations: %s could not be removed (%s)", old, type(exc).__name__)


def settle(folder: Path) -> None:
    """The server has started, plugins included: only now the update has ended. Keep the copy from
    before it, and the one before that."""
    first = _from_before(folder)
    if first is None:
        return
    _remove(p for p in _unfinished(folder) if p != first)
    try:
        first.rename(folder / f"kept-{first.name}")
    except OSError as exc:
        log.warning("migrations: %s could not be renamed (%s)", first, type(exc).__name__)
    kept = sorted(folder.glob("kept-before-*.db"), key=lambda p: p.name.rsplit("-", 1)[1])
    _remove(kept[:-KEEP])


def say_way_back(settings: Settings) -> None:
    """The migrations went well and then the server did not start, for example over a plugin."""
    folder = settings.state_dir / "backup"
    if _from_before(folder):
        log.error("the update has not ended. %s", _put_back(folder, settings.db_path))


def _put_back(folder: Path, database: Path) -> str:
    """The way back once a part of the update is in the database: the older version refuses it."""
    copy, live = _from_before(folder) or folder / "<the copy>", shlex.quote(str(database))
    return (
        "The way back: a part of the update is in your database already, so the version you had"
        " refuses it. Stop crewhub, check out that version, put the copy from before the update"
        f" back with `rm -f {live}-wal {live}-shm && cp {shlex.quote(str(copy))} {live}`, and run"
        ' the installer again (with Docker: "Go back to the version you had" in docs/compose.md).'
        " What you did after the copy is then gone."
    )


def is_due(settings: Settings) -> bool:
    """Whether a start would migrate an existing database. Read-only."""
    from crewhub_loops.plugins import loader  # noqa: PLC0415

    if not settings.db_path.is_file():
        return False
    try:
        with closing(checked_copy.read_only(settings.db_path)) as conn:
            return is_pending(conn, loader.plugins_dir(settings))
    except sqlite3.Error as exc:
        if getattr(exc, "sqlite_errorcode", 0) & 0xFF in (
            sqlite3.SQLITE_NOTADB,
            sqlite3.SQLITE_CORRUPT,
        ):
            raise BackupGateRefused(
                f"migrations: REFUSED: {settings.db_path} cannot be read as a database. Nothing was"
                " changed. Keep that file, and put a copy from the folder `backup` beside it, or"
                " your own backup, in its place."
            ) from None
        # the start opens it again and says what is wrong
        log.warning("migrations: could not look at the database (%s)", type(exc).__name__)
        return False


def run(settings: Settings, lock: OwnerLock | None, *, damaged_ok: bool = False) -> None:
    """The step before a start: copy and migrate, the program and its plugins, before anything
    listens. It wants the owner lock itself: between the copy and a plugin's own transactions
    nothing else keeps another server or start out. (Windows has no such lock.)"""
    from crewhub_loops import backup_gate  # noqa: PLC0415 - it imports this module
    from crewhub_loops.plugins import loader, migrations  # noqa: PLC0415

    if lock is None and sys.platform != "win32":
        raise ValueError("the owner lock is held through this step")
    folder, way = settings.state_dir / "backup", WAY_BACK
    if not is_due(settings):
        return
    db = Database(settings.db_path, busy_timeout_ms=settings.busy_timeout_ms)
    try:
        with db.exclusive("the migration step before a start: no other thread") as conn:
            plugins = plugins_to_migrate(conn, loader.plugins_dir(settings))
            if current_version(conn) < len(discover()):
                backup_gate.migrate(conn, settings, damaged_ok=damaged_ok)
                way = _put_back(folder, settings.db_path)
            else:
                if _from_before(folder):  # an earlier start of this update did a part of it
                    way = _put_back(folder, settings.db_path)
                conn.execute("BEGIN IMMEDIATE")
                try:
                    what = f"plugins-at-{current_version(conn)}-{plugins[0][0]}"
                    make(settings.db_path, folder, what, damaged_ok)
                finally:
                    conn.execute("ROLLBACK")
        for plugin_id, source in plugins:
            migrations.apply(db, plugin_id, source)
            way = _put_back(folder, settings.db_path)
    except BackupGateRefused as exc:
        raise BackupGateRefused(str(exc).replace(WAY_BACK, way)) from None
    except (PluginError, sqlite3.Error, OSError, ValueError) as exc:
        log.error("migrations: FAILED (%s)", type(exc).__name__)
        raise BackupGateRefused(f"migrations: FAILED, the server does not start. {way}") from exc
    finally:
        db.close()
