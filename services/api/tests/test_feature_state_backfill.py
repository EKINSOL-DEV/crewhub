"""CL-851 (6a, 6b): the new feature state store equals the old reads.
- The backfill (migration 113 run by the real runner over a database at 112): every bool key of the
  feature registry in projects that hold true, false, null, "0", [], [0], {}, {"x": false}, 2 and
  "x"; a project with some keys unset, the settings switches (one at version 0), plugins on and
  off, plugin rows named like a built-in ID (skipped), rows that are not switches, and a settings
  row with no project. Raw `enabled` is always 0 or 1; the compare is all-same; the IDs found are
  the built-in IDs plus the plugin rows; the SQL's list of reserved plugin IDs is `BUILT_IN`.
- The triggers: each known old writer (cas_write for features and plugins, both put_settings,
  create_project_tx, the seed's release flag, a raw UPDATE, JSON containers, and every change of a
  row's identity) succeeds as before and the mirror equals the old reader right after EACH
  operation; a plugin row with a built-in ID never touches the built-in's row; a trigger error is
  not swallowed; none of the twelve triggers is missing.
In memory: the database at 112 is built once per worker, in the setup of the module's first test (CL-875; the named exception of the migration
tests, as in test_migration_107.py)."""

import functools
import re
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
from plugin_switch_world import switch_app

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


@functools.cache
def _at_112() -> sqlite3.Connection:
    return _at(112)


@pytest.fixture(scope="module", autouse=True)
def _databases() -> None:
    """CL-875: the databases above are built in the setup of this module's first test, in the worker that runs the module (no longer at import, on every worker), so no
    test carries the build in its own time (CL-425). Cached per worker process; a test only reads them or copies them with `backup`, never hands them to an app."""
    _at_112()


class _Db:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def query(self, sql: str, params: Any = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: Any = ()) -> sqlite3.Row | None:
        return self.conn.execute(sql, params).fetchone()


# stored JSON -> what "on" must be (the truthiness of `bool(json.loads(value))`)
_VALUES = {
    "true": 1,
    "false": 0,
    "null": 0,
    '"0"': 1,
    "[]": 0,
    "[0]": 1,
    "{}": 0,
    '{"x":false}': 1,
    "2": 1,
    '"x"': 1,
}
_MIXED = f"pr_{len(_VALUES) + 1}"  # some keys unset, rows that are not switches
_EMPTY = f"pr_{len(_VALUES) + 2}"


def _world() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    _at_112().backup(conn)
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
    for key, value in (("releases", "true"), ("milestones", "false"), ("agent_limit", "5")):
        conn.execute(
            "INSERT INTO project_features (project_id, key, value, revision, updated_at,"
            " updated_by) VALUES (?, ?, ?, 3, ?, 'ada')",
            (_MIXED, key, value, TS),
        )
    conn.execute(
        "INSERT INTO automation_settings (project_id, enabled, version, updated_by, updated_at)"
        " VALUES (?, 1, 4, 'ada', ?), (?, 0, 0, 'boss', ?), (NULL, 1, 1, 'ada', ?)",
        (_MIXED, TS, _EMPTY, TS, TS),  # the last has no project: skipped
    )
    conn.execute(
        "INSERT INTO scheduled_tasks_settings (project_id, enabled, version, updated_by,"
        " updated_at) VALUES (?, 0, 2, 'boss', ?)",
        (_MIXED, TS),
    )
    for pid, plugin_id, enabled in (  # the last two: a built-in ID and a wider reserved ID
        (_MIXED, "hello", 1),
        (_MIXED, "gone-plugin", 0),
        ("pr_2", "releases", 1),
        (_MIXED, "agent-limit", 1),
    ):
        conn.execute(
            "INSERT INTO project_plugins (project_id, plugin_id, enabled, revision, updated_at,"
            " updated_by) VALUES (?, ?, ?, 2, ?, 'ada')",
            (pid, plugin_id, enabled, TS),
        )
    conn.execute("COMMIT")
    return conn


