"""CL-853 S4 (§2.7): the write journal and the authorization scope, in OBSERVE mode.

Nothing here refuses a write. Per connection, in the TEMP schema only (never `main`: the database
file and its `schema_version` are untouched), row-level triggers journal every changed row of the
governed tables (`auth/write_catalogue.governed_tables`). A domain function may open a scope
around its writes.

    with authorize(tx, ("ticket.move_work",), (Entry("tickets", "update", ticket_id),)):
        ...

Every journal row is stamped with the innermost open scope. At the end of the body, before COMMIT,
`observe` judges each row: it must lie in the footprint of the scope that wrote it, and the scope
must meet the matching entry's action requirements. The rows that do not are only
COUNTED and logged: once per table per process, with the table, the operation and the count, never a
row value or a name. The counts (`counts()`) are the observation window S6 reads.

The journal tables are WITHOUT ROWID with an explicit primary key; the journal's key is its sequence
number, and a BEFORE INSERT trigger refuses a sequence number that is not the next one (as the
revision tables do). The triggers record only while a `write_tx` is active (a TEMP state flag the
transaction sets and clears), so a bare `Database.write` on the same connection leaves no rows.

OBSERVING NEVER BREAKS A WRITE. Every step of the journal, the log lines included, runs in a guard.
A failure switches the journal off for the rest of the process, once, with one line (and drops the
connection's triggers), and the write goes on if its transaction is still open. When SQLite rolls
back the transaction itself, the original error must reach the caller before any further write.
A declaration that does not fit the schema creates nothing.
`CHL_WRITE_JOURNAL=off` skips the installation altogether (default on), so a host can switch the
journal off without a new image; `write_tx` then does exactly what it did.
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import sys
import threading
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING, Any
from weakref import WeakSet

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import permission_catalogue
from crewhub_loops.auth.write_catalogue import (
    GOVERNED,
    GOVERNED_PLUGINS,
    IDENTITY,
    Approval,
    Governed,
)
from crewhub_loops.timeutil import now_iso

if TYPE_CHECKING:
    from crewhub_loops.domain.tx import Tx

log = logging.getLogger(__name__)

ENV = "CHL_WRITE_JOURNAL"
INSERT, UPDATE, DELETE = "insert", "update", "delete"

# What an automation does to a ticket: no action of the catalogue.
SYSTEM_VERBS = frozenset({"add_label", "ask", "ask_person", "send_to"})
# What the importer of a features file does itself (`tickets._feature_seed_effects`): no action of
# the catalogue either, and no claim that a person approved it.
IMPORT_VERBS = frozenset({"seed_feature", "seed_feature_ready"})
# What crewhub sets up without a person: the start from the config file and the operator's command.
# No action of the catalogue, so nobody can get it as a right. Counted under a word of its own.
SETUP = Approval(("setup",))
# A write of somebody's own state: no action of the catalogue decides it. For a function that hands
# the action on; `authorize` itself takes `own_state`.
OWN_STATE = Approval(("own state",))
_ACTIONS = (
    SYSTEM_VERBS | IMPORT_VERBS | {*SETUP, *IDENTITY} | {a.id for a in permission_catalogue.ACTIONS}
)


def _known(word: object) -> bool:
    """Whatever a plugin hands on: a list or a dict cannot even be looked up."""
    return isinstance(word, str) and word in _ACTIONS


def approval(action: str) -> Approval:
    """The action that a function hands on to the one that writes. Made once, where the module is
    read, from a word in the code (a test holds both for crewhub and its own plugins). A word nobody
    knows is refused in crewhub's own modules only, so a test finds it before a release and no data
    or setting can stop the start. For anybody else, a plugin, it refuses nothing: what is written
    under it counts as not covered, and an admin gets it by name (`unknown_words`)."""
    if not _known(action):
        caller = str(sys._getframe(1).f_globals.get("__name__", ""))
        if caller.startswith("crewhub_loops."):
            raise ValueError(f"write journal: there is no action {action}")
        with _lock:
            _note_word(action, caller.partition(".")[0])
        log.error("write journal: %s names an action nobody knows", caller.partition(".")[0])
    return Approval((action,))


_lock = threading.Lock()
# (table, operation, groups, actions) already named in the log, this process (tests clear it)
_logged: set[tuple[str, str, str, str]] = set()
_unknown: dict[str, str] = {}  # an action somebody named and nobody knows: the module, if known
# Strict test mode (CL-853 B1), switched on ONLY by the test session (`force_strict`, from pytest's
# own configuration): the product reads no environment variable for it. Three append-only logs the
# judge reads through its own cursors, so a test that inspects them or an observation reset can
# never drain what the judge still has to see.
_strict_log: list[tuple[str, str, str | None, str]] = []  # (table, op, object, "opener > issuer")
_strict_off: list[str] = []  # a write transaction ran while the journal was off or failed
_cursors = {"judge": 0, "off": 0, "inspect": 0}
# CL-853 B2a, strict test mode only: every product function that issued a journalled write to a
# governed table (covered by a scope or not): the sites the test run reached. Session-long: no
# test's look and no reset takes it away.
_seen_issuers: set[str] = set()


def seen_issuers() -> list[str]:
    """Tests: the product functions (`module path::qualified name`) that issued a journalled write
    to a governed table in this process, covered or not, sorted."""
    with _lock:
        return sorted(_seen_issuers)


# CL-916, strict test mode only: the roads the test run reached, `action | table | operation` of
# every covered write a product function issued. Session-long, as the issuers are.
_seen_roads: set[str] = set()


def seen_roads() -> list[str]:
    """Tests: the covered write roads this process reached, sorted."""
    with _lock:
        return sorted(_seen_roads)


# (table, operation, "covered" | "uncovered" | "setup")
_counts: Counter[tuple[str, str, str]] = Counter()


@dataclass(frozen=True)
class Failure:
    """When the journal went off by a failure, and the table of the change it broke, if one."""

    since: str
    table: str | None
    shape: bool = False  # the table does not have the shape expected: a restart does not help


_dead: list[Failure] = []  # a failure switched the journal off for this process; the first counts
_off_logged: list[bool] = []  # the off line is said once per process


def enabled() -> bool:
    """The host's switch: anything but `off` (any case) leaves the journal on, until a failure."""
    return not _dead and os.environ.get(ENV, "on").strip().lower() != "off"


