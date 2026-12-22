"""Only a committed automatic report can reach its own comparison queue."""

import sqlite3
from contextlib import closing
from dataclasses import asdict

import pytest

from crewhub_loops.api.bus import Bus
from crewhub_loops.db.connection import Database, WriteDropped, commit_guard
from crewhub_loops.domain import releases, report_input, reports
from test_park_kept_every_writer import world
from test_release_report_candidate import refuse_full_text_once
from test_release_report_loader import assert_loaded_report
from test_release_report_recovery import _at, _draft, _publish


@pytest.mark.parametrize("retry", [False, True])
def test_one_snapshot_of_the_saved_attempt_after_commit(
    monkeypatch: pytest.MonkeyPatch, retry: bool
) -> None:
    db, project = world()
    with closing(db):
        draft = _draft(db, monkeypatch)
        queue = report_input.ReportInput(db)
        bus = Bus()
        (member,) = releases.release_members(db, draft["id"])
        with db.write() as conn:
            conn.execute(
                "UPDATE release_tickets SET title = ? WHERE release_id = ?",
                ("Shipped " + "a1" * 20, draft["id"]),
            )
        if retry:
            _publish(db, bus, draft, target=queue)  # quota exhausted
            assert queue.take() is None
            with db.write() as conn:
                conn.execute("UPDATE releases SET version = '2.0.0' WHERE id = ?", (draft["id"],))
            _at(monkeypatch, 60)
            attempts = refuse_full_text_once(monkeypatch, after_write=True)
        monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 1)

        def before_commit(conn: sqlite3.Connection) -> None:
            assert conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 1
            assert queue.take() is None

        guard = commit_guard.set(before_commit)
        try:
            if retry:
                assert reports.retry_due_release_report(db, bus, target=queue)
                assert len(attempts) == 2
            else:
                _publish(db, bus, draft, target=queue)
        finally:
            commit_guard.reset(guard)
        _publish(db, bus, draft, target=queue)  # idempotent
        assert not reports.retry_due_release_report(db, bus, target=queue)
        assert queue.seal(1.0)  # neither no-op left its producer active
        (saved,) = db.query("SELECT title, summary, body_json, body_text FROM reports")
        sample = queue.take()
        assert sample is not None
        assert asdict(sample) == {
            "project_id": project,
            "label": "1.2.3",
            "day": "2026-03-01",
            "count": 1,
            "members": ((member["key"], "" if retry else "Shipped [redacted]"),),
            "keys_only": retry,
            "saved": tuple(saved),
        }
        assert ("Shipped" in saved["body_text"]) is not retry
        assert queue.take() is None and queue.losses() == {}
        assert bus.version == (2 if retry else 1)
        assert_loaded_report(db, sample, 1, keys_only=sample.keys_only)


def test_smoke_only_publication_has_no_comparison_or_loss(monkeypatch: pytest.MonkeyPatch) -> None:
    db, _ = world()
    with closing(db):
        draft = _draft(db, monkeypatch)
        monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 1)
        queue = report_input.ReportInput(db)
        with db.write() as conn:
            conn.execute(
                "INSERT INTO ticket_labels (ticket_id, label_id)"
                " SELECT ticket_id, 'lb_smoke' FROM release_tickets WHERE release_id = ?",
                (draft["id"],),
            )
        published = _publish(db, Bus(), draft, target=queue)
        assert published["state"] == "published" and published["report_retry_at"] is None
        assert not db.query("SELECT id FROM reports")
        assert queue.take() is None and queue.losses() == {}


@pytest.mark.parametrize("abort", [WriteDropped, RuntimeError])
def test_rollback_after_saving_never_offers_a_report(
    monkeypatch: pytest.MonkeyPatch, abort: type[Exception]
) -> None:
    db, _ = world()
    with closing(db):
        draft = _draft(db, monkeypatch)
        monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 1)
        queue = report_input.ReportInput(db)
        bus = Bus()

        def reject(conn: sqlite3.Connection) -> None:
            assert conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 1
            raise abort("rollback")

        guard = commit_guard.set(reject)
        try:
            if abort is WriteDropped:
                _publish(db, bus, draft, target=queue)
            else:
                with pytest.raises(RuntimeError, match="rollback"):
                    _publish(db, bus, draft, target=queue)
        finally:
            commit_guard.reset(guard)
        assert queue.take() is None and queue.losses() == {}
        assert not db.query("SELECT id FROM reports") and bus.version == 0
        assert queue.seal(1.0)  # rollback never calls the after-commit hook


@pytest.mark.parametrize("failure", ["closing", "foreign", "failed", "full"])
def test_a_lost_comparison_leaves_the_report_and_notification_intact(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, failure: str
) -> None:
    db, _ = world()
    with closing(db), closing(Database(":memory:")) as other:
        draft = _draft(db, monkeypatch)
        monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 1)
        queue = report_input.ReportInput(other if failure == "foreign" else db)
        bus = Bus()

        def fail(*args: object) -> None:
            raise RuntimeError("private sample")

        def before_commit(conn: sqlite3.Connection) -> None:
            if failure == "closing":
                queue.close()

        if failure == "failed":
            refuse_full_text_once(monkeypatch, after_write=True)
            monkeypatch.setattr(queue._items, "put_nowait", fail)
        if failure == "full":
            prior = report_input.ReportSample(
                "project", "prior", "2026-02-28", 0, (), False, ("", "", "", "")
            )
            for _ in range(report_input.CAPACITY):
                queue._items.put_nowait(prior)
        guard = commit_guard.set(before_commit)
        try:
            _publish(db, bus, draft, target=queue)
        finally:
            commit_guard.reset(guard)
        (saved,) = db.query("SELECT title FROM reports")
        (created,) = db.query("SELECT seq FROM events WHERE type = 'report.created'")
        assert saved["title"] == "Release 1.2.3"
        assert (bus.version, bus.last_seq) == (1, created["seq"])
        assert "private sample" not in caplog.text
        kind = "keys_only" if failure == "failed" else "full"
        assert queue.losses() == {kind: 1}
        if failure == "full":
            assert all(queue.take() is prior for _ in range(report_input.CAPACITY))
        assert queue.take() is None


def test_only_an_explicit_target_can_receive_work_and_close_keeps_earlier_samples(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, _ = world()
    with closing(db):
        draft = _draft(db, monkeypatch)
        monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 1)
        target = report_input.ReportInput(db)
        other = report_input.ReportInput(db)
        _publish(db, Bus(), draft, target=target)
        target.close()
        target.close()
        sample = target.take()
        assert sample is not None and sample.saved[0] == "Release 1.2.3"
        assert target.take() is None and target.losses() == {}
        assert other.take() is None and other.losses() == {}
