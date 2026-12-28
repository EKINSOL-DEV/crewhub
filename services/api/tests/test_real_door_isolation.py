"""CL-610.9 (speed): the door tests share ONE app per module (see `_DoorWorld` in conftest.py), and every test must still start from the state the app
was built with: the database AND what lives outside it. This pair proves it: the same body runs twice, in whatever order pytest picks; each run first
asserts that nothing of the other run is there, then makes all of it:

- in the database: a ticket, a user, an agent and its key, a host;
- outside it, the viewer-key read log (process-wide pending counts and a flush timer: `domain/reader_log.py`) and the write-boundary record (its own queue,
  counters and in-memory file: `auth/write_boundary_record.py`).

The viewer read is kept PENDING on purpose (the log is told it flushed a moment ago), so the second run's start asserts on the pending count and the timer
themselves, not on a database the restore would empty anyway. A second test covers a read-log flush that is already RUNNING when the reset comes.
If the reset between tests were missing for any of them, these would fail."""

import threading
import time
from contextlib import contextmanager

import pytest

from crewhub_loops.domain import reader_log
from door_checks import new_ticket
from owner_id import OWNER_ID
from roles_stand import roles_off

# what one run makes in the database, and how to count it: (the table, the column and the value that name it)
MADE = {
    "ticket": ("tickets", "title", "Door isolation run"),
    "user": ("users", "principal_id", "isolation-user"),
    "agent": ("agents", "principal_id", "boss"),
    "agent key": ("agent_keys", "agent_id", "boss"),
    "host": ("hosts", "label", "host-key-door"),
}


def _present(door) -> dict[str, int]:  # type: ignore[no-untyped-def]
    return {
        name: door.db.query_one(f"SELECT count(*) AS n FROM {table} WHERE {column} = ?", (value,))[
            "n"
        ]  # noqa: S608
        for name, (table, column, value) in MADE.items()
    }


def _outside(door) -> dict[str, int]:  # type: ignore[no-untyped-def]
    """What the run leaves OUTSIDE the database: viewer-log counts waiting in memory, the flush timer, the rows written for them, and what the boundary
    record took."""
    rows = door.db.query_one("SELECT count(*) AS n FROM reader_reads WHERE agent_id = 'vwr'")["n"]
    health = door.services["write_boundary_recorder"].health()
    return {
        "viewer log pending": len(reader_log._counts),  # noqa: SLF001
        "viewer log timer": int(reader_log._timer is not None),  # noqa: SLF001
        "viewer log rows": rows,
        "boundary record written": health["written"],
        "boundary record queued": health["queued"],
    }


