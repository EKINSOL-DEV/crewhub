"""A failed release report follows the publication across a restart or a rollback."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from crewhub_loops import timeutil
from crewhub_loops.api.bodies import sanitize_body
from crewhub_loops.api.bus import Bus
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import release_actions, releases, reports
from crewhub_loops.domain.report_input import ReportInput
from crewhub_loops.domain.tx import Tx
from crewhub_loops.richtext.profiles import BODY_KINDS
from test_park_kept_every_writer import draft_release, world

PUBLISHED = datetime(2026, 3, 1, 23, 59, 30, tzinfo=UTC)
RETRY_FIELDS = ("report_retry_label", "report_retry_at", "report_retry_step")


def _at(monkeypatch: pytest.MonkeyPatch, seconds: int) -> None:
    now = PUBLISHED + timedelta(seconds=seconds)
    monkeypatch.setattr(timeutil, "utcnow", lambda: now)
    monkeypatch.setattr(reports, "utcnow", lambda: now)


def _draft(db: Database, monkeypatch: pytest.MonkeyPatch) -> sqlite3.Row:
    _at(monkeypatch, 0)
    monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 0)
    made, _ = draft_release(db)
    return release_actions.patch_release(
        db,
        None,
        made["id"],
        actor_id="nick",
        is_admin=True,
        revision=made["revision"],
        version_set=True,
        version="1.2.3",
        notes=sanitize_body(BODY_KINDS["release_notes"], None, "Changes", recheck_stored=True),
    )


def _publish(
    db: Database, bus: Bus, draft: sqlite3.Row, *, target: ReportInput | None = None
) -> sqlite3.Row:
    return release_actions.publish_release(
        db,
        bus,
        draft["id"],
        actor_id="nick",
        is_admin=True,
        revision=draft["revision"],
        force=True,
        target=target,
    )


def test_restart_after_quota_exhaustion_recovers_the_original_publication_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database, _ = world()
    with closing(Database(":memory:")) as restarted:
        with closing(database) as db:
            draft = _draft(db, monkeypatch)
            rid = draft["id"]
            published = _publish(db, Bus(), draft)
            assert published["state"] == "published" and not db.query("SELECT id FROM reports")
            assert tuple(published[field] for field in RETRY_FIELDS) == (
                "1.2.3",
                "2026-03-02T00:00:30.000Z",
                0,
            )
            (member,) = releases.release_members(db, rid)
            edited = release_actions.patch_release(
                db,
                None,
                rid,
                actor_id="nick",
                is_admin=True,
                revision=published["revision"],
                version_set=True,
                version="2.0.0",
            )
            with (
                db.exclusive("copy the committed publication") as source,
                restarted.exclusive("start with the committed data only") as target,
            ):
                source.backup(target)

        bus = Bus()
        monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 1)
        _at(monkeypatch, 59)
        assert not reports.retry_due_release_report(restarted, bus)
        assert not restarted.query("SELECT id FROM reports") and bus.version == 0
        _at(monkeypatch, 60)
        assert reports.retry_due_release_report(restarted, bus)
        _at(monkeypatch, 86400)
        assert not reports.retry_due_release_report(restarted, bus)

        release = releases.get_release(restarted, rid)
        assert (release["version"], release["revision"]) == ("2.0.0", edited["revision"])
        assert all(release[field] is None for field in RETRY_FIELDS)
        (saved,) = restarted.query("SELECT * FROM reports")
        assert (saved["source"], saved["source_ref"], saved["author_id"]) == (
            "release",
            rid,
            "system",
        )
        assert saved["title"] == "Release 1.2.3"
        assert saved["body_text"] == (
            f"Release 1.2.3 was published on 2026-03-01 (UTC) with 1 ticket.\n{member['key']} shipped"
        )
        (event,) = restarted.query("SELECT seq FROM events WHERE type = 'report.created'")
        (audit,) = restarted.query(
            "SELECT target_id FROM audit_entries WHERE action = 'report.create'"
        )
        assert audit["target_id"] == saved["id"]
        assert (bus.version, bus.last_seq) == (1, event["seq"])


def test_an_aborted_publication_leaves_no_pending_report(monkeypatch: pytest.MonkeyPatch) -> None:
    after_publish = reports.release_report_after_publish

    def interrupt(tx: Tx, release_id: str) -> None:
        after_publish(tx, release_id)
        assert releases.get_release(tx, release_id)["report_retry_at"] is not None
        raise RuntimeError("interrupted publication")

    database, _ = world()
    with closing(database) as db:
        draft = _draft(db, monkeypatch)
        bus = Bus()
        with monkeypatch.context() as scoped:
            scoped.setattr(reports, "release_report_after_publish", interrupt)
            with pytest.raises(RuntimeError, match="interrupted publication"):
                _publish(db, bus, draft)
        release = releases.get_release(db, draft["id"])
        assert release["state"] == "draft" and release["published_at"] is None
        assert all(release[field] is None for field in RETRY_FIELDS)
        _at(monkeypatch, 86400)
        monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 1)
        assert not reports.retry_due_release_report(db, bus)
        assert not db.query("SELECT id FROM reports")
        assert not db.query(
            "SELECT seq FROM events WHERE type IN ('release.published', 'report.created')"
        )
        assert (bus.version, bus.last_seq) == (0, 0)