_unfit: set[str] = set()  # tables of plugins that are there and do not fit the declaration


def unwatched() -> int:
    """How many tables of plugins the journal does not watch, while it goes on itself."""
    with _lock:
        return len(_unfit)


def whole() -> str:
    """For the proof of a day: "on" only when every table it knows is watched."""
    state = "failed" if _dead else "on" if enabled() else "off"
    return "unwatched" if state == "on" and unwatched() else state


def status() -> dict[str, str | bool | None]:
    """For an admin's health answer: on, off by the setting, or failed (since when, which table)."""
    with _lock:
        failure = _dead[0] if _dead else None
    if failure is not None:
        return {
            "state": "failed",
            "since": failure.since,
            "table": failure.table,
            "shape": failure.shape,
        }
    return {"state": "on" if enabled() else "off", "since": None, "table": None, "shape": False}


# connection id -> (rows the journal's own statements changed, the connection's total_changes after
# the last of them). A connection object cannot carry an attribute nor be weakly referenced, so the
# count is keyed by id and never evicted (an int per connection; they are few and long-lived): a
# live connection's total_changes never falls below its stored one, so the reset in `own_changes`
# only hits a NEW connection that reuses an old id.
_own: dict[int, tuple[int, int]] = {}


def own_changes(conn: sqlite3.Connection) -> int:
    """How many rows the journal's own statements and triggers wrote on this connection. A live
    connection's `total_changes` never falls below the one last seen here, so if it did, the id was
    REUSED by a new connection: the stale count is dropped. The last seen total is kept on every
    read."""
    own, last = _own.get(id(conn), (0, 0))
    total = conn.total_changes
    if total < last:
        own = 0
    _own[id(conn)] = (own, total)
    return own


# Connections whose write transaction is open and observed: the triggers' WHEN reads this through
# `wj_active()`. Set by `begin`, cleared by `observe` and, whatever happens, by `end`.
_active: set[int] = set()


def end(tx: Tx) -> None:
    """The last thing a write transaction does, in a finally: the triggers stop recording on every
    exit (commit, rollback, an exception), so a bare write that follows is never journalled."""
    _active.discard(id(tx.conn))
    tx.write_journal_on = False


def _bump(cid: int) -> int:
    """Called by the generated triggers (the SQL function `wj_own`) after each row they
    write: SQLite keeps a trigger's change in `total_changes` even when the statement that fired it
    fails and rolls back, so each is counted here as it happens."""
    own, last = _own.get(cid, (0, 0))
    _own[cid] = (own + 1, last)
    return 1


def net_changes(conn: sqlite3.Connection) -> int:
    return conn.total_changes - own_changes(conn)


_TABLES = "(?:write_scope_open|write_journal)"
_TEMP_ONLY = re.compile(  # noqa: S608 - a pattern, not a query
    rf"^\s*(?:CREATE TEMP TABLE {_TABLES} "  # noqa: S608
    rf"|DROP TABLE IF EXISTS temp\.{_TABLES}$"
    r"|DROP TRIGGER IF EXISTS temp\.wj_\w+$"
    rf"|INSERT INTO temp\.{_TABLES}[ (]"
    rf"|UPDATE temp\.{_TABLES} SET "
    rf"|DELETE FROM temp\.{_TABLES}(?: WHERE |$))",
    re.I,
)
_SEQ_TRIGGER = (
    "CREATE TEMP TRIGGER wj_seq BEFORE INSERT ON write_journal"
    " WHEN NEW.seq IS NOT (SELECT COALESCE(MAX(seq), 0) + 1 FROM write_journal)"
    " BEGIN SELECT RAISE(ABORT, 'write journal: the next sequence number only'); END"
)


_accepted: set[str] = set()  # data and DDL statements already checked in full (never a trigger)


def _temp_only(sql: str, generated: frozenset[str] = frozenset()) -> None:
    """The journal's row changes are subtracted from `total_changes` (`net_changes`), so a statement
    of `_run` must never reach a main table: it is one of a closed list of temp-only forms, and a
    data statement names no `main` and holds no second statement. A `CREATE TEMP TRIGGER` is
    accepted only if it is byte-equal to one of the strings the generator built from the
    declaration (`generated`, computed once by `install`). Anything else raises, inside the
    journal's own guard (the journal switches off; the user's write goes on). The statements the
    journal runs per write are constants: one already checked in full (an exact string, kept in
    `_accepted`) is not checked again."""
    if sql in _accepted:
        return
    head = sql.lstrip()
    if head.upper().startswith("CREATE TEMP TRIGGER"):
        if sql not in generated:
            raise ValueError("write journal: a trigger that is not one the generator built")
        return
    if _TEMP_ONLY.match(sql) is None:
        raise ValueError("write journal: a statement outside the temp-only forms")
    if not head.upper().startswith(("CREATE", "DROP")) and (
        re.search(r"\bmain\b", sql, re.I) or ";" in sql.rstrip().rstrip(";")
    ):
        raise ValueError("write journal: a data statement that names main or holds two statements")
    _accepted.add(sql)


