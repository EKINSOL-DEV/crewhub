"""CL-649 step B: migration 107 REBUILDS ticket_history so that `field` is a foreign key to ticket_history_fields (106) instead of a CHECK
list. THE ONE INVARIANT, proven on a database at 106 that holds one history row for EVERY one of the 23 names: after the real runner, every
row is there with every column equal (ids kept), every index of the table is the same TEXT FOR TEXT (the two partial indexes of 081
included), every foreign key of every other table is the same, the only new foreign key is `field`'s, and a write that was accepted
before is accepted after. An unknown name is refused, the trigger on tickets that writes a history row still writes it, and a row the
lookup table does not know makes the WHOLE batch roll back. In memory: the database at 106 is built ONCE per worker, in the setup of the module's first test (CL-875)
(the real files, about 70 ms; the named exception of the migration tests, as in test_migration_073.py), and each test takes a copy."""

import functools
import sqlite3
from typing import Any

import pytest

from crewhub_loops.contracts.common import HISTORY_FIELDS
from crewhub_loops.db import migrate as runner
from crewhub_loops.db.migrate import (
    MIGRATIONS_DIR,
    ForeignKeyViolation,
    _apply,
    _migrate_batch,
    current_version,
    discover,
    statements,
)

TS = "2026-11-15T12:00:00.000Z"


def _at(version: int) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.execute("BEGIN")
    for number, path in discover(MIGRATIONS_DIR):
        if number <= version:
            _apply(conn, number, path)
    conn.execute("COMMIT")
    return conn


@functools.cache
def _at_106() -> sqlite3.Connection:
    return _at(106)


@pytest.fixture(scope="module", autouse=True)
def _databases() -> None:
    """CL-875: the databases above are built in the setup of this module's first test, in the worker that runs the module (no longer at import, on every worker), so no
    test carries the build in its own time (CL-425). Cached per worker process; a test only reads them or copies them with `backup`, never hands them to an app."""
    _at_106()


def _migrate_to(conn: sqlite3.Connection, version: int) -> int:
    """The real runner, up to `version` only (CL-649 step C: 108 rebuilds deliveries after it, and this file judges 107 alone).
    It is `db/migrate.py`'s own batch (`_migrate_batch`: ONE `BEGIN IMMEDIATE`, the foreign-key baseline, `foreign_key_check`
    before COMMIT, ROLLBACK on any failure), with `migrate()`'s two steps around it: the pending list, and foreign keys OFF
    for the batch and back ON after."""
    pending = [(n, p) for n, p in discover(MIGRATIONS_DIR) if current_version(conn) < n <= version]
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        return _migrate_batch(conn, pending)
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _world() -> sqlite3.Connection:
    """A copy of the database at 106 with a project, a milestone, a ticket and one history row per name (and a milestone member row
    pointing at the `milestone` row, the one table with a foreign key to ticket_history)."""
    conn = sqlite3.connect(":memory:", isolation_level=None)
    _at_106().backup(conn)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("BEGIN")
    for pid, kind in (("ada", "user"), ("boss", "agent")):
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
            (pid, kind, pid, TS),
        )
    conn.execute(
        "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES ('pr_1', 'alpha', 'AL', 'Alpha', 'boss', ?, ?)",
        (TS, TS),
    )
    conn.execute(
        "INSERT INTO milestones (id, project_id, number, title, created_by, created_at, updated_at)"
        " VALUES ('ms_1', 'pr_1', 1, 'One', 'ada', ?, ?)",
        (TS, TS),
    )
    conn.execute(
        "INSERT INTO tickets (id, key, project_id, number, title, kind, status, created_by, created_at, updated_at, status_changed_at)"
        " VALUES ('tk_1', 'AL-1', 'pr_1', 1, 'A ticket', 'task', 'in_progress', 'ada', ?, ?, ?)",
        (TS, TS, TS),
    )
    for n, name in enumerate(HISTORY_FIELDS, start=1):
        conn.execute(
            "INSERT INTO ticket_history (id, ticket_id, actor_id, field, old, new, ts) VALUES (?, 'tk_1', ?, ?, ?, ?, ?)",
            (
                n * 10,
                "ada" if n % 2 else "boss",
                name,
                None if n % 3 == 0 else f'"old {n}"',
                None
                if n % 4 == 0
                else f'{{"n": {n}}}',  # rows with a NULL old, a NULL new, and both
                f"2026-11-{n:02d}T00:00:00.000Z",
            ),
        )
    milestone_row = 10 * (HISTORY_FIELDS.index("milestone") + 1)
    conn.execute(
        "INSERT INTO milestone_members_log (history_id, milestone_id, ticket_id, op) VALUES (?, 'ms_1', 'tk_1', 'attach')",
        (milestone_row,),
    )
    conn.execute("COMMIT")
    return conn


def _rows(conn: sqlite3.Connection) -> list[tuple[Any, ...]]:
    return [
        tuple(r)
        for r in conn.execute(
            "SELECT id, ticket_id, actor_id, field, old, new, ts FROM ticket_history ORDER BY id"
        )
    ]


def _objects(conn: sqlite3.Connection, *, table: bool) -> list[tuple[Any, ...]]:
    return [
        tuple(r)
        for r in conn.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE tbl_name = 'ticket_history' AND (type = 'table') = ? ORDER BY type, name",
            (int(table),),
        )
    ]


