"""Milestone hand-off (CL-37 M5, PLAN-crewhub-loops-milestones §4, §7): preview, hand-off, list,
withdraw.

A person hands a milestone's Backlog tickets (or one of them) to a lead agent. Each ticket goes to
Planned assigned to the recipient, a prepared one stops being held, and the recipient gets **one**
`planned` delivery per ticket, made on that ticket's own `ticket.moved` event (code
`milestone_handoff`); a `smoke` ticket gets none. Everything is one `BEGIN IMMEDIATE`: any failure
rolls every ticket back.

A hand-off is a compare-and-swap twice over: on the milestone's `revision` and on the exact
`{id, version}` list the caller saw in the preview (409 `snapshot_stale {ids}`). `requestId` makes
a retry safe: the same id with the same body answers the stored result.

An undo (withdraw) is possible while every delivery is still `pending` and no ticket changed: the
deliveries end `obsolete` and the tickets get their column, place, assignee and held state back.
The ticket's version is never rewound: the restore is one more change (`version_after + 1`), so a
client that still holds the version of before the hand-off cannot overwrite the restored ticket.
"""

import hashlib
import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.common import STATUSES, PrincipalRef
from crewhub_loops.contracts.milestones import HandoffOut, HandoffTicket
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import lifecycle, outside, role_asks
from crewhub_loops.domain.board import move_ticket_in_tx
from crewhub_loops.domain.common import (
    Reader,
    create_deliveries,
    decode_cursor,
    encode_cursor,
    get_principal,
    is_tutorial_project,
    load_party,
    require_lead_agent,
    require_no_tutorial_tickets,
)
from crewhub_loops.domain.deliveries import HANDOFF_CODE, HANDOFF_WITHDRAWN, settle_obsolete
from crewhub_loops.domain.milestones import (
    check_revision,
    get_active_milestone,
    get_milestone,
    milestone_event,
    require_open,
)
from crewhub_loops.domain.projects import get_project_by_id, require_active_project
from crewhub_loops.domain.routing import Route
from crewhub_loops.domain.subtasks import open_children
from crewhub_loops.domain.ticket_write import TicketChange, change_ticket
from crewhub_loops.domain.tickets import POSITION_GAP, top_position
from crewhub_loops.domain.tx import Tx, dumps, write_tx
from crewhub_loops.domain.write_journal import Entry, authorize
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.timeutil import now_iso

CAP = 100
WITHDRAWN_CODE = "milestone_handoff_withdrawn"
_HANDOFF_ACTIONS = ("milestone.handoff",)

_TICKETS_SQL = (
    "SELECT t.*, EXISTS (SELECT 1 FROM releases r WHERE r.ticket_id = t.id) AS is_carrier"
    " FROM tickets t"
)


@dataclass(frozen=True)
class Preview:
    """What a hand-off to `recipient_id` would take now, in the order it would land in Planned."""

    recipient_id: str
    included: list[sqlite3.Row]
    excluded: list[tuple[sqlite3.Row, str]]


# -- who receives, what is eligible ---------------------------------------------------------------


def resolve_recipient(reader: Reader, milestone: sqlite3.Row, recipient_id: str | None) -> str:
    """The one asked for, else the milestone's owner when that is an agent, else the project's
    lead. It must be an enabled lead agent: 409 `no_handoff_recipient` otherwise."""
    chosen = recipient_id
    if chosen is None and milestone["owner_id"] is not None:
        owner = get_principal(reader, str(milestone["owner_id"]))
        if owner is not None and owner["kind"] == "agent":
            chosen = str(owner["id"])
    if chosen is None:
        lead = get_project_by_id(reader, str(milestone["project_id"]))["lead_id"]
        chosen = None if lead is None else str(lead)
    try:
        if chosen is None:
            raise ApiError("validation_error", "No recipient")
        require_lead_agent(reader, chosen, "recipientId", project_lead=False)
    except ApiError as exc:
        if exc.code == "agent_renamed":
            raise  # the message names the successor
        raise ApiError(
            "no_handoff_recipient",
            "A hand-off goes to an enabled lead agent",
            {"recipientId": chosen},
        ) from None
    return chosen


