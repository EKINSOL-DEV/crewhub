"""Drain committed reports through the existing SDK 2 reader, entirely in memory."""

import logging
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest

from crewhub_loops.api.bus import Bus
from crewhub_loops.db.connection import Database, WriteDropped, commit_guard
from crewhub_loops.domain import report_input, reports
from crewhub_loops.domain import shadow_evidence as ev
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.domain.report_input import CAPACITY, Pending, ReportInput
from crewhub_loops.hooks import Dispatcher, Registry, dispatch
from crewhub_loops.hooks.dispatch import Session
from crewhub_loops.hooks.nudge_views import ReleaseReportFacts
from crewhub_loops.hooks.specs import SPECS
from crewhub_loops.watchdog import shadow_setup
from test_park_kept_every_writer import world
from test_release_report_candidate import FEATURE, HOOK, prepare_report, refuse_full_text_once
from test_release_report_recovery import _at, _draft, _publish
from test_release_report_retry import _failed


@pytest.fixture
def state(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    db, _ = world()
    with closing(db):
        monkeypatch.setattr(dispatch, "_targeted_logged", set())
        prepared = prepare_report(db)
        loaded = Dispatcher(prepared.registry)
        loaded.enablement_graph = prepared.graph
        yield SimpleNamespace(db=db, services={"hooks": loaded}, feature_states=FeatureStateStore())


def publish(db: Database, source: ReportInput, patch: pytest.MonkeyPatch, retry=False) -> Bus:
    draft = _draft(db, patch)
    bus = Bus()
    if retry:
        _publish(db, bus, draft, target=source)
        assert not db.query("SELECT id FROM reports")
        _at(patch, 60)
        refuse_full_text_once(patch, after_write=True)
    patch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 1)
    if retry:
        assert reports.retry_due_release_report(db, bus, target=source)
    else:
        _publish(db, bus, draft, target=source)
    return bus


def counters(db: Database):
    rows = db.query("SELECT feature_id, hook, kind, outcome, count FROM builtin_shadow")
    assert all((r["feature_id"], r["hook"]) == (FEATURE, HOOK) for r in rows)
    return {(r["kind"], r["outcome"]): r["count"] for r in rows}


def stopped(db: Database) -> bool:
    (row,) = db.query(
        "SELECT stopped_at FROM builtin_shadow_boots WHERE feature_id = ?", (FEATURE,)
    )
    return row[0] is not None


@pytest.mark.parametrize("retry", [False, True])
def test_finish_excludes_new_writers_and_waits_for_the_whole_offer(state, monkeypatch, retry):
    db = state.db
    source = ReportInput(db)
    observer = shadow_setup._ReportComparison(state, source)
    monkeypatch.setattr(shadow_setup, "time", SimpleNamespace(monotonic=lambda: 0.0))
    offer = Pending.__call__
    observed = []

    def interrupt(pending):
        if pending.written is None:
            return offer(pending)
        observed.append(observer.finish(deadline=1.0))
        with report_input.pending(db, source) as later:
            observed.append(later is not None)
        offer(pending)
        observed.append(observer.finish(deadline=1.0))
        observed.append(stopped(db))

    monkeypatch.setattr(Pending, "__call__", interrupt)
    bus = publish(db, source, monkeypatch, retry)
    assert observed == [False] * 4
    assert not counters(db)
    assert observer.finish(deadline=1.0)
    monkeypatch.setattr(observer, "_take", lambda: pytest.fail("reader re-entered"))
    assert observer.finish(deadline=1.0)
    assert stopped(db) and observer.drain() == 0
    assert counters(db) == {("keys_only" if retry else "full", "equal"): 1}
    assert bus.version == (2 if retry else 1) and not source.losses()


@pytest.mark.parametrize("when", ["offer", "flush"])
def test_finish_cannot_renew_its_deadline_during_a_publish_or_flush(state, monkeypatch, when):
    db = state.db
    source = ReportInput(db)
    observer = shadow_setup._ReportComparison(state, source)
    clock = SimpleNamespace(monotonic=lambda: 0.0)
    monkeypatch.setattr(shadow_setup, "time", clock)
    if when == "offer":
        with report_input.pending(db, source):
            assert not observer.finish(deadline=1.0)
        clock.monotonic = lambda: 1.0
        assert publish(db, source, monkeypatch).version == 1
        assert not source.losses() and not counters(db)
    else:
        publish(db, source, monkeypatch)

        def expire(conn):
            clock.monotonic = lambda: 1.0

        marker = commit_guard.set(expire)
        try:
            assert not observer.finish(deadline=1.0)
        finally:
            commit_guard.reset(marker)
        assert counters(db) == {("full", "equal"): 1}
    assert not observer.finish(deadline=2.0) and not stopped(db)


