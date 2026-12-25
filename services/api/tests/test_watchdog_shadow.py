"""CL-859 W3e: the evidence tables, their writers, the shadow's worker and its observation.

In memory: a database of its own per test, a fake clock, an injected `evaluate`, Events instead of sleeps. The one
real thread is the worker, and every test that starts it also stops it."""

import hashlib
import re
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import shadow_evidence as ev
from crewhub_loops.domain import watchdog_shadow as ws
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.hooks.nudge_views import Allow, Deny, Eligibility, EligibleItem
from crewhub_loops.settings import Settings
from crewhub_loops.watchdog import shadow_setup
from repo_files import files_in
from world_db import migrated, on_conn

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


def item(kind: str = "nudge", core: object = Allow(), hook: str = "compose_nudge") -> ws.Item:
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


def test_an_unreadable_status_is_a_comparison_error_without_a_digest():
    class Unreadable:
        @property
        def status(self) -> str:
            raise RuntimeError("unavailable")

    assert ws.compare(Say("x"), Unreadable()) == ("error", "")


def test_the_case_digest_records_the_bytes_that_actually_differed():
    class ChangingList(list[str]):
        def __iter__(self) -> Iterator[str]:
            yield from super().__iter__()
            self.clear()  # another read of this answer would now match core

    answer = ChangingList(["member"])
    expected = hashlib.sha256(b'[]\0["member"]').hexdigest()
    assert ws.compare((), ok(answer)) == ("differ", expected)
    assert ws.compare((), ok(answer)) == ("equal", ws.digest((), ()))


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
        "diff": lambda i: ok(Deny(reason="other")),
        "gone": lambda i: SimpleNamespace(status="missing", value=None),
        "boom": lambda i: (_ for _ in ()).throw(RuntimeError("no")),
    }
    shadow = started(db, lambda i: script[i.kind](i))
    assert shadow.submit([item(k) for k in ("same", "same", "diff", "gone", "boom")])
    report = shadow.stop(1.0)
    # a `missing` and an `error` are counted AND the boot is not a clean one (never `stopped`)
    assert report == ws.StopReport(ran=True, worker_alive=False, skipped=0, tainted=True)
    assert counts(db) == {
        ("same", "equal"): 2,
        ("diff", "differ"): 1,
        ("gone", "missing"): 1,
        ("boom", "error"): 1,
    }
    assert sorted(r[0] for r in rows(db, "SELECT outcome FROM builtin_shadow_cases")) == ["differ"]
    assert rows(db, "SELECT stopped_at IS NULL FROM builtin_shadow_boots") == [(1,)]
    assert rows(db, "SELECT reason FROM builtin_shadow_taints") == [("worker_failed",)]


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


def test_the_worker_waits_for_a_busy_database_and_holds_nobody_up(db: Database):
    class Seen:  # the lock of the database; it says when the worker did not get it
        def __init__(self, real: Any) -> None:
            self.real, self.busy = real, threading.Event()

        def acquire(self, *a: Any, **k: Any) -> bool:
            got: bool = self.real.acquire(*a, **k)
            if not got:
                self.busy.set()
            return got

        def __getattr__(self, name: str) -> Any:
            return getattr(self.real, name)

        def __enter__(self) -> object:
            return self.real.__enter__()

        def __exit__(self, *exc: object) -> None:
            self.real.__exit__(*exc)

    shadow = started(db, lambda i: ok("another answer"))
    seen = db.lock = Seen(db.lock)  # type: ignore[assignment]
    with db.lock:  # the watchdog goes on with its round
        assert shadow.submit([item("a")])
        assert seen.busy.wait(2)
        assert shadow._snapshot() is not None  # its own lock is free: it waits with empty hands
        assert shadow.submit([item("b")])
    assert not shadow.stop(2.0).tainted
    assert counts(db) == {("a", "differ"): 1, ("b", "differ"): 1}
    assert rows(db, "SELECT count(*) FROM builtin_shadow_cases") == [(2,)]
    assert rows(db, "SELECT stopped_at IS NULL FROM builtin_shadow_boots") == [(0,)]


