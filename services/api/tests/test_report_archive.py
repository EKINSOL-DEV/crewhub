"""CL-498 S9: archive, restore and the retention sweep of reports (data that must not be lost). In memory. The sweep ARCHIVES the live
reports older than the project's `report_retention_days` (the registry's 90 when the project has no row, `null` = never), as one batch
per project, in one transaction per project that also stamps the CALENDAR DAY (so a retry or a second watchdog does nothing, and a restored
report is not archived again the same day), and NEVER deletes a row; a bulk archive confirms exactly the reports and versions of its
preview; an admin undoes a batch; only the author or an admin archives one report; an archived project is left alone; an edit leaves its
history."""

from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import report_archive, reports
from crewhub_loops.domain.features import REPORT_RETENTION_DAYS
from crewhub_loops.timeutil import now_iso, to_iso, utcnow
from owner_id import OWNER_ID

NOW = utcnow().replace(
    hour=9, minute=0, second=0, microsecond=0
)  # 9 o'clock UTC: the calendar day does not turn inside a test


def _world() -> Database:
    db = Database(":memory:")
    migrate(db.conn)
    now = now_iso()
    with db.write() as conn:
        for ident, kind in ((OWNER_ID, "user"), ("lead", "agent")):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (ident, kind, ident, now),
            )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('lead', 's', 'lead')"
        )
        for pid, slug, key in (
            ("pr_1", "demo", "DM"),
            ("pr_2", "other", "OT"),
            ("pr_3", "frozen", "FR"),
        ):
            conn.execute(
                "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES (?, ?, ?, ?, 'lead', ?, ?)",
                (pid, slug, key, slug, now, now),
            )
    return db


def _make(db: Database, slug: str, title: str, days_old: int) -> int:
    row = reports.create_report(
        db, None, slug, actor_id="lead", title=title, summary="s", body=None
    )
    with db.write() as conn:
        conn.execute(
            "UPDATE reports SET created_at = ? WHERE id = ?",
            (to_iso(utcnow() - timedelta(days=days_old)), row["id"]),
        )
    return int(row["number"])


def _state(db: Database, slug: str) -> dict[str, bool]:
    return {
        r["title"]: r["archived_at"] is not None
        for r in db.query(
            "SELECT r.title, r.archived_at FROM reports r JOIN projects p ON p.id = r.project_id WHERE p.slug = ?",
            (slug,),
        )
    }


def test_the_sweep_archives_by_the_projects_setting_once_a_day_and_never_deletes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _world()
    for title, days in (("old", 40), ("fresh", 5), ("ancient", 120)):
        _make(db, "demo", title, days)
    _make(db, "other", "ninety-one", 91)
    _make(db, "other", "eighty", 80)
    _make(db, "frozen", "frozen-old", 500)
    with (
        db.write() as conn
    ):  # demo keeps 30 days; other has no row (the registry default, 90); frozen is an archived project
        conn.execute(
            "INSERT INTO project_features (project_id, key, value, revision, updated_at, updated_by) VALUES ('pr_1', ?, '30', 1, ?, 'lead')",
            (REPORT_RETENTION_DAYS, now_iso()),
        )
        conn.execute("UPDATE projects SET archived_at = ? WHERE slug = 'frozen'", (now_iso(),))
    before = db.query_one("SELECT count(*) AS n FROM reports")["n"]  # type: ignore[index]

    monkeypatch.setattr(
        report_archive, "_zone", ZoneInfo("UTC")
    )  # the test day does not depend on the machine
    monkeypatch.setattr(
        report_archive, "PROJECTS_PER_TICK", 1
    )  # a bounded number of projects per call: the rest follow
    first = report_archive.sweep_retention(db, None, NOW)
    second = report_archive.sweep_retention(db, None, NOW)
    assert {**first, **second} == {"demo": 2, "other": 1} and len(first) == 1 and len(second) == 1
    assert report_archive.sweep_retention(db, None, NOW) == {}
    assert _state(db, "demo") == {"old": True, "fresh": False, "ancient": True}
    assert _state(db, "other") == {"ninety-one": True, "eighty": False}
    assert _state(db, "frozen") == {"frozen-old": False}  # an archived project is left as it is
    assert db.query_one("SELECT count(*) AS n FROM reports")["n"] == before  # type: ignore[index]  # nothing is deleted
    assert db.query_one("SELECT count(*) AS n FROM reports WHERE deleted_at IS NOT NULL")["n"] == 0  # type: ignore[index]
    batches = {
        r["archive_batch"]
        for r in db.query("SELECT archive_batch FROM reports WHERE archived_at IS NOT NULL")
    }
    assert len(batches) == 2 and all(
        b and b.startswith("ab_") for b in batches
    )  # one batch per project

    # the day is stamped per project in the transaction of its archive: the same calendar day does nothing, a retry too
    _make(db, "demo", "late", 200)
    assert (
        report_archive.sweep_retention(db, None, NOW + timedelta(hours=10)) == {}
        and _state(db, "demo")["late"] is False
    )
    demo_batch = next(
        b
        for b in batches
        if db.query_one(
            "SELECT 1 FROM reports r JOIN projects p ON p.id = r.project_id WHERE p.slug = 'demo' AND r.archive_batch = ?",
            (b,),
        )
    )
    assert (
        report_archive.restore_batch(db, None, "demo", demo_batch, actor_id=OWNER_ID, is_admin=True)
        == 2
    )
    assert report_archive.sweep_retention(db, None, NOW + timedelta(hours=11)) == {} and not any(
        _state(db, "demo").values()
    )  # not re-archived today
    assert report_archive.sweep_retention(db, None, NOW + timedelta(days=1)) == {
        "demo": 3
    }  # the next day it is swept again
    assert (
        report_archive.sweep_retention(db, None, NOW) == {}
    )  # a tick of an OLDER day (the clock went back) does nothing
    stamp = db.query_one("SELECT value FROM meta WHERE key = ?", (f"{report_archive.DAY_KEY}pr_1",))
    assert (
        stamp is not None and stamp["value"] == (NOW + timedelta(days=1)).date().isoformat()
    )  # and never overwrites the later stamp

    with db.write() as conn:  # `null` keeps for ever
        conn.execute("UPDATE project_features SET value = 'null' WHERE project_id = 'pr_1'")
    _make(db, "demo", "very old", 2000)
    assert report_archive.sweep_retention(db, None, NOW + timedelta(days=2)) == {}
    assert _state(db, "demo")["very old"] is False


