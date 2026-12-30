"""Install immutable Intake protections once and verify them on every startup.

The shipped package currently contains storage only. It never imports Python, publishes
routes or enables a project. A damaged store must remain untouched for recovery.
"""

import hashlib
import logging
import re
import sqlite3
from collections.abc import Collection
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
# Same numbered-file digest as migrations.checksum: of each file alone, to check the bytes actually
# executed, and of all files together, which `plugin_schema` keeps.
FILES = {
    "001_history.sql": (1, "665521e2c030b87a1fc468983eddd97fbe504d3ba6926b5545d8f552d7d2e57f"),
    "002_texts_and_removals.sql": (
        2,
        "3e87f4a6451663d0039ccc7850d0f1b4fa6f47d1e4ad1e71bfe22fce5bee8277",
    ),
}
FIRST_PIN = FILES["001_history.sql"][1]
PIN = "0ff0d03d78128feb764d4c08e3adfb04ff9618552fefe3e636e1fe6616b8ace6"
# The tables of the package, per file and in its order
_FIRST_TABLES = ("p_intake_requests", "p_intake_history", "p_intake_files")
_LATER_TABLES = ("p_intake_texts", "p_intake_file_names", "p_intake_removals")
TABLES = (*_FIRST_TABLES, *_LATER_TABLES)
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
# The words of a request stand beside its history (`002`), in tables that only grow at their end:
# erasing overwrites a text in place with as many blank bytes, which leaves no copy in the database
# file, where deleting a row can. Do not rebuild these tables, and never VACUUM.
_TEXTS_INSERT = """\
CREATE TRIGGER p_intake_texts_insert BEFORE INSERT ON p_intake_texts
WHEN EXISTS (SELECT 1 FROM p_intake_texts WHERE id = NEW.id)
 OR EXISTS (SELECT 1 FROM p_intake_texts WHERE project_id = NEW.project_id
            AND request_id = NEW.request_id AND revision = NEW.revision AND field = NEW.field)
 OR NOT EXISTS (SELECT 1 FROM p_intake_history WHERE project_id = NEW.project_id
                AND stream_id = NEW.request_id AND revision = NEW.revision)
 OR EXISTS (SELECT 1 FROM p_intake_removals WHERE project_id = NEW.project_id
            AND request_id = NEW.request_id AND what = 'text' AND through >= NEW.revision)
BEGIN SELECT RAISE(ABORT, 'An Intake text belongs to an event, once'); END"""
_TEXTS_AT_THE_END = """\
CREATE TRIGGER p_intake_texts_at_the_end AFTER INSERT ON p_intake_texts
WHEN EXISTS (SELECT 1 FROM p_intake_texts WHERE id > NEW.id)
BEGIN SELECT RAISE(ABORT, 'Intake texts only grow at the end'); END"""
_TEXTS_UPDATE = """\
CREATE TRIGGER p_intake_texts_update BEFORE UPDATE ON p_intake_texts
WHEN NEW.id IS NOT OLD.id OR NEW.project_id IS NOT OLD.project_id
 OR NEW.request_id IS NOT OLD.request_id OR NEW.revision IS NOT OLD.revision
 OR NEW.field IS NOT OLD.field
 OR trim(NEW.text, ' ') IS NOT ''
 OR length(CAST(NEW.text AS BLOB)) IS NOT length(CAST(OLD.text AS BLOB))
 OR NOT EXISTS (SELECT 1 FROM p_intake_removals WHERE project_id = OLD.project_id
                AND request_id = OLD.request_id AND what = 'text' AND through >= OLD.revision)
BEGIN SELECT RAISE(ABORT, 'An Intake text only becomes blank, with its removal line'); END"""
_TEXTS_NO_DELETE = """\
CREATE TRIGGER p_intake_texts_no_delete BEFORE DELETE ON p_intake_texts
BEGIN SELECT RAISE(ABORT, 'An Intake text is never deleted'); END"""
_FILE_NAMES_INSERT = """\
CREATE TRIGGER p_intake_file_names_insert BEFORE INSERT ON p_intake_file_names
WHEN EXISTS (SELECT 1 FROM p_intake_file_names WHERE id = NEW.id)
 OR EXISTS (SELECT 1 FROM p_intake_file_names
            WHERE project_id = NEW.project_id AND file_id = NEW.file_id)
 OR NOT EXISTS (SELECT 1 FROM p_intake_files WHERE project_id = NEW.project_id
                AND file_id = NEW.file_id AND request_id IS NULL)
BEGIN SELECT RAISE(ABORT, 'An Intake file name belongs to a loose file, once'); END"""
_FILE_NAMES_AT_THE_END = """\
CREATE TRIGGER p_intake_file_names_at_the_end AFTER INSERT ON p_intake_file_names
WHEN EXISTS (SELECT 1 FROM p_intake_file_names WHERE id > NEW.id)
BEGIN SELECT RAISE(ABORT, 'Intake file names only grow at the end'); END"""
_FILE_NAMES_UPDATE = """\
CREATE TRIGGER p_intake_file_names_update BEFORE UPDATE ON p_intake_file_names
WHEN NEW.id IS NOT OLD.id OR NEW.project_id IS NOT OLD.project_id
 OR NEW.file_id IS NOT OLD.file_id
 OR trim(NEW.filename, ' ') IS NOT ''
 OR length(CAST(NEW.filename AS BLOB)) IS NOT length(CAST(OLD.filename AS BLOB))
 OR EXISTS (SELECT 1 FROM p_intake_files
            WHERE project_id = OLD.project_id AND file_id = OLD.file_id)
BEGIN SELECT RAISE(ABORT, 'An Intake file name only becomes blank, after its file'); END"""
_FILE_NAMES_NO_DELETE = """\
CREATE TRIGGER p_intake_file_names_no_delete BEFORE DELETE ON p_intake_file_names
BEGIN SELECT RAISE(ABORT, 'An Intake file name is never deleted'); END"""
_FILES_NO_NAME = """\
CREATE TRIGGER p_intake_files_no_name BEFORE INSERT ON p_intake_files
WHEN NEW.filename IS NOT '-' OR NEW.sha256 IS NOT '-'
BEGIN SELECT RAISE(ABORT, 'The name of an Intake file has its own table'); END"""
_FILES_NO_DELETE_2 = """\
CREATE TRIGGER p_intake_files_no_delete BEFORE DELETE ON p_intake_files
WHEN OLD.request_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM p_intake_removals
 WHERE project_id = OLD.project_id AND file_id = OLD.file_id AND what = 'file')
BEGIN SELECT RAISE(ABORT, 'A sent Intake file goes only with its removal line'); END"""
_REMOVALS_INSERT = """\
CREATE TRIGGER p_intake_removals_insert BEFORE INSERT ON p_intake_removals
WHEN EXISTS (SELECT 1 FROM p_intake_removals WHERE project_id = NEW.project_id
             AND removal_id = NEW.removal_id)
 OR NOT EXISTS (SELECT 1 FROM p_intake_history WHERE project_id = NEW.project_id
                AND stream_id = NEW.request_id AND revision = NEW.through)
 OR (NEW.what = 'file' AND NOT EXISTS (SELECT 1 FROM p_intake_files
     WHERE project_id = NEW.project_id AND file_id = NEW.file_id AND request_id = NEW.request_id
     AND revision = NEW.through AND storage_key = NEW.storage_key))
BEGIN SELECT RAISE(ABORT, 'An Intake removal names what is there'); END"""
_REMOVALS_NO_UPDATE = """\
CREATE TRIGGER p_intake_removals_no_update BEFORE UPDATE ON p_intake_removals
BEGIN SELECT RAISE(ABORT, 'Intake removals are immutable'); END"""
_REMOVALS_NO_DELETE = """\
CREATE TRIGGER p_intake_removals_no_delete BEFORE DELETE ON p_intake_removals
BEGIN SELECT RAISE(ABORT, 'Intake removals are immutable'); END"""
_FIRST_PROTECTIONS = frozenset(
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


_PROTECTIONS = (_FIRST_PROTECTIONS - {_FILE_DELETE}) | {
    _TEXTS_INSERT,
    _TEXTS_AT_THE_END,
    _TEXTS_UPDATE,
    _TEXTS_NO_DELETE,
    _FILE_NAMES_INSERT,
    _FILE_NAMES_AT_THE_END,
    _FILE_NAMES_UPDATE,
    _FILE_NAMES_NO_DELETE,
    _FILES_NO_NAME,
    _REMOVALS_INSERT,
    _REMOVALS_NO_UPDATE,
    _REMOVALS_NO_DELETE,
    _FILES_NO_DELETE_2,
}
_FIRST_LOCK = history_lock.HistoryLock(ID, FIRST_PIN, _FIRST_TABLES, _FIRST_PROTECTIONS)
_LOCK = history_lock.HistoryLock(ID, PIN, _FIRST_TABLES, _PROTECTIONS, (_LATER_TABLES,))


class KeptWordsError(PluginError):
    """Words were stored before they could be erased: what holds them never changes."""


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


def install(conn: sqlite3.Connection, applied: int) -> None:
    """The locks of the files after `applied`, inside the plugin migration transaction.

    REPLACE may delete a conflicting row without firing the DELETE trigger. Check
    every unique key on INSERT as well, even with recursive triggers disabled.
    """
    if applied < 1:
        conn.execute(_REQUEST_UPDATE)
        conn.execute(_REQUEST_DELETE)
        conn.execute(_REQUEST_REPLACE)
        conn.execute(_HISTORY_UPDATE)
        conn.execute(_HISTORY_DELETE)
        conn.execute(_HISTORY_REPLACE)
        conn.execute(_FILE_INSERT)
        conn.execute(_FILE_UPDATE)
        conn.execute(_FILE_DELETE)
    conn.execute(_TEXTS_INSERT)
    conn.execute(_TEXTS_AT_THE_END)
    conn.execute(_TEXTS_UPDATE)
    conn.execute(_TEXTS_NO_DELETE)
    conn.execute(_FILE_NAMES_INSERT)
    conn.execute(_FILE_NAMES_AT_THE_END)
    conn.execute(_FILE_NAMES_UPDATE)
    conn.execute(_FILE_NAMES_NO_DELETE)
    conn.execute(_FILES_NO_NAME)
    conn.execute(_REMOVALS_INSERT)
    conn.execute(_REMOVALS_NO_UPDATE)
    conn.execute(_REMOVALS_NO_DELETE)
    conn.execute("DROP TRIGGER p_intake_files_no_delete")
    conn.execute(_FILES_NO_DELETE_2)


def refuse_kept_words(conn: sqlite3.Connection) -> None:
    """Before the second file: what the first one stored with its words can never be erased."""
    events, files = conn.execute(
        "SELECT (SELECT count(*) FROM p_intake_history), (SELECT count(*) FROM p_intake_files)"
    ).fetchone()
    if events or files:
        log.error(
            "Intake remains off: it holds %d saved steps and %d files of requests from an earlier"
            " version. Their words are stored where they can never be erased, so this version"
            " does not go on with them. Nothing was changed, and accepted tickets work as before."
            " To use Intake, an admin can restore a backup from before it was first used. To read"
            " what is there, keep this database and ask for help before changing it.",
            events,
            files,
        )
        raise KeptWordsError("requests of an earlier version")


def checked_sql(path: Path) -> str:
    raw = path.read_bytes()
    number, pin = FILES.get(path.name, (0, ""))
    if hashlib.sha256(f"{number}:".encode() + raw).hexdigest() != pin:
        raise PluginError("Intake storage migration differs from the reviewed package")
    return raw.decode("utf-8")


def check_package(folder: Path) -> None:
    """Refuse anything but the reviewed package, in real folders."""
    migrations = folder / "migrations"
    if folder.is_symlink() or not storage_only(folder) or migrations.is_symlink():
        raise PluginError("Unexpected Intake storage folder")
    found = _entries(migrations)
    if [p.name for p in found] != list(FILES) or any(p.is_symlink() for p in found):
        raise PluginError("Unexpected Intake migration")
    for path in found:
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
    """Only verified switches and the reviewed tables may survive a restart."""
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
        or (
            (bool(projects) or bool(claimed["total"]))
            and not intact(reader)
            and not history_lock.intact(reader, _FIRST_LOCK)
        )
    )