@pytest.mark.parametrize("run", [1, 2])
def test_every_door_test_starts_from_the_state_the_app_was_built_with(
    real_door, run, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    door = real_door
    assert _present(door) == dict.fromkeys(MADE, 0)  # nothing of the other run, in the database
    assert _outside(door) == dict.fromkeys(
        _outside(door), 0
    )  # nor outside it: no pending count, no timer, no record
    owner, origin = door.session(OWNER_ID, "admin"), {"origin": door.origin}
    first, second = (
        new_ticket(owner, origin, "Door isolation run"),
        new_ticket(owner, origin, "Other"),
    )
    door.session("isolation-user", "member")
    door.host_key()
    monkeypatch.setattr(
        reader_log, "_flushed_at", time.monotonic()
    )  # flushed a moment ago: the next count stays pending, whatever the clock says
    assert (
        door.key("vwr", "viewer").get("/api/auth/me").status_code == 200
    )  # a viewer read: counted in the read log
    roles_off(door.db)  # then the boundary counts such a write and lets it through
    boss = door.key(
        "boss", "lead"
    )  # not a member of the project: its write is a would-refuse hit of the write boundary (mode `log`)
    blocked = boss.post(
        f"/api/tickets/{first['key']}/blockers", json={"by": second["key"]}, headers=origin
    )
    assert blocked.status_code == 201
    door.services["write_boundary_recorder"].wait_idle()
    assert _present(door) == dict.fromkeys(MADE, 1)
    made = _outside(door)
    assert made["viewer log pending"] >= 1  # still in memory, with its timer armed
    assert (made["viewer log timer"], made["viewer log rows"]) == (1, 0)
    assert (
        made["boundary record written"] >= 1
    )  # one hit for each ticket the write touches (the other one is judged as a target of its own)


def test_a_read_log_flush_that_is_already_running_lands_before_the_reset(
    real_door, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    """The flush timer has fired and is RUNNING (it is at its `db.write()`, where it takes the pending counts): cancelling the timer does
    not stop it. The reset must wait for it (join it), so that its write lands in the database that is about to be put back, never after. No sleep, no
    timing guess; every step is an Event:

    - the viewer agent exists, so the write can SUCCEED (a missing agent would fail on a foreign key and `flush` would swallow it);
    - only the Timer thread (or a forced flush) reaches the real `reader_log.flush`, by construction, whatever the scheduling. (Not by putting `_flushed_at` in the future: the same minute guard would stop the timer's own flush, which asks the same
      question; `_flushed_at` is an hour in the PAST, so the guard lets the timer through.) The only flush is the timer's, and the test records WHICH
      thread did it;
    - the timer is captured when it is BUILT (the log's `threading.Timer` is a recording subclass that installs the join wrapper in its constructor), so it
      does not matter whether it fires before the test looks for it;
    - the timer thread is held at its `db.write()` until the reset JOINS it: the test wraps that timer's `join` to let the flush go;
    - when the flush has written, the test reads the row count inside the window (the write succeeded), and the flush says it is done;
    - after `door.reset()` the flush is done (the reset waited for it) and the restored database has no row. With the join off the flush is never released:
      the reset returns with it still held and the test fails, every time."""
    door = real_door
    door.key("vwr", "viewer")
    monkeypatch.setattr(reader_log, "FLUSH_EVERY_S", 0.001)  # the timer is due at once
    monkeypatch.setattr(
        reader_log, "_flushed_at", time.monotonic() - 3600
    )  # the minute guard lets the TIMER'S flush through, whatever the clock
    real_flush = reader_log.flush

    def flush(db, *, force=False):  # type: ignore[no-untyped-def]
        if force or isinstance(
            threading.current_thread(), threading.Timer
        ):  # `_count`'s own call, from the test's thread, does nothing
            real_flush(db, force=force)

    monkeypatch.setattr(
        reader_log, "flush", flush
    )  # before the timer is built: the Timer is built with this one
    taken, release, done = threading.Event(), threading.Event(), threading.Event()
    flushed_by: list[threading.Thread] = []
    rows_when_written: list[int] = []
    real_write = door.db.write

    @contextmanager
    def write(*args, **kwargs):  # type: ignore[no-untyped-def]
        if not isinstance(
            threading.current_thread(), threading.Timer
        ):  # the test's own thread passes straight through
            with real_write(*args, **kwargs) as conn:
                yield conn
            return
        flushed_by.append(threading.current_thread())
        taken.set()  # this flush is in flight
        assert release.wait(5)
        with real_write(*args, **kwargs) as conn:
            yield conn
        rows_when_written.append(
            door.db.query_one("SELECT count(*) AS n FROM reader_reads WHERE agent_id = 'vwr'")["n"]
        )
        done.set()

    timers: list[threading.Timer] = []

    class CapturingTimer(threading.Timer):
        """What the read log builds its flush timer with: records the instance and wraps its `join`, so the reset's join lets the held flush go."""

        def __init__(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            super().__init__(*args, **kwargs)
            timers.append(self)
            real_join = self.join
            self.join = lambda *a, **k: (release.set(), real_join(*a, **k))[1]  # type: ignore[method-assign]

    class Threading:  # `reader_log.threading`: the real module, but for the one Timer
        Timer = CapturingTimer

        def __getattr__(self, name: str):  # type: ignore[no-untyped-def]
            return getattr(threading, name)

    monkeypatch.setattr(reader_log, "threading", Threading())
    monkeypatch.setattr(door.db, "write", write)
    try:
        reader_log._count(door.db, "vwr", "0" * 12, "GET", "/api/team", None, 200)  # noqa: SLF001
        assert len(timers) == 1  # built by `_count`, captured before it could run
        assert taken.wait(5)  # the timer thread is inside the flush, at its write
        door.reset()
        assert done.is_set()  # the reset waited for the running flush
    finally:
        release.set()  # whatever happened: the held thread goes, and is waited for (a failing test leaves no worker to write into the next one)
        for captured in timers:
            captured.cancel()
            captured.join(5)
    assert flushed_by == timers  # and it was the Timer thread that flushed, not the test's
    assert rows_when_written == [1]  # the write SUCCEEDED, into the database about to be put back
    assert _outside(door)["viewer log rows"] == 0  # and it went away with that database


def test_the_app_that_goes_to_the_next_module_remembers_nothing_of_this_one(real_door) -> None:  # type: ignore[no-untyped-def]
    """CL-923: one app serves the door modules of a worker. Something is left behind in each kind of place, and the next module gets the app as it was built."""
    import conftest

    door, (world,) = real_door, conftest._standard_world  # noqa: SLF001
    assert door.app is world.app
    auth, watched = door.services["auth"], door.state.watcher_asked_at
    held, name = dict(door.services), auth.keys
    door.app.dependency_overrides[_present] = dict  # would step the real door aside
    door.services["deploy_head"] = held["uploads"]  # a service of a test
    del door.services["uploads"]  # one that is gone
    auth.keys = None  # inside a service
    auth.left_by_a_test = {"someone": 1.0}
    door.app.state.left_by_a_test = 1
    (world.tmp / "uploads" / "left").mkdir(parents=True)
    (world.tmp / "uploads" / "left" / "by-a-test").write_text("x")
    try:
        conftest._ungate_sweeps()  # noqa: SLF001  (this module's hold; `as_built` takes the next one's)
        assert world.as_built()
        assert not door.app.dependency_overrides
        assert {k: v for k, v in door.services.items() if k != "write_boundary_recorder"} == {
            k: v for k, v in held.items() if k != "write_boundary_recorder"
        }
        assert auth.keys is name and not hasattr(auth, "left_by_a_test")
        assert not hasattr(door.app.state, "left_by_a_test")
        assert door.state.watcher_asked_at >= watched
        assert not (world.tmp / "uploads" / "left").exists()
    finally:
        door.app.dependency_overrides.clear()
        auth.keys = name


def test_an_app_that_cannot_be_put_back_is_not_handed_on(real_door, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import conftest

    (world,) = conftest._standard_world  # noqa: SLF001
    assert world._marks() == world.marks  # noqa: SLF001
    monkeypatch.setattr(
        real_door.state.bus, "_closing", True
    )  # as a stop elsewhere in the process does
    assert not world.as_built()
