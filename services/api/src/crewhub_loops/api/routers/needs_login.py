"""CL-329: the one notice for the owner: who needs a login (since when), who came back.

Operators only (a human admin or an agent with the operator flag: the dependency of
`GET /api/write-boundary/record`): /login is the owner's account, and an operator's own key can
smoke-test the route."""

from typing import Annotated

from fastapi import APIRouter, Depends

from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_operator
from crewhub_loops.domain import needs_login

MOUNT_ORDER = 580  # CL-592.1: where create_app mounts this router (today's order)
router = APIRouter(prefix="/api")


@router.get("/needs-login")
def get_needs_login(
    _: Annotated[Principal, Depends(require_operator)], state: StateDep
) -> dict[str, object]:
    return needs_login.notice(state.db)