@pytest.mark.parametrize("drop_taint", [False, True])
def test_committed_drain_does_not_make_a_late_stop_timely(state, monkeypatch, drop_taint):
    db = state.db
    observer = shadow_setup._ReportComparison(state, ReportInput(db))
    clock = SimpleNamespace(monotonic=lambda: 0.0)
    monkeypatch.setattr(shadow_setup, "time", clock)

    def delay_stop(conn):
        assert conn.execute("SELECT stopped_at FROM builtin_shadow_boots").fetchone()[0]
        clock.monotonic = lambda: 1.0
        if drop_taint and conn.execute("SELECT id FROM builtin_shadow_taints").fetchone():
            raise WriteDropped

    marker = commit_guard.set(delay_stop)
    try:
        assert not observer.finish(deadline=1.0)
    finally:
        commit_guard.reset(marker)
    assert stopped(db)  # all data was drained, the stop commit itself took too long
    assert len(db.query("SELECT id FROM builtin_shadow_taints")) == (0 if drop_taint else 1)
    monkeypatch.setattr(observer, "_take", lambda: pytest.fail("reader re-entered"))
    assert not observer.finish(deadline=2.0) and observer.drain() is None
    assert not observer.finish(deadline=2.0)
    reasons = sorted(r[0] for r in db.query("SELECT reason FROM builtin_shadow_taints"))
    assert reasons == (["stopped_early", "write_failed"] if drop_taint else ["stopped_early"])


def test_finish_during_a_comparison_cuts_off_the_next_ask(state, monkeypatch):
    db = state.db
    source = ReportInput(db)
    publish(db, source, monkeypatch)
    sample = source.take()
    assert sample is not None
    queue = ReportInput(db)
    observer = shadow_setup._ReportComparison(state, queue)
    queue._items.put_nowait(sample)
    queue._items.put_nowait(sample)
    clock = SimpleNamespace(monotonic=lambda: 0.0)
    monkeypatch.setattr(shadow_setup, "time", clock)
    targeted = Session.run_targeted
    attempts = []

    def interrupt(*args, **kwargs):
        attempts.append(observer.finish(deadline=0.001))
        clock.monotonic = lambda: 0.001
        return targeted(*args, **kwargs)

    monkeypatch.setattr(Session, "run_targeted", interrupt)
    assert observer.drain() == 2 and attempts == [False]
    assert counters(db) == {("full", "equal"): 1, ("full", "skipped"): 1}
    assert not observer.finish(deadline=2.0) and not stopped(db)


def test_finish_flushes_the_retained_batch_and_remaining_queue_without_certifying(
    state, monkeypatch
):
    db = state.db
    source = ReportInput(db)
    publish(db, source, monkeypatch)
    sample = source.take()
    assert sample is not None
    queue = ReportInput(db)
    observer = shadow_setup._ReportComparison(state, queue)
    queue._items.put_nowait(sample)

    def drop(conn):
        raise WriteDropped

    marker = commit_guard.set(drop)
    try:
        assert observer.drain() is None
    finally:
        commit_guard.reset(marker)
    queue._items.put_nowait(replace(sample, label="different"))
    assert not observer.finish(deadline=float("inf"))
    assert not observer.finish(deadline=float("inf")) and not stopped(db)
    assert counters(db) == {("full", "equal"): 1, ("full", "differ"): 1}
    assert [r[0] for r in db.query("SELECT reason FROM builtin_shadow_taints")] == ["write_failed"]


@pytest.mark.parametrize("retry", [False, True])
def test_reader_compares_only_the_committed_branch_once(state, monkeypatch, retry):
    db = state.db
    source = ReportInput(db)
    observer = shadow_setup._ReportComparison(state, source)
    asked = []
    targeted = Session.run_targeted

    def read(session, hook, owner, *, project_id, facts):
        assert observer.drain() is None  # the consumer is already draining
        asked.append((session, hook, owner, project_id, facts))
        return targeted(session, hook, owner, project_id=project_id, facts=facts)

    monkeypatch.setattr(Session, "run_targeted", read)
    bus = publish(db, source, monkeypatch, retry)
    assert not asked
    (saved,) = db.query("SELECT * FROM reports")
    before = db.query("SELECT seq FROM events")
    version = bus.version
    assert observer.drain() == 1 and observer.drain() == 0
    (ask,) = asked
    session, hook, owner, project_id, facts = ask
    assert not session.alive and (hook, owner, project_id) == (HOOK, FEATURE, saved["project_id"])
    assert type(facts) is ReleaseReportFacts and facts.day == "2026-03-01"
    assert facts.members[0][1] == ("" if retry else "shipped")
    assert counters(db) == {("keys_only" if retry else "full", "equal"): 1}
    assert not db.query("SELECT id FROM builtin_shadow_taints")
    (boot,) = db.query("SELECT feature_id, stopped_at FROM builtin_shadow_boots")
    assert tuple(boot) == (FEATURE, None) and not ev.window(db).ready
    assert db.query("SELECT * FROM reports") == [saved]
    assert db.query("SELECT seq FROM events") == before and bus.version == version


