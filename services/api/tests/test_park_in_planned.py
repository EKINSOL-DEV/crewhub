"""CL-766: a Planned ticket that waits is quieted where it stands. A park is allowed in Planned (by whoever may park today:
never the assignee alone, CL-159), it silences the Planned notice, and it ends as it ends in In progress (its time, or any
change of status). A blocker a lead other than the assignee added silences the Planned notice too, as it does in In progress.
In memory, the real domain functions and the real watchdog pass."""

from datetime import UTC, datetime, timedelta

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import features
from crewhub_loops.domain.park import park
from crewhub_loops.domain.relations import add_block
from crewhub_loops.domain.tickets import create_ticket
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.domain.watchdog import WatchdogConfig, planned_pass
from crewhub_loops.timeutil import to_iso
from test_park_kept_every_writer import world

T0 = datetime(2026, 12, 4, 20, 0, tzinfo=UTC)  # the moment every ticket here entered Planned


def planned(db: Database, title: str) -> str:
    """A ticket of agent a1 that entered Planned at T0."""
    ticket = str(
        create_ticket(db, None, actor_id="nick", project="demo", title=title, assignee_id="a1")[
            "id"
        ]
    )
    with db.write() as conn:
        conn.execute(
            "UPDATE tickets SET status = 'planned', status_changed_at = ? WHERE id = ?",
            (to_iso(T0), ticket),
        )
    return ticket


def park_it(db: Database, ticket: str, *, at: datetime, until: datetime) -> None:
    version = db.conn.execute("SELECT version FROM tickets WHERE id = ?", (ticket,)).fetchone()[0]
    park(
        db,
        None,
        ticket,
        actor_id="nick",
        version=int(version),
        until=until,
        reason="waits on the owner's answer",
        now=at,
    )


def told_at(db: Database, project: str, minutes: int) -> set[str]:
    """One watchdog pass at T0 + `minutes`: the tickets its Planned notice names (the notice is then said)."""
    now = T0 + timedelta(minutes=minutes)
    with write_tx(db, None) as tx:
        planned_pass(tx, now=now, cfg=WatchdogConfig(mode="nudge"), nudging={project})
        named = {
            str(r["ticket_id"])
            for r in tx.query(
                "SELECT n.ticket_id FROM planned_notice n JOIN notifications x ON x.id = n.notification_id"
                " WHERE x.sent_at IS NULL"
            )
        }
        tx.execute(
            "UPDATE notifications SET claimed_at = ?, sent_at = ? WHERE sent_at IS NULL",
            (to_iso(now), to_iso(now)),
        )
    return named


def nudged_world() -> tuple[Database, str]:
    db, project = world()
    features.set_feature(
        db, None, "demo", features.WATCHDOG_NUDGE, True, revision=0, actor_id="nick"
    )
    return db, project


def test_a_parked_or_lead_blocked_planned_ticket_gets_no_notice() -> None:
    db, project = nudged_world()
    parked, blocked, plain = planned(db, "parked"), planned(db, "blocked"), planned(db, "plain")
    park_it(db, parked, at=T0 + timedelta(minutes=10), until=T0 + timedelta(days=2))
    other = str(create_ticket(db, None, actor_id="nick", project="demo", title="the answer")["id"])
    add_block(db, None, blocked, blocker_ref=other, actor_id="lead")  # the project's lead, not a1
    assert told_at(db, project, 31) == {
        plain
    }  # on main the park was refused (409) and the lead's blocker ignored


def test_the_park_in_planned_ends_as_it_ends_in_progress() -> None:
    db, project = nudged_world()
    by_time, by_move = planned(db, "ends by time"), planned(db, "ends by a move")
    for ticket in (by_time, by_move):
        park_it(db, ticket, at=T0 + timedelta(minutes=10), until=T0 + timedelta(minutes=90))
    assert told_at(db, project, 31) == set()
    with db.write() as conn:  # a move out of Planned and back: a new stay, and the park is gone
        for status in ("in_progress", "planned"):
            conn.execute(
                "UPDATE tickets SET status = ?, status_changed_at = ? WHERE id = ?",
                (status, to_iso(T0 + timedelta(minutes=40)), by_move),
            )
    gone = db.conn.execute("SELECT parked_until FROM tickets WHERE id = ?", (by_move,)).fetchone()
    assert gone[0] is None  # the trigger cleared it (migration 109)
    assert told_at(db, project, 71) == {by_move}  # 31 min into its new stay, no park
    assert told_at(db, project, 105) == {
        by_time
    }  # its park ended at 90 min (and a1's 30-min window is over)
