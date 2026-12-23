"""Ticket links: row, history and events. Resolving and fetching live in `links/` (T4)."""

import sqlite3
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import role_asks
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.tickets import get_ticket
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.timeutil import now_iso


def list_links(reader: Reader, ticket_id: str) -> list[sqlite3.Row]:
    return reader.query("SELECT * FROM links WHERE ticket_id = ? ORDER BY rowid", (ticket_id,))


def get_link(reader: Reader, link_id: str) -> sqlite3.Row:
    row = reader.query_one("SELECT * FROM links WHERE id = ?", (link_id,))
    if row is None:
        raise ApiError("not_found", "Link not found")
    return row


def _value(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    return {"type": row["type"], "ref": row["ref"], "url": row["url"]}


def add_link_tx(
    tx: Tx,
    ticket: sqlite3.Row,
    *,
    actor_id: str,
    type_: str,
    link_ref: str,
    url: str,
    title: str | None = None,
    status: str | None = None,
) -> sqlite3.Row:
    """Attach a link inside the caller's transaction (e.g. a `create_ticket` `extra` hook).

    409 `conflict` when the ticket already has it; history `link.added` and event `link.added`.
    """
    link_id = new_id(PREFIXES["link"])
    try:
        tx.execute(
            "INSERT INTO links (id, ticket_id, type, ref, url, title, status, added_by,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (link_id, ticket["id"], type_, link_ref, url, title, status, actor_id, now_iso()),
        )
    except sqlite3.IntegrityError:
        raise ApiError("conflict", "This link is already on the ticket") from None
    row = get_link(tx, link_id)
    tx.add_history(str(ticket["id"]), actor_id, "link.added", None, _value(row))
    tx.emit(
        "link.added",
        actor_id=actor_id,
        ticket_id=str(ticket["id"]),
        payload={"linkId": link_id, "type": type_},
    )
    return row


def add_link(
    db: Database,
    bus: Bus | None,
    ref: str,
    *,
    actor_id: str,
    type_: str,
    link_ref: str,
    url: str,
    title: str | None = None,
    status: str | None = None,
) -> sqlite3.Row:
    """One transaction around `add_link_tx`."""
    with write_tx(db, bus) as tx:
        ticket = get_ticket(tx, ref)
        require_active_project(tx, str(ticket["project_id"]))
        role_asks.ask(
            tx, actor_id, "ticket.link", str(ticket["project_id"]), on=("ticket", str(ticket["id"]))
        )
        row = add_link_tx(
            tx,
            ticket,
            actor_id=actor_id,
            type_=type_,
            link_ref=link_ref,
            url=url,
            title=title,
            status=status,
        )
    return row


def remove_link(db: Database, bus: Bus | None, ref: str, link_id: str, *, actor_id: str) -> None:
    with write_tx(db, bus) as tx:
        ticket = get_ticket(tx, ref)
        require_active_project(tx, str(ticket["project_id"]))
        row = get_link(tx, link_id)
        if row["ticket_id"] != ticket["id"]:
            raise ApiError("not_found", "Link not found")
        role_asks.ask(
            tx, actor_id, "ticket.link", str(ticket["project_id"]), on=("ticket", str(ticket["id"]))
        )
        tx.execute("DELETE FROM links WHERE id = ?", (link_id,))
        tx.add_history(str(ticket["id"]), actor_id, "link.removed", _value(row), None)
        tx.emit(
            "link.removed",
            actor_id=actor_id,
            ticket_id=str(ticket["id"]),
            payload={"linkId": link_id, "type": row["type"]},
        )