def test_a_busy_process_lock_is_a_taint_and_never_a_retry(
    db: Database, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(ws, "BUSY_WAIT_S", 0.01)  # it stays busy for longer than that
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
    day = [0]
    hang = Blocked()
    shadow = started(db, hang, queue_max=1, today=lambda: f"d{day[0]:04d}")
    shadow.submit([item("first")])
    assert hang.entered.wait(2)
    shadow.submit([item("second")])  # the queue is full from here on
    for _ in range(300):  # one hook, one kind, and a NEW DAY every time
        day[0] += 1
        assert not shadow.submit([item("same")])
    assert len(shadow._lost) <= ws.PENDING_MAX + 1 and sum(shadow._lost.values()) == 300
    assert len(shadow._taints) <= ws.TAINTS_MAX
    assert not shadow._healthy  # for good: this boot can never be marked clean
    assert ("other", "other") == next(k[:2] for k in shadow._lost if k[0] == "other")
    for n in range(200):
        shadow._say(item(f"w{n}"), "differ")
    assert len(shadow._said) <= ws.SAID_MAX
    hang.release.set()
    shadow.stop(2.0)


def test_a_tick_list_is_cut_at_its_bound(db: Database):
    hang = Blocked()
    shadow = started(db, hang)
    assert shadow.submit([item("first")])
    assert hang.entered.wait(2)
    assert shadow.submit([item(f"k{n}") for n in range(ws.ITEMS_MAX + 7)])
    assert len(shadow._pending[0]) == ws.ITEMS_MAX and sum(shadow._lost.values()) == 7
    hang.release.set()
    shadow.stop(2.0)


def test_grouping_does_not_displace_a_planned_comparison_from_a_full_tick(db: Database):
    shadow = ws.Shadow(db, lambda i: ok(i.core), clock=Clock())
    shadow._state = "running"  # submit and evaluate synchronously, without a worker
    observations = [item("nudge", hook="on_observation")] * (ws.ITEMS_MAX - 1)
    batch = [
        *observations,
        item("group_stall"),
        item("group_attention"),
        item("group_unanswered"),
        item("planned_idle", hook="on_planned_scan"),
        item("group_planned_agent"),
        item("group_planned_coordinator"),
    ]
    assert shadow.submit(batch)
    assert shadow._healthy and not shadow._lost
    results = shadow._ask(shadow._pending[0])
    assert [(r.hook, r.kind, r.outcome) for r in results] == [
        (i.hook, i.kind, "equal") for i in batch
    ]


def test_only_one_question_per_grouping_kind_has_a_reserved_place(db: Database):
    shadow = ws.Shadow(db, lambda i: ok(i.core), clock=Clock(), today=lambda: "2026-12-21")
    shadow._state = "running"
    ordinary = [item("nudge", hook="on_observation")] * ws.ITEMS_MAX
    group = item("group_stall")
    assert shadow.submit(
        [
            group,
            group,
            *ordinary,
            item("stall"),
            item("group_alert"),
            item("group_attention", hook="delivery_check"),
            item("group_attention"),
        ]
    )
    assert shadow._pending[0] == (group, *ordinary, item("group_attention"))
    assert not shadow._healthy
    assert shadow._lost == {
        ("compose_nudge", "group_stall", "2026-12-21"): 1,
        ("compose_nudge", "stall", "2026-12-21"): 1,
        ("compose_nudge", "group_alert", "2026-12-21"): 1,
        ("delivery_check", "group_attention", "2026-12-21"): 1,
    }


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


def test_a_comparison_is_dated_by_the_day_it_starts_not_the_day_it_was_submitted(db: Database):
    day = ["2026-12-19"]
    hang = Blocked()
    shadow = started(db, hang, today=lambda: day[0], queue_max=2)
    shadow.submit([item("a")])  # asked on the 19th
    assert hang.entered.wait(2)
    shadow.submit([item("b")])  # queued on the 19th, waits behind a
    day[0] = "2026-12-20"  # midnight passes while the worker is inside the built-in
    assert shadow.submit([item("c")])
    assert not shadow.submit([item("d")])  # dropped on the 20th
    hang.release.set()
    shadow.stop(2.0)
    got = set(rows(db, "SELECT kind, outcome, day FROM builtin_shadow"))
    assert ("a", "equal", "2026-12-19") in got  # started on the 19th
    assert ("b", "equal", "2026-12-20") in got  # queued on the 19th, asked on the 20th
    assert ("c", "equal", "2026-12-20") in got
    assert ("d", "skipped", "2026-12-20") in got
    assert {r[0] for r in rows(db, "SELECT day FROM builtin_shadow_taints")} == {"2026-12-20"}


def test_the_facts_are_a_snapshot_taken_when_they_are_submitted(db: Database):
    seen = Blocked()
    shadow = started(db, seen)
    facts = {"batch": [1, 2], "who": {"name": "x"}}
    assert shadow.submit([ws.Item("compose_nudge", "n", facts, Allow())])
    assert seen.entered.wait(2)
    facts["batch"].append(3)  # the caller reuses its dict after the submission
    facts["who"]["name"] = "changed"
    seen.release.set()
    shadow.stop(2.0)
    (asked,) = seen.seen
    assert asked.facts["batch"] == (1, 2) and asked.facts["who"]["name"] == "x"
    with pytest.raises(TypeError):
        asked.facts["new"] = 1  # type: ignore[index]


def test_what_cannot_be_snapshotted_is_a_counted_refusal_and_never_an_exception(db: Database):
    loop: list[Any] = []
    loop.append(loop)
    deep: Any = []
    for _ in range(500):
        deep = [deep]
    bad = {
        "object": {"o": object()},
        "cycle": {"c": loop},
        "keys": {1: "a", "1": "b"},  # two keys that would become one
        "deep": {"d": deep},
        "a text-only class": {"s": Say("a")},  # a dataclass that is not one of the hooks' views
    }
    shadow = started(db, lambda i: ok(i.core))
    for kind, facts in bad.items():
        assert not shadow.submit([ws.Item("compose_nudge", kind.split()[0], facts, Allow())])
    assert not shadow.submit([ws.Item("compose_nudge", "core", {}, Say("not a view"))])
    assert not shadow.submit([ws.Item("compose_nudge", "field", {}, Deny(reason=["x"]))])  # type: ignore[arg-type]
    shadow.stop(2.0)
    assert sum(counts(db).values()) == 7
    assert {k[1] for k in counts(db)} == {"skipped"}
    assert rows(db, "SELECT reason FROM builtin_shadow_taints") == [("worker_failed",)]
    view = Deny(reason="r")
    assert ws.freeze(view) is view  # a valid view is kept as it is: no constructor runs


def test_a_frozen_view_cannot_retain_a_mutable_field_in_the_queue(db: Database):
    shadow = ws.Shadow(db, lambda i: ok(i.core))
    shadow._state = "running"  # inspect admission synchronously
    source = {"name": "before"}
    bad: list[Any] = [source, {"name"}, MappingProxyType(source), (source,), ({"name"},)]
    for field in bad:
        view = Deny(reason=field)
        assert not shadow.submit([ws.Item("delivery_check", "bad", {"view": view}, Allow())])
        assert not shadow.submit([item(core=view)])
    assert not shadow._pending
    assert sum(shadow._lost.values()) == 2 * len(bad)
    assert reasons(shadow) == {"worker_failed"}


def test_the_snapshot_keeps_immutable_views_and_copies_plain_containers():
    first = EligibleItem(ticket_key="A", level="agent")
    second = EligibleItem(ticket_key="B", level="coordinator")
    view = Eligibility(items=(first, second, first))
    names = {"before"}
    source = {"names": names}
    frozen = ws.freeze_item(ws.Item("on_planned_scan", "planned", {"data": [source]}, view))
    names.clear()
    source.clear()
    assert frozen.facts["data"][0]["names"] == frozenset({"before"})
    assert frozen.core is view and view.items == (first, second, first)


def test_retained_view_fields_still_observe_snapshot_limits():
    view = Eligibility(items=(EligibleItem(ticket_key="A", level="agent"),))
    # Three nested objects count toward the limit. The strings at the leaves do not.
    assert ws.freeze(view, depth=ws.DEPTH_MAX - 3) is view
    with pytest.raises(ws.Refused):
        ws.freeze(view, depth=ws.DEPTH_MAX - 2)
    for field in (float("nan"), (Say("foreign view"),)):
        with pytest.raises(ws.Refused):
            ws.freeze(Deny(reason=field))  # type: ignore[arg-type]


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


class HeldWorld:
    """A REAL SQLite write lock held by a second connection to an in-memory database (a shared-cache
    URI, never a file). `Database.write`'s retry sleep (0.1 s, twice) is replaced by a wait on an
    Event: the sleep is also the SIGNAL that an attempt really failed on the held lock, and the
    worker stays inside the retry exactly until the test lets it go."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
        self.failed, self.gate = threading.Event(), threading.Event()

        def sleep(_s: float) -> None:
            self.failed.set()  # an attempt met the held lock
            self.gate.wait(5)

        monkeypatch.setattr("crewhub_loops.db.connection.time", SimpleNamespace(sleep=sleep))
        uri = f"file:shadow{uuid.uuid4().hex}?mode=memory&cache=shared"
        real = sqlite3.connect
        with monkeypatch.context() as patch:
            patch.setattr(sqlite3, "connect", lambda *a, **k: real(*a, uri=True, **k))
            self.db = Database(uri)
        migrated(self.db)
        self.holder = real(uri, uri=True, isolation_level=None)
        self.held = False
        self.thread: threading.Thread | None = None
        request.addfinalizer(self.close)

    def hold(self) -> None:
        self.holder.execute("BEGIN IMMEDIATE")
        self.held = True

    def release(self) -> None:
        """The lock goes first, THEN the worker's retry goes on: its next attempt gets in."""
        if self.held:
            self.holder.execute("ROLLBACK")
            self.held = False
        self.gate.set()
        if self.thread is not None:
            self.thread.join(3)

    def close(self) -> None:
        self.release()
        self.holder.close()
        self.db.close()


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> HeldWorld:
    return HeldWorld(monkeypatch, request)


def test_a_really_held_sqlite_write_lock_stops_neither_the_tick_nor_the_stop(held: HeldWorld):
    shadow = started(held.db, lambda i: ok(i.core))
    held.thread = shadow._thread
    held.hold()
    assert shadow.submit([item("a")])  # the worker asks, then its write meets the held lock
    assert held.failed.wait(2)  # an attempt of the worker really failed on the held lock
    began = time.monotonic()
    assert shadow.submit([item("b")])  # the tick's side: no wait, though a write is stuck
    assert time.monotonic() - began < 0.25
    began = time.monotonic()
    report = shadow.stop(0.02)  # the ONE deadline, with the worker inside SQLite's wait
    assert time.monotonic() - began < 0.25  # not the worker's 0.2 s of retries, let alone 5 s
    assert report.worker_alive and report.skipped == 1 and report.tainted
    held.release()  # the lock goes, the worker's retry succeeds and finds itself abandoned
    assert rows(held.db, "SELECT count(*) FROM builtin_shadow") == [(0,)]
    assert rows(held.db, "SELECT count(*) FROM builtin_shadow_taints") == [(0,)]
    assert rows(held.db, "SELECT stopped_at IS NULL FROM builtin_shadow_boots") == [(1,)]


def test_an_idle_worker_abandoned_inside_its_final_write_never_marks_the_boot_clean(
    held: HeldWorld,
):
    shadow = started(held.db, lambda i: ok(i.core))  # healthy, nothing queued
    held.thread = shadow._thread
    held.hold()
    began = time.monotonic()
    report = shadow.stop(0.02)  # its final flush meets the held lock
    assert time.monotonic() - began < 0.25
    assert held.failed.wait(2) and report.worker_alive and report.tainted
    held.release()  # SQLite lock free: the late final write must find it is abandoned
    assert rows(held.db, "SELECT stopped_at IS NULL FROM builtin_shadow_boots") == [(1,)]
    assert rows(held.db, "SELECT count(*) FROM builtin_shadow_taints") == [(0,)]


def test_a_stop_that_cannot_take_the_shadows_lock_still_returns_at_its_deadline(db: Database):
    shadow = started(db, lambda i: ok(i.core), poll_s=0.005)
    taken, let_go = threading.Event(), threading.Event()

    def hold() -> None:
        with shadow._cond:
            taken.set()
            let_go.wait(3)

    holder = threading.Thread(target=hold)
    holder.start()
    assert taken.wait(2)
    began = time.monotonic()
    report = shadow.stop(0.02)
    assert time.monotonic() - began < 1.0 and report.worker_alive and report.tainted
    assert report.ran  # a running worker whose lock was not ours is `hung`, never `failed`
    let_go.set()
    holder.join(2)
    assert shadow._thread is not None
    shadow._thread.join(2)  # the abandoned worker ends once the lock is free again


def test_a_stop_that_comes_while_start_runs_closes_admission_for_good(
    db: Database, monkeypatch: pytest.MonkeyPatch
):
    entered, go = threading.Event(), threading.Event()
    real = ev.start_boot

    def slow_boot(database: Database) -> int:
        entered.set()
        go.wait(3)
        return real(database)

    monkeypatch.setattr(ev, "start_boot", slow_boot)
    before = {t for t in threading.enumerate() if t.name == "watchdog-shadow"}
    shadow = ws.Shadow(db, lambda i: ok(i.core))
    starter = threading.Thread(target=shadow.start)
    starter.start()
    assert entered.wait(2)
    assert shadow.stop(0.5) == ws.StopReport()  # the stop came first
    go.set()
    starter.join(2)
    assert shadow._thread is None and not shadow.submit([item()])  # nothing published, closed
    assert {t for t in threading.enumerate() if t.name == "watchdog-shadow"} <= before
    with pytest.raises(RuntimeError):
        shadow.start()


def test_the_unasked_rest_of_a_batch_in_hand_is_reported_skipped(db: Database):
    hang = Blocked()
    shadow = started(db, hang)
    assert shadow.submit([item(f"k{n}") for n in range(5)])
    assert hang.entered.wait(2)  # the first of five is inside the built-in
    report = shadow.stop(0.01)
    assert report.worker_alive and report.skipped == 4 and report.tainted
    hang.release.set()
    assert shadow._thread is not None
    shadow._thread.join(2)


def test_a_shadow_that_was_never_started_asks_nobody_and_writes_nothing(db: Database):
    asked: list[int] = []
    shadow = ws.Shadow(db, lambda i: asked.append(1))
    assert not shadow.submit([item()])
    assert shadow.stop() == ws.StopReport()
    assert not asked and rows(db, "SELECT count(*) FROM builtin_shadow_boots") == [(0,)]


def test_the_kill_switch_is_off_by_default_and_read_as_a_setting():
    assert Settings().watchdog_shadow == "off"
    assert Settings(watchdog_shadow="on").watchdog_shadow == "on"


def test_only_the_wiring_modules_name_the_shadow():
    """Where the shadow is named in src (W3e-2a): the runner (the hand-off) and the setup the
    lifespan calls; the tick only appends plain values to a list and names neither."""
    own = {"watchdog_shadow.py", "shadow_evidence.py"}
    wired = {"runner.py", "shadow_setup.py"}
    named = {
        path.name
        for path in files_in(SRC)
        if path.name not in own
        and re.search(
            r"^\s*(from|import) .*(watchdog_shadow|shadow_evidence)", path.read_text(), re.M
        )
    }
    assert named <= wired, named


# -- W3e-2a: the observation call site, the normaliser and the shutdown line ---------------------

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
STAMP = "2026-12-19T11:00:00Z"


def seeded() -> Database:
    """One enabled project with an In-progress ticket and an open stalled episode on it."""
    db = Database(":memory:")
    migrated(db)
    with write_tx(db, None) as tx:
        tx.execute(
            "INSERT INTO principals (id, kind, display_name, created_at)"
            " VALUES ('lead', 'agent', 'lead', ?)",
            (STAMP,),
        )
        tx.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
            " VALUES ('pr_1', 'p', 'CL', 'P', 'lead', ?, ?)",
            (STAMP, STAMP),
        )
        tx.execute(
            "INSERT INTO project_features (project_id, key, value, revision, updated_at, updated_by)"
            " VALUES ('pr_1', 'watchdog_nudge', 'true', 1, ?, 'lead')",
            (STAMP,),
        )
        tx.execute(
            "INSERT INTO tickets (id, key, project_id, number, title, kind, status, assignee_id,"
            " created_by, created_at, updated_at, status_changed_at)"
            " VALUES ('t_1', 'CL-1', 'pr_1', 1, 'T', 'task', 'in_progress', 'lead', 'lead', ?, ?, ?)",
            (STAMP, STAMP, STAMP),
        )
        tx.execute(
            "INSERT INTO ticket_watch (ticket_id, state, detected_at, updated_at)"
            " VALUES ('t_1', 'stalled', ?, ?)",
            (STAMP, STAMP),
        )
    return db


