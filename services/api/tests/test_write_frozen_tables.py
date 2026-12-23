"""The legacy tables may retain old records. Any new path to write them needs review."""

import re
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from crewhub_loops.auth import write_catalogue as cat
from crewhub_loops.db.migrate import MIGRATIONS_DIR, statements

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import check_write_inventory as inventory  # noqa: E402
import write_roads as roads  # noqa: E402
import write_scan as ws  # noqa: E402

NAMES = ("agent_actions", "remote_sessions", "import_ledger")


@pytest.fixture(scope="module")
def history() -> list[tuple[str, str]]:
    # Only the five real migration sources that define these tables.
    return [
        (path.name, path.read_text(encoding="utf-8"))
        for path in sorted(MIGRATIONS_DIR.glob("*.sql"))
        if path.name[:3] in {"001", "024", "028", "029", "082"}
    ]


def definitions(history: list[tuple[str, str]]) -> str:
    return "\n".join(
        sql
        for _, script in history
        for sql in statements(script)
        if re.match(
            r"(?:CREATE|ALTER) TABLE (?:agent_actions|remote_sessions|import_ledger)\b",
            ws.strip_comments(sql).strip(),
        )
    )


@pytest.fixture(scope="module")
def schema(history: list[tuple[str, str]]) -> str:
    return definitions(history)


@pytest.fixture
def fresh(schema: str) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript(schema)
        yield conn


def problems(conn: sqlite3.Connection, sql: str = "SELECT 1") -> list[str]:
    scanner, _ = roads.fixture_scan({"domain/store": f"def edit(tx): tx.execute({sql!r})"})
    return inventory.check_frozen_tables(conn, scanner)


def test_fresh_install_allows_reads_but_has_no_writers(fresh: sqlite3.Connection) -> None:
    assert set(inventory.FROZEN_KEYS) == set(NAMES)
    assert not cat.PENDING.intersection(NAMES)
    assert problems(fresh, "SELECT 1 FROM agent_actions WHERE lane_id = ?") == []


@pytest.mark.parametrize("finished", [True, False])
def test_historical_action_survives_and_an_unfinished_attempt_still_blocks_the_upgrade(
    history: list[tuple[str, str]], finished: bool
) -> None:
    # This is an upgrade, separate from the inventory's empty fresh-install check.
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript(definitions([(p, s) for p, s in history if p[:3] < "029"]))
        conn.execute(
            "INSERT INTO agent_actions (id, kind, lane_id, params, params_hash, expected_revision,"
            " state, requested_by, attempt, created_at, finished_at)"
            " VALUES ('a', 'start', 'lane', '{}', ?, 1, ?, 'person', 1, 't', ?)",
            ("a" * 64, "finished" if finished else "running", "end" if finished else None),
        )
        upgrade = dict(history)["029_action_lease_boot.sql"]
        if finished:
            conn.executescript(upgrade)
            assert conn.execute(
                "SELECT lease_boot_expires, lease_boot_id FROM agent_actions"
            ).fetchall() == [(None, None)]
        else:
            with pytest.raises(sqlite3.IntegrityError, match="agent actions in flight"):
                conn.executescript(upgrade)
        # Audit binds the digest by action id. Inventory looks up the lane before deleting it.
        assert conn.execute(
            "SELECT params_hash, lane_id FROM agent_actions WHERE id = 'a'"
        ).fetchall() == [("a" * 64, "lane")]


@pytest.mark.parametrize("table", NAMES)
def test_no_application_writer_may_return(fresh: sqlite3.Connection, table: str) -> None:
    assert problems(fresh, f"DELETE FROM main /* note */ . [{table}]") == [
        f"{table}: application writer domain/store.py::edit"
    ]


def test_a_runtime_schema_change_is_detected_before_a_trigger_runs(
    fresh: sqlite3.Connection,
) -> None:
    for sql in (
        "DROP TABLE IF EXISTS main.remote_sessions",
        "ALTER TABLE [remote_sessions] RENAME TO temporary_copy",
        "CREATE TEMP TRIGGER new AFTER INSERT ON parent BEGIN DELETE FROM remote_sessions; END",
    ):
        assert "remote_sessions: application schema change in domain/store.py::edit" in problems(
            fresh, sql
        )


@pytest.mark.parametrize(
    ("catalogue", "sql"),
    [
        ("sqlite_master", "UPDATE sqlite_master SET sql = ? WHERE name = ?;"),
        ("sqlite_schema", "UPDATE sqlite_schema SET sql = ? WHERE name = ?;"),
    ],
)
def test_direct_catalogue_edits_would_invalidate_the_schema_proof(
    fresh: sqlite3.Connection, catalogue: str, sql: str
) -> None:
    # Source text for the scanner only. No schema catalogue gets edited.
    assert problems(fresh, sql) == [f"{catalogue}: application writer domain/store.py::edit"]
    assert f"{catalogue}: migration write in 999.sql" in inventory.check_frozen_migrations(
        [("999.sql", sql)]
    )


