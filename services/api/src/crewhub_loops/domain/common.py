"""Helpers shared by the domain services: readers, principals, cursors, text clipping."""

import base64
import binascii
import json
import sqlite3
import unicodedata
from collections.abc import Callable, Collection, Sequence
from types import TracebackType
from typing import Any, Protocol

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain.routing import SMOKE_LABEL, Party, Route
from crewhub_loops.domain.ticket_write import Assignment, change_assignee
from crewhub_loops.domain.tx import Tx

# CL-624 step 3: the type of the `check_typed` callback a route that takes TYPED text hands to the
# domain function that owns the write's transaction (built by `domain/typed_text.check_typed`, run
# by `typed_text.judged_last`; its argument: the texts that are COPIED, not typed). Kept here, a
# module without imports of its own domain, so the write functions can name it without a cycle.
CheckTyped = Callable[[Collection[str]], None]


class judged_last:  # noqa: N801 - read as a phrase in the `with` line
    """`with write_tx(db, bus) as tx, judged_last(check_typed) as judge:` makes the check the LAST
    thing of the transaction's body. Context managers exit inner first (the language's rule), so
    this exit runs before `write_tx`'s: it calls the check only when the body ended WITHOUT an
    exception (a `return` inside the body is such an end), and what the check raises goes into
    `write_tx`'s exit as an exception: the whole transaction rolls back. With `None` it does
    nothing. `judge.copied` may be set inside the body (the stored labels of a grill question)."""

    def __init__(self, check: CheckTyped | None) -> None:
        self.check = check
        self.copied: frozenset[str] = frozenset()

    def __enter__(self) -> "judged_last":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if exc_type is None and self.check is not None:
            self.check(self.copied)


SNIPPET_LEN = 500


