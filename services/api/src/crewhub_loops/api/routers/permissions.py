"""The catalogue for human admins and a read-only role comparison for the owner."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response

from crewhub_loops.api.state import StateDep
from crewhub_loops.auth import permission_catalogue, permission_roles
from crewhub_loops.auth.deps import Principal, require_admin, require_owner_session
from crewhub_loops.contracts.permission_preview import (
    PermissionPreviewRequest,
    PermissionPreviewResponse,
)
from crewhub_loops.domain.permission_preview import preview_page

MOUNT_ORDER = 615  # CL-592.1: where create_app mounts this router
router = APIRouter(prefix="/api")

_Admin = Annotated[Principal, Depends(require_admin)]


@router.get("/permissions/catalogue")
def permissions_catalogue(_: _Admin) -> dict[str, object]:
    """Every write action with each caller kind's ceiling, which route performs it, and the
    PROPOSED standard roles."""
    return {**permission_catalogue.as_json(), "standardRoles": permission_roles.as_json()}


@router.post("/permissions/preview", dependencies=[Depends(require_admin)])
def permissions_preview(
    body: PermissionPreviewRequest,
    caller: Annotated[Principal, Depends(require_owner_session)],
    state: StateDep,
    response: Response,
) -> PermissionPreviewResponse:
    """Read one page of potential role changes from the owner's own browser session."""
    response.headers["Cache-Control"] = "no-store"
    return preview_page(state, caller, body)
