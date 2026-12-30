"""CL-853 B2b: the guards behind `scripts/write-generic-executors.txt`: the functions that run text that
is data (a plugin's SQL through `execute`, `query` and `query_one` of its writer and its reader, plugin
migration files, the program's migration files). Each test shows the guard refusing a write to a governed
table through exactly that method, in memory."""

import re
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import crewhub_loops
from crewhub_loops.auth.write_catalogue import GOVERNED
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import MIGRATIONS_DIR
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.tx import Tx
from crewhub_loops.plugins import migrations as plugin_migrations
from crewhub_loops.plugins.context import OwnTables, PluginReader
from crewhub_loops.plugins.errors import PluginError

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import write_scan as ws  # noqa: E402

GOVERNED_WRITES = (
    "UPDATE tickets SET title = 'x'",
    "INSERT INTO tickets (id, title) VALUES (2, 'b')",
    "DELETE FROM tickets",
    "REPLACE INTO tickets (id, title) VALUES (3, 'c')",
    "UPDATE ticket_labels SET label_id = 'x'",
)


def test_the_journals_runner_refuses_a_governed_write() -> None:
    """`write_journal._run` is no longer a generic executor (the scanner reads its callers), but its
    guard stays: `_temp_only` refuses a governed write before it runs."""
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


def _plugin_world() -> Database:
    db = Database(":memory:")
    with db.exclusive("test: the tables of this world") as raw:
        raw.executescript(
            "CREATE TABLE tickets (id INTEGER, title TEXT);"
            "CREATE TABLE ticket_labels (ticket_id TEXT, label_id TEXT);"
            "INSERT INTO tickets VALUES (1, 'core');"
        )
    return db


RETURNING_WRITES = (
    "UPDATE tickets SET title = 'x' RETURNING id",
    "INSERT INTO tickets (id, title) VALUES (2, 'b') RETURNING id",
    "DELETE FROM tickets RETURNING id",
    "REPLACE INTO tickets (id, title) VALUES (3, 'c') RETURNING id",
    "UPDATE ticket_labels SET label_id = 'x' RETURNING ticket_id",
)


@pytest.mark.parametrize("method", ["query", "query_one"])
def test_a_plugin_writer_read_method_refuses_a_governed_write(method: str) -> None:
    db = _plugin_world()
    with db.exclusive("test: a plugin's write transaction begins by hand") as conn:
        conn.execute("BEGIN")
        own = OwnTables(Tx(conn), "mine", db)
    for sql in RETURNING_WRITES:
        with pytest.raises(PluginError):
            getattr(own, method)(sql)
    assert [tuple(r) for r in db.query("SELECT * FROM tickets")] == [(1, "core")]


@pytest.mark.parametrize("method", ["query", "query_one"])
def test_a_plugin_reader_refuses_a_governed_write(method: str) -> None:
    db = _plugin_world()
    reader = PluginReader(db, "mine")
    for sql in RETURNING_WRITES:
        with pytest.raises(PluginError):
            getattr(reader, method)(sql)
    assert [tuple(r) for r in db.query("SELECT * FROM tickets")] == [(1, "core")]


def test_a_plugin_migration_refuses_a_governed_table(monkeypatch: pytest.MonkeyPatch) -> None:
    db = _plugin_world()
    with db.write() as conn:
        conn.execute("INSERT INTO ticket_labels VALUES ('1', 'core')")
        conn.execute(
            "CREATE TABLE plugin_schema (plugin_id TEXT PRIMARY KEY, version INTEGER, checksum TEXT)"
        )
    create = "CREATE TABLE p_mine_a (x INTEGER);"
    for sql in (
        *GOVERNED_WRITES,
        "CREATE TRIGGER p_mine_t AFTER INSERT ON p_mine_a BEGIN UPDATE tickets SET title = 'x'; END",
    ):
        with pytest.raises(PluginError):
            plugin_migrations.check_statement("mine", sql)
        # Fake just the file. The real runner must roll back the allowed first statement and
        # refuse the second before execution, even if a later rollback could hide the write.
        script = f"{create}\n{sql};"
        migration = SimpleNamespace(
            name="001_mine.sql", read_text=lambda text=script: text, read_bytes=script.encode
        )
        monkeypatch.setattr(plugin_migrations, "discover", lambda _, file=migration: [(1, file)])
        with db.exclusive("test: observe migration execution and compare schema and data") as conn:
            before = list(conn.iterdump())
            seen: list[str] = []
            conn.set_trace_callback(seen.append)
            try:
                with pytest.raises(PluginError):
                    plugin_migrations.apply(db, "mine", Path("mine"))
            finally:
                conn.set_trace_callback(None)
            assert create in seen and not any(sql in statement for statement in seen)
            assert not conn.in_transaction and list(conn.iterdump()) == before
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
    pinned = {
        "001_init.sql",
        "008_activity_seen.sql",
        "011_done_clears_waiting.sql",
        "024_agents_schema.sql",
        "028_admin_scope.sql",
        "037_coordinator_operator.sql",
        "040_tutorial.sql",
        "046_waiting_asker.sql",
        "050_ticket_park.sql",
        "109_park_in_planned.sql",
    }
    found = {
        p.name
        for p in MIGRATIONS_DIR.glob("*.sql")
        if {table for _schema, table in ws.write_targets(p.read_text("utf-8"))} & set(GOVERNED)
    }  # the scanner's own reading of a write (`UPDATE OR IGNORE`, `main.`, quotes, brackets), no second regex
    assert found == pinned