def dump(db: Database) -> dict[str, list[tuple[Any, ...]]]:
    names = [
        r["name"]
        for r in db.query("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
        if not r["name"].startswith("sqlite_")
    ]
    out = {n: [tuple(r) for r in db.query(f'SELECT * FROM "{n}"')] for n in names}  # noqa: S608
    # the two columns that hold the wall clock of the run itself: the event's stamp and the
    # time a run took (two runs cannot share them)
    for table, column in (("events", "ts"), ("watchdog_runs", "finished_at")):
        names_ = [r["name"] for r in db.query(f"PRAGMA table_info({table})")]  # noqa: S608
        at = names_.index(column)
        out[table] = [r[:at] + r[at + 1 :] for r in out[table]]
    return out


def test_identity_on_observation_a_tick_writes_the_same_with_and_without_the_shadow():
    from crewhub_loops.domain import watchdog

    # An enabled project's observation still counts when the installation only observes.
    cfg = watchdog.WatchdogConfig(mode="observe")
    sink: list[Any] = []
    plain, shadowed = seeded(), seeded()
    for db, into in ((plain, None), (shadowed, sink)):
        watchdog.tick(db, None, now=NOW, cfg=cfg, first_tick=False, sink=into)
    assert sink, "the stalled episode was asked about"
    items = shadow_setup.items_of(sink, cfg)
    for built in items:
        assert ws.freeze_item(built).core == built.core  # none is refused at the submit
    assert [(i.hook, i.project_id) for i in items] == [("on_observation", "pr_1")] * len(sink)
    assert dump(plain) == dump(shadowed)  # every table, every column


def test_tick_offers_a_held_open_stall_once_without_sending_or_changing_the_live_tick(monkeypatch):
    from crewhub_loops.domain import watchdog
    from crewhub_loops.hooks import nudge_views as v

    cfg = watchdog.WatchdogConfig(mode="nudge")
    monkeypatch.setattr(watchdog, "exclusions", lambda *args, **kwargs: {})
    monkeypatch.setattr(
        watchdog, "observe_groups", lambda *args, **kwargs: {"lead": watchdog.Group("lead")}
    )
    monkeypatch.setattr(watchdog, "open_delivery_tickets", lambda tx, ids: {"t_1"})
    plain, shadowed = seeded(), seeded()
    sink: list[Any] = []
    try:
        for db, into in ((plain, None), (shadowed, sink)):
            result = watchdog.tick(db, None, now=NOW, cfg=cfg, sink=into)
            assert result.nudged == result.escalated == 0
        assert dump(plain) == dump(shadowed)
        items = shadow_setup.items_of(sink, cfg)
        (held,) = [item for item in items if item.hook == "on_observation"]
        assert [item.kind for item in items if item.hook == "on_planned_scan"] == ["planned_idle"]
        assert (held.hook, held.kind, held.project_id) == ("on_observation", "stalled_held", "pr_1")
        assert held.facts["facts"].gate.open_delivery
        assert isinstance(held.core, v.Decline)
        # A failed conversion is still a loss of this specific evidence.
        (raw,) = [entry for entry in sink if isinstance(entry, watchdog.ShadowRaw)]
        raw.gate.clear()
        lost = []
        assert not shadow_setup.items_of([raw], cfg, lambda *pair: lost.append(pair))
        assert lost == [("on_observation", "stalled_held")]
    finally:
        plain.close()
        shadowed.close()


def test_the_normaliser_drops_only_the_listed_fields_and_everything_else_still_differs():
    from crewhub_loops.hooks import nudge_views as v
    from crewhub_loops.watchdog.shadow_setup import IGNORED_FIELDS, normalise

    assert [(c, f) for c, f, _ in IGNORED_FIELDS] == [("Decline", "reason"), ("Deny", "reason")]
    assert all(why for _, _, why in IGNORED_FIELDS)  # each carries the reason it cannot match
    core = v.Decline(reason="")
    assert ws.compare(core, ok(v.Decline(reason="mode")), normalise)[0] == "equal"
    nudge, escalate = v.Intervene(kind="nudge"), v.Intervene(kind="escalate")
    assert ws.compare(nudge, ok(escalate), normalise)[0] == "differ"
    assert ws.compare(nudge, ok(v.Decline(reason="")), normalise)[0] == "differ"
    assert ws.compare(core, ok(nudge), normalise)[0] == "differ"


def test_the_shutdown_line_ends_with_the_three_shadow_fields_and_the_old_seven_do_not_move():
    from crewhub_loops.hooks.dispatch import Dispatcher
    from crewhub_loops.hooks.registry import Registry
    from crewhub_loops.hooks.specs import SPECS

    d = Dispatcher(Registry(SPECS))
    old = d.report_line()
    assert old.endswith("; shadow: off; shadow_skipped: 0; shadow_tainted: 0")
    seven = old.removesuffix("; shadow: off; shadow_skipped: 0; shadow_tainted: 0")
    assert seven == (
        "hooks observation: calls: none; pairs: none; mismatches: none; undeclared: 0; failures: 0;"
        " errors: 0; dropped: 0"
    )
    d.shadow_report = ("hung", 4, 1)
    assert d.report_line() == seven + "; shadow: hung; shadow_skipped: 4; shadow_tainted: 1"


def finished(db: Database, boot: int) -> None:
    with write_tx(db) as tx:
        ev.stop_boot(tx, boot)


def tick_seen(db: Database, boot: int, pairs: Any, outcome: Any = "equal") -> None:
    with write_tx(db) as tx:
        for hook, kind in pairs:
            ev.raise_counter(tx, boot, "watchdog-nudge", hook, kind, outcome)


EVERY = [(h, k) for h, kinds in ev.REQUIRED_COVERAGE.items() for k in kinds]
ONE_EACH = [(h, ev.REQUIRED_COVERAGE[h][0]) for h in ev.REQUIRED_COVERAGE]


def good_boot(db: Database, pairs: Any = EVERY) -> int:
    boot = ev.start_boot(db)
    tick_seen(db, boot, pairs)
    finished(db, boot)
    return boot


class EvidenceCopy(Database):
    """The producer records the originating store as part of making an independent copy."""

    def refresh(self, db: Database) -> None:
        on_conn(db, lambda source: on_conn(self, source.backup))
        self.shadow_source = db


@pytest.fixture
def observed(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[ws.Shadow, EvidenceCopy]]:
    """One clean window and a live boot, driven synchronously. Read a frozen in-memory copy."""
    good_boot(db)
    shadow = ws.Shadow(db, lambda i: ok(i.core), clock=Clock())
    shadow._boot = ev.start_boot(db)
    shadow._state = "running"
    monkeypatch.setattr(shadow, "worker_alive", lambda: True)
    reader = EvidenceCopy(":memory:")
    try:
        reader.refresh(db)
        yield shadow, reader
    finally:
        reader.close()


def test_only_an_idle_live_worker_can_report_a_complete_window(observed, db: Database):
    shadow, reader = observed
    report = ws.observe(shadow, reader)
    assert report.ready and report.evidence == ev.window(reader, shadow._boot)
    assert not ws.observe(None, reader).ready
    assert not ws.observe(ws.Shadow(db, lambda i: ok(i.core)), reader).ready
    assert ws.observe(shadow, db).issue == "shared_reader"
    with db.reading() as own:
        assert ws.observe(shadow, own).issue == "shared_reader"
    shadow._abandoned.set()
    assert not ws.observe(shadow, reader).ready
    shadow._state = "closing"
    assert ws.observe(shadow, reader).issue == "inactive"
    assert report.ready  # a point-in-time value


def test_a_dead_worker_or_an_unknown_state_blocks(observed, monkeypatch: pytest.MonkeyPatch):
    shadow, reader = observed
    monkeypatch.setattr(shadow, "worker_alive", lambda: False)
    report = ws.observe(shadow, reader)
    assert report.worker and not report.worker.alive and not report.ready
    monkeypatch.setattr(shadow._cond, "acquire", lambda blocking: False)
    unknown = ws.observe(shadow, reader)
    assert not unknown.ready and unknown.issue == "busy"


def test_observation_blocks_from_admission_through_the_last_answer_and_flush(
    observed, monkeypatch: pytest.MonkeyPatch
):
    shadow, reader = observed
    snapshots = []
    freeze, flush = ws.freeze_item, shadow._flush

    def freezing(question):
        snapshots.append(ws.observe(shadow, reader))
        return freeze(question)

    def evaluate(question):
        snapshots.append(ws.observe(shadow, reader))
        return ok(question.core)

    def flushing(results, *, final=False):
        if not final:
            snapshots.append(ws.observe(shadow, reader))
        flush(results, final=final)
        shadow._state = "closing"  # finish the synchronous loop before it waits

    monkeypatch.setattr(ws, "freeze_item", freezing)
    monkeypatch.setattr(shadow, "_evaluate", evaluate)
    monkeypatch.setattr(shadow, "_flush", flushing)
    assert shadow.submit([item()])
    snapshots.append(ws.observe(shadow, reader))
    shadow._run()
    assert all(not report.ready for report in snapshots)
    assert [
        (r.worker.submitting, r.worker.pending_items, r.worker.batch_items) for r in snapshots
    ] == [(1, 0, 0), (0, 1, 0), (0, 0, 1), (0, 0, 1)]


def test_a_failed_write_blocks_even_when_no_further_batch_arrives(
    observed, monkeypatch: pytest.MonkeyPatch, db: Database
):
    shadow, reader = observed

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("private detail")

    with monkeypatch.context() as patch:
        patch.setattr(ev, "record_batch", fail)
        shadow._flush([ev.Result(ws.FEATURE, "compose_nudge", "stall", "differ")])
    report = ws.observe(shadow, reader)
    assert report.worker.taints == ("write_failed",) and not report.ready
    shadow._flush([])  # persist the taint, draining it from memory
    stale = ws.observe(shadow, reader)
    assert not stale.worker.taints and not stale.worker.healthy and not stale.ready
    reader.refresh(db)
    durable = ws.observe(shadow, reader)
    assert durable.evidence.failed == (("", "taint", "write_failed"),)
    assert not durable.ready


def test_pending_losses_do_not_disclose_the_question_or_free_text(observed):
    shadow, reader = observed
    shadow.lost("unlisted", "unlisted")
    shadow.taint("unlisted")  # type: ignore[arg-type]
    report = ws.observe(shadow, reader)
    assert not report.ready and report.worker.lost == 1
    assert report.worker.taints == ("worker_failed",)
    assert "unlisted" not in repr(report)


def test_an_intervening_batch_or_a_stale_reader_cannot_hide_a_difference(
    observed, monkeypatch: pytest.MonkeyPatch, db: Database
):
    shadow, reader = observed
    query = reader.query_one

    class DrainedError(Exception):
        pass

    def drained(*args):
        raise DrainedError  # stop at the empty queue without sleeping or closing admission

    def intervening(*args):
        monkeypatch.setattr(reader, "query_one", query)
        assert shadow.submit([item(kind="unlisted")])
        with pytest.raises(DrainedError):
            shadow._run()
        return query(*args)

    with monkeypatch.context() as patch:
        patch.setattr(shadow._cond, "wait", drained)
        patch.setattr(shadow, "_evaluate", lambda i: ok(Deny(reason="different")))
        patch.setattr(reader, "query_one", intervening)
        changed = ws.observe(shadow, reader)
    assert not changed.ready and changed.issue == "changed"
    assert ws.observe(shadow, reader).issue == "stale"
    reader.refresh(db)
    report = ws.observe(shadow, reader)
    assert not report.ready and report.evidence.failed == (("compose_nudge", "other", "differ"),)


def test_matching_boot_numbers_and_counts_cannot_identify_the_store(observed):
    shadow, reader = observed
    assert ws.observe(shadow, reader).ready
    # The very same rows from an unrelated store, then a reader with no provenance.
    reader.shadow_source = reader
    assert ws.observe(shadow, reader).issue == "foreign_reader"
    del reader.shadow_source
    assert ws.observe(shadow, reader).issue == "foreign_reader"


def test_a_reader_catching_up_cannot_hide_a_difference(
    observed, monkeypatch: pytest.MonkeyPatch, db: Database
):
    shadow, reader = observed
    shadow._flush([ev.Result(ws.FEATURE, "compose_nudge", "stall", "differ")])
    query = reader.query_one

    def caught_up(*args):
        reader.refresh(db)
        return query(*args)

    monkeypatch.setattr(reader, "query_one", caught_up)
    # The first read of the written count sees the new batch. A failure scan done
    # before that count would still have seen the old, all-equal window.
    report = ws.observe(shadow, reader)
    assert not report.ready and report.evidence.failed == (("compose_nudge", "stall", "differ"),)


@pytest.mark.parametrize("change", ["taint", "skip", "source"])
def test_a_changed_window_blocks_even_when_the_accepted_answer_count_matches(
    observed, monkeypatch: pytest.MonkeyPatch, db: Database, change: str
):
    shadow, reader = observed
    window = ev.window

    def moving(*args):
        result = window(*args)
        if change == "source":
            reader.shadow_source = reader
            return result
        if change == "taint":
            ev.record_batch(db, shadow._boot, [], [(ws.FEATURE, "queue_full", "2026-01-01")])
        else:
            ev.record_batch(
                db,
                shadow._boot,
                [],
                skipped=[(ws.FEATURE, "compose_nudge", "stall", "2026-01-01", 1)],
            )
        reader.refresh(db)
        return result

    monkeypatch.setattr(ev, "window", moving)
    report = ws.observe(shadow, reader)
    expected = "foreign_reader" if change == "source" else "stale"
    assert not report.ready and report.issue == expected and report.evidence is None


def test_the_report_refuses_another_boot_and_read_errors(
    observed, monkeypatch: pytest.MonkeyPatch, db: Database
):
    shadow, reader = observed
    finished(reader, shadow._boot)
    assert ws.observe(shadow, reader).issue == "stale"
    ev.start_boot(reader)
    assert ws.observe(shadow, reader).issue == "stale"

    def unreadable(*args):
        raise RuntimeError("private detail")

    reader.refresh(db)
    monkeypatch.setattr(reader, "query", unreadable)
    report = ws.observe(shadow, reader)
    assert (
        not report.ready and report.issue == "read_failed" and "private detail" not in repr(report)
    )


def test_the_window_is_a_run_of_clean_boots_that_each_compared_all_four_hooks(db: Database):
    assert ev.window(db).start_boot is None and list(ev.window(db).missing) == EVERY
    one = good_boot(db)
    assert ev.window(db).ready and ev.window(db).start_boot == one
    running = ev.start_boot(db)  # this process's own boot: it is not judged, the run stays
    assert ev.window(db, running).ready and ev.window(db, running).start_boot == one
    assert not ev.window(db).ready  # the same boot seen by a reader that does not know it is ours
    tick_seen(db, running, [("on_observation", "nudge")], "missing")
    assert not ev.window(db, running).ready  # what it already lost blocks the window now
    finished(db, running)  # it ends having compared nothing: not eligible, the window restarts
    assert ev.window(db).start_boot is None and not ev.window(db).ready
    two = good_boot(db)
    assert ev.window(db).start_boot == two and ev.window(db).ready


def test_a_running_boot_with_a_taint_or_a_differ_blocks_the_window_too(db: Database):
    good_boot(db)
    running = ev.start_boot(db)
    assert ev.window(db, running).ready
    tick_seen(db, running, [("compose_nudge", "stall")], "differ")
    got = ev.window(db, running)
    assert not got.ready and ("compose_nudge", "stall", "differ") in got.failed
    other = ev.start_boot(db)  # a second running boot id that holds only a taint
    with write_tx(db) as tx:
        ev.add_taint(tx, other, "watchdog-nudge", "budget")
    got = ev.window(db, other)
    assert not got.ready and ("", "taint", "budget") in got.failed


def test_an_unfinished_boot_that_is_not_ours_is_unclean_and_its_evidence_is_never_discarded(
    db: Database,
):
    good_boot(db)
    crashed = ev.start_boot(db)  # no stop mark: a crash, a failed start and a tainted stop look so
    tick_seen(db, crashed, EVERY)
    tick_seen(db, crashed, [("compose_nudge", "stall")], "differ")
    with write_tx(db) as tx:
        ev.add_taint(tx, crashed, "watchdog-nudge", "worker_failed")
    now = ev.window(db, ev.start_boot(db))
    assert now.start_boot is None and not now.ready  # the crashed boot ended the run
    assert ev.window(db).start_boot is None


@pytest.mark.parametrize("outcome", ["equal", "differ"])
def test_one_planned_comparison_covers_both_early_levels(db: Database, outcome: str):
    from crewhub_loops.domain import watchdog
    from test_watchdog_nudge_package import planned_pass_items

    _, sink = planned_pass_items(db, {"CL-1": 20, "CL-2": 60})
    items = shadow_setup.items_of(sink, watchdog.WatchdogConfig(mode="nudge"))
    shadow = ws.Shadow(
        db, lambda i: ok(i.core if outcome == "equal" else Say("different")), clock=Clock()
    )
    boot = ev.start_boot(db)
    ev.record_batch(db, boot, shadow._ask(items))
    assert counts(db) == {("planned_due_both", outcome): 1}
    tick_seen(db, boot, [p for p in EVERY if p[0] != "on_planned_scan" or p[1] == "planned_idle"])
    finished(db, boot)
    window = ev.window(db)
    assert not window.missing and window.ready == (outcome == "equal")
    if outcome == "differ":
        assert window.failed == (("on_planned_scan", "planned_due_both", "differ"),)


def test_unknown_planned_levels_are_one_loss_and_never_a_comparison(db: Database):
    from dataclasses import replace

    from crewhub_loops.domain import watchdog
    from test_watchdog_nudge_package import planned_pass_items

    _, (raw,) = planned_pass_items(db, {"CL-1": 20, "CL-2": 60})
    reversed_levels = replace(raw, early_kinds=("planned_early_coord", "planned_early_agent"))
    shadow = ws.Shadow(db, lambda i: ok(i.core), clock=Clock())
    # Drive loss accounting synchronously, with no worker or pending comparison.
    shadow._state = "running"
    shadow._boot = ev.start_boot(db)
    losses = []

    def lost(hook: str, kind: str) -> None:
        losses.append((hook, kind))
        shadow.lost(hook, kind)

    assert shadow_setup.items_of([reversed_levels], watchdog.WatchdogConfig(), lost) == []
    assert losses == [("on_planned_scan", "planned_unknown")]
    assert reasons(shadow) == {"worker_failed"} and not shadow._healthy
    shadow._flush([])
    assert counts(db) == {("planned_unknown", "skipped"): 1}


def test_an_unknown_planned_row_grants_no_coverage(db: Database):
    rest = [p for p in EVERY if p[0] != "on_planned_scan"]
    boot = good_boot(db, [*rest, ("on_planned_scan", "planned_unknown")])
    window = ev.window(db)
    assert window.start_boot == boot
    assert window.missing == (
        ("on_planned_scan", "planned"),
        ("on_planned_scan", "planned_idle"),
        ("on_planned_scan", "planned_early_agent"),
        ("on_planned_scan", "planned_early_coord"),
    )


def test_held_passes_and_legacy_early_counts_never_prove_a_due_notice(db: Database):
    rest = [p for p in EVERY if p[0] != "on_planned_scan"]
    good_boot(db, [*rest, ("on_planned_scan", "planned_held_coord")])
    assert ev.window(db).missing == (
        ("on_planned_scan", "planned"),
        ("on_planned_scan", "planned_idle"),
        ("on_planned_scan", "planned_early_agent"),
    )
    good_boot(db, [*rest, ("on_planned_scan", "planned_early_agent")])
    assert ev.window(db).missing == (
        ("on_planned_scan", "planned"),
        ("on_planned_scan", "planned_idle"),
    )


def test_a_window_needs_the_idle_planned_pass_as_well_as_a_planned_notice(db: Database):
    for kind in ("planned_idle", "planned_early_agent", "planned_early_coord"):
        db = Database(":memory:")
        migrated(db)
        good_boot(db, [p for p in EVERY if p != ("on_planned_scan", kind)])
        got = ev.window(db)  # every other case compared, this one never
        assert not got.ready and got.missing == (("on_planned_scan", kind),)
        good_boot(db)
        assert ev.window(db).ready


def test_the_window_carries_the_owners_limit_as_a_field(db: Database):
    assert ev.window(db).limit == ev.WINDOW_LIMIT


def test_legacy_no_action_counts_do_not_cover_an_independent_held_stall(db: Database):
    held = ("on_observation", "stalled_held")
    good_boot(db, [p for p in EVERY if p != held] + [("on_observation", "none")])
    assert ev.window(db).missing == (held,)
    assert not ev.window(db).ready
    good_boot(db, [*ONE_EACH, held])
    assert ev.window(db).ready
    running = ev.start_boot(db)
    tick_seen(db, running, [held], "differ")
    assert not ev.window(db, running).ready


def test_the_window_counts_only_a_comparison_and_lists_what_failed(db: Database):
    for outcome in ("missing", "error", "skipped"):  # none of these is a comparison
        boot = ev.start_boot(db)
        tick_seen(db, boot, EVERY, outcome)
        finished(db, boot)
        assert ev.window(db).start_boot is None and not ev.window(db).ready
    boot = ev.start_boot(db)  # two project hooks only ever `missing`, the others equal
    tick_seen(db, boot, [p for p in EVERY if p[0] in ("compose_nudge", "on_planned_scan")])
    tick_seen(
        db, boot, [p for p in EVERY if p[0] in ("on_observation", "delivery_check")], "missing"
    )
    finished(db, boot)
    assert not ev.window(db).ready  # no boot compared all four hooks
    good = good_boot(db)
    now = ev.window(db)
    assert now.start_boot == good and now.ready and now.failed == ()
    boot = ev.start_boot(db)  # a later clean boot with one `differ`: covered, but not ready
    tick_seen(db, boot, EVERY)
    tick_seen(db, boot, [("compose_nudge", "stall")], "differ")
    finished(db, boot)
    got = ev.window(db)
    assert got.missing == () and got.failed == (("compose_nudge", "stall", "differ"),)
    assert not got.ready


def test_hooks_that_were_never_live_together_never_make_a_window(db: Database):
    a = ev.start_boot(db)  # boot 1: three hooks, boot 2: the fourth, boot 3: the first three again
    tick_seen(db, a, [p for p in EVERY if p[0] != "compose_nudge"])
    finished(db, a)
    b = ev.start_boot(db)
    tick_seen(db, b, [p for p in EVERY if p[0] == "compose_nudge"])
    finished(db, b)
    c = ev.start_boot(db)
    tick_seen(db, c, [p for p in EVERY if p[0] != "compose_nudge"])
    finished(db, c)
    assert ev.window(db).start_boot is None and not ev.window(db).ready


def test_a_crashed_or_tainted_boot_restarts_the_window(db: Database):
    first = good_boot(db)
    assert ev.window(db).start_boot == first
    crashed = ev.start_boot(db)  # no clean stop mark
    tick_seen(db, crashed, EVERY)
    last = good_boot(db)
    assert ev.window(db).start_boot == last  # the crashed boot ended the run before it
    tainted = ev.start_boot(db)
    tick_seen(db, tainted, EVERY)
    with write_tx(db) as tx:
        ev.add_taint(tx, tainted, "watchdog-nudge", "budget")
        ev.stop_boot(tx, tainted)
    assert not ev.window(db).ready and ev.window(db).start_boot is None
    after = good_boot(db)
    assert ev.window(db).start_boot == after
    del crashed


def test_the_required_coverage_names_every_kind_the_views_can_carry():
    import typing

    from crewhub_loops.hooks import nudge_views as v

    hints = typing.get_type_hints(v.ComposeInput)
    lines = set(typing.get_args(hints["kind"]))
    # An alert is already about a single delivery. Every other kind has a grouping question
    # distinct from the question about its rendered line.
    assert set(ev.REQUIRED_COVERAGE["compose_nudge"]) == lines | {
        f"group_{kind}" for kind in lines - {"alert"}
    }
    observed = set(typing.get_args(typing.get_type_hints(v.ObservationFacts)["observed"]))
    # A decision of none reaches several paths, only stalled_held tests rules 8 and 9.
    constant = {"none", "resume", "onset_attention"}
    assert set(ev.REQUIRED_COVERAGE["on_observation"]) == (observed - constant) | {"stalled_held"}


# -- A5: a shadow that did not start is said so ----------------------------------------------------


def app_state(db: Database) -> tuple[Any, Any]:
    from crewhub_loops.hooks import Dispatcher, Registry
    from crewhub_loops.hooks.specs import SPECS

    dispatcher = Dispatcher(Registry(SPECS))
    dispatcher.enablement_graph = object()
    return SimpleNamespace(db=db, services={"hooks": dispatcher}, feature_states=None), dispatcher


def test_a_start_that_fails_says_false_and_the_tap_is_never_armed(
    db: Database, monkeypatch: pytest.MonkeyPatch
):
    from crewhub_loops.domain import shadow_tap

    state, dispatcher = app_state(db)
    on = Settings(watchdog_shadow="on")
    real = ev.start_boot
    monkeypatch.setattr(ev, "start_boot", lambda database: (_ for _ in ()).throw(OSError("full")))
    assert shadow_setup.make_shadow(state, on) is None  # the boot row could not be written
    assert dispatcher.shadow_report == ("failed", 0, 1)
    shadow_tap.offer(
        lambda: pytest.fail("armed for a shadow that did not start"), "compose_nudge", "stall"
    )
    monkeypatch.setattr(ev, "start_boot", real)  # and a thread that cannot start
    monkeypatch.setattr(
        threading.Thread, "start", lambda self: (_ for _ in ()).throw(RuntimeError("no thread"))
    )
    dispatcher.shadow_report = ("off", 0, 0)
    assert shadow_setup.make_shadow(state, on) is None
    assert dispatcher.shadow_report == ("failed", 0, 1)
    shadow_tap.offer(
        lambda: pytest.fail("armed for a shadow that did not start"), "compose_nudge", "stall"
    )
    assert rows(db, "SELECT reason FROM builtin_shadow_taints") == [("worker_failed",)]
    assert rows(db, "SELECT stopped_at IS NULL FROM builtin_shadow_boots") == [(1,)]


def test_the_shutdown_line_of_a_shadow_that_was_on_is_never_off_or_clean_by_default(db: Database):
    state, dispatcher = app_state(db)

    class Raises:
        def stop(self, join_s: float = 2.0) -> ws.StopReport:
            raise RuntimeError("no")

    class NeverRan:
        def stop(self, join_s: float = 2.0) -> ws.StopReport:
            return ws.StopReport()

    assert shadow_setup.end_shadow(Raises(), state) is None  # type: ignore[arg-type]
    assert dispatcher.shadow_report == ("hung", 0, 1)
    shadow_setup.end_shadow(NeverRan(), state)  # type: ignore[arg-type]
    assert dispatcher.shadow_report == ("failed", 0, 1)
    shadow = started(db, lambda i: ok(i.core))
    shadow_setup.end_shadow(shadow, state)
    assert dispatcher.shadow_report == ("stopped", 0, 0)


# -- A4: nothing the shadow cannot build goes missing without a count ------------------------------


def stopped_counts(shadow: ws.Shadow, db: Database) -> tuple[dict[Any, int], list[Any]]:
    assert not shadow.stop(2.0).worker_alive
    got = {
        (r[0], r[1], r[2]): r[3]
        for r in rows(
            db, "SELECT hook, kind, outcome, sum(count) FROM builtin_shadow GROUP BY 1,2,3"
        )
    }
    return got, rows(db, "SELECT reason FROM builtin_shadow_taints")


def test_a_line_or_notice_the_tap_could_not_build_is_counted_and_taints_but_nothing_to_ask_is_not(
    db: Database,
):
    from crewhub_loops.domain import shadow_tap
    from crewhub_loops.domain.watchdog import WatchdogConfig

    shadow = started(db, lambda i: ok(i.core))
    shadow_tap.arm(shadow_setup.tap_sink(shadow, WatchdogConfig()), shadow.lost, shadow)
    try:
        shadow_tap.offer(lambda: None, "delivery_check", "stalled")  # nothing to ask: no loss
        shadow_tap.offer(lambda: 1 / 0, "compose_nudge", "stall")  # the site could not build it
        shadow_tap.offer(
            lambda: object(), "delivery_check", "attention"
        )  # a record that is no item
    finally:
        shadow_tap.disarm(shadow)
    got, taints = stopped_counts(shadow, db)
    assert got == {
        ("compose_nudge", "stall", "skipped"): 1,
        ("on_observation", "other", "skipped"): 1,  # the unknown record: counted under `other`
    }
    assert taints == [("worker_failed",)]


def test_an_observation_that_cannot_be_collected_is_a_counted_loss_not_silence(db: Database):
    from crewhub_loops.domain import watchdog

    sink: list[Any] = []
    decision = SimpleNamespace(action="nudge")
    watchdog._shadow_observation(sink, {}, SimpleNamespace(state=None), decision, {})  # type: ignore[arg-type]
    assert sink == [watchdog.ShadowLost("on_observation", "nudge")]
    shadow = started(db, lambda i: ok(i.core))
    assert shadow_setup.items_of(sink, watchdog.WatchdogConfig(), shadow.lost) == []
    got, taints = stopped_counts(shadow, db)
    assert got == {("on_observation", "nudge", "skipped"): 1} and taints == [("worker_failed",)]


def test_a_planned_history_that_could_not_be_read_is_a_loss_and_never_an_empty_window(db: Database):
    from crewhub_loops.domain import watchdog
    from test_watchdog_nudge_package import planned_world

    planned_world(db, ("CL-1", "2026-12-19T09:00:00.000Z"))

    class Flaky:
        """The pass's own read of the window works; the shadow's copy of it fails."""

        def __init__(self, tx: Any) -> None:
            self._tx, self.reads = tx, 0

        def __getattr__(self, name: str) -> Any:
            return getattr(self._tx, name)

        def query(self, sql: str, params: Any = ()) -> Any:
            if sql == watchdog.PLANNED_LAST_SQL:
                self.reads += 1
                if self.reads == 2:
                    raise sqlite3.OperationalError("locked")
            return self._tx.query(sql, params)

    sink: list[Any] = []
    with write_tx(db, None) as tx:
        flaky = Flaky(tx)
        watchdog.planned_pass(
            flaky,  # type: ignore[arg-type]
            now=datetime(2026, 12, 19, 12, 0, tzinfo=UTC),
            cfg=watchdog.WatchdogConfig(mode="nudge"),
            nudging={"pr_1"},
            sink=sink,
        )
    assert sink == [watchdog.ShadowLost("on_planned_scan", "planned")]  # no item built on `{}`
    assert flaky.reads == 2


def test_a_summary_that_cannot_be_built_is_a_counted_loss(monkeypatch: pytest.MonkeyPatch):
    from crewhub_loops.domain import watchdog

    sink: list[Any] = []
    monkeypatch.setattr(
        watchdog.ShadowPlanned, "__init__", lambda self, **kw: (_ for _ in ()).throw(KeyError("x"))
    )
    tx = SimpleNamespace(query=lambda sql, params=(): [])  # a working stub
    watchdog._shadow_planned(  # type: ignore[arg-type]
        tx, sink, now=NOW, cfg=watchdog.WatchdogConfig(), by_agent={}, made_parts=[],
        late=[{"key": "CL-1", "since": "s"}], lead="", windows={}, nudging=set(),
    )  # fmt: skip
    assert sink == [watchdog.ShadowLost("on_planned_scan", "planned")]


# -- A7: what is offered inside a write transaction is handed over after its commit ---------------


def test_an_offer_inside_a_transaction_waits_for_the_commit_and_dies_with_anything_else(
    db: Database,
):
    from crewhub_loops.db.connection import WriteDropped, commit_guard
    from crewhub_loops.domain import shadow_tap

    handed: list[object] = []
    shadow_tap.arm(handed.append)
    try:
        held = shadow_tap.hold()
        with held, write_tx(db, None, after_commit=held.after_commit):
            shadow_tap.offer(lambda: "kept", "delivery_check", "stalled", in_tx=True)
            shadow_tap.offer(lambda: "now", "compose_nudge", "alert")  # not in a transaction
            assert handed == ["now"]  # the write lock is still held: nothing else yet
        assert handed == ["now", "kept"]
        held = shadow_tap.hold()  # a rollback by an error
        with pytest.raises(RuntimeError), held, write_tx(db, None, after_commit=held.after_commit):
            shadow_tap.offer(lambda: "never", "delivery_check", "stalled", in_tx=True)
            raise RuntimeError("rolled back")

        def drop(conn: Any) -> None:
            raise WriteDropped

        token = commit_guard.set(drop)  # a commit guard's silent drop: the block returns normally
        try:
            held = shadow_tap.hold()
            with held, write_tx(db, None, after_commit=held.after_commit):
                shadow_tap.offer(lambda: "dropped", "delivery_check", "stalled", in_tx=True)
        finally:
            commit_guard.reset(token)
        assert handed == ["now", "kept"]  # nothing committed, nothing compared
        # NO hold open: never handed over before a commit; it is a counted loss
        told: list[tuple[str, str]] = []
        shadow_tap.arm(handed.append, lambda hook, kind: told.append((hook, kind)))
        with write_tx(db, None):
            shadow_tap.offer(lambda: "early", "delivery_check", "stalled", in_tx=True)
            assert "early" not in handed
        assert told == [("delivery_check", "stalled")] and "early" not in handed
    finally:
        shadow_tap.disarm()


def test_a_hand_over_that_fails_after_the_commit_is_a_counted_loss(db: Database):
    from crewhub_loops.domain import shadow_tap

    told: list[tuple[str, str]] = []

    def broken(raw: object) -> None:
        raise RuntimeError("sink")

    shadow_tap.arm(broken, lambda hook, kind: told.append((hook, kind)))
    try:
        held = shadow_tap.hold()
        with held, write_tx(db, None, after_commit=held.after_commit):
            shadow_tap.offer(lambda: "x", "delivery_check", "stalled", in_tx=True)
        assert told == [("delivery_check", "stalled")]
    finally:
        shadow_tap.disarm()


def test_with_no_shadow_the_hold_is_one_shared_object_that_changes_nothing(db: Database):
    from crewhub_loops.domain import shadow_tap

    held = shadow_tap.hold()
    assert held is shadow_tap.hold() and held.after_commit is None  # write_tx's own call
    with held, write_tx(db, None, after_commit=held.after_commit):
        pass


def test_the_taps_owner_alone_can_disarm_it():
    from crewhub_loops.domain import shadow_tap

    mine, theirs = object(), object()
    shadow_tap.arm(lambda raw: None, None, mine)
    shadow_tap.disarm(theirs)  # another shadow's stop must not blind this one
    assert shadow_tap.armed()
    shadow_tap.disarm(mine)
    assert not shadow_tap.armed()


def test_every_write_transaction_that_can_revalidate_a_delivery_hands_over_after_its_commit():
    import ast

    for name in ("deliveries.py", "delivery_kinds.py", "notification_lines.py"):
        tree = ast.parse((Path(ws.__file__).parent / name).read_text(encoding="utf-8"))
        for w in (n for n in ast.walk(tree) if isinstance(n, ast.With)):
            order = [ast.unparse(i.context_expr) for i in w.items]
            if "held" in order:  # every block that opens a hold: the hold comes FIRST and its
                at = next(  # callback is the transaction's own
                    n
                    for n, i in enumerate(w.items)
                    if ast.unparse(i.context_expr).startswith("write_tx")
                )
                assert order.index("held") < at, (name, w.lineno)
                assert "after_commit=held.after_commit" in order[at], (name, w.lineno)
    tree = ast.parse((Path(ws.__file__).parent / "deliveries.py").read_text(encoding="utf-8"))
    opened = {
        fn.name
        for fn in ast.walk(tree)
        if isinstance(fn, ast.FunctionDef)
        for w in ast.walk(fn)
        if isinstance(w, ast.With) and any(ast.unparse(i.context_expr) == "held" for i in w.items)
    }
    assert {"claim", "started", "claim_notification"} <= opened


# -- A6: the producers stop before the shadow, and a late offer is counted --------------------------


BOUNDED_SHUTDOWN = [
    "deadline = clock.workers_deadline()",
    "sweeper.cancel()",
    "file_timer.cancel()",
    "provision_work.stop()",
    "if provisioner is not None:\n    provisioner.cancel()",
    "if sharing is not None:\n    await close_sharing(clock, sharing.shutdown)",
    "recorder.stop(timeout=min(2.0, clock.for_workers()))",
    "observer.stop(timeout=min(2.0, clock.for_workers()))",
    "try:\n    await lifecycle.close(deadline=deadline)\nfinally:\n"
    "    watchdog_stopped = watchdog.close(deadline)\n"
    "    uploads_stopped = uploads.close(deadline)\n"
    "    safe = watchdog_stopped and (shadow is None or not shadow.worker_alive())"
    " and provision_work.idle() and uploads_stopped"
    " and lifecycle.workers_stopped() and (not clock.sharing_timed_out)"
    " and all((t.done() for t in state.services.get('sharing_changes', ())))",
]


def lifespan_finally() -> list[Any]:
    import ast

    import crewhub_loops.api.main as main

    tree = ast.parse(Path(main.__file__).read_text(encoding="utf-8"))
    (lifespan,) = [
        n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "lifespan"
    ]
    (final,) = [t.finalbody for t in lifespan.body if isinstance(t, ast.Try) and t.finalbody]
    return list(final)


def test_with_the_shadow_off_the_bounded_shutdown_order_is_pinned_statement_for_statement():
    import ast

    begin, unsafe, guarded = lifespan_finally()
    assert [ast.unparse(begin), ast.unparse(unsafe)] == [BOUNDED_SHUTDOWN[0], "safe = False"]
    assert isinstance(guarded, ast.Try)  # whatever fails in there, the last write still runs
    assert (
        [ast.unparse(n) for n in guarded.finalbody]
        == [
            "if counts is not None:\n    counts.stop(timeout=min(1.0, clock.for_workers()))",  # CL-853: it never raises
            "_finish_database(state.db, clock, safe=safe)",
            "last_lines(state.services, state.db)",
        ]
    )
    final = [begin, *guarded.body]
    (switched,) = [
        n for n in final if isinstance(n, ast.If) and ast.unparse(n.test) == "shadow is not None"
    ]
    assert not switched.orelse  # nothing runs on the OFF path but develop's own statements
    plain = [n for n in final if n is not switched]  # EVERY other node is compared
    assert [ast.unparse(n) for n in plain] == BOUNDED_SHUTDOWN
    # the ON path is ONE call, before the line that carries its end state
    assert [ast.unparse(n) for n in switched.body] == [
        "end_shadow(shadow, state, watchdog.close, cutoff=deadline)",
    ]
    order = [ast.unparse(n) for n in final]
    assert order.index(ast.unparse(switched)) < order.index(BOUNDED_SHUTDOWN[-1])


def test_a_shadow_worker_can_finish_between_the_stop_report_and_database_close():
    from types import SimpleNamespace

    live = True
    shadow = object.__new__(ws.Shadow)
    shadow._thread = SimpleNamespace(is_alive=lambda: live)
    assert shadow.worker_alive()
    live = False
    assert not shadow.worker_alive()


def test_the_whole_on_shutdown_is_one_deadline_and_a_producer_that_did_not_stop_taints(
    db: Database,
):
    state, dispatcher = app_state(db)
    seen: list[float] = []
    shadow = started(db, lambda i: ok(i.core))

    def stuck(deadline: float) -> bool:
        seen.append(deadline - time.monotonic())
        return False  # the watchdog's thread did not end

    shadow_setup.end_shadow(shadow, state, stuck)
    assert 0 < seen[0] <= shadow_setup.SHUTDOWN_BUDGET_S  # ONE budget, shared with the stop
    assert dispatcher.shadow_report == ("stopped", 0, 1)  # the boot is tainted: fail closed
    assert rows(db, "SELECT reason FROM builtin_shadow_taints") == [("stopped_early",)]
    clean = started(db, lambda i: ok(i.core))
    shadow_setup.end_shadow(clean, state, lambda deadline: True)
    assert dispatcher.shadow_report == ("stopped", 0, 0)


def test_the_watchdog_close_with_a_deadline_waits_no_longer_than_it_and_says_if_it_ended():
    import crewhub_loops.watchdog.runner as runner

    release = threading.Event()
    thread = threading.Thread(target=lambda: release.wait(5))
    thread.start()
    stub = SimpleNamespace(_stop=threading.Event(), _thread=thread, _fast_thread=thread)
    began = time.monotonic()
    assert runner.Watchdog.close(stub, time.monotonic() + 0.02) is False  # type: ignore[arg-type]
    assert time.monotonic() - began < 1.0
    release.set()
    thread.join(2)
    assert runner.Watchdog.close(stub, time.monotonic() + 1.0) is True  # type: ignore[arg-type]


def test_a_submit_after_the_stop_began_is_counted_and_the_tap_stays_armed_through_the_stop(
    db: Database,
):
    from crewhub_loops.domain import shadow_tap

    inside, release = threading.Event(), threading.Event()

    def slow(i: ws.Item) -> Any:
        inside.set()
        release.wait(2.0)
        return ok(i.core)

    shadow = started(db, slow)
    assert shadow.submit([item("stall")])
    assert inside.wait(2.0)
    done: list[ws.StopReport] = []
    stopper = threading.Thread(target=lambda: done.append(shadow.stop(2.0)))
    stopper.start()
    for _ in range(1_000_000):  # no sleep: look until the stop has closed admission
        if shadow._state == "closing":  # noqa: SLF001
            break
    assert shadow.submit([item("alert")]) is False  # the producer was later than the stop
    release.set()
    stopper.join(2.0)
    assert done and not done[0].worker_alive
    assert counts(db) == {("stall", "equal"): 1, ("alert", "skipped"): 1}
    assert rows(db, "SELECT reason FROM builtin_shadow_taints") == [("stopped_early",)]

    seen: list[bool] = []

    class Spy:
        def stop(self, join_s: float = 2.0) -> ws.StopReport:
            seen.append(shadow_tap.armed())  # still armed while the stop runs
            return ws.StopReport(ran=True)

    state, _ = app_state(db)
    shadow_tap.arm(lambda raw: None, None, spy := Spy())
    shadow_setup.end_shadow(spy, state)  # type: ignore[arg-type]
    assert seen == [True] and not shadow_tap.armed()


def test_the_window_says_what_it_does_not_prove_in_the_owners_words():
    assert ev.WINDOW_LIMIT == (
        "the window compares the built-in's answer on the cases core offers. Of the Planned pass it"
        " proves the built-in's below-threshold test on the tickets core selects, per level, where"
        " such tickets occurred with a recipient free to be told (at most 200 per level per pass;"
        " more taints the boot); the 30 and 120 minutes, the minutes waited, the choice of tickets"
        " and the told records are core's and are not compared; the one-minute edge is met only"
        " when a 120 second tick lands on it; a recipient inside its window hides its candidates"
        " from the test. Grouping compares recipients and ordered ticket keys from multi-ticket"
        " batches before dispatch and Planned windows. It covers the partitions and attention"
        " splits encountered, with the coordinator as a role for attention and unanswered notices."
        " Stall overflow is already deferred. For open stalls in nudge mode with an unattended"
        " or blocked lane, the built-in decides independently whether to hold, nudge or escalate."
        " This covers the cases encountered before dispatch. It does not prove delivery, detection,"
        " resolution, attention on sight or idle tickets without an open episode."
    )


# -- A10: the setup that holds the dispatcher stays behind its two callers --------------------------


def test_the_setup_is_named_nowhere_but_by_two_direct_imports_of_its_wiring_functions():
    """The setup holds the dispatcher and its key. Looked at: every .py of the server, the plugins
    and the clients (the tests are the checkers, not the checked). The ONLY mention of the module is
    `from crewhub_loops.watchdog.shadow_setup import <names>` in the lifespan (end_shadow,
    make_shadow) and in the runner (items_of): not a module import, not an alias of the module, not
    a string (`importlib`), not a plugin or a client. A renamed import (`as`) still names the
    function it takes, so what is looked at is the imported name, never its alias."""
    import ast

    root = SRC.parents[3]  # the repository
    wanted = {
        "services/api/src/crewhub_loops/api/main.py": {
            "end_shadow",
            "make_shadow",
            "wire_builtins",
        },
        "services/api/src/crewhub_loops/watchdog/runner.py": {"items_of"},
    }
    seen: dict[str, set[str]] = {}
    stray: list[str] = []
    scanned = 0
    for folder in (SRC, root / "plugins", root / "clients"):
        assert folder.is_dir(), folder  # a moved folder must not make the scan pass empty
        for path in folder.rglob("*.py"):
            scanned += 1
            if path.name == "shadow_setup.py" or b"shadow_setup" not in path.read_bytes():
                continue
            rel = path.relative_to(root).as_posix()
            for n in ast.walk(ast.parse(path.read_bytes())):
                if (
                    isinstance(n, ast.ImportFrom)
                    and n.module == "crewhub_loops.watchdog.shadow_setup"
                ):
                    seen.setdefault(rel, set()).update(a.name for a in n.names)  # alias resolved
                elif (
                    isinstance(n, ast.ImportFrom | ast.Import | ast.Attribute | ast.Name)
                    and "shadow_setup" in ast.unparse(n)
                ) or (
                    isinstance(n, ast.Constant)  # a name to import by (a docstring has spaces)
                    and isinstance(n.value, str)
                    and "shadow_setup" in n.value
                    and not any(c.isspace() for c in n.value)
                ):
                    stray.append(f"{rel}:{getattr(n, 'lineno', 0)}")
    assert scanned > 100  # the scan really read the tree (server, plugins and clients)
    assert stray == []
    assert seen == wanted
    assert set(shadow_setup.__all__) == {"end_shadow", "items_of", "make_shadow", "wire_builtins"}


def test_the_evaluator_reaches_the_dispatcher_only_through_run_targeted_for_each_hook():
    reached: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    class Spy:
        """Any use of the session other than `run_targeted` is a name this class does not have."""

        def run_targeted(self, *args: Any, **kwargs: Any) -> Any:
            reached.append(("run_targeted", args, kwargs))
            return ok(None)

    evaluate = shadow_setup.evaluator(lambda: Spy())  # type: ignore[arg-type, return-value]
    for hook in ("on_observation", "on_planned_scan", "delivery_check", "compose_nudge"):
        evaluate(ws.Item(hook, "k", {"facts": 1}, None, project_id="pr_1"))
    assert [(name, args[0]) for name, args, _ in reached] == [
        ("run_targeted", hook)
        for hook in ("on_observation", "on_planned_scan", "delivery_check", "compose_nudge")
    ]
    assert all(args[1] == "watchdog-nudge" for _, args, _ in reached)
    assert all(kw == {"project_id": "pr_1", "facts": 1} for _, _, kw in reached)


# -- fix round 2: a late producer, a late loss and a lock that cannot be taken -----------------------


def test_a_loss_after_the_last_flush_writes_itself_and_taints_the_boot_that_stopped_clean(
    db: Database,
):
    shadow = started(db, lambda i: ok(i.core))
    assert shadow.submit([item("a")])
    assert shadow.stop(1.0).tainted is False
    assert rows(db, "SELECT stopped_at IS NOT NULL FROM builtin_shadow_boots") == [(1,)]
    shadow.lost("compose_nudge", "stall")  # the producer was later than the last flush
    assert rows(db, "SELECT reason FROM builtin_shadow_taints") == [("worker_failed",)]
    assert ("compose_nudge", "stall", "skipped") in {
        (r[0], r[1], r[2]) for r in rows(db, "SELECT hook, kind, outcome FROM builtin_shadow")
    }


def test_a_submit_still_freezing_when_the_stop_comes_is_queued_and_asked_not_lost(db: Database):
    inside, release = threading.Event(), threading.Event()
    real = ws.freeze_item

    def slow_freeze(one: ws.Item) -> ws.Item:
        inside.set()
        release.wait(1.0)
        return real(one)

    shadow = started(db, lambda i: ok(i.core))
    ws.freeze_item = slow_freeze  # type: ignore[assignment]
    try:
        submitter = threading.Thread(target=lambda: shadow.submit([item("a")]))
        submitter.start()
        assert inside.wait(1.0)
        stopper = threading.Thread(target=lambda: shadow.stop(1.0))
        stopper.start()
        for _ in range(1_000_000):  # no sleep: look until the stop has closed admission
            if shadow._state == "closing":  # noqa: SLF001
                break
        release.set()
        submitter.join(1.0)
        stopper.join(1.0)
    finally:
        ws.freeze_item = real  # type: ignore[assignment]
    assert counts(db) == {("a", "equal"): 1}


def test_a_producer_that_did_not_stop_taints_the_boot(db: Database):
    shadow = started(db, lambda i: ok(i.core))
    shadow.taint("stopped_early")
    assert shadow.stop(1.0).tainted
    assert rows(db, "SELECT reason FROM builtin_shadow_taints") == [("stopped_early",)]
    assert rows(db, "SELECT stopped_at IS NULL FROM builtin_shadow_boots") == [(1,)]


def test_on_without_a_dependency_graph_says_failed_and_off_says_off(db: Database):
    state, dispatcher = app_state(db)
    dispatcher.enablement_graph = None  # the hooks are loaded but their graph is not
    assert shadow_setup.make_shadow(state, Settings(watchdog_shadow="on")) is None
    assert dispatcher.shadow_report == ("failed", 0, 1)  # ON was asked: never `off`
    dispatcher.shadow_report = ("off", 0, 0)
    assert shadow_setup.make_shadow(state, Settings(watchdog_shadow="off")) is None
    assert dispatcher.shadow_report == ("off", 0, 0)


def test_the_shadows_stop_spends_what_is_left_of_the_one_deadline(
    db: Database, monkeypatch: pytest.MonkeyPatch
):
    state, _ = app_state(db)
    monkeypatch.setattr(shadow_setup, "SHUTDOWN_BUDGET_S", 0.5)
    given: list[float] = []

    class Spy:
        def stop(self, join_s: float = 2.0) -> ws.StopReport:
            given.append(join_s)
            return ws.StopReport(ran=True)

    shadow_setup.end_shadow(Spy(), state, lambda deadline: True)  # type: ignore[arg-type]
    assert 0 < given[0] <= 0.5

    def stop(deadline: float) -> bool:
        given.append(deadline)
        return True

    shadow_setup.end_shadow(Spy(), state, stop, cutoff=0.0)  # type: ignore[arg-type]
    assert given[1:] == [0.0, 0.0]  # even the 50 ms grace cannot extend the signal budget


# -- fix round 2: with no shadow core prepares nothing for one --------------------------------------


def test_the_send_gate_is_the_same_with_and_without_a_collecting_shadow_and_off_builds_no_capture(
    monkeypatch: pytest.MonkeyPatch,
):
    from crewhub_loops.domain import watchdog

    asked: list[dict[str, Any]] = []
    real = watchdog.send_block_reasons

    def spy(**kwargs: Any) -> Any:
        asked.append({k: v for k, v in kwargs.items() if k not in ("now", "cfg")})
        return real(**kwargs)

    built: list[str] = []
    for name in ("_shadow_observation", "_shadow_windows", "_shadow_planned"):
        original = getattr(watchdog, name)

        def watch(*a: Any, _n: str = name, _o: Any = original, **k: Any) -> Any:
            built.append(_n)
            return _o(*a, **k)

        monkeypatch.setattr(watchdog, name, watch)
    monkeypatch.setattr(watchdog, "send_block_reasons", spy)
    cfg = watchdog.WatchdogConfig(mode="nudge")
    watchdog.tick(seeded(), None, now=NOW, cfg=cfg, first_tick=False, sink=None)
    off_gate, off_built = list(asked), list(built)
    asked.clear()
    built.clear()
    sink: list[Any] = []
    watchdog.tick(seeded(), None, now=NOW, cfg=cfg, first_tick=False, sink=sink)
    assert off_gate and off_gate == asked  # the very same arguments, whichever path built them
    assert off_built == []  # no shadow: no capture function ran at all
    assert "_shadow_observation" in built and sink


def test_the_gate_copy_is_built_only_on_the_branch_where_a_sink_exists_and_the_pass_reads_nothing_off(
    monkeypatch: pytest.MonkeyPatch,
):
    import ast

    from crewhub_loops.domain import watchdog
    from test_watchdog_nudge_package import planned_world

    tree = ast.parse(Path(watchdog.__file__).read_text(encoding="utf-8"))
    (tick,) = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_tick"]
    guarded = [
        branch
        for node in ast.walk(tick)
        if isinstance(node, ast.If) and ast.unparse(node.test) == "sink is None or not enabled"
        for branch in node.orelse
    ]
    copies = [
        c
        for c in ast.walk(tick)
        if isinstance(c, ast.Call)
        and ast.unparse(c.func) == "dict"
        and any(k.arg == "open_delivery" for k in c.keywords)
    ]
    inside = [c for c in copies if any(c in list(ast.walk(b)) for b in guarded)]
    assert copies and inside == copies  # a sink and an enabled project are both required

    built: list[str] = []
    for name in ("_shadow_windows", "_shadow_planned"):
        original = getattr(watchdog, name)

        def watch(*a: Any, _n: str = name, _o: Any = original, **k: Any) -> Any:
            built.append(_n)
            return _o(*a, **k)

        monkeypatch.setattr(watchdog, name, watch)
    db = Database(":memory:")
    migrated(db)
    planned_world(db, ("CL-1", "2026-12-19T09:00:00.000Z"))
    with write_tx(db, None) as tx:
        watchdog.planned_pass(
            tx, now=NOW, cfg=watchdog.WatchdogConfig(mode="nudge"), nudging={"pr_1"}, sink=None
        )
    assert built == []  # the pass with no sink never reads the shadow's history


def test_a_record_whose_tap_was_disarmed_before_the_commit_is_a_counted_loss(db: Database):
    from crewhub_loops.domain import shadow_tap

    told: list[tuple[str, str]] = []
    handed: list[object] = []
    owner = object()
    shadow_tap.arm(handed.append, lambda hook, kind: told.append((hook, kind)), owner)
    held = shadow_tap.hold()
    with held, write_tx(db, None, after_commit=held.after_commit):
        shadow_tap.offer(lambda: "x", "delivery_check", "stalled", in_tx=True)
        shadow_tap.disarm(owner)  # the shutdown cleared the tap while the request was open
    assert handed == [] and told == [("delivery_check", "stalled")]