@contextmanager
def _journal_statement(
    conn: sqlite3.Connection, sql: str, generated: frozenset[str] = frozenset()
) -> Iterator[None]:
    """Check one journal statement and count only its changes, even when execution raises."""
    _temp_only(sql, generated)
    own = own_changes(conn)
    before = conn.total_changes
    try:
        yield
    finally:
        total = conn.total_changes
        _own[id(conn)] = (own + total - before, total)


def _run(
    conn: sqlite3.Connection,
    sql: str,
    params: tuple[object, ...] = (),
    generated: frozenset[str] = frozenset(),
) -> None:
    """Run one statement for journal installation or cleanup."""
    with _journal_statement(conn, sql, generated):
        conn.execute(sql, params)


_unsupported: set[str] = set()


def note_unsupported(kind: str) -> None:
    """A write the permission table has no row for: its rows are counted uncovered, and this says
    so once per kind and process (never raises)."""
    if kind not in _unsupported:
        _unsupported.add(kind)
        _say("write journal: a write the permission table has no row for (%s)", kind)


def _let_through(exc: BaseException) -> None:
    """The journal observes and never breaks a write: it swallows whatever its own steps raise
    (a cancellation included, like the other observers), except an interpreter exit."""
    if isinstance(exc, KeyboardInterrupt | SystemExit):
        raise exc


def _say(message: str, *args: object, loud: bool = False) -> None:
    """A log line that can never raise (a failing handler must not reach a user write)."""
    try:
        (log.error if loud else log.warning)(message, *args)
    except BaseException as exc:  # noqa: BLE001, S110 - a broken handler is not the write's problem
        _let_through(exc)
        pass


def _triggers(conn: sqlite3.Connection) -> list[str]:
    """The journal's triggers that this connection has now."""
    found = conn.execute(
        "SELECT name FROM temp.sqlite_master WHERE type = 'trigger' AND name LIKE 'wj_%'"
    )
    return [str(name) for (name,) in found.fetchall()]


def _drop(conn: sqlite3.Connection) -> None:
    """Remove this connection's journal triggers, so a half-working journal cannot fail a write."""
    try:
        for name in _triggers(conn):
            conn.execute(f"DROP TRIGGER IF EXISTS temp.{name}")
    except BaseException as exc:  # noqa: BLE001, S110 - best effort; the state flag stays 0 either way
        _let_through(exc)
        pass


def _clear(conn: sqlite3.Connection) -> None:
    """Remove the whole journal of this connection: a later install starts from nothing."""
    _drop(conn)
    for name in ("write_journal", "write_scope_open"):
        try:
            conn.execute(f"DROP TABLE IF EXISTS temp.{name}")
        except BaseException as exc:  # noqa: BLE001, S110 - best effort, as `_drop`
            _let_through(exc)


def _kind(exc: BaseException | None) -> str:
    """The kind of a fault for the log, never its text: that can quote what was written."""
    if exc is None:
        return ""
    return f", {getattr(exc, 'sqlite_errorname', None) or type(exc).__name__}"


def _off(
    what: str, exc: BaseException | None, table: str | None = None, shape: str | None = None
) -> None:
    """The journal is off for this process from now on. The first time says so."""
    with _lock:
        if _dead:
            return
        _dead.append(Failure(now_iso(), shape or table, shape is not None))
    if table is not None:
        _say(
            "write journal: it failed at a change of %s and is switched off for this process;"
            " the change was made without it (%s%s)",
            table,
            what,
            _kind(exc),
            loud=True,
        )
    else:
        _say("write journal: switched off for this process (%s%s)", what, _kind(exc))


def _fail(
    tx: Tx,
    what: str,
    exc: BaseException | None = None,
    *,
    table: str | None = None,
    shape: str | None = None,
) -> None:
    """Disable the journal once. Cleanup must leave the write transaction intact. `table`: the
    journal made a change of it fail. `shape`: a table that does not have the shape expected."""
    _off(what, exc, table, shape)
    conn = tx.conn
    _clear(conn)
    _active.discard(id(conn))
    if strict_on():
        _off_log(tx).append(f"failed ({what})")
    if not conn.in_transaction:
        raise sqlite3.OperationalError("Write transaction ended during journal cleanup")


# A statement that can fire a trigger, and its table. `OR FAIL` keeps the rows it made before the
# error, so it is never run twice.
_WRITE = re.compile(
    r"\s*(?:WITH\b.*?\b)?(?:INSERT|REPLACE|UPDATE|DELETE)\b(?!\s+OR\s+FAIL\b)"
    r"(?:\s+OR\s+\w+)?(?:\s+(?:INTO|FROM))?\s+(?:main\.)?[\"`\[]?(\w+)",
    re.I | re.S,
)
_ITS_OWN = re.compile(r"write.journal|write_scope_open")  # in the text of a constraint error


def is_full(tx: Tx, error: sqlite3.Error) -> bool:
    """Whether the memory of the temporary tables is about at its limit (`db/connection.py`), so
    this error is the journal's own. Only for a write that cannot be tried without it: a statement
    that stops gives its pages back, so after one large statement this does not see it."""
    if (
        getattr(error, "sqlite_errorcode", None) != sqlite3.SQLITE_FULL
        or not tx.conn.in_transaction
    ):
        return False
    try:
        pages, free, most = (
            tx.conn.execute(f"PRAGMA temp.{name}").fetchone()[0]
            for name in ("page_count", "freelist_count", "max_page_count")
        )
    except sqlite3.Error:
        return False
    return bool(pages - free + 8 >= most)