@pytest.mark.parametrize("failure", ["absent", "disabled", "reader"])
def test_unavailable_answers_taint_the_report_run(state, monkeypatch, caplog, failure):
    db = state.db
    source = ReportInput(db)
    observer = shadow_setup._ReportComparison(state, source)
    publish(db, source, monkeypatch)
    if failure == "absent":
        empty = Dispatcher(Registry(SPECS))
        empty.enablement_graph = state.services["hooks"].enablement_graph
        state.services["hooks"] = empty
    elif failure == "disabled":
        with db.write() as conn:
            conn.execute("UPDATE project_features SET value = 'false' WHERE key = 'release_report'")
    else:

        def fail(*args):
            raise RuntimeError("private report content")

        monkeypatch.setattr(shadow_setup, "reader_session", fail)
    assert observer.drain() == 1
    assert counters(db) == {("full", "error" if failure == "reader" else "missing"): 1}
    (taint,) = db.query("SELECT feature_id, reason FROM builtin_shadow_taints")
    assert tuple(taint) == (FEATURE, "worker_failed")
    assert not observer.finish(deadline=float("inf")) and not stopped(db)
    assert not db.query("SELECT id FROM builtin_shadow_cases")
    assert "private report content" not in caplog.text


def test_each_saved_field_matters_and_only_digests_survive(state, monkeypatch):
    db = state.db
    source = ReportInput(db)
    publish(db, source, monkeypatch)
    sample = source.take()
    assert sample is not None
    other = ReportInput(db)
    for i in range(4):
        changed = tuple(
            "private report content" if j == i else s for j, s in enumerate(sample.saved)
        )
        other._items.put_nowait(replace(sample, saved=changed))
    assert shadow_setup._ReportComparison(state, other).drain() == 4
    assert counters(db) == {("full", "differ"): 4}
    cases = db.query("SELECT * FROM builtin_shadow_cases")
    assert len({c["digest"] for c in cases}) == 4
    assert all(
        len(c["digest"]) == 64 and "private report content" not in str(tuple(c)) for c in cases
    )


def test_queue_loss_and_late_loss_each_count_once_on_the_day_of_loss(state, monkeypatch):
    db = state.db
    source = ReportInput(db)
    original = Pending.__call__
    commits = []

    def capture(pending):
        commits.append(pending.written)
        original(pending)

    monkeypatch.setattr(Pending, "__call__", capture)
    publish(db, source, monkeypatch)
    (written,) = commits
    sample = source.take()
    queue = ReportInput(db)
    observer = shadow_setup._ReportComparison(state, queue)
    for _ in range(CAPACITY):
        queue._items.put_nowait(sample)

    # A second producer's committed offer encounters a full queue, then a closed one.
    def offer():
        offered = Pending(db, queue)
        offered.written = written
        original(offered)

    offer()
    _at(monkeypatch, 60)
    assert observer.drain() == CAPACITY + 1 and observer.drain() == 0
    queue.close()
    offer()
    assert observer.drain() == 1 and observer.drain() == 0
    assert queue.losses() == {"full": 2}
    assert not observer.finish(deadline=float("inf")) and not stopped(db)
    taints = db.query("SELECT reason, day FROM builtin_shadow_taints")
    assert {tuple(row) for row in taints} == {
        ("queue_full", "2026-03-01"),
        ("stopped_early", "2026-03-02"),
    }
    assert [
        tuple(r)
        for r in db.query(
            "SELECT day, count FROM builtin_shadow WHERE outcome = 'skipped' ORDER BY day"
        )
    ] == [("2026-03-01", 1), ("2026-03-02", 1)]


@pytest.mark.parametrize("abort", [WriteDropped, RuntimeError])
def test_a_failed_flush_retains_one_tainted_batch_without_asking_twice(state, monkeypatch, abort):
    db = state.db
    source = ReportInput(db)
    observer = shadow_setup._ReportComparison(state, source)
    publish(db, source, monkeypatch)

    def drop(conn: sqlite3.Connection):
        raise abort

    marker = commit_guard.set(drop)
    try:
        for day in range(3):
            _at(monkeypatch, day * 86400)
            assert observer.drain() is None and not counters(db)
    finally:
        commit_guard.reset(marker)
    state.services.clear()
    assert observer.drain() == 1 and observer.drain() == 0
    assert counters(db) == {("full", "equal"): 1}
    (taint,) = db.query("SELECT reason FROM builtin_shadow_taints")
    assert taint["reason"] == "write_failed"


@contextmanager
def held_by_another_thread(observer: shadow_setup._ReportComparison) -> Iterator[None]:
    """Only while it is noted: the comparison before that reads through the same lock."""
    flush, lock = observer._flush, observer._db.lock

    def busy(**more: bool) -> bool:
        held, release = threading.Event(), threading.Event()

        def hold() -> None:
            with lock:
                held.set()
                release.wait(5)

        holder = threading.Thread(target=hold)
        holder.start()
        try:
            assert held.wait(5)
            return flush(**more)
        finally:
            release.set()
            holder.join(5)

    observer._flush = busy
    try:
        yield
    finally:
        observer._flush = flush


