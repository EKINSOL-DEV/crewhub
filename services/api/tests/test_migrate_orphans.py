"""CL-392 (outside review P2 x2 on #744): a legacy dangling row in a table a migration REBUILDS does not block the start, and the baseline tells rows apart by their key, not their rowid.

A tiny schema in a throwaway folder (not the real 073: the runner is what is tested): 001 makes `projects` and `automations` (a child of projects), 002 rebuilds `automations` the
way 073 does (copy, DROP, CREATE, INSERT, in the runner's one transaction). The connection is the app's: foreign keys ON."""

import sqlite3
from pathlib import Path

import pytest

from crewhub_loops.db.migrate import ForeignKeyViolation, migrate

TABLES = (
    "CREATE TABLE projects (id TEXT PRIMARY KEY);"
    "CREATE TABLE automations (id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), name TEXT NOT NULL);"
)
REBUILD = (
    "CREATE TABLE automations_bak AS SELECT id, project_id, name, rowid AS old_rowid FROM automations;"
    "DROP TABLE automations;"
    "CREATE TABLE automations (id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), name TEXT NOT NULL, extra TEXT);"
    "INSERT INTO automations (id, project_id, name) SELECT id, project_id, name FROM automations_bak ORDER BY old_rowid;"
    "DROP TABLE automations_bak;"
)


def world(tmp_path: Path, second: str) -> tuple[sqlite3.Connection, Path]:
    (tmp_path / "001_tables.sql").write_text(TABLES)
    (tmp_path / "002_next.sql").write_text(second)
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn, tmp_path


def at_version_one(conn: sqlite3.Connection, folder: Path) -> None:
    only_first = folder / "only-first"
    only_first.mkdir()
    (only_first / "001_tables.sql").write_text(TABLES)
    migrate(conn, only_first)
    conn.execute("PRAGMA foreign_keys = OFF")  # how an old row got there: nothing enforced it
    conn.execute("INSERT INTO projects VALUES ('p1')")
    conn.execute("INSERT INTO automations VALUES ('a1', 'p1', 'fine')")
    conn.execute(
        "INSERT INTO automations VALUES ('a2', 'gone', 'orphan')"
    )  # a project that is not there
    conn.execute("PRAGMA foreign_keys = ON")


def test_a_legacy_orphan_in_a_rebuilt_table_is_kept_and_does_not_block_the_start(
    tmp_path: Path,
) -> None:
    conn, folder = world(tmp_path, REBUILD)
    at_version_one(conn, folder)
    assert (
        migrate(conn, folder) == 2
    )  # before: the rebuild copied the orphan back as a "new" violation and COMMIT failed
    assert conn.execute("SELECT id, project_id FROM automations ORDER BY id").fetchall() == [
        ("a1", "p1"),
        ("a2", "gone"),
    ]
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1  # put back


def test_a_different_orphan_at_the_old_ones_rowid_is_new_and_refuses_the_batch(
    tmp_path: Path,
) -> None:
    swap = "DELETE FROM automations WHERE id = 'a2'; INSERT INTO automations VALUES ('a3', 'also-gone', 'another orphan');"
    conn, folder = world(tmp_path, swap)
    at_version_one(conn, folder)
    with pytest.raises(ForeignKeyViolation, match="automations row .* -> projects"):
        migrate(
            conn, folder
        )  # the same (table, rowid, parent) as the old orphan: only its key tells them apart
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1  # rolled back whole
    assert conn.execute("SELECT id FROM automations ORDER BY id").fetchall() == [("a1",), ("a2",)]
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1  # put back after a refusal too


def plain(tmp_path: Path, first: str, second: str, rows: str) -> tuple[sqlite3.Connection, Path]:
    """Version 1 from `first` with `rows` put in while nothing enforces foreign keys, then `second` pending; the app's connection (foreign keys ON)."""
    only_first = tmp_path / "only-first"
    only_first.mkdir()
    (only_first / "001_a.sql").write_text(first)
    (tmp_path / "001_a.sql").write_text(first)
    (tmp_path / "002_b.sql").write_text(second)
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.execute("PRAGMA foreign_keys = ON")
    migrate(conn, only_first)
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.executescript(rows)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn, tmp_path


def test_a_later_foreign_key_renumbers_the_old_ones_and_the_old_orphan_stays_old(
    tmp_path: Path,
) -> None:
    """The outside review's v14 case: a project whose lead_id names a missing principal; 015 adds archived_by REFERENCES principals, so the unchanged lead_id constraint moves from id 0 to id 1."""
    first = "CREATE TABLE principals (id TEXT PRIMARY KEY); CREATE TABLE projects (id TEXT PRIMARY KEY, lead_id TEXT REFERENCES principals(id));"
    conn, folder = plain(
        tmp_path,
        first,
        "ALTER TABLE projects ADD COLUMN archived_by TEXT REFERENCES principals(id);",
        "INSERT INTO projects VALUES ('p1', 'nobody');",
    )
    before = [(r[0], r[3]) for r in conn.execute("PRAGMA foreign_key_list(projects)")]
    assert (
        migrate(conn, folder) == 2
    )  # before: the constraint's NUMBER was in the identity, so the same orphan looked new and the batch was refused
    after = [(r[0], r[3]) for r in conn.execute("PRAGMA foreign_key_list(projects)")]
    assert before == [(0, "lead_id")] and (1, "lead_id") in after  # the premise: the number moved
    assert conn.execute("SELECT id, lead_id FROM projects").fetchall() == [("p1", "nobody")]


def test_orphans_of_a_without_rowid_table_are_told_apart_by_their_key(tmp_path: Path) -> None:
    """The outside review: `nameplate_entries` is WITHOUT ROWID, so the check reports no rowid and every violation collapsed into one identity: a NEW orphan beside two old ones was accepted."""
    first = "CREATE TABLE lanes (id TEXT PRIMARY KEY); CREATE TABLE plates (k TEXT PRIMARY KEY, lane TEXT REFERENCES lanes(id)) WITHOUT ROWID;"
    rows = "INSERT INTO plates VALUES ('k1', 'gone1'); INSERT INTO plates VALUES ('k2', 'gone2');"
    conn, folder = plain(tmp_path, first, "INSERT INTO plates VALUES ('k3', 'gone3');", rows)
    with pytest.raises(ForeignKeyViolation, match="plates a row -> lanes"):
        migrate(conn, folder)  # the third orphan is new
    assert conn.execute("SELECT k FROM plates ORDER BY k").fetchall() == [
        ("k1",),
        ("k2",),
    ]  # rolled back whole
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    # the same two rows, one now pointing at another missing lane: nothing NEW, the batch commits
    (tmp_path / "again").mkdir()
    update = "UPDATE plates SET lane = 'gone1' WHERE k = 'k2';"
    conn2, folder2 = plain(tmp_path / "again", first, update, rows)
    assert migrate(conn2, folder2) == 2