def make_room(tx: Tx, error: sqlite3.Error) -> None:
    """A write of many rows cannot run again: it is refused, and the journal goes off and gives its
    memory back, so the next one goes through."""
    error.journal_memory = True  # type: ignore[attr-defined]  # no disk is full (`fault_record`)
    tx.write_journal_on = False
    _fail(tx, "a change of many rows", error)


def may_be_the_cause(tx: Tx, sql: str, error: sqlite3.Error) -> bool:
    """Whether a statement that failed may have failed because of the journal: a write, on a
    connection that has the journal's triggers (also one that was left behind after the journal
    went off), with an error that stays the same when nothing changed. Busy, locked, interrupted
    and a disk fault come and go, so they never count. Full counts: the journal's memory has a
    limit, and a disk that is full refuses the second try as well. A constraint counts only when it
    is one of the journal's own tables. A plugin's statement never counts: it cannot reach these
    triggers."""
    conn = tx.conn
    code = getattr(error, "sqlite_errorcode", None)
    if code is None or not conn.in_transaction or tx.plugin_window or not _WRITE.match(sql):
        return False
    kind = code & 0xFF
    if kind == sqlite3.SQLITE_CONSTRAINT:
        if _ITS_OWN.search(str(error)) is None:
            return False
    elif kind not in (
        sqlite3.SQLITE_ERROR,
        sqlite3.SQLITE_CORRUPT,
        sqlite3.SQLITE_SCHEMA,
        sqlite3.SQLITE_FULL,
    ):
        return False
    try:
        return bool(_triggers(conn))
    except sqlite3.Error:
        return False


@contextmanager
def set_aside(tx: Tx, sql: str, error: sqlite3.Error) -> Iterator[None]:
    """The body runs the failed statement once more, without the journal's triggers. It works: the
    journal was the cause, the change stays and the journal goes off. It fails again: the triggers
    come back and the statement's own error goes out, as without a journal. Going back over the
    savepoint ends a read that is still open on this connection; that takes a statement that is
    wrong in itself, since a real constraint error never comes here."""
    conn = tx.conn
    try:
        conn.execute("SAVEPOINT wj_aside")
        try:
            for name in _triggers(conn):
                conn.execute(f"DROP TRIGGER IF EXISTS temp.{name}")
            try:
                yield
            except sqlite3.Error as own:
                error = own
                raise
        except sqlite3.Error:
            if conn.in_transaction:
                conn.execute("ROLLBACK TO wj_aside")
                conn.execute("RELEASE wj_aside")
            raise
        conn.execute("RELEASE wj_aside")
    except sqlite3.Error:
        raise error from None
    tx.write_journal_on = False
    found = _WRITE.match(sql)
    _fail(tx, "statement", error, table="" if found is None else found.group(1))


@dataclass(frozen=True)
class Entry:
    """One row a scope may write: the table, the operation, the object (None: any object of the
    table, for a named maintenance sweep), and, when given, the row key, the column GROUPS that may
    change (`Governed.groups`) and the new value of the table's value column.

    A scope needs one of `actions` and every one of `required_actions` when supplied. An omitted
    list imposes no condition. An explicitly empty list never matches."""

    table: str
    operation: str
    object_id: str | None
    key: str | None = None
    columns: frozenset[str] | None = None
    value: str | None = None
    actions: tuple[str, ...] | None = None
    required_actions: tuple[str, ...] | None = None

    def permits(self, scope: Scope) -> bool:
        if self.actions is not None and not any(a in scope.actions for a in self.actions):
            return False
        if self.required_actions is None:
            return True
        return (
            not scope.own_state
            and bool(self.required_actions)
            and all(a in scope.actions for a in self.required_actions)
        )


def one_row(
    table: str, operation: str, object_id: str, *columns: str, key: str | None = None
) -> tuple[Entry]:
    """The short form of a footprint: ONE named row, and for an update exactly the column groups it
    may change. What the long form can leave open (any object, every column of an update) this one
    refuses."""
    if not object_id or bool(columns) != (operation == UPDATE):
        raise ValueError(f"write journal: {operation} of {table} does not name its row or columns")
    return (Entry(table, operation, object_id, key, frozenset(columns) or None),)


def row_key(tx: Tx, table: str, **parts: str | int) -> str:
    """The key of one row of a table whose key has several columns, for the `key` of an `Entry`.
    The database makes this text, as it does in the journal: made here it could differ in a quote
    or an accent. Each value first takes the type of its column, as it does when it is stored: a
    number in a text column is text."""
    names = GOVERNED[table].key_col
    if not isinstance(names, tuple) or set(parts) != set(names):
        raise ValueError(f"write journal: this is not the key of a row of {table}")
    if any(isinstance(part, bytes | bytearray | memoryview) for part in parts.values()):
        raise ValueError(f"write journal: raw bytes in the key of a row of {table}")
    kinds = {r[1]: r[2] for r in tx.conn.execute(f"PRAGMA main.table_info({table})")}  # noqa: S608
    values = ", ".join(f"CAST(? AS {kinds[name]})" for name in names)
    made = tx.conn.execute(f"SELECT json_array({values})", [parts[name] for name in names])  # noqa: S608
    return str(made.fetchone()[0])