@contextmanager
def refused_with(code: int) -> Iterator[None]:
    """Every write ends as SQLite says it, always with the text of a busy database."""

    def refuse(conn: sqlite3.Connection) -> None:
        error = sqlite3.OperationalError("database is locked")
        error.sqlite_errorcode = code
        raise error

    marker = commit_guard.set(refuse)
    try:
        yield
    finally:
        commit_guard.reset(marker)


@pytest.mark.parametrize("stopping", [False, True])
@pytest.mark.parametrize("busy", ["a thread", sqlite3.SQLITE_BUSY, sqlite3.SQLITE_BUSY_SNAPSHOT])
def test_a_busy_database_keeps_the_result_for_the_next_round_and_leaves_no_mark(
    state, monkeypatch, caplog, busy, stopping
):
    caplog.set_level(logging.INFO)
    db = state.db
    source = ReportInput(db)
    observer = shadow_setup._ReportComparison(state, source)
    publish(db, source, monkeypatch)
    if stopping:  # what cannot be noted at the stop: the run does not count
        with held_by_another_thread(observer) if busy == "a thread" else refused_with(busy):
            assert not observer.finish(deadline=float("inf"))
        assert not counters(db) and not stopped(db)
        return
    for _ in range(2):
        with held_by_another_thread(observer) if busy == "a thread" else refused_with(busy):
            assert observer.drain() is None
        assert not counters(db)
    state.services.clear()  # nobody is asked again
    assert observer.drain() == 1
    assert counters(db) == {("full", "equal"): 1}
    assert not db.query("SELECT reason FROM builtin_shadow_taints")
    observer.times.say()
    assert caplog.messages[-1].endswith(
        ", 0 took more than half a second, the database was busy when noting: 2"
    )
    assert observer.finish(deadline=float("inf")) and stopped(db)


@pytest.mark.parametrize("code", [sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_IOERR])
def test_every_other_error_of_the_database_marks_the_run(state, monkeypatch, code):
    db = state.db
    source = ReportInput(db)
    observer = shadow_setup._ReportComparison(state, source)
    publish(db, source, monkeypatch)
    with refused_with(code):
        assert observer.drain() is None
    assert observer.drain() == 1 and counters(db) == {("full", "equal"): 1}
    assert not observer.finish(deadline=float("inf"))
    assert [r[0] for r in db.query("SELECT reason FROM builtin_shadow_taints")] == ["write_failed"]


@pytest.mark.parametrize("stopping", [False, True])
@pytest.mark.parametrize("committed", [False, True])
def test_interrupted_write_cannot_replay_a_commit_or_certify_a_rollback(
    state, monkeypatch, stopping, committed
):
    db = state.db
    source = ReportInput(db)
    observer = shadow_setup._ReportComparison(state, source)
    publish(db, source, monkeypatch)
    if stopping:
        assert observer.drain() == 1
    interrupt = SystemExit(7)
    record = ev.record_batch

    def after(*args, **kwargs):
        record(*args, **kwargs)
        raise interrupt

    def before(conn):
        raise interrupt

    marker = commit_guard.set(before) if not committed else None
    try:
        with monkeypatch.context() as patch, pytest.raises(SystemExit) as caught:
            if committed:
                patch.setattr(ev, "record_batch", after)
            observer.finish(deadline=float("inf"))
    finally:
        if marker is not None:
            commit_guard.reset(marker)
    assert caught.value is interrupt
    state.services.clear()
    assert not observer.finish(deadline=float("inf"))
    assert not observer.finish(deadline=float("inf"))
    assert counters(db) == {("full", "equal"): 1}
    assert stopped(db) is (stopping and committed)
    (taint,) = db.query("SELECT reason FROM builtin_shadow_taints")
    assert taint[0] == ("worker_failed" if committed else "write_failed")


def test_interrupt_checking_a_committed_stop_keeps_the_stop_disqualified(state, monkeypatch):
    db = state.db
    observer = shadow_setup._ReportComparison(state, ReportInput(db))
    interrupt = SystemExit(7)

    def interrupted_clock():
        raise interrupt

    def before_commit(conn):
        assert conn.execute("SELECT stopped_at FROM builtin_shadow_boots").fetchone()[0]
        monkeypatch.setattr(shadow_setup, "time", SimpleNamespace(monotonic=interrupted_clock))

    marker = commit_guard.set(before_commit)
    try:
        with pytest.raises(SystemExit) as caught:
            observer.finish(deadline=float("inf"))
    finally:
        commit_guard.reset(marker)
    assert caught.value is interrupt and stopped(db)
    assert not observer.finish(deadline=float("inf"))
    assert not observer.finish(deadline=float("inf"))
    (taint,) = db.query("SELECT reason FROM builtin_shadow_taints")
    assert taint[0] == "stopped_early"


