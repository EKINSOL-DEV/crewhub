"""Forward-only SQL migrations `migrations/NNN_*.sql`: one transaction per batch, `user_version`."""

import contextlib
import logging
import os
import re
import sqlite3
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn

log = logging.getLogger(__name__)

Before = Callable[[int, int], None]


def _say(level: int, message: str, *args: object) -> None:
    """Log one line, and NEVER let the logging decide the outcome of a migration.

    A handler or a filter that raises is swallowed here: the batch was committed or rolled back
    for its own reasons, not because a line could not be written."""
    try:
        log.log(level, message, *args)
    except Exception:  # noqa: BLE001, S110 (the one place where an error is dropped on purpose)
        pass


# CL-292: a database NEWER than this program's own migrations is refused, because an older
# program on a newer schema would misread or damage what the newer one added. The one allowance is
# for a rollback: the variable below, exactly "1", and compose.omarchy.yaml is the only file that
# passes it into the container (a guard in scripts/check.sh keeps it out of every other).
ALLOW_NEWER_ENV = "CHL_ALLOW_NEWER_SCHEMA"


def newer_allowed(value: str | None = None) -> bool:
    """The allowance is set only by the string `1`; `true`, `yes`, `0`, empty: not set."""
    return (os.environ.get(ALLOW_NEWER_ENV) if value is None else value) == "1"


class SchemaNewer(RuntimeError):  # noqa: N818 (the name the design and the log use)
    """The database was made by a newer version of the program: nothing has been changed."""

    def __init__(self, have: int, known: int) -> None:
        from crewhub_loops import __version__

        self.have, self.known = have, known
        super().__init__(
            f"migrations: REFUSED: the database is at schema {have} but this program"
            f" (crewhub-loops {__version__}) only knows schema {known}: it was made by a newer"
            " version. Start the newer version, or put back a copy made before the update."
            " Nothing was changed."
        )


EXIT_SCHEMA_NEWER = 3


def exit_newer(exc: "SchemaNewer") -> NoReturn:
    """What every command-line tool does with a newer database: the one sentence, exit 3."""
    print(f"{Path(sys.argv[0]).name}: {exc}", file=sys.stderr)
    sys.exit(EXIT_SCHEMA_NEWER)


def check_opened(conn: sqlite3.Connection) -> None:
    """Refuse a newer database right after it is OPENED, before the first statement that can write
    (`Database` calls this before `PRAGMA journal_mode = WAL`, which can change the file). The
    allowance is not logged here; `migrate()` logs it."""
    have = int(conn.execute("PRAGMA user_version").fetchone()[0])
    known = len(discover())
    if have > known and not newer_allowed():
        raise SchemaNewer(have, known)


def rollback_start(have: int, known: int, *, allowed: bool | None = None) -> bool:
    """True when `guard_schema` lets a NEWER database start: the one allowance is set and the
    database is newer than this program (a rollback). CL-691: the start check of the owner-request
    operations asks the same condition, from here."""
    allow = newer_allowed() if allowed is None else allowed
    return allow and have > known


def guard_schema(have: int, known: int, *, allowed: bool | None = None) -> None:
    """Refuse a database newer than the program (`SchemaNewer`), unless the one allowance is set,
    which logs a loud WARNING on EVERY start while it is set, newer database or not."""
    allow = newer_allowed() if allowed is None else allowed
    newer = rollback_start(have, known, allowed=True)  # have > known: the same condition
    if allow:
        _say(
            logging.WARNING,
            "migrations: *** %s=1 *** this program knows schema %d, the database is at %d: %s."
            " ONLY for a rollback. Rows and columns a newer version added are ignored, may be"
            " misread, and this program cannot migrate them. Put the pre-update copy back as soon"
            " as you can. ***",
            ALLOW_NEWER_ENV, known, have,
            "starting anyway" if newer else "the database is not newer: nothing is being allowed",
        )  # fmt: skip
    elif newer:
        raise SchemaNewer(have, known)


MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_NAME_RE = re.compile(r"^(\d{3})_[a-z0-9_]+\.sql$")


def discover(directory: Path = MIGRATIONS_DIR) -> list[tuple[int, Path]]:
    found: list[tuple[int, Path]] = []
    for path in sorted(directory.glob("*.sql")):
        match = _NAME_RE.match(path.name)
        if match is None:
            raise ValueError(f"bad migration file name: {path.name}")
        found.append((int(match.group(1)), path))
    versions = [v for v, _ in found]
    if versions != list(range(1, len(versions) + 1)):
        raise ValueError(f"migration numbers must be 1..n without gaps: {versions}")
    return found


