"""CL-861: the rehearsed move of the stored scheduled tasks (`scripts/scheduled-tasks-move`)."""

import hashlib
import importlib.util
import sqlite3
from contextlib import closing

import pytest

from crewhub_loops.domain import scheduled_tasks as tasks
from crewhub_loops.plugins import history_lock
from test_scheduled_builtin import ROOT, dispatcher, world  # noqa: F401 - the fixtures


class Reading:
    def __init__(self, conn):
        self.conn = conn

    def query(self, sql, params=()):
        return self.conn.execute(sql, params).fetchall()

    def query_one(self, sql, params=()):
        return self.conn.execute(sql, params).fetchone()


@pytest.fixture
def script():
    path = ROOT / "scripts" / "scheduled-tasks-move" / "rehearse.py"
    spec = importlib.util.spec_from_file_location("_rehearse", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def copy(world):  # noqa: F811
    tasks.tick(world.db, None, now=world.due)
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as conn:
        with world.db.write() as live:
            live.execute(
                "INSERT INTO scheduled_run_outputs"
                " SELECT id, 'ticket', 't', 'now' FROM scheduled_task_runs"
            )
        live.backup(conn)
        conn.row_factory = sqlite3.Row
        yield conn


def test_the_move_copies_every_row_and_locks_the_history(script, copy):
    assert set(script.move(copy).values()) == {1}  # one row of each, and one switch
    lock = history_lock.HistoryLock(
        script.HISTORY,
        hashlib.sha256(b"1:" + script.HISTORY_FILE.read_bytes()).hexdigest(),
        ("p_scheduled_history_revisions",),
        frozenset((script.NO_UPDATE, script.NO_DELETE, script.NO_REPLACE)),
    )
    assert history_lock.intact(Reading(copy), lock)  # the strict check, as it is
    table = "p_scheduled_history_revisions"
    for change in (
        f"UPDATE {table} SET ts = 'x'",
        f"DELETE FROM {table}",
        f"REPLACE INTO {table} SELECT * FROM {table}",
    ):
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            copy.execute(change)
    copy.execute(  # the next revision still goes in, with a number of its own
        f"INSERT INTO {table} (task_id, version, actor_id, ts)"
        f" SELECT task_id, version + 1, actor_id, ts FROM {table}"
    )
    with pytest.raises(script.MoveError, match="already there"):
        script.move(copy)


@pytest.mark.parametrize("wrong", ["two answers", "another column"])
def test_a_move_that_does_not_fit_changes_nothing(script, copy, wrong):
    if wrong == "two answers":
        copy.execute("UPDATE project_feature_state SET enabled = 1 - enabled")
    else:
        copy.execute("ALTER TABLE scheduled_tasks ADD COLUMN later TEXT")
    before = list(map(tuple, copy.execute("SELECT name, sql FROM sqlite_schema ORDER BY name")))
    with pytest.raises((script.MoveError, sqlite3.Error)):
        script.move(copy)
    after = list(map(tuple, copy.execute("SELECT name, sql FROM sqlite_schema ORDER BY name")))
    assert after == before
