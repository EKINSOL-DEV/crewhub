"""CL-312 S1: Automations (per project: "when a ticket ..., do ..."). Stored and shown;
NOTHING RUNS.

    GET    /api/automations/schema                         S K  the closed vocabulary and the limits
    GET    /api/projects/{slug}/automations/settings       S K  the per-project switch (default off)
    PUT    /api/projects/{slug}/automations/settings       A    {enabled, version}
    GET    /api/projects/{slug}/automations/layout         S K  CL-496: where each graph node sits
    PUT    /api/projects/{slug}/automations/layout         A    {nodes, version}: replaces it (CAS)
    GET    /api/projects/{slug}/automations                S K  the list (moment order), settings
    POST   /api/projects/{slug}/automations                A    create
    PUT    /api/projects/{slug}/automations/{id}           A    full replace, `version` required
    DELETE /api/projects/{slug}/automations/{id}?version=N A    soft delete
    POST   /api/projects/{slug}/automations/validate       S K  READ-ONLY (no domain write)
    GET    /api/projects/{slug}/automations/{id}/preview   S K  S2: what it would do (READ-ONLY)
    POST   /api/projects/{slug}/automations/preview       S K  S2: the same, unsaved (READ-ONLY)
    GET    /api/projects/{slug}/automations/drafts         S K  step 7: the type's draft rules
    GET    /api/automations/drafts?type=                   S K  CL-437: a type's draft set
    POST   .../automations/drafts/install                  A    step 7: add the missing drafts
    GET    .../automations/recovery                        A    CL-860: waiting and missed events
    POST   .../automations/recovery/{sequence}/dismiss     A    CL-860: off the list, it never runs

A (a human admin, the owner included) is the only writer. A member and an agent read; the paths
are not on the admin-key allowlist, and `automations.*` is in `NEVER_ACTIONS`. The bodies are read
raw and judged by the ONE validator (`domain/automations.py`): its errors are
`{path, code, message}`. No hook anywhere: S4 adds it.
"""

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request

from crewhub_loops.api.body_cap import read_capped_body
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.skills import skills_dir
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, PrincipalDep, require_admin, require_user
from crewhub_loops.auth.write_boundary import write_boundary
from crewhub_loops.contracts.automations import (
    AutomationLayoutResponse,
    AutomationOut,
    AutomationRecoveryResponse,
    AutomationResponse,
    AutomationSchemaResponse,
    AutomationSettingsOut,
    AutomationSettingsResponse,
    AutomationsResponse,
    DismissMissedAutomationRequest,
    DraftsResponse,
    InstallDraftsResponse,
    PreviewResponse,
    ValidateResponse,
    ValidationErrorOut,
)
from crewhub_loops.domain import automation_drafts as drafts
from crewhub_loops.domain import automation_layout as layouts
from crewhub_loops.domain import automation_recovery as recovery
from crewhub_loops.domain import automations as service
from crewhub_loops.domain import project_type_store as type_store


def refuse_admin_key(principal: PrincipalDep) -> None:
    """An admin-scope key keeps its narrow allowlist and never reads or writes automations
    (contract sections 12 and 13.1): refused EXPLICITLY here, for EVERY route of this router,
    because the key's allowlist accepts every GET under `/api/projects/` (S1's list and
    settings were reachable with it: closed by this)."""
    if principal.kind == "agent" and principal.key_scope == "admin":
        raise ApiError("forbidden", "An admin-scope key does not reach automations")


MOUNT_ORDER = 670  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    # CL-312 S1: automations are a person's: ids, names and small values, never an instruction (the
    # whole body is in `automation_revisions`). The switch names its value before and after.
    "automations.create": {"automationId", "moment", "name"},
    "automations.decline": {"automationId", "name", "proposedBy"},
    "automations.delete": {"automationId", "name"},
    "automations.dismiss_missed": {"sequence"},
    "automations.layout": {"nodes", "version"},
    "automations.open": {"automationId", "name", "proposedBy"},
    # CL-312 S5: a lead proposes (its own act), a person opens it into a draft or declines it
    "automations.propose": {"automationId", "moment", "name", "reason"},
    "automations.switch": {"after", "before", "version"},
    "automations.update": {"after", "automationId", "before", "changed", "name", "version"},
}
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "read_only_validate": [
        ("POST", "/api/projects/{slug}/automations/validate"),
        # CL-312 S2: the same, for the preview
        ("POST", "/api/projects/{slug}/automations/preview"),
    ],
}
router = APIRouter(prefix="/api", dependencies=[Depends(refuse_admin_key)])
MAX_BODY_BYTES = 64 * 1024
AdminDep = Annotated[Principal, Depends(require_admin)]
UserDep = Annotated[Principal, Depends(require_user)]


