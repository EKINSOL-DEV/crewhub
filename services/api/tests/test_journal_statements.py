"""CL-853: the journal's TEMP rows never count as user changes, even on failure."""

import asyncio
import sqlite3
from contextlib import closing

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.tx import write_tx


def test_cancelled_inner_scope_closes_only_its_checked_temp_row(
    project_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked: list[str] = []
    check = wj._temp_only

    def record(sql: str, generated: frozenset[str] = frozenset()) -> None:
        check(sql, generated)
        checked.append(sql)

    with write_tx(project_db) as tx:
        before = wj.net_changes(tx.conn)
        own = wj.own_changes(tx.conn)
        monkeypatch.setattr(wj, "_temp_only", record)
        with wj.authorize(tx, ("ticket.set_fields",), ()):
            with pytest.raises(asyncio.CancelledError):
                with wj.authorize(tx, ("ticket.set_wait",), ()):
                    raise asyncio.CancelledError
            assert [r[0] for r in tx.query("SELECT scope_id FROM temp.write_scope_open")] == [1]
            tx.execute("UPDATE projects SET name = 'Renamed' WHERE slug = 'alpha'")
        assert not tx.query("SELECT 1 FROM temp.write_scope_open")
        assert checked == [
            "INSERT INTO temp.write_scope_open VALUES (?)",
            "INSERT INTO temp.write_scope_open VALUES (?)",
            "DELETE FROM temp.write_scope_open WHERE scope_id = ?",
            "DELETE FROM temp.write_scope_open WHERE scope_id = ?",
        ]
        assert wj.own_changes(tx.conn) == own + 4
        assert wj.net_changes(tx.conn) == before + 1


def test_a_partial_temp_statement_counts_the_changes_sqlite_keeps() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        # FAIL keeps the first row when the second repeats it.
        conn.execute("CREATE TEMP TABLE write_scope_open (id INTEGER PRIMARY KEY ON CONFLICT FAIL)")
        with pytest.raises(sqlite3.IntegrityError):
            wj._run(conn, "INSERT INTO temp.write_scope_open VALUES (?), (?)", (1, 1))
        assert conn.total_changes == wj.own_changes(conn) == 1
        assert wj.net_changes(conn) == 0
