"""`GET /api/watchdog` (PLAN-crewhub-loops-watchdog §2.6): the watchdog's health and the open
states, for admins and agents (the coordinator reads it too); members get 403."""

from fastapi import APIRouter, Depends

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.serializers import TicketBatch
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, PrincipalDep
from crewhub_loops.contracts.auth import WatchdogHealth
from crewhub_loops.contracts.watchdog import WatchdogItem, WatchdogResponse
from crewhub_loops.domain import watchdog as watchdog_domain
from crewhub_loops.domain.watchdog_read import open_tickets
from crewhub_loops.timeutil import utcnow

MOUNT_ORDER = 570  # CL-592.1: where create_app mounts this router (today's order)
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "viewer_read": [
        ("GET", "/api/watchdog"),
    ],
}
router = APIRouter(prefix="/api")


def require_admin_or_agent(principal: PrincipalDep) -> Principal:
    """Admins (A) and every agent (K); a member is refused."""
    if principal.kind != "agent" and not principal.is_admin:
        raise ApiError("forbidden", "Admins and agents only")
    return principal


@router.get("/watchdog", dependencies=[Depends(require_admin_or_agent)])
def get_watchdog(state: StateDep) -> WatchdogResponse:
    rows = open_tickets(state.db)
    batch = TicketBatch(state.db, rows)
    items = []
    for row in rows:
        detail = batch.stall_detail(row)
        if detail is not None:
            items.append(WatchdogItem(ticket=batch.summary(row), stall=detail))
    cfg = watchdog_domain.WatchdogConfig.from_settings(state.settings)
    runner = state.services.get("watchdog")
    block = WatchdogHealth.model_validate(
        watchdog_domain.health(
            state.db,
            mode=cfg.mode,
            cfg=cfg,
            now=utcnow(),
            started_at=getattr(runner, "started_at", utcnow()),
        )
    )  # the one implementation, the same block /api/health carries
    return WatchdogResponse(**block.model_dump(), open=items)