def exclusions(ticket: sqlite3.Row, recipient_id: str) -> tuple[str, ...]:
    """Why a ticket of the milestone is not handed off: every reason that is true, core's own first.
    None of them: it is eligible, so attached, unarchived, in Backlog, nobody's or the recipient's,
    waiting on nobody and not a release's carrier (held or not). A ticket that started is never
    taken back."""
    found: list[str] = []
    if ticket["archived_at"] is not None:
        found.append("archived")
    if ticket["status"] != "backlog":
        found.append(str(ticket["status"]))
    if ticket["assignee_id"] is not None and ticket["assignee_id"] != recipient_id:
        found.append("assigned_other")
    if ticket["waiting_on_id"] is not None:
        found.append("waiting")
    if ticket["is_carrier"]:
        found.append("carrier")
    return tuple(found)


def exclusion(ticket: sqlite3.Row, recipient_id: str) -> str | None:
    """Core's own reason, or None: the ticket may go."""
    return next(iter(exclusions(ticket, recipient_id)), None)


def _require_open_for_handoff(reader: Reader, milestone: sqlite3.Row) -> None:
    """An unarchived project and a `planned` or `active`, unarchived milestone."""
    require_active_project(reader, str(milestone["project_id"]))
    require_open(milestone)


def preview(reader: Reader, ref: str, *, recipient_id: str | None = None) -> Preview:
    """The selection a hand-off would take, by the rules the hand-off itself applies. The first
    100 eligible tickets in board order are included, the others excluded with the reason
    `cap`."""
    milestone = get_active_milestone(reader, ref)
    _require_open_for_handoff(reader, milestone)
    recipient = resolve_recipient(reader, milestone, recipient_id)
    order = " ".join(f"WHEN '{s}' THEN {i}" for i, s in enumerate(STATUSES))
    rows = reader.query(
        f"{_TICKETS_SQL} WHERE t.milestone_id = ?"  # noqa: S608
        f" ORDER BY CASE t.status {order} END, t.position, t.id",
        (milestone["id"],),
    )
    included: list[sqlite3.Row] = []
    excluded: list[tuple[sqlite3.Row, str]] = []
    for row in rows:
        reason = exclusion(row, recipient)
        if reason is None and len(included) >= CAP:
            reason = "cap"
        if reason is None:
            included.append(row)
        else:
            excluded.append((row, reason))
    return Preview(recipient, included, excluded)


# -- the hand-off ---------------------------------------------------------------------------------


