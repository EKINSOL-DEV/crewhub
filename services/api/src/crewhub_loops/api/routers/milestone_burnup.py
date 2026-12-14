"""Milestone burn-up (CL-37 M3): scope, started and completed per Brussels day, replayed from the
ticket history. A read for every principal; the project's `milestones` feature must be on (409
`feature_off`). The hand-off routes are M5's."""

from typing import Annotated

from fastapi import APIRouter, Query

from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import PrincipalDep
from crewhub_loops.contracts.milestones import BurnupResponse
from crewhub_loops.domain import milestone_burnup as service

MOUNT_ORDER = 390  # CL-592.1: where create_app mounts this router (today's order)
router = APIRouter(prefix="/api")


@router.get("/milestones/{ref}/burnup")
def milestone_burnup(
    ref: str,
    _: PrincipalDep,
    state: StateDep,
    from_: Annotated[str | None, Query(alias="from")] = None,
) -> BurnupResponse:
    """One point per Brussels day from `from` (`YYYY-MM-DD`; default 90 days back, or the first
    attach if later) through today, with the hand-off and target-date markers."""
    start = None if from_ is None else service.parse_day(from_)
    return service.burnup(state.db, ref, start=start)
