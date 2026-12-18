"""CL-851 (6a): after migration 113 the new store equals the old reads for a project with every row shape: explicit on, explicit off,
a lead's (agent's) write, never set, the automations and scheduled-tasks switches, a plugin on and a plugin off whose folder is gone,
and rows of `project_features` that are not switches (a project rule and a number), which must stay out. A project with no rows has
none. The SQL's five key literals equal `feature_inventory.feature_id`. In memory: the database at 112 is built once at collection
(the named exception of the migration tests, as in test_migration_107.py)."""

import sqlite3
from typing import Any

from crewhub_loops.db.migrate import (
    MIGRATIONS_DIR,
    _apply,
    _migrate_batch,
    current_version,
    discover,
)
from crewhub_loops.domain import features
from crewhub_loops.domain.feature_inventory import feature_id
from crewhub_loops.domain.feature_state_compare import compare

TS = "2026-12-01T10:00:00.000Z"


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
    for n, slug in ((1, "alpha"), (2, "beta")):
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES (?, ?, ?, ?, 'boss', ?, ?)",
            (f"pr_{n}", slug, f"P{n}", slug, TS, TS),
        )
    old = [  # (key, value, revision, actor, time)
        ("releases", "true", 3, "ada", "2026-12-01T10:01:00.000Z"),
        ("milestones", "false", 2, "ada", "2026-12-01T10:02:00.000Z"),  # explicit off
        ("release_report", "true", 1, "boss", "2026-12-01T10:03:00.000Z"),  # a lead's write
        ("agent_limit", "5", 4, "ada", TS),  # a number: not a switch
        ("rule_demo", '"x"', 1, "ada", TS),  # a rule: not a switch
    ]  # watchdog_nudge and deploy are never set
    for key, value, revision, actor, at in old:
        conn.execute(
            "INSERT INTO project_features (project_id, key, value, revision, updated_at, updated_by) VALUES ('pr_1', ?, ?, ?, ?, ?)",
            (key, value, revision, at, actor),
        )
    conn.execute(
        "INSERT INTO automation_settings (project_id, enabled, version, updated_by, updated_at) VALUES ('pr_1', 1, 4, 'ada', ?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO scheduled_tasks_settings (project_id, enabled, version, updated_by, updated_at) VALUES ('pr_1', 0, 2, 'boss', ?)",
        (TS,),
    )
    for plugin_id, enabled in (("hello", 1), ("gone-plugin", 0)):
        conn.execute(
            "INSERT INTO project_plugins (project_id, plugin_id, enabled, revision, updated_at, updated_by) VALUES ('pr_1', ?, ?, 2, ?, 'ada')",
            (plugin_id, enabled, TS),
        )
    conn.execute("COMMIT")
    return conn


def test_the_backfill_equals_the_old_reads_for_every_row_shape() -> None:
    conn = _world()
    pending = [(n, p) for n, p in discover(MIGRATIONS_DIR) if current_version(conn) < n <= 113]
    conn.execute("PRAGMA foreign_keys = OFF")
    _migrate_batch(conn, pending)
    conn.execute("PRAGMA foreign_keys = ON")
    db = _Db(conn)

    rows = compare(db, "pr_1")
    assert [r.feature_id for r in rows] == [
        "automations",
        "gone-plugin",
        "hello",
        "milestones",
        "release-report",
        "releases",
        "scheduled-tasks",
    ]  # watchdog-nudge and deploy (never set) are absent; the number and the rule stay out
    assert all(r.same for r in rows)
    by_id = {r.feature_id: r.new for r in rows}
    assert (
        by_id["milestones"] is not None and by_id["milestones"].enabled is False
    )  # explicit off kept
    assert by_id["release-report"] is not None and by_id["release-report"].updated_by == "boss"
    assert compare(db, "pr_2") == []  # a project with no rows has none
    # the SQL's key literals are the inventory's IDs
    assert {feature_id(k) for k in (features.RELEASE_REPORT, features.WATCHDOG_NUDGE)} == {
        "release-report",
        "watchdog-nudge",
    }
    # the comparison bites: a drifted row is reported
    conn.execute(
        "UPDATE project_feature_state SET revision = revision + 1 WHERE feature_id = 'releases'"
    )
    assert [r.feature_id for r in compare(db, "pr_1") if not r.same] == ["releases"]
