"""CL-344: the last ticket-consistency report (`domain/consistency.py`): one line for the board and
the findings.

Read only, for admins and agents like `GET /api/watchdog` (the findings name ticket keys and
agent names, nothing else); a member is refused."""

from fastapi import APIRouter, Depends

from crewhub_loops.api.routers.watchdog import require_admin_or_agent
from crewhub_loops.api.state import StateDep
from crewhub_loops.domain import consistency

MOUNT_ORDER = 600  # CL-592.1: where create_app mounts this router (today's order)
router = APIRouter(prefix="/api")


@router.get("/consistency", dependencies=[Depends(require_admin_or_agent)])
def get_consistency(state: StateDep) -> dict[str, object]:
    return consistency.report(state.db)
