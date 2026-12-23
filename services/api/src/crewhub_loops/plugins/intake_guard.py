"""Install immutable Intake protections once and verify them on every startup.

The shipped package currently contains storage only. It never imports Python, publishes
routes or enables a project. A damaged store must remain untouched for recovery.
"""

import hashlib
import logging
import sqlite3
from pathlib import Path
from typing import Literal, get_args

from crewhub_loops.contracts.plugins import Channel
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import mark_storage
from crewhub_loops.plugins import bundled, history_lock
from crewhub_loops.plugins.errors import PluginError

log = logging.getLogger(__name__)
ID = "intake"
# Same numbered-file digest as migrations.checksum. Check the bytes actually executed.
PIN = "665521e2c030b87a1fc468983eddd97fbe504d3ba6926b5545d8f552d7d2e57f"
# The tables of the package, in its order
TABLES = ("p_intake_requests", "p_intake_history", "p_intake_files")
_NAMES = ", ".join(f"'{t}'" for t in TABLES)
_REQUEST_UPDATE = """CREATE TRIGGER p_intake_requests_no_update BEFORE UPDATE ON p_intake_requests
BEGIN SELECT RAISE(ABORT, 'Intake requests are immutable'); END"""
_REQUEST_DELETE = """CREATE TRIGGER p_intake_requests_no_delete BEFORE DELETE ON p_intake_requests
BEGIN SELECT RAISE(ABORT, 'Intake requests are immutable'); END"""
_REQUEST_REPLACE = """CREATE TRIGGER p_intake_requests_no_replace BEFORE INSERT ON p_intake_requests
WHEN EXISTS (SELECT 1 FROM p_intake_requests WHERE project_id = NEW.project_id
             AND (request_id = NEW.request_id OR number = NEW.number))
BEGIN SELECT RAISE(ABORT, 'Intake requests are immutable'); END"""
_HISTORY_UPDATE = """CREATE TRIGGER p_intake_history_no_update BEFORE UPDATE ON p_intake_history
BEGIN SELECT RAISE(ABORT, 'Intake history is immutable'); END"""
_HISTORY_DELETE = """CREATE TRIGGER p_intake_history_no_delete BEFORE DELETE ON p_intake_history
BEGIN SELECT RAISE(ABORT, 'Intake history is immutable'); END"""
_HISTORY_REPLACE = """CREATE TRIGGER p_intake_history_no_replace BEFORE INSERT ON p_intake_history
WHEN EXISTS (SELECT 1 FROM p_intake_history WHERE project_id = NEW.project_id
             AND event_id = NEW.event_id)
 OR NEW.revision != (SELECT coalesce(max(revision), 0) + 1 FROM p_intake_history
                     WHERE project_id = NEW.project_id AND stream_id = NEW.stream_id)
BEGIN SELECT RAISE(ABORT, 'Intake history requires the next revision'); END"""
_FILE_INSERT = """CREATE TRIGGER p_intake_files_insert BEFORE INSERT ON p_intake_files
WHEN NEW.request_id IS NOT NULL
 OR EXISTS (SELECT 1 FROM p_intake_files
            WHERE file_id = NEW.file_id OR storage_key = NEW.storage_key)
BEGIN SELECT RAISE(ABORT, 'An Intake file starts loose, under an id of its own'); END"""
_FILE_UPDATE = """CREATE TRIGGER p_intake_files_update BEFORE UPDATE ON p_intake_files
WHEN OLD.request_id IS NOT NULL OR NEW.request_id IS NULL
 OR NEW.project_id IS NOT OLD.project_id OR NEW.file_id IS NOT OLD.file_id
 OR NEW.uploader_id IS NOT OLD.uploader_id OR NEW.filename IS NOT OLD.filename
 OR NEW.mime IS NOT OLD.mime OR NEW.size IS NOT OLD.size OR NEW.sha256 IS NOT OLD.sha256
 OR NEW.storage_key IS NOT OLD.storage_key OR NEW.created_at IS NOT OLD.created_at
BEGIN SELECT RAISE(ABORT, 'An Intake file only joins its message, once'); END"""
_FILE_DELETE = """CREATE TRIGGER p_intake_files_no_delete BEFORE DELETE ON p_intake_files
WHEN OLD.request_id IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'A sent Intake file is never deleted'); END"""
_PROTECTIONS = frozenset(
    (
        _REQUEST_UPDATE,
        _REQUEST_DELETE,
        _REQUEST_REPLACE,
        _HISTORY_UPDATE,
        _HISTORY_DELETE,
        _HISTORY_REPLACE,
        _FILE_INSERT,
        _FILE_UPDATE,
        _FILE_DELETE,
    )
)


_LOCK = history_lock.HistoryLock(ID, PIN, TABLES, _PROTECTIONS)


def _entries(folder: Path) -> list[Path]:
    """What a folder holds, without what a system or an editor leaves there (`.DS_Store`)."""
    return sorted(p for p in folder.iterdir() if not p.name.startswith("."))


def storage_only(folder: Path) -> bool:
    """Whether this is our own package as it ships today: `intake/migrations` and nothing else. A
    folder of this name with a manifest or code is a plugin of somebody else."""
    try:
        return folder.name == ID and [p.name for p in _entries(folder)] == ["migrations"]
    except OSError:
        return False


def claims(plugin_id: str) -> bool:
    """Whether a plugin of this id would own tables named `p_intake_...`."""
    return plugin_id == ID or plugin_id.startswith(f"{ID}-")


