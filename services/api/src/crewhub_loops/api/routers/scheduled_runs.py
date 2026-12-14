"""CL-497 S5: the agent's side of a scheduled run. A run gives an agent NO extra right: these two
routes only move the run the agent was sent, and the agent's own key is the only authority.

    POST /api/scheduled-runs/{id}/start    the agent reads its run: pending -> running; the brief
    POST /api/scheduled-runs/{id}/finish   {result: done|nothing|failed, summary}: one plain line

Both are the caller's OWN object (404 for another agent's run), listed as such in the write
boundary. `--run` on a ticket or a report is accounting on the ordinary create routes.
"""

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool

from crewhub_loops.api.body_cap import read_capped_body
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.builder import LABEL_HEADER, LABEL_RE
from crewhub_loops.auth.deps import Principal, PrincipalDep, require_agent
from crewhub_loops.contracts.scheduled_tasks import (
    ScheduledRunBriefResponse,
    ScheduledRunEndResponse,
)
from crewhub_loops.domain import scheduled_tasks as service

AgentDep = Annotated[Principal, Depends(require_agent)]
MOUNT_ORDER = 690  # CL-592.1: where create_app mounts this router (today's order)
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "own_object": [
        # CL-497 S5: the run's own agent only
        ("POST", "/api/scheduled-runs/{run_id}/start"),
        ("POST", "/api/scheduled-runs/{run_id}/finish"),
    ],
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "builder_run": [
        ("POST", "/api/scheduled-runs/{run_id}/start", "run"),
        ("POST", "/api/scheduled-runs/{run_id}/finish", "run"),
    ],
}
router = APIRouter(prefix="/api")
MAX_BODY_BYTES = 4 * 1024


def refuse_admin_key(principal: PrincipalDep) -> None:
    """An admin-scope key keeps its narrow allowlist: refused explicitly."""
    if principal.kind == "agent" and principal.key_scope == "admin":
        raise ApiError("forbidden", "An admin-scope key does not reach scheduled runs")


def _label(request: Request) -> str | None:
    """The `Crewhub-Builder` label (self-declared): what a builder run is matched against. A
    lead's key sends none; a label that is not a plain name counts as none."""
    value = request.headers.get(LABEL_HEADER, "")
    return value if LABEL_RE.fullmatch(value) else None


@router.post("/scheduled-runs/{run_id}/start", dependencies=[Depends(refuse_admin_key)])
async def start_run(
    run_id: str, request: Request, principal: AgentDep, state: StateDep
) -> ScheduledRunBriefResponse:
    brief = await run_in_threadpool(
        service.start_run,
        state.db,
        state.bus,
        principal=principal,
        run_id=run_id,
        builder_label=_label(request),
    )
    return ScheduledRunBriefResponse(brief=brief)


@router.post("/scheduled-runs/{run_id}/finish", dependencies=[Depends(refuse_admin_key)])
async def finish_run(
    run_id: str, request: Request, principal: AgentDep, state: StateDep
) -> ScheduledRunEndResponse:
    raw = await read_capped_body(request, MAX_BODY_BYTES)
    try:
        body: Any = json.loads(raw)
    except (ValueError, RecursionError):
        raise ApiError("validation_error", "The body is not JSON") from None
    if not isinstance(body, dict) or set(body) - {"result", "summary"}:
        raise ApiError("validation_error", "Send {result, summary?}")
    done = await run_in_threadpool(
        service.finish_run,
        state.db,
        state.bus,
        principal=principal,
        run_id=run_id,
        result=body.get("result"),
        summary=body.get("summary"),
        builder_label=_label(request),
    )
    return ScheduledRunEndResponse(run=done)