# A name that somebody else chose goes into the log only when it is plain, and nothing of what they
# stored ever does
_PLAIN = re.compile(r"[A-Za-z0-9_-]{1,60}")
_SHOWN = 5


def _named(one: str, many: str, names: Collection[str]) -> str:
    plain = sorted(n for n in names if _PLAIN.fullmatch(n))
    if not plain:
        things = "1 thing" if len(names) == 1 else f"{len(names)} things"
        return f"{things} with a name that is not shown here"
    parts = [", ".join(plain[:_SHOWN])]
    if len(plain) > _SHOWN:
        parts.append(f"{len(plain) - _SHOWN} more")
    if strange := len(names) - len(plain):
        parts.append(f"{strange} with a name that is not shown here")
    return f"{one if len(names) == 1 else many} {' and '.join(parts)}"


def found_before(reader: Reader) -> list[str]:
    """What another plugin with our name, or one next to it, left here, in words for the log. Empty
    when nothing can be named: what is damaged of our own is not somebody else's."""
    found = []
    switches = [
        bool(row["on_"])
        for row in reader.query(
            "SELECT project_id, max(enabled) AS on_ FROM ("
            " SELECT project_id, enabled FROM project_plugins WHERE plugin_id='intake' UNION ALL"
            " SELECT project_id, enabled FROM project_feature_state WHERE feature_id='intake')"
            " GROUP BY project_id"
        )
        if not verified_switch(reader, row["project_id"])
    ]
    if switches:
        on = sum(switches)
        projects = "project" if on == 1 else "projects"
        found.append(
            f"a saved switch of intake, on in {on} {projects} and off in {len(switches) - on}"
        )
    records = {
        str(row["plugin_id"]): str(row["checksum"])
        for row in reader.query(
            "SELECT plugin_id, checksum FROM plugin_schema"
            " WHERE plugin_id='intake' OR plugin_id GLOB 'intake-*'"
        )
    }
    ours = records.get(ID) in {FIRST_PIN, PIN}
    tables = {
        str(row["tbl_name"])
        for row in reader.query(
            "SELECT DISTINCT tbl_name FROM main.sqlite_schema WHERE lower(name) GLOB 'p_intake_*'"
        )
    }
    if theirs := tables - set(TABLES) if ours else tables:
        found.append(_named("the table", "the tables", theirs))
    if others := set(records) - ({ID} if ours else set()):
        found.append(_named("the record of the plugin", "the records of the plugins", others))
    return found


def _say_why(db: Database) -> None:
    try:
        found = found_before(db)
    except sqlite3.Error:
        found = []
    if found:
        log.error(
            "Intake remains off. Found here, not made by crewhub's own Intake: %s. Nothing of it"
            " was changed. Copy the database and the plugin folder first, and ask for help with"
            " moving it: crewhub does not do that by itself.",
            "; ".join(found),
        )
        return
    log.error(
        "Intake remains off because its plugin or storage could not be verified. "
        "Back up the database and plugin folders, then check for an older intake or "
        "intake-* plugin and arrange a separate migration before retrying."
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
    except KeptWordsError:
        return "unavailable"
    except (OSError, sqlite3.Error, PluginError, ValueError):
        _say_why(db)
        return "unavailable"
    mark_storage(db, ID, verified=True)
    return "off"
