"""The dormant Intake store keeps immutable private records and stable project numbers."""

import os
import sqlite3
from pathlib import Path

import pytest

from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.tickets import create_ticket
from crewhub_loops.domain.tx import verified_storage, write_tx
from crewhub_loops.plugins import bundled, intake_guard, loader, migrations
from crewhub_loops.plugins.context import OwnTables, PluginReader
from crewhub_loops.plugins.errors import PluginError

PROJECT = "pr_1"
ROOT = bundled.program_plugins_dir()


@pytest.fixture
def db(project_db):
    assert intake_guard.startup(project_db, ROOT) == "off"
    return project_db


def test_number_survives_removal_and_cannot_be_used_by_a_later_ticket(db):
    with write_tx(db) as tx:
        number = store.submit(tx, PROJECT, "r1", "ada", {"body": "confidential"})
        with pytest.raises(store.ConflictError):
            store.submit(tx, PROJECT, "r1", "ada", {})
        store.append(tx, PROJECT, "r1", 1, "decline", "ada", {})
        assert not tx.query("SELECT 1 FROM tickets")
    assert intake_guard.startup(db, ROOT / "missing") == "unavailable"
    with write_tx(db) as tx, pytest.raises(store.UnavailableError):
        store.submit(tx, PROJECT, "r2", "ada", {})
    ticket = create_ticket(db, None, actor_id="ada", project="alpha", title="Next")
    assert ticket["number"] == number + 1
    assert intake_guard.startup(db, ROOT) == "off"
    assert store.reserved_number(db, PROJECT, "r1") == number
    assert [r.kind for r in store.history(db, PROJECT, "r1")] == ["submit", "decline"]


def test_failed_submission_returns_the_number_even_if_the_caller_handles_the_error(db):
    before = db.query_one("SELECT next_number FROM projects")[0]
    with write_tx(db) as tx:
        with pytest.raises(ValueError):
            store.submit(tx, PROJECT, "r1", "ada", {"body": float("nan")})
        assert store.reserved_number(tx, PROJECT, "r1") is None
        assert store.submit(tx, PROJECT, "r1", "ada", {}) == before


def test_review_and_publication_streams_are_independent_and_revision_bound(db):
    with write_tx(db) as tx:
        store.submit(tx, PROJECT, "r1", "ada", {"title": "first"})
        store.append(tx, PROJECT, "@policy", 0, "publish_policy", "ada", {"rule": "none"})
        store.append(tx, PROJECT, "@prompt", 0, "publish_prompt", "ada", {"body": "first"})
        assert store.append(tx, PROJECT, "r1", 1, "assess", "leader", {"policy": 1}) == 2
        with pytest.raises(store.ConflictError):
            store.append(tx, PROJECT, "r1", 1, "correct", "ada", {})
        with pytest.raises(store.ConflictError):
            store.append(tx, PROJECT, "@prompt", 0, "publish_prompt", "ada", {})
        with pytest.raises(ValueError):
            store.append(tx, PROJECT, "@policy", 1, "publish_prompt", "ada", {})
        with pytest.raises(store.ConflictError):
            store.append(tx, PROJECT, "unknown", 0, "reply", "ada", {})
        assert store.history(tx, PROJECT, "r1", through=1)[0].payload == {"title": "first"}
        assert [e.kind for e in store.history(tx, PROJECT, "r1")] == ["submit", "assess"]
        assert not store.history(tx, "another", "r1")
        assert store.reserved_number(tx, "another", "r1") is None


