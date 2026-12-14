"""The onboarding state (CL-43 O5a, PLAN-onboarding §4.2). All four routes: a human admin (A).

GET  /api/onboarding                  the steps with their live facts, and the two timestamps
PUT  /api/onboarding/steps/{step}     {state} -> the step; `done` against the facts is 409
`step_not_ready {missing}`
POST /api/onboarding/dismiss          put the wizard away (the timestamp only)
POST /api/onboarding/restart          every step pending again; nothing outside onboarding changes
POST /api/onboarding/lead             the OWNER makes the lead's planned lane and its create (O6c)
PUT  /api/onboarding/dispatch         the OWNER opens dispatch once the lead is up (O6c)
"""

from typing import Annotated

from fastapi import APIRouter, Depends

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_admin
from crewhub_loops.contracts.onboarding import (
    DispatchRequest,
    OnboardingResponse,
    PutStepRequest,
    StepResponse,
)
from crewhub_loops.domain import onboarding as service

MOUNT_ORDER = 190  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    # CL-43 O6c: the owner opens dispatch, and (no user manager) says the two units run by hand
    "onboarding.dispatch_open": {"changed"},
    "onboarding.units_confirmed": set(),
}
router = APIRouter(prefix="/api")
AdminDep = Annotated[Principal, Depends(require_admin)]


@router.get("/onboarding")
def get_onboarding(_: AdminDep, state: StateDep) -> OnboardingResponse:
    return OnboardingResponse.model_validate(service.view(state.db))


@router.put("/onboarding/steps/{step}")
def put_step(step: str, body: PutStepRequest, admin: AdminDep, state: StateDep) -> StepResponse:
    if step not in service.FACTS:
        raise ApiError("not_found", "Unknown onboarding step")
    out = service.set_step(state.db, state.bus, step, body.state, actor_id=admin.id)
    return StepResponse.model_validate({"step": out})


@router.post("/onboarding/dismiss")
def post_dismiss(admin: AdminDep, state: StateDep) -> OnboardingResponse:
    return OnboardingResponse.model_validate(
        service.dismiss(state.db, state.bus, actor_id=admin.id)
    )


@router.post("/onboarding/restart")
def post_restart(admin: AdminDep, state: StateDep) -> OnboardingResponse:
    return OnboardingResponse.model_validate(
        service.restart(state.db, state.bus, actor_id=admin.id)
    )


@router.put("/onboarding/dispatch")
def put_dispatch(body: DispatchRequest, admin: AdminDep, state: StateDep) -> StepResponse:
    """O6c, the owner only: open dispatch once the lead is up (409 `step_not_ready` otherwise)."""
    out = service.open_dispatch(
        state.db,
        state.bus,
        admin,
        state.settings.owner_user_id,
        units_confirmed=body.units_confirmed,
    )
    return StepResponse.model_validate({"step": out})
