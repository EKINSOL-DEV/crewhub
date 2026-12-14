"""Milestones (CL-37 M2a): list, create, read, edit, order, archive, restore, delete.

Reads are open to signed-in principals. Lifecycle writes are decided in the domain: people
and project administration right holders may write; deletion remains human-only.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.serializers_milestones import milestone_out, milestone_summaries
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, PrincipalDep, require_human
from crewhub_loops.contracts.milestones import (
    CreateMilestoneRequest,
    MilestoneResponse,
    MilestonesResponse,
    MoveMilestoneRequest,
    PatchMilestoneRequest,
    RevisionRequest,
)
from crewhub_loops.domain import milestones as service
from crewhub_loops.domain.milestone_text import sanitize_description

MOUNT_ORDER = 360  # CL-592.1: where create_app mounts this router (today's order)
AUDIT_DELEGATED = (  # CL-592.1: audit actions with the shared delegated-write evidence
    "milestones.archive",
    "milestones.create",
    "milestones.move",
    "milestones.patch",
    "milestones.restore",
)
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "project_admin_right": [
        ("PATCH", "/api/milestones/{ref}"),
        ("POST", "/api/milestones/{ref}/archive"),
        ("POST", "/api/milestones/{ref}/move"),
        ("POST", "/api/milestones/{ref}/restore"),
        ("POST", "/api/projects/{slug}/milestones"),
    ],
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "viewer_read": [
        ("GET", "/api/projects/{slug}/milestones"),
    ],
}
router = APIRouter(prefix="/api")

Human = Annotated[Principal, Depends(require_human)]


@router.get("/projects/{slug}/milestones")
def list_milestones(
    slug: str,
    _: PrincipalDep,
    state: StateDep,
    milestone_state: Annotated[
        Literal["planned", "active", "done", "cancelled"] | None, Query(alias="state")
    ] = None,
    archived: Annotated[int, Query(ge=0, le=1)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> MilestonesResponse:
    rows, next_cursor = service.list_milestones(
        state.db, slug, state=milestone_state, archived=bool(archived), limit=limit, cursor=cursor
    )
    return MilestonesResponse(
        milestones=milestone_summaries(state.db, rows), next_cursor=next_cursor
    )


@router.post("/projects/{slug}/milestones", status_code=201)
def create_milestone(
    slug: str, body: CreateMilestoneRequest, principal: PrincipalDep, state: StateDep
) -> MilestoneResponse:
    row = service.create_milestone(
        state.db,
        state.bus,
        slug,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        authorization=principal,
        title=body.title,
        description=sanitize_description(body.description, body.description_markdown),
        target_date=body.target_date,
        owner_id=body.owner_id,
    )
    return MilestoneResponse(milestone=milestone_out(state.db, row))


@router.get("/milestones/{ref}")
def get_milestone(ref: str, _: PrincipalDep, state: StateDep) -> MilestoneResponse:
    row = service.get_active_milestone(state.db, ref)
    return MilestoneResponse(milestone=milestone_out(state.db, row))


@router.patch("/milestones/{ref}")
def patch_milestone(
    ref: str, body: PatchMilestoneRequest, principal: PrincipalDep, state: StateDep
) -> MilestoneResponse:
    """A field that is absent is left alone; `targetDate` and `ownerId` sent as `null` clear it. A
    description is `description` or `descriptionMarkdown` (an empty Markdown string clears it)."""
    sent = body.model_fields_set - {"revision"}
    if not sent:
        raise ApiError("validation_error", "Nothing to change", {"field": "title"})
    changes: dict[str, object] = {}
    if "title" in sent and body.title is not None:
        changes["title"] = body.title
    if "target_date" in sent:
        changes["target_date"] = body.target_date
    if "owner_id" in sent:
        changes["owner_id"] = body.owner_id
    if "state" in sent and body.state is not None:
        changes["state"] = body.state
    description = sanitize_description(body.description, body.description_markdown)
    if description is not None:
        changes["description"] = description
    row = service.patch_milestone(
        state.db,
        state.bus,
        ref,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        authorization=principal,
        revision=body.revision,
        changes=changes,
    )
    return MilestoneResponse(milestone=milestone_out(state.db, row))


@router.post("/milestones/{ref}/move")
def move_milestone(
    ref: str, body: MoveMilestoneRequest, principal: PrincipalDep, state: StateDep
) -> MilestoneResponse:
    row = service.move_milestone(
        state.db,
        state.bus,
        ref,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        authorization=principal,
        revision=body.revision,
        after_id=body.after_id,
    )
    return MilestoneResponse(milestone=milestone_out(state.db, row))


@router.post("/milestones/{ref}/archive")
def archive_milestone(
    ref: str, body: RevisionRequest, principal: PrincipalDep, state: StateDep
) -> MilestoneResponse:
    row = service.archive_milestone(
        state.db,
        state.bus,
        ref,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        authorization=principal,
        revision=body.revision,
    )
    return MilestoneResponse(milestone=milestone_out(state.db, row))


@router.post("/milestones/{ref}/restore")
def restore_milestone(
    ref: str, body: RevisionRequest, principal: PrincipalDep, state: StateDep
) -> MilestoneResponse:
    row = service.restore_milestone(
        state.db,
        state.bus,
        ref,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        authorization=principal,
        revision=body.revision,
    )
    return MilestoneResponse(milestone=milestone_out(state.db, row))


@router.delete("/milestones/{ref}", status_code=204)
def delete_milestone(
    ref: str,
    principal: Human,
    state: StateDep,
    revision: Annotated[int, Query(ge=1)],
) -> Response:
    service.delete_milestone(
        state.db,
        state.bus,
        ref,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        revision=revision,
    )
    return Response(status_code=204)
