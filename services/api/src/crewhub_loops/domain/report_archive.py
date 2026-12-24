"""CL-498 S9: archive, restore, and the daily retention sweep of reports.

* **Archive** keeps a report: it leaves the list, the activity feed and the Dashboard, stays
  readable by its URL (with an "Archived" mark) and is restored by a click. The author or an
  admin archives or restores one report. A bulk archive ("every report of this source older than
  N days") is an admin's: a preview first, then ONE batch (`ab_...`, as the tickets' archive)
  that an admin can undo as a whole.
* **Retention** is the project's setting `report_retention_days`
  (`features.REPORT_RETENTION_DAYS`; its default and its range live there, NOT here). Once a day
  the sweep ARCHIVES, as `system`, the live reports of every live project that are older than
  that setting, in one batch per project; `null` keeps for ever. It NEVER deletes a row: the
  only way a report is removed is a soft delete by its author or an admin
  (`reports.delete_report`). An archived project is left as it is (read-only). At most
  `SWEEP_LIMIT` reports per project per sweep, the oldest first: a larger backlog goes on with
  the next day's sweep."""

import hashlib
import logging
import sqlite3
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit, role_asks
from crewhub_loops.domain.archive import new_batch_id
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.features import REPORT_RETENTION_DAYS, feature_value
from crewhub_loops.domain.projects import get_project, require_active_project
from crewhub_loops.domain.reports import SOURCES, SYSTEM, get_report
from crewhub_loops.domain.schedule import install_zone
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.timeutil import now_iso, to_iso, utcnow

logger = logging.getLogger(__name__)

SWEEP_LIMIT = 1000  # reports one project loses to the archive in one sweep
BATCH_MAX = 1000  # reports one bulk archive may take
OLDER_MIN, OLDER_MAX = 7, 3650  # days, as the setting's own range
DAY_KEY = (
    "report_retention:"  # + the project id: `meta` holds the calendar day that project was swept
)
PROJECTS_PER_TICK = 25  # projects one call of the sweep takes; the rest follow on the next ticks


def _archive_tx(tx: Tx, report: sqlite3.Row, actor_id: str, batch: str | None) -> bool:
    """Archive one live report in the caller's transaction; False when it already is."""
    cur = tx.execute(
        "UPDATE reports SET archived_at = ?, archive_batch = ? WHERE id = ? AND archived_at IS NULL"
        " AND deleted_at IS NULL",
        (now_iso(), batch, report["id"]),
    )
    if cur.rowcount != 1:
        return False
    tx.emit(
        "report.archived",
        actor_id=actor_id,
        project_id=str(report["project_id"]),
        payload={"reportId": report["id"], "number": report["number"], "batch": batch},
    )
    return True


def _restore_tx(tx: Tx, report: sqlite3.Row, actor_id: str) -> bool:
    cur = tx.execute(
        "UPDATE reports SET archived_at = NULL, archive_batch = NULL"
        " WHERE id = ? AND archived_at IS NOT NULL",
        (report["id"],),
    )
    if cur.rowcount != 1:
        return False
    tx.emit(
        "report.restored",
        actor_id=actor_id,
        project_id=str(report["project_id"]),
        payload={"reportId": report["id"], "number": report["number"]},
    )
    return True


def _may_change(report: sqlite3.Row, actor_id: str, is_admin: bool) -> None:
    if report["author_id"] != actor_id and not is_admin:
        raise ApiError("forbidden", "Only the author or an admin can archive or restore a report")


def archive_report(
    db: Database, bus: Bus | None, slug: str, number: int, *, actor_id: str, is_admin: bool
) -> sqlite3.Row:
    """The author or an admin archives one report; one that is archived already is returned."""
    with write_tx(db, bus) as tx:
        report = get_report(tx, slug, number)
        require_active_project(tx, str(report["project_id"]))
        _may_change(report, actor_id, is_admin)
        if _archive_tx(tx, report, actor_id, None):
            role_asks.ask(
                tx,
                actor_id,
                "project.reports_change",
                str(report["project_id"]),
                on=("report", str(report["id"])),
            )
            audit.record(
                tx,
                actor_id=actor_id,
                action="report.archive",
                target_id=str(report["id"]),
                outcome="archived",
                evidence={"number": number, "project": slug},
            )
        return get_report(tx, slug, number)


