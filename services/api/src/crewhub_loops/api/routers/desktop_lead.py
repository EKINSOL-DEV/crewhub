"""CL-421 (CL-413 B1): the first project lead made straight from the desktop wizard's click
(domain/desktop_lead.py).

    POST /api/desktop/lead/plan   O  the card: the fields as they will be written, the server's
                                     problems (fixed words), the digest the click carries
    POST /api/desktop/lead        O  the owner's click: ONE transaction makes the project, the
                                     lead's agent row, its lane and one lead-start request. 201.
                                     No key, no start.

O is the OWNER's signed-in session only: a person (not an agent, not a key, not a delegation),
`via == "session"`, the owner id, an Origin. A server has none of this: 404 `not_desktop` where
the sidecar gave no link to its program, and 404 on the sharing port too (the Host guard). The page
then reads `GET /api/agents/{lead}/start-request` for the start's fixed answer words.
"""

from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, Request

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.skills import skills_dir
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_human
from crewhub_loops.contracts.desktop import (
    LeadCreateIn,
    LeadCreateOut,
    LeadFields,
    LeadPlanOut,
    LeadStartView,
)
from crewhub_loops.contracts.projects import ProjectDraftsOut
from crewhub_loops.domain import desktop_assistant as assistant
from crewhub_loops.domain import desktop_lead
from crewhub_loops.domain import project_types as type_service
from crewhub_loops.domain.agent_access import require_owner
from crewhub_loops.seed.config_loader import linear_team_keys

MOUNT_ORDER = 80  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    "desktop.lead_create": {"program", "project"},
}
router = APIRouter(prefix="/api")
HumanDep = Annotated[Principal, Depends(require_human)]


async def _owner(request: Request, principal: Principal, state: StateDep) -> None:
    if not assistant.available(state.settings):
        raise ApiError("not_desktop", "This is not the desktop app", status=404)
    if principal.via != "session":
        raise ApiError("forbidden", "Only the owner's signed-in session may do this", status=403)
    if "origin" not in request.headers:
        raise ApiError("origin_forbidden", "An Origin is required", status=403)
    await anyio.to_thread.run_sync(
        require_owner, state.db, principal.id, state.settings.owner_user_id
    )


def _lists(state: StateDep) -> tuple[frozenset[str], frozenset[str]]:
    from crewhub_loops.api.routers.skills import skills_dir

    types = type_service.read_project_types(state.settings.config_dir, skills_dir())
    return frozenset(t.id for t in types), linear_team_keys(state.settings.config_dir)


def _fields_of(body: LeadFields, model: type[LeadFields]) -> dict[str, object]:
    return {name: getattr(body, name) for name in model.model_fields}


def _fields(body: LeadFields) -> dict[str, object]:
    return _fields_of(body, LeadFields)


@router.post("/desktop/lead/plan")
async def post_lead_plan(
    request: Request, body: LeadFields, principal: HumanDep, state: StateDep
) -> LeadPlanOut:
    await _owner(request, principal, state)
    known_types, reserved = await anyio.to_thread.run_sync(_lists, state)
    card = await anyio.to_thread.run_sync(
        lambda: desktop_lead.plan(
            state.db, _fields(body), reserved, known_types, state.settings.config_dir
        )
    )
    return LeadPlanOut.model_validate(card)


@router.post("/desktop/lead", status_code=201)
async def post_lead(
    request: Request, body: LeadCreateIn, principal: HumanDep, state: StateDep
) -> LeadCreateOut:
    await _owner(request, principal, state)
    known_types, reserved = await anyio.to_thread.run_sync(_lists, state)
    made = await state.db.workers.run_sync(
        lambda: desktop_lead.create(
            state.db,
            state.bus,
            principal,
            _fields(body),
            body.plan_digest,
            reserved=reserved,
            known_types=known_types,
            config_dir=state.settings.config_dir,
            skills_dir=skills_dir(),
        )
    )
    return LeadCreateOut(
        project_slug=made["project_slug"],
        project_key=made["project_key"],
        lead=made["lead"],
        request=LeadStartView.model_validate(
            {
                "id": made["request"]["id"],
                "state": made["request"]["state"],
                "answer": made["request"]["answer"],
            }
        ),
        drafts=None if made["drafts"] is None else ProjectDraftsOut.model_validate(made["drafts"]),
    )