def test_the_first_install_only_adds_and_leaves_every_existing_table_as_it_was(project_db):
    def world():
        made = {
            r["name"]: (r["type"], r["tbl_name"], r["sql"])
            for r in project_db.query("SELECT * FROM sqlite_schema")
        }
        rows = {
            name: [tuple(r) for r in project_db.query(f'SELECT * FROM "{name}"')]
            for name, (kind, _, sql) in made.items()
            if kind == "table" and "VIRTUAL" not in sql
        }
        return made, rows

    made, rows = world()
    assert intake_guard.startup(project_db, ROOT) == "off"
    made_after, rows_after = world()
    assert made.items() <= made_after.items()
    new = made_after.keys() - made.keys()
    assert new and all(made_after[name][1].startswith("p_intake_") for name in new)
    # one line in the list of what is installed, and nothing else
    [line] = rows_after["plugin_schema"][len(rows["plugin_schema"]) :]
    assert line[:2] == ("intake", 2)
    rows_after["plugin_schema"].remove(line)
    assert {name: rows_after[name] for name in rows} == rows


def test_existing_journal_covers_only_ids_and_kind_on_first_install(project_db):
    with write_tx(project_db) as tx:
        assert tx.write_journal_on
    assert intake_guard.startup(project_db, ROOT) == "off"
    with write_tx(project_db) as tx:
        store.submit(tx, PROJECT, "r1", "ada", {"body": "sample message"})
        store.append(tx, PROJECT, "r1", 1, "reply", "ada", {"comment": "private reply"})
        rows = [
            tuple(row)
            for row in tx.query(
                "SELECT tbl, op, object_id, row_key, cols, val, scope_id FROM temp.write_journal ORDER BY seq"
            )
        ]
        assert [row[0] for row in rows] == [
            "p_intake_requests",
            "p_intake_history",
            "p_intake_texts",
            "p_intake_history",
        ]
        assert [r[2] for r in rows] == [PROJECT, PROJECT, "r1", PROJECT]
        assert all(r[1] == "insert" and r[4] == "*" and r[6] for r in rows)
        assert [r[5] for r in rows] == [None, "submit", None, "reply"]
        assert rows[0][3] == "r1"
        assert not any(word in repr(rows) for word in ("message", "private", "comment", "sample"))


@pytest.mark.parametrize("table", ["p_intake_requests", "p_intake_history"])
def test_no_hidden_rowid_or_replacement_on_either_unique_key(db, table):
    with write_tx(db) as tx:
        store.submit(tx, PROJECT, "r1", "ada", {})
    with db.write() as conn:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute(f"SELECT rowid FROM {table}")  # noqa: S608
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(f"DELETE FROM {table}")  # noqa: S608
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(f"UPDATE {table} SET project_id = 'new'")  # noqa: S608
        if table == "p_intake_requests":
            for sql in (
                "REPLACE INTO p_intake_requests SELECT project_id, 'r2', number FROM p_intake_requests",
                "INSERT OR REPLACE INTO p_intake_requests SELECT project_id, request_id, number + 1 FROM p_intake_requests",
            ):
                with pytest.raises(sqlite3.IntegrityError):
                    conn.execute(sql)
        else:
            for event, revision in (("'other'", 1), ("event_id", 2), ("'gap'", 4)):
                with pytest.raises(sqlite3.IntegrityError):
                    conn.execute(
                        f"INSERT OR REPLACE INTO p_intake_history SELECT project_id, {event}, stream_id, ?,"  # noqa: S608
                        " kind, actor_id, payload, created_at FROM p_intake_history",
                        (revision,),
                    )
    assert len(store.history(db, PROJECT, "r1")) == 1


@pytest.mark.parametrize("replace_guard", [False, True])
def test_absent_or_weakened_protections_pause_only_intake_and_never_repair(db, replace_guard):
    with db.write() as conn:
        conn.execute("DROP TRIGGER p_intake_history_no_delete")
        if replace_guard:
            conn.execute(
                "CREATE TRIGGER p_intake_history_no_delete BEFORE DELETE ON p_intake_history"
                " BEGIN SELECT 1; END"
            )
    assert intake_guard.startup(db, ROOT) == "unavailable"
    assert not intake_guard.intact(db)
    with write_tx(db) as tx, pytest.raises(store.UnavailableError):
        store.submit(tx, PROJECT, "r1", "ada", {})
    assert create_ticket(db, None, actor_id="ada", project="alpha", title="Ordinary")["id"]


