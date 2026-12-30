"""A plugin's OWN migrations (CL-259): numbered 1..n in its `migrations/` folder, applied with the
core runner's
`discover()` and `statements()`, ONE transaction per plugin, recorded in `plugin_schema`. The core
`user_version`
is never touched. A plugin may create, alter and fill only tables and indexes named
`p_<id>_...`
(`-` of the id becomes `_`); a changed applied file is refused."""

import hashlib
import re
import sqlite3
from contextlib import nullcontext
from pathlib import Path

from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import discover, statements
from crewhub_loops.domain import write_journal
from crewhub_loops.plugins import bundled, intake_guard
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.sql_guard import deny_private

# Statements a plugin migration may not contain at all.
_FORBIDDEN = re.compile(
    r"^\s*(?:pragma|attach|detach|vacuum|reindex|begin|commit|rollback|savepoint|release)\b", re.I
)
# A plugin installs no trigger and no view (a trigger can sit on a core table).
_NO_OBJECT = re.compile(r"^\s*create\s+(?:temp(?:orary)?\s+)?(trigger|view)\b", re.I)
# The object a DDL/DML statement names; it must carry the plugin's prefix.
_TARGET = re.compile(
    r"""^\s*(?:
          create\s+(?:temp(?:orary)?\s+)?(?:virtual\s+)?table\s+(?:if\s+not\s+exists\s+)?
        | create\s+(?:unique\s+)?index\s+(?:if\s+not\s+exists\s+)?[\w."`\[\]]+\s+on\s+
        | create\s+(?:temp(?:orary)?\s+)?(?:trigger|view)\s+(?:if\s+not\s+exists\s+)?
        | alter\s+table\s+
        | drop\s+(?:table|index|view|trigger)\s+(?:if\s+exists\s+)?
        | insert\s+(?:or\s+\w+\s+)?into\s+
        | replace\s+into\s+
        | update\s+(?:or\s+\w+\s+)?
        | delete\s+from\s+
        )["`\[]?([\w.]+)""",
    re.I | re.X,
)


# A TEMP object lives in the connection's `temp` schema, which is searched BEFORE `main`: a temp
# table named
# like a core table would shadow it. A plugin makes no temp object.
_TEMP = re.compile(r"^\s*create\s+temp(?:orary)?\b", re.I)
# `schema.name` (main., temp., or any x.y) in any place a name is read. String literals and comments
# are cut out first.
_INERT = re.compile(r"'(?:[^']|'')*'|--[^\n]*|/\*.*?\*/", re.S)
_QUALIFIED = re.compile(r"""[A-Za-z_"`\]][\w"`\]]*\s*\.\s*["`\[A-Za-z_]""")
# ALTER TABLE x RENAME TO <new>: the new name must be the plugin's too (RENAME COLUMN is not this).
_RENAME_TO = re.compile(r"\brename\s+to\s+[\"`\[]?(\w+)", re.I)

_LEADING = re.compile(r"^(?:\s+|--[^\n]*(?:\n|$)|/\*.*?\*/)*", re.S)


def prefix_of(plugin_id: str) -> str:
    return f"p_{plugin_id.replace('-', '_')}_"


def prefixes_overlap(a: str, b: str) -> bool:
    """Two DIFFERENT plugin ids whose table prefixes begin one another (`demo` owns `p_demo_...`,
    which would include `demo-other`'s `p_demo_other_...`). The one rule behind both refusals of
    the loader (plugins found now; plugins recorded before)."""
    pa, pb = prefix_of(a), prefix_of(b)
    return a != b and (pa.startswith(pb) or pb.startswith(pa))