def test_an_input_can_belong_only_to_one_observer_on_its_own_database(state, monkeypatch):
    db = state.db
    source = ReportInput(db)
    publish(db, source, monkeypatch)
    with closing(Database(":memory:")) as foreign, pytest.raises(RuntimeError, match="unavailable"):
        shadow_setup._ReportComparison(state, ReportInput(foreign))
    assert source.take() is not None
    with pytest.raises(RuntimeError, match="unavailable"):
        shadow_setup._ReportComparison(state, source)
    assert not db.query("SELECT boot_id FROM builtin_shadow_boots")
    target = ReportInput(db)
    shadow_setup._ReportComparison(state, target)
    with pytest.raises(RuntimeError, match="claimed"):
        target.take()
    with pytest.raises(RuntimeError, match="unavailable"):
        shadow_setup._ReportComparison(state, target)
    assert len(db.query("SELECT boot_id FROM builtin_shadow_boots")) == 1


def test_dropped_boot_leaves_the_queue_and_its_samples_available(state, monkeypatch):
    source = ReportInput(state.db)
    publish(state.db, source, monkeypatch)

    def drop(conn):
        raise WriteDropped

    marker = commit_guard.set(drop)
    try:
        with pytest.raises(RuntimeError, match="no boot"):
            shadow_setup._ReportComparison(state, source)
    finally:
        commit_guard.reset(marker)
    assert not state.db.query("SELECT boot_id FROM builtin_shadow_boots")
    assert shadow_setup._ReportComparison(state, source).drain() == 1
    assert counters(state.db) == {("full", "equal"): 1}


def test_ignored_boot_never_reuses_the_previous_report_run(state, monkeypatch):
    db = state.db
    source = ReportInput(db)
    publish(db, source, monkeypatch)
    previous = ev.start_boot(db, owner=FEATURE)
    with db.write() as conn:
        conn.execute(
            "CREATE TRIGGER skip_boot BEFORE INSERT ON builtin_shadow_boots"
            " BEGIN SELECT RAISE(IGNORE); END"
        )
        assert conn.execute("SELECT last_insert_rowid()").fetchone()[0] == previous
    with pytest.raises(RuntimeError, match="shadow evidence"):
        shadow_setup._ReportComparison(state, source)
    assert not counters(db)
    with db.write() as conn:
        conn.execute("DROP TRIGGER skip_boot")
    observer = shadow_setup._ReportComparison(state, source)
    assert observer.drain() == 1 and observer.drain() == 0
    (result,) = db.query("SELECT boot_id FROM builtin_shadow")
    assert result["boot_id"] == previous + 1


def test_ignored_stop_rolls_back_the_batch_but_an_existing_stop_is_idempotent(state):
    db = state.db
    boot = ev.start_boot(db, owner=FEATURE)
    sample = ev.Result(FEATURE, HOOK, "full", "equal")
    with db.write() as conn:
        conn.execute(
            "CREATE TRIGGER skip_stop BEFORE UPDATE ON builtin_shadow_boots"
            " BEGIN SELECT RAISE(IGNORE); END"
        )
    with pytest.raises(RuntimeError, match="shadow evidence"):
        ev.record_batch(db, boot, [sample], owner=FEATURE, stop=True)
    assert not counters(db)
    with db.write() as conn:
        conn.execute("DROP TRIGGER skip_stop")
    ev.record_batch(db, boot, [sample], owner=FEATURE, stop=True)
    ev.record_batch(db, boot, [], owner=FEATURE, stop=True)
    assert counters(db) == {("full", "equal"): 1}
    assert db.query("SELECT boot_id FROM builtin_shadow_boots WHERE stopped_at IS NOT NULL")


@pytest.mark.parametrize(
    "table", ["builtin_shadow", "builtin_shadow_cases", "builtin_shadow_taints"]
)
def test_ignored_evidence_rolls_back_every_row_and_retries_once(state, monkeypatch, table):
    db = state.db
    source = ReportInput(db)
    publish(db, source, monkeypatch)
    sample = source.take()
    queue = ReportInput(db)
    queue._items.put_nowait(replace(sample, label="different"))
    queue._lose("keys_only", "queue_full")
    observer = shadow_setup._ReportComparison(state, queue)
    with db.write() as conn:
        conn.execute(
            f"CREATE TRIGGER skip_row BEFORE INSERT ON {table} BEGIN SELECT RAISE(IGNORE); END"
        )
    assert observer.drain() is None
    assert not counters(db)
    assert not db.query("SELECT id FROM builtin_shadow_cases")
    assert not db.query("SELECT id FROM builtin_shadow_taints")
    with db.write() as conn:
        conn.execute("DROP TRIGGER skip_row")
    state.services.clear()  # the retry must only persist the earlier result
    assert observer.drain() == 2 and observer.drain() == 0
    assert counters(db) == {("full", "differ"): 1, ("keys_only", "skipped"): 1}
    assert len(db.query("SELECT id FROM builtin_shadow_cases")) == 1
    assert sorted(row[0] for row in db.query("SELECT reason FROM builtin_shadow_taints")) == [
        "queue_full",
        "write_failed",
    ]


