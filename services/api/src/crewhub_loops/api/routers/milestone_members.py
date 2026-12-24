"""Milestone membership and preparation (CL-37 M2b): prepared (held) tickets, attach, detach,
list.

The door admits people and lead agents; the domain decides which (a person, the project's lead
agent, the milestone's owner agent). A prepared ticket creates no delivery. Every route needs the
project's `milestones` feature on (409 `feature_off`, reads too)."""

import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from crewhub_loops.api.bodies import sanitize_input
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.serializers import TicketBatch, ticket_detail
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, PrincipalDep
from crewhub_loops.auth.write_boundary import write_boundary
from crewhub_loops.contracts.common import Status
from crewhub_loops.contracts.milestones import (
    AttachTicketsRequest,
    AttachTicketsResponse,
    CreateHeldTicketRequest,
    DetachTicketsRequest,
    DetachTicketsResponse,
    MemberTicket,
    MilestoneRef,
    TransferredTicket,
)
from crewhub_loops.contracts.tickets import TicketResponse, TicketsResponse
from crewhub_loops.domain import lifecycle, typed_text
from crewhub_loops.domain import milestone_members as members
from crewhub_loops.domain import tickets as ticket_service
from crewhub_loops.domain.milestones import get_active_milestone, milestone_key
from crewhub_loops.domain.projects import get_project_by_id
from crewhub_loops.domain.tickets import TicketFilter
from crewhub_loops.domain.tx import Tx
from crewhub_loops.uploads import attachment_hook, bind

MOUNT_ORDER = 370  # CL-592.1: where create_app mounts this router (today's order)
router = APIRouter(prefix="/api", dependencies=[Depends(write_boundary)])


def require_human_or_lead(principal: PrincipalDep) -> Principal:
    """The door of the membership routes: a person or a lead agent (the domain decides which)."""
    if not principal.is_human and principal.agent_role != "lead":
        raise ApiError("forbidden", "Only a person or a lead agent can do this")
    return principal


Organiser = Annotated[Principal, Depends(require_human_or_lead)]


def _member(row: sqlite3.Row) -> MemberTicket:
    return MemberTicket(id=row["id"], key=row["key"], version=row["version"])


@router.post("/milestones/{ref}/tickets/new", status_code=201)
def create_held_ticket(
    ref: str, body: CreateHeldTicketRequest, principal: Organiser, state: StateDep
) -> TicketResponse:
    """A prepared ticket in Backlog: it belongs to the milestone and wakes nobody until a person
    releases it (`PATCH /api/tickets/{ref} {held: false}`) or hands it off."""
    milestone = get_active_milestone(state.db, ref)
    sanitized = sanitize_input(body, hook=attachment_hook(state.db, principal.id, None))
    attachment_ids = [] if sanitized is None else sanitized.attachment_ids

    def bind_attachments(tx: Tx, ticket: sqlite3.Row) -> None:
        bind(tx, str(ticket["id"]), None, attachment_ids, principal)

    kwargs = {k: getattr(body, k) for k in ("kind", "priority") if getattr(body, k) is not None}
    row = members.create_held_ticket(
        state.db,
        state.bus,
        str(milestone["id"]),
        actor_id=principal.id,
        title=body.title,
        body=None if sanitized is None else sanitized.envelope,
        body_text="" if sanitized is None else sanitized.body_text,
        label_ids=body.labels,
        deploy_unavailable=lifecycle.unavailable(state.services, "deploy"),
        extra=bind_attachments,
        check_typed=typed_text.check_typed(
            typed_text.plain("title", body.title)
            + (
                []
                if sanitized is None
                else typed_text.rich("description", sanitized.doc, sanitized.body_text)
            )
        ),
        **kwargs,
    )
    return TicketResponse(ticket=ticket_detail(state.db, row, principal))


@router.post("/milestones/{ref}/attach")
def attach_tickets(
    ref: str, body: AttachTicketsRequest, principal: Organiser, state: StateDep
) -> AttachTicketsResponse:
    """All or nothing. A ticket that is in another milestone moves (a transfer); one that is here
    already is left alone. 409 `snapshot_stale {ids}` when a ticket changed since the caller saw
    it."""
    attached, transferred = members.attach_tickets(
        state.db,
        state.bus,
        ref,
        actor_id=principal.id,
        revision=body.revision,
        tickets=[(t.id, t.version) for t in body.tickets],
    )
    return AttachTicketsResponse(
        attached=[_member(r) for r in attached],
        transferred=[
            TransferredTicket(
                **_member(row).model_dump(),
                source=_ref(state, source),
            )
            for row, source in transferred
        ],
    )


def _ref(state: StateDep, milestone: sqlite3.Row) -> MilestoneRef:
    project = get_project_by_id(state.db, str(milestone["project_id"]))
    return MilestoneRef(
        id=milestone["id"],
        key=milestone_key(str(project["key"]), int(milestone["number"])),
        number=milestone["number"],
        title=milestone["title"],
        state=milestone["state"],
    )


@router.post("/milestones/{ref}/detach")
def detach_tickets(
    ref: str, body: DetachTicketsRequest, principal: Organiser, state: StateDep
) -> DetachTicketsResponse:
    """All or nothing, with a reason (1-200 characters). There is no ticket status for it."""
    rows = members.detach_tickets(
        state.db,
        state.bus,
        ref,
        actor_id=principal.id,
        revision=body.revision,
        tickets=[(t.id, t.version) for t in body.tickets],
        reason=body.reason,
    )
    return DetachTicketsResponse(detached=[_member(r) for r in rows])


@router.get("/milestones/{ref}/tickets")
def milestone_tickets(
    ref: str,
    _: PrincipalDep,
    state: StateDep,
    status: Annotated[list[Status] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> TicketsResponse:
    """The milestone's tickets, newest update first (archived ones included: they are Done)."""
    milestone = get_active_milestone(state.db, ref)
    flt = TicketFilter(
        # scoped to the milestone's project: an archived project's milestone stays readable
        project_id=str(milestone["project_id"]),
        milestone=[str(milestone["id"])],
        status=list(status or []),
        include_archived=True,
    )
    rows, next_cursor = ticket_service.list_tickets(state.db, flt, limit=limit, cursor=cursor)
    return TicketsResponse(tickets=TicketBatch(state.db, rows).summaries(), next_cursor=next_cursor)