def current_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def statements(script: str) -> list[str]:
    """Split a SQL script into statements (no triggers: `complete_statement` at each `;`)."""
    result: list[str] = []
    start = 0
    for end, char in enumerate(script):
        if char == ";" and sqlite3.complete_statement(script[start : end + 1]):
            result.append(script[start : end + 1].strip())
            start = end + 1
    rest = "\n".join(ln for ln in script[start:].splitlines() if not ln.strip().startswith("--"))
    if rest.strip():
        raise ValueError(f"incomplete SQL statement: {rest.strip()[:60]!r}")
    return result


class ForeignKeyViolation(RuntimeError):  # noqa: N818 (named for what it says)
    """A migration batch left a dangling foreign key: the whole batch is rolled back."""


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _pk_columns(conn: sqlite3.Connection, table: str, cache: dict[str, list[str]]) -> list[str]:
    """The declared PRIMARY KEY columns of a table, in key order (empty: none declared)."""
    if table not in cache:
        rows = conn.execute(f"PRAGMA table_info({_quote(table)})").fetchall()
        cache[table] = [r[1] for r in sorted(rows, key=lambda r: r[5]) if r[5] > 0]
    return cache[table]


def _fk_mapping(
    conn: sqlite3.Connection, table: str, fkid: object, cache: dict[str, list[str]]
) -> tuple[tuple[str, str], ...]:
    """WHICH foreign key a violation is about, by what it says and not by its number: the (child
    column, parent column) pairs of constraint `fkid` of `table`. SQLite numbers the constraints
    of a table in declaration order from the last one, so a later migration that adds a foreign
    key (`ALTER TABLE ... ADD COLUMN x REFERENCES ...`) moves every older constraint to another
    number (CL-392, the outside review): the number must never be part of a violation's identity."""
    rows = [
        r
        for r in conn.execute(f"PRAGMA foreign_key_list({_quote(table)})").fetchall()
        if r[0] == fkid
    ]
    rows.sort(key=lambda r: r[1])
    if not rows:
        return (("?", str(fkid)),)
    parent_key = _pk_columns(conn, str(rows[0][2]), cache)  # `to` is NULL: the parent's PRIMARY KEY
    return tuple(
        (
            str(r[3]),
            str(r[4]) if r[4] is not None else (parent_key[i] if i < len(parent_key) else "?"),
        )
        for i, r in enumerate(rows)
    )


def _row_key(
    conn: sqlite3.Connection, table: str, rowid: object, cache: dict[str, list[str]]
) -> tuple[object, ...]:
    """WHO a dangling row is, apart from where it sits: the values of the child row's PRIMARY KEY
    (the rowid when the table has none). A rowid is only a place in the table: a rebuild gives the
    same row another one, and a different orphan can take the one that was freed (CL-392, the
    outside review). Held in memory for the comparison, never logged.
    """
    columns = _pk_columns(conn, table, cache)
    if not columns:
        return ("rowid", rowid)
    cols = ", ".join(_quote(c) for c in columns)
    found = conn.execute(
        f"SELECT {cols} FROM {_quote(table)} WHERE rowid = ?",  # noqa: S608 (catalogue names, quoted)
        (rowid,),
    ).fetchone()
    return ("key", *tuple(found)) if found is not None else ("rowid", rowid)


def _keyless_violations(
    conn: sqlite3.Connection,
    table: str,
    parent: str,
    mapping: tuple[tuple[str, str], ...],
    cache: dict[str, list[str]],
) -> list[tuple[object, ...]]:
    """The keys of the rows of a WITHOUT ROWID table that violate one foreign key: the check
    reports no rowid for them, so every violation of that constraint would collapse into one.
    Asked directly: the child rows whose columns are all set and have no parent row."""
    columns = _pk_columns(conn, table, cache)
    if not columns or "?" in {c for pair in mapping for c in pair}:
        return [("rowid", None)]
    cols = ", ".join("c." + _quote(c) for c in columns)
    set_ = " AND ".join(f"c.{_quote(a)} IS NOT NULL" for a, _ in mapping)
    match = " AND ".join(f"p.{_quote(b)} = c.{_quote(a)}" for a, b in mapping)
    rows = conn.execute(
        f"SELECT {cols} FROM {_quote(table)} AS c WHERE {set_}"  # noqa: S608 (catalogue names, quoted)
        f" AND NOT EXISTS (SELECT 1 FROM {_quote(parent)} AS p WHERE {match})"
    ).fetchall()
    return [("key", *tuple(r)) for r in rows] or [("rowid", None)]


