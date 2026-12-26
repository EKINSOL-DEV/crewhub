"""CL-926: every migration of an update, first on a copy that is thrown away.

The installer asks this (`plugins/check.py`, `--trial-in`) before it changes the installed program.
A migration of the program or of a plugin that fails is then found while the old version is whole;
the real database is only read. It runs the migrations as the start does, and no code of a plugin:
one that fails in its own `plugin.py` is still found at the first start."""

import sqlite3
import tempfile
from collections.abc import Callable
from pathlib import Path

from crewhub_loops import checked_copy, migration_copy
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.plugins import intake_guard, migrations
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.loader import Found


class TrialFailed(Exception):  # noqa: N818 - what it says, not a fault of this program
    """A migration does not work on this database. The sentence says whose."""


def run(
    database: Path,
    found: Found,
    plugins: Path,
    folder: Path,
    read: Callable[[Path], sqlite3.Connection],
) -> list[str]:
    """Lines to print, or `TrialFailed`; `BackupGateRefused` when there can be no good copy.
    `read` opens the real database, read-only."""
    migration_copy.refuse_without_room(database, folder, extra=migration_copy.BUILD)
    with tempfile.TemporaryDirectory(prefix="trial-", dir=folder) as own:
        try:
            copy = checked_copy.copy(database, Path(own) / "crewhub.db", read=read)
        except checked_copy.Damaged:
            raise migration_copy.BackupGateRefused(migration_copy.DAMAGED) from None
        except checked_copy.CopyFailed:
            raise migration_copy.BackupGateRefused(
                "the copy of the database is not good, the database itself is. Look at the disk"
            ) from None
        db = Database(copy)
        try:
            return _migrate(db, found, plugins)
        finally:
            db.close()


def _migrate(db: Database, found: Found, plugins: Path) -> list[str]:
    whose = "crewhub itself"
    recorded = "SELECT 1 FROM plugin_schema WHERE plugin_id = ?"
    try:
        with db.exclusive("the trial of the migrations on a copy") as conn:
            version = migrate(conn)
        for folder, manifest in found:
            if manifest.id not in found.without_migrations:
                whose = f"the plugin {manifest.id}"
                migrations.apply(db, manifest.id, folder)
        lines = [f"the migrations work on a copy of your database (version {version})"]
        had = db.query_one(recorded, (intake_guard.ID,)) is not None
        # Intake never stops a start: it stays off and says so.
        if had and intake_guard.startup(db, plugins) != "off" and not intake_guard.removed(db):
            lines.append("Intake would be unavailable after this update; everything else starts")
        return lines
    except (PluginError, sqlite3.Error, ValueError, OSError) as exc:
        code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
        if code in migration_copy.OUTSIDE or isinstance(exc, OSError):
            raise migration_copy.BackupGateRefused(
                f"the update could not be tried on a copy of the database ({exc}). Solve that first"
            ) from exc
        raise TrialFailed(
            f"the update does not work on a copy of your database: {whose} cannot migrate it"
            f" ({type(exc).__name__}: {exc}). Your own database was not touched"
        ) from exc