def names[T](tx: Tx, road: str, make: Callable[[], T], otherwise: T) -> T:
    """What `make` looks up only to tell the journal which rows a write touches, and by which
    right. It reads and never writes.

    The one place for a fault in it, whatever the fault is: the log says once on which road, the
    write goes on with `otherwise` and its rows count as not covered. The journal itself still
    works, so it stays on. A refusal goes through, and so does every fault once the transaction has
    ended: later statements would each be saved by themselves."""
    try:
        return make()
    except ApiError:
        raise
    except Exception as exc:
        if not tx.conn.in_transaction:
            raise
        if road not in _unsupported:
            _unsupported.add(road)
            kind = type(exc).__name__  # never its text: that can hold a value
            _say("write journal: the rows of a write could not be named (%s, %s)", road, kind)
        return otherwise


@dataclass(frozen=True)
class Scope:
    actions: tuple[str, ...]
    footprint: tuple[Entry, ...]
    own_state: bool = False  # the caller's own row: no catalogue action decides it

    @cached_property
    def _by_row(self) -> dict[tuple[str, str, str | None, str | None], list[Entry]]:
        found: dict[tuple[str, str, str | None, str | None], list[Entry]] = {}
        for e in self.footprint:
            found.setdefault((e.table, e.operation, e.object_id, e.key), []).append(e)
        return found

    def about(self, table: str, op: str, obj: str | None, key: str | None) -> Iterator[Entry]:
        """The entries whose table, operation, object and row key fit this row (None in an entry:
        any). By key, so a change of many rows does not lay each row beside the whole list."""
        for o in {obj, None}:
            for k in {key, None}:
                yield from self._by_row.get((table, op, o, k), ())


_NO_TABLE = "{}: not a table"


def _problems(conn: sqlite3.Connection, table: str, g: Governed) -> list[str]:
    """What in a governed declaration does not fit the schema (checked BEFORE anything is made)."""
    columns = {r[1]: r[2] for r in conn.execute(f"PRAGMA main.table_info({table})")}  # noqa: S608
    if not columns:
        return [_NO_TABLE.format(table)]
    found = [f"{table}: {problem}" for problem in g.key_problems(columns)]
    for col in (g.object_col, *g.key_cols, g.value_col):
        if col is not None and col not in columns:
            found.append(f"{table}: no column {col}")
    if g.groups:
        grouped = [c for _, cols in g.groups for c in cols]
        if sorted(grouped) != sorted(columns):
            found.append(f"{table}: the groups are not a partition of the columns")
    return found


def _trigger_sql(conn: sqlite3.Connection, table: str, g: Governed) -> list[str]:
    columns = [r[1] for r in conn.execute(f"PRAGMA main.table_info({table})")]  # noqa: S608
    # unqualified names inside a trigger body: SQLite refuses a schema-qualified INSERT target there
    scope = "(SELECT MAX(scope_id) FROM write_scope_open)"
    seq = "(SELECT COALESCE(MAX(seq), 0) + 1 FROM write_journal)"

    def key(ref: str) -> str:
        if g.key_col is None or isinstance(g.key_col, str):
            return f"{ref}.{g.key_col}" if g.key_col else "''"
        # Raw bytes in a text column would make json_array fail and with it the user's write: such
        # a row has no key, so no scope that names a key covers it.
        parts = ", ".join(f"{ref}.{col}" for col in g.key_col)
        kinds = ", ".join(f"typeof({ref}.{col})" for col in g.key_col)
        return f"CASE WHEN 'blob' IN ({kinds}) THEN NULL ELSE json_array({parts}) END"

    def value(ref: str) -> str:
        return f"{ref}.{g.value_col}" if g.value_col else "NULL"

    groups = g.groups or tuple((c, (c,)) for c in columns)
    changed = " || ".join(
        f"CASE WHEN ({', '.join('OLD.' + c for c in cols)}) IS NOT"
        f" ({', '.join('NEW.' + c for c in cols)}) THEN '{name},' ELSE '' END"
        for name, cols in groups
    )

    def row(op: str, ref: str, cols: str) -> str:
        # the names come from the code's own declaration, validated against the schema first
        return (
            "INSERT INTO write_journal"  # noqa: S608
            " (seq, tbl, op, object_id, row_key, cols, val, scope_id)"
            f" VALUES ({seq}, '{table}', '{op}', {ref}.{g.object_col}, {key(ref)}, {cols},"
            f" {value(ref)}, {scope}); SELECT wj_own();"
        )

    def create(suffix: str, event: str, body: str, when: str = "") -> str:
        head = f"CREATE TEMP TRIGGER wj_{table}_{suffix} AFTER {event} ON main.{table}"
        return f"{head} WHEN wj_active() = 1{when} BEGIN {body} END"  # noqa: S608

    star = repr("*")
    triggers = [
        create("i", "INSERT", row(INSERT, "NEW", star)),
        create("u", "UPDATE", row(UPDATE, "NEW", changed)),
        create("d", "DELETE", row(DELETE, "OLD", star)),
    ]
    # a change of the key itself touches two rows: the old one is recorded too
    if isinstance(g.key_col, tuple):
        names = (g.object_col, *g.key_col)
        moved = (
            f" AND ({', '.join('OLD.' + c for c in names)})"
            f" IS NOT ({', '.join('NEW.' + c for c in names)})"
        )
        triggers.append(create("k", "UPDATE", row(UPDATE, "OLD", changed), moved))
    return triggers


def attach_plugin_tables(conn: sqlite3.Connection) -> None:
    """An installation can add plugin tables after the first write opened the journal."""
    if (
        conn.execute(
            "SELECT 1 FROM temp.sqlite_schema WHERE type = 'table' AND name = 'write_journal'"
        ).fetchone()
        is None
    ):
        return
    generated = frozenset(
        sql
        for table, g in GOVERNED_PLUGINS.items()
        if not _problems(conn, table, g)
        for sql in _trigger_sql(conn, table, g)
    )
    for sql in sorted(generated):
        _run(conn, sql, generated=generated)


