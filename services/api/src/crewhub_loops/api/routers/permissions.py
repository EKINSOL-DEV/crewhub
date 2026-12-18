"""CL-847: the permission action catalogue and the roles preview.

Two reads for a HUMAN ADMIN (the report names people, their roles and agents' standing, which today
only a human admin sees). Nothing writes and nothing here decides anything: today's checks alone
decide (see `auth/permission_catalogue.py`). The standard roles are PROPOSED
(`auth/permission_roles.py`); the report is computed from the database, with nothing on any request
path."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends

from crewhub_loops.api.state import StateDep
from crewhub_loops.auth import permission_catalogue, permission_roles
from crewhub_loops.auth.deps import Principal, require_admin
from crewhub_loops.auth.permission_preview import build_preview
from crewhub_loops.domain.features import AGENT_WRITE_BOUNDARY, global_feature_mode

log = logging.getLogger(__name__)

MOUNT_ORDER = 615  # CL-592.1: where create_app mounts this router
router = APIRouter(prefix="/api")

_Admin = Annotated[Principal, Depends(require_admin)]


@router.get("/permissions/catalogue")
def permissions_catalogue(_: _Admin) -> dict[str, object]:
    """Every write action with each caller kind's ceiling, which route performs it, and the
    PROPOSED standard roles."""
    return {**permission_catalogue.as_json(), "standardRoles": permission_roles.as_json()}


@router.get("/permissions/preview")
def permissions_preview(_: _Admin, state: StateDep) -> dict[str, object]:
    """What each person and agent would gain or lose in each project under the PROPOSED standard
    roles, per project, per person and per agent, next to today's rights (which follow the live
    agent write boundary mode). A mode that cannot be read is reported as undetermined."""
    try:
        mode: str | None = str(
            global_feature_mode(
                state.db, AGENT_WRITE_BOUNDARY, owner_user_id=state.settings.owner_user_id
            )
        )
    except Exception:  # noqa: BLE001 - an unreadable mode is `unknown`, never a guess
        log.warning("permission preview: the write boundary mode could not be read")
        mode = None
    return build_preview(state.db, mode)
