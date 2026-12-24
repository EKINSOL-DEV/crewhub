"""One release report retry per ordinary watchdog tick, with no background threads."""

import logging
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest

from crewhub_loops.api.bus import Bus
from crewhub_loops.db.connection import Database, WriteDropped, commit_guard
from crewhub_loops.domain import activity, automation_run, automations, reports
from crewhub_loops.domain.features import RELEASE_REPORT, RELEASES
from crewhub_loops.domain.releases import get_release
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import to_iso
from crewhub_loops.watchdog import Watchdog, runner
from test_bundled_builtins import removal
from test_park_kept_every_writer import world
from test_release_report_recovery import PUBLISHED, _at, _draft, _publish
from test_release_report_retry import _pending
from test_report_system import _published_release, _report_after


@pytest.fixture
def scheduled(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Isolate unrelated process-wide queues and count the work following recovery."""
    monkeypatch.setattr(runner.reader_log, "flush", Mock())
    monkeypatch.setattr(runner.automation_quiet, "tick", Mock())
    monkeypatch.setattr(runner.scheduled_tasks, "FAST_WANTED", threading.Event())
    later = Mock()
    monkeypatch.setattr(Watchdog, "_scheduled", later)
    return later


@pytest.fixture
def pending(monkeypatch: pytest.MonkeyPatch, scheduled: Mock) -> Iterator[tuple[Database, str]]:
    db, _ = world()
    with closing(db):
        draft = _draft(db, monkeypatch)
        published = _publish(db, Bus(), draft)
        assert _pending(db, published["id"]) == ("1.2.3", 0, to_iso(moment(60)))
        monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 2)
        yield db, published["id"]


def moment(seconds: int) -> datetime:
    return PUBLISHED + timedelta(seconds=seconds)


def tick(worker: Watchdog, patch: pytest.MonkeyPatch, seconds: int) -> None:
    _at(patch, seconds)
    worker.run_once(now=moment(seconds))


def deliveries(db: Database) -> tuple[list[sqlite3.Row], list[sqlite3.Row]]:
    return (
        db.query("SELECT * FROM deliveries ORDER BY id"),
        db.query("SELECT * FROM events WHERE type='delivery.created' ORDER BY seq"),
    )


@pytest.mark.parametrize("reason", [RELEASE_REPORT, RELEASES, "archived", "removed"])
def test_a_pause_then_a_restart_preserves_the_publication_and_its_deliveries(
    pending: tuple[Database, str], monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    db, rid = pending
    original = deliveries(db)
    assert original[0] and len(original[0]) == len(original[1])
    with db.write() as conn:
        conn.execute("UPDATE releases SET version='edited'")
        if reason == "removed":
            removal(conn, "r1", "release-report", 1)
        elif reason == "archived":
            conn.execute("UPDATE projects SET archived_at=?", (to_iso(moment(1)),))
        else:
            assert (
                conn.execute(
                    "UPDATE project_features SET value='false' WHERE key=?", (reason,)
                ).rowcount
                == 1
            )
    worker = Watchdog(db, Bus(), Settings.model_construct())
    tick(worker, monkeypatch, 120)
    assert _pending(db, rid) == ("1.2.3", 0, to_iso(moment(420)))
    assert not db.query("SELECT id FROM reports") and deliveries(db) == original

    with closing(Database(":memory:")) as fresh:
        with db.exclusive("copy the paused retry") as src, fresh.exclusive("restart") as dst:
            src.backup(dst)
        with fresh.write() as conn:
            if reason == "removed":
                conn.execute(
                    "UPDATE bundled_removals SET restored_by='nick', restored_at=?",
                    (to_iso(moment(121)),),
                )
            elif reason == "archived":
                conn.execute("UPDATE projects SET archived_at=NULL")
            else:
                conn.execute("UPDATE project_features SET value='true' WHERE key=?", (reason,))
        restarted = Watchdog(fresh, Bus(), Settings.model_construct())
        tick(restarted, monkeypatch, 240)
        tick(restarted, monkeypatch, 360)
        assert not fresh.query("SELECT id FROM reports")
        tick(restarted, monkeypatch, 480)
        assert _pending(fresh, rid) == (None, None, None)
        tick(restarted, monkeypatch, 600)
        (saved,) = fresh.query("SELECT id,source_ref,title,body_text FROM reports")
        assert (saved["source_ref"], saved["title"]) == (rid, "Release 1.2.3")
        assert "published on 2026-03-01 (UTC)" in saved["body_text"]
        assert len(fresh.query("SELECT seq FROM events WHERE type='release.published'")) == 1
        assert len(fresh.query("SELECT seq FROM events WHERE type='report.created'")) == 1
        (audit,) = fresh.query("SELECT target_id FROM audit_entries WHERE action='report.create'")
        assert audit[0] == saved["id"]
        assert deliveries(fresh) == original
        assert not fresh.query("SELECT boot_id FROM builtin_shadow_boots")


def test_two_due_records_use_separate_ticks_even_if_the_first_backs_off(
    pending: tuple[Database, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db, first = pending
    _at(monkeypatch, 1)
    second = _published_release(db, 2, "second", ["Another"])
    monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 0)
    _report_after(db, second)
    worker = Watchdog(db, Bus(), Settings.model_construct(watchdog_mode="nudge"))
    tick(worker, monkeypatch, 120)
    assert _pending(db, first) == ("1.2.3", 1, to_iso(moment(240)))
    assert _pending(db, second) == ("second", 0, to_iso(moment(61)))
    monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 2)
    tick(worker, monkeypatch, 240)
    assert _pending(db, second) == (None, None, None)
    assert _pending(db, first) == ("1.2.3", 1, to_iso(moment(240)))
    tick(worker, monkeypatch, 360)
    assert [r[0] for r in db.query("SELECT source_ref FROM reports ORDER BY number")] == [
        second,
        first,
    ]


def test_an_idle_tick_opens_no_report_transaction_and_a_clock_rewind_cannot_run_early(
    pending: tuple[Database, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db, rid = pending
    worker = Watchdog(db, Bus(), Settings.model_construct())
    writes = Mock(wraps=reports.write_tx)
    monkeypatch.setattr(reports, "write_tx", writes)
    tick(worker, monkeypatch, 59)
    writes.assert_not_called()
    # Due at tick start, then the wall clock moved back to +59 before the write lock.
    worker.run_once(now=moment(60))
    writes.assert_called_once()
    assert _pending(db, rid) == ("1.2.3", 0, to_iso(moment(60)))
    tick(worker, monkeypatch, 60)
    assert _pending(db, rid) == (None, None, None)
    assert len(db.query("SELECT id FROM reports")) == 1
    writes.reset_mock()
    tick(worker, monkeypatch, 180)
    writes.assert_not_called()


def test_a_retry_rolls_back_independently_and_recovers_after_backoff(
    pending: tuple[Database, str],
    monkeypatch: pytest.MonkeyPatch,
    scheduled: Mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db, rid = pending
    worker = Watchdog(db, Bus(), Settings.model_construct())
    write = reports._write_publication

    def interrupt(tx, facts):
        assert write(tx, facts) is not None
        raise RuntimeError("private report content")

    with monkeypatch.context() as failure:
        failure.setattr(reports, "_write_publication", interrupt)
        tick(worker, failure, 120)
    assert (
        "release report retry failed (processing)" in caplog.text
        and "private report content" not in caplog.text
    )
    scheduled.assert_called_once_with(moment(120))
    (run,) = db.query("SELECT outcome FROM watchdog_runs")
    assert run[0] != "error"
    assert _pending(db, rid) == ("1.2.3", 1, to_iso(moment(240)))
    assert not db.query("SELECT id FROM reports")
    assert not db.query("SELECT seq FROM events WHERE type='report.created'")
    tick(worker, monkeypatch, 240)
    assert len(db.query("SELECT seq FROM events WHERE type='report.created'")) == 1


def test_a_broken_record_cannot_block_a_later_report(
    pending: tuple[Database, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db, first = pending
    _at(monkeypatch, 1)
    second = _published_release(db, 2, "second", ["Another"])
    with monkeypatch.context() as limited:
        limited.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 0)
        _report_after(db, second)
    read = reports.publication_facts

    def broken(tx, rid):
        if rid == first:
            raise RuntimeError
        return read(tx, rid)

    monkeypatch.setattr(reports, "publication_facts", broken)
    worker = Watchdog(db, Bus(), Settings.model_construct())
    tick(worker, monkeypatch, 120)
    tick(worker, monkeypatch, 240)
    assert _pending(db, second) == (None, None, None)
    assert _pending(db, first) == ("1.2.3", 1, to_iso(moment(240)))
    tick(worker, monkeypatch, 360)
    assert _pending(db, first) == ("1.2.3", 2, to_iso(moment(600)))


def test_another_worker_can_finish_between_rollback_and_backoff(
    pending: tuple[Database, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db, rid = pending
    defer = reports._defer_unchanged_retry
    write = reports._write_publication

    def race(database, due):
        monkeypatch.setattr(reports, "_write_publication", write)
        reports.retry_due_release_report(database, Bus())
        defer(database, due)

    monkeypatch.setattr(reports, "_defer_unchanged_retry", race)
    monkeypatch.setattr(reports, "_write_publication", Mock(side_effect=RuntimeError))
    tick(Watchdog(db, Bus(), Settings.model_construct()), monkeypatch, 120)
    assert _pending(db, rid) == (None, None, None)
    assert len(db.query("SELECT seq FROM events WHERE type='report.created'")) == 1


def test_a_failed_tick_or_a_stop_during_the_probe_never_starts_a_retry(
    pending: tuple[Database, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db, rid = pending
    worker = Watchdog(db, Bus(), Settings.model_construct())
    with monkeypatch.context() as failure:
        failure.setattr(runner.domain, "tick", Mock(side_effect=sqlite3.OperationalError("busy")))
        tick(worker, failure, 120)
    assert _pending(db, rid) == ("1.2.3", 0, to_iso(moment(60)))

    def stop(reader, *, now):
        worker.close()
        return True

    monkeypatch.setattr(reports, "release_report_due", stop)
    tick(worker, monkeypatch, 240)
    assert worker._stop.is_set()
    assert _pending(db, rid) == ("1.2.3", 0, to_iso(moment(60)))


@pytest.mark.parametrize("where", ["waiting for the database", "a report that fails"])
def test_a_stop_during_a_retry_begins_no_further_write_and_the_next_start_delivers(
    pending: tuple[Database, str], monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    db, rid = pending
    worker = Watchdog(db, Bus(), Settings.model_construct())
    with monkeypatch.context() as stopped:
        if where == "waiting for the database":

            def waits(*args, **kwargs):
                worker.close()
                return write_tx(*args, **kwargs)

            stopped.setattr(reports, "write_tx", waits)
        else:

            def fails(tx, facts, **_):
                worker.close()
                raise RuntimeError

            stopped.setattr(reports, "_write_publication", fails)
        tick(worker, stopped, 120)
    assert _pending(db, rid) == ("1.2.3", 0, to_iso(moment(60)))
    assert not db.query("SELECT id FROM reports")
    tick(Watchdog(db, Bus(), Settings.model_construct()), monkeypatch, 240)
    assert _pending(db, rid) == (None, None, None)
    assert len(db.query("SELECT id FROM reports")) == 1


def test_neither_off_mode_nor_the_fast_task_loop_handles_reports(
    pending: tuple[Database, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db, rid = pending
    tick(Watchdog(db, Bus(), Settings.model_construct(watchdog_mode="off")), monkeypatch, 120)
    fast = Watchdog(db, Bus(), Settings.model_construct())
    tasks = runner.scheduled_tasks
    tasks.FAST_WANTED.set()
    monkeypatch.setattr(tasks, "fast_needed", lambda _: True)
    once = Mock(side_effect=lambda *a, **kw: fast._stop.set())
    monkeypatch.setattr(tasks, "tick", once)
    fast._run_fast()
    once.assert_called_once()
    assert _pending(db, rid) == ("1.2.3", 0, to_iso(moment(60)))


def test_a_guarded_tick_can_return_without_committing_the_watchdog_run(
    pending: tuple[Database, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db, rid = pending
    worker = Watchdog(db, Bus(), Settings.model_construct())
    dropped = []

    def drop_run(conn: sqlite3.Connection) -> None:
        if conn.execute("SELECT id FROM watchdog_runs").fetchone():
            dropped.append(True)
            raise WriteDropped

    guard = commit_guard.set(drop_run)
    try:
        tick(worker, monkeypatch, 120)
    finally:
        commit_guard.reset(guard)
    assert dropped == [True] and not db.query("SELECT id FROM watchdog_runs")
    assert _pending(db, rid) == ("1.2.3", 0, to_iso(moment(60)))
    tick(worker, monkeypatch, 240)
    assert _pending(db, rid) == (None, None, None)


def test_bad_retry_sql_and_a_failing_warning_handler_leave_the_watchdog_running(
    pending: tuple[Database, str], monkeypatch: pytest.MonkeyPatch, scheduled: Mock
) -> None:
    db, rid = pending
    worker = Watchdog(db, Bus(), Settings.model_construct())
    warnings = []

    class BrokenHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            warnings.append((record.getMessage(), record.exc_info))
            raise RuntimeError("handler failed")

    with monkeypatch.context() as failure:
        failure.setattr(runner.log, "handlers", [BrokenHandler(level=logging.WARNING)])
        failure.setattr(
            reports,
            "retry_due_release_report",
            Mock(side_effect=sqlite3.ProgrammingError("private binding")),
        )
        tick(worker, failure, 120)
    assert warnings == [("release report retry failed (database)", None)]
    assert not worker._stop.is_set()
    scheduled.assert_called_once_with(moment(120))
    assert _pending(db, rid) == ("1.2.3", 0, to_iso(moment(60)))
    tick(worker, monkeypatch, 240)
    assert _pending(db, rid) == (None, None, None)


def test_a_database_closed_before_recovery_stops_the_runner(
    pending: tuple[Database, str], monkeypatch: pytest.MonkeyPatch, scheduled: Mock
) -> None:
    db, _ = pending
    worker = Watchdog(db, Bus(), Settings.model_construct())
    scheduled.side_effect = lambda _: db.close()
    tick(worker, monkeypatch, 120)
    assert worker._stop.is_set()
    scheduled.assert_called_once_with(moment(120))
    runner.reader_log.flush.assert_called_once_with(db)


def test_stop_during_retention_still_serves_the_due_schedule(
    pending: tuple[Database, str], monkeypatch: pytest.MonkeyPatch, scheduled: Mock
) -> None:
    db, release = pending
    worker = Watchdog(db, Bus(), Settings.model_construct())
    monkeypatch.setattr(worker, "_report_retention", lambda _: worker.close())
    tick(worker, monkeypatch, 120)
    scheduled.assert_called_once_with(moment(120))
    runner.reader_log.flush.assert_called_once_with(db)
    assert _pending(db, release) == ("1.2.3", 0, to_iso(moment(60)))


def test_an_automation_gets_the_hundredth_place_before_report_recovery(
    pending: tuple[Database, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db, release = pending
    monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 100)
    with db.write() as conn:
        conn.execute(
            "WITH RECURSIVE seq(n) AS (VALUES(1) UNION ALL SELECT n+1 FROM seq WHERE n<99)"
            " INSERT INTO reports (id, project_id, number, title, summary, author_id, source, created_at)"
            " SELECT 'rp_prior_' || n, project_id, n, 'Earlier', 'Prior', ?, 'automation', ?"
            " FROM releases CROSS JOIN seq WHERE releases.id = ?",
            (reports.SYSTEM, to_iso(moment(0)), release),
        )

    def quiet(database: Database, bus: Bus, *, now: datetime) -> None:
        with write_tx(database, bus) as tx:
            project = tx.query_one(
                "SELECT p.*, r.ticket_id FROM releases r JOIN projects p ON p.id = r.project_id"
                " WHERE r.id = ?",
                (release,),
            )
            assert project is not None
            automation_run._apply_write_report(
                tx,
                automations.RuleView("au_due", "Due", 0, {"type": "created"}, {}, (), False),
                {"type": "write_report", "title": "Due", "summary": "Scheduled"},
                project["ticket_id"],
                project,
            )

    monkeypatch.setattr(runner.automation_quiet, "tick", quiet)
    tick(Watchdog(db, Bus(), Settings.model_construct()), monkeypatch, 120)
    (last,) = db.query("SELECT source, source_ref FROM reports WHERE number = 100")
    assert tuple(last) == ("automation", "au_due")
    assert _pending(db, release) == ("1.2.3", 1, to_iso(moment(240)))


def test_another_writer_can_resolve_the_due_record_between_the_read_and_the_lock(
    pending: tuple[Database, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db, rid = pending
    original = deliveries(db)
    probe = reports.release_report_due
    winner = Bus()

    def race(reader, *, now):
        assert probe(reader, now=now)
        assert reports.retry_due_release_report(db, winner)
        return True

    monkeypatch.setattr(reports, "release_report_due", race)
    later = Bus()
    tick(Watchdog(db, later, Settings.model_construct()), monkeypatch, 120)
    assert (winner.version, later.version) == (1, 0)
    assert _pending(db, rid) == (None, None, None)
    assert len(db.query("SELECT seq FROM events WHERE type='report.created'")) == 1
    assert deliveries(db) == original


def test_expiry_warns_once_and_leaves_the_next_report_due(
    pending: tuple[Database, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db, release = pending
    week = 7 * 24 * 60 * 60
    assert reports.release_report_due(db, now=moment(week - 1))
    _at(monkeypatch, 120)
    second = _published_release(db, 2, "second", ["Another"])
    with monkeypatch.context() as limited:
        limited.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 0)
        _report_after(db, second)
    warning = Mock()
    monkeypatch.setattr(reports.logger, "warning", warning)
    worker = Watchdog(db, Bus(), Settings.model_construct())
    tick(worker, monkeypatch, week)
    assert _pending(db, second) == (None, None, None)
    assert _pending(db, release) == ("1.2.3", 0, to_iso(moment(60)))
    tick(Watchdog(db, Bus(), Settings.model_construct()), monkeypatch, week + 120)
    assert not reports.release_report_due(db, now=moment(week + 120))
    warning.assert_called_once()  # once, and it says who can still have it written
    said = warning.call_args.args[0] % warning.call_args.args[1:]
    assert release in said and "seven days" in said and "An admin can have it written" in said


def test_a_report_written_later_uses_the_publication_date_without_a_new_activity_row(
    pending: tuple[Database, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db, release = pending
    week = 7 * 24 * 60 * 60
    _at(monkeypatch, week)
    second = _published_release(db, 2, "second", ["Another"])
    _report_after(db, second)
    assert not reports.retry_due_release_report(db, None)
    assert not reports.release_report_due(db, now=moment(week))
    with write_tx(db, None) as tx:
        assert reports.write_given_up_in_tx(tx, get_release(tx, release))
    assert _pending(db, release) == (None, None, None)
    newest, cursor = reports.list_reports(db, limit=1)
    assert cursor and [row["source_ref"] for row in newest] == [second]
    older, end = reports.list_reports(db, limit=1, cursor=cursor)
    assert end is None and [row["source_ref"] for row in older] == [release]
    assert older[0]["created_at"] == to_iso(PUBLISHED)
    assert older[0]["recovered_at"] == to_iso(moment(week))
    rows, _ = activity.list_activity(db, limit=10, types=["reports"])
    assert len(rows) == 1 and newest[0]["id"] in rows[0]["payload"]
    third = _published_release(db, 3, "third", ["Later"])
    _report_after(db, third)
    assert _pending(db, third)[0] == "third"


def test_failed_cleanup_yields_to_the_next_due_release(
    pending: tuple[Database, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db, first = pending
    with db.write() as conn:
        conn.execute("UPDATE releases SET deleted_at = ? WHERE id = ?", (to_iso(moment(1)), first))
    _at(monkeypatch, 1)
    second = _published_release(db, 2, "second", ["Another"])
    with monkeypatch.context() as limited:
        limited.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 0)
        _report_after(db, second)
    worker = Watchdog(db, Bus(), Settings.model_construct())
    with monkeypatch.context() as failure:
        failure.setattr(reports, "_clear_retry", Mock(side_effect=RuntimeError))
        tick(worker, failure, 120)
    assert _pending(db, first) == ("1.2.3", 1, to_iso(moment(240)))
    tick(worker, monkeypatch, 240)
    assert _pending(db, second) == (None, None, None)
    assert _pending(db, first) == ("1.2.3", 1, to_iso(moment(240)))
    tick(worker, monkeypatch, 360)
    assert _pending(db, first) == (None, None, None)
    assert [r[0] for r in db.query("SELECT source_ref FROM reports")] == [second]
