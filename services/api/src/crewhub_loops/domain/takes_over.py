"""CL-853: who hears it when a ticket would go on lying there: the project's lead, or the human
admins of the project when that lead hears nothing any more.

`tells` in the payload of an event names those admins. It stays on the server: only the notices read
it (`event_visibility.sent_payload`, `notifications`)."""

from __future__ import annotations

import sqlite3

from crewhub_loops.domain import held_roles
from crewhub_loops.domain.common import load_party
from crewhub_loops.domain.routing import Party
from crewhub_loops.domain.tx import Tx


def quiet(tx: Tx, ticket: sqlite3.Row) -> bool:
    """A held ticket, or a subtask of one, tells nobody anything, on any road
    (`common.create_deliveries`)."""
    row = tx.query_one(
        "SELECT t.held_at IS NOT NULL OR p.held_at IS NOT NULL AS held FROM tickets t"
        " LEFT JOIN tickets p ON p.id = t.parent_id WHERE t.id = ?",
        (ticket["id"],),
    )
    return row is not None and bool(row["held"])


def lead(tx: Tx, project_id: str, besides: str) -> Party | None:
    """The project's lead when it can hear this, and is not the one it is about."""
    row = tx.query_one("SELECT lead_id FROM projects WHERE id = ?", (project_id,))
    found = None if row is None else load_party(tx, str(row["lead_id"]))
    if found is None or found.id == besides:
        return None
    hears = found.receives_deliveries if found.kind == "agent" else _user_role(tx, found.id)
    return found if hears else None


def admins(tx: Tx, project_id: str) -> list[str]:
    return [
        str(row["principal_id"])
        for row in tx.query(
            "SELECT principal_id, role FROM users WHERE disabled = 0 ORDER BY principal_id"
        )
        if row["role"] == "admin"
        or any(
            role.id == "project_admin"
            for role in held_roles.held_roles(tx, str(row["principal_id"]), project_id)
        )
    ]


def person_works_here(tx: Tx, person_id: str, project_id: str) -> bool:
    """A person that is on, and is an admin or may say something in this project by a role."""
    role = _user_role(tx, person_id)
    return role == "admin" or (
        role is not None
        and any(
            "comment.create" in held.actions
            for held in held_roles.held_roles(tx, person_id, project_id)
        )
    )


def _user_role(tx: Tx, person_id: str) -> str | None:
    row = tx.query_one(
        "SELECT role FROM users WHERE principal_id = ? AND disabled = 0", (person_id,)
    )
    return None if row is None else str(row["role"])