def foreign_key_violations_by_identity(
    conn: sqlite3.Connection,
) -> dict[tuple[object, ...], object]:
    """`PRAGMA foreign_key_check` as {(table, who the child row is, parent table, which constraint
    by its column mapping): rowid}. The identity is the child row's key values (not its rowid) and
    the constraint's columns (not its number).
    """
    cache: dict[str, list[str]] = {}
    found: dict[tuple[object, ...], object] = {}
    keyless: dict[tuple[str, str, tuple[tuple[str, str], ...]], None] = {}
    for row in conn.execute("PRAGMA foreign_key_check").fetchall():
        table, rowid, parent, fkid = tuple(row)
        mapping = _fk_mapping(conn, str(table), fkid, cache)
        if (
            rowid is None
        ):  # a WITHOUT ROWID table: its keys are asked for below, once per constraint
            keyless[(str(table), str(parent), mapping)] = None
            continue
        found[(table, _row_key(conn, str(table), rowid, cache), parent, mapping)] = rowid
    for table, parent, mapping in keyless:
        for key in _keyless_violations(conn, table, parent, mapping, cache):
            found[(table, key, parent, mapping)] = None
    return found


def foreign_key_violations(conn: sqlite3.Connection) -> set[tuple[object, ...]]:
    """The identities of the dangling foreign keys (`foreign_key_violations_by_identity`)."""
    return set(foreign_key_violations_by_identity(conn))


def check_foreign_keys(conn: sqlite3.Connection, baseline: set[tuple[object, ...]]) -> None:
    """`PRAGMA foreign_key_check` INSIDE the batch's transaction, right before COMMIT: a violation
    the batch ADDED (its identity is not in `baseline`, taken inside the same transaction before the
    first pending migration) rolls back every pending migration. A dangling row that was already
    there, the same row even when a rebuild moved it to another rowid, is not this batch's doing and
    never blocks it (an old desktop database may hold one; it is logged once as a warning by the
    caller); a DIFFERENT dangling row, even at the rowid of the old one, is new. The batch runs with
    SQLite's foreign key enforcement OFF (`migrate`), so this check is the whole enforcement: it
    catches a rebuild that left a child dangling. The message names the table, the rowid and the
    parent table (identifiers, never a row value); at most five.
    """
    current = foreign_key_violations_by_identity(conn)
    added = sorted(
        ((ident, rowid) for ident, rowid in current.items() if ident not in baseline), key=str
    )
    if added:
        shown = "; ".join(
            f"{ident[0]} {'row ' + str(rowid) if rowid is not None else 'a row'} -> {ident[2]}"
            for ident, rowid in added[:5]
        )
        raise ForeignKeyViolation(
            f"migrations: REFUSED: the batch left {len(added)} new dangling foreign key(s):"
            f" {shown}. Nothing was changed."
        )


def _apply(conn: sqlite3.Connection, number: int, path: Path) -> None:
    for statement in statements(path.read_text()):
        conn.execute(statement)
    conn.execute(f"PRAGMA user_version = {number}")