def test_an_undated_loss_is_counted_and_taints_the_run_without_leaking(state, monkeypatch, caplog):
    db = state.db
    source = ReportInput(db)
    observer = shadow_setup._ReportComparison(state, source)
    source.close()

    def unreadable():
        raise RuntimeError("private clock detail")

    monkeypatch.setattr(report_input, "now_iso", unreadable)
    assert publish(db, source, monkeypatch).version == 1
    assert source.losses() == {"full": 1}
    assert observer.drain() == 1
    assert counters(db) == {("full", "skipped"): 1}
    assert {r[0] for r in db.query("SELECT reason FROM builtin_shadow_taints")} == {
        "worker_failed",
        "stopped_early",
    }
    assert "private clock detail" not in caplog.text


def test_overflow_counts_every_lost_offer_and_marks_the_date_gap(state, monkeypatch):
    db = state.db
    source = ReportInput(db)
    observer = shadow_setup._ReportComparison(state, source)
    for day in range(CAPACITY + 4):
        _at(monkeypatch, day * 86400)
        source._lose("full", "queue_full")
    assert len(source._pending) == CAPACITY + 1
    assert observer.drain() == CAPACITY + 4 and observer.drain() == 0
    (counts,) = db.query("SELECT SUM(count) FROM builtin_shadow WHERE outcome = 'skipped'")
    assert counts[0] == CAPACITY + 4
    assert db.query("SELECT id FROM builtin_shadow_taints WHERE reason = 'worker_failed'")


