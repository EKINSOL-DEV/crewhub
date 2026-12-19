"""CL-877: a plugin's write transaction holds a statement that writes AND returns rows (`UPDATE ...
RETURNING`, through `query` or `query_one`) to the same own-tables rule as `execute`. In memory."""

import sqlite3
from typing import Any

import pytest

from crewhub_loops.plugins.context import OwnTables
from crewhub_loops.plugins.errors import PluginError


class _Tx:
    """The three calls `OwnTables` makes, on a plain in-memory connection."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> sqlite3.Cursor:
        return self.conn.execute(sql, params)

    def query(self, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: tuple[object, ...] = ()) -> sqlite3.Row | None:
        return self.conn.execute(sql, params).fetchone()  # type: ignore[no-any-return]


def test_a_returning_write_of_a_foreign_table_through_a_read_method_is_refused() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE p_other_notes (id INTEGER, text TEXT, updated_at TEXT)")
    conn.execute("CREATE TABLE p_mine_notes (id INTEGER, text TEXT, updated_at TEXT)")
    conn.execute("INSERT INTO p_other_notes VALUES (1, 'theirs', 'x')")
    conn.execute("INSERT INTO p_mine_notes VALUES (1, 'mine', 'x')")
    tx: Any = OwnTables(_Tx(conn), "mine")  # type: ignore[arg-type]
    for call, sql in (
        (tx.query_one, "UPDATE p_other_notes SET text = 'x' RETURNING id"),
        (tx.query, "DELETE FROM p_other_notes RETURNING id"),
        (tx.query, "WITH gone AS (SELECT 1) DELETE FROM p_other_notes RETURNING id"),
        (tx.query_one, "UPDATE tickets SET title = 'x' RETURNING id"),  # a core table
    ):
        with pytest.raises(PluginError, match="holds a table named p_mine_"):
            call(sql)
    assert [tuple(r) for r in conn.execute("SELECT id, text FROM p_other_notes")] == [(1, "theirs")]
    # the own tables keep working, and a word of a text or a column name is no write
    row = tx.query_one("UPDATE p_mine_notes SET text = 'new' WHERE id = 1 RETURNING text")
    assert row["text"] == "new"
    assert tx.query_one("SELECT updated_at FROM p_other_notes WHERE text <> 'update tickets '")
    upsert = (
        "INSERT INTO p_mine_notes (id, text) VALUES (2, 'a') ON CONFLICT DO UPDATE SET text = 'b'"
        " RETURNING id"
    )
    assert tx.query_one(upsert)["id"] == 2
