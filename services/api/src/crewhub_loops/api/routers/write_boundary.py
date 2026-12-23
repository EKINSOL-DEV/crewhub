"""CL-315: the list of what the membership rule judged as outside (recorded in `log` and `on`).

One read for an operator (a human admin or an agent with the operator flag): who wrote where
outside both legs of the rule, per road and leg, with counts. And one for the owner alone, before
the boundary goes to `on`: the agents that wrote in 60 days where they are no member
(`domain/boundary_list.py`). Nothing here writes."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import (
    Principal,
    require_admin,
    require_operator,
    require_owner_session,
)
from crewhub_loops.auth.write_boundary import recorder_of, report
from crewhub_loops.auth.write_boundary_record import FILE_NAME, RETENTION_DAYS
from crewhub_loops.contracts.agents import BoundaryListResponse
from crewhub_loops.domain import boundary_list
from crewhub_loops.domain.features import write_boundary_held, write_boundary_mode
from crewhub_loops.domain.project_access import SwitchUnreadableError
from crewhub_loops.timeutil import iso_after

MOUNT_ORDER = 610  # CL-592.1: where create_app mounts this router (today's order)
router = APIRouter(prefix="/api")


@router.get("/write-boundary/record")
def write_boundary_record(
    _: Annotated[Principal, Depends(require_operator)],
    state: StateDep,
    days: Annotated[int, Query(ge=1, le=90)] = 7,
) -> dict[str, object]:
    try:
        mode = write_boundary_mode(state.db, owner_user_id=state.settings.owner_user_id)
    except SwitchUnreadableError:
        mode = "unreadable"  # every judged write is refused then; the list itself stays readable
    back = min(days, RETENTION_DAYS)  # older lines are removed: the answer says how far it looks
    found = report(
        state.settings.state_dir / FILE_NAME, iso_after(-back * 86400), mode, recorder_of(state)
    )
    # `held`: why, when it is not the setting
    return {**found, "days": back, "held": write_boundary_held(state.db)}


@router.post("/write-boundary/before-on", dependencies=[Depends(require_admin)])
def write_boundary_before_on(
    _: Annotated[Principal, Depends(require_owner_session)],
    state: StateDep,
) -> BoundaryListResponse:
    """The list that the owner sees before the boundary goes to `on`, with the mark that `PUT
    /features/global/agent_write_boundary` wants; while it is on also what it refused. A POST: only
    that carries the Origin. It writes nothing."""
    counted = boundary_list.read(state.db)
    recorder = recorder_of(state)
    refused = boundary_list.refused(
        state.db,
        counted.now,
        owner_user_id=state.settings.owner_user_id,
        path=state.settings.state_dir / FILE_NAME,
        recording=recorder is not None and recorder.health()["state"] == "ok",
    )
    return BoundaryListResponse.model_validate({**counted.body(), "refused": refused})