def install(conn: sqlite3.Connection) -> None:
    """Only on first installation, inside the plugin migration transaction.

    REPLACE may delete a conflicting row without firing the DELETE trigger. Check
    every unique key on INSERT as well, even with recursive triggers disabled.
    """
    conn.execute(_REQUEST_UPDATE)
    conn.execute(_REQUEST_DELETE)
    conn.execute(_REQUEST_REPLACE)
    conn.execute(_HISTORY_UPDATE)
    conn.execute(_HISTORY_DELETE)
    conn.execute(_HISTORY_REPLACE)
    conn.execute(_FILE_INSERT)
    conn.execute(_FILE_UPDATE)
    conn.execute(_FILE_DELETE)


def checked_sql(path: Path) -> str:
    raw = path.read_bytes()
    if hashlib.sha256(b"1:" + raw).hexdigest() != PIN:
        raise PluginError("Intake storage migration differs from the reviewed package")
    return raw.decode("utf-8")


def check_package(folder: Path) -> None:
    """Refuse anything but the reviewed package, in real folders."""
    path = folder / "migrations" / "001_history.sql"
    if folder.is_symlink() or not storage_only(folder) or path.parent.is_symlink():
        raise PluginError("Unexpected Intake storage folder")
    if path.is_symlink() or _entries(path.parent) != [path]:
        raise PluginError("Unexpected Intake migration")
    checked_sql(path)


def intact(reader: Reader) -> bool:
    return history_lock.intact(reader, _LOCK)


def removed(reader: Reader) -> bool:
    return (
        reader.query_one(
            "SELECT 1 FROM bundled_removals WHERE plugin_id = 'intake' AND restored_at IS NULL"
        )
        is not None
    )


def issuer(channel: Channel) -> str:
    """Set only by the host in the existing switch audit, never from a request."""
    return f"intake.host.v1/{channel}"


def verified_switch(
    reader: Reader,
    project: str,
    *,
    channel: Channel | None = None,
    first_enable: bool = False,
    enabled: bool | None = None,
) -> bool:
    """Storage can recognize any issued channel. The host must match its own.

    Look up the latest switch, including unmarked ones. A newer unrelated review
    is not a switch. Neither a receipt nor the mirror can establish provenance.
    """
    original = reader.query_one(
        "SELECT enabled, revision, updated_by, updated_at FROM project_plugins"
        " WHERE project_id=? AND plugin_id='intake'",
        (project,),
    )
    mirror = reader.query_one(
        "SELECT enabled, revision, updated_by, updated_at FROM project_feature_state"
        " WHERE project_id=? AND feature_id='intake'",
        (project,),
    )
    latest = reader.query_one(
        "SELECT actor_id, action, outcome, transition, json_type(evidence,'$.revision') AS kind,"
        " json_extract(evidence,'$.revision') AS revision FROM audit_entries"
        " WHERE target_id=? AND action IN ('plugins.enable','plugins.disable')"
        " AND json_extract(evidence,'$.plugin')='intake' ORDER BY id DESC LIMIT 1",
        (project,),
    )
    if original is None:
        return (
            first_enable
            and mirror is None
            and latest is None
            and reader.query_one(
                "SELECT 1 FROM p_intake_requests WHERE project_id=? UNION ALL"
                " SELECT 1 FROM p_intake_history WHERE project_id=? LIMIT 1",
                (project, project),
            )
            is None
        )
    if mirror != original or latest is None:
        return False
    on = bool(original["enabled"])
    return (
        (enabled is None or on == enabled)
        and latest["kind"] == "integer"
        and latest["revision"] == original["revision"]
        and latest["actor_id"] == original["updated_by"]
        and latest["action"] == ("plugins.enable" if on else "plugins.disable")
        and latest["outcome"] == ("enabled" if on else "disabled")
        and latest["transition"] in {issuer(c) for c in get_args(Channel)}
        and (channel is None or latest["transition"] == issuer(channel))
    )


def prior_use(reader: Reader) -> bool:
    """Only verified switches and the two reviewed tables may survive a restart."""
    if reader.query_one("SELECT 1 FROM plugin_schema WHERE plugin_id GLOB 'intake-*' LIMIT 1"):
        return True
    projects = reader.query(
        "SELECT project_id FROM project_plugins WHERE plugin_id='intake'"
        " UNION SELECT project_id FROM project_feature_state WHERE feature_id='intake'"
    )
    if any(not verified_switch(reader, row["project_id"]) for row in projects):
        return True
    claimed = reader.query_one(
        f"SELECT count(*) AS total, count(*) FILTER (WHERE tbl_name NOT IN ({_NAMES}))"  # noqa: S608
        " AS foreign_objects"
        " FROM main.sqlite_schema WHERE lower(name) GLOB 'p_intake_*'"
    )
    return (
        claimed is None
        or bool(claimed["foreign_objects"])
        or ((bool(projects) or bool(claimed["total"])) and not intact(reader))
    )


def startup(
    db: Database, directory: Path, *, conflicting_package: bool = False
) -> Literal["off", "unavailable"]:
    from crewhub_loops.plugins import migrations

    mark_storage(db, ID, verified=False)
    if conflicting_package:
        return "unavailable"  # the loader has said already which plugin is left out
    try:
        root = bundled.trusted_root()
        if root is None or not bundled.same_folder(directory, root) or removed(db):
            return "unavailable"
        # A configured alias may identify the root. Only canonical reviewed paths
        # are trusted for reading and applying the migration.
        folder = root / ID
        check_package(folder)
        migrations.apply(db, ID, folder)
        if not intact(db):
            raise PluginError("Intake protections do not match")
    except (OSError, sqlite3.Error, PluginError, ValueError):
        log.error(
            "Intake remains off because its plugin or storage could not be verified. "
            "Back up the database and plugin folders, then check for an older intake or "
            "intake-* plugin and arrange a separate migration before retrying."
        )
        return "unavailable"
    mark_storage(db, ID, verified=True)
    return "off"
