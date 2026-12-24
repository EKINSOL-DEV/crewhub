"""CL-853: what the project roles answered per day, for human admins only: it holds names of
accounts. Nothing here writes. `docs/permissions-observer.md` says how long the names stay."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends

from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_admin
from crewhub_loops.auth.role_counts import FILE_NAME, RoleCounts
from crewhub_loops.contracts.auth import RoleCountsResponse
from crewhub_loops.domain import role_count_days

MOUNT_ORDER = 626  # after the counts of the shadow (625)
router = APIRouter(prefix="/api")


@router.get("/permissions/role-counts")
def role_counts(
    _: Annotated[Principal, Depends(require_admin)], state: StateDep
) -> RoleCountsResponse:
    counts = state.services.get("role_counts")
    live = counts.state() if isinstance(counts, RoleCounts) else None
    path = state.settings.state_dir / FILE_NAME
    with state.db.reading() as reader:
        found = role_count_days.shown(reader, path, datetime.now(UTC).date(), live)
    return RoleCountsResponse.model_validate(found)
