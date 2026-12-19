"""CL-649 step A: migration 106 is ADD-ONLY (two tables of names, nothing that exists changes), and three lists are the same for each
column: the code's list (contracts/common.py), the rows of the new table, and the words of the CHECK the column has today (until 107 and
108 rebuild the tables onto these rows). In memory: the schema at 105 is built ONCE per worker, in the setup of the module's first test (CL-875) (the real runner on the
real files, about 70 ms, the named exception of the migration tests, as in test_migration_073.py); every test reads it or the template."""

import functools
import re
import sqlite3
from typing import get_args

import pytest

from conftest import template
from crewhub_loops.contracts.common import HISTORY_FIELDS, DeliveryReason
from crewhub_loops.db.migrate import MIGRATIONS_DIR, _apply, discover

NEW_TABLES = {"ticket_history_fields", "delivery_reasons"}


def _at(version: int) -> sqlite3.Connection:
    """The database the real migration files make up to `version` (in memory; the files are only read)."""
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.execute("BEGIN")
    for number, path in discover(MIGRATIONS_DIR):
        if number <= version:
            _apply(conn, number, path)
    conn.execute("COMMIT")
    return conn


@functools.cache
def _before() -> sqlite3.Connection:
    return _at(105)


@functools.cache
def _at_106() -> sqlite3.Connection:
    """CL-649 step B: the database right after 106 (107 and 108 rebuild the two tables at the head, so 106 is judged at its own version)."""
    conn = sqlite3.connect(":memory:", isolation_level=None)
    _before().backup(conn)
    conn.execute("BEGIN")
    _apply(conn, 106, dict(discover(MIGRATIONS_DIR))[106])
    conn.execute("COMMIT")
    return conn


@pytest.fixture(scope="module", autouse=True)
def _databases() -> None:
    """CL-875: the databases above are built in the setup of this module's first test, in the worker that runs the module (no longer at import, on every worker), so no
    test carries the build in its own time (CL-425). Cached per worker process; a test only reads them or copies them with `backup`, never hands them to an app."""
    _before(), _at_106()


def _schema(conn: sqlite3.Connection) -> list[tuple[object, ...]]:
    return [
        tuple(r)
        for r in conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
        )
    ]


def _check_words(table: str, column: str) -> list[str]:
    sql = (  # the CHECK as the tables had it before 107/108 (unchanged since 050 and 087)
        _before()
        .execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,))
        .fetchone()[0]
    )
    found = re.search(rf"{column}\s+TEXT NOT NULL\s+CHECK \({column} IN \(([^)]*)\)\)", sql)
    assert found is not None, sql
    return re.findall(r"'([^']*)'", found.group(1))


def _rows(table: str) -> list[str]:
    return [str(r[0]) for r in template().execute(f"SELECT id FROM {table}")]  # noqa: S608 - a name of this test


def test_106_adds_two_tables_and_changes_nothing_that_exists() -> None:
    after = [row for row in _schema(_at_106()) if row[2] not in NEW_TABLES]
    assert after == _schema(_before()), (
        "every table, index and trigger of 105 is unchanged, text for text"
    )
    added = {row[1] for row in _schema(_at_106()) if row[2] in NEW_TABLES and row[0] == "table"}
    assert added == NEW_TABLES


def test_the_history_fields_are_the_same_in_the_code_the_table_and_the_check() -> None:
    rows, check = _rows("ticket_history_fields"), _check_words("ticket_history", "field")
    assert len(rows) == len(set(rows)) == len(check) == len(set(check)) == len(HISTORY_FIELDS) == 23
    assert set(rows) == set(check) == set(HISTORY_FIELDS)


def test_the_delivery_reasons_are_the_same_in_the_code_the_table_and_the_check() -> None:
    code = get_args(DeliveryReason)
    rows, check = _rows("delivery_reasons"), _check_words("deliveries", "reason")
    assert len(rows) == len(set(rows)) == len(check) == len(set(check)) == len(code) == 13
    assert set(rows) == set(check) == set(code)


def test_a_badly_spelled_name_is_refused_by_both_tables() -> None:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    template().backup(conn)
    for table in NEW_TABLES:
        for bad in ("Upper", "with space", "", "x" * 33, "semi;colon"):
            try:
                conn.execute(f"INSERT INTO {table} (id) VALUES (?)", (bad,))  # noqa: S608 - a name of this test
            except sqlite3.IntegrityError:
                continue
            raise AssertionError(f"{table} accepted {bad!r}")