def test_who_archives_restores_a_bulk_confirm_binds_its_preview_and_an_edit_leaves_history() -> (
    None
):
    db = _world()
    number = _make(db, "demo", "mine", 1)
    with pytest.raises(ApiError):
        report_archive.archive_report(
            db, None, "demo", number, actor_id=OWNER_ID, is_admin=False
        )  # not the author, not an admin
    assert report_archive.archive_report(db, None, "demo", number, actor_id="lead", is_admin=False)[
        "archived_at"
    ]
    assert (
        report_archive.restore_report(db, None, "demo", number, actor_id=OWNER_ID, is_admin=True)[
            "archived_at"
        ]
        is None
    )

    numbers = {
        title: _make(db, "demo", title, days) for title, days in (("a", 50), ("b", 60), ("c", 3))
    }
    count, shown = report_archive.preview(db, "demo", older_than_days=30)
    assert count == 2 and {r["title"] for r in shown} == {"a", "b"}
    reviewed = {int(r["number"]): int(r["version"]) for r in shown}
    with pytest.raises(ApiError):  # an admin's
        report_archive.archive_older(
            db,
            None,
            "demo",
            older_than_days=30,
            source=None,
            reviewed=reviewed,
            actor_id="lead",
            is_admin=False,
        )
    reports.update_report(
        db,
        None,
        "demo",
        numbers["a"],
        actor_id="lead",
        is_admin=False,
        title="a edited",
        summary=None,
        body=None,
    )  # after the preview
    new = _make(db, "demo", "new", 99)  # old enough, but not in the preview
    batch, done, changed, added = report_archive.archive_older(
        db,
        None,
        "demo",
        older_than_days=30,
        source=None,
        reviewed=reviewed,
        actor_id=OWNER_ID,
        is_admin=True,
    )
    assert (done, changed, added) == (
        1,
        [numbers["a"]],
        [new],
    )  # only b: the edited and the new one are named and left alone
    state = _state(db, "demo")
    assert state["b"] and not state["a edited"] and not state["new"]
    with pytest.raises(ApiError):
        report_archive.restore_batch(db, None, "demo", batch, actor_id="lead", is_admin=False)
    assert (
        report_archive.restore_batch(db, None, "demo", batch, actor_id=OWNER_ID, is_admin=True) == 1
    )
    assert not any(_state(db, "demo").values())

    report = reports.get_report(db, "demo", numbers["a"])
    assert [r["title"] for r in reports.list_revisions(db, str(report["id"]))] == [
        "a"
    ]  # the previous title is kept
