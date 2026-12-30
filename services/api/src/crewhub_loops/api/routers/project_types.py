"""The project types (CL-294) and their ticket template assignments (CL-369 part 2).

    GET /api/project-types                      S K  the built-in types and the made ones, each with
    its assignments (`?archived=1`, an admin: the archived made types too)
    GET /api/project-types/skills               S K  the reviewed skills a made type may name
    POST /api/project-types                     A    make a type (CL-377)
    POST /api/project-types/import/preview      A    a FILE in, the plan out; nothing written (S4)
    POST /api/project-types/import              A    the file + a choice per clash + the digest
    PUT /api/project-types/{id}                 A    edit a made type (`version`; stale = 409)
    DELETE /api/project-types/{id}              A    archive: hidden for NEW projects only
    POST /api/project-types/{id}/restore        A
    PUT /api/project-types/{id}/templates       A    replace ALL of one type's assignments at once
    GET /api/projects/{slug}/ticket-template    S K  `?kind=bug`: the template a new ticket of
    that kind starts from

The built-in types are a reviewed file (a type carries skills, which are code); a person may
make types of their own (CL-377: skills only from the reviewed ones) and edits the assignments.
`templates` is `{"*": default, "<kind>": name}`; `ticketTemplate` is the default (`"*"`).
"""

import json
import time
from collections import deque
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from crewhub_loops.api.body_cap import read_capped_body
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.skills import skills_dir
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_admin, require_user
from crewhub_loops.contracts.common import Kind
from crewhub_loops.contracts.project_type_file import (
    ImportApplyIn,
    ImportPlanOut,
    ImportResultOut,
    ProjectTypesFile,
)
from crewhub_loops.contracts.project_types import (
    CreateProjectTypeRequest,
    ProjectTypeOut,
    ProjectTypeResponse,
    ProjectTypesResponse,
    PutTypeTemplatesRequest,
    SkillsResponse,
    UpdateProjectTypeRequest,
)
from crewhub_loops.contracts.ticket_templates import ResolvedTemplateResponse
from crewhub_loops.domain import project_type_file as type_file
from crewhub_loops.domain import project_type_import as import_service
from crewhub_loops.domain import project_type_store as type_store
from crewhub_loops.domain import ticket_template_store as store

MOUNT_ORDER = 260  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    "project_type.archive": {"id", "usedBy"},
    # CL-377: a made project type: the id, the version, field NAMES and skill names, never the text
    "project_type.create": {"id", "skills", "version"},
    # CL-377 S4: ONE entry per import: the file's base name and the ids added / replaced / copied /
    # kept / left out (never a body)
    "project_type.import": {"added", "copied", "file", "kept", "leftOut", "replaced"},
    "project_type.restore": {"id", "usedBy"},
    "project_type.update": {"changed", "id", "version"},
}
router = APIRouter(prefix="/api")


AdminDep = Annotated[Principal, Depends(require_admin)]


@router.get("/project-types")
def get_project_types(
    principal: Annotated[Principal, Depends(require_user)],
    state: StateDep,
    archived: Annotated[int, Query(ge=0, le=1)] = 0,
) -> ProjectTypesResponse:
    """The built-in types whose skills exist and the live made ones, each with its template
    assignments; `archived=1` (an admin, the editor) adds the archived made types."""
    if archived and not principal.is_admin:
        raise ApiError("forbidden", "Only an admin lists the archived types", status=403)
    return ProjectTypesResponse(
        types=type_store.all_types(
            state.db, state.settings.config_dir, skills_dir(), archived=bool(archived)
        )
    )


# the fixed path first: `/project-types/skills` is not the type named `skills`
@router.get("/project-types/skills")
def get_type_skills(_: Annotated[Principal, Depends(require_user)]) -> SkillsResponse:
    """The reviewed skills a made type may name: the folders of `skills/`, a line on each."""
    return SkillsResponse(skills=type_store.list_skills(skills_dir()))


@router.post("/project-types", status_code=201)
def post_project_type(
    body: CreateProjectTypeRequest, principal: AdminDep, state: StateDep
) -> ProjectTypeResponse:
    made = type_store.create_type(
        state.db, state.bus, actor_id=principal.id, config_dir=state.settings.config_dir,
        skills_dir=skills_dir(), type_id=body.id, label=body.label, explainer=body.explainer,
        skills=body.skills, mapping=body.templates,
    )  # fmt: skip
    return ProjectTypeResponse(type=made)


