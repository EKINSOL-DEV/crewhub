"""Drain committed reports through the existing SDK 2 reader, entirely in memory."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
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
