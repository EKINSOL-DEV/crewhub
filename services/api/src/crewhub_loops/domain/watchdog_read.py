"""Read side of the stall watchdog (PLAN-crewhub-loops-watchdog §2.6, §6.1): what a card, a ticket
and `GET /api/watchdog` show of `ticket_watch`. Reads only; the tick that writes it is
`watchdog.tick`.

A state is shown only while the ticket is In progress and not archived: the tick resolves a moved
ticket within a couple of minutes, and the screen must not wait for it.
"""

import sqlite3
from datetime import datetime
from typing import Literal

from crewhub_loops.contracts.tickets import StallDetail, StallSummary
from crewhub_loops.domain.common import Reader
from crewhub_loops.timeutil import parse_iso, utcnow

MAX_OPEN = 200

StateFilter = Literal["stalled", "attention", "waiting", "deploy", "blocked"]


def shown(ticket: sqlite3.Row) -> bool:
    return ticket["status"] == "in_progress" and ticket["archived_at"] is None


def stall_summary(watch: sqlite3.Row) -> StallSummary:
    return StallSummary(
        state=watch["state"], quiet_since=str(watch["quiet_since"]), nudges=int(watch["nudges"])
    )


def stall_detail(watch: sqlite3.Row, now: datetime | None = None) -> StallDetail:
    """The whole stall. `escalation_outcome` is the notification's real outcome (`pending` until a
    drain has closed it); null when there is no notification, e.g. a nudge that ended `uncertain`
    already told the coordinator through the delivery, and when it was withdrawn unsent."""
    quiet = str(watch["quiet_since"])
    minutes = max(0, int(((now or utcnow()) - parse_iso(quiet)).total_seconds() // 60))
    outcome: Literal["pending", "sent", "uncertain"] | None = None
    if watch["escalation_found"]:  # joined by `watch_rows`, no query per ticket
        outcome = watch["escalation_outcome"] or "pending"
    return StallDetail(
        state=watch["state"],
        quiet_since=quiet,
        detected_at=str(watch["detected_at"]),
        quiet_minutes=minutes,
        nudges=int(watch["nudges"]),
        last_nudge_at=watch["last_nudge_at"],
        delivery_recipient_id=watch["delivery_recipient_id"],
        escalated_at=watch["escalated_at"],
        escalation_outcome=outcome,
    )


def watch_rows(reader: Reader, ticket_ids: list[str]) -> dict[str, sqlite3.Row]:
    """The open `ticket_watch` rows (a state is set) of these tickets, by ticket id, each with the
    escalation notification's outcome (`escalation_found`, `escalation_outcome`) joined in."""
    if not ticket_ids:
        return {}
    marks = ", ".join("?" for _ in ticket_ids)
    return {
        str(r["ticket_id"]): r
        for r in reader.query(
            "SELECT w.*, n.id IS NOT NULL AND"  # noqa: S608
            " (n.sent_at IS NULL OR n.outcome IS NOT NULL) AS escalation_found,"
            " n.outcome AS escalation_outcome"
            " FROM ticket_watch w LEFT JOIN notifications n ON n.id = w.escalation_notification_id"
            f" WHERE w.state IS NOT NULL AND w.ticket_id IN ({marks})",
            tuple(ticket_ids),
        )
    }


def open_tickets(reader: Reader) -> list[sqlite3.Row]:
    """Tickets with an open state that are In progress and live, longest quiet first."""
    return reader.query(
        "SELECT t.* FROM tickets t JOIN ticket_watch w ON w.ticket_id = t.id"
        " WHERE w.state IS NOT NULL AND t.status = 'in_progress' AND t.archived_at IS NULL"
        " ORDER BY w.quiet_since, t.id LIMIT ?",
        (MAX_OPEN,),
    )
