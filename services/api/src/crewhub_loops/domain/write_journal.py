"""CL-853 S4 (§2.7): the write journal and the authorization scope, in OBSERVE mode.

Nothing here refuses a write. Per connection, in the TEMP schema only (never `main`: the database
file
and its `schema_version` are untouched), row-level triggers journal every changed row of the
GOVERNED
tables (`auth/write_catalogue.GOVERNED`). A domain function may open a scope round its writes:

    with authorize(tx, ("ticket.move_work",), (Entry("tickets", "update", ticket_id),)):
        ...

Every journal row is stamped with the innermost open scope. At the end of the body, before COMMIT,
`observe` judges each row: it must lie in the footprint of the scope that wrote it. The rows that do
not are only COUNTED and logged: once per table per process, with the table, the operation and the
count, never a row value or a name. The counts (`counts()`) are the observation window S6 reads.

The journal tables are WITHOUT ROWID with an explicit primary key; the journal's key is its sequence
number, and a BEFORE INSERT trigger refuses a sequence number that is not the next one (as the
revision tables do). `CHL_WRITE_JOURNAL=off` skips the installation altogether (default on), so a
host can switch the journal off without a new image; `write_tx` then does exactly what it did.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from crewhub_loops.auth.write_catalogue import GOVERNED, Governed

if TYPE_CHECKING:
    from crewhub_loops.domain.tx import Tx

log = logging.getLogger(__name__)

ENV = "CHL_WRITE_JOURNAL"
INSERT, UPDATE, DELETE = "insert", "update", "delete"

_logged: set[str] = set()  # tables already named in the log, this process (tests clear it)
_counts: Counter[tuple[str, str, str]] = Counter()  # (table, operation, "covered" | "uncovered")
_failed_once: list[bool] = []
_off_logged: list[bool] = []  # the off line is said once per process


def enabled() -> bool:
    """The host's switch: anything but `off` (any case) leaves the journal on."""
    return os.environ.get(ENV, "on").strip().lower() != "off"


@dataclass(frozen=True)
class Entry:
    """One row a scope may write: the table, the operation, the object, and (when given) the row
    key,
    the column GROUPS that may change (`Governed.groups`) and the new value of the table's value
    column."""

    table: str
    operation: str
    object_id: str
    key: str | None = None
    columns: frozenset[str] | None = None
    value: str | None = None


@dataclass(frozen=True)
class Scope:
    actions: tuple[str, ...]
    footprint: tuple[Entry, ...]


def _trigger_sql(conn: sqlite3.Connection, table: str, g: Governed) -> list[str]:
    columns = [r[1] for r in conn.execute(f"PRAGMA main.table_info({table})")]  # noqa: S608
    scope = "(SELECT MAX(scope_id) FROM temp.write_scope_open)"
    seq = "(SELECT COALESCE(MAX(seq), 0) + 1 FROM temp.write_journal)"

    def key(ref: str) -> str:
        return f"{ref}.{g.key_col}" if g.key_col else "''"

    def value(ref: str) -> str:
        return f"{ref}.{g.value_col}" if g.value_col else "NULL"

    groups = g.groups or tuple((c, (c,)) for c in columns)
    changed = " || ".join(
        f"CASE WHEN ({', '.join('OLD.' + c for c in cols)}) IS NOT"
        f" ({', '.join('NEW.' + c for c in cols)}) THEN '{name},' ELSE '' END"
        for name, cols in groups
    )

    def row(op: str, ref: str, cols: str) -> str:
        # the names come from the code's own declaration, checked against the schema
        return (
            "INSERT INTO temp.write_journal"  # noqa: S608
            " (seq, tbl, op, object_id, row_key, cols, val, scope_id)"
            f" VALUES ({seq}, '{table}', '{op}', {ref}.{g.object_col}, {key(ref)}, {cols},"
            f" {value(ref)}, {scope});"
        )

    def create(suffix: str, event: str, body: str) -> str:
        head = f"CREATE TEMP TRIGGER wj_{table}_{suffix} AFTER {event} ON main.{table}"
        return f"{head} BEGIN {body} END"

    star = repr("*")
    return [
        create("i", "INSERT", row(INSERT, "NEW", star)),
        create("u", "UPDATE", row(UPDATE, "NEW", changed)),
        create("d", "DELETE", row(DELETE, "OLD", star)),
    ]


