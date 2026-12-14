"""CL-498 S3: a person's comment on a report reaches the project lead as a delivery with the report pointers (no ticket), and
every step of a delivery's life works for it: claim (the line POINTS, it carries no title and no comment text), the agent's
queue, started, forwarded. The row has no ticket, so a reader that assumes one breaks here (the #509 lesson). In memory."""

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import deliveries, reports
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID

URL = "https://crewhub.example"


def _world() -> Database:
    db = Database(":memory:")
    migrate(db.conn)
    now = now_iso()
    with db.write() as conn:
        for ident, kind in (
            (OWNER_ID, "user"),
            ("lead", "agent"),
            ("worker", "agent"),
            ("postman", "agent"),
        ):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (ident, kind, ident, now),
            )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('lead', 's-lead', 'lead')"
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('worker', 's-w', 'lead')"
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('postman', '', 'router')"
        )
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES ('pr_1', 'demo', 'DM', 'Demo', 'lead', ?, ?)",
            (now, now),
        )
    return db


def _body(words: str) -> dict[str, object]:
    paragraph = {"type": "paragraph", "content": [{"type": "text", "text": words}]}
    return {"v": 1, "profile": "ticket", "doc": {"type": "doc", "content": [paragraph]}}


def test_a_persons_comment_on_a_report_reaches_the_lead_and_the_whole_delivery_road_works() -> None:
    db = _world()
    reports.create_report(
        db, None, "demo", actor_id="worker", title="SECRET-TITLE", summary="s", body=None
    )
    reports.create_comment(
        db,
        None,
        "demo",
        1,
        actor_id=OWNER_ID,
        body=_body("PRIVATE-WORDS"),
        body_text="PRIVATE-WORDS",
    )
    rows = [dict(r) for r in db.query("SELECT * FROM deliveries ORDER BY rowid")]
    # the lead always hears it, and so does the agent that wrote the report
    assert sorted((r["recipient_id"], r["reason"]) for r in rows) == [
        ("lead", "report_comment"),
        ("worker", "report_comment"),
    ]
    assert all(r["ticket_id"] is None and r["report_id"] and r["report_comment_id"] for r in rows)

    # an agent's own comment tells nobody
    reports.create_comment(
        db, None, "demo", 1, actor_id="worker", body=_body("fine"), body_text="fine"
    )
    assert db.query_one("SELECT count(*) AS n FROM deliveries")["n"] == 2  # type: ignore[index]

    got = deliveries.claim(db, None, public_url=URL, actor_id="postman")
    assert got is not None and got["delivery"]["reason"] == "report_comment"  # type: ignore[index]
    line = got["route"]["message"]  # type: ignore[index]
    assert (
        line.startswith("postman: [ev ")
        and "comment on report 1:" in line
        and f" by {OWNER_ID}" in line
    )
    assert (
        "crewhub report show --project demo 1 --comments" in line and "/p/demo/reports/1#c-" in line
    )
    assert (
        "SECRET-TITLE" not in line and "PRIVATE-WORDS" not in line
    )  # it points, it carries no text
    long_row = {
        "event_seq": 1,
        "report_id": got["delivery"]["report_id"],
        "report_comment_id": "rc_" + "X" * 400,
    }  # type: ignore[index]
    capped = deliveries._report_comment_message(db, long_row, "https://" + "h" * 500)  # type: ignore[arg-type]
    assert (
        len(capped) <= deliveries.MAX_DELIVERY_LINE and "--comments" in capped
    )  # the link goes, the pointer stays
    delivery_id, attempt = str(got["delivery"]["id"]), str(got["attempt_id"])  # type: ignore[index]
    recipient = str(got["delivery"]["recipient_id"])  # type: ignore[index]
    assert [r["id"] for r in deliveries.queue(db, recipient)[0]] == [delivery_id]
    deliveries.started(db, None, delivery_id, attempt)
    deliveries.forwarded(db, None, delivery_id, attempt, recipient)
    assert deliveries.get_delivery(db, delivery_id, viewer_id=OWNER_ID)["state"] == "forwarded"
    assert delivery_id in [
        r["id"] for r in deliveries.list_deliveries(db, viewer_id=OWNER_ID)
    ]  # the list shows it

    # a report deleted before its delivery is sent: nothing is left to read, it ends obsolete, unsent
    second = deliveries.claim(db, None, public_url=URL, actor_id="postman")
    assert second is not None
    reports.delete_report(db, None, "demo", 1, actor_id=OWNER_ID, is_admin=True)
    with pytest.raises(ApiError) as stale:
        deliveries.started(db, None, str(second["delivery"]["id"]), str(second["attempt_id"]))  # type: ignore[index]
    assert stale.value.code == "stale_attempt"
    settled = db.query_one(
        "SELECT state, last_error FROM deliveries WHERE id = ?", (second["delivery"]["id"],)
    )  # type: ignore[index]
    assert settled is not None and (settled["state"], settled["last_error"]) == (
        "obsolete",
        "report_gone",
    )
