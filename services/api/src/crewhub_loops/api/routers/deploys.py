"""Deploy requests (CL-128). The OWNER presses; the OPERATOR AGENT claims and reports; all read.

GET  /api/projects/{slug}/deploys/next   the owner: what a press would put live now
POST /api/projects/{slug}/deploys   the owner's press: pins the sha now, if it is the one they saw
GET  /api/deploys                   the requests, newest first
GET  /api/deploys/{ident}           one request
POST /api/deploys/{ident}/cancel    the owner cancels (a running one: cancelling, the slot stays)
POST /api/deploys/{ident}/force-release   the owner frees a silent operator's slot (typed)
POST /api/deploys/{ident}/claim     the operator agent takes a requested deploy
POST /api/deploys/{ident}/report    the operator agent's progress or end
The last two depend on `require_deploy_operator` (the operator flag, never a person)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_deploy_operator, require_human, require_user
from crewhub_loops.contracts.deploys import (
    CancelRequest,
    ClaimRequest,
    DeployList,
    DeployNext,
    DeployResponse,
    ForceReleaseRequest,
    PressRequest,
    ReportRequest,
)
from crewhub_loops.domain import deploys as service

MOUNT_ORDER = 350  # CL-592.1: where create_app mounts this router (today's order)
AUDIT_DELEGATED = (  # CL-592.1: audit actions with the shared delegated-write evidence
    "deploy.cancel",
    "deploy.claim",
    "deploy.force_release",
    "deploy.report",
    "deploy.request",
)
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "system_role": [
        ("POST", "/api/deploys/{ident}/claim"),
        ("POST", "/api/deploys/{ident}/report"),
    ],
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "deploy_operator": [
        ("POST", "/api/deploys/{ident}/claim"),
        ("POST", "/api/deploys/{ident}/report"),
    ],
}
router = APIRouter(prefix="/api", dependencies=[Depends(require_user)])
OperatorDep = Annotated[Principal, Depends(require_deploy_operator)]
UserDep = Annotated[
    Principal, Depends(require_human)
]  # a PERSON (the owner check is in the domain)


@router.get("/projects/{slug}/deploys/next")
def next_deploy(slug: str, principal: UserDep, state: StateDep) -> DeployNext:
    return service.next_deploy(
        state, slug, actor_id=principal.id, owner_user_id=state.settings.owner_user_id
    )


@router.post("/projects/{slug}/deploys", status_code=201)
def press_deploy(
    slug: str, principal: UserDep, state: StateDep, body: PressRequest | None = None
) -> DeployResponse:
    row = service.request_deploy(
        state,
        slug,
        body or PressRequest(),
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
    )
    return DeployResponse(deploy=service.deploy_out(state.db, row))


@router.get("/deploys")
def list_deploys(
    state: StateDep,
    project: Annotated[str | None, Query(max_length=64)] = None,
    open: bool = False,  # noqa: A002 - the query parameter's name
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> DeployList:
    rows = service.list_deploys(state.db, slug=project, open_only=open, limit=limit)
    return DeployList(deploys=[service.deploy_out(state.db, r) for r in rows])


@router.get("/deploys/{ident}")
def get_deploy(ident: str, state: StateDep) -> DeployResponse:
    return DeployResponse(deploy=service.deploy_out(state.db, service.get_deploy(state.db, ident)))


@router.post("/deploys/{ident}/cancel")
def cancel_deploy(
    ident: str, body: CancelRequest, principal: UserDep, state: StateDep
) -> DeployResponse:
    row = service.cancel_deploy(
        state.db,
        state.bus,
        ident,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        revision=body.revision,
    )
    return DeployResponse(deploy=service.deploy_out(state.db, row))


@router.post("/deploys/{ident}/force-release")
def force_release_deploy(
    ident: str, body: ForceReleaseRequest, principal: UserDep, state: StateDep
) -> DeployResponse:
    row = service.force_release_deploy(
        state.db,
        state.bus,
        ident,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        revision=body.revision,
        confirm=body.confirm,
    )
    return DeployResponse(deploy=service.deploy_out(state.db, row))


@router.post("/deploys/{ident}/claim")
def claim_deploy(
    ident: str, body: ClaimRequest, operator: OperatorDep, state: StateDep
) -> DeployResponse:
    row = service.claim_deploy(
        state.db, state.bus, ident, actor_id=operator.id, revision=body.revision
    )
    return DeployResponse(deploy=service.deploy_out(state.db, row))


@router.post("/deploys/{ident}/report")
def report_deploy(
    ident: str, body: ReportRequest, operator: OperatorDep, state: StateDep
) -> DeployResponse:
    row = service.report_deploy(
        state.db,
        state.bus,
        ident,
        actor_id=operator.id,
        revision=body.revision,
        state=body.state,
        outcome=body.outcome,
        report=body.report,
        failing=body.failing,
        deployed_sha=body.deployed_sha,
        passed=body.passed,
        failed=body.failed,
    )
    return DeployResponse(deploy=service.deploy_out(state.db, row))