def install(conn: sqlite3.Connection) -> bool:
    """Create the journal on this connection (once). False when it is off, or when a governed
    table or column the declaration names is not in the schema (observe mode never breaks a
    write)."""
    # asked of the connection itself: an install inside a transaction that rolled back is gone
    # with it
    if conn.execute("SELECT 1 FROM temp.sqlite_master WHERE name = 'write_journal'").fetchone():
        return True
    try:
        statements = [
            "CREATE TEMP TABLE write_scope_open (scope_id INTEGER PRIMARY KEY) WITHOUT ROWID",
            "CREATE TEMP TABLE write_journal (seq INTEGER PRIMARY KEY, tbl TEXT NOT NULL,"
            " op TEXT NOT NULL, object_id TEXT, row_key TEXT, cols TEXT NOT NULL, val TEXT,"
            " scope_id INTEGER) WITHOUT ROWID",
            "CREATE TEMP TRIGGER wj_seq BEFORE INSERT ON temp.write_journal"
            " WHEN NEW.seq IS NOT (SELECT COALESCE(MAX(seq), 0) + 1 FROM temp.write_journal)"
            " BEGIN SELECT RAISE(ABORT, 'write journal: the next sequence number only'); END",
        ]
        for table, g in GOVERNED.items():
            statements.extend(_trigger_sql(conn, table, g))
        for sql in statements:
            conn.execute(sql)
    except sqlite3.Error:
        for name in [
            r[0] for r in conn.execute("SELECT name FROM temp.sqlite_master WHERE name LIKE 'wj_%'")
        ]:
            conn.execute(f"DROP TRIGGER IF EXISTS temp.{name}")
        conn.execute("DROP TABLE IF EXISTS temp.write_journal")
        conn.execute("DROP TABLE IF EXISTS temp.write_scope_open")
        if not _failed_once:
            _failed_once.append(True)
            log.warning("write journal: not installed (the declaration does not fit the schema)")
        return False
    return True


def begin(tx: Tx) -> None:
    """At the start of a write transaction: install on first use, then start from empty tables so
    nothing left by an earlier transaction is ever judged. Does nothing when the switch is off."""
    tx.write_journal_on = False
    if not enabled():
        if not _off_logged:  # how an operator sees it is off: one line, the first write after start
            _off_logged.append(True)
            log.warning("write journal: switched off by %s=off", ENV)
        return
    try:  # one statement: the table is there, and whether an earlier transaction left rows
        left = tx.conn.execute("SELECT 1 FROM temp.write_journal LIMIT 1").fetchone()
    except sqlite3.OperationalError:  # first write of this connection (or its install rolled back)
        if not install(tx.conn):
            return
        left = None
    if left is not None:
        tx.conn.execute("DELETE FROM temp.write_journal")
        tx.conn.execute("DELETE FROM temp.write_scope_open")
    tx.write_journal_on = True


@contextmanager
def authorize(tx: Tx, actions: tuple[str, ...], footprint: tuple[Entry, ...]) -> Iterator[None]:
    """A scope: the rows written inside carry its id. Nested scopes stamp the innermost one; on exit
    the scope closes, so later writes can never reuse it. A no-op when the journal is off."""
    if not tx.write_journal_on:
        yield
        return
    scopes = tx.write_scopes
    scope_id = len(scopes) + 1
    scopes[scope_id] = Scope(actions, footprint)
    # ids rise with nesting, so the innermost open scope is the highest id
    tx.conn.execute("INSERT INTO temp.write_scope_open VALUES (?)", (scope_id,))
    try:
        yield
    finally:
        if tx.conn.in_transaction:  # a rollback has emptied the temp rows with the rest
            tx.conn.execute("DELETE FROM temp.write_scope_open WHERE scope_id = ?", (scope_id,))


def _covered(
    scope: Scope | None,
    table: str,
    op: str,
    obj: str | None,
    key: str | None,
    cols: str,
    val: str | None,
) -> bool:
    if scope is None:
        return False
    written = frozenset(c for c in cols.split(",") if c and c != "*")
    for e in scope.footprint:
        if (
            e.table == table
            and e.operation == op
            and e.object_id == obj
            and (e.key is None or e.key == key)
            and (e.columns is None or written <= e.columns)
            and (e.value is None or e.value == val)
        ):
            return True
    return False


def observe(tx: Tx) -> None:
    """Before COMMIT: count the journal rows no scope covers and log each table once. Never
    raises."""
    if not tx.write_journal_on:
        return
    try:
        scopes = tx.write_scopes
        rows = tx.conn.execute(
            "SELECT tbl, op, object_id, row_key, cols, val, scope_id FROM temp.write_journal"
        ).fetchall()
        if not rows:
            return
        bad: Counter[tuple[str, str]] = Counter()
        for table, op, obj, key, cols, val, scope_id in rows:
            if _covered(scopes.get(scope_id), table, op, obj, key, cols, val):
                _counts[(table, op, "covered")] += 1
            else:
                _counts[(table, op, "uncovered")] += 1
                bad[(table, op)] += 1
        tx.conn.execute("DELETE FROM temp.write_journal")
        tx.conn.execute("DELETE FROM temp.write_scope_open")
        for (table, op), n in sorted(bad.items()):
            if table not in _logged:
                _logged.add(table)
                log.warning(
                    "write journal: table %s, %s: %d row(s) outside an authorized scope",
                    table,
                    op,
                    n,
                )
    except Exception:  # noqa: BLE001 - observing never breaks the write it watches
        if not _failed_once:
            _failed_once.append(True)
            log.warning("write journal: the observation failed")


def counts() -> dict[tuple[str, str, str], int]:
    """The observation window so far: (table, operation, covered | uncovered) -> rows."""
    return dict(_counts)


def reset_process_state() -> None:
    """For tests: forget what this process logged and counted."""
    _logged.clear()
    _counts.clear()
    _failed_once.clear()
    _off_logged.clear()
