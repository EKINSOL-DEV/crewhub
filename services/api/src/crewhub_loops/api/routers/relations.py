"""Ticket relations (T64, CL-44): `POST /api/tickets/{ref}/blockers {by}` makes `by` block `ref`
until Review; `DELETE /api/tickets/{ref}/blockers/{other}` drops it. Both answer with the blocked
ticket's detail (`blockedBy`, `blocking`); the delete is 204."""

from fastapi import APIRouter, Depends, Request, Response

from crewhub_loops.api.shows_outside import written
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import PrincipalDep, require_user
from crewhub_loops.auth.write_boundary import note_other_ticket, write_boundary
from crewhub_loops.contracts.tickets import AddBlockerRequest, TicketResponse
from crewhub_loops.domain import relations

MOUNT_ORDER = 310  # CL-592.1: where create_app mounts this router (today's order)
router = APIRouter(prefix="/api", dependencies=[Depends(require_user), Depends(write_boundary)])


@router.post("/tickets/{ref}/blockers", status_code=201)
def add_blocker(
    ref: str, body: AddBlockerRequest, principal: PrincipalDep, state: StateDep, request: Request
) -> TicketResponse:
    """400 self, 404 unknown ticket, 409 `relation_exists`, `relation_cycle` or
    `ticket_archived`."""
    # CL-315: the OTHER ticket changes too (version, history, events): judged as a target of its own
    note_other_ticket(state, request, principal, "/api/tickets/{ref}/blockers", body.by.strip())
    row = relations.add_block(
        state.db, state.bus, ref, blocker_ref=body.by.strip(), actor_id=principal.id
    )
    return written(state, row, request, principal)


@router.delete("/tickets/{ref}/blockers/{other}", status_code=204)
def remove_blocker(
    ref: str, other: str, principal: PrincipalDep, state: StateDep, request: Request
) -> Response:
    note_other_ticket(state, request, principal, "/api/tickets/{ref}/blockers/{other}", other)
    relations.remove_block(state.db, state.bus, ref, blocker_ref=other, actor_id=principal.id)
    return Response(status_code=204)