def migrate(
    conn: sqlite3.Connection, directory: Path = MIGRATIONS_DIR, before: Before | None = None
) -> int:
    """Apply every pending migration; return the resulting `user_version`. Idempotent.

    `conn` must be in autocommit mode (`isolation_level=None`). The whole pending batch is ONE
    `BEGIN IMMEDIATE` transaction: the write lock is taken first (the wait is bounded by the
    connection's `busy_timeout`; a longer-held lock fails the batch with nothing applied), so no
    other writer interleaves with a rebuild, and either every pending migration applies or none
    does. `before(from, to)` runs inside that lock, before the first statement of the batch (CL-926:
    the copy of the database); what it raises rolls back. The drain predicate (CL-75) runs inside it
    too, but since CL-233 it always says drained (docs/deploy.md, "Drain check"). The version is
    re-read inside the lock, so a concurrent process
    that got there first finds nothing left and neither checks nor refuses. A batch with nothing
    pending does nothing, and says so: one INFO line `migrations: nothing pending at version N`
    (CL-153), so a deploy without migrations still has a runner line for its checklist.

    Logging (CL-145), at INFO, so a deploy log shows the batch boundaries: one line when the
    batch starts (from, to, count, BEGIN IMMEDIATE), one per applied migration (version, file
    name, duration in ms), one at COMMIT, or one at ROLLBACK with the failing version (or the
    stage: `start`, `drain`, `commit`) and the error CLASS. Never SQL text, a statement, a row
    or an exception message (those can carry data). A log call can never change the outcome (it
    swallows its own errors), COMMIT is logged only after the commit returned, and ROLLBACK only
    when a rollback was really executed.

    Why the predicate runs for every migration: it was written when a controller from before a
    deploy could not be fenced and no marker could tell which migration changes the action model
    (CL-75). That road is gone (CL-233); the call stays so a real predicate can come back here.
    """
    found = discover(directory)
    guard_schema(current_version(conn), len(found))  # before BEGIN IMMEDIATE: nothing is written
    pending = [(n, p) for n, p in found if n > current_version(conn)]
    if not pending:
        version = current_version(conn)
        _say(logging.INFO, "migrations: nothing pending at version %d", version)
        return version
    # CL-392: SQLite's own procedure for rebuilding a table
    # (https://www.sqlite.org/lang_altertable.html, "Making Other Kinds Of Table Schema Changes"):
    # foreign keys OFF
    # (a no-op inside a transaction, so BEFORE BEGIN), the batch, `foreign_key_check` before COMMIT,
    # foreign keys back ON. With them ON a DROP TABLE runs an implicit DELETE
    # (the ON DELETE actions of the children fire) and a legacy orphan that the rebuild copies back
    # counts as a NEW violation and fails COMMIT. The check below is the
    # enforcement instead, by the row's identity (`check_foreign_keys`). The setting is put back
    # whatever happens.
    was_on = bool(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    if was_on:
        conn.execute("PRAGMA foreign_keys = OFF")
    try:
        return _migrate_batch(conn, pending, before)
    finally:
        if was_on:
            # a rollback that itself raised left the transaction open (PRAGMA is a no-op inside)
            if conn.in_transaction:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK")
            conn.execute("PRAGMA foreign_keys = ON")


def _migrate_batch(
    conn: sqlite3.Connection, pending: list[tuple[int, Path]], before: Before | None = None
) -> int:
    from crewhub_loops.db.drain import require_drained

    conn.execute("BEGIN IMMEDIATE")
    started = time.perf_counter()
    stage = "start"  # where a failure happened: "start", "drain", a version number, or "commit"
    committed = False
    todo: list[tuple[int, Path]] = []
    start_version = 0

    def elapsed_ms() -> int:
        return round((time.perf_counter() - started) * 1000)

    try:
        start_version = current_version(conn)
        todo = [(n, p) for n, p in pending if start_version < n]  # re-read under the lock
        if todo:
            _say(
                logging.INFO,
                "migrations: batch start from=%d to=%d count=%d (BEGIN IMMEDIATE)",
                start_version, todo[-1][0], len(todo),
            )  # fmt: skip
            stage = "copy"
            if before is not None:
                before(start_version, todo[-1][0])
            stage = "drain"
            require_drained(conn)
            stage = "foreign_key_baseline"
            baseline = foreign_key_violations(conn)
            if baseline:  # not this batch's doing: said once, counts and tables only, no values
                _say(
                    logging.WARNING,
                    "migrations: the database already holds %d dangling foreign key(s) in %s: they"
                    " are left as they are and do not block this batch; only a dangling key the"
                    " batch ADDS refuses it",
                    len(baseline),
                    ", ".join(sorted({str(r[0]) for r in baseline})),
                )
            for number, path in todo:
                stage = str(number)
                began = time.perf_counter()
                _apply(conn, number, path)
                _say(
                    logging.INFO,
                    "migrations: applied version=%d file=%s duration_ms=%d",
                    number, path.name, round((time.perf_counter() - began) * 1000),
                )  # fmt: skip
            stage = "foreign_key_check"
            check_foreign_keys(conn, baseline)  # inside the transaction, right before COMMIT
            stage = "commit"
        conn.execute("COMMIT")
        committed = True
    except BaseException as exc:
        rolled_back = False
        if conn.in_transaction:
            conn.execute("ROLLBACK")
            rolled_back = True
        # the class only: a message can hold SQL text or a row value
        if rolled_back:
            _say(
                logging.ERROR,
                "migrations: batch ROLLBACK failed_at=%s error=%s duration_ms=%d",
                stage,
                type(exc).__name__,
                elapsed_ms(),
            )
        else:  # the database ended the transaction itself: claim no rollback this code did not run
            _say(
                logging.ERROR,
                "migrations: batch failed, no transaction left open failed_at=%s error=%s "
                "duration_ms=%d",
                stage,
                type(exc).__name__,
                elapsed_ms(),
            )
        raise
    if (
        committed and not todo
    ):  # another process applied everything between the first look and the lock
        _say(logging.INFO, "migrations: nothing pending at version %d", start_version)
    if committed and todo:  # only after commit() has returned
        _say(
            logging.INFO,
            "migrations: batch COMMIT from=%d to=%d count=%d duration_ms=%d",
            start_version,
            todo[-1][0],
            len(todo),
            elapsed_ms(),
        )
    return current_version(conn)


# -- the account that migration 024 seeds (CL-444) ---------------------------------------------
# Migration 024 inserts `claude_accounts` id 2 `Account 2 (flowz)` with the folder below into
# EVERY fresh database (CL-491: a placeholder folder since 15 November 2026; before, a folder of one
# machine, which a database that ran 024 then still holds: this rule never looks at an existing
# database). A step AFTER the migrations takes the seeded row away again from a FRESH
# database only: the server decides that by the schema version it read BEFORE `migrate()` (0 = the
# database did not exist: `api/main.py`). It is NOT decided by looking at the disk: the prod API
# runs in a container that cannot see the folder, and a row that exists there must stay.
SEEDED_ACCOUNT = (2, "Account 2 (flowz)", "/var/lib/crewhub-loops/claude-account-2")


def _account_is_referenced(conn: sqlite3.Connection, account_id: int) -> bool:
    """Does anything point at the account? Every foreign key to `claude_accounts` (read from the
    schema, so a table added later is covered), and the two places that name an account without
    one: an override of scope `account` (`scope_ref` is its id as text) and what the probe saw."""
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    for table in tables:
        for fk in conn.execute(f'PRAGMA foreign_key_list("{table}")').fetchall():  # noqa: S608
            if fk[2] != "claude_accounts":
                continue
            query = f'SELECT 1 FROM "{table}" WHERE "{fk[3]}" = ? LIMIT 1'  # noqa: S608
            if conn.execute(query, (account_id,)).fetchone():
                return True
    if (
        "policy_overrides" in tables
        and conn.execute(
            "SELECT 1 FROM policy_overrides WHERE scope = 'account' AND scope_ref = ? LIMIT 1",
            (str(account_id),),
        ).fetchone()
    ):
        return True
    return bool(
        "agent_observed" in tables
        and conn.execute(
            "SELECT 1 FROM agent_observed WHERE account = ? LIMIT 1", (account_id,)
        ).fetchone()
    )


def settle_seeded_account(conn: sqlite3.Connection) -> bool:
    """Remove the account row that migration 024 seeds, but ONLY when it is still exactly the seeded
    id, label and folder (nobody renamed or re-pointed it) and nothing refers to it (lanes,
    overrides, checks, observations). The CALLER decides that the database is fresh (it read the
    schema version 0 before the migrations); this function never looks at the disk. The reading and
    the DELETE are ONE `BEGIN IMMEDIATE` transaction: nothing can start to refer to the row between
    them. True when the row was removed. A database without the table or the row is left alone."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        try:
            row = conn.execute(
                "SELECT id, label, config_dir FROM claude_accounts WHERE id = ?",
                (SEEDED_ACCOUNT[0],),
            ).fetchone()
        except sqlite3.OperationalError:
            row = None
        removed = False
        if (
            row is not None
            and tuple(row) == SEEDED_ACCOUNT
            and not _account_is_referenced(conn, SEEDED_ACCOUNT[0])
        ):
            conn.execute(
                "DELETE FROM claude_accounts WHERE id = ? AND label = ? AND config_dir = ?",
                SEEDED_ACCOUNT,
            )
            removed = True
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
    return removed


def migrate_fresh_aware(
    conn: sqlite3.Connection, directory: Path = MIGRATIONS_DIR, before: Before | None = None
) -> int:
    """`migrate()` for the two places that OPEN the application's database: the server
    (`api/main.py` `build_state`) and the admin tools (`auth/cli_common.py` `open_db`). Whichever
    creates a database, it is fresh only once, so the rule lives here and cannot drift. The schema
    version is read BEFORE the migrations; only a database that was at 0 loses the account row
    migration 024 seeds from one machine (`settle_seeded_account`). Scratch and existing databases
    use plain `migrate()`. Accepted: a crash between the migrations (committed) and the cleanup
    leaves the seeded row in that database for good (it is no longer fresh at its next open)."""
    fresh = current_version(conn) == 0
    version = migrate(conn, directory, before)
    if fresh:
        settle_seeded_account(conn)
    return version