def install(conn: sqlite3.Connection) -> bool:
    """Create the journal on this connection. False (and nothing created) when the declaration does
    not fit the schema or a statement fails."""
    for table, g in GOVERNED.items():
        if _problems(conn, table, g):
            return False
    cid = id(conn)
    seen = _own.get(cid)
    if seen is None or conn.total_changes < seen[1]:  # absent, or the id of a dead connection
        _own[cid] = (0, conn.total_changes)  # a live connection keeps its count
    conn.create_function("wj_own", 0, lambda: _bump(cid))
    conn.create_function("wj_active", 0, lambda: 1 if cid in _active else 0)
    statements = [
        "CREATE TEMP TABLE write_scope_open (scope_id INTEGER PRIMARY KEY) WITHOUT ROWID",
        "CREATE TEMP TABLE write_journal (seq INTEGER PRIMARY KEY, tbl TEXT NOT NULL,"
        " op TEXT NOT NULL, object_id TEXT, row_key TEXT, cols TEXT NOT NULL, val TEXT,"
        " scope_id INTEGER) WITHOUT ROWID",
        _SEQ_TRIGGER,
    ]
    for table, g in GOVERNED.items():
        statements.extend(_trigger_sql(conn, table, g))
    generated = frozenset(q for q in statements if q.startswith("CREATE TEMP TRIGGER"))
    try:
        for sql in statements:
            _run(conn, sql, generated=generated)
        attach_plugin_tables(conn)
    except (sqlite3.Error, ValueError):
        if not conn.in_transaction:
            raise
        _drop(conn)
        for name in ("write_journal", "write_scope_open"):
            conn.execute(f"DROP TABLE IF EXISTS temp.{name}")
        return False
    return True


def _unwatched(conn: sqlite3.Connection) -> str | None:
    """A table that has lost a trigger of the journal: SQLite takes them away with the table itself,
    so also when a table is made again. A plugin's table counts from when it is there; one that does
    not fit cannot be watched, and that is said once."""
    has: dict[str, int] = dict(
        conn.execute(
            "SELECT tbl_name, count(*) FROM temp.sqlite_master"
            " WHERE type = 'trigger' AND name LIKE 'wj_%' GROUP BY tbl_name"
        ).fetchall()
    )

    def lost(table: str, g: Governed) -> bool:
        return has.get(table, 0) < (4 if isinstance(g.key_col, tuple) else 3)

    for table, g in GOVERNED.items():
        if lost(table, g):
            return table
    for table, g in GOVERNED_PLUGINS.items():
        if not lost(table, g):
            if table in _unfit:  # an update of the plugin put it right
                with _lock:
                    _unfit.discard(table)
            continue
        wrong = _problems(conn, table, g)
        if not wrong:
            return table
        there = wrong != [_NO_TABLE.format(table)]
        with _lock:
            new = there and table not in _unfit
            (_unfit.add if there else _unfit.discard)(table)
        if new:  # the name is a word of the code's own declaration
            _say(
                "write journal: table %s is not watched, it does not have the shape expected", table
            )
    return None


def begin(tx: Tx) -> None:
    """At the start of a write transaction: install on first use, start from empty tables so
    nothing left by an earlier transaction is ever judged, and let the triggers record. Does
    nothing when the switch is off. A diagnostic error is recoverable only inside a live
    transaction. After a rollback, the next statement would commit on its own."""
    tx.write_journal_on = False
    try:
        if not enabled():
            if strict_on():
                _off_log(tx).append("dead" if _dead else f"{ENV}=off")
            if not _dead and not _off_logged:  # how an operator sees it is off: one line
                _off_logged.append(True)
                _say("write journal: switched off by %s=off", ENV)
            if _dead and _triggers(tx.conn):  # a rollback brought them back, or another connection
                _clear(tx.conn)
            return
        conn = tx.conn
        try:  # one statement: the tables are there, and whether an earlier transaction left rows
            left = conn.execute(
                "SELECT 1 FROM temp.write_journal UNION ALL SELECT 1 FROM temp.write_scope_open"
                " LIMIT 1"
            ).fetchone()
        except (
            sqlite3.OperationalError
        ):  # the first write of this connection, or a rolled-back install
            if not conn.in_transaction:
                raise
            if not install(conn):
                wrong = [table for table, g in GOVERNED.items() if _problems(conn, table, g)]
                of = f": {', '.join(wrong)}" if wrong else ""
                what = f"the declaration does not fit the schema{of}"
                _fail(tx, what, shape=wrong[0] if wrong else None)
                return
            left = None
        if left is not None:
            _run(conn, "DELETE FROM temp.write_journal")
            _run(conn, "DELETE FROM temp.write_scope_open")
        _active.add(id(conn))  # the triggers record from here until `end`
        tx.write_journal_on = True
    except BaseException as exc:  # noqa: BLE001 - observing never breaks the write it watches
        _let_through(exc)
        tx.write_journal_on = False
        if not tx.conn.in_transaction:
            end(tx)
            raise
        _fail(tx, "start", exc)