class Reader(Protocol):
    """Anything that can run a read: `Database` (own lock), `ReadTx` (a `db.reading()` window) or
    `Tx` (inside a write transaction)."""

    def query(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> list[sqlite3.Row]: ...

    def query_one(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> sqlite3.Row | None: ...


def principal_ref(reader: Reader, pid: str | None) -> Any:
    if pid is None:
        return None
    row = reader.query_one("SELECT id, kind, display_name FROM principals WHERE id = ?", (pid,))
    return (
        None
        if row is None
        else {"id": row["id"], "kind": row["kind"], "display_name": row["display_name"]}
    )


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def snippet(text: str | None) -> str | None:
    """Plain-text excerpt stored in history rows (bodies are never copied whole)."""
    return None if text is None else clip(text, SNIPPET_LEN)


def strip_control(text: str) -> str:
    """Whitespace controls become a space, every other control/format character is dropped."""
    out: list[str] = []
    for ch in text:
        if ch in "\n\r\t":
            out.append(" ")
        elif not unicodedata.category(ch).startswith("C"):
            out.append(ch)
    return "".join(out)


def encode_cursor(values: list[Any]) -> str:
    raw = json.dumps(values, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str | None, size: int) -> list[Any] | None:
    if cursor is None:
        return None
    try:
        values = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    except (binascii.Error, ValueError):
        raise ApiError("validation_error", "Invalid cursor") from None
    if not isinstance(values, list) or len(values) != size:
        raise ApiError("validation_error", "Invalid cursor")
    return values


def get_principal(reader: Reader, principal_id: str) -> sqlite3.Row | None:
    """A principal with its agent columns (`agent_role`, `agent_disabled`, `herdr_session`)."""
    return reader.query_one(
        "SELECT p.id, p.kind, p.display_name, a.role AS agent_role, a.disabled AS agent_disabled,"
        " a.herdr_session, a.successor_id AS agent_successor_id, a.external AS agent_external,"
        " a.viewer AS agent_viewer"
        " FROM principals p"
        " LEFT JOIN agents a ON a.principal_id = p.id"
        " WHERE p.id = ?",
        (principal_id,),
    )


def is_off(reader: Reader, principal_id: str) -> bool:
    """The account of this person or agent is switched off, or the agent was removed: nobody
    answers there (CL-959)."""
    return (
        reader.query_one(
            "SELECT 1 FROM principals p LEFT JOIN agents a ON a.principal_id = p.id"
            " LEFT JOIN users u ON u.principal_id = p.id WHERE p.id = ?"
            " AND ((p.kind = 'agent' AND COALESCE(a.disabled, 1) = 1)"
            " OR (p.kind = 'user' AND COALESCE(u.disabled, 1) = 1))",
            (principal_id,),
        )
        is not None
    )


def require_not_renamed(reader: Reader, principal_id: str | None, field: str) -> None:
    """The old name of a renamed agent (a disabled agent with a successor) is an alias: it may be
    mentioned, but never given work. 409 `agent_renamed`, and the message names the successor."""
    if principal_id is None:
        return
    row = get_principal(reader, principal_id)
    if row is None or not row["agent_disabled"] or row["agent_successor_id"] is None:
        return
    from crewhub_loops.domain.identity_migration import resolve_alias

    successor = resolve_alias(reader, principal_id) or str(row["agent_successor_id"])
    raise ApiError(
        "agent_renamed",
        f"{principal_id} was renamed to {successor}: use {successor}",
        {"field": field, "successorId": successor},
        status=409,
    )


def require_open_work_not_alias(reader: Reader, ticket: sqlite3.Row) -> None:
    """Invariant: no open ticket has the old name of a renamed agent as assignee or waiting-on.

    Called
    where a ticket becomes (or moves between) open states, so a reopen from Done answers 409
    `agent_renamed` and a person reassigns first."""
    require_not_renamed(reader, ticket["assignee_id"], "assigneeId")
    require_not_renamed(reader, ticket["waiting_on_id"], "waitingOnId")


def require_assignable(reader: Reader, principal_id: str | None, field: str) -> None:
    """`assigneeId`/`waitingOnId` name a user or an agent (never `system`), and never an alias."""
    if principal_id is None:
        return
    require_not_renamed(reader, principal_id, field)
    row = get_principal(reader, principal_id)
    if row is None or row["kind"] == "system":
        raise ApiError("validation_error", f"Unknown principal for {field}", {"field": field})
    require_not_viewer(row, field)


def require_not_viewer(row: sqlite3.Row | None, field: str) -> None:
    """L1: a viewer key (CrewHub World) only looks. It is never given work (an assignee, a lead, a
    handoff recipient) and never sent a message: it cannot pick either up, so the work would stand
    still. A plain sentence, the same everywhere."""
    if row is not None and "agent_viewer" in row.keys() and row["agent_viewer"]:  # noqa: SIM118
        raise ApiError(
            "validation_error",
            "A viewer only looks and cannot be given work: choose an agent that works",
            {"field": field, "reason": "viewer"},
        )


def is_tutorial_project(project: sqlite3.Row) -> bool:
    """A `projects` row of a tutorial run (O8a); false on a row read before migration 040."""
    return "tutorial_run_id" in project.keys() and project["tutorial_run_id"] is not None  # noqa: SIM118


def require_human_party_in_tutorial(
    reader: Reader, project: sqlite3.Row, principal_id: str | None, field: str
) -> None:
    """409 `tutorial_locked` when a ticket of a tutorial project would be assigned to, or wait
    on, an agent: nothing in the tutorial reaches an agent."""
    if principal_id is None or not is_tutorial_project(project):
        return
    row = get_principal(reader, principal_id)
    if row is not None and row["kind"] == "agent":
        raise ApiError("tutorial_locked", "A tutorial ticket is not for an agent", {"field": field})


def require_no_tutorial_tickets(reader: Reader, ticket_ids: list[str]) -> None:
    """409 `tutorial_locked` when a submitted ticket belongs to a tutorial project, whatever
    the destination: a release or a hand-off is judged on the tickets themselves (O8a)."""
    if not ticket_ids:
        return
    marks = ", ".join("?" for _ in ticket_ids)
    if reader.query_one(
        "SELECT 1 FROM tickets t JOIN projects p ON p.id = t.project_id"  # noqa: S608
        f" WHERE t.id IN ({marks}) AND p.tutorial_run_id IS NOT NULL LIMIT 1",
        tuple(ticket_ids),
    ):
        raise ApiError("tutorial_locked", "A tutorial ticket cannot be released or handed off")


def require_lead_agent(
    reader: Reader, principal_id: str, field: str = "leadId", *, project_lead: bool = True
) -> None:
    """An enabled agent with the role `lead`: a person, a router, a probe or a disabled agent is
    400. Ticket assignee rules are looser and unchanged (`require_assignable`).

    `project_lead` (CL-314): the agent is going to BE a project's lead (or the lead of a new
    project, or its successor), the first point of contact: an external bot never is. A caller
    that only needs "a lead agent that can receive work" (a milestone handoff recipient) says
    `project_lead=False`: an external member may receive work."""
    require_not_renamed(reader, principal_id, field)
    row = get_principal(reader, principal_id)
    if (
        row is None
        or row["kind"] != "agent"
        or row["agent_role"] != "lead"
        or bool(row["agent_disabled"])
    ):
        raise ApiError(
            "validation_error",
            "The lead must be an enabled lead agent",
            {"field": field, "reason": "not_lead"},
        )
    require_not_viewer(row, field)
    if project_lead:
        require_not_external_lead(row, field)


def require_not_external_lead(row: sqlite3.Row | None, field: str = "leadId") -> None:
    """CL-314: an external bot (no lane, no pane) is never a project's first point of contact."""
    if row is not None and "agent_external" in row.keys() and row["agent_external"]:  # noqa: SIM118
        raise ApiError(
            "validation_error",
            "An external bot cannot be the lead of a project: it can be a member",
            {"field": field, "reason": "external"},
        )


def load_party(reader: Reader, principal_id: str | None) -> Party | None:
    if principal_id is None:
        return None
    row = get_principal(reader, principal_id)
    if row is None:
        return None
    return Party(
        id=str(row["id"]),
        kind=str(row["kind"]),
        agent_role=None if row["agent_role"] is None else str(row["agent_role"]),
        disabled=bool(row["agent_disabled"]),
        successor_id=None if row["agent_successor_id"] is None else str(row["agent_successor_id"]),
        external=bool(row["agent_external"]),
        viewer=bool(row["agent_viewer"]),
    )


def has_subtasks(reader: Reader) -> bool:
    """The database has the subtask column. Always true but for the migration tests, which build a
    database from before it and still create tickets and deliveries on it."""
    return (
        reader.query_one("SELECT 1 FROM pragma_table_info('tickets') WHERE name = 'parent_id'")
        is not None
    )


def create_deliveries(
    tx: Tx,
    event_seq: int,
    ticket_id: str,
    routes: Sequence[Route],
    comment_id: str | None = None,
    *,
    addressed: bool = True,
) -> list[str]:
    """One delivery (and its `delivery.created` event) per route, in the caller's transaction.
    A ticket labelled `smoke` (routing.SMOKE_LABEL) gets none: smoke data never wakes a lane, and
    nor does a subtask of a held parent (it is held with it, CL-111 S3). While dispatch is gated
    (`Tx.add_delivery`, which `addressed` is for) none is made either."""
    if routes and tx.query_one(
        "SELECT 1 FROM ticket_labels tl JOIN labels l ON l.id = tl.label_id"
        " WHERE tl.ticket_id = ? AND l.name = ?",
        (ticket_id, SMOKE_LABEL),
    ):
        return []
    # CL-111 S3: a HELD parent holds its subtasks: nobody is woken for them. (A database from before
    # the subtask migration has no `parent_id`: `has_subtasks`.)
    if (
        routes
        and has_subtasks(tx)
        and tx.query_one(
            "SELECT 1 FROM tickets t JOIN tickets pr ON pr.id = t.parent_id"
            " WHERE t.id = ? AND pr.held_at IS NOT NULL",
            (ticket_id,),
        )
    ):
        return []
    made = (
        tx.add_delivery(
            event_seq,
            route.recipient_id,
            ticket_id,
            route.reason,
            comment_id,
            addressed=addressed,
        )
        for route in routes
    )
    return [delivery_id for delivery_id in made if delivery_id is not None]


def require_party(reader: Reader, principal_id: str) -> Party:
    party = load_party(reader, principal_id)
    if party is None:
        raise ApiError("validation_error", "Unknown actor")
    return party


def is_project_lead(reader: Reader, ticket: sqlite3.Row, actor_id: str) -> bool:
    """`actor_id` is an agent and the lead of the ticket's project."""
    party = load_party(reader, actor_id)
    project = reader.query_one("SELECT lead_id FROM projects WHERE id = ?", (ticket["project_id"],))
    return (
        party is not None
        and party.kind == "agent"
        and project is not None
        and project["lead_id"] == actor_id
    )


def auto_assign_lead(
    tx: Tx,
    ticket: sqlite3.Row,
    actor_id: str,
    *,
    bump_version: bool,
    assignment: Assignment | None = None,
) -> bool:
    """An agent that is the project lead acts on a ticket nobody holds: it takes the ticket.

    Same transaction as the caller's change: assignee column, `assignee` history row and a
    `ticket.updated` event. `bump_version` is False when the caller's own UPDATE already bumped
    it (a move). Only when the assignee is empty and the ticket is not archived; never overrides
    a person or an agent.
    """
    if ticket["assignee_id"] is not None or ticket["archived_at"] is not None:
        return False
    if not is_project_lead(tx, ticket, actor_id):
        return False
    ticket_id = str(ticket["id"])
    change_assignee(tx, ticket_id, actor_id, actor_id, bump=bump_version, assignment=assignment)
    tx.emit(
        "ticket.updated",
        actor_id=actor_id,
        ticket_id=ticket_id,
        payload={"changed": ["assignee"], "assignee": {"old": None, "new": actor_id}},
    )
    return True


# SQL over a blocker row aliased `b`: it still blocks. A blocker is delivered in Review/Done or
# archived, and NOT rejected (CL-89: a rejected blocker was never built, so it never releases;
# a person removes the relation or decides). One predicate for the derived "blocked", the list
# filter and the watchdog.
NOT_DELIVERED = (
    "(b.resolution IS NOT NULL OR (b.status NOT IN ('review', 'done') AND b.archived_at IS NULL))"
)