def test_timed_out_batch_never_reaches_a_reader(state, monkeypatch):
    db = state.db
    source = ReportInput(db)
    observer = shadow_setup._ReportComparison(state, source)
    publish(db, source, monkeypatch)
    ticks = iter([0.0, shadow_setup.BUDGET_S])
    monkeypatch.setattr(shadow_setup, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    assert observer.drain() == 1
    assert counters(db) == {("full", "skipped"): 1}
    (taint,) = db.query("SELECT reason FROM builtin_shadow_taints")
    assert taint["reason"] == "budget"


@pytest.mark.parametrize(
    ("failure", "first"), [("clock", "equal"), ("day", "missing"), ("comparison", "error")]
)
def test_mid_batch_failure_accounts_for_the_unfinished_suffix_once(
    state, monkeypatch, caplog, failure, first
):
    db = state.db
    source = ReportInput(db)
    publish(db, source, monkeypatch)
    sample = source.take()
    assert sample is not None
    queue = ReportInput(db)
    observer = shadow_setup._ReportComparison(state, queue)
    queue._items.put_nowait(sample)
    queue._items.put_nowait(replace(sample, keys_only=True, members=((sample.members[0][0], ""),)))
    queue._items.put_nowait(sample)

    def fail(*args):
        raise RuntimeError("private comparison detail")

    if first == "missing":
        state.services.clear()
    elif first == "error":
        monkeypatch.setattr(shadow_setup, "reader_session", fail)
    compare = shadow_setup._compare_report

    def then_fail(*args):
        result = compare(*args)
        if failure == "clock":
            monkeypatch.setattr(shadow_setup, "time", SimpleNamespace(monotonic=fail))
        elif failure == "day":
            monkeypatch.setattr(ev, "today", fail)
        else:
            monkeypatch.setattr(shadow_setup, "_compare_report", fail)
        return result

    monkeypatch.setattr(shadow_setup, "_compare_report", then_fail)
    assert observer.drain() == 3 and observer.drain() == 0
    assert counters(db) == {
        ("full", first): 1,
        ("full", "skipped"): 1,
        ("keys_only", "skipped"): 1,
    }
    assert {row[0] for row in db.query("SELECT reason FROM builtin_shadow_taints")} == {
        "worker_failed"
    }
    assert "private comparison detail" not in caplog.text


@pytest.mark.parametrize("signal", [SystemExit, KeyboardInterrupt])
@pytest.mark.parametrize("where", ["round", "plugin"])
def test_interrupted_second_ask_accounts_for_the_unfinished_suffix_before_exit(
    state, monkeypatch, signal, where
):
    """The interrupt of the round itself goes on; one of the plugin ends nothing but its answer."""
    db = state.db
    source = ReportInput(db)
    publish(db, source, monkeypatch)
    sample = source.take()
    assert sample is not None
    queue = ReportInput(db)
    observer = shadow_setup._ReportComparison(state, queue)
    queue._items.put_nowait(sample)
    queue._items.put_nowait(replace(sample, keys_only=True, members=((sample.members[0][0], ""),)))
    queue._items.put_nowait(sample)
    run = Session._run
    sessions = []
    interrupt = signal()

    def interrupt_second(session, *args):
        sessions.append(session)
        if len(sessions) == 2 and where == "plugin":
            raise interrupt
        return run(session, *args)

    compare = shadow_setup.compare

    def interrupt_round(*args):
        if len(sessions) == 2:
            raise interrupt
        return compare(*args)

    monkeypatch.setattr(Session, "_run", interrupt_second)
    monkeypatch.setattr(shadow_setup, "compare", interrupt_round)
    if where == "plugin":
        assert observer.drain() == 3
    else:
        with pytest.raises(signal) as caught:
            observer.drain()
        assert caught.value is interrupt
    assert not observer.finish(deadline=float("inf"))
    assert not observer.finish(deadline=float("inf"))
    assert len(sessions) == 2 and all(not session.alive for session in sessions)
    assert counters(db) == {
        ("full", "equal"): 1,
        ("keys_only", "skipped"): 1,
        ("full", "skipped"): 1,
    }
    assert [r[0] for r in db.query("SELECT reason FROM builtin_shadow_taints")] == ["worker_failed"]
    assert not stopped(db)


def fresh_copy(db: Database, fresh: Database) -> None:
    with db.exclusive("copy the report evidence") as src, fresh.exclusive("fresh reader") as dest:
        src.backup(dest)
        assert dest.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not dest.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize("gap", ["none", "offer", "receipt", "dequeue", "late", "confirmation"])
def test_only_a_timely_accounted_drain_survives_a_fresh_read(state, monkeypatch, retry, gap):
    db = state.db
    source = ReportInput(db)
    observer = shadow_setup._ReportComparison(state, source)
    clock = SimpleNamespace(monotonic=lambda: 0.0)
    monkeypatch.setattr(shadow_setup, "time", clock)
    (boot,) = db.query("SELECT boot_id FROM builtin_shadow_boots")
    boot_id = boot[0]
    interrupt = KeyboardInterrupt()

    with monkeypatch.context() as fault:
        if gap == "offer":
            original = Pending.__call__

            def lost(pending):
                if pending.written is not None:
                    raise interrupt
                original(pending)

            fault.setattr(Pending, "__call__", lost)
            with pytest.raises(KeyboardInterrupt):
                publish(db, source, monkeypatch, retry)
        else:
            publish(db, source, monkeypatch, retry)

        if gap == "receipt":

            def no_ack(receipt):
                assert sum(counters(db).values()) == 1
                raise interrupt

            fault.setattr(ev._Commit, "__call__", no_ack)
        if gap == "dequeue":
            take = observer._take

            def no_batch():
                samples, losses = take()
                assert len(samples) == 1 and not losses
                raise interrupt

            fault.setattr(observer, "_take", no_batch)
        if gap in ("receipt", "dequeue"):
            with pytest.raises(KeyboardInterrupt):
                observer.drain()

    observer.drain()

    def refuse(conn):
        if gap == "late":
            assert conn.execute("SELECT stopped_at FROM builtin_shadow_boots").fetchone()[0]
            clock.monotonic = lambda: 1.0
        if gap == "confirmation":
            row = conn.execute("SELECT report_confirmed_count FROM builtin_shadow_boots").fetchone()
            if row[0] is not None:
                raise WriteDropped
        if conn.execute("SELECT id FROM builtin_shadow_taints").fetchone():
            raise WriteDropped

    marker = commit_guard.set(refuse) if gap in ("late", "confirmation") else None
    try:
        finished = observer.finish(deadline=1.0)
    finally:
        if marker is not None:
            commit_guard.reset(marker)
    assert finished is (gap == "none")
    # No cleanup or second finish before this independent snapshot.
    with closing(Database(":memory:")) as fresh:
        fresh_copy(db, fresh)
        kind = "keys_only" if retry else "full"
        expected = {} if gap in ("offer", "dequeue") else {(kind, "equal"): 1}
        assert counters(fresh) == expected
        if gap in ("late", "confirmation"):
            assert stopped(fresh) and not fresh.query("SELECT id FROM builtin_shadow_taints")
        assert ev.report_drain_confirmed(fresh, boot_id) is (gap == "none")
        assert not ev.window(fresh).ready
        assert not reports.retry_due_release_report(fresh, Bus())
        assert len(fresh.query("SELECT id FROM reports")) == 1
        assert len(fresh.query("SELECT seq FROM events WHERE type='report.created'")) == 1
    assert observer.finish(deadline=2.0) is finished
    assert counters(db) == expected


def test_a_stop_is_not_a_confirmation_and_watchdog_boots_cannot_gain_one(state):
    db = state.db
    old = ev.start_boot(db, owner=FEATURE)
    sample = ev.Result(FEATURE, HOOK, "full", "equal")
    ev.record_batch(db, old, [sample], owner=FEATURE, stop=True)
    watchdog = ev.start_boot(db)
    ev.record_batch(db, watchdog, [], stop=True)
    live = ev.start_boot(db, owner=FEATURE)
    for boot in (old, watchdog, live):
        assert not ev.report_drain_confirmed(db, boot)
    for boot in (watchdog, live):
        with pytest.raises(sqlite3.IntegrityError), db.write() as conn:
            conn.execute(
                "UPDATE builtin_shadow_boots SET report_confirmed_count = 1 WHERE boot_id = ?",
                (boot,),
            )


@pytest.mark.parametrize("late_loss", [False, True])
def test_new_evidence_invalidates_the_write_once_confirmation(state, monkeypatch, late_loss):
    db = state.db
    source = ReportInput(db)
    observer = shadow_setup._ReportComparison(state, source)
    publish(db, source, monkeypatch)
    assert observer.finish(deadline=float("inf"))
    (row,) = db.query(
        "SELECT boot_id, report_confirmed_count, accounted_at FROM builtin_shadow_boots"
    )
    boot, count, accounted = row
    assert (count, accounted) == (1, None)
    for replacement in (None, 2):
        with pytest.raises(sqlite3.IntegrityError), db.write() as conn:
            conn.execute(
                "UPDATE builtin_shadow_boots SET report_confirmed_count = ?", (replacement,)
            )
    assert ev.report_drain_confirmed(db, boot)
    if late_loss:
        ev.record_batch(db, boot, [], [(FEATURE, "worker_failed", "")], owner=FEATURE)
    else:
        ev.record_batch(db, boot, [ev.Result(FEATURE, HOOK, "full", "equal")], owner=FEATURE)
    assert not ev.report_drain_confirmed(db, boot)


@pytest.mark.parametrize("read_fails", [False, True])
def test_an_interrupted_second_receipt_is_never_replayed(state, monkeypatch, read_fails):
    db = state.db
    source = ReportInput(db)
    observer = shadow_setup._ReportComparison(state, source)
    publish(db, source, monkeypatch)
    _failed(db, monkeypatch, number=2)
    _at(monkeypatch, 4 * 86400)
    assert observer.drain() == 1
    assert reports.retry_due_release_report(db, None, target=source)
    assert source.expected == 2

    def interrupted(receipt):
        assert counters(db) == {("full", "equal"): 2}
        raise SystemExit

    def unreadable(*args):
        raise RuntimeError

    with monkeypatch.context() as fault, pytest.raises(SystemExit):
        fault.setattr(ev._Commit, "__call__", interrupted)
        if read_fails:
            fault.setattr(ev, "report_progress", unreadable)
        observer.drain()
    assert observer.drain() == 0
    assert not observer.finish(deadline=float("inf"))
    assert not stopped(db)
    assert counters(db) == {("full", "equal"): 2}
    assert [r[0] for r in db.query("SELECT reason FROM builtin_shadow_taints")] == ["worker_failed"]


@pytest.mark.parametrize("kind,outcome", [("unknown", "equal"), ("full", "skipped")])
def test_unsupported_outcomes_cannot_be_confirmed_even_when_counts_match(state, kind, outcome):
    db = state.db
    boot = ev.start_boot(db, owner=FEATURE)
    ev.record_batch(db, boot, [ev.Result(FEATURE, HOOK, kind, outcome)], owner=FEATURE, stop=True)
    with pytest.raises(RuntimeError, match="Unconfirmed"):
        ev.confirm_report_drain(db, boot, 1, lambda: True)
    assert not ev.report_drain_confirmed(db, boot)


def test_unreadable_rollback_cannot_make_a_later_commit_look_unchanged(state, monkeypatch):
    db = state.db
    source = ReportInput(db)
    observer = shadow_setup._ReportComparison(state, source)
    publish(db, source, monkeypatch)
    _failed(db, monkeypatch, number=2)
    _failed(db, monkeypatch, number=3)
    _at(monkeypatch, 4 * 86400)
    monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 3)
    assert reports.retry_due_release_report(db, None, target=source)
    assert source.expected == 2

    def drop_two(conn):
        assert conn.execute("SELECT SUM(count) FROM builtin_shadow").fetchone()[0] == 2
        raise WriteDropped

    def unreadable(*args):
        raise RuntimeError

    marker = commit_guard.set(drop_two)
    try:
        with monkeypatch.context() as fault:
            fault.setattr(ev, "report_progress", unreadable)
            assert observer.drain() is None
    finally:
        commit_guard.reset(marker)
    assert not counters(db)
    assert reports.retry_due_release_report(db, None, target=source)
    assert source.expected == 3

    # One new comparison and the pending loss sum to two, the size of the
    # rolled-back batch. That earlier batch was never acknowledged.
    def interrupt_receipt(receipt):
        assert counters(db) == {("full", "equal"): 1}
        assert [r[0] for r in db.query("SELECT reason FROM builtin_shadow_taints")] == [
            "worker_failed"
        ]
        raise KeyboardInterrupt

    with monkeypatch.context() as fault, pytest.raises(KeyboardInterrupt):
        fault.setattr(ev._Commit, "__call__", interrupt_receipt)
        observer.drain()
    observer.drain()
    assert not observer.finish(deadline=float("inf"))
    with closing(Database(":memory:")) as fresh:
        fresh_copy(db, fresh)
        (boot,) = fresh.query("SELECT boot_id FROM builtin_shadow_boots")
        assert counters(fresh) == {("full", "equal"): 1}
        assert not ev.report_drain_confirmed(fresh, boot[0])
        assert not stopped(fresh)
        assert not reports.retry_due_release_report(fresh, None)
        assert len(fresh.query("SELECT id FROM reports")) == 3
        assert len(fresh.query("SELECT seq FROM events WHERE type='report.created'")) == 3
