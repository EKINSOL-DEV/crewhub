"""CL-498 S7: reports in the Dashboard's activity feed, with a Reports filter. A written report and a comment on it are rows (the
system's release report too, by default); the filter keeps only them; a report that is deleted or archived, and a comment that is
deleted, leave the feed (the same `visible_clause` as the list); a report's edit is no row. In memory."""

from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import activity, reports
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID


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
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES ('pr_1', 'demo', 'DM', 'Demo', 'lead', ?, ?)",
            (now, now),
        )
    return db


def _body(words: str) -> dict[str, object]:
    return {
        "v": 1,
        "profile": "ticket",
        "doc": {
            "type": "doc",
            "content": [{"type": "paragraph", "content": [{"type": "text", "text": words}]}],
        },
    }


def _feed(db: Database, **kw: object) -> list[tuple[str, str | None, str | None]]:
    rows, _ = activity.list_activity(db, limit=50, viewer_id=OWNER_ID, **kw)  # type: ignore[arg-type]
    shown = activity.details(db, rows)
    return [
        (r["type"], d.report.title if (d := shown[int(r["seq"])]).report else None, d.excerpt)
        for r in rows
    ]


def test_reports_are_feed_rows_with_a_filter_and_a_removed_one_leaves() -> None:
    db = _world()
    reports.create_report(
        db, None, "demo", actor_id="lead", title="Weekly", summary="All quiet", body=None
    )
    reports.create_report(
        db,
        None,
        "demo",
        actor_id="system",
        title="Release 1.0",
        summary="Release 1.0 published",
        body=None,
        source="release",
        source_ref="rl_1",
    )
    reports.create_comment(
        db, None, "demo", 1, actor_id=OWNER_ID, body=_body("A question"), body_text="A question"
    )
    mine = _feed(
        db, exclude_system=True
    )  # the default feed hides system rows, but not a system report
    assert ("report.created", "Release 1.0", "Release 1.0 published") in mine and (
        "report.created",
        "Weekly",
        "All quiet",
    ) in mine
    assert ("report.commented", "Weekly", "A question") in mine
    assert (
        _feed(db, types=["reports"], exclude_system=True) == mine
    )  # nothing else in this world; the filter keeps these
    assert _feed(db, types=["comments"]) == []

    reports.update_report(
        db,
        None,
        "demo",
        1,
        actor_id="lead",
        is_admin=False,
        title="Weekly 2",
        summary=None,
        body=None,
    )
    assert len(_feed(db, exclude_system=True)) == len(mine)  # an edit is no row

    with db.write() as conn:
        conn.execute("UPDATE report_comments SET deleted_at = ?", (now_iso(),))
    assert not any(t == "report.commented" for t, _, _ in _feed(db, exclude_system=True))
    reports.delete_report(db, None, "demo", 1, actor_id="lead", is_admin=False)
    assert [
        r for r in _feed(db, exclude_system=True) if r[1] == "Weekly 2"
    ] == []  # a deleted report leaves the feed
    with db.write() as conn:
        conn.execute("UPDATE reports SET archived_at = ? WHERE number = 2", (now_iso(),))
    assert _feed(db, exclude_system=True) == []  # and so does an archived one
