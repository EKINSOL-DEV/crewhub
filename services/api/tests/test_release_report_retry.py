"""A delayed report may use only an eligible publication's original facts."""

from datetime import UTC, datetime, timedelta

import pytest

import test_release_report_candidate as candidate
from crewhub_loops.api.bus import Bus
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import reports
from crewhub_loops.domain.features import RELEASE_REPORT, RELEASES
from crewhub_loops.timeutil import to_iso
from test_bundled_builtins import removal
from test_report_system import _published_release, _report_after

db = candidate.db
NOW = datetime(2026, 3, 5, tzinfo=UTC)


def _failed(db: Database, monkeypatch: pytest.MonkeyPatch, number: int = 1) -> str:
    release = _published_release(db, number, f"v{number}", ["First"])
    with monkeypatch.context() as scoped:
        scoped.setattr(reports, "utcnow", lambda: NOW)
        scoped.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 0)
        _report_after(db, release)
    assert _pending(db, release) == (f"v{number}", 0, to_iso(NOW + timedelta(minutes=1)))
    return release


def _pending(db: Database, release: str) -> tuple[object, ...]:
    (row,) = db.query(
        "SELECT report_retry_label, report_retry_step, report_retry_at FROM releases WHERE id = ?",
        (release,),
    )
    return tuple(row)


@pytest.mark.parametrize("reason", [RELEASE_REPORT, RELEASES, "archived", "removed"])
def test_a_paused_report_waits_without_losing_its_original_label(
    db: Database, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    release = _failed(db, monkeypatch)
    with db.write() as conn:
        conn.execute("UPDATE releases SET version = 'v2' WHERE id = ?", (release,))
        if reason == "archived":
            conn.execute("UPDATE projects SET archived_at = ?", (to_iso(NOW),))
        elif reason == "removed":
            removal(conn, "r1", candidate.FEATURE, 1)
        else:
            assert (
                conn.execute(
                    "UPDATE project_features SET value = 'false' WHERE key = ?", (reason,)
                ).rowcount
                == 1
            )
    bus = Bus()
    clock = NOW + timedelta(minutes=1)
    monkeypatch.setattr(reports, "utcnow", lambda: clock)
    assert reports.retry_due_release_report(db, bus)
    assert not reports.retry_due_release_report(db, bus)
    assert not db.query("SELECT id FROM reports")
    assert bus.version == 0
    assert _pending(db, release) == ("v1", 0, to_iso(clock + timedelta(minutes=5)))
    with db.write() as conn:
        if reason == "archived":
            conn.execute("UPDATE projects SET archived_at = NULL")
        elif reason == "removed":
            conn.execute("UPDATE bundled_removals SET restored_at = 'later', restored_by = 'u1'")
        else:
            conn.execute("UPDATE project_features SET value = 'true' WHERE key = ?", (reason,))
    clock += timedelta(minutes=5)
    assert reports.retry_due_release_report(db, bus)
    assert not reports.retry_due_release_report(db, bus)
    (report,) = db.query("SELECT title FROM reports")
    assert report["title"] == "Release v1"
    assert bus.version == 1 and _pending(db, release) == (None, None, None)


@pytest.mark.parametrize("other", ["deleted", "existing", "hidden"])
def test_no_announcement_for_a_tombstone_or_any_previously_saved_report(
    db: Database, monkeypatch: pytest.MonkeyPatch, other: str
) -> None:
    release = _failed(db, monkeypatch)
    if other == "deleted":
        with db.write() as conn:
            conn.execute("UPDATE releases SET deleted_at = ? WHERE id = ?", (to_iso(NOW), release))
    else:
        reports.create_report(
            db,
            None,
            "demo",
            actor_id="system",
            title="Original",
            summary="Already saved",
            body=None,
            source="release",
            source_ref=release,
        )
        if other == "hidden":
            reports.delete_report(db, None, "demo", 1, actor_id="system", is_admin=False)
    bus = Bus()
    monkeypatch.setattr(reports, "utcnow", lambda: NOW + timedelta(minutes=1))
    before = db.query("SELECT * FROM reports")
    events = db.query("SELECT * FROM events")
    assert reports.retry_due_release_report(db, bus)
    assert not reports.retry_due_release_report(db, bus)
    assert _pending(db, release) == (None, None, None)
    assert (
        db.query("SELECT * FROM reports") == before and db.query("SELECT * FROM events") == events
    )
    assert bus.version == 0


def test_a_failing_retry_backs_off_and_leaves_the_next_entry_due(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _failed(db, monkeypatch)
    second = _failed(db, monkeypatch, 2)
    _published_release(db, 3, "v3", ["Earlier release without a report"])
    clock = NOW + timedelta(minutes=1)
    monkeypatch.setattr(reports, "utcnow", lambda: clock)
    with monkeypatch.context() as scoped:
        scoped.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 0)
        assert reports.retry_due_release_report(db, None)
    assert _pending(db, first) == ("v1", 1, to_iso(clock + timedelta(minutes=2)))
    assert reports.retry_due_release_report(db, None)
    assert _pending(db, second) == (None, None, None)
    with monkeypatch.context() as scoped:
        scoped.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 0)
        clock += timedelta(minutes=2)
        for minutes in (4, 8, 16, 32, 60, 60):
            assert reports.retry_due_release_report(db, None)
            assert not reports.retry_due_release_report(db, None)
            clock += timedelta(minutes=minutes)
            assert _pending(db, first)[2] == to_iso(clock)
    assert reports.retry_due_release_report(db, None)
    assert not reports.retry_due_release_report(db, None)
    assert [
        r["source_ref"] for r in db.query("SELECT source_ref FROM reports ORDER BY number")
    ] == [
        second,
        first,
    ]


def test_a_removal_before_publication_prevents_an_announcement_or_retry(
    db: Database,
) -> None:
    with db.write() as conn:
        removal(conn, "r1", candidate.FEATURE, 1)
    release = _published_release(db, 1, "v1", ["First"])
    _report_after(db, release)
    assert not db.query("SELECT id FROM reports")
    assert _pending(db, release) == (None, None, None)


@pytest.mark.parametrize("missing", ["label", "step"])
def test_a_partial_retry_never_reconstructs_an_edited_release_or_blocks_the_next(
    db: Database, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    first = _failed(db, monkeypatch)
    second = _failed(db, monkeypatch, 2)
    with db.write() as conn:
        conn.execute(
            "UPDATE releases SET version = 'edited', report_retry_label = ?, report_retry_step = ?"
            " WHERE id = ?",
            (None if missing == "label" else "v1", None if missing == "step" else 0, first),
        )
    monkeypatch.setattr(reports, "utcnow", lambda: NOW + timedelta(hours=1))
    assert reports.retry_due_release_report(db, None)
    (report,) = db.query("SELECT source_ref FROM reports")
    assert report["source_ref"] == second
    assert not reports.retry_due_release_report(db, None)
    assert reports.publication_facts(db, first) is None
