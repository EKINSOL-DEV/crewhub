"""CL-861: the rehearsed move of the stored scheduled tasks (`scripts/scheduled-tasks-move`)."""

import fcntl
import hashlib
import importlib.util
import os
import sqlite3
import struct
import sys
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


@pytest.fixture
def rehearse(script, copy, tmp_path, monkeypatch, capsys):
    """The whole script on a closed copy: (exit, what it printed). `file` is that copy."""
    file = tmp_path / "copy.db"
    with closing(sqlite3.connect(file)) as closed:
        copy.backup(closed)

    def run(path=file):
        args = ["rehearse.py", "--database", str(path), "--work", str(tmp_path)]
        monkeypatch.setattr(sys, "argv", args)
        return script.main(), capsys.readouterr().out

    run.file = file
    return run


def change(file, *statements):
    with closing(sqlite3.connect(file, isolation_level=None)) as conn:
        for sql in statements:
            conn.execute(sql).fetchall()


def test_a_closed_copy_is_good_and_nothing_is_left(rehearse, tmp_path):
    change(rehearse.file, "PRAGMA journal_mode = WAL")  # the form a copy of the server's has
    before = rehearse.file.read_bytes()
    code, said = rehearse()
    assert code == 0 and said.endswith(
        "REHEARSAL GOOD: nothing of the given database was changed\n"
    )
    assert rehearse.file.read_bytes() == before and list(tmp_path.iterdir()) == [rehearse.file]


def test_an_open_copy_is_refused(rehearse, script, tmp_path, monkeypatch):
    for end in ("-wal", "-journal"):
        beside = tmp_path / f"copy.db{end}"
        beside.touch()
        assert rehearse() == (2, "REFUSED: " + BESIDE), end
        beside.unlink()
    with rehearse.file.open("r+b") as writer:  # as SQLite locks it, but it counts in one process
        lock = struct.pack("hhqqi4x", fcntl.F_WRLCK, 0, 0x40000001, 1, 0)
        fcntl.fcntl(writer, OFD_SETLK, lock)
        writing = "somebody is writing in it, so it is not a closed copy\n"
        assert rehearse() == (2, "REFUSED: " + writing)
    real, seen = script._closed, []

    def changed(path):
        seen.append(path)
        os.utime(path, (1, len(seen)))
        return real(path)

    monkeypatch.setattr(script, "_closed", changed)
    late = "it changed while it was read, so it is not a closed copy\n"
    assert rehearse() == (2, "REFUSED: " + late)


OFD_SETLK = 37  # Linux; this Python has no name for it
BESIDE = "there is a -wal or -journal beside it, so it is not a closed copy\n"


def test_the_database_of_the_server_itself_is_refused(rehearse, tmp_path, monkeypatch):
    live = (2, "REFUSED: this is the database of the server itself, make a copy\n")
    state, link = tmp_path / "state", tmp_path / "link.db"
    state.mkdir()
    (state / "crewhub.db").write_bytes(rehearse.file.read_bytes())
    link.symlink_to(state / "crewhub.db")
    assert rehearse(state / "crewhub.db") == rehearse(link) == live
    assert rehearse()[0] == 0
    monkeypatch.setenv("CHL_DB_PATH", str(rehearse.file))
    assert rehearse() == live


def test_no_task_is_nothing_to_try(rehearse):
    tables = ("scheduled_run_outputs", "scheduled_task_runs", "scheduled_task_revisions")
    drop = "DROP TRIGGER IF EXISTS trg_scheduled_task_revisions_no_delete"
    change(rehearse.file, drop, *(f"DELETE FROM {t}" for t in (*tables, "scheduled_tasks")))
    code, said = rehearse()
    assert code == 3 and "GOOD" not in said
    assert said.endswith("NOTHING TO TRY: there is no scheduled task in this database\n")


def test_a_failure_never_shows_an_id(rehearse):
    who = "CAST(x'6d61646575702d6964ff' AS TEXT)"  # "madeup-id" and a byte that is no letter
    change(rehearse.file, f"UPDATE scheduled_tasks_settings SET updated_by = {who}")
    assert rehearse() == (1, "REHEARSAL FAILED: OperationalError\n")
