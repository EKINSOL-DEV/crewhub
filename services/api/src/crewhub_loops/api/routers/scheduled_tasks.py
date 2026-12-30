"""CL-497 S2: scheduled tasks (per project: "run this instruction on this schedule"). Stored and
shown; NOTHING RUNS (the sweep is slice S4).

    GET    /api/scheduled-tasks/limits                    S K  the closed vocabulary and the limits
    GET    /api/projects/{slug}/scheduled-tasks           S K  the list, switch, zone, brake
    POST   /api/projects/{slug}/scheduled-tasks           A    create
    POST   .../scheduled-tasks/proposals           L    S3: a lead proposes {task, reason}
    POST   .../scheduled-tasks/proposals/{id}/open    A    S3: a proposal becomes a DRAFT
    POST   .../scheduled-tasks/proposals/{id}/decline A    S3: kept as history, never listed
    PUT    /api/projects/{slug}/scheduled-tasks/{id}      A    full replace, `version` in the body
    DELETE /api/projects/{slug}/scheduled-tasks/{id}?version=N   A    soft delete
    GET    /api/projects/{slug}/scheduled-tasks/{id}/runs S K  the newest slots (empty until S4)
    GET    /api/projects/{slug}/scheduled-tasks-settings  S K  the per-project switch (default off)
    PUT    /api/projects/{slug}/scheduled-tasks-settings  A    {enabled, version}

A (a human admin, the owner included) is the only writer. A member and an agent read. The bodies are
read raw and judged by the ONE validator (`domain/scheduled_tasks.py`): its errors are
`{path, code, message}`. The admin check is in the route AND in the domain.
"""

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request

from crewhub_loops.api.body_cap import read_capped_body
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.skills import skills_dir
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, PrincipalDep, require_admin, require_user
from crewhub_loops.auth.write_boundary import write_boundary
from crewhub_loops.contracts.scheduled_tasks import (
    ScheduledTaskOut,
    ScheduledTaskResponse,
    ScheduledTaskRunOut,
    ScheduledTaskRunsResponse,
    ScheduledTasksLimitsResponse,
    ScheduledTasksResponse,
    ScheduledTasksSettingsOut,
    ScheduledTasksSettingsResponse,
)
from crewhub_loops.domain import features
from crewhub_loops.domain import scheduled_tasks as service
from crewhub_loops.domain.automations import Problem


def refuse_admin_key(principal: PrincipalDep) -> None:
    """An admin-scope key keeps its narrow allowlist and never reaches scheduled tasks: refused
    EXPLICITLY here, for EVERY route of this router (as the automations router does)."""
    if principal.kind == "agent" and principal.key_scope == "admin":
        raise ApiError("forbidden", "An admin-scope key does not reach scheduled tasks")


MOUNT_ORDER = 680  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    "scheduled_tasks.builder_finish": {"lane", "result", "runId", "taskId"},
    # CL-497 S2: scheduled tasks are a person's too: ids, names and small values, never the
    # instruction
    # (the whole body is in `scheduled_task_revisions`)
    "scheduled_tasks.create": {"agent", "name", "schedule", "state", "taskId"},
    "scheduled_tasks.decline": {"name", "proposedBy", "taskId"},
    "scheduled_tasks.delete": {"name", "taskId"},
    "scheduled_tasks.open": {"name", "proposedBy", "taskId"},
    # CL-497 S3: a lead proposes (its own act), an admin opens it into a draft or declines it
    "scheduled_tasks.propose": {"name", "reason", "schedule", "taskId"},
    "scheduled_tasks.switch": {"after", "before", "version"},
    "scheduled_tasks.update": {"after", "before", "changed", "name", "taskId", "version"},
}
router = APIRouter(prefix="/api", dependencies=[Depends(refuse_admin_key)])
MAX_BODY_BYTES = 16 * 1024
AdminDep = Annotated[Principal, Depends(require_admin)]
UserDep = Annotated[Principal, Depends(require_user)]


