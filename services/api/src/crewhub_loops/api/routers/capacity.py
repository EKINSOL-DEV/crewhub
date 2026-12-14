"""`GET /api/capacity`: what the settings screen shows of the agent limits (CL-88).

Admins and the operator agents only: it lists every project's live count and the machine's size.
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from starlette.concurrency import run_in_threadpool

from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_operator, require_user
from crewhub_loops.contracts.capacity import CapacityResponse, LimitsResponse
from crewhub_loops.domain import capacity

MOUNT_ORDER = 560  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    # CL-88: a start refused by the agent limit, with the numbers that decided it
    "action.refused": {"kind", "limit", "live", "projectSlug", "scope", "unobserved"},
}
router = APIRouter(prefix="/api")


@router.get("/capacity")
async def get_capacity(
    state: StateDep, _: Annotated[Principal, Depends(require_operator)]
) -> CapacityResponse:
    data = await run_in_threadpool(capacity.overview, state.db)
    return CapacityResponse.model_validate(data)


@router.get("/limits")
async def get_limits(
    state: StateDep, principal: Annotated[Principal, Depends(require_user)]
) -> LimitsResponse:
    """The agent limits a lead reads before it starts a builder (CL-118); any signed-in caller."""
    data = await run_in_threadpool(capacity.limits, state.db, principal.id)
    return LimitsResponse.model_validate(data)
