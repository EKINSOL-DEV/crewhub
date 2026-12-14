"""The ticket templates (CL-293, CL-369 part 2): data an owner or an admin edits.

    GET    /api/ticket-templates[?archived=1]       S K  every live template (archived ones only
    when asked)
    GET    /api/ticket-templates/export?names=a,b   A    chosen templates as a FILE (CL-377 S3)
    GET    /api/ticket-templates/{name}             S K  one, whole: body, hints, revisions
    POST   /api/ticket-templates                    A    create
    PUT    /api/ticket-templates/{name}             A    replace (`version` = the one that was
    loaded; stale = 409 version_conflict)
    DELETE /api/ticket-templates/{name}             A    archive (409 template_assigned while a
    type uses it)
    POST   /api/ticket-templates/{name}/restore     A
    POST   /api/ticket-templates/starters           A    add the starter templates that are
    missing; an edited one is never touched

A (a human admin, the owner included) is the only writer: a template shapes every new ticket of a
type. A member reads (they need it to start a ticket); an agent reads and is refused every write
(an admin-scope key is not on the allowlist). The assignments are `PUT /api/project-
types/{id}/templates`.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_admin, require_user
from crewhub_loops.contracts.ticket_templates import (
    CreateTemplateRequest,
    StartersResponse,
    TicketTemplateResponse,
    TicketTemplatesResponse,
    UpdateTemplateRequest,
)
from crewhub_loops.domain import project_type_file as type_file
from crewhub_loops.domain import ticket_template_store as store

MOUNT_ORDER = 150  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    "ticket_template.archive": {"name", "version"},
    "ticket_template.assign": {"after", "before", "projectType"},
    # CL-369 part 2: ticket templates are data. Names and versions only, never the body (its
    # history is
    # `ticket_template_revisions`); `ticket_template.assign` names the type and the assignments
    # before/after
    "ticket_template.create": {"name", "version"},
    "ticket_template.restore": {"name", "version"},
    # the seed on the first start (actor `system`) and "Add starter templates" (the admin): which
    # names were added
    "ticket_template.starters": {"added", "assigned"},
    "ticket_template.update": {"changed", "name", "version"},
}
router = APIRouter(prefix="/api")
AdminDep = Annotated[Principal, Depends(require_admin)]
UserDep = Annotated[Principal, Depends(require_user)]


@router.get("/ticket-templates")
def get_ticket_templates(
    _: UserDep, state: StateDep, archived: Annotated[int, Query(ge=0, le=1)] = 0
) -> TicketTemplatesResponse:
    return TicketTemplatesResponse(
        templates=store.list_templates(state.db, archived=bool(archived))
    )


# the fixed path first: `/ticket-templates/starters` is not the template named `starters`
@router.post("/ticket-templates/starters")
def post_starters(principal: AdminDep, state: StateDep) -> StartersResponse:
    added, kept = store.add_starters(
        state.db, state.bus, actor_id=principal.id, config_dir=state.settings.config_dir
    )
    return StartersResponse(added=added, kept=kept)


@router.get("/ticket-templates/export")
def export_ticket_templates(
    _: AdminDep, state: StateDep, names: Annotated[str, Query(max_length=2500)]
) -> JSONResponse:
    """CL-377 S3: chosen templates alone as a FILE (`?names=a,b`; admins)."""
    file = type_file.export_templates(state.db, [n for n in names.split(",") if n])
    return JSONResponse(
        file.model_dump(mode="json", by_alias=True),
        headers={"Content-Disposition": 'attachment; filename="crewhub-templates.json"'},
    )


@router.get("/ticket-templates/{name}")
def get_ticket_template(name: str, _: UserDep, state: StateDep) -> TicketTemplateResponse:
    return TicketTemplateResponse(template=store.get_template(state.db, name))


@router.post("/ticket-templates", status_code=201)
def post_ticket_template(
    body: CreateTemplateRequest, principal: AdminDep, state: StateDep
) -> TicketTemplateResponse:
    return TicketTemplateResponse(
        template=store.create_template(
            state.db,
            state.bus,
            actor_id=principal.id,
            name=body.name,
            label=body.label,
            kinds=list(body.kinds),
            body=body.body,
            hints=body.hints,
        )
    )


@router.put("/ticket-templates/{name}")
def put_ticket_template(
    name: str, body: UpdateTemplateRequest, principal: AdminDep, state: StateDep
) -> TicketTemplateResponse:
    return TicketTemplateResponse(
        template=store.update_template(
            state.db,
            state.bus,
            actor_id=principal.id,
            name=name,
            version=body.version,
            label=body.label,
            kinds=list(body.kinds),
            body=body.body,
            hints=body.hints,
        )
    )


@router.delete("/ticket-templates/{name}")
def delete_ticket_template(
    name: str, principal: AdminDep, state: StateDep
) -> TicketTemplateResponse:
    return TicketTemplateResponse(
        template=store.archive_template(state.db, state.bus, actor_id=principal.id, name=name)
    )


@router.post("/ticket-templates/{name}/restore")
def restore_ticket_template(
    name: str, principal: AdminDep, state: StateDep
) -> TicketTemplateResponse:
    return TicketTemplateResponse(
        template=store.restore_template(state.db, state.bus, actor_id=principal.id, name=name)
    )
