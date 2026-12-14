"""Milestone hand-off (CL-37 M5): preview, hand-off, the hand-offs of a milestone, undo.

Handing off is a person's: the preview, the hand-off and the undo answer 403 to every agent key,
the project's lead and the milestone's owner included. The list is open to every principal (the
probe too: a safe method). Every route needs the project's `milestones` feature on (409
`feature_off`, reads too); the domain checks it."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from crewhub_loops.api.serializers import Lookup
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, PrincipalDep, require_human
from crewhub_loops.contracts.milestones import (
    ExcludedTicket,
    HandoffOut,
    HandoffPreviewRequest,
    HandoffPreviewResponse,
    HandoffRequest,
    HandoffResponse,
    HandoffsResponse,
    MemberTicket,
    RevisionRequest,
)
from crewhub_loops.domain import milestone_handoff as service

MOUNT_ORDER = 400  # CL-592.1: where create_app mounts this router (today's order)
router = APIRouter(prefix="/api")

Human = Annotated[Principal, Depends(require_human)]


@router.post("/milestones/{ref}/handoff/preview")
def preview_handoff(
    ref: str, principal: Human, state: StateDep, body: HandoffPreviewRequest | None = None
) -> HandoffPreviewResponse:
    """What a hand-off would take now, and what it would leave alone and why. Nothing is written:
    `included` is the snapshot to send to `POST …/handoff`."""
    found = service.preview(state.db, ref, recipient_id=None if body is None else body.recipient_id)
    return HandoffPreviewResponse(
        recipient=Lookup(state.db).require_principal(found.recipient_id),
        included=[
            MemberTicket(id=r["id"], key=r["key"], version=r["version"]) for r in found.included
        ],
        excluded=[
            ExcludedTicket(id=r["id"], key=r["key"], reason=reason)  # type: ignore[arg-type]
            for r, reason in found.excluded
        ],
        cap=service.CAP,
    )


@router.post("/milestones/{ref}/handoff", status_code=201)
def hand_off(
    ref: str, body: HandoffRequest, principal: Human, state: StateDep, response: Response
) -> HandoffResponse:
    """All or nothing. 201 with the new hand-off; a retry with the same `requestId` and body
    answers 200 with the stored result of the first call (409 `request_conflict` when the body
    differs)."""
    result, created = service.hand_off(
        state.db,
        state.bus,
        ref,
        actor_id=principal.id,
        revision=body.revision,
        recipient_id=body.recipient_id,
        tickets=[(t.id, t.version) for t in body.tickets],
        request_id=body.request_id,
    )
    if not created:
        response.status_code = 200
    return HandoffResponse(handoff=HandoffOut.model_validate(result))


@router.get("/milestones/{ref}/handoffs")
def list_handoffs(
    ref: str,
    _: PrincipalDep,
    state: StateDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> HandoffsResponse:
    """Newest first, each with the state of its tickets' deliveries as they are now."""
    handoffs, next_cursor = service.list_handoffs(state.db, ref, limit=limit, cursor=cursor)
    return HandoffsResponse(handoffs=handoffs, next_cursor=next_cursor)


@router.post("/milestones/{ref}/handoffs/{handoff_id}/withdraw")
def withdraw_handoff(
    ref: str, handoff_id: str, body: RevisionRequest, principal: Human, state: StateDep
) -> HandoffResponse:
    """Undo, while every delivery is still `pending` and no ticket changed (409 `handoff_final`,
    409 `snapshot_stale`)."""
    handoff = service.withdraw(
        state.db, state.bus, ref, handoff_id, actor_id=principal.id, revision=body.revision
    )
    return HandoffResponse(handoff=handoff)