def _migrate_113(conn: sqlite3.Connection) -> None:
    pending = [(n, p) for n, p in discover(MIGRATIONS_DIR) if current_version(conn) < n <= 113]
    conn.execute("PRAGMA foreign_keys = OFF")
    _migrate_batch(conn, pending)
    conn.execute("PRAGMA foreign_keys = ON")


def _problems(db: Any, allowed: set[str] = frozenset()) -> int:  # type: ignore[assignment]
    """Every project's compare: all same, or flagged as a reserved plugin ID that is `allowed`.
    Returns the number of rows seen."""
    seen = 0
    for row in db.query("SELECT id FROM projects"):
        for c in compare(db, str(row["id"])):
            ok = c.same or (c.problem == "reserved_plugin_id" and c.feature_id in allowed)
            assert ok, c
            seen += 1
    return seen


def test_the_backfill_equals_the_old_reads_for_every_row_shape() -> None:
    conn = _world()
    _migrate_113(conn)
    db = _Db(conn)
    assert missing_triggers(db) == []
    found: set[str] = set()
    flagged: set[str] = set()
    for (pid,) in conn.execute("SELECT id FROM projects").fetchall():
        for c in compare(db, pid):
            if c.problem:
                flagged.add(c.feature_id)
            else:
                assert c.same, c
                found.add(c.feature_id)
    # every built-in and the plugin rows; a plugin row with a reserved ID is flagged, never merged
    assert found == set(BUILT_IN) | {"hello", "gone-plugin"}
    assert flagged == {"releases", "agent-limit"}
    # the built-in `releases` of pr_2 was not overwritten by the plugin row of the same name
    row = conn.execute(
        "SELECT enabled, revision FROM project_feature_state"
        " WHERE project_id = 'pr_2' AND feature_id = 'releases'"
    ).fetchone()
    assert tuple(row) == (0, 1)  # the stored `false`, revision 1 (the plugin row was on, rev 2)
    raw = conn.execute("SELECT enabled, typeof(enabled) FROM project_feature_state").fetchall()
    assert {tuple(r) for r in raw} == {(0, "integer"), (1, "integer")}
    for n, (value, on) in enumerate(_VALUES.items(), start=1):  # each odd value, as the reader says
        got = conn.execute(
            "SELECT DISTINCT enabled FROM project_feature_state WHERE project_id = ?"
            " AND feature_id IN ('releases', 'deploy')",
            (f"pr_{n}",),
        ).fetchall()
        if n == 2:  # pr_2 holds the plugin row named `releases`: the built-in's own value stays
            assert [tuple(r) for r in got] == [(0,)], value
        else:
            assert [tuple(r) for r in got] == [(on,)], value
    # the SQL's list of reserved plugin IDs is the inventory's
    view = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'legacy_feature_state'")
    listed = re.search(r"plugin_id NOT IN \(([^)]*)\)", view.fetchone()[0])
    assert listed is not None
    assert set(re.findall(r"'([a-z-]+)'", listed.group(1))) == set(BUILT_IN)
    # the comparison bites: a drifted row, a 2 and a fractional revision in rows that were true
    conn.execute("UPDATE project_feature_state SET revision = 9 WHERE feature_id = 'automations'")
    conn.execute(
        "UPDATE project_feature_state SET enabled = 2 WHERE project_id = 'pr_1'"
        " AND feature_id = 'releases'"
    )
    conn.execute(
        "UPDATE project_feature_state SET revision = 1.5 WHERE project_id = 'pr_1'"
        " AND feature_id = 'deploy'"
    )
    assert {r.feature_id for r in compare(db, _MIXED) if not r.same} == {
        "automations",
        "agent-limit",
    }
    assert {r.feature_id for r in compare(db, "pr_1") if not r.same} == {"releases", "deploy"}


def _by_feature(db: Database, check: Callable[..., int]) -> None:
    features.set_feature(db, None, "alpha", "releases", True, revision=0, actor_id="ada")
    check()
    features.set_feature(db, None, "alpha", "releases", False, revision=1, actor_id="ada")
    check()


def _by_plugin(db: Database, check: Callable[..., int]) -> None:
    plugin_service.set_enabled(switch_app(db), "alpha", "hello", True, revision=0, principal=ADA)
    check()
    plugin_service.set_enabled(switch_app(db), "alpha", "hello", False, revision=1, principal=ADA)
    check()


