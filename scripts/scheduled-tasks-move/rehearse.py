"""Rehearse the move of the stored scheduled tasks into the plugin's tables, on a COPY.

    python3 rehearse.py --database crewhub.db --work /a/folder/with/room

The given database is opened read-only. A copy is made in a new private folder under `--work` and
removed again. On the copy, in one transaction:

1. `000_switch.sql`: the project switch gets one home, `project_feature_state`. It goes on only when
   the old table and that home say the same for every project;
2. `001_store.sql`: the tasks, their runs and what the runs made;
3. `history/001_history.sql`: the revisions, in a store of their own that can never be changed, in
   the one form `plugins/history_lock.py` accepts. Its locks are installed after the rows.

Every row is compared in both directions. No option changes the given database. Only counts and
names of tables are printed, never a row. Exit 0: the move would work on this data; 1: it would not.
"""

import argparse
import hashlib
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

HERE = Path(__file__).parent
TABLES = (  # the old table, and where its rows go
    ("scheduled_tasks", "p_scheduled_tasks_tasks"),
    ("scheduled_task_runs", "p_scheduled_tasks_runs"),
    ("scheduled_run_outputs", "p_scheduled_tasks_outputs"),
    ("scheduled_task_revisions", "p_scheduled_history_revisions"),
)
# The id is not `scheduled-tasks-...`: the table names of one id may not begin those of another.
HISTORY = "scheduled-history"
HISTORY_FILE = HERE / "history" / "001_history.sql"
NO_UPDATE = """CREATE TRIGGER p_scheduled_history_no_update
BEFORE UPDATE ON p_scheduled_history_revisions
BEGIN SELECT RAISE(ABORT, 'Task revisions are immutable'); END"""
NO_DELETE = """CREATE TRIGGER p_scheduled_history_no_delete
BEFORE DELETE ON p_scheduled_history_revisions
BEGIN SELECT RAISE(ABORT, 'Task revisions are immutable'); END"""
NO_REPLACE = """CREATE TRIGGER p_scheduled_history_no_replace
BEFORE INSERT ON p_scheduled_history_revisions
WHEN EXISTS (SELECT 1 FROM p_scheduled_history_revisions WHERE id = NEW.id)
BEGIN SELECT RAISE(ABORT, 'Task revisions are immutable'); END"""
OLD_SWITCH = (
    "SELECT project_id, enabled, version, updated_at, updated_by FROM scheduled_tasks_settings"
    " WHERE project_id IS NOT NULL"
)
ONE_HOME = (
    "SELECT project_id, enabled, revision, updated_at, updated_by FROM project_feature_state"
    " WHERE feature_id = 'scheduled-tasks'"
)
OTHER_SWITCHES = "SELECT * FROM legacy_feature_state WHERE feature_id <> 'scheduled-tasks'"


class MoveError(Exception):
    """The move does not fit this data."""


def _columns(conn: sqlite3.Connection, table: str) -> list[tuple[str, str]]:
    return [(r[1], r[2]) for r in conn.execute(f"PRAGMA table_info({table})")]  # noqa: S608


def _run(conn: sqlite3.Connection, script: Path) -> None:
    statement = ""
    for line in script.read_text(encoding="utf-8").splitlines(keepends=True):
        if line.startswith("--"):
            continue
        statement += line
        if sqlite3.complete_statement(statement):
            conn.execute(statement)
            statement = ""
    if statement.strip():
        raise MoveError(f"the last statement of {script.name} is not complete")


def _rows(conn: sqlite3.Connection, sql: str) -> list[tuple[object, ...]]:
    return sorted((tuple(r) for r in conn.execute(sql)), key=repr)


def _switch_to_one_home(conn: sqlite3.Connection) -> int:
    before, others = _rows(conn, ONE_HOME), _rows(conn, OTHER_SWITCHES)
    if _rows(conn, OLD_SWITCH) != before:
        raise MoveError("the switch of a project says something else in its two places")
    _run(conn, HERE / "000_switch.sql")
    if (
        _rows(conn, ONE_HOME) != before
        or _rows(conn, "SELECT * FROM legacy_feature_state") != others
    ):
        raise MoveError("a project switch changed")
    return len(before)


def _lock_history(conn: sqlite3.Connection) -> None:
    pin = hashlib.sha256(b"1:" + HISTORY_FILE.read_bytes()).hexdigest()
    conn.execute(
        "INSERT INTO plugin_schema (plugin_id, version, checksum) VALUES (?, 1, ?)", (HISTORY, pin)
    )
    conn.execute(NO_UPDATE)
    conn.execute(NO_DELETE)
    conn.execute(NO_REPLACE)


def move(conn: sqlite3.Connection) -> dict[str, int]:
    """Run the move in ONE transaction and check it; anything wrong leaves the database as it was.
    `conn` has `isolation_level=None`. Returns the rows per old table."""
    if conn.execute("SELECT 1 FROM sqlite_schema WHERE name GLOB 'p_scheduled_*'").fetchone():
        raise MoveError("the plugin's tables are already there")
    conn.execute("BEGIN IMMEDIATE")
    try:
        counts = {"scheduled_tasks_settings": _switch_to_one_home(conn)}
        _run(conn, HERE / "001_store.sql")
        _run(conn, HISTORY_FILE)
        conn.execute(
            "INSERT INTO p_scheduled_history_revisions SELECT * FROM scheduled_task_revisions"
        )
        _lock_history(conn)
        for old, new in TABLES:
            if _columns(conn, old) != _columns(conn, new):  # `SELECT *` copies by position
                raise MoveError(f"{old} and {new} do not have the same columns")
            for a, b in ((old, new), (new, old)):
                if conn.execute(f"SELECT * FROM {a} EXCEPT SELECT * FROM {b} LIMIT 1").fetchone():  # noqa: S608
                    raise MoveError(f"{a} has a row that {b} has not")
            if conn.execute(f"PRAGMA foreign_key_check({new})").fetchone():  # noqa: S608
                raise MoveError(f"{new} points to a row that is not there")
            counts[old] = conn.execute(f"SELECT count(*) FROM {old}").fetchone()[0]  # noqa: S608
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--database", type=Path, required=True, help="read only; a backup is best")
    parser.add_argument("--work", type=Path, required=True, help="a folder with room for a copy")
    given = parser.parse_args()
    try:
        with tempfile.TemporaryDirectory(prefix="scheduled-move-", dir=given.work) as folder:
            source = sqlite3.connect(f"{given.database.resolve().as_uri()}?mode=ro", uri=True)
            with (
                closing(source),
                closing(sqlite3.connect(Path(folder) / "copy.db", isolation_level=None)) as copy,
            ):
                source.backup(copy)
                copy.execute("PRAGMA foreign_keys = ON")
                started = time.monotonic()
                counts = move(copy)
                took = time.monotonic() - started
                whole = copy.execute("PRAGMA integrity_check").fetchone()[0]
    except (MoveError, sqlite3.Error, OSError) as exc:
        print(f"REHEARSAL FAILED: {exc}")
        return 1
    for table, rows in counts.items():
        print(f"{table}: {rows} rows, the same in both")
    print(f"the move took {took:.2f} s")
    if whole != "ok":
        print("REHEARSAL FAILED: the copy is not whole")
        return 1
    print("REHEARSAL GOOD: nothing of the given database was changed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
