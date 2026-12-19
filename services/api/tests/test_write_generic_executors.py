"""CL-853 B2b: the guards behind `scripts/write-generic-executors.txt`: the four functions that run text that
is data (the journal's own statements, a plugin's SQL, plugin migration files, the program's migration
files). Each test shows the guard refusing a write to a governed table, in memory."""

import re
import sqlite3
from pathlib import Path

import pytest

import crewhub_loops
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import MIGRATIONS_DIR
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.tx import Tx
from crewhub_loops.plugins import migrations as plugin_migrations
from crewhub_loops.plugins.context import OwnTables
from crewhub_loops.plugins.errors import PluginError

GOVERNED_WRITES = (
    "UPDATE tickets SET title = 'x'",
    "INSERT INTO tickets (id, title) VALUES (2, 'b')",
    "DELETE FROM tickets",
    "REPLACE INTO tickets (id, title) VALUES (3, 'c')",
    "UPDATE ticket_labels SET label_id = 'x'",
)


def test_the_journals_runner_refuses_a_governed_write() -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE tickets (id INTEGER, title TEXT)")
    conn.execute("INSERT INTO tickets VALUES (1, 'a')")
    for sql in (*GOVERNED_WRITES, "DELETE FROM main.tickets"):
        with pytest.raises(ValueError, match="write journal"):
            wj._run(conn, sql)  # noqa: SLF001 - the guard under test
    assert [tuple(r) for r in conn.execute("SELECT * FROM tickets")] == [(1, "a")]


def test_a_plugin_write_refuses_a_governed_table() -> None:
    db = Database(":memory:")
    with db.exclusive("test: the tables of this world") as raw:
        raw.executescript(
            "CREATE TABLE tickets (id INTEGER, title TEXT);"
            "CREATE TABLE ticket_labels (ticket_id TEXT, label_id TEXT);"
            "INSERT INTO tickets VALUES (1, 'core');"
        )
    with db.exclusive("test: a plugin's write transaction begins by hand") as conn:
        conn.execute("BEGIN")
        own = OwnTables(Tx(conn), "mine", db)
    for sql in GOVERNED_WRITES:
        with pytest.raises(PluginError):
            own.execute(sql)
    assert [tuple(r) for r in db.query("SELECT * FROM tickets")] == [(1, "core")]


def test_a_plugin_migration_refuses_a_governed_table() -> None:
    for sql in (
        *GOVERNED_WRITES,
        "CREATE TRIGGER p_mine_t AFTER INSERT ON p_mine_a BEGIN UPDATE tickets SET title = 'x'; END",
    ):
        with pytest.raises(PluginError):
            plugin_migrations.check_statement("mine", sql)
    plugin_migrations.check_statement("mine", "UPDATE p_mine_a SET x = 1")  # its own table is fine


def test_the_program_migrations_are_the_shipped_files_and_governed_writes_are_pinned() -> None:
    """`db/migrate._apply` refuses nothing at run time (a migration may write a governed table). What
    keeps it safe: the migrator's folder is the program folder's own (`MIGRATIONS_DIR`, the default in
    each of the three modules that take one), and the migration files that write a governed table are
    these, by name: a new one shows here first."""
    package = Path(crewhub_loops.__file__).resolve().parent
    assert MIGRATIONS_DIR.resolve().parent.parent == package  # inside the program folder
    for module in ("db/migrate.py", "backup_gate.py", "serve.py"):
        text = (package / module).read_text(encoding="utf-8")
        signatures = re.findall(
            r"^def (?:discover|migrate\w*)\([^)]*\bdirectory\b[^)]*\)", text, re.M
        )
        assert signatures, module
        assert all("directory: Path = MIGRATIONS_DIR" in sig for sig in signatures), module
    writer = re.compile(
        r"(?:insert(?:\s+or\s+\w+)?\s+into|update|delete\s+from|replace\s+into)"
        r"\s+\"?(?:tickets|ticket_labels)\b",
        re.I,
    )
    pinned = {
        "011_done_clears_waiting.sql",
        "040_tutorial.sql",
        "046_waiting_asker.sql",
        "050_ticket_park.sql",
        "109_park_in_planned.sql",
    }
    found = {
        p.name for p in MIGRATIONS_DIR.glob("*.sql") if writer.search(p.read_text(encoding="utf-8"))
    }
    assert found == pinned