def _by_automations(db: Database, check: Callable[..., int]) -> None:
    automations.put_settings(db, None, principal=ADA, slug="alpha", enabled=True, version=0)
    check()
    automations.put_settings(db, None, principal=ADA, slug="alpha", enabled=False, version=1)
    check()


def _by_scheduled(db: Database, check: Callable[..., int]) -> None:
    scheduled_tasks.put_settings(db, None, principal=ADA, slug="alpha", enabled=True, version=0)
    check()
    scheduled_tasks.put_settings(db, None, principal=ADA, slug="alpha", enabled=False, version=1)
    check()


def _by_create_project(db: Database, check: Callable[..., int]) -> None:
    with write_tx(db, None) as tx:
        create_project_tx(tx, slug="beta", key="BE", name="Beta", lead_id="leader", actor_id="ada")
    check()


def _by_seed(db: Database, check: Callable[..., int]) -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO principals (id, kind, display_name, created_at)"
            " VALUES ('system', 'system', 'system', ?)",
            (TS,),
        )
        _seed_release(conn, "pr_1", ReleaseSeed(enabled=True), TS)
    check()
    with db.write() as conn:  # the same again: INSERT OR IGNORE keeps the row, the mirror too
        _seed_release(conn, "pr_1", ReleaseSeed(enabled=True), TS)
    check()


def _raw(db: Database, sql: str, params: tuple[Any, ...] = ()) -> None:
    with db.write() as conn:
        conn.execute(sql, params)


def _by_raw_sql(db: Database, check: Callable[..., int]) -> None:
    features.set_feature(db, None, "alpha", "deploy", True, revision=0, actor_id="ada")
    check()
    _raw(
        db,
        "UPDATE project_features SET value = 'false', revision = revision + 1,"
        " updated_by = 'leader' WHERE key = 'deploy'",
    )
    check()


def _by_containers(db: Database, check: Callable[..., int]) -> None:
    insert = (
        "INSERT INTO project_features (project_id, key, value, revision, updated_at, updated_by)"
        " VALUES ('pr_1', 'milestones', ?, 1, ?, 'ada')"
    )
    _raw(db, insert, ("[0]", TS))  # a non-empty array is on
    check()
    for value in ('{"x":false}', "[]", "{}", "[[]]", "null", '"0"'):
        _raw(db, "UPDATE project_features SET value = ? WHERE key = 'milestones'", (value,))
        check()


def _by_identity_changes(db: Database, check: Callable[..., int]) -> None:
    _raw(
        db,
        "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
        " VALUES ('pr_2', 'gamma', 'GA', 'Gamma', 'leader', ?, ?)",
        (TS, TS),
    )
    features.set_feature(db, None, "alpha", "releases", True, revision=0, actor_id="ada")
    check()
    _raw(db, "UPDATE project_features SET project_id = 'pr_2' WHERE key = 'releases'")
    check()  # moved: nothing is left for pr_1
    _raw(db, "UPDATE project_features SET key = 'milestones' WHERE key = 'releases'")
    check()  # renamed to another switch
    _raw(db, "UPDATE project_features SET key = 'agent_limit' WHERE key = 'milestones'")
    check()  # out of the mirrored set
    plugin_service.set_enabled(switch_app(db), "alpha", "hello", True, revision=0, principal=ADA)
    check()
    _raw(db, "UPDATE project_plugins SET plugin_id = 'hello-two' WHERE plugin_id = 'hello'")
    check()
    features.set_feature(db, None, "alpha", "deploy", True, revision=0, actor_id="ada")
    check()
    _raw(db, "UPDATE project_plugins SET plugin_id = 'deploy' WHERE plugin_id = 'hello-two'")
    check({"deploy"})  # a plugin renamed to a built-in ID: the built-in's row is not touched
    _raw(
        db,
        "INSERT INTO project_plugins (project_id, plugin_id, enabled, revision, updated_at,"
        " updated_by) VALUES ('pr_1', 'milestones', 1, 1, ?, 'ada')",
        (TS,),
    )
    check({"deploy", "milestones"})
    automations.put_settings(db, None, principal=ADA, slug="alpha", enabled=True, version=0)
    check({"deploy", "milestones"})
    _raw(db, "UPDATE automation_settings SET project_id = NULL")
    check({"deploy", "milestones"})  # no project: the row leaves the store
    scheduled_tasks.put_settings(db, None, principal=ADA, slug="alpha", enabled=True, version=0)
    check({"deploy", "milestones"})
    _raw(db, "UPDATE scheduled_tasks_settings SET project_id = 'pr_2'")
    check({"deploy", "milestones"})


