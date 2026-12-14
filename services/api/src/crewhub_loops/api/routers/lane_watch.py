"""`PUT /api/lane-watch/observations`: the lane-watch probe's batch (CL-82 K2a; PLAN-wake §4.2).

The key is an agent of role `probe` named `lane-watch` (the team probe has the same role and is
refused here), bound to one host; the only write the key has besides the team snapshot routes.
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request

from crewhub_loops.api.body_cap import parse_capped
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_agent_role
from crewhub_loops.contracts.lanes import (
    MAX_BODY_BYTES,
    LaneObservations,
    LaneObservationsResult,
)
from crewhub_loops.domain import lanes

MOUNT_ORDER = 540  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    # CL-580: the host's full listing no longer has a lane's pane: the lane row stops naming it
    "lanes.pane_gone": {"name", "pane", "session"},
}
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "system_role": [
        ("PUT", "/api/lane-watch/observations"),
    ],
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "probe_write": [
        ("PUT", "/api/lane-watch/observations"),
    ],
    "lane_watch_write": [
        ("PUT", "/api/lane-watch/observations", "lane-watch"),
    ],
}
router = APIRouter(prefix="/api")


@router.put("/lane-watch/observations")
async def put_lane_observations(
    request: Request,
    state: StateDep,
    principal: Annotated[Principal, Depends(require_agent_role("probe"))],
) -> LaneObservationsResult:
    if principal.id != lanes.LANE_WATCH_AGENT:
        raise ApiError("forbidden", "Only the lane-watch key may post lane observations")
    lanes.rate_limit(principal.id)
    batch = await parse_capped(request, LaneObservations, MAX_BODY_BYTES)
    return await run_in_threadpool(
        lanes.ingest,
        state.db,
        state.bus,
        principal.id,
        batch,
        owner_user_id=state.settings.owner_user_id,
    )