def _body_invalid(path: str, message: str) -> ApiError:
    return service.refusal([service.Problem(path, "body_invalid", message)])


async def _json_body(request: Request) -> Any:
    raw = await read_capped_body(request, MAX_BODY_BYTES)
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise _body_invalid("", "The body is not JSON") from None


def _out(row: dict[str, Any]) -> AutomationOut:
    return AutomationOut.model_validate(row)


def _settings(row: dict[str, Any]) -> AutomationSettingsOut:
    return AutomationSettingsOut.model_validate(row)


@router.get("/automations/schema")
def get_schema(_: UserDep) -> AutomationSchemaResponse:
    return AutomationSchemaResponse.model_validate({"schema": service.schema()})


@router.get("/automations/drafts")
def get_drafts_of_type(_: UserDep, state: StateDep, type: str | None = None) -> DraftsResponse:
    """CL-437: the draft set of a project TYPE before a project of it exists (the New project
    wizard's question "use the <type> rule template?"). A type without drafts: an empty list. The
    type must be one a project can take now (the catalogue: built-in and live made types): an
    unknown or removed one is 404, never a stale entry of the drafts file."""
    if type is None:  # no type chosen: nothing to offer
        return DraftsResponse.model_validate(drafts.for_type(state.settings.config_dir, None))
    known = type_store.selectable_ids(state.db, state.settings.config_dir, skills_dir())
    if type not in known:
        raise ApiError("not_found", "No such project type")
    return DraftsResponse.model_validate(drafts.for_type(state.settings.config_dir, type))


@router.get("/projects/{slug}/automations/drafts")
def get_drafts(slug: str, _: UserDep, state: StateDep) -> DraftsResponse:
    project = service.get_project(state.db, slug)
    return DraftsResponse.model_validate(
        drafts.for_project(state.db, state.settings.config_dir, project, skills_dir())
    )


@router.post("/projects/{slug}/automations/drafts/install", status_code=201)
async def post_install_drafts(
    slug: str, principal: AdminDep, state: StateDep
) -> InstallDraftsResponse:
    done = await state.db.workers.run_in_threadpool(
        drafts.install,
        state.db,
        state.bus,
        principal=principal,
        slug=slug,
        config_dir=state.settings.config_dir,
        skills_dir=skills_dir(),
    )
    return InstallDraftsResponse.model_validate(done)


@router.get("/projects/{slug}/automations/settings")
def get_settings(slug: str, _: UserDep, state: StateDep) -> AutomationSettingsResponse:
    project = service.get_project(state.db, slug)
    return AutomationSettingsResponse(
        settings=_settings(service.settings(state.db, str(project["id"])))
    )


@router.put("/projects/{slug}/automations/settings")
async def put_settings(
    slug: str, request: Request, principal: AdminDep, state: StateDep
) -> AutomationSettingsResponse:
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
    return AutomationSettingsResponse(settings=_settings(done))


@router.get("/projects/{slug}/automations/layout")
def get_layout(slug: str, _: UserDep, state: StateDep) -> AutomationLayoutResponse:
    # the same read check as `list_automations` (UserDep, then the project by slug)
    project = service.get_project(state.db, slug)
    return AutomationLayoutResponse.model_validate(
        {"layout": layouts.layout(state.db, str(project["id"]))}
    )


