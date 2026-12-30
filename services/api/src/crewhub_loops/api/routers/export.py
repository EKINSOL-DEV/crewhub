"""Export generations of the agents inventory (CL-41 AG4a, PLAN-crewhub-loops-agents §3.3, §5.2).

For a human admin and the crewhub lead; 409 `owner_unavailable` while the
owner is not an enabled admin. The domain decides (`domain/export.py`); the routes call it.

    GET  /api/agents/export                  the bundle (the newest, or `?generation=`)
    GET  /api/agents/export/diff             its semantic diff
    POST /api/agents/export                  make a generation against the files of the host
    POST /api/agents/export/diff             the same diff, nothing written (`--check`)
    POST /api/agents/export/{id}/installed   the host installed it

The two POSTs that take the files are not in the plan's table, which lists the GETs: the prose of
`MODELS.md` and the files to compare with exist on the host only, so the host sends them.
"""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from crewhub_loops.api.body_cap import parse_capped
from crewhub_loops.api.state import AppState, StateDep
from crewhub_loops.auth.deps import Principal, require_user
from crewhub_loops.contracts.common import Request as RequestModel
from crewhub_loops.domain import export
from crewhub_loops.domain.agent_access import is_owner

MOUNT_ORDER = 630  # CL-592.1: where create_app mounts this router (today's order)
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "agent_administration": [
        ("POST", "/api/agents/export"),
        ("POST", "/api/agents/export/diff"),
        ("POST", "/api/agents/export/{generation}/installed"),
    ],
}
router = APIRouter(prefix="/api")

# Three texts of at most 1 MiB each; JSON may spell a character as six.
MAX_BODY_BYTES = 8 * 1024 * 1024
UserDep = Annotated[Principal, Depends(require_user)]
GenerationQuery = Annotated[str | None, Query(max_length=32)]


FileName = Literal["agents.tsv", "MODELS.md", "nameplates.toml"]


class ExportRequest(RequestModel):
    files: dict[FileName, str] = Field(max_length=len(export.FILES))


class InstalledRequest(RequestModel):
    checksums: dict[FileName, str] = Field(max_length=len(export.FILES))


def _allowed(state: AppState, principal: Principal) -> None:
    export.require_access(
        state.db,
        principal.id,
        is_admin=principal.is_admin,
        owner_user_id=state.settings.owner_user_id,
    )


@router.get("/agents/export")
def get_export(
    principal: UserDep, state: StateDep, generation: GenerationQuery = None
) -> dict[str, Any]:
    _allowed(state, principal)
    # The files name the host (cwd, resume ids, account directories): the bundle's texts are the
    # owner's own view (CL-70); the lead and other admins read what it is, not what it says.
    full = principal.is_human and is_owner(state.db, principal.id, state.settings.owner_user_id)
    return export.get(state.db, generation, texts=full)


@router.get("/agents/export/diff")
def get_export_diff(
    principal: UserDep, state: StateDep, generation: GenerationQuery = None
) -> dict[str, Any]:
    _allowed(state, principal)
    return export.get(state.db, generation, texts=False)


@router.post("/agents/export")
async def create_export(request: Request, principal: UserDep, state: StateDep) -> dict[str, Any]:
    await run_in_threadpool(_allowed, state, principal)  # before the body is read
    body = await parse_capped(request, ExportRequest, MAX_BODY_BYTES)
    made = await state.db.workers.run_in_threadpool(
        export.create, state.db, {str(k): v for k, v in body.files.items()}, principal.id
    )
    # The files name the host: the owner's session and the lead (whose job is to install them) get
    # them; another signed-in admin gets the generation without (CL-70).
    if principal.is_human and not is_owner(state.db, principal.id, state.settings.owner_user_id):
        made = {k: v for k, v in made.items() if k != "files"}
    return made


@router.post("/agents/export/diff")
async def check_export(request: Request, principal: UserDep, state: StateDep) -> dict[str, Any]:
    await run_in_threadpool(_allowed, state, principal)
    body = await parse_capped(request, ExportRequest, MAX_BODY_BYTES)
    return await state.db.workers.run_in_threadpool(
        export.check, state.db, {str(k): v for k, v in body.files.items()}
    )


@router.post("/agents/export/{generation}/installed")
def installed(
    generation: str, body: InstalledRequest, principal: UserDep, state: StateDep
) -> dict[str, Any]:
    _allowed(state, principal)
    return export.mark_installed(
        state.db, generation, {str(k): v for k, v in body.checksums.items()}, principal.id
    )