def restore_report(
    db: Database, bus: Bus | None, slug: str, number: int, *, actor_id: str, is_admin: bool
) -> sqlite3.Row:
    with write_tx(db, bus) as tx:
        report = get_report(tx, slug, number)
        require_active_project(tx, str(report["project_id"]))
        _may_change(report, actor_id, is_admin)
        if _restore_tx(tx, report, actor_id):
            role_asks.ask(
                tx,
                actor_id,
                "project.reports_change",
                str(report["project_id"]),
                on=("report", str(report["id"])),
            )
            audit.record(
                tx,
                actor_id=actor_id,
                action="report.restore",
                target_id=str(report["id"]),
                outcome="restored",
                evidence={"number": number, "project": slug},
            )
        return get_report(tx, slug, number)


# -- bulk: a preview, then one batch an admin can undo ------------------------------------------


def _older_than(days: int) -> str:
    if not OLDER_MIN <= days <= OLDER_MAX:
        raise ApiError(
            "validation_error",
            f"Older than {OLDER_MIN} to {OLDER_MAX} days",
            {"field": "olderThanDays", "min": OLDER_MIN, "max": OLDER_MAX},
        )
    return to_iso(utcnow() - timedelta(days=days))


def _matching(
    reader: Reader, project_id: str, cutoff: str, source: str | None, limit: int
) -> list[sqlite3.Row]:
    if source is not None and source not in SOURCES:
        raise ApiError("validation_error", "Unknown source", {"field": "source"})
    where = "project_id = ? AND deleted_at IS NULL AND archived_at IS NULL AND created_at < ?"
    params: list[Any] = [project_id, cutoff]
    if source is not None:
        where += " AND source = ?"
        params.append(source)
    return reader.query(
        f"SELECT * FROM reports WHERE {where} ORDER BY rowid LIMIT ?",  # noqa: S608
        (*params, limit),
    )


def preview(
    reader: Reader, slug: str, *, older_than_days: int, source: str | None = None
) -> tuple[int, list[sqlite3.Row]]:
    """(how many live reports a bulk archive would take, every one of them, at most `BATCH_MAX`).
    Writes nothing. The confirm binds THESE reports and their versions (`archive_older`)."""
    project = get_project(reader, slug)
    found = _matching(reader, str(project["id"]), _older_than(older_than_days), source, BATCH_MAX)
    return len(found), found


def digest_of(rows: list[sqlite3.Row]) -> str:
    """A short fingerprint of what a preview shows (the project, the numbers and their versions): a
    person who read the preview confirms THIS set, and a command can check it is still the same."""
    lines = sorted(f"{r['project_id']}:{r['number']}:{r['version']}" for r in rows)
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:16]


def archive_older(
    db: Database,
    bus: Bus | None,
    slug: str,
    *,
    older_than_days: int,
    source: str | None,
    reviewed: dict[int, int],
    actor_id: str,
    is_admin: bool,
) -> tuple[str, int, list[int], list[int]]:
    """An admin archives, as ONE batch, exactly the reports a preview showed: `reviewed` maps each
    report number of the preview to the version it had. A report that was EDITED since (another
    version) or that was ADDED since (it matches now, it was not in the preview) is not archived and
    is named in the answer. Returns (batch id, count, changed numbers, added numbers)."""
    if not is_admin:
        raise ApiError("forbidden", "Only an admin archives reports in bulk")
    if not reviewed:
        raise ApiError("validation_error", "Name the reports of the preview", {"field": "reports"})
    with write_tx(db, bus) as tx:
        project = get_project(tx, slug)
        require_active_project(tx, str(project["id"]))
        rows = _matching(tx, str(project["id"]), _older_than(older_than_days), source, BATCH_MAX)
        role_asks.ask(tx, actor_id, "project.reports_bulk", str(project["id"]))
        batch = new_batch_id()
        count, changed, added = 0, [], []
        for r in rows:
            number, version = int(r["number"]), int(r["version"])
            if number not in reviewed:
                added.append(number)
            elif reviewed[number] != version:
                changed.append(number)
            elif _archive_tx(tx, r, actor_id, batch):
                count += 1
        audit.record(
            tx,
            actor_id=actor_id,
            action="report.archive_batch",
            target_id=batch,
            outcome="archived",
            evidence={
                "count": count,
                "batch": batch,
                "project": slug,
                "olderThanDays": older_than_days,
                "source": source,
            },
        )
        return batch, count, changed, added


