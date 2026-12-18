"""CL-851 (6a, 6b): the new feature state store equals the old reads.
- The backfill (migration 113 run by the real runner over a database at 112): every bool key of the
  feature registry in projects that hold true, false, null, "0", [], 2 and "x"; a project with
  some keys unset, the settings switches (one at version 0), plugins on and off, rows that are not
  switches, and a settings row with no project. Raw `enabled` is always 0 or 1; the compare is
  all-same; the IDs found are the built-in IDs plus the plugin rows.
- The triggers: each known old writer (cas_write for features and plugins, both put_settings,
  create_project_tx, the seed's release flag, and a raw UPDATE) succeeds as before and the new row
  equals the old reader; a trigger error is not swallowed; none of the eight triggers is missing.
In memory: the database at 112 is built once at collection (the named exception of the migration
tests, as in test_migration_107.py)."""

import sqlite3
from collections.abc import Callable
from typing import Any

import pytest

from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import (
    MIGRATIONS_DIR,
    _apply,
    _migrate_batch,
    current_version,
    discover,
)
from crewhub_loops.domain import automations, features, scheduled_tasks
from crewhub_loops.domain import plugins as plugin_service
from crewhub_loops.domain.feature_inventory import BUILT_IN
from crewhub_loops.domain.feature_state_compare import compare
from crewhub_loops.domain.feature_state_store import missing_triggers
from crewhub_loops.domain.projects import create_project_tx
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.seed.config_loader import ReleaseSeed, _seed_release

TS = "2026-12-01T10:00:00.000Z"
ADA = Principal(id="ada", kind="user", display_name="Ada", via="session", role="admin")


def _at(version: int) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.execute("BEGIN")
    for number, path in discover(MIGRATIONS_DIR):
        if number <= version:
            _apply(conn, number, path)
    conn.execute("COMMIT")
    return conn


_AT_112 = _at(112)


class _Db:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def query(self, sql: str, params: Any = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: Any = ()) -> sqlite3.Row | None:
        return self.conn.execute(sql, params).fetchone()


# stored JSON -> what "on" must be (the truthiness of `bool(json.loads(value))`)
_VALUES = {"true": 1, "false": 0, "null": 0, '"0"': 1, "[]": 0, "2": 1, '"x"': 1}


def _world() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    _AT_112.backup(conn)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("BEGIN")
    for pid, kind in (("ada", "user"), ("boss", "agent")):
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
            (pid, kind, pid, TS),
        )
    bool_keys = [k for k, f in features.REGISTRY.items() if f.type == "bool"]
    projects = [f"pr_{n}" for n in range(1, len(_VALUES) + 3)]
    for n, pid in enumerate(projects):
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 'boss', ?, ?)",
            (pid, f"p{n}", f"P{n}", f"p{n}", TS, TS),
        )
    for pid, value in zip(projects, _VALUES, strict=False):  # every bool key, each odd value
        for n, key in enumerate(bool_keys):
            conn.execute(
                "INSERT INTO project_features (project_id, key, value, revision, updated_at,"
                " updated_by) VALUES (?, ?, ?, ?, ?, ?)",
                (pid, key, value, n + 1, TS, "boss" if n % 2 else "ada"),
            )
    mixed, empty = projects[-2], projects[-1]  # some keys unset, rows that are not switches
    for key, value in (("releases", "true"), ("milestones", "false"), ("agent_limit", "5")):
        conn.execute(
            "INSERT INTO project_features (project_id, key, value, revision, updated_at,"
            " updated_by) VALUES (?, ?, ?, 3, ?, 'ada')",
            (mixed, key, value, TS),
        )
    conn.execute(
        "INSERT INTO automation_settings (project_id, enabled, version, updated_by, updated_at)"
        " VALUES (?, 1, 4, 'ada', ?), (?, 0, 0, 'boss', ?), (NULL, 1, 1, 'ada', ?)",
        (mixed, TS, empty, TS, TS),  # the last has no project: skipped
    )
    conn.execute(
        "INSERT INTO scheduled_tasks_settings (project_id, enabled, version, updated_by,"
        " updated_at) VALUES (?, 0, 2, 'boss', ?)",
        (mixed, TS),
    )
    for plugin_id, enabled in (("hello", 1), ("gone-plugin", 0)):
        conn.execute(
            "INSERT INTO project_plugins (project_id, plugin_id, enabled, revision, updated_at,"
            " updated_by) VALUES (?, ?, ?, 2, ?, 'ada')",
            (mixed, plugin_id, enabled, TS),
        )
    conn.execute("COMMIT")
    return conn


def _migrate_113(conn: sqlite3.Connection) -> None:
    pending = [(n, p) for n, p in discover(MIGRATIONS_DIR) if current_version(conn) < n <= 113]
    conn.execute("PRAGMA foreign_keys = OFF")
    _migrate_batch(conn, pending)
    conn.execute("PRAGMA foreign_keys = ON")