def _by_ignored_moves(db: Database, check: Callable[..., int]) -> None:
    """An `UPDATE OR IGNORE` onto a row that exists is skipped by the source: both mirror rows stay."""
    _raw(
        db,
        "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
        " VALUES ('pr_2', 'gamma', 'GA', 'Gamma', 'leader', ?, ?)",
        (TS, TS),
    )
    features.set_feature(db, None, "alpha", "releases", True, revision=0, actor_id="ada")
    features.set_feature(db, None, "alpha", "milestones", True, revision=0, actor_id="ada")
    plugin_service.set_enabled(switch_app(db), "alpha", "hello", True, revision=0, principal=ADA)
    plugin_service.set_enabled(switch_app(db), "alpha", "other", True, revision=0, principal=ADA)
    for project in ("alpha", "gamma"):
        automations.put_settings(db, None, principal=ADA, slug=project, enabled=True, version=0)
        scheduled_tasks.put_settings(db, None, principal=ADA, slug=project, enabled=True, version=0)
    ids = "SELECT project_id, feature_id FROM project_feature_state ORDER BY 1, 2"
    before = [tuple(r) for r in db.query(ids)]
    check()
    for sql in (
        "UPDATE OR IGNORE project_features SET key = 'milestones' WHERE key = 'releases'",
        "UPDATE OR IGNORE project_plugins SET plugin_id = 'other' WHERE plugin_id = 'hello'",
        "UPDATE OR IGNORE automation_settings SET project_id = 'pr_2' WHERE project_id = 'pr_1'",
        "UPDATE OR IGNORE scheduled_tasks_settings SET project_id = 'pr_2'"
        " WHERE project_id = 'pr_1'",
    ):
        _raw(db, sql)  # skipped: the source keeps both rows
        assert [tuple(r) for r in db.query(ids)] == before, sql
        check()
    # a plugin row with a built-in ID and no built-in row creates no mirror row
    _raw(
        db,
        "INSERT INTO project_plugins (project_id, plugin_id, enabled, revision, updated_at,"
        " updated_by) VALUES ('pr_2', 'deploy', 1, 1, ?, 'ada')",
        (TS,),
    )
    assert [tuple(r) for r in db.query(ids)] == before
    check({"deploy"})


@pytest.mark.parametrize(
    "write",
    [
        _by_feature,
        _by_plugin,
        _by_automations,
        _by_scheduled,
        _by_create_project,
        _by_seed,
        _by_raw_sql,
        _by_containers,
        _by_identity_changes,
        _by_ignored_moves,
    ],
)
def test_every_old_writer_goes_through_the_triggers(
    project_db: Database, write: Callable[[Database, Callable[..., int]], None]
) -> None:
    assert missing_triggers(project_db) == []  # a rebuild of an old table drops its triggers
    seen: list[int] = []

    def check(allowed: set[str] = frozenset()) -> int:  # type: ignore[assignment]
        seen.append(_problems(project_db, allowed))  # right after EACH operation
        return seen[-1]

    write(project_db, check)  # each old write succeeds as it did before the store
    assert seen and seen[-1] > 0  # and reached the store


def test_a_trigger_error_is_not_swallowed(project_db: Database) -> None:
    with project_db.write() as conn:
        conn.execute("DROP TABLE project_feature_state")  # the trigger's target is gone
    with pytest.raises(sqlite3.OperationalError):
        automations.put_settings(
            project_db, None, principal=ADA, slug="alpha", enabled=True, version=0
        )
    assert automations.settings(project_db, "pr_1")["version"] == 0  # the old write rolled back
