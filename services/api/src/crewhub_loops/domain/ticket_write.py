"""CL-610 (ticket writes), PR1: the ONE place that writes a ticket's columns and bumps its version.

`change_ticket` is the UPDATE of a ticket that changes it: the columns the caller names, then
`version = version + 1, updated_at = ?`, in ONE statement. What a change also writes (the history
row, the event, the audit entry, the delivery) stays with the caller and in the caller's order.
The checked caller also supplies the journal evidence for just that statement and its triggers.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.domain.tx import Tx, WriteIdentity
from crewhub_loops.domain.write_journal import Entry, Scope, authorize
from crewhub_loops.timeutil import now_iso

# a column name that may be put into the statement: lowercase letters and underscores only
# (checked BEFORE the text columns, so neither a quoted nor a capitalised name gets past)
PLAIN_COLUMN = re.compile(r"[a-z_]+")
# the columns that hold what a person wrote: never overwritten without keeping the previous text
TEXT_COLUMNS = frozenset({"title", "body_json", "body_text"})
_UNCOVERED = Scope((), ())
_PROJECT_ACTIONS = frozenset(
    a.id for a in catalogue.actions(scope=catalogue.PROJECT, status="existing")
)
# Only these system verbs update tickets. A patch never borrows a system verb.
_SINGLE_ACTIONS = _PROJECT_ACTIONS | {"add_label", "ask", "ask_person", "send_to"}


class TicketChange:
    """One checked caller's effect. Snapshot the intended values before handing them over.

    The arguments at the write can only disqualify the evidence. They never determine the
    action or the permitted column groups. Those include trigger effects and may exclude
    unchanged columns named by the statement. A failed match also spends the evidence.
    """

    def __init__(
        self,
        identity: WriteIdentity,
        entry: Entry,
        expected: Mapping[str, object] | None = None,
        *,
        bump: bool = True,
        now: str | None = None,
        own_state: bool = False,
    ) -> None:
        self._identity: WriteIdentity | None = identity
        self._entry = entry
        self._own_state = own_state
        self._bump = bump
        self._now = now
        self._fields = tuple((expected or {}).items())

    def take(
        self,
        identity: WriteIdentity,
        ticket_id: str,
        sets: Mapping[str, object] | None,
        bump: bool,
        now: str | None,
    ) -> Scope:
        origin, self._identity = self._identity, None
        entry = self._entry
        if (
            origin is not identity
            or type(entry) is not Entry
            or entry.table != "tickets"
            or entry.operation != "update"
            or type(entry.object_id) is not str
            or entry.object_id != ticket_id
            or type(entry.columns) is not frozenset
            or not entry.columns
            or type(bump) is not bool
            or self._bump is not bump
            or ("bookkeeping" in entry.columns) != bump
            or self._now != now
            or (sets is not None and type(sets) is not dict)
            or len(self._fields) != len(sets or {})
        ):
            return _UNCOVERED
        for key, value in self._fields:
            if (
                sets is None
                or key not in sets
                or type(sets[key]) is not type(value)
                or sets[key] != value
            ):
                return _UNCOVERED
        if self._own_state:
            if entry.actions is not None or entry.required_actions is not None or not entry.value:
                return _UNCOVERED
            return Scope((), (entry,), own_state=True)
        # A patch can require several actions together. Every other caller supplies
        # exactly one checked action, never a choice between possible actions.
        if entry.required_actions is not None:
            if entry.actions is not None or entry.columns != {"bookkeeping"}:
                return _UNCOVERED
            actions = entry.required_actions
            known = _PROJECT_ACTIONS
        elif type(entry.actions) is tuple and len(entry.actions) == 1:
            actions = entry.actions
            known = _SINGLE_ACTIONS
        else:
            return _UNCOVERED
        if (
            type(actions) is not tuple
            or not actions
            or not all(type(a) is str and a in known for a in actions)
        ):
            return _UNCOVERED
        return Scope(actions, (entry,))


def change_ticket(
    tx: Tx,
    ticket_id: str,
    sets: Mapping[str, Any] | None = None,
    *,
    now: str | None = None,
    bump: bool = True,
    intent: TicketChange | None = None,
) -> None:
    """Write `sets` (column -> value; `None` writes NULL), bump the version once and stamp
    `updated_at` with `now` (a moment the caller already holds, so two tickets of one change carry
    the same one; else the clock is read here).

    `bump=False` writes the columns alone when the caller already accounts for the version."""
    columns = list(sets or {})
    if not all(PLAIN_COLUMN.fullmatch(column) for column in columns):
        # only a plain column name may reach the SQL text: no quoting, no capitals, nothing else
        raise ValueError("change_ticket takes plain lowercase column names only")
    if TEXT_COLUMNS & set(columns):
        # a programming error, never a request: the text has its own road
        raise ValueError("change_ticket never writes a ticket's text: use body_revisions")
    parts = [f"{column} = ?" for column in columns]
    stamped = (now or now_iso(),) if bump else ()  # `bump=False` reads no clock
    scope = _UNCOVERED
    if tx.write_journal_on and type(intent) is TicketChange:
        scope = intent.take(tx.write_identity, ticket_id, sets, bump, now)
    # Even absent evidence needs a scope. Never inherit an enclosing writer's permission.
    with authorize(tx, scope.actions, scope.footprint, own_state=scope.own_state):
        tx.execute(
            f"UPDATE tickets SET {', '.join([*parts, *(['version = version + 1', 'updated_at = ?'] if bump else [])])} WHERE id = ?",  # noqa: S608, E501 - columns are the caller's constants
            (*(sets or {}).values(), *stamped, ticket_id),
        )


@dataclass(slots=True, repr=False)
class Assignment:
    """A checked handoff or claim. The actual park effect is known only after the fresh read."""

    identity: WriteIdentity | None
    ticket_id: str
    actor_id: str
    assignee: str | None
    actions: tuple[str, ...]
    bump: bool = True
    status: str | None = None
    changes_hands: bool = True

    def take(
        self,
        identity: WriteIdentity,
        actor_id: str,
        *,
        returns_to_parker: bool,
        kept: bool,
        kept_at: object,
    ) -> TicketChange | None:
        origin, self.identity = self.identity, None
        if origin is not identity or self.actor_id != actor_id:
            return None
        groups = {"assign"} if self.changes_hands else set()
        if self.bump:
            groups.add("bookkeeping")
        expected: dict[str, object] = {"assignee_id": self.assignee}
        if kept:
            if type(kept_at) is not str:
                return None
            expected.update(parked_kept_at=kept_at, parked_kept_for=self.assignee)
        if kept or returns_to_parker:
            groups.add("park")
        entry = Entry(
            "tickets",
            "update",
            self.ticket_id,
            columns=frozenset(groups),
            value=self.status,
            actions=self.actions,
        )
        return TicketChange(identity, entry, expected, bump=self.bump)


def change_assignee(
    tx: Tx,
    ticket_id: str,
    actor_id: str,
    new_assignee: str | None,
    *,
    bump: bool = True,
    assignment: Assignment | None = None,
) -> None:
    """CL-616: the assignee write of the writers that hand a ticket over by themselves (the
    membership hand-off, an automation's send-to, a release's lead change, a lead taking a ticket):
    the column, the `assignee` history row (old = the assignee the ticket has now), and, when a
    park is in force and the ticket goes to someone OTHER than its parker, the park's "kept" note,
    exactly as the manual reassignment writes it (`park.note_reassigned`: `parked_kept_at`,
    `parked_kept_for` in the same UPDATE, then the `park_kept` row), by the same actor. The same
    assignee again (a release's lead set to the carrier's own assignee) is no change of hands: the
    write and the `assignee` row stay as they were, with no note and no refresh of `parked_kept_*`.

    To the parker: nothing is added here. The trigger `trg_tickets_park_to_parker` clears the park
    for every writer, as it did before. The ticket is read again here, never taken from the caller:
    a caller's row can be older than a move in the same transaction (the board-move claim), and a
    park the status trigger cleared since must not be noted as kept. An unparked ticket gets the
    same statement and the same row as before (no clock read, nothing else written)."""
    from crewhub_loops.domain import park  # noqa: PLC0415 - park imports far more than this module

    ticket = tx.query_one("SELECT * FROM tickets WHERE id = ?", (ticket_id,))
    assert ticket is not None
    sets: dict[str, object] = {"assignee_id": new_assignee}
    # the note only for a REAL change of hands, as the manual road (`tickets.update_ticket` skips an
    # unchanged assignee): the same assignee again keeps the write and the row it had, nothing more
    unchanged = new_assignee == ticket["assignee_id"]
    to_parker = new_assignee is not None and new_assignee == ticket["parked_by"]
    notes = (
        []
        if unchanged or to_parker
        else park.note_reassigned(tx, ticket, actor_id, new_assignee, sets)
    )
    # Scope only the UPDATE. A kept note or the return-to-parker trigger (even for an
    # expired park) also changes the park columns of this ticket.
    intent = None
    if tx.write_journal_on and type(assignment) is Assignment:
        intent = assignment.take(
            tx.write_identity,
            actor_id,
            returns_to_parker=to_parker and ticket["parked_until"] is not None,
            kept=bool(notes),
            kept_at=sets.get("parked_kept_at"),
        )
    change_ticket(tx, ticket_id, sets, bump=bump, intent=intent)
    tx.add_history(ticket_id, actor_id, "assignee", ticket["assignee_id"], new_assignee)
    for field, old, new in notes:
        tx.add_history(ticket_id, actor_id, field, old, new)
