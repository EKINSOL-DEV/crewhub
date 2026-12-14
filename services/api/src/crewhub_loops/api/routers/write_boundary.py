"""CL-315: the list of what the membership rule judged as outside (recorded in `log` and `on`).

One read for an operator (a human admin or an agent with the operator flag): who wrote where
outside both legs of the rule, per road and leg, with counts. Nothing here writes."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_operator
from crewhub_loops.auth.write_boundary import recorder_of, report
from crewhub_loops.auth.write_boundary_record import FILE_NAME
from crewhub_loops.domain.features import AGENT_WRITE_BOUNDARY, global_feature_mode
from crewhub_loops.timeutil import iso_after

MOUNT_ORDER = 610  # CL-592.1: where create_app mounts this router (today's order)
router = APIRouter(prefix="/api")


@router.get("/write-boundary/record")
def write_boundary_record(
    _: Annotated[Principal, Depends(require_operator)],
    state: StateDep,
    days: Annotated[int, Query(ge=1, le=90)] = 7,
) -> dict[str, object]:
    mode = global_feature_mode(
        state.db, AGENT_WRITE_BOUNDARY, owner_user_id=state.settings.owner_user_id
    )
    return report(
        state.settings.state_dir / FILE_NAME, iso_after(-days * 86400), mode, recorder_of(state)
    )
