"""CL-610 (ticket writes), PR1: the ONE place that writes a ticket's columns and bumps its version.

`change_ticket` is the UPDATE of a ticket that changes it: the columns the caller names, then
`version = version + 1, updated_at = ?`, in ONE statement. What a change also writes (the history
row, the event, the audit entry, the delivery) stays with the caller and in the caller's order:
the five sites that use it today write those in different orders and with different payloads, and
a function that took them over would move statements. It grows a parameter when a site that
moves needs it, not before.
"""

import re
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from typing import Any

from crewhub_loops.domain.tx import Tx
from crewhub_loops.timeutil import now_iso

# a column name that may be put into the statement: lowercase letters and underscores only
# (checked BEFORE the text columns, so neither a quoted nor a capitalised name gets past)
PLAIN_COLUMN = re.compile(r"[a-z_]+")
# the columns that hold what a person wrote: never overwritten without keeping the previous text
TEXT_COLUMNS = frozenset({"title", "body_json", "body_text"})


def change_ticket(
    tx: Tx,
    ticket_id: str,
    sets: Mapping[str, Any] | None = None,
    *,
    now: str | None = None,
    bump: bool = True,
) -> None:
    """Write `sets` (column -> value; `None` writes NULL), bump the version once and stamp
    `updated_at` with `now` (a moment the caller already holds, so two tickets of one change carry
    the same one; else the clock is read here).

    `bump=False` writes the columns and nothing else: for the one caller whose own move bumps the
    version and stamps the time (`waits.set_wait`, inside `ticket done`)."""
    columns = list(sets or {})
    if not all(PLAIN_COLUMN.fullmatch(column) for column in columns):
        # only a plain column name may reach the SQL text: no quoting, no capitals, nothing else
        raise ValueError("change_ticket takes plain lowercase column names only")
    if TEXT_COLUMNS & set(columns):
        # a programming error, never a request: the text has its own road
        raise ValueError("change_ticket never writes a ticket's text: use body_revisions")
    parts = [f"{column} = ?" for column in columns]
    stamped = (now or now_iso(),) if bump else ()  # `bump=False` reads no clock
    tx.execute(
        f"UPDATE tickets SET {', '.join([*parts, *(['version = version + 1', 'updated_at = ?'] if bump else [])])} WHERE id = ?",  # noqa: S608, E501 - columns are the caller's constants
        (*(sets or {}).values(), *stamped, ticket_id),
    )


def change_assignee(
    tx: Tx,
    ticket_id: str,
    actor_id: str,
    new_assignee: str | None,
    *,
    bump: bool = True,
    scope_for: Callable[[str, bool], AbstractContextManager[None]] | None = None,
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
    with (
        scope_for(ticket_id, bool(notes) or (to_parker and ticket["parked_until"] is not None))
        if scope_for is not None
        else nullcontext()
    ):
        change_ticket(tx, ticket_id, sets, bump=bump)
    tx.add_history(ticket_id, actor_id, "assignee", ticket["assignee_id"], new_assignee)
    for field, old, new in notes:
        tx.add_history(ticket_id, actor_id, field, old, new)
