"""CL-772: a lane still blocked 10 minutes after its stored `status_since` opens ONE `blocked_reminder` per blocked stretch. A
worker's lead gets it as a wake; a lane with no lead above it gives the coordinator ONE notice; the coordinator's own lane gives
none (a notice typed into a blocked pane cannot land). In memory, a fixed clock: the lane watch's `ingest` is fed the observations
and the lane tables are the real ones. Made-up names only."""

from datetime import UTC, datetime, timedelta

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.lanes import LaneObservations, ObservedLane, ObservedSession
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import deliveries, lanes, notification_lines
from crewhub_loops.timeutil import to_iso
from owner_id import OWNER_ID
from world_db import migrated

T0 = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)
SESSION = "studio"
# (lane, pane): a worker under `studio-lead`; a lead with no lead above it; the coordinator itself
LANES = (("studio-1", "w1:p1"), ("solo-lead", "w1:p2"), ("chief", "w1:p3"))


def world(mode: str = "nudge") -> Database:
    db = Database(":memory:")
    migrated(db)
    with db.exclusive("test: a PRAGMA is a setting of the connection") as raw:
        raw.execute("PRAGMA foreign_keys = OFF")
    with db.write() as conn:
        for pid, kind in (
            (OWNER_ID, "user"),
            ("team-probe", "agent"),
            ("studio-lead", "agent"),
            ("solo-lead", "agent"),
            ("chief", "agent"),
        ):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (pid, kind, pid, to_iso(T0)),
            )
        for pid, role, coordinator in (
            ("team-probe", "probe", 0),
            ("studio-lead", "lead", 0),
            ("solo-lead", "lead", 0),
            ("chief", "lead", 1),
        ):
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role, disabled, is_coordinator) VALUES (?, ?, ?, 0, ?)",
                (pid, SESSION, role, coordinator),
            )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES (?, 'admin', ?)",
            (OWNER_ID, to_iso(T0)),
        )
        conn.execute(
            "INSERT INTO global_features (key, value, revision, updated_at, updated_by) VALUES ('lane_wakes', ?, 1, ?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (f'"{mode}"', to_iso(T0), OWNER_ID),
        )
    return db


def put(db: Database, at: int, seq: int) -> None:
    """One batch at T0 + `at` seconds: every lane blocked on a question form; the server's clock is the batch's."""
    when = T0 + timedelta(seconds=at)
    rows = [
        ObservedLane(session=SESSION, name=name, pane=pane, agent_session=f"s-{name}", status="blocked", seq=seq, observed_at=to_iso(when),
                     signal={"kind": "question", "rule": "question_form", "observedAt": to_iso(when)}, signal_read=True)  # type: ignore[arg-type]
        for name, pane in LANES
    ]  # fmt: skip
    # the worker's lead has a lane of its own in the session (that is how `lead_of` finds it); it works
    rows.append(ObservedLane(session=SESSION, name="studio-lead", pane="w1:p4", agent_session="s-studio-lead", status="working", seq=seq, observed_at=to_iso(when)))  # type: ignore[arg-type]  # fmt: skip
    batch = LaneObservations(
        host="workbench",
        sweep_at=to_iso(when),
        sweep_ms=5,
        sessions=[ObservedSession(session=SESSION, ok=True, lanes=len(rows))],
        lanes=rows,
    )  # type: ignore[arg-type]
    assert lanes.ingest(
        db, None, "team-probe", batch, owner_user_id=OWNER_ID, now=when
    ).accepted == len(rows)


def reminders(db: Database) -> list[tuple[str, str, str | None]]:
    return [(str(r["name"]), str(r["state"]), r["lead_id"]) for r in db.query(
        "SELECT name, state, lead_id FROM lane_alerts WHERE kind = 'blocked_reminder' ORDER BY name")]  # fmt: skip


def notices(db: Database) -> list[dict[str, object]]:
    return [dict(r) for r in db.query("SELECT * FROM notifications WHERE code = 'lane_blocked'")]


def test_ten_minutes_blocked_wakes_the_lead_once_tells_the_coordinator_once_and_never_the_coordinator_about_itself() -> (
    None
):
    # mode `off` judges the reminder too: recorded suppressed, nothing typed, no notice, no other kind judged
    off = world("off")
    for at, seq in ((0, 10), (40, 11), (600, 13), (610, 14)):
        put(off, at, seq)
    rows = off.query("SELECT kind, state, suppressed_reason, delivery_id FROM lane_alerts")
    assert [tuple(r) for r in rows] == [
        ("blocked_reminder", "suppressed", "mode_observe", None)
    ] * 3
    assert off.query("SELECT 1 FROM deliveries") == [] and notices(off) == []

    db = world()
    put(db, 0, 10)
    put(db, 40, 11)  # confirmed after the start grace: today's `blocked` alerts
    put(db, 590, 12)  # 9 min 50 s: no reminder yet
    assert reminders(db) == [] and notices(db) == []

    put(db, 600, 13)  # 10 minutes after the stored status_since
    assert reminders(db) == [
        ("chief", "suppressed", None),  # nobody to wake, and no notice about itself
        ("solo-lead", "suppressed", None),
        (
            "studio-1",
            "open",
            "studio-lead",
        ),  # the lead's wake (it passed the lane cap the `blocked` wake still holds)
    ]
    wakes = db.query(
        "SELECT d.recipient_id FROM deliveries d JOIN lane_alerts a ON a.id = d.lane_alert_id WHERE a.kind = 'blocked_reminder'"
    )
    assert [r["recipient_id"] for r in wakes] == ["studio-lead"]
    [notice] = notices(db)
    assert notice["recipient_id"] == "chief" and notice["to_coordinator"] == 1
    row = db.query_one(
        "SELECT n.*, NULL AS delivery_reason FROM notifications n WHERE n.id = ?", (notice["id"],)
    )
    line = notification_lines.line_for(db, dict(row), T0 + timedelta(seconds=600))
    assert line is not None and line.startswith(
        "postman: lane blocked 10 min: solo-lead (question form) [lv "
    )

    put(db, 610, 14)  # a second batch in the same stretch: nothing new
    assert len(reminders(db)) == 3 and len(notices(db)) == 1

    # the queued notice is judged again at its claim (outside review round 1): still due now, but once lane
    # wakes are switched off the claim withdraws it and nothing is typed
    assert lanes.reminder_still_due(db, str(notice["subject"]))
    with db.write() as conn:
        conn.execute("UPDATE global_features SET value = '\"off\"' WHERE key = 'lane_wakes'")
    with pytest.raises(ApiError):
        deliveries.claim_notification(db, str(notice["id"]))
    assert notices(db) == []
