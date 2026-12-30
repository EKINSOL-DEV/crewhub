"""Private publication notices on the Intake router."""

from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState, StateDep
from crewhub_loops.auth.deps import Principal, require_human
from crewhub_loops.contracts.intake_api import IntakeOwnerNoticesOut
from crewhub_loops.domain.intake_access import Host
from crewhub_loops.domain.intake_store import UnavailableError
from crewhub_loops.domain.plugin_intake_host import NOTICE_PAGE_SIZE, IntakeHost, Setting


def add_owner_notices(router: APIRouter, find: Callable[[AppState], Host | None]) -> None:
    @router.get("/owner-notices")
    def owner_notices(
        state: StateDep,
        actor: Annotated[Principal, Depends(require_human)],
        project_id: str,
        response: Response,
        setting: Setting,
        before: Annotated[int, Query(ge=0, le=9_007_199_254_740_991)] = 0,
    ) -> IntakeOwnerNoticesOut:
        response.headers["Cache-Control"] = "private, no-store"
        if not actor.is_admin or actor.via != "session" or actor.bound_user is not None:
            raise ApiError("owner_only", "Only the owner may read Intake publications")
        host = find(state)
        if not isinstance(host, IntakeHost) or host.app is not state:
            raise ApiError("unavailable", "Intake is unavailable")
        try:
            rows = host.notices(actor, project_id, setting, before=before)
        except UnavailableError:
            raise ApiError("unavailable", "Intake is unavailable") from None
        revisions = [n.revision for n in rows[:NOTICE_PAGE_SIZE]]
        return IntakeOwnerNoticesOut(
            setting=setting,
            revisions=revisions,
            before=revisions[-1] if len(rows) > NOTICE_PAGE_SIZE else None,
        )