def checksum(files: list[tuple[int, Path]]) -> str:
    """sha256 over the applied files in order, each with its number: a changed applied file
    changes it."""
    digest = hashlib.sha256()
    for number, path in files:
        digest.update(f"{number}:".encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def check_statement(plugin_id: str, statement: str) -> None:
    """Refuse a statement that is not about the plugin's own objects."""
    prefix = prefix_of(plugin_id)
    statement = statement[_LEADING.match(statement).end() :]  # type: ignore[union-attr]
    if _FORBIDDEN.match(statement):
        raise PluginError(
            f"plugin {plugin_id}: a migration may not run {statement.split()[0].upper()}"
        )
    if _TEMP.match(statement):
        raise PluginError(f"plugin {plugin_id}: a migration makes no TEMP object")
    if _QUALIFIED.search(_INERT.sub(" ", statement)):
        raise PluginError(
            f"plugin {plugin_id}: a migration names no schema (main.x, temp.x): "
            f"only plain {prefix}... names"
        )
    renamed = _RENAME_TO.search(statement)
    if renamed is not None and not renamed.group(1).startswith(prefix):
        raise PluginError(
            f"plugin {plugin_id}: {renamed.group(1)!r} is not a table of its own:"
            f" a rename keeps the name {prefix}..."
        )
    banned = _NO_OBJECT.match(statement)
    if banned is not None:
        raise PluginError(
            f"plugin {plugin_id}: a migration may not CREATE {banned.group(1).upper()}"
            " (a plugin makes tables and indexes only)"
        )
    found = _TARGET.match(statement)
    if found is None:
        raise PluginError(
            f"plugin {plugin_id}: a migration holds only CREATE, ALTER, DROP, INSERT, UPDATE"
            f" and DELETE of its own objects, not: {statement[:40]!r}"
        )
    name = found.group(1)
    if not name.startswith(prefix):
        raise PluginError(
            f"plugin {plugin_id}: {name!r} is not a table of its own:"
            f" every table, index and trigger is named {prefix}..."
        )


def apply(db: Database, plugin_id: str, folder: Path) -> int:
    """Run the pending own migrations of `plugin_id`; returns its version afterwards (0 = none)."""
    try:
        found = discover(folder / "migrations")
    except ValueError as exc:
        raise PluginError(f"plugin {plugin_id}: {exc}") from None
    intake = plugin_id == intake_guard.ID
    if intake:
        root = bundled.trusted_root()
        if root is None or folder != root / plugin_id or intake_guard.prior_use(db):
            raise PluginError("Intake requires its reviewed storage package")
        intake_guard.check_package(folder)
    row = db.query_one(
        "SELECT version, checksum FROM plugin_schema WHERE plugin_id = ?", (plugin_id,)
    )
    applied = int(row["version"]) if row is not None else 0
    if applied > len(found):
        raise PluginError(
            f"plugin {plugin_id}: {applied} migrations were applied"
            f" but the folder holds {len(found)}"
        )
    if row is not None and checksum(found[:applied]) != row["checksum"]:
        raise PluginError(
            f"plugin {plugin_id}: an applied migration was changed: a plugin's migrations only grow"
        )
    pins = {1: intake_guard.FIRST_PIN, len(intake_guard.FILES): intake_guard.PIN}
    if intake and row is not None and row["checksum"] != pins.get(applied):
        raise PluginError("Invalid Intake storage version")
    pending = found[applied:]
    if not pending:
        return applied
    prefix = prefix_of(plugin_id)
    with db.write() as conn:
        before = _objects(conn)
        if intake and applied:
            intake_guard.refuse_kept_words(conn)
        for _number, path in pending:
            for statement in _statements_of(plugin_id, path):
                check_statement(plugin_id, statement)
                # No migration of another plugin may copy private rows into its own tables.
                with db.authorizing(deny_private) if not intake else nullcontext():
                    conn.execute(statement)
        if intake:
            intake_guard.install(conn, applied)
        created = (
            _objects(conn) - before
        )  # main AND temp: a miss in the checks above is caught here
        for name in sorted(created):
            if not name.startswith((prefix, f"sqlite_autoindex_{prefix}")):
                raise PluginError(
                    f"plugin {plugin_id}: it created {name!r}:"
                    f" every table, index and trigger is named {prefix}..."
                )
        if intake:
            write_journal.attach_plugin_tables(conn)
        conn.execute(
            "INSERT INTO plugin_schema (plugin_id, version, checksum) VALUES (?, ?, ?)"
            " ON CONFLICT (plugin_id) DO UPDATE SET"
            " version = excluded.version, checksum = excluded.checksum",
            (plugin_id, len(found), checksum(found)),
        )
    return len(found)


def _objects(conn: sqlite3.Connection) -> set[str]:
    both = "SELECT name FROM sqlite_master UNION ALL SELECT name FROM sqlite_temp_master"
    return {r[0] for r in conn.execute(both)}


def _statements_of(plugin_id: str, path: Path) -> list[str]:
    try:
        if plugin_id == intake_guard.ID:
            return statements(intake_guard.checked_sql(path))
        return statements(path.read_text())
    except (ValueError, sqlite3.Error, OSError) as exc:
        raise PluginError(f"plugin {plugin_id}: {path.name}: {exc}") from None
