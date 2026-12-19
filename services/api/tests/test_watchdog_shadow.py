"""CL-859 W3e-1: the evidence tables, their writers and the shadow's worker (dormant: nothing calls them yet).

In memory: a database of its own per test, a fake clock, an injected `evaluate`, Events instead of sleeps. The one
real thread is the worker, and every test that starts it also stops it."""

import re
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import shadow_evidence as ev
from crewhub_loops.domain import watchdog_shadow as ws
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.settings import Settings
from world_db import migrated

SRC = Path(__file__).resolve().parents[1] / "src" / "crewhub_loops"


@pytest.fixture
def db() -> Iterator[Database]:
    database = Database(":memory:")
    migrated(database)
    yield database
    database.close()


def rows(db: Database, sql: str) -> list[tuple[Any, ...]]:
    return [tuple(r) for r in db.query(sql)]


@dataclass(frozen=True)
class Say:
    text: str
    ids: tuple[str, ...] = ()


def item(kind: str = "nudge", core: object = Say("a"), hook: str = "compose_nudge") -> ws.Item:
    return ws.Item(hook=hook, kind=kind, facts={}, core=core)


def ok(value: object) -> SimpleNamespace:
    return SimpleNamespace(status="ok", value=value)


class Clock:
    """A clock that moves only when a test says so (each read can add a step)."""

    def __init__(self, step: float = 0.0) -> None:
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


# ---- the tables ---------------------------------------------------------------------------------


def refused(db: Database, sql: str, params: tuple[object, ...] = ()) -> str:
    with pytest.raises(sqlite3.DatabaseError) as err:
        with db.write() as conn:
            conn.execute(sql, params)
    return str(err.value)


