"""Owner requests (CL-246 + CL-269; design: the CL-246 + CL-269 design note, v3).

    POST /api/owner-requests                       L  a login asks for a change (a closed operation)
    GET  /api/owner-requests/{id}                  L  its OWN request and its state
    POST /api/owner-requests/{id}/execute          L  do the approved change, once (no body)
    GET  /api/owner-requests/context/project       L  the one read `project.lead` needs
    GET  /api/owner-requests/context/crewhub-lead  L  the flagged lead's name (setup)
    GET  /api/owner-requests/context/agent         L  the read an agent request needs (by name)
    GET  /api/owner-requests/context/key-use       L  the read a key-use request needs (by name)
    GET  /api/owner-requests/context/lane-program-dir  L  one lane's program folder (CL-744)
    POST /api/owner-requests/{id}/pane             L  record the pane of the lead a request created
    GET  /api/owner-requests/pending               O  the cards that wait for the owner
    POST /api/owner-requests/{id}/approve          O  the click
    POST /api/owner-requests/{id}/decline          O  the other click

`L` = a terminal login (`PAIRING_ROUTES`); `O` = the owner's own browser session with a present
trusted Origin (see `routers/cli_logins.py`). Nothing else reaches these routes.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from crewhub_loops.api.routers.cli_logins import OwnerRead, OwnerWrite
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_pairing
from crewhub_loops.contracts.agents import LaneProgramDirOut
from crewhub_loops.contracts.owner_requests import (
    AgentContext,
    CrewhubLeadContext,
    ExecuteResponse,
    KeyUseContext,
    OwnerRequestOut,
    OwnerRequestResponse,
    PaneRequest,
    PendingOwnerRequestsResponse,
    ProjectContext,
    SubmitRequest,
)
from crewhub_loops.domain import agents as agent_service
from crewhub_loops.domain import owner_requests as service
from crewhub_loops.ids import PRINCIPAL_ID_RE, PROJECT_SLUG_RE

MOUNT_ORDER = 130  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    "owner_request.approved": {"loginId", "operation", "requestId", "word"},
    "owner_request.declined": {"loginId", "operation", "requestId", "word"},
    "owner_request.executed": {"loginId", "operation", "requestId", "word"},
    "owner_request.expired": {"loginId", "operation", "requestId", "word"},
    "owner_request.pane": {"loginId", "operation", "requestId", "word"},
    "owner_request.refused": {"loginId", "operation", "requestId", "word"},
    # CL-246 + CL-269: an owner's request from a terminal login, step by step. Ids and one word.
    "owner_request.submitted": {"loginId", "operation", "requestId", "word"},
    # CL-550: the owner's confirmed agent.remove archived a project its lead led (slug, revision)
    "projects.archive_with_remove": {"projectSlug", "revision"},
}
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "agent_administration": [
        ("POST", "/api/owner-requests/{request_id}/approve"),
        ("POST", "/api/owner-requests/{request_id}/decline"),
    ],
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "pairing": [
        ("POST", "/api/owner-requests"),
        ("GET", "/api/owner-requests/context/project"),
        ("GET", "/api/owner-requests/context/crewhub-lead"),
        ("GET", "/api/owner-requests/context/agent"),
        ("GET", "/api/owner-requests/context/key-use"),
        ("GET", "/api/owner-requests/context/lane-program-dir"),
        ("POST", "/api/owner-requests/{request_id}/pane"),
        ("GET", "/api/owner-requests/{request_id}"),
        ("POST", "/api/owner-requests/{request_id}/execute"),
    ],
}
router = APIRouter(prefix="/api")

Login = Annotated[Principal, Depends(require_pairing)]


@router.post("/owner-requests", status_code=201)
def submit(body: SubmitRequest, login: Login, state: StateDep) -> OwnerRequestResponse:
    row = service.submit(
        state.db, state.bus, login, body.operation, body.payload, state.settings.owner_user_id
    )
    return OwnerRequestResponse(request=OwnerRequestOut.model_validate(row))


@router.get("/owner-requests/pending")
def pending(owner: OwnerRead, state: StateDep) -> PendingOwnerRequestsResponse:
    rows = service.pending_for_owner(state.db, owner.id)
    return PendingOwnerRequestsResponse(requests=[OwnerRequestOut.model_validate(r) for r in rows])


@router.get("/owner-requests/context/project")
def project_context(
    login: Login,
    state: StateDep,
    slug: Annotated[str, Query(pattern=PROJECT_SLUG_RE.pattern)],
) -> ProjectContext:
    return ProjectContext.model_validate(service.project_context(state.db, slug))


@router.get("/owner-requests/context/crewhub-lead")
def crewhub_lead_context(login: Login, state: StateDep) -> CrewhubLeadContext:
    return CrewhubLeadContext.model_validate(service.crewhub_lead_context(state.db))


_NAME = PRINCIPAL_ID_RE.pattern


@router.get("/owner-requests/context/agent")
def agent_context(
    login: Login, state: StateDep, name: Annotated[str, Query(pattern=_NAME)]
) -> AgentContext:
    return AgentContext.model_validate(service.agent_context(state.db, name))


@router.get("/owner-requests/context/key-use")
def key_use_context(
    login: Login, state: StateDep, name: Annotated[str, Query(pattern=_NAME)]
) -> KeyUseContext:
    return KeyUseContext.model_validate(service.key_use_context(state.db, name))


@router.get("/owner-requests/context/lane-program-dir")
def lane_program_dir_context(
    login: Login, state: StateDep, name: Annotated[str, Query(pattern=_NAME)]
) -> LaneProgramDirOut:
    """CL-744 (Sol r2 on #1721): one lane's program folder for the owner's start of it (see
    `agents.lane_program_dir_for_login`)."""
    return LaneProgramDirOut.model_validate(
        agent_service.lane_program_dir_for_login(state.db, name)
    )


@router.get("/owner-requests/{request_id}")
def read(request_id: str, login: Login, state: StateDep) -> OwnerRequestResponse:
    service.poll_gate(login.id)
    row = service.read_for_login(state.db, login, request_id)
    return OwnerRequestResponse(request=OwnerRequestOut.model_validate(row))


@router.post("/owner-requests/{request_id}/execute")
def execute(request_id: str, login: Login, state: StateDep) -> ExecuteResponse:
    result = service.execute(state.db, state.bus, login, request_id, state.settings.owner_user_id)
    return ExecuteResponse(request_id=request_id, result=result)


@router.post("/owner-requests/{request_id}/pane")
def pane(request_id: str, body: PaneRequest, login: Login, state: StateDep) -> dict[str, object]:
    return service.record_pane(
        state.db, state.bus, login, request_id, body.pane, state.settings.owner_user_id
    )


@router.post("/owner-requests/{request_id}/approve")
def approve(request_id: str, owner: OwnerWrite, state: StateDep) -> OwnerRequestResponse:
    row = service.decide(
        state.db, state.bus, owner, request_id, approve=True,
        owner_user_id=state.settings.owner_user_id,
    )  # fmt: skip
    return OwnerRequestResponse(request=OwnerRequestOut.model_validate(row))


@router.post("/owner-requests/{request_id}/decline")
def decline(request_id: str, owner: OwnerWrite, state: StateDep) -> OwnerRequestResponse:
    row = service.decide(
        state.db, state.bus, owner, request_id, approve=False,
        owner_user_id=state.settings.owner_user_id,
    )  # fmt: skip
    return OwnerRequestResponse(request=OwnerRequestOut.model_validate(row))