def request_hash(
    revision: int, recipient_id: str | None, tickets: Sequence[tuple[str, int]]
) -> str:
    """sha256 of the canonical body: the revision, the recipient as sent and the sorted tickets."""
    canonical = dumps(
        {
            "revision": revision,
            "recipientId": recipient_id,
            "tickets": sorted([ticket_id, version] for ticket_id, version in tickets),
        }
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def _snapshot(
    db: Database,
    tx: Tx,
    milestone: sqlite3.Row,
    pairs: Sequence[tuple[str, int]],
    recipient_id: str,
) -> list[sqlite3.Row]:
    """The tickets of `pairs` in the given order, every rule checked before anything is written:
    the milestone's project (400 `other_project`), and eligible at exactly the version the caller
    saw (409 `snapshot_stale {ids, reasons}`; an unknown id and a ticket that is not in the
    milestone are stale too)."""
    ids = [i for i, _ in pairs]
    marks = ", ".join("?" for _ in ids)
    found = {
        str(r["id"]): r
        for r in tx.query(f"{_TICKETS_SQL} WHERE t.id IN ({marks})", tuple(ids))  # noqa: S608
    }
    other = [i for i in ids if i in found and found[i]["project_id"] != milestone["project_id"]]
    if other:
        raise ApiError(
            "validation_error",
            "A ticket belongs to another project",
            {"field": "tickets", "reason": "other_project", "ids": other},
        )
    reasons: dict[str, str] = {}
    questions: dict[str, lifecycle.Asked] = {}
    for ticket_id, version in pairs:
        row = found.get(ticket_id)
        if row is None:
            reasons[ticket_id] = "unknown"
        elif row["milestone_id"] != milestone["id"]:
            reasons[ticket_id] = "not_member"
        elif int(row["version"]) != version:
            reasons[ticket_id] = "changed"
        else:
            facts = {
                "operation": "handoff",
                "current": milestone["state"],
                "archived": row["archived_at"] is not None,
                "ticket_status": row["status"],
                "assigned_elsewhere": row["assignee_id"] not in (None, recipient_id),
                "waiting": row["waiting_on_id"] is not None,
                "carrier": bool(row["is_carrier"]),
            }
            choices = lifecycle.Choices("handoff", exclusions(row, recipient_id))
            questions[ticket_id] = (facts, choices)
    if questions:  # together: a question costs a hop to another thread (`in_time.py`)
        project_id = str(milestone["project_id"])
        answers = lifecycle.decide_all(
            db, tx, "milestones", project_id, list(questions.values()), new_work=True
        )
        refused = {i: reason for i, reason in zip(questions, answers, strict=True) if reason}
        # in the order of the request, as a person sees them
        reasons = {i: r for i, _ in pairs if (r := reasons.get(i) or refused.get(i))}
    if reasons:
        raise ApiError(
            "snapshot_stale",
            "A ticket changed since you saw it",
            {"ids": list(reasons), "reasons": reasons},
        )
    return [found[i] for i in ids]


def _tell_subtask_leads(tx: Tx, parent_id: str, seq: int, recipient_id: str) -> None:
    """CL-111 S3 (v1): the parent is handed off and no longer held, so its subtasks are not
    either: each distinct lead that holds an open one is told ONCE, by an `assigned` delivery on
    its first subtask (the line says `(subtask of KEY)`). The subtasks are not moved; the
    parent's recipient is not told twice. `create_deliveries` stays quiet for a smoke ticket and
    for a still-held parent."""
    seen: set[str] = {recipient_id}
    for child in open_children(tx, [parent_id]).get(parent_id, []):
        lead = None if child["assignee_id"] is None else str(child["assignee_id"])
        if lead is None or lead in seen:
            continue
        party = load_party(tx, lead)
        if party is None or not party.receives_deliveries:
            continue
        seen.add(lead)
        create_deliveries(tx, seq, str(child["id"]), [Route(lead, "assigned")])


def _handoff_effects(
    tx: Tx, ticket_id: str, *, changes_assignee: bool, held: bool, restoring: bool
) -> tuple[Entry, ...]:
    """Only Backlog tickets qualify. The board owns the move to Planned and its version bump.
    Withdrawal restores the saved Backlog position and bumps the version itself."""
    if not tx.write_journal_on:
        return ()
    groups = {"move", "position", "bookkeeping"} if restoring else set()
    if changes_assignee:
        groups.add("assign")
    if held:
        groups.add("structure")  # held_at
    entry = Entry(
        "tickets",
        "update",
        ticket_id,
        columns=frozenset(groups),
        value="backlog",
        actions=_HANDOFF_ACTIONS,
    )
    return (entry,)


def _hand_off_ticket(
    tx: Tx,
    ticket: sqlite3.Row,
    *,
    actor_id: str,
    recipient_id: str,
    milestone_id: str,
    handoff_id: str,
    place: float,
) -> None:
    """One ticket: the recipient's, no longer held, into Planned at `place`, one `planned`
    delivery, and the row an undo restores from. One version bump (the move's)."""
    ticket_id = str(ticket["id"])
    # The snapshot admitted only unassigned tickets and the recipient's own.
    # An existing assignment has no new claim, even when the ticket was held.
    assigning = ticket["assignee_id"] is None
    held = ticket["held_at"] is not None
    effects = _handoff_effects(
        tx, ticket_id, changes_assignee=assigning, held=held, restoring=False
    )
    with authorize(tx, _HANDOFF_ACTIONS, effects):
        tx.execute(
            "UPDATE tickets SET assignee_id = ?, held_at = NULL WHERE id = ?",
            (recipient_id, ticket_id),
        )
    if assigning:
        tx.add_history(ticket_id, actor_id, "assignee", None, recipient_id)
    if held:
        tx.add_history(ticket_id, actor_id, "held", True, False)
    moved, seq = move_ticket_in_tx(
        tx,
        ticket_id,
        actor_id=actor_id,
        version=int(ticket["version"]),
        status="planned",
        after_id=None,
        place=place,
        route=False,
        extra={"code": HANDOFF_CODE, "milestoneId": milestone_id, "handoffId": handoff_id},
    )
    # One delivery per ticket and never an `assigned` one; none at all for a `smoke` ticket.
    delivery_ids = create_deliveries(tx, seq, ticket_id, [Route(recipient_id, "planned")])
    _tell_subtask_leads(tx, ticket_id, seq, recipient_id)
    tx.execute(
        "INSERT INTO milestone_handoff_tickets (handoff_id, ticket_id, event_seq, delivery_id,"
        " version_before, version_after, status_before, position_before, assignee_before,"
        " held_before) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            handoff_id,
            ticket_id,
            seq,
            delivery_ids[0] if delivery_ids else None,
            ticket["version"],
            moved["version"],
            ticket["status"],
            ticket["position"],
            ticket["assignee_id"],
            ticket["held_at"],
        ),
    )