def _body_invalid(path: str, message: str) -> ApiError:
    return service.refusal([Problem(path, "body_invalid", message)])


async def _json_body(request: Request) -> Any:
    raw = await read_capped_body(request, MAX_BODY_BYTES)
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise _body_invalid("", "The body is not JSON") from None


def _out(row: dict[str, Any]) -> ScheduledTaskOut:
    return ScheduledTaskOut.model_validate(row)


def _settings(row: dict[str, Any]) -> ScheduledTasksSettingsOut:
    return ScheduledTasksSettingsOut.model_validate(row)


@router.get("/scheduled-tasks/limits")
def get_limits(_: UserDep) -> ScheduledTasksLimitsResponse:
    return ScheduledTasksLimitsResponse(limits=service.limits())


@router.get("/projects/{slug}/scheduled-tasks-settings")
def get_settings(slug: str, _: UserDep, state: StateDep) -> ScheduledTasksSettingsResponse:
    project = service.get_project(state.db, slug)
    return ScheduledTasksSettingsResponse(
        settings=_settings(service.settings(state.db, str(project["id"])))
    )


@router.put("/projects/{slug}/scheduled-tasks-settings")
async def put_settings(
    slug: str, request: Request, principal: AdminDep, state: StateDep
) -> ScheduledTasksSettingsResponse:
    body = await _json_body(request)
    if not isinstance(body, dict) or set(body) - {"enabled", "version"}:
        raise _body_invalid("", "Send {enabled, version}")
    if not isinstance(body.get("enabled"), bool):
        raise _body_invalid("enabled", "enabled is true or false")
    version = body.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 0:
        raise _body_invalid("version", "version is the number you read (0 when never set)")
    done = await state.db.workers.run_in_threadpool(
        service.put_settings,
        state.db,
        state.bus,
        principal=principal,
        slug=slug,
        enabled=body["enabled"],
        version=version,
    )
    return ScheduledTasksSettingsResponse(settings=_settings(done))


@router.get("/projects/{slug}/scheduled-tasks")
def list_tasks(slug: str, _: UserDep, state: StateDep) -> ScheduledTasksResponse:
    project = service.get_project(state.db, slug)
    tasks = service.list_tasks(state.db, project)
    decider = state.services.get("scheduled_decider")
    return ScheduledTasksResponse(
        tasks=[_out(t) for t in tasks],
        proposals=[_out(t) for t in service.list_proposals(state.db, project)],
        settings=_settings(service.settings(state.db, str(project["id"]))),
        zone=str(service.zone()),
        paused=features.scheduled_tasks_paused(state.db),
        scheduler_unavailable=decider is not None and decider.unavailable,
        unanswered=[]
        if decider is None
        else decider.unanswered(t["id"] for t in tasks if t["state"] == "on"),
    )


@router.post("/projects/{slug}/scheduled-tasks", status_code=201)
async def post_task(
    slug: str, request: Request, principal: AdminDep, state: StateDep
) -> ScheduledTaskResponse:
    raw = await _json_body(request)
    row = await state.db.workers.run_in_threadpool(
        service.create_task,
        state.db,
        state.bus,
        principal=principal,
        slug=slug,
        raw=raw,
        skills_dir=skills_dir(),
        decider=state.services.get("scheduled_decider"),
    )
    return ScheduledTaskResponse(task=_out(row))


PROPOSAL_MAX_BYTES = (
    8 * 1024
)  # a proposal is a short note (the instruction alone is up to 2000 characters)


async def _proposal_version(request: Request) -> int:
    body = await _json_body(request)
    version = body.get("version") if isinstance(body, dict) else None
    if isinstance(version, bool) or not isinstance(version, int):
        raise _body_invalid("version", "version is required: the number you read")
    return version