def test_new_conflict_key_pauses_writes_instead_of_changing_the_storage_schema(db):
    with db.write() as conn:
        conn.execute("CREATE UNIQUE INDEX p_intake_extra ON p_intake_history(actor_id)")
    with write_tx(db) as tx, pytest.raises(store.UnavailableError):
        store.submit(tx, PROJECT, "r1", "ada", {})
    assert intake_guard.startup(db, ROOT) == "unavailable"
    assert db.query_one("SELECT 1 FROM sqlite_schema WHERE name = 'p_intake_extra'")


def test_failed_first_installation_leaves_neither_a_schema_record_nor_a_table(
    project_db, monkeypatch
):
    def fail(conn, applied):
        raise sqlite3.DatabaseError("install failed")

    monkeypatch.setattr(intake_guard, "install", fail)
    assert intake_guard.startup(project_db, ROOT) == "unavailable"
    assert not project_db.query("SELECT 1 FROM plugin_schema WHERE plugin_id='intake'")
    assert not project_db.query("SELECT 1 FROM sqlite_schema WHERE name GLOB 'p_intake_*'")


def test_plugin_read_write_and_migration_interfaces_cannot_read_private_data(db, monkeypatch):
    with write_tx(db) as tx:
        store.submit(tx, PROJECT, "r1", "ada", {"title": "private"})
    read = PluginReader(db, "other")
    with pytest.raises(PluginError, match="private plugin data"):
        read.query_one("SELECT count(*) FROM P_INTAKE_HISTORY")
    with write_tx(db) as tx, pytest.raises(PluginError, match="private plugin data"):
        OwnTables(tx, "other", db).query("SELECT payload FROM main.p_intake_history")
    monkeypatch.setattr(
        migrations,
        "_statements_of",
        lambda *_: ["CREATE TABLE p_hello_copy AS SELECT payload FROM p_intake_history;"],
    )
    with pytest.raises(sqlite3.DatabaseError):
        migrations.apply(db, "hello", ROOT / "hello")
    assert not db.query("SELECT 1 FROM sqlite_schema WHERE name = 'p_hello_copy'")


@pytest.mark.parametrize("spelling", ["relative", "parent", "alias"])
def test_bundled_storage_recognizes_the_same_plugins_directory(project_db, monkeypatch, spelling):
    if spelling == "relative":
        folder = Path(os.path.relpath(ROOT))
    elif spelling == "parent":
        folder = ROOT / "hello" / ".."
    else:
        # Model only the directory alias in memory. Every package and migration
        # check still reads the genuine shipped directory.
        folder = ROOT.parent / "plugin-alias"
        resolve, is_dir, iterdir = Path.resolve, Path.is_dir, Path.iterdir
        monkeypatch.setattr(Path, "resolve", lambda p: ROOT if p == folder else resolve(p))
        monkeypatch.setattr(Path, "is_dir", lambda p: p == folder or is_dir(p))
        monkeypatch.setattr(Path, "iterdir", lambda p: iterdir(ROOT if p == folder else p))
    others = {p.name for p in ROOT.iterdir() if p.name != intake_guard.ID}
    assert folder != ROOT and not loader.discover_plugins(folder, removed=others)
    assert intake_guard.startup(project_db, folder) == "off"
    assert intake_guard.intact(project_db)
    assert intake_guard.startup(project_db, ROOT / "hello") == "unavailable"
    assert not verified_storage(project_db)


def test_our_storage_in_another_folder_is_neither_a_plugin_nor_trusted(project_db, monkeypatch):
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: ROOT.parent / "other")
    others = {p.name for p in ROOT.iterdir() if p.name != intake_guard.ID}
    found = loader.discover_plugins(ROOT, removed=others)
    assert found == [] and found.intake_storage
    assert intake_guard.startup(project_db, ROOT) == "unavailable"
    assert not intake_guard.prior_use(project_db)
