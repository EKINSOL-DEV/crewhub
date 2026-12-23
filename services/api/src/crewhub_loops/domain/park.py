"""Park (CL-159): "parked until <time>" with a required reason; the stalled check is silent then.

A ticket in progress that is deliberately quiet (a count that comes in the morning), or a Planned
ticket that waits and is not worked on (CL-766: an answer, an acceptance run), is parked by
somebody who is NOT the one working on it: a person, or a lead agent that is not the ticket's
assignee. An AGENT assignee never parks its own standstill (403 `park_by_assignee`, audited); a
person may park any ticket, their own included.
Unparking is open to the same people AND the assignee: it only makes the watchdog louder.

The park is four fields on `tickets` (migration 050). "Parked" is `parked_until > now`; an expired
park stays as the last fact until it is cleared: by an unpark, a new park, or any change of status
(the trigger `trg_tickets_park_clear`, made again by migration 109 for CL-766). A park outlives a
change of assignee (it is about the work being quiet): the change writes a `park_kept` history
row and `parked_kept_*`, which the new assignee sees.
"""

import sqlite3
from datetime import datetime, timedelta
from typing import Literal

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError, version_conflict
from crewhub_loops.contracts.common import HistoryField
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit, role_asks
from crewhub_loops.domain.common import load_party
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.ticket_write import TicketChange, change_ticket
from crewhub_loops.domain.tickets import get_ticket, require_active
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import Entry
from crewhub_loops.timeutil import now_iso, to_iso, utcnow

# CL-766: a park holds in the status it was set in, Planned as well as In progress (a ticket that
# waits is quieted where it stands); any change of status clears it (migration 109).
PARK_STATUSES = frozenset({"planned", "in_progress"})
MIN_PARK = timedelta(minutes=5)
MAX_PARK = timedelta(days=7)
_CLEAR_COLUMNS = (  # an unpark writes all of them NULL, in this order
    "parked_until",
    "parked_reason",
    "parked_by",
    "parked_at",
    "parked_kept_at",
    "parked_kept_for",
)


def is_parked(ticket: sqlite3.Row, now: str | None = None) -> bool:
    """The park is in force: set, and its end is still ahead (ISO strings of one form: text)."""
    until = ticket["parked_until"]
    return until is not None and str(until) > (now or now_iso())


def _value(ticket: sqlite3.Row) -> dict[str, object] | None:
    if ticket["parked_until"] is None:
        return None
    return {
        "until": ticket["parked_until"],
        "reason": ticket["parked_reason"],
        "by": ticket["parked_by"],
    }


def _require_may_park(tx: Tx, ticket: sqlite3.Row, actor_id: str) -> None:
    party = load_party(tx, actor_id)
    if party is None:
        raise ApiError("forbidden", "Unknown actor")
    if party.kind == "user":
        return
    lead = party.kind == "agent" and party.agent_role == "lead" and not party.disabled
    if not lead:
        raise ApiError("forbidden", "Only a person or a lead agent parks a ticket")
    if ticket["assignee_id"] == actor_id:
        # CL-159, kept on purpose by CL-766: no agent hides its own standstill. A park's reason is
        # free text that nobody checks, and the park silences the watchdog's notices, which go to
        # agents to catch a ticket its agent left; so an AGENT assignee never parks its own ticket,
        # in Planned or In progress: a person or another lead's word is the check. A person may
        # park any ticket, their own included (the `return` above): a person is the check. A
        # wait on a NAMED person stays open to the assignee (`waits.may_ask`): that person is told.
        raise ApiError(
            "park_by_assignee",
            "The assignee cannot park its own ticket: a person or another lead does",
            status=403,
        )


def _refused(db: Database, bus: Bus | None, ticket: sqlite3.Row, actor_id: str) -> None:
    """The assignee's own park is audited as a refusal, in its own transaction (the refusal rolls
    the request back)."""
    with write_tx(db, bus) as tx:
        audit.record(
            tx,
            actor_id=actor_id,
            action="ticket.park",
            target_id=str(ticket["id"]),
            outcome="refused",
            evidence={"reason": "park_by_assignee"},
        )


def _park_intent(
    tx: Tx,
    ticket_id: str,
    action: Literal["ticket.park", "ticket.unpark"],
    fields: dict[str, object],
    *,
    now: str | None = None,
) -> TicketChange:
    """Each action changes only this ticket's park fields, version and timestamp."""
    actions = (action,)
    entry = Entry(
        "tickets", "update", ticket_id, columns=frozenset({"park", "bookkeeping"}), actions=actions
    )
    return TicketChange(tx.write_identity, entry, fields, now=now)