def _foreign_keys(conn: sqlite3.Connection) -> dict[str, list[tuple[Any, ...]]]:
    names = [
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
    ]
    return {
        name: sorted(tuple(r)[2:] for r in conn.execute(f'PRAGMA foreign_key_list("{name}")'))
        for name in names
    }


def test_every_row_index_and_foreign_key_is_as_before_and_field_now_points_at_the_names() -> None:
    conn = _world()
    rows, objects, keys = _rows(conn), _objects(conn, table=False), _foreign_keys(conn)
    assert len(rows) == 23 and {r[3] for r in rows} == set(HISTORY_FIELDS)
    assert any(r[4] is None for r in rows) and any(r[5] is None for r in rows)
    assert any(r[4] is None and r[5] is None for r in rows)
    assert {o[1] for o in objects} == {
        "idx_history_ticket",
        "idx_history_quiet",
        "idx_history_link_added",
    }
    assert _migrate_to(conn, 107) == 107
    assert _rows(conn) == rows, "every row, every column, every id"
    assert _objects(conn, table=False) == objects, (
        "the three indexes, text for text (081's two partial ones included)"
    )
    after = _foreign_keys(conn)
    assert {t: k for t, k in after.items() if t != "ticket_history"} == {
        t: k for t, k in keys.items() if t != "ticket_history"
    }
    new = set(after["ticket_history"]) - set(keys["ticket_history"])
    assert {(k[0], k[1], k[2]) for k in new} == {("ticket_history_fields", "field", "id")}
    assert set(keys["ticket_history"]) <= set(after["ticket_history"])
    table_sql = _objects(conn, table=True)[0][2]
    assert "CHECK" not in table_sql and "REFERENCES ticket_history_fields(id)" in table_sql
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    member = conn.execute(
        "SELECT h.field FROM milestone_members_log m JOIN ticket_history h ON h.id = m.history_id"
    ).fetchone()
    assert member[0] == "milestone", "the child still points at its row"


def test_every_name_is_still_accepted_and_an_unknown_one_is_refused() -> None:
    conn = _world()
    _migrate_to(conn, 107)
    for name in HISTORY_FIELDS:
        conn.execute(
            "INSERT INTO ticket_history (ticket_id, actor_id, field, ts) VALUES ('tk_1', 'ada', ?, ?)",
            (name, TS),
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO ticket_history (ticket_id, actor_id, field, ts) VALUES ('tk_1', 'ada', 'not_a_field', ?)",
            (TS,),
        )


def test_the_trigger_on_tickets_still_writes_its_history_row() -> None:
    """trg_tickets_park_to_parker (050) INSERTs into ticket_history by name: the table came back under the same name."""
    conn = _world()
    _migrate_to(conn, 107)
    conn.execute(
        "UPDATE tickets SET parked_until = ?, parked_reason = 'waiting for a reply', parked_by = 'ada', parked_at = ? WHERE id = 'tk_1'",
        ("2027-01-01T00:00:00.000Z", TS),
    )
    conn.execute("UPDATE tickets SET assignee_id = 'ada' WHERE id = 'tk_1'")
    newest = conn.execute(
        "SELECT field, actor_id FROM ticket_history ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert tuple(newest) == ("parked", "ada")


def test_a_row_the_names_table_does_not_know_rolls_the_whole_batch_back() -> None:
    """The copy runs with foreign keys OFF (the runner's batch); the runner's foreign_key_check before COMMIT is what refuses it."""
    conn = _world()
    conn.execute(
        "DELETE FROM ticket_history_fields WHERE id = 'held'"
    )  # a name some row uses, missing from the table
    with pytest.raises(ForeignKeyViolation):
        _migrate_to(conn, 107)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 106
    assert "CHECK (field IN" in _objects(conn, table=True)[0][2], "nothing was changed"


def test_the_row_check_refuses_a_lost_row_and_the_whole_batch_rolls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review round 1: the migration's OWN statements, run by the real runner, with ONE copied row deleted right after the copy back
    and before the row check (what a lost row would look like). The check's INSERT is refused (`sqlite3.IntegrityError`), the runner
    rolls the whole batch back, and nothing changed: schema 106, the CHECK list, every row, the three indexes."""
    conn = _world()
    rows, objects = _rows(conn), _objects(conn, table=False)
    real_apply = runner._apply

    def losing_a_row(c: sqlite3.Connection, number: int, path: Any) -> None:
        if number != 107:
            return real_apply(c, number, path)
        for statement in statements(path.read_text()):
            c.execute(statement)
            if statement.startswith("INSERT INTO ticket_history (id,"):  # the copy back
                c.execute("DELETE FROM ticket_history WHERE id = 50")
        c.execute(f"PRAGMA user_version = {number}")
        return None

    monkeypatch.setattr(runner, "_apply", losing_a_row)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        _migrate_to(conn, 107)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 106
    assert "CHECK (field IN" in _objects(conn, table=True)[0][2]
    assert _rows(conn) == rows and _objects(conn, table=False) == objects
    names = {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'ticket_history_%'")
    }
    assert names == {"ticket_history_fields"}, "no copy table and no check table is left"
