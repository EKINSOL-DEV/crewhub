"""CL-373 b, slice 2: ticking a line of a list an automation put on a ticket.

The list is fixed (the migration's triggers); the ONE write is a line's tick. Only a PERSON ticks
or unticks (an agent reads), as with Done: the route refuses an agent key before anything is read
(`require_human`), and this function refuses an agent actor again (a second wall, for a caller that
is not the route). The line must belong to the list and the list to the ticket named in the path;
an archived ticket takes no tick. Setting the state a line already has changes nothing and emits
nothing (a second click, a retry). A tick is not an edit of the ticket's text: its version is not
touched, so a tick never makes a person's open edit stale.
"""

from __future__ import annotations

import sqlite3

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import role_asks
from crewhub_loops.domain.common import load_party
from crewhub_loops.domain.tickets import get_ticket, require_active
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import now_iso


def tick(
    db: Database,
    bus: Bus | None,
    ref: str,
    checklist_id: str,
    item_id: str,
    *,
    actor_id: str,
    done: bool,
) -> sqlite3.Row:
    """Set the line ticked (`done`) or cleared; returns the ticket."""
    with write_tx(db, bus) as tx:
        ticket = get_ticket(tx, ref)
        actor = load_party(tx, actor_id)
        if actor is None or actor.kind != "user":
            raise ApiError("human_only_tick", "Only a person ticks a line", status=403)
        require_active(ticket)
        item = tx.query_one(
            "SELECT i.id, i.text, i.done FROM ticket_checklist_items i"
            " JOIN ticket_checklists c ON c.id = i.checklist_id"
            " WHERE i.id = ? AND c.id = ? AND c.ticket_id = ?",
            (item_id, checklist_id, ticket["id"]),
        )
        if item is None:
            raise ApiError("not_found", "No such line on this ticket")
        if bool(item["done"]) != done:
            role_asks.ask(tx, actor_id, "ticket.checklist", str(ticket["project_id"]))
            tx.execute(
                "UPDATE ticket_checklist_items SET done = ?, done_by = ?, done_at = ? WHERE id = ?",
                (int(done), actor_id if done else None, now_iso() if done else None, item_id),
            )
            tx.emit(
                "ticket.updated",
                actor_id=actor_id,
                ticket_id=str(ticket["id"]),
                payload={
                    "changed": ["checklist"],
                    "checklist": {"id": checklist_id, "item": item_id, "done": done},
                },
            )
        return ticket