def _download(file: ProjectTypesFile, filename: str) -> JSONResponse:
    """The file as a download. The name comes from a pattern-checked id, never from text."""
    return JSONResponse(
        file.model_dump(mode="json", by_alias=True),
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/project-types/{type_id}/export")
def export_project_type(type_id: str, _: AdminDep, state: StateDep) -> JSONResponse:
    """CL-377 S3: one type with its templates as a FILE (admins; skills by name only)."""
    file = type_file.export_type(state.db, state.settings.config_dir, skills_dir(), type_id)
    return _download(file, f"crewhub-type-{file.types[0].id}.json")


# CL-377 S4: a person who imports is paced (10 a minute, preview and apply together); kept in the
# app's own state, so it is per process and forgets on a restart
IMPORTS_PER_MINUTE = 10


def _pace(request: Request, person: str) -> None:
    if (
        "origin" not in request.headers
    ):  # a person's session writes from the page, which always sends one
        raise ApiError("origin_forbidden", "An Origin is required", status=403)
    now = time.monotonic()
    paces: dict[str, deque[float]] = request.app.state.__dict__.setdefault("import_pace", {})
    recent = paces.setdefault(person, deque())
    while recent and now - recent[0] > 60:
        recent.popleft()
    if len(recent) >= IMPORTS_PER_MINUTE:
        raise ApiError("too_many_attempts", "Too many imports: wait a minute", status=429)
    recent.append(now)


@router.post("/project-types/import/preview")
async def import_preview(request: Request, principal: AdminDep, state: StateDep) -> ImportPlanOut:
    """CL-377 S4: a FILE in, the plan out (new, the same, a clash, left out); nothing is written."""
    _pace(request, principal.id)
    raw = await read_capped_body(request, import_service.MAX_FILE_BYTES)
    return await run_in_threadpool(
        import_service.plan, state.db, raw, state.settings.config_dir, skills_dir()
    )


@router.post("/project-types/import")
async def import_apply(request: Request, principal: AdminDep, state: StateDep) -> ImportResultOut:
    """CL-377 S4: the previewed file with a choice for every clash and the preview's digest; one
    transaction, one audit entry."""
    _pace(request, principal.id)
    cap = import_service.MAX_FILE_BYTES + 100_000
    raw = await read_capped_body(request, cap)
    try:
        body = ImportApplyIn.model_validate(import_service.parse_json(raw, cap))
    except ValidationError:
        raise ApiError("validation_error", "The request is not what an import sends") from None
    # the same cap as the preview: the file itself, not the wrapper around it
    if len(json.dumps(body.file, ensure_ascii=False).encode()) > import_service.MAX_FILE_BYTES:
        raise ApiError("payload_too_large", "The file is too big to import", status=413)
    file = import_service.parse_file(body.file)
    return await state.db.workers.run_in_threadpool(
        lambda: import_service.apply(
            state.db, state.bus, actor_id=principal.id, config_dir=state.settings.config_dir,
            skills_dir=skills_dir(), file=file, file_name=body.file_name,
            choices=body.choices, plan_digest=body.plan_digest,
        )
    )  # fmt: skip


@router.put("/project-types/{type_id}")
def put_project_type(
    type_id: str, body: UpdateProjectTypeRequest, principal: AdminDep, state: StateDep
) -> ProjectTypeResponse:
    made = type_store.update_type(
        state.db, state.bus, actor_id=principal.id, config_dir=state.settings.config_dir,
        skills_dir=skills_dir(), type_id=type_id, version=body.version, label=body.label,
        explainer=body.explainer, skills=body.skills,
    )  # fmt: skip
    return ProjectTypeResponse(type=made)


@router.delete("/project-types/{type_id}")
def archive_project_type(type_id: str, principal: AdminDep, state: StateDep) -> ProjectTypeResponse:
    return ProjectTypeResponse(type=_archived(type_id, principal, state, True))


@router.post("/project-types/{type_id}/restore")
def restore_project_type(type_id: str, principal: AdminDep, state: StateDep) -> ProjectTypeResponse:
    return ProjectTypeResponse(type=_archived(type_id, principal, state, False))


def _archived(
    type_id: str, principal: Principal, state: StateDep, archived: bool
) -> ProjectTypeOut:
    return type_store.set_archived(
        state.db, state.bus, actor_id=principal.id, config_dir=state.settings.config_dir,
        skills_dir=skills_dir(), type_id=type_id, archived=archived,
    )  # fmt: skip


@router.put("/project-types/{type_id}/templates")
def put_type_templates(
    type_id: str, body: PutTypeTemplatesRequest, principal: AdminDep, state: StateDep
) -> ProjectTypeResponse:
    type_store.get_type(
        state.db, state.settings.config_dir, skills_dir(), type_id
    )  # 404 when unknown
    store.assign(
        state.db, state.bus, actor_id=principal.id, type_id=type_id, mapping=body.templates
    )
    return ProjectTypeResponse(
        type=type_store.get_type(state.db, state.settings.config_dir, skills_dir(), type_id)
    )


@router.get("/projects/{slug}/ticket-template")
def get_project_ticket_template(
    slug: str,
    _: Annotated[Principal, Depends(require_user)],
    state: StateDep,
    kind: Annotated[Kind, Query()] = "task",
) -> ResolvedTemplateResponse:
    """The template a new ticket of `kind` starts from in this project: (type, kind), else (type,
    `*`), else none (a project without a type)."""
    from crewhub_loops.domain import projects as project_service

    row = project_service.get_project(state.db, slug)
    template, via = store.resolve(state.db, row["type"], kind)
    return ResolvedTemplateResponse(template=template, via=via)  # type: ignore[arg-type]