@router.put("/projects/{slug}/automations/layout")
async def put_layout(
    slug: str, request: Request, principal: AdminDep, state: StateDep
) -> AutomationLayoutResponse:
    body = await _json_body(request)
    if not isinstance(body, dict) or set(body) - {"nodes", "version"}:
        raise _body_invalid("", "Send {nodes, version}")
    version = body.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 0:
        raise _body_invalid("version", "version is the number you read (0 when never set)")
    done = await state.db.workers.run_in_threadpool(
        layouts.put_layout,
        state.db,
        state.bus,
        principal=principal,
        slug=slug,
        nodes=body.get("nodes"),
        version=version,
    )
    return AutomationLayoutResponse.model_validate({"layout": done})


@router.get("/projects/{slug}/automations/recovery")
def get_recovery(slug: str, _: AdminDep, state: StateDep) -> AutomationRecoveryResponse:
    return AutomationRecoveryResponse.model_validate({"recovery": recovery.read(state.db, slug)})


@router.post("/projects/{slug}/automations/recovery/{sequence}/dismiss")
def dismiss_missed(
    slug: str,
    sequence: Annotated[int, Path(ge=1, lt=2**63)],
    body: DismissMissedAutomationRequest,
    principal: AdminDep,
    state: StateDep,
) -> AutomationRecoveryResponse:
    done = recovery.dismiss(
        state.db,
        state.bus,
        principal=principal,
        slug=slug,
        sequence=sequence,
        revision=body.revision,
    )
    return AutomationRecoveryResponse.model_validate({"recovery": done})


@router.get("/projects/{slug}/automations")
def list_automations(slug: str, _: UserDep, state: StateDep) -> AutomationsResponse:
    project = service.get_project(state.db, slug)
    return AutomationsResponse(
        automations=[_out(a) for a in service.list_automations(state.db, project)],
        proposals=[_out(a) for a in service.list_proposals(state.db, project)],
        settings=_settings(service.settings(state.db, str(project["id"]))),
    )


PROPOSAL_MAX_BYTES = 2 * 1024  # a proposal is a short note, not a document


async def _proposal_version(request: Request) -> int:
    body = await _json_body(request)
    version = body.get("version") if isinstance(body, dict) else None
    if isinstance(version, bool) or not isinstance(version, int):
        raise _body_invalid("version", "version is required: the number you read")
    return version


@router.post(
    "/projects/{slug}/automations/proposals",
    status_code=201,
    dependencies=[Depends(write_boundary)],
)
async def post_proposal(
    slug: str, request: Request, principal: UserDep, state: StateDep
) -> AutomationResponse:
    """S5: a project's LEAD agent proposes an automation (state `proposed`, never active). The write
    boundary JUDGES this road (a covered road, `project_slug`: record-only like the others); the 403
    is the domain's own check: only a lead of THIS project, with its own key."""
    raw = await read_capped_body(request, PROPOSAL_MAX_BYTES)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise _body_invalid("", "The body is not JSON") from None
    if not isinstance(body, dict) or set(body) - {"automation", "reason", "changeOf"}:
        raise _body_invalid("", "Send {automation, reason, changeOf?}")
    row = await state.db.workers.run_in_threadpool(
        service.propose,
        state.db,
        state.bus,
        principal=principal,
        slug=slug,
        raw=body.get("automation"),
        reason=body.get("reason"),
        change_of=body.get("changeOf"),
        skills_dir=skills_dir(),
    )
    return AutomationResponse(automation=_out(row))


@router.post("/projects/{slug}/automations/proposals/{proposal_id}/open")
async def open_proposal(
    slug: str, proposal_id: str, request: Request, principal: AdminDep, state: StateDep
) -> AutomationResponse:
    """S5: a PERSON turns a proposal into a DRAFT (never `on`)."""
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
    return AutomationResponse(automation=_out(row))


@router.post("/projects/{slug}/automations/proposals/{proposal_id}/decline")
async def decline_proposal(
    slug: str, proposal_id: str, request: Request, principal: AdminDep, state: StateDep
) -> AutomationResponse:
    """S5: a PERSON declines a proposal (kept as history, never listed)."""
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
    return AutomationResponse(automation=_out(row))