@contextmanager
def authorize(
    tx: Tx,
    actions: tuple[str, ...],
    footprint: tuple[Entry, ...],
    *,
    own_state: bool = False,
) -> Iterator[None]:
    """A scope: the rows written inside carry its id. Nested scopes stamp the innermost one; on exit
    the scope closes, so later writes can never reuse it. A no-op when the journal is off.
    After a journal failure the write can continue only if its transaction is still open."""
    if not tx.write_journal_on:
        yield
        return
    scope_id = 0
    try:
        scopes = tx.write_scopes
        scope_id = len(scopes) + 1
        scopes[scope_id] = Scope(actions, footprint, own_state)
        # ids rise with nesting, so the innermost open scope is the highest id
        open_sql = "INSERT INTO temp.write_scope_open VALUES (?)"
        with _journal_statement(tx.conn, open_sql):
            tx.conn.execute(open_sql, (scope_id,))
    except BaseException as exc:  # noqa: BLE001
        _let_through(exc)
        tx.write_journal_on = False
        if not tx.conn.in_transaction:
            raise
        _fail(tx, "scope", exc)
        scope_id = 0
    try:
        yield
    finally:
        if scope_id:
            try:
                if tx.conn.in_transaction:  # a rollback has emptied the temp rows with the rest
                    close_sql = "DELETE FROM temp.write_scope_open WHERE scope_id = ?"
                    with _journal_statement(tx.conn, close_sql):
                        tx.conn.execute(close_sql, (scope_id,))
            except BaseException as exc:  # noqa: BLE001
                _let_through(exc)
                tx.write_journal_on = False
                if not tx.conn.in_transaction:
                    raise
                _fail(tx, "scope", exc)


def _covering(
    scope: Scope | None,
    table: str,
    op: str,
    obj: str | None,
    key: str | None,
    cols: str,
    val: str | None,
) -> Iterator[Entry]:
    """The entries of the scope that cover this row; none: the row is not covered."""
    if scope is None or not (scope.actions or scope.own_state):
        return
    if not all(map(_known, scope.actions)):
        return  # a word of nobody approves nothing: a slip shows as a write not covered
    whole = cols == "*"  # an insert or a delete writes every group
    written = frozenset(c for c in cols.split(",") if c and c != "*")
    for e in scope.about(table, op, obj, key):
        if (
            (e.columns is None or (not whole and written <= e.columns))
            and (e.value is None or e.value == val)
            and e.permits(scope)
        ):
            yield e


def _covered(
    scope: Scope | None,
    table: str,
    op: str,
    obj: str | None,
    key: str | None,
    cols: str,
    val: str | None,
) -> bool:
    return next(_covering(scope, table, op, obj, key, cols, val), None) is not None


def _roads(scope: Scope, covering: Iterable[Entry]) -> set[str]:
    """Strict test mode: one road per action that let a row through; the caller's own row is `own`.
    An action the request carries beside it for another row or table is no road of this one."""
    return {
        f"{action} | {e.table} | {e.operation}"
        for e in covering
        for action in scope.actions or ("own",)
        if (e.actions is None and e.required_actions is None)
        or action in (e.actions or ()) + (e.required_actions or ())
    }


def _note_word(word: object, module: str = "") -> None:
    """Keep by name what crewhub does not know: at most ten, and only what looks like an action."""
    fits = isinstance(word, str) and re.fullmatch(r"[a-z0-9_.-]{1,60}", word)
    name = str(word) if fits else "(no action at all)"
    if name in _unknown or len(_unknown) < 10:
        _unknown[name] = module[:80] or _unknown.get(name, "")


def _named(cols: str, scope: Scope | None) -> tuple[str, str]:
    """The column groups and the actions of a write, for the log. Only words of the code's own
    lists, never a value: an action they do not have is `unknown`, the caller's own row is `own`,
    and `none` is a write without any approval."""
    groups = "all" if cols == "*" else cols.strip(",") or "none"
    if scope is None or not scope.actions:
        return groups, "own" if scope is not None and scope.own_state else "none"
    return groups, ",".join(sorted({a if _known(a) else "unknown" for a in scope.actions}))


def observe(tx: Tx) -> None:
    """Before COMMIT: count the journal rows no scope covers and log each combination of table,
    operation, column groups and actions once per process; stop the triggers recording. A journal
    failure is recoverable while the transaction remains open."""
    if not tx.write_journal_on:
        return
    try:
        if gone := _unwatched(tx.conn):
            tx.write_journal_on = False
            _fail(tx, f"{gone} is not watched any more")
            return
        scopes = tx.write_scopes
        rows = tx.conn.execute(
            "SELECT tbl, op, object_id, row_key, cols, val, scope_id, seq FROM temp.write_journal"
        ).fetchall()
        _active.discard(id(tx.conn))
        if not rows:
            return
        bad: Counter[tuple[str, str, str, str]] = Counter()
        strict = strict_on()  # once per transaction: the production path pays nothing per row
        with _lock:
            for table, op, obj, key, cols, val, scope_id, seq in rows:
                row = (scopes.get(scope_id), table, op, obj, key, cols, val)
                covered = _covered(*row)
                site = _issuer_of(tx, seq) if strict else ""
                if strict and not _in_sandbox(tx):
                    issuer = site.partition(" > ")[2]  # `opener > issuer`; "" or unattributed: none
                    if "::" in issuer:
                        _seen_issuers.add(issuer)
                        if covered:
                            _seen_roads.update(_roads(scopes[scope_id], _covering(*row)))
                if covered:
                    kind = "setup" if scopes[scope_id].actions == SETUP else "covered"
                    _counts[(table, op, kind)] += 1
                else:
                    _counts[(table, op, "uncovered")] += 1
                    scope = scopes.get(scope_id)
                    for word in () if scope is None else scope.actions:
                        if not _known(word):
                            _note_word(word)
                    bad[(table, op, *_named(cols, scopes.get(scope_id)))] += 1
                    if strict:
                        _row_log(tx).append((table, op, obj, site))
        _run(tx.conn, "DELETE FROM temp.write_journal")
        _run(tx.conn, "DELETE FROM temp.write_scope_open")
        for combination, n in sorted(bad.items()):
            with _lock:
                first = combination not in _logged
                _logged.add(combination)
            if first:  # not `_say`: a log that raises switches the journal off (the guard below)
                (log.error if "unknown" in combination[3] else log.warning)(
                    "write journal: table %s, %s, group %s, action %s:"
                    " %d row(s) outside an authorized scope",
                    *combination,
                    n,
                )
    except BaseException as exc:  # noqa: BLE001 - observing never breaks the write it watches
        _let_through(exc)
        if not tx.conn.in_transaction:
            raise
        _fail(tx, "observation", exc)


