"""CL-865: the roles shadow's counts, for human admins only.

Per project, per principal and per action: what today's guard did, what the catalogue says and what
the PROPOSED roles would say. Not verified, and says so. Nothing here writes."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_admin
from crewhub_loops.auth.permission_observer import FILE_NAME, Observer, read_observed
from crewhub_loops.auth.write_boundary_record import FILE_NAME as BOUNDARY_FILE
from crewhub_loops.timeutil import iso_after

MOUNT_ORDER = 625  # CL-865: after the write-boundary record (610)
router = APIRouter(prefix="/api")


@router.get("/permissions/observed")
def permissions_observed(
    _: Annotated[Principal, Depends(require_admin)],
    state: StateDep,
    days: Annotated[int, Query(ge=1, le=90)] = 7,
) -> dict[str, object]:
    found = state.services.get("permission_observer")
    live = found if isinstance(found, Observer) else None
    since = iso_after(-(days - 1) * 86400)[:10]  # `days` UTC dates, today included
    state_dir = state.settings.state_dir
    return read_observed(
        state_dir / FILE_NAME, since, live, state.settings.db_path, state_dir / BOUNDARY_FILE
    )
