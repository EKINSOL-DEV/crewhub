"""CL-847: the permission action catalogue, one read for a human admin.

Nothing writes and nothing here decides anything: today's checks alone decide (see
`auth/permission_catalogue.py`). The standard roles are PROPOSED (`auth/permission_roles.py`). The
report of what each person and agent would gain or lose comes with step 5 (CL-850), on the central
write check, and the owner sees it at step 8 (CL-853)."""

from typing import Annotated

from fastapi import APIRouter, Depends

from crewhub_loops.auth import permission_catalogue, permission_roles
from crewhub_loops.auth.deps import Principal, require_admin

MOUNT_ORDER = 615  # CL-592.1: where create_app mounts this router
router = APIRouter(prefix="/api")

_Admin = Annotated[Principal, Depends(require_admin)]


@router.get("/permissions/catalogue")
def permissions_catalogue(_: _Admin) -> dict[str, object]:
    """Every write action with each caller kind's ceiling, which route performs it, and the
    PROPOSED standard roles."""
    return {**permission_catalogue.as_json(), "standardRoles": permission_roles.as_json()}