@router.post(
    "/projects/{slug}/scheduled-tasks/proposals",
    status_code=201,
    dependencies=[Depends(write_boundary)],
)
async def post_proposal(
    slug: str, request: Request, principal: UserDep, state: StateDep
) -> ScheduledTaskResponse:
    """S3: a project's LEAD agent proposes a scheduled task (state `proposed`, never active). The
    write boundary JUDGES this road (covered, `project_slug`); the 403 is the domain's own check:
    only a lead of THIS project, with its own key."""
    raw = await read_capped_body(request, PROPOSAL_MAX_BYTES)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise _body_invalid("", "The body is not JSON") from None
    if not isinstance(body, dict) or set(body) - {"task", "reason", "changeOf"}:
        raise _body_invalid("", "Send {task, reason, changeOf?}")
    row = await state.db.workers.run_in_threadpool(
        service.propose,
        state.db,
        state.bus,
        principal=principal,
        slug=slug,
        raw=body.get("task"),
        reason=body.get("reason"),
        change_of=body.get("changeOf"),
        skills_dir=skills_dir(),
        decider=state.services.get("scheduled_decider"),
    )
    return ScheduledTaskResponse(task=_out(row))


@router.post("/projects/{slug}/scheduled-tasks/proposals/{proposal_id}/open")
async def open_proposal(
    slug: str, proposal_id: str, request: Request, principal: AdminDep, state: StateDep
) -> ScheduledTaskResponse:
    """S3: an admin turns a proposal into a DRAFT (never `on`)."""
    version = await _proposal_version(request)
    row = await state.db.workers.run_in_threadpool(
        service.open_proposal,
        state.db,
        state.bus,
        principal=principal,
        slug=slug,
        proposal_id=proposal_id,
        version=version,
    )
    return ScheduledTaskResponse(task=_out(row))


@router.post("/projects/{slug}/scheduled-tasks/proposals/{proposal_id}/decline")
async def decline_proposal(
    slug: str, proposal_id: str, request: Request, principal: AdminDep, state: StateDep
) -> ScheduledTaskResponse:
    """S3: an admin declines a proposal (kept as history, never listed)."""
    version = await _proposal_version(request)
    row = await state.db.workers.run_in_threadpool(
        service.decline_proposal,
        state.db,
        state.bus,
        principal=principal,
        slug=slug,
        proposal_id=proposal_id,
        version=version,
    )
    return ScheduledTaskResponse(task=_out(row))


@router.put("/projects/{slug}/scheduled-tasks/{task_id}")
async def put_task(
    slug: str,
    task_id: str,
    request: Request,
    principal: AdminDep,
    state: StateDep,
) -> ScheduledTaskResponse:
    raw = await _json_body(request)
    version = raw.pop("version", None) if isinstance(raw, dict) else None
    if isinstance(version, bool) or not isinstance(version, int):
        raise _body_invalid("version", "version is required: the number you read")
    row = await state.db.workers.run_in_threadpool(
        service.update_task,
        state.db,
        state.bus,
        principal=principal,
        slug=slug,
        task_id=task_id,
        version=version,
        raw=raw,
        skills_dir=skills_dir(),
        decider=state.services.get("scheduled_decider"),
    )
    return ScheduledTaskResponse(task=_out(row))


@router.delete("/projects/{slug}/scheduled-tasks/{task_id}")
async def delete_task(
    slug: str,
    task_id: str,
    principal: AdminDep,
    state: StateDep,
    version: Annotated[int, Query(ge=1)],
) -> ScheduledTaskResponse:
    row = await state.db.workers.run_in_threadpool(
        service.delete_task,
        state.db,
        state.bus,
        principal=principal,
        slug=slug,
        task_id=task_id,
        version=version,
    )
    return ScheduledTaskResponse(task=_out(row))


@router.get("/projects/{slug}/scheduled-tasks/{task_id}/runs")
def get_runs(slug: str, task_id: str, _: UserDep, state: StateDep) -> ScheduledTaskRunsResponse:
    project = service.get_project(state.db, slug)
    return ScheduledTaskRunsResponse(
        runs=[
            ScheduledTaskRunOut.model_validate(r)
            for r in service.runs_of(state.db, project, task_id)
        ]
    )