def hand_off(
    db: Database,
    bus: Bus | None,
    ref: str,
    *,
    actor_id: str,
    revision: int,
    tickets: Sequence[tuple[str, int]],
    request_id: str,
    recipient_id: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """Hand the tickets off in the given order (they land on top of Planned, in that order).
    Returns the hand-off as it goes on the wire and whether this call made it (`False` = a retry:
    the stored result of the first call)."""
    if not 1 <= len(tickets) <= CAP:
        raise ApiError("validation_error", "Send 1-100 tickets", {"field": "tickets"})
    digest = request_hash(revision, recipient_id, tickets)
    with write_tx(db, bus) as tx:
        require_no_tutorial_tickets(tx, [i for i, _ in tickets])  # O8a, before any other rule
        milestone = get_active_milestone(tx, ref)
        milestone_id = str(milestone["id"])
        stored = tx.query_one(
            "SELECT request_hash, result_json FROM milestone_handoffs"
            " WHERE milestone_id = ? AND request_id = ?",
            (milestone_id, request_id),
        )
        if stored is not None:
            if stored["request_hash"] != digest:
                raise ApiError("request_conflict", "This requestId was used for another hand-off")
            result: dict[str, Any] = json.loads(stored["result_json"])
            return result, False
        _require_open_for_handoff(tx, milestone)
        check_revision(milestone, revision)
        if is_tutorial_project(
            get_project_by_id(tx, str(milestone["project_id"]))
        ):  # O8a: nothing of it is handed off
            raise ApiError("tutorial_locked", "A tutorial project has no hand-offs")
        recipient = resolve_recipient(tx, milestone, recipient_id)
        role_asks.ask(tx, actor_id, "milestone.handoff", str(milestone["project_id"]))
        lifecycle.require_started(db, "milestones")
        rows = _snapshot(db, tx, milestone, tickets, recipient)

        handoff_id = new_id(PREFIXES["milestone_handoff"])
        now = now_iso()
        tx.execute(
            "INSERT INTO milestone_handoffs (id, milestone_id, recipient_id, request_id,"
            " request_hash, result_json, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, '{}', ?, ?)",
            (handoff_id, milestone_id, recipient, request_id, digest, actor_id, now),
        )
        # Their places are chosen before the first one moves: a whole gap apart, above the top of
        # Planned. One below the other would halve the same gap until the column is renumbered.
        top = top_position(tx, str(milestone["project_id"]), "planned")
        first = top - (len(rows) - 1) * POSITION_GAP
        for index, row in enumerate(rows):
            _hand_off_ticket(
                tx,
                row,
                actor_id=actor_id,
                recipient_id=recipient,
                milestone_id=milestone_id,
                handoff_id=handoff_id,
                place=first + index * POSITION_GAP,
            )

        starting = milestone["state"] == "planned"
        tx.execute(
            "UPDATE milestones SET state = ?, started_at = ?, owner_id = COALESCE(owner_id, ?),"
            " revision = revision + 1, updated_at = ? WHERE id = ?",
            (
                "active" if starting else milestone["state"],
                (milestone["started_at"] or now) if starting else milestone["started_at"],
                recipient,
                now,
                milestone_id,
            ),
        )
        milestone_event(
            tx,
            "milestone.handoff",
            get_milestone(tx, milestone_id),
            actor_id,
            {"handoffId": handoff_id, "count": len(rows), "recipientId": recipient},
        )
        result = handoff_out(tx, _get_handoff(tx, milestone_id, handoff_id)).dump()
        tx.execute(
            "UPDATE milestone_handoffs SET result_json = ? WHERE id = ?",
            (dumps(result), handoff_id),
        )
    return result, True


# -- reading --------------------------------------------------------------------------------------


def _get_handoff(reader: Reader, milestone_id: str, handoff_id: str) -> sqlite3.Row:
    row = reader.query_one(
        "SELECT * FROM milestone_handoffs WHERE id = ? AND milestone_id = ?",
        (handoff_id, milestone_id),
    )
    if row is None:
        raise ApiError("not_found", "Hand-off not found")
    return row


def _ticket_rows(reader: Reader, handoff_ids: Sequence[str]) -> dict[str, list[sqlite3.Row]]:
    """The tickets of each hand-off in hand-off order, with the ticket and its delivery as they
    are now."""
    found: dict[str, list[sqlite3.Row]] = {i: [] for i in handoff_ids}
    if not handoff_ids:
        return found
    marks = ", ".join("?" for _ in handoff_ids)
    for row in reader.query(
        "SELECT ht.*, t.key, t.title, t.version AS version_now, d.state AS delivery_state,"  # noqa: S608
        " d.last_error AS delivery_error FROM milestone_handoff_tickets ht"
        " JOIN tickets t ON t.id = ht.ticket_id LEFT JOIN deliveries d ON d.id = ht.delivery_id"
        f" WHERE ht.handoff_id IN ({marks}) ORDER BY ht.event_seq",
        tuple(handoff_ids),
    ):
        found[str(row["handoff_id"])].append(row)
    return found


def _final(tickets: Sequence[sqlite3.Row]) -> list[sqlite3.Row]:
    """The tickets whose delivery left `pending`: an attempt is in flight or over."""
    return [t for t in tickets if t["delivery_id"] is not None and t["delivery_state"] != "pending"]


def _changed(tickets: Sequence[sqlite3.Row]) -> list[sqlite3.Row]:
    return [t for t in tickets if int(t["version_now"]) != int(t["version_after"])]


def _principal_ref(reader: Reader, principal_id: str) -> PrincipalRef:
    row = get_principal(reader, principal_id)
    assert row is not None, principal_id
    return PrincipalRef(id=row["id"], kind=row["kind"], display_name=row["display_name"])


def _out(reader: Reader, handoff: sqlite3.Row, tickets: Sequence[sqlite3.Row]) -> HandoffOut:
    marked = outside.tickets(reader, (t["ticket_id"] for t in tickets))
    return HandoffOut(
        id=handoff["id"],
        milestone_id=handoff["milestone_id"],
        recipient=_principal_ref(reader, str(handoff["recipient_id"])),
        request_id=handoff["request_id"],
        count=len(tickets),
        created_by=_principal_ref(reader, str(handoff["created_by"])),
        created_at=handoff["created_at"],
        withdrawn_at=handoff["withdrawn_at"],
        withdrawn_by=(
            None
            if handoff["withdrawn_by"] is None
            else _principal_ref(reader, str(handoff["withdrawn_by"]))
        ),
        withdrawable=(
            handoff["withdrawn_at"] is None and not _final(tickets) and not _changed(tickets)
        ),
        tickets=[
            HandoffTicket(
                id=t["ticket_id"],
                key=t["key"],
                title=t["title"],
                from_outside=str(t["ticket_id"]) in marked,
                version=t["version_after"],
                event_seq=t["event_seq"],
                delivery_id=t["delivery_id"],
                delivery_state=t["delivery_state"],
                delivery_error=t["delivery_error"],
            )
            for t in tickets
        ],
    )


def handoff_out(reader: Reader, handoff: sqlite3.Row) -> HandoffOut:
    """A hand-off with its tickets and the state of each delivery as it is now."""
    return _out(reader, handoff, _ticket_rows(reader, [str(handoff["id"])])[str(handoff["id"])])


def list_handoffs(
    reader: Reader, ref: str, *, limit: int = 50, cursor: str | None = None
) -> tuple[list[HandoffOut], str | None]:
    """The milestone's hand-offs, newest first (the withdrawn ones too)."""
    milestone = get_active_milestone(reader, ref)
    where = ["milestone_id = ?"]
    params: list[Any] = [milestone["id"]]
    after = decode_cursor(cursor, 2)
    if after is not None:
        if type(after[0]) is not str or type(after[1]) is not str:
            raise ApiError("validation_error", "Invalid cursor")
        where.append("(created_at < ? OR (created_at = ? AND id < ?))")
        params += [after[0], after[0], after[1]]
    rows = reader.query(
        f"SELECT * FROM milestone_handoffs WHERE {' AND '.join(where)}"  # noqa: S608
        " ORDER BY created_at DESC, id DESC LIMIT ?",
        (*params, limit + 1),
    )
    page = rows[:limit]
    tickets = _ticket_rows(reader, [str(r["id"]) for r in page])
    next_cursor = (
        encode_cursor([page[-1]["created_at"], page[-1]["id"]]) if len(rows) > limit else None
    )
    return [_out(reader, r, tickets[str(r["id"])]) for r in page], next_cursor


# -- undo -----------------------------------------------------------------------------------------


def _restore_ticket(
    tx: Tx, entry: sqlite3.Row, *, actor_id: str, recipient_id: str, milestone_id: str
) -> None:
    """One ticket back where the hand-off found it: column, place, assignee, held. One more
    version (never a rewind), with the history and the events of the change."""
    ticket_id = str(entry["ticket_id"])
    now = now_iso()
    changes_assignee = entry["assignee_before"] != recipient_id
    held = entry["held_before"] is not None
    effects = _handoff_effects(
        tx, ticket_id, changes_assignee=changes_assignee, held=held, restoring=True
    )
    fields = {
        "status": entry["status_before"],
        "position": entry["position_before"],
        "assignee_id": entry["assignee_before"],
        "held_at": entry["held_before"],
        "status_changed_at": now,
    }
    intent = TicketChange(tx.write_identity, effects[0], fields, now=now) if effects else None
    change_ticket(tx, ticket_id, fields, now=now, intent=intent)
    tx.add_history(ticket_id, actor_id, "status", "planned", entry["status_before"])
    changed: list[str] = []
    if changes_assignee:
        tx.add_history(ticket_id, actor_id, "assignee", recipient_id, entry["assignee_before"])
        changed.append("assignee")
    if held:
        tx.add_history(ticket_id, actor_id, "held", False, True)
        changed.append("held")
    tx.emit(
        "ticket.moved",
        actor_id=actor_id,
        ticket_id=ticket_id,
        payload={
            "from": "planned",
            "to": entry["status_before"],
            "position": entry["position_before"],
            "code": WITHDRAWN_CODE,
            "milestoneId": milestone_id,
            "handoffId": str(entry["handoff_id"]),
        },
    )
    if changed:
        tx.emit(
            "ticket.updated",
            actor_id=actor_id,
            ticket_id=ticket_id,
            payload={"changed": changed, "code": WITHDRAWN_CODE},
        )


def withdraw(
    db: Database, bus: Bus | None, ref: str, handoff_id: str, *, actor_id: str, revision: int
) -> HandoffOut:
    """Undo a hand-off nobody has been told about yet, all or nothing. 409 `handoff_final` once a
    delivery left `pending` (`detail.tickets[{id, key, deliveryState}]`: the ones that did), 409
    `snapshot_stale {ids}` when a ticket changed since the hand-off; nothing is written then."""
    with write_tx(db, bus) as tx:
        milestone = get_active_milestone(tx, ref)
        milestone_id = str(milestone["id"])
        _require_open_for_handoff(tx, milestone)
        check_revision(milestone, revision)
        handoff = _get_handoff(tx, milestone_id, handoff_id)
        if handoff["withdrawn_at"] is not None:
            raise ApiError("conflict", "This hand-off was withdrawn already")
        tickets = _ticket_rows(tx, [handoff_id])[handoff_id]
        final = _final(tickets)
        if final:
            raise ApiError(
                "handoff_final",
                "The agent has been told (or is being told): this hand-off stands",
                {
                    "tickets": [
                        {
                            "id": t["ticket_id"],
                            "key": t["key"],
                            "deliveryState": t["delivery_state"],
                        }
                        for t in final
                    ]
                },
            )
        stale = _changed(tickets)
        if stale:
            raise ApiError(
                "snapshot_stale",
                "A ticket changed since the hand-off",
                {"ids": [t["ticket_id"] for t in stale]},
            )
        role_asks.ask(tx, actor_id, "milestone.handoff", str(milestone["project_id"]))
        withdraw_handoff_deliveries(tx, handoff_id, actor_id)
        for entry in tickets:
            _restore_ticket(
                tx,
                entry,
                actor_id=actor_id,
                recipient_id=str(handoff["recipient_id"]),
                milestone_id=milestone_id,
            )
        now = now_iso()
        tx.execute(
            "UPDATE milestone_handoffs SET withdrawn_at = ?, withdrawn_by = ? WHERE id = ?",
            (now, actor_id, handoff_id),
        )
        tx.execute(
            "UPDATE milestones SET revision = revision + 1, updated_at = ? WHERE id = ?",
            (now, milestone_id),
        )
        milestone_event(
            tx,
            "milestone.handoff_withdrawn",
            get_milestone(tx, milestone_id),
            actor_id,
            {
                "handoffId": handoff_id,
                "count": len(tickets),
                "recipientId": str(handoff["recipient_id"]),
            },
        )
        return handoff_out(tx, _get_handoff(tx, milestone_id, handoff_id))


def withdraw_handoff_deliveries(tx: Tx, handoff_id: str, actor_id: str) -> int:
    """A person undid a hand-off: settle its `pending` deliveries (`obsolete`,
    `handoff_withdrawn`), without a system comment. The caller has checked that none left
    `pending`."""
    rows = tx.query(
        "SELECT d.* FROM deliveries d JOIN milestone_handoff_tickets ht ON ht.delivery_id = d.id"
        " WHERE ht.handoff_id = ? AND d.state = 'pending' ORDER BY d.rowid",
        (handoff_id,),
    )
    for row in rows:
        settle_obsolete(tx, row, actor_id, HANDOFF_WITHDRAWN)
    return len(rows)
