"""Ready for deploy (CL-128): finished work that is merged and waits for the next deploy.

It is NOT a sixth status. A ticket is *ready for deploy* when it is In progress AND carries the
global `awaiting-deploy` label (migration 012; the watchdog already leaves such a ticket alone, and
leaving In progress already clears the label with a history row). The board shows those tickets in
their own column between In progress and Review. A person, or the project's lead, marks and unmarks
it through one action, only on a project with the `deploy` feature on. The label itself is also a
field of the create and edit forms: whoever may create or edit the ticket may set it there."""

import sqlite3
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError, version_conflict
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import lifecycle, role_asks
from crewhub_loops.domain.common import Reader, is_project_lead, load_party
from crewhub_loops.domain.features import DEPLOY, feature_enabled, require_feature
from crewhub_loops.domain.labels import (
    AWAITING_DEPLOY_ID,
    ReadyRemoval,
    clear_awaiting_deploy,
    set_awaiting_deploy,
)
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.ticket_write import TicketChange, change_ticket
from crewhub_loops.domain.tickets import get_ticket, require_active
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.domain.write_journal import Entry, authorize

COLUMN = "ready_for_deploy"


def ready_ids(reader: Reader, ticket_ids: list[str]) -> set[str]:
    """Of these tickets, the ones that are In progress and carry the label (the column's members),
    whatever the flag says."""
    if not ticket_ids:
        return set()
    marks = ", ".join("?" for _ in ticket_ids)
    rows = reader.query(
        "SELECT t.id FROM tickets t JOIN ticket_labels tl"  # noqa: S608
        " ON tl.ticket_id = t.id AND tl.label_id = ?"
        f" WHERE t.status = 'in_progress' AND t.id IN ({marks})",
        (AWAITING_DEPLOY_ID, *ticket_ids),
    )
    return {str(r["id"]) for r in rows}


def is_ready(reader: Reader, ticket: sqlite3.Row) -> bool:
    """In the column NOW: the project has the feature on, the ticket is In progress and carries the
    label."""
    return (
        ticket["status"] == "in_progress"
        and ticket["archived_at"] is None
        and feature_enabled(reader, str(ticket["project_id"]), DEPLOY)
        and str(ticket["id"]) in ready_ids(reader, [str(ticket["id"])])
    )


def ready_tickets(reader: Reader, project_id: str) -> list[sqlite3.Row]:
    """The column's tickets of a project, in board order (unarchived)."""
    return reader.query(
        "SELECT t.* FROM tickets t JOIN ticket_labels tl ON tl.ticket_id = t.id AND tl.label_id = ?"
        " WHERE t.project_id = ? AND t.status = 'in_progress' AND t.archived_at IS NULL"
        " ORDER BY t.position, t.id",
        (AWAITING_DEPLOY_ID, project_id),
    )


def set_ready(
    db: Database,
    bus: Bus | None,
    ref: str,
    *,
    actor_id: str,
    version: int,
    ready: bool,
    deploy_unavailable: lifecycle.Blocked = False,
) -> sqlite3.Row:
    """Mark (`ready=True`) or unmark the ticket. A person or the project's lead; only an In progress
    ticket is marked (409 `not_in_progress`); the feature must be on (409 `feature_off`); a stale
    `version` is 409. Marking a marked ticket (or unmarking one that is not) changes nothing."""
    with write_tx(db, bus) as tx:
        ticket = get_ticket(tx, ref)
        require_active_project(tx, str(ticket["project_id"]))
        require_active(ticket)
        require_feature(tx, str(ticket["project_id"]), DEPLOY)
        party = load_party(tx, actor_id)
        if party is None or not (party.kind == "user" or is_project_lead(tx, ticket, actor_id)):
            raise ApiError(
                "forbidden", "Only a person or the project's lead marks a ticket ready to put live"
            )
        if int(ticket["version"]) != version:
            raise version_conflict(int(ticket["version"]))
        if ready and ticket["status"] != "in_progress":
            raise ApiError(
                "not_in_progress",
                "Only a ticket that is In progress can be ready to put live",
                status=409,
            )
        ticket_id = str(ticket["id"])
        actions = ("ticket.mark_ready",)
        if ready:
            if ticket_id in ready_ids(tx, [ticket_id]):
                return ticket
            role_asks.ask(tx, actor_id, "ticket.mark_ready", str(ticket["project_id"]))
            lifecycle.require_available("deploy", deploy_unavailable)
            label = Entry(
                "ticket_labels", "insert", ticket_id, key=AWAITING_DEPLOY_ID, actions=actions
            )
            with authorize(tx, actions, (label,)):
                set_awaiting_deploy(tx, ticket_id, actor_id)
        else:
            removal = ReadyRemoval(ticket_id, "unmark", actions) if tx.write_journal_on else None
            if not clear_awaiting_deploy(tx, ticket_id, actor_id, removal=removal):
                return ticket
            project_id = str(ticket["project_id"])
            role_asks.ask(tx, actor_id, "ticket.mark_ready", project_id, takes_back=True)
        bookkeeping = Entry(
            "tickets", "update", ticket_id, columns=frozenset({"bookkeeping"}), actions=actions
        )
        change_ticket(tx, ticket_id, intent=TicketChange(tx.write_identity, bookkeeping))
        payload: dict[str, Any] = {"changed": ["labels"], "readyForDeploy": ready}
        tx.emit("ticket.updated", actor_id=actor_id, ticket_id=ticket_id, payload=payload)
        return get_ticket(tx, ticket_id)