@router.get("/projects/{slug}/automations/{automation_id}/preview")
def preview_saved(slug: str, automation_id: str, _: UserDep, state: StateDep) -> PreviewResponse:
    """S2: what a SAVED automation would have done on the project's latest events. READ-ONLY."""
    project = service.get_project(state.db, slug)
    return PreviewResponse.model_validate(
        service.preview_saved(state.db, project, automation_id, skills_dir())
    )


# the fixed paths first: `validate`, `preview` and `settings` are not automation ids
@router.post("/projects/{slug}/automations/preview")
async def preview_draft(
    slug: str, request: Request, _: UserDep, state: StateDep
) -> PreviewResponse:
    """S2: the same for an UNSAVED draft ({automation, id?}, as validate). READ-ONLY (an EXEMPT
    route of the write boundary, group `read_only_validate`): always 200 for a well-formed
    request."""
    body = await _json_body(request)
    if not isinstance(body, dict) or not isinstance(body.get("automation"), dict):
        raise _body_invalid("automation", "Send {automation: {...}, id?}")
    editing = body.get("id")
    if editing is not None and not isinstance(editing, str):
        raise _body_invalid("id", "id is the id of the automation being edited")
    project = service.get_project(state.db, slug)
    return PreviewResponse.model_validate(
        service.preview_draft(state.db, project, body["automation"], skills_dir(), editing)
    )


# the fixed path first: `validate` and `settings` are not automation ids
@router.post("/projects/{slug}/automations/validate")
async def validate_automation(
    slug: str, request: Request, _: UserDep, state: StateDep
) -> ValidateResponse:
    """READ-ONLY (an EXEMPT route of the write boundary, group `read_only_validate`): the same
    validator as the writes, answered with 200 for any well-formed request. It writes no domain
    data: no row, no revision, no audit entry (the authentication's own bookkeeping is the same
    as for every GET)."""
    body = await _json_body(request)
    if not isinstance(body, dict) or not isinstance(body.get("automation"), dict):
        raise _body_invalid("automation", "Send {automation: {...}, id?}")
    editing = body.get("id")
    if editing is not None and not isinstance(editing, str):
        raise _body_invalid("id", "id is the id of the automation being edited")
    project = service.get_project(state.db, slug)
    checked = service.validate(state.db, project, body["automation"], skills_dir(), editing=editing)
    return ValidateResponse(
        ok=not checked.problems,
        automation=None if checked.problems else checked.body,
        errors=[ValidationErrorOut.model_validate(p.out()) for p in checked.problems],
    )


@router.post("/projects/{slug}/automations", status_code=201)
async def post_automation(
    slug: str, request: Request, principal: AdminDep, state: StateDep
) -> AutomationResponse:
    raw = await _json_body(request)
    row = await state.db.workers.run_in_threadpool(
        service.create_automation,
        state.db,
        state.bus,
        principal=principal,
        slug=slug,
        raw=raw,
        skills_dir=skills_dir(),
    )
    return AutomationResponse(automation=_out(row))


@router.put("/projects/{slug}/automations/{automation_id}")
async def put_automation(
    slug: str, automation_id: str, request: Request, principal: AdminDep, state: StateDep
) -> AutomationResponse:
    raw = await _json_body(request)
    version = raw.get("version") if isinstance(raw, dict) else None
    if isinstance(version, bool) or not isinstance(version, int):
        raise _body_invalid("version", "version is required: the number you read")
    row = await state.db.workers.run_in_threadpool(
        service.update_automation,
        state.db,
        state.bus,
        principal=principal,
        slug=slug,
        automation_id=automation_id,
        version=version,
        raw=raw,
        skills_dir=skills_dir(),
    )
    return AutomationResponse(automation=_out(row))


@router.delete("/projects/{slug}/automations/{automation_id}")
def delete_automation(
    slug: str,
    automation_id: str,
    principal: AdminDep,
    state: StateDep,
    version: Annotated[str | None, Query()] = None,
) -> AutomationResponse:
    try:
        number = int(version) if version is not None else None
    except ValueError:
        number = None
    if number is None:
        raise _body_invalid("version", "?version=N is required: the number you read")
    row = service.delete_automation(
        state.db,
        state.bus,
        principal=principal,
        slug=slug,
        automation_id=automation_id,
        version=number,
    )
    return AutomationResponse(automation=_out(row))