def test_the_four_tables_are_new_and_empty_and_append_only_by_trigger(db: Database):
    names = {r[0] for r in rows(db, "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {
        "builtin_shadow_boots",
        "builtin_shadow",
        "builtin_shadow_cases",
        "builtin_shadow_taints",
    } <= names
    for table in (
        "builtin_shadow_boots",
        "builtin_shadow",
        "builtin_shadow_cases",
        "builtin_shadow_taints",
    ):
        assert rows(db, f"SELECT count(*) FROM {table}") == [(0,)]  # noqa: S608 - fixed names
    boot = ev.start_boot(db)
    with db.write() as conn:
        conn.execute(
            "INSERT INTO builtin_shadow VALUES ('watchdog-nudge','compose_nudge','nudge','equal','2026-12-19',?,3)",
            (boot,),
        )
        conn.execute(
            "INSERT INTO builtin_shadow_cases VALUES ('c1','watchdog-nudge','h','k','differ',0,?,'2026-12-19',?,'t')",
            ("a" * 64, boot),
        )
        conn.execute(
            "INSERT INTO builtin_shadow_taints VALUES ('t1','watchdog-nudge','budget','2026-12-19',?,'t')",
            (boot,),
        )
    again = "INSERT INTO builtin_shadow VALUES ('watchdog-nudge','compose_nudge','nudge','equal','2026-12-19',?,9)"
    assert "raised, never replaced" in refused(db, again, (boot,))
    assert "only upward" in refused(db, "UPDATE builtin_shadow SET count = 2")
    assert "only upward" in refused(db, "UPDATE builtin_shadow SET count = 3")
    assert "only upward" in refused(db, "UPDATE builtin_shadow SET kind = 'x', count = 9")
    assert "nothing is deleted" in refused(db, "DELETE FROM builtin_shadow")
    assert "never changed" in refused(db, "UPDATE builtin_shadow_cases SET slow = 1")
    assert "nothing is deleted" in refused(db, "DELETE FROM builtin_shadow_cases")
    assert "never changed" in refused(db, "UPDATE builtin_shadow_taints SET reason = 'budget'")
    assert "nothing is deleted" in refused(db, "DELETE FROM builtin_shadow_taints")
    assert "nothing is deleted" in refused(db, "DELETE FROM builtin_shadow_boots")


def test_a_replace_cannot_rewrite_a_case_or_lower_a_count(db: Database):
    boot = ev.start_boot(db)
    with db.write() as conn:
        conn.execute(
            "INSERT INTO builtin_shadow_cases VALUES ('c1','watchdog-nudge','h','k','differ',0,?,'2026-12-19',?,'t')",
            ("a" * 64, boot),
        )
    again = "INSERT OR REPLACE INTO builtin_shadow_cases VALUES ('c1','watchdog-nudge','h','k','error',0,?,'2026-12-19',?,'t')"
    assert "already exists" in refused(db, again, ("b" * 64, boot))
    assert rows(db, "SELECT outcome FROM builtin_shadow_cases") == [("differ",)]


def test_a_boot_is_stopped_once_and_an_explicit_id_cannot_repeat(db: Database):
    boot = ev.start_boot(db)
    assert "already exists" in refused(
        db, "INSERT INTO builtin_shadow_boots (boot_id, started_at) VALUES (?, 't')", (boot,)
    )
    assert "set once" in refused(
        db, "UPDATE builtin_shadow_boots SET accounted_at = 't'"
    )  # not before a stop
    with db.write() as conn:
        conn.execute("UPDATE builtin_shadow_boots SET stopped_at = 't1'")
    assert "set once" in refused(db, "UPDATE builtin_shadow_boots SET stopped_at = 't2'")
    assert "set once" in refused(db, "UPDATE builtin_shadow_boots SET started_at = 'x'")
    assert ev.start_boot(db) == boot + 1  # monotonic, assigned by the database


def test_the_columns_hold_only_fixed_words(db: Database):
    boot = ev.start_boot(db)
    base = "INSERT INTO builtin_shadow_taints VALUES ('t','watchdog-nudge',{reason},'2026-12-19',?,'t')"
    assert "CHECK" in refused(db, base.format(reason="'a text of someone'"), (boot,))
    assert "CHECK" in refused(
        db,
        "INSERT INTO builtin_shadow_taints VALUES ('t','other-plugin','budget','2026-12-19',?,'t')",
        (boot,),
    )
    assert "CHECK" in refused(
        db,
        "INSERT INTO builtin_shadow_cases VALUES ('c','watchdog-nudge','h','k','equal',0,?,'2026-12-19',?,'t')",
        ("a" * 64, boot),
    )  # an equal case is only a slow one


def test_a_counter_holds_only_a_whole_number_and_never_a_text_or_a_real(db: Database):
    boot = ev.start_boot(db)
    row = "INSERT INTO builtin_shadow VALUES ('watchdog-nudge','h','k','equal','2026-12-19',?,{})"
    for bad in ("'unknown'", "1.5", "NULL", "0", "-3"):
        assert "CHECK" in refused(db, row.format(bad), (boot,)) or "NOT NULL" in refused(
            db, row.format(bad), (boot,)
        )
    with db.write() as conn:
        conn.execute(row.format("1"), (boot,))
    assert "CHECK" in refused(db, "UPDATE builtin_shadow SET count = 'unknown'")
    assert "CHECK" in refused(db, "UPDATE builtin_shadow SET count = count + 9223372036854775807")
    assert rows(db, "SELECT count, typeof(count) FROM builtin_shadow") == [(1, "integer")]


# ---- the writers ---------------------------------------------------------------------------------


def test_a_counter_is_raised_by_update_then_insert_and_a_case_is_capped(db: Database):
    boot = ev.start_boot(db)
    with write_tx(db) as tx:
        for _ in range(3):
            ev.raise_counter(tx, boot, "watchdog-nudge", "compose_nudge", "nudge", "equal")
        ev.raise_counter(tx, boot, "watchdog-nudge", "compose_nudge", "nudge", "differ", 2)
    assert rows(db, "SELECT outcome, count FROM builtin_shadow ORDER BY outcome") == [
        ("differ", 2),
        ("equal", 3),
    ]
    one = ev.Result("watchdog-nudge", "compose_nudge", "nudge", "differ", "d" * 64)
    with write_tx(db) as tx:
        written = [ev.add_case(tx, boot, one) for _ in range(ev.CASES_PER_KEY + 5)]
    assert written.count(True) == ev.CASES_PER_KEY
    assert ev.word("Not a word!") == "other" and ev.word("on_planned_scan") == "on_planned_scan"


def test_a_batch_that_fails_is_rolled_back_whole(db: Database):
    boot = ev.start_boot(db)
    bad = ev.Result(
        "watchdog-nudge", "h", "k", "differ", "short"
    )  # a digest of the wrong length: the CHECK refuses
    with pytest.raises(sqlite3.DatabaseError):
        ev.record_batch(db, boot, [ev.Result("watchdog-nudge", "h", "k", "equal"), bad])
    assert rows(db, "SELECT count(*) FROM builtin_shadow") == [(0,)]


# ---- the comparison ------------------------------------------------------------------------------


def test_the_comparison_is_canonical_and_never_raises():
    assert (
        ws.compare(Say("a", ("x", "y")), ok(Say("a", ["x", "y"])))[0] == "equal"
    )  # a list is a tuple
    outcome, digest = ws.compare(Say("a"), ok(Say("b")))
    assert outcome == "differ" and len(digest) == 64
    assert ws.compare(Say("a"), SimpleNamespace(status="missing", value=None)) == ("missing", "")
    for status in ("failed", "malformed", "refused"):
        assert ws.compare(Say("a"), SimpleNamespace(status=status, value=None)) == ("error", "")
    assert ws.compare(Say("a"), ok(object())) == (
        "error",
        "",
    )  # not comparable: an error, never "differ"
    assert ws.compare(Say("a"), None) == ("error", "")
    assert ws.canonical(Say("a", ("x",))) == ws.canonical(Say("a", ["x"]))
    assert ws.canonical(Say("a")) != ws.canonical(Say("b"))


# ---- the worker ----------------------------------------------------------------------------------


def started(db: Database, evaluate: Any, **kw: Any) -> ws.Shadow:
    shadow = ws.Shadow(db, evaluate, **kw)
    shadow.start()
    return shadow


def counts(db: Database) -> dict[tuple[str, str], int]:
    return {
        (r[0], r[1]): r[2]
        for r in rows(
            db, "SELECT kind, outcome, sum(count) FROM builtin_shadow GROUP BY kind, outcome"
        )
    }


def test_every_outcome_is_counted_and_only_the_non_equal_make_a_case(db: Database):
    script = {
        "same": lambda i: ok(i.core),
        "diff": lambda i: ok(Say("other")),
        "gone": lambda i: SimpleNamespace(status="missing", value=None),
        "boom": lambda i: (_ for _ in ()).throw(RuntimeError("no")),
    }
    shadow = started(db, lambda i: script[i.kind](i))
    assert shadow.submit([item(k) for k in ("same", "same", "diff", "gone", "boom")])
    report = shadow.stop(1.0)
    assert report == ws.StopReport(worker_alive=False, skipped=0, tainted=False)
    assert counts(db) == {
        ("same", "equal"): 2,
        ("diff", "differ"): 1,
        ("gone", "missing"): 1,
        ("boom", "error"): 1,
    }
    assert sorted(r[0] for r in rows(db, "SELECT outcome FROM builtin_shadow_cases")) == ["differ"]
    assert rows(db, "SELECT stopped_at IS NOT NULL FROM builtin_shadow_boots") == [
        (1,)
    ]  # a clean stop


def test_the_budget_skips_what_it_did_not_reach_and_taints_the_batch(db: Database):
    clock = Clock(step=0.1)  # every read moves 0.1 s: the second question starts past the budget
    shadow = started(db, lambda i: ok(i.core), clock=clock, slow_s=10.0)
    shadow.submit([item(str(n)) for n in range(6)])
    report = shadow.stop(1.0)
    got = rows(
        db, "SELECT outcome, sum(count) FROM builtin_shadow GROUP BY outcome ORDER BY outcome"
    )
    assert got == [("equal", 1), ("skipped", 5)]
    assert rows(db, "SELECT reason FROM builtin_shadow_taints") == [("budget",)]
    # a taint flushed before the stop still counts: the report says so and the boot is not clean
    assert report.tainted
    assert rows(db, "SELECT stopped_at IS NULL FROM builtin_shadow_boots") == [(1,)]


def test_a_slow_answer_is_flagged_even_when_equal(db: Database):
    clock = Clock(step=0.06)
    shadow = started(db, lambda i: ok(i.core), clock=clock, budget_s=10.0)
    shadow.submit([item("slow")])
    shadow.stop(1.0)
    assert rows(db, "SELECT outcome, slow FROM builtin_shadow_cases") == [("equal", 1)]


def reasons(shadow: ws.Shadow) -> set[str]:
    return {reason for reason, _ in shadow._taints}


def test_a_busy_process_lock_is_a_taint_and_never_a_retry(db: Database):
    shadow = started(db, lambda i: ok(i.core))
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with db.lock:
            held.set()
            release.wait(2)

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(2)
    shadow._flush([ev.Result("watchdog-nudge", "h", "k", "equal")])  # not free: lost, tainted
    release.set()
    holder.join(2)
    assert rows(db, "SELECT count(*) FROM builtin_shadow") == [(0,)]
    assert reasons(shadow) == {"write_busy"}
    report = shadow.stop(1.0)  # the next write that gets through carries the taint
    assert rows(db, "SELECT reason FROM builtin_shadow_taints") == [("write_busy",)]
    assert report.tainted


def test_a_failed_write_is_a_taint_kept_for_the_next_one(
    db: Database, monkeypatch: pytest.MonkeyPatch
):
    shadow = started(db, lambda i: ok(i.core))
    real = ev.record_batch
    calls: list[int] = []

    def flaky(*a: Any, **k: Any) -> None:
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        real(*a, **k)

    monkeypatch.setattr(ev, "record_batch", flaky)
    shadow._flush([ev.Result("watchdog-nudge", "h", "k", "equal")])
    assert len(calls) == 1 and reasons(shadow) == {"write_failed"}  # one try, no loop
    shadow.stop(1.0)
    assert rows(db, "SELECT reason FROM builtin_shadow_taints") == [("write_failed",)]


def test_a_failed_final_write_is_reported_and_the_boot_is_not_marked_clean(
    db: Database, monkeypatch: pytest.MonkeyPatch
):
    shadow = started(db, lambda i: ok(i.core))
    assert shadow.submit([item("a")])

    def refuse(*a: Any, **k: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(ev, "record_batch", refuse)
    report = shadow.stop(1.0)
    assert not report.worker_alive and report.tainted  # built AFTER the final write failed
    assert rows(db, "SELECT stopped_at IS NULL FROM builtin_shadow_boots") == [(1,)]


class Blocked:
    """An `evaluate` that blocks on an Event (never a sleep) and keeps what it was asked."""

    def __init__(self) -> None:
        self.entered, self.release = threading.Event(), threading.Event()
        self.seen: list[ws.Item] = []

    def __call__(self, i: ws.Item) -> Any:
        self.seen.append(i)
        self.entered.set()
        self.release.wait(5)
        return ok(i.core)


def test_a_hung_built_in_never_blocks_the_stop_and_nobody_writes_for_it(db: Database):
    hang = Blocked()
    shadow = started(db, hang, queue_max=4)
    shadow.submit([item("a")])
    assert hang.entered.wait(2)  # the worker is inside the built-in
    shadow.submit([item("b"), item("c")])  # still queued behind it
    thread = shadow._thread
    assert thread is not None
    report = shadow.stop(0.01)  # the ONE deadline
    assert report.worker_alive and report.skipped == 2 and report.tainted
    assert not shadow.submit([item("d")])  # admission is closed: nothing is stranded
    assert rows(db, "SELECT count(*) FROM builtin_shadow_taints") == [(0,)]  # the caller wrote none
    hang.release.set()
    thread.join(2)
    assert not thread.is_alive()
    # an abandoned worker that wakes up writes nothing, and the boot is not clean
    assert rows(db, "SELECT count(*) FROM builtin_shadow") == [(0,)]
    assert rows(db, "SELECT count(*) FROM builtin_shadow_taints") == [(0,)]
    assert rows(db, "SELECT stopped_at IS NULL FROM builtin_shadow_boots") == [(1,)]


def test_the_worker_ends_on_the_stop_even_with_a_full_queue_and_no_sentinel(db: Database):
    hang = Blocked()
    shadow = started(db, hang, queue_max=1)
    shadow.submit([item("a")])
    assert hang.entered.wait(2)
    assert shadow.submit([item("b")])  # the queue is full now
    assert not shadow.submit([item("c")])
    hang.release.set()
    report = shadow.stop(2.0)
    assert not report.worker_alive  # it left through the flag, with nothing to steal
    assert report.tainted  # c was dropped
    idle = started(db, lambda i: ok(i.core))
    assert not idle.stop(2.0).worker_alive  # an idle worker is woken by the stop


def test_what_waits_to_be_written_stays_bounded_whatever_is_dropped(db: Database):
    hang = Blocked()
    shadow = started(db, hang, queue_max=1)
    shadow.submit([item("first")])
    assert hang.entered.wait(2)
    shadow.submit([item("second")])  # the queue is full from here on
    for n in range(300):
        assert not shadow.submit([item(f"k{n}"), item(f"k{n}")])
    assert len(shadow._lost) <= ws.KEYS_MAX + 1 and sum(shadow._lost.values()) == 600
    assert len(shadow._taints) == 1  # one (reason, day), not one per drop
    for n in range(200):
        shadow._say(item(f"w{n}"), "differ")
    assert len(shadow._said) <= ws.SAID_MAX
    hang.release.set()
    shadow.stop(2.0)


def test_a_shadow_is_single_use_and_a_surviving_worker_cannot_meet_a_later_one(db: Database):
    hang = Blocked()
    shadow = started(db, hang)
    shadow.submit([item("a")])
    assert hang.entered.wait(2)
    with pytest.raises(RuntimeError):
        shadow.start()  # a second start of the same object
    report = shadow.stop(0.01)
    assert report.worker_alive
    with pytest.raises(RuntimeError):
        shadow.start()  # nor after the stop
    later = started(db, lambda i: ok(i.core))  # a new one has its own queue, state and boot
    later.submit([item("new")])
    thread = shadow._thread
    assert thread is not None
    hang.release.set()
    thread.join(2)
    later.stop(2.0)
    assert counts(db) == {("new", "equal"): 1}  # nothing of the old worker reached the new boot
    boots = rows(db, "SELECT boot_id, stopped_at IS NULL FROM builtin_shadow_boots ORDER BY 1")
    assert boots == [(1, 1), (2, 0)]


def test_a_comparison_is_dated_by_the_day_it_was_made_not_the_day_it_was_written(db: Database):
    day = ["2026-12-19"]
    hang = Blocked()
    shadow = started(db, hang, today=lambda: day[0], queue_max=1)
    shadow.submit([item("a")])  # asked on the 19th
    assert hang.entered.wait(2)
    shadow.submit([item("b")])
    day[0] = "2026-12-20"  # midnight passes while the worker is inside the built-in
    assert not shadow.submit([item("c")])  # dropped on the 20th
    hang.release.set()
    shadow.stop(2.0)
    got = rows(db, "SELECT kind, outcome, day FROM builtin_shadow ORDER BY kind")
    assert ("a", "equal", "2026-12-19") in got
    assert ("c", "skipped", "2026-12-20") in got
    assert {d for r, d in {(r, d) for r, d in shadow._taints}} <= {"2026-12-20"}  # the drop's day
    assert {r[0] for r in rows(db, "SELECT day FROM builtin_shadow_taints")} == {"2026-12-20"}


def test_the_facts_are_a_snapshot_taken_when_they_are_submitted(db: Database):
    seen = Blocked()
    shadow = started(db, seen)
    facts = {"batch": [1, 2], "who": {"name": "x"}}
    assert shadow.submit([ws.Item("compose_nudge", "n", facts, Say("a"))])
    assert seen.entered.wait(2)
    facts["batch"].append(3)  # the caller reuses its dict after the submission
    facts["who"]["name"] = "changed"
    seen.release.set()
    shadow.stop(2.0)
    (asked,) = seen.seen
    assert asked.facts["batch"] == (1, 2) and asked.facts["who"]["name"] == "x"
    with pytest.raises(TypeError):
        asked.facts["new"] = 1  # type: ignore[index]
    # a thing that can still change is refused, counted and tainted: never asked
    again = started(db, lambda i: ok(i.core))
    assert not again.submit([ws.Item("compose_nudge", "bad", {"o": object()}, Say("a"))])
    again.stop(2.0)
    assert counts(db)[("bad", "skipped")] == 1
    assert rows(db, "SELECT reason FROM builtin_shadow_taints") == [("worker_failed",)]


def test_a_full_queue_drops_a_list_and_counts_it(db: Database):
    hang = Blocked()
    shadow = started(db, hang, queue_max=1)
    shadow.submit([item("a")])
    assert hang.entered.wait(2)
    assert shadow.submit([item("b")])  # fills the queue
    assert not shadow.submit([item("c"), item("d")])  # full: not queued
    assert reasons(shadow) == {"queue_full"} and sum(shadow._lost.values()) == 2
    hang.release.set()
    shadow.stop(1.0)
    assert counts(db)[("c", "skipped")] == 1 and counts(db)[("d", "skipped")] == 1


def test_a_really_held_sqlite_write_lock_stops_neither_the_tick_nor_the_stop(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
):
    """The SQLite wait is the worker's alone: a second connection to an in-memory database (a
    shared-cache URI, never a file) holds the write lock for real. The retry's own sleep (0.1 s in
    `Database.write`) is replaced by a wait on an Event the test releases, so the worker stays
    inside the retry exactly as long as the test wants and ends at once after."""
    gate = threading.Event()
    monkeypatch.setattr(
        "crewhub_loops.db.connection.time", SimpleNamespace(sleep=lambda _s: gate.wait(5))
    )
    uri = f"file:shadow{uuid.uuid4().hex}?mode=memory&cache=shared"
    real = sqlite3.connect
    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", lambda *a, **k: real(*a, uri=True, **k))
        database = Database(uri)
    migrated(database)
    holder = real(uri, uri=True, isolation_level=None)
    shadow = started(database, lambda i: ok(i.core))
    thread = shadow._thread
    assert thread is not None

    def cleanup() -> None:
        gate.set()  # the retries go on: the held lock still fails every try, the worker ends
        holder.execute("ROLLBACK")
        thread.join(3)
        holder.close()
        database.close()

    request.addfinalizer(cleanup)
    holder.execute("BEGIN IMMEDIATE")  # the REAL SQLite write lock, held by another connection
    assert shadow.submit([item("a")])  # the worker asks, then its write meets the held lock
    for _ in range(100_000):  # until the worker holds the process lock inside that write
        if not database.lock.acquire(blocking=False):
            break
        database.lock.release()
        time.sleep(0)
    else:
        pytest.fail("the worker never reached its write")
    assert shadow.submit([item("b")])  # the tick's side: no wait, though a write is stuck
    began = time.monotonic()
    report = shadow.stop(0.02)  # the ONE deadline, with the worker inside SQLite's wait
    assert time.monotonic() - began < 2.0  # it came back at its deadline, not with the worker
    assert report.worker_alive and report.skipped == 1 and report.tainted


def test_a_shadow_that_was_never_started_asks_nobody_and_writes_nothing(db: Database):
    asked: list[int] = []
    shadow = ws.Shadow(db, lambda i: asked.append(1))
    assert not shadow.submit([item()])
    assert shadow.stop() == ws.StopReport()
    assert not asked and rows(db, "SELECT count(*) FROM builtin_shadow_boots") == [(0,)]


def test_the_kill_switch_is_off_by_default_and_read_as_a_setting():
    assert Settings().watchdog_shadow == "off"
    assert Settings(watchdog_shadow="on").watchdog_shadow == "on"


def test_nothing_in_src_uses_the_shadow_yet():
    """Dormant: no other module of src names the shadow or its writers (W3e-2 wires the call sites)."""
    own = {"watchdog_shadow.py", "shadow_evidence.py"}
    named = [
        path.name
        for path in SRC.rglob("*.py")
        if path.name not in own
        and re.search(
            r"^\s*(from|import) .*(watchdog_shadow|shadow_evidence)", path.read_text(), re.M
        )
    ]
    assert named == []