def park(
    db: Database,
    bus: Bus | None,
    ref: str,
    *,
    actor_id: str,
    version: int,
    until: datetime,
    reason: str,
    now: datetime | None = None,
) -> sqlite3.Row:
    """Park a Planned or In progress ticket (`PARK_STATUSES`) until `until`. A person or a lead
    other than the assignee (the reason: `_require_may_park`); 5
    minutes to 7 days ahead; a reason of 3..300 characters; a stale `version` is 409. A park on a
    parked ticket replaces it (a new reason or end)."""
    clock = now or utcnow()
    text = " ".join(reason.split())
    if not 3 <= len(text) <= 300:
        raise ApiError(
            "validation_error", "A reason is required", {"field": "reason", "reason": "length"}
        )
    if until.tzinfo is None or not clock + MIN_PARK <= until <= clock + MAX_PARK:
        raise ApiError(
            "validation_error",
            "A park ends between 5 minutes and 7 days from now",
            {"field": "until", "reason": "out_of_range"},
        )
    try:
        with write_tx(db, bus) as tx:
            ticket = get_ticket(tx, ref)
            require_active_project(tx, str(ticket["project_id"]))
            require_active(ticket)
            _require_may_park(tx, ticket, actor_id)
            if int(ticket["version"]) != version:
                raise version_conflict(int(ticket["version"]))
            if ticket["status"] not in PARK_STATUSES:
                # the code stays `not_in_progress` (a closed list the clients know); the words: both
                raise ApiError(
                    "not_in_progress",
                    "Only a ticket that is Planned or In progress can be parked",
                    status=409,
                )
            role_asks.ask(tx, actor_id, "ticket.park", str(ticket["project_id"]))
            end = to_iso(until)
            ticket_id = str(ticket["id"])
            stamp = to_iso(clock)
            fields: dict[str, object] = {
                "parked_until": end,
                "parked_reason": text,
                "parked_by": actor_id,
                "parked_at": stamp,
                "parked_kept_at": None,
                "parked_kept_for": None,
            }
            intent = _park_intent(tx, ticket_id, "ticket.park", fields, now=stamp)
            change_ticket(tx, ticket_id, fields, now=stamp, intent=intent)
            after = get_ticket(tx, ticket_id)
            tx.add_history(ticket_id, actor_id, "parked", _value(ticket), _value(after))
            audit.record(
                tx,
                actor_id=actor_id,
                action="ticket.park",
                target_id=ticket_id,
                outcome="parked",
                evidence={"until": end, "reasonLength": len(text)},
            )
            tx.emit(
                "ticket.updated",
                actor_id=actor_id,
                ticket_id=ticket_id,
                payload={"changed": ["parked"]},
            )
            return after
    except ApiError as e:
        if e.code == "park_by_assignee":
            _refused(db, bus, get_ticket(db, ref), actor_id)
        raise


def unpark(db: Database, bus: Bus | None, ref: str, *, actor_id: str, version: int) -> sqlite3.Row:
    """Clear the park. The same people, and the assignee too (it only makes the watchdog louder).
    Nothing parked: no write."""
    with write_tx(db, bus) as tx:
        ticket = get_ticket(tx, ref)
        require_active_project(tx, str(ticket["project_id"]))
        require_active(ticket)
        party = load_party(tx, actor_id)
        if party is None or not (
            party.kind == "user"
            or (party.kind == "agent" and party.agent_role == "lead" and not party.disabled)
        ):
            raise ApiError("forbidden", "Only a person or a lead agent unparks a ticket")
        if int(ticket["version"]) != version:
            raise version_conflict(int(ticket["version"]))
        if ticket["parked_until"] is None:
            return ticket
        role_asks.ask(
            tx,
            actor_id,
            "ticket.unpark",
            str(ticket["project_id"]),
            on=("ticket", str(ticket["id"])),
        )
        ticket_id = str(ticket["id"])
        fields: dict[str, object] = dict.fromkeys(_CLEAR_COLUMNS)
        intent = _park_intent(tx, ticket_id, "ticket.unpark", fields)
        change_ticket(tx, ticket_id, fields, intent=intent)
        tx.add_history(ticket_id, actor_id, "parked", _value(ticket), None)
        audit.record(
            tx,
            actor_id=actor_id,
            action="ticket.unpark",
            target_id=ticket_id,
            outcome="cleared",
            evidence={"until": ticket["parked_until"]},
        )
        tx.emit(
            "ticket.updated",
            actor_id=actor_id,
            ticket_id=ticket_id,
            payload={"changed": ["parked"]},
        )
        return get_ticket(tx, ticket_id)


def note_reassigned(
    tx: Tx, ticket: sqlite3.Row, actor_id: str, new_assignee: str | None, sets: dict[str, object]
) -> list[tuple[HistoryField, object, object]]:
    """A park in force while the assignee changes is kept, and the change says so (a history row the
    new assignee sees)."""
    if not is_parked(ticket):
        return []
    if new_assignee is not None and new_assignee == ticket["parked_by"]:
        # The one who parked it works on it now (it unassigned itself, parked, took it back): the
        # park is its own standstill, never kept. It is cleared here, and nobody else's park is.
        sets.update(
            {
                c: None
                for c in (
                    "parked_until",
                    "parked_reason",
                    "parked_by",
                    "parked_at",
                    "parked_kept_at",
                    "parked_kept_for",
                )
            }
        )
        audit.record(
            tx,
            actor_id=actor_id,
            action="ticket.unpark",
            target_id=str(ticket["id"]),
            outcome="reassigned_to_parker",
            evidence={"until": ticket["parked_until"]},
        )
        return [("parked", _value(ticket), None)]
    sets["parked_kept_at"] = now_iso()
    sets["parked_kept_for"] = new_assignee
    return [("park_kept", ticket["assignee_id"], new_assignee)]