# A test that makes SYNTHETIC records on purpose (a statement no range covers, a journal it breaks)
# gives its own database instance a sandbox: only that database's records go to the sandbox logs
# the test reads. Every other database, a background write included, reaches the session judge.
# The database itself, held weakly, and never its address: a new database can get that one, and its
# real uncovered writes would then go to the sandbox, where nobody hears of them.
_sandboxed: WeakSet[object] = WeakSet()
_sandbox_log: list[tuple[str, str, str | None, str]] = []
_sandbox_off: list[str] = []


def sandbox(db: object) -> None:
    """Tests: this database instance's strict records go to the sandbox logs (`sandbox_take`)."""
    _sandboxed.add(db)


def _in_sandbox(tx: Tx) -> bool:
    return tx.strict_db is not None and tx.strict_db in _sandboxed


def sandbox_clear() -> None:
    _sandboxed.clear()
    _sandbox_log.clear()
    _sandbox_off.clear()


def sandbox_take() -> tuple[list[tuple[str, str, str | None, str]], list[str]]:
    """Tests: the sandbox's rows and off records since the last call."""
    taken = (list(_sandbox_log), list(_sandbox_off))
    _sandbox_log.clear()
    _sandbox_off.clear()
    return taken


def _row_log(tx: Tx) -> list[tuple[str, str, str | None, str]]:
    return _sandbox_log if _in_sandbox(tx) else _strict_log


def _off_log(tx: Tx) -> list[str]:
    return _sandbox_off if _in_sandbox(tx) else _strict_off


_strict_forced: list[bool] = []  # set by the test session for this process only


def force_strict(on: bool) -> None:
    """Tests: the session turns strict mode on for this process (nothing else can)."""
    _strict_forced[:] = [True] if on else []


def strict_on() -> bool:
    """Tests: strict mode, as the test session set it."""
    return bool(_strict_forced)


def revive() -> None:
    """Tests: a journal an earlier test switched off for the process is on again (strict mode
    judges every test with a live journal, whatever ran before it in the same worker). The
    counts and the own-change state stay."""
    with _lock:
        _dead.clear()
        _off_logged.clear()
        _unfit.clear()


def last_seq(conn: sqlite3.Connection) -> int:
    """Strict test mode: the highest journal sequence number so far (0: none, or no journal)."""
    try:
        return int(
            conn.execute("SELECT COALESCE(MAX(seq), 0) FROM temp.write_journal").fetchone()[0]
        )
    except sqlite3.Error:
        return 0


def _issuer_of(tx: Tx, seq: int) -> str:
    """The group key of journal row `seq`: that of the LATEST statement whose range holds it (a
    savepoint rollback reuses sequence numbers). `""` is a test's own raw SQL: a range exists, and
    it has no product frame. A row NO range covers (a helper writing through `tx.conn`, a reused
    cursor) is never raw: it is its own group, `opener > (unattributed)`, judged like any."""
    for first, last, key in reversed(tx.attrib):
        if first < seq <= last:
            return key
    return f"{tx.opener or 'test-entry:(unknown)'} > (unattributed)"


def _take(cursor: str, log: list[Any]) -> list[Any]:
    with _lock:
        taken = log[_cursors[cursor] :]
        _cursors[cursor] = len(log)
    return taken


def strict_judge_take() -> list[tuple[str, str, str | None, str]]:
    """The judge's: the uncovered rows it has not read yet (a test's own look never moves it)."""
    return _take("judge", _strict_log)


def strict_off_take() -> list[str]:
    """The judge's: the write transactions that ran while the journal was off or failed."""
    return _take("off", _strict_off)


def strict_take() -> list[tuple[str, str, str | None, str]]:
    """A test's own look: the uncovered rows since its last look (the judge is not affected)."""
    return _take("inspect", _strict_log)


def unknown_words() -> list[str]:
    """For a human admin: the actions somebody named that crewhub does not know, a plugin mostly,
    each with the module that named it when it was made there."""
    with _lock:
        return sorted(f"{word} ({module})" if module else word for word, module in _unknown.items())


def counts() -> dict[tuple[str, str, str], int]:
    """The observation window so far: (table, operation, covered | uncovered | setup) -> rows."""
    with _lock:
        return dict(_counts)


def reset_process_state() -> None:
    """For tests: forget what this process logged and counted, and revive a switched-off journal."""
    with _lock:
        _logged.clear()
        _counts.clear()
        _unknown.clear()
        _cursors["inspect"] = len(_strict_log)  # a test's look starts here; the judge's does not
        _dead.clear()
        _off_logged.clear()
        _unfit.clear()
        _unsupported.clear()
        _own.clear()
        _active.clear()
        _accepted.clear()