def test_the_backfill_equals_the_old_reads_for_every_row_shape() -> None:
    conn = _world()
    _migrate_113(conn)
    db = _Db(conn)
    assert missing_triggers(db) == []
    found: set[str] = set()
    for (pid,) in conn.execute("SELECT id FROM projects").fetchall():
        rows = compare(db, pid)
        assert all(r.same for r in rows), [r for r in rows if not r.same]
        found |= {r.feature_id for r in rows}
    # every built-in and the plugin rows; the number, the version-0 row's neighbours and the
    # settings row with no project add nothing else
    assert found == set(BUILT_IN) | {"hello", "gone-plugin"}
    raw = conn.execute("SELECT enabled, typeof(enabled) FROM project_feature_state").fetchall()
    assert {tuple(r) for r in raw} == {(0, "integer"), (1, "integer")}
    for n, (value, on) in enumerate(_VALUES.items(), start=1):  # each odd value, as the reader says
        got = conn.execute(
            "SELECT DISTINCT enabled FROM project_feature_state WHERE project_id = ?"
            " AND feature_id IN ('releases', 'deploy')",
            (f"pr_{n}",),
        ).fetchall()
        assert [tuple(r) for r in got] == [(on,)], value
    # the comparison bites: a drifted row, a non-0/1 value and a reserved plugin ID are reported
    conn.execute("UPDATE project_feature_state SET revision = 9 WHERE feature_id = 'automations'")
    conn.execute("UPDATE project_feature_state SET enabled = 2 WHERE feature_id = 'milestones'")
    conn.execute(
        "INSERT INTO project_plugins (project_id, plugin_id, enabled, revision, updated_at,"
        " updated_by) VALUES ('pr_8', 'deploy', 1, 1, ?, 'ada')",
        (TS,),
    )
    bad = {(r.feature_id, r.problem) for r in compare(db, "pr_8") if not r.same}
    # (the trigger copied the plugin row under the built-in's ID, so that ID differs as well)
    assert bad == {
        ("automations", None),
        ("milestones", None),
        ("deploy", None),
        ("deploy", "reserved_plugin_id"),
    }


def _by_feature(db: Database) -> None:
    features.set_feature(db, None, "alpha", "releases", True, revision=0, actor_id="ada")
    features.set_feature(db, None, "alpha", "releases", False, revision=1, actor_id="ada")


def _by_plugin(db: Database) -> None:
    plugin_service.set_enabled(db, None, "alpha", "hello", True, revision=0, actor_id="ada")
    plugin_service.set_enabled(db, None, "alpha", "hello", False, revision=1, actor_id="ada")


def _by_automations(db: Database) -> None:
    automations.put_settings(db, None, principal=ADA, slug="alpha", enabled=True, version=0)
    automations.put_settings(db, None, principal=ADA, slug="alpha", enabled=False, version=1)


def _by_scheduled(db: Database) -> None:
    scheduled_tasks.put_settings(db, None, principal=ADA, slug="alpha", enabled=True, version=0)
    scheduled_tasks.put_settings(db, None, principal=ADA, slug="alpha", enabled=False, version=1)


def _by_create_project(db: Database) -> None:
    with write_tx(db, None) as tx:
        create_project_tx(tx, slug="beta", key="BE", name="Beta", lead_id="leader", actor_id="ada")


def _by_seed(db: Database) -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO principals (id, kind, display_name, created_at)"
            " VALUES ('system', 'system', 'system', ?)",
            (TS,),
        )
        _seed_release(conn, "pr_1", ReleaseSeed(enabled=True), TS)


def _by_raw_sql(db: Database) -> None:
    features.set_feature(db, None, "alpha", "deploy", True, revision=0, actor_id="ada")
    with db.write() as conn:
        conn.execute(
            "UPDATE project_features SET value = 'false', revision = revision + 1,"
            " updated_by = 'leader' WHERE key = 'deploy'"
        )


@pytest.mark.parametrize(
    "write",
    [_by_feature, _by_plugin, _by_automations, _by_scheduled, _by_create_project, _by_seed]
    + [_by_raw_sql],
)
def test_every_old_writer_goes_through_the_triggers(
    project_db: Database, write: Callable[[Database], None]
) -> None:
    assert missing_triggers(project_db) == []  # a rebuild of an old table drops its triggers
    write(project_db)  # the old write succeeds, as it did before the store
    seen = 0
    for row in project_db.query("SELECT id FROM projects"):
        rows = compare(project_db, str(row["id"]))
        assert all(r.same for r in rows), [r for r in rows if not r.same]
        seen += len(rows)
    assert seen > 0  # the write reached the store


def test_a_trigger_error_is_not_swallowed(project_db: Database) -> None:
    with project_db.write() as conn:
        conn.execute("DROP TABLE project_feature_state")  # the trigger's target is gone
    with pytest.raises(sqlite3.OperationalError):
        automations.put_settings(
            project_db, None, principal=ADA, slug="alpha", enabled=True, version=0
        )
    assert automations.settings(project_db, "pr_1")["version"] == 0  # the old write rolled back
