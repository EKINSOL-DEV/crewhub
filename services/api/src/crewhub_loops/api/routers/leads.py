"""CL-530 part 2 (contracts/leads.py): a NEW lead and its project made from the web on a server
install.

The desktop's plan card and one-transaction click (`domain/desktop_lead.py`) for the OWNER's
signed-in session with an Origin: the click is the confirmation. A server that is not on `db`
lanes authority is refused BEFORE anything is made (the plan's `files_authority` problem).
Nothing here holds a key or starts anything: the chosen computer's host watch claims the
lead-start request (not before a repo is cloned) and starts the lead.
"""

from typing import Annotated

import anyio
from fastapi import APIRouter, Depends

from crewhub_loops.api.routers.desktop_lead import _fields_of, _lists
from crewhub_loops.api.routers.skills import skills_dir
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_owner_session
from crewhub_loops.contracts.desktop import LeadCreateOut, LeadStartView
from crewhub_loops.contracts.leads import ServerLeadCreateIn, ServerLeadFields, ServerLeadPlanOut
from crewhub_loops.contracts.projects import ProjectDraftsOut
from crewhub_loops.domain import desktop_lead
from crewhub_loops.domain.agent_access import require_owner

MOUNT_ORDER = 90  # CL-592.1: where create_app mounts this router (today's order)
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "agent_administration": [
        # CL-530 part 2: the owner's signed-in click only (a new lead and its project)
        ("POST", "/api/leads"),
    ],
    "read_only_validate": [
        # CL-530 part 2: the card of the above: nothing is written
        ("POST", "/api/leads/plan"),
    ],
}
router = APIRouter(prefix="/api")
OwnerDep = Annotated[Principal, Depends(require_owner_session)]


def _server_fields(body: ServerLeadFields) -> dict[str, object]:
    fields = _fields_of(body, ServerLeadFields)
    fields["start_from"] = (
        None
        if body.start_from is None
        else {"repo": body.start_from.repo, "branch": body.start_from.branch}
    )
    return fields


@router.post("/leads/plan")
async def post_server_lead_plan(
    body: ServerLeadFields, principal: OwnerDep, state: StateDep
) -> ServerLeadPlanOut:
    await anyio.to_thread.run_sync(
        require_owner, state.db, principal.id, state.settings.owner_user_id
    )
    known_types, reserved = await anyio.to_thread.run_sync(_lists, state)
    card = await anyio.to_thread.run_sync(
        lambda: desktop_lead.plan(
            state.db, _server_fields(body), reserved, known_types, state.settings.config_dir
        )
    )
    return ServerLeadPlanOut.model_validate(card)


@router.post("/leads", status_code=201)
async def post_server_lead(
    body: ServerLeadCreateIn, principal: OwnerDep, state: StateDep
) -> LeadCreateOut:
    await anyio.to_thread.run_sync(
        require_owner, state.db, principal.id, state.settings.owner_user_id
    )
    known_types, reserved = await anyio.to_thread.run_sync(_lists, state)
    made = await state.db.workers.run_sync(
        lambda: desktop_lead.create(
            state.db,
            state.bus,
            principal,
            _server_fields(body),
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