def test_a_chain_without_a_product_caller_and_a_self_trigger_are_seen(
    fresh: sqlite3.Connection,
) -> None:
    fresh.executescript("""
        CREATE TABLE first(id);
        CREATE TABLE second(id);
        CREATE TRIGGER a AFTER INSERT ON first BEGIN INSERT INTO second VALUES(1); END;
        CREATE TRIGGER b AFTER INSERT ON second BEGIN DELETE FROM [remote_sessions]; END;
        CREATE TRIGGER c AFTER INSERT ON import_ledger BEGIN DELETE FROM import_ledger; END;
    """)
    assert set(problems(fresh)) == {
        "remote_sessions: trigger write from first",
        "remote_sessions: trigger write from second",
        "import_ledger: trigger write from import_ledger",
    }


@pytest.mark.parametrize(
    "action", ["ON DELETE SET NULL", "ON UPDATE CASCADE", "ON UPDATE SET DEFAULT"]
)
def test_foreign_keys_cannot_write_the_child(fresh: sqlite3.Connection, action: str) -> None:
    fresh.executescript(
        "DROP TABLE import_ledger; CREATE TABLE import_ledger (source_key TEXT PRIMARY KEY,"
        f" ticket_id TEXT REFERENCES tickets(id) {action}, checksum TEXT, imported_at TEXT);"
    )
    assert set(problems(fresh)) == {
        "import_ledger: mutating foreign key from tickets",
        "import_ledger: trigger write from tickets",  # the chain follows a reference too
    }


@pytest.mark.parametrize(
    "sql",
    [
        "ALTER TABLE import_ledger ADD COLUMN copy TEXT AS (ticket_id);",
        "DROP TABLE import_ledger; CREATE TABLE import_ledger (source_key TEXT, ticket_id TEXT PRIMARY KEY, checksum TEXT, imported_at TEXT);",
        "DROP TABLE import_ledger; CREATE TABLE import_ledger (source_key TEXT PRIMARY KEY, ticket_id TEXT, checksum BLOB, imported_at TEXT);",
    ],
)
def test_hidden_columns_wrong_keys_and_types_are_rejected(
    fresh: sqlite3.Connection, sql: str
) -> None:
    fresh.executescript(sql)
    assert problems(fresh) == ["import_ledger: unexpected frozen columns or primary key"]


def test_a_missing_declaration_and_a_new_seed_each_fail(
    fresh: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delitem(cat.EXEMPT, "remote_sessions")
    fresh.execute("INSERT INTO import_ledger VALUES ('example', NULL, 'sample', 't')")
    assert problems(fresh) == [
        "remote_sessions: missing frozen table declaration",
        "import_ledger: unexpected rows on a fresh install",
    ]


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT OR IGNORE INTO import_ledger DEFAULT VALUES; DELETE FROM import_ledger;",
        "REPLACE INTO main . [import_ledger] DEFAULT VALUES;",
        "WITH nothing_to_do AS (SELECT 1) UPDATE OR FAIL import_ledger SET checksum='x';",
        "CREATE TRIGGER temp_write AFTER UPDATE ON source BEGIN DELETE FROM import_ledger; END; DROP TRIGGER temp_write;",
    ],
)
@pytest.mark.parametrize("path", ["999_new.sql", "plugins/demo/migrations/001_init.sql"])
def test_even_transient_migration_writes_are_refused(sql: str, path: str) -> None:
    assert f"import_ledger: migration write in {path}" in inventory.check_frozen_migrations(
        [(path, sql)]
    )


def test_only_the_original_definitions_and_additions_are_allowed(
    history: list[tuple[str, str]],
) -> None:
    assert inventory.check_frozen_migrations(history) == []


def test_a_rewritten_definition_must_fail_even_in_the_original_file(
    history: list[tuple[str, str]],
) -> None:
    path, sql = history[0]
    changed = (path, re.sub(r"source_key\s+TEXT", "source_key BLOB", sql))
    assert f"{path}: unexpected or missing frozen schema DDL" in (
        inventory.check_frozen_migrations([changed])
    )


@pytest.mark.parametrize(
    "sql",
    [
        'DROP TABLE main /* note */ . "agent_actions";',
        "\ufeffDROP TABLE remote_sessions;",
        "ALTER TABLE other RENAME TO remote_sessions;",
        "DROP INDEX uq_action_client;",
        "DROP TRIGGER trg_action_client_bound;",
        "CREATE TABLE import_ledger AS SELECT * FROM copy;",
    ],
)
def test_a_new_file_cannot_rebuild_even_an_empty_table(sql: str) -> None:
    assert "999_rebuild.sql: unexpected or missing frozen schema DDL" in (
        inventory.check_frozen_migrations([("999_rebuild.sql", sql)])
    )