def restore_batch(
    db: Database, bus: Bus | None, slug: str, batch: str, *, actor_id: str, is_admin: bool
) -> int:
    """An admin undoes a whole batch (a bulk archive, or a retention sweep's). Returns the count."""
    if not is_admin:
        raise ApiError("forbidden", "Only an admin restores a batch")
    with write_tx(db, bus) as tx:
        project = get_project(tx, slug)
        require_active_project(tx, str(project["id"]))
        rows = tx.query(
            "SELECT * FROM reports WHERE project_id = ? AND archive_batch = ?"
            " AND archived_at IS NOT NULL AND deleted_at IS NULL",
            (project["id"], batch),
        )
        count = sum(1 for r in rows if _restore_tx(tx, r, actor_id))
        if not rows:
            raise ApiError("not_found", "No archived reports in that batch")
        role_asks.ask(tx, actor_id, "project.reports_bulk", str(project["id"]))
        audit.record(
            tx,
            actor_id=actor_id,
            action="report.restore_batch",
            target_id=batch,
            outcome="restored",
            evidence={"count": count, "batch": batch, "project": slug},
        )
        return count


# -- retention: the daily sweep -----------------------------------------------------------------


_zone: ZoneInfo | None = None


def _today(moment: datetime) -> str:
    """The calendar day of `moment` in the install's zone (`schedule.install_zone`, the server's
    own, read once per process like the scheduled tasks read it)."""
    global _zone  # noqa: PLW0603 - the zone is read once
    if _zone is None:
        _zone = install_zone()
    return moment.astimezone(_zone).date().isoformat()


def _sweep_project(
    db: Database, bus: Bus | None, project: sqlite3.Row, moment: datetime, day: str
) -> int:
    """ONE transaction for ONE project: archive its old reports AND stamp the day, together. A
    retry, a second watchdog or a crash after the commit finds the day done and writes nothing; a
    crash before it rolls everything back (nothing archived, nothing stamped; tried next tick)."""
    with write_tx(db, bus) as tx:
        key = f"{DAY_KEY}{project['id']}"
        stamped = tx.query_one("SELECT value FROM meta WHERE key = ?", (key,))
        live = tx.query_one(
            "SELECT 1 FROM projects WHERE id = ? AND archived_at IS NULL", (project["id"],)
        )
        if live is None or (stamped is not None and str(stamped["value"]) >= day):
            return 0  # swept today, or a LATER day was swept (the clock went back): never overwrite
        count = 0
        days = feature_value(tx, str(project["id"]), REPORT_RETENTION_DAYS)
        if isinstance(days, int) and not isinstance(days, bool):  # null: keep for ever
            cutoff = to_iso(moment - timedelta(days=days))
            rows = _matching(tx, str(project["id"]), cutoff, None, SWEEP_LIMIT)
            batch = new_batch_id()
            count = sum(1 for r in rows if _archive_tx(tx, r, SYSTEM, batch))
            if count:
                audit.record(
                    tx,
                    actor_id=SYSTEM,
                    action="report.retention",
                    target_id=batch,
                    outcome="archived",
                    evidence={
                        "count": count,
                        "batch": batch,
                        "project": str(project["slug"]),
                        "days": days,
                    },
                )
        tx.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
            " updated_at = excluded.updated_at",
            (key, day, now_iso()),
        )
        return count


def sweep_retention(db: Database, bus: Bus | None, now: datetime | None = None) -> dict[str, int]:
    """Archive (never delete) the live reports older than each live project's
    `report_retention_days`, as `system`, at most once per project per CALENDAR DAY (the day is
    stamped in `meta` in the same transaction as that project's archive). One transaction per
    project, at most `PROJECTS_PER_TICK` projects per call: the rest follow on the next ticks of the
    same day. A project whose setting is `null` keeps everything (and is stamped all the same).
    Returns {slug: how many}."""
    moment = now or utcnow()
    day = _today(moment)
    pending = db.query(
        "SELECT p.id, p.slug FROM projects p LEFT JOIN meta m ON m.key = ? || p.id"
        " WHERE p.archived_at IS NULL AND (m.value IS NULL OR m.value != ?) ORDER BY p.id LIMIT ?",
        (DAY_KEY, day, PROJECTS_PER_TICK),
    )
    done: dict[str, int] = {}
    for project in pending:
        count = _sweep_project(db, bus, project, moment, day)
        if count:
            done[str(project["slug"])] = count
    if done:
        logger.info("reports: retention archived %s", done)
    return done
