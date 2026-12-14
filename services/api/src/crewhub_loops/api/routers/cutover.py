"""CL-55: owner-only approval, deliberate cutover and authority rollback."""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from fastapi import Request as HttpRequest
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from crewhub_loops.api.body_cap import parse_capped
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_admin
from crewhub_loops.contracts.common import Request
from crewhub_loops.domain import cutover

MOUNT_ORDER = 640  # CL-592.1: where create_app mounts this router (today's order)
router = APIRouter(prefix="/api")
AdminDep = Annotated[Principal, Depends(require_admin)]


def owner(principal: AdminDep, state: StateDep) -> Principal:
    cutover.require_owner(state.db, principal.id, state.settings.owner_user_id)
    return principal


OwnerDep = Annotated[Principal, Depends(owner)]


class Rehearsal(Request):
    exitCode: Literal[0]
    apiStopped: Literal[True]
    pluginChecksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    checksums: dict[str, str] = Field(max_length=3)


class ApprovalRequest(Request):
    generation: str = Field(max_length=32)
    diffHash: str = Field(pattern=r"^[0-9a-f]{64}$")
    files: dict[str, str] = Field(max_length=3)
    pluginText: str = Field(max_length=1024 * 1024)
    revision: int = Field(ge=0)
    rehearsals: dict[str, Rehearsal] = Field(max_length=2)


class ActivationRequest(Request):
    approvalId: str = Field(pattern=r"^[0-9a-f]{64}$")
    files: dict[str, str] = Field(max_length=3)
    pluginText: str = Field(max_length=1024 * 1024)
    revision: int = Field(ge=0)


@router.get("/agents/cutover")
def get_status(principal: OwnerDep, state: StateDep) -> dict[str, Any]:
    return cutover.status(state.db, principal.id, owner_user_id=state.settings.owner_user_id)


@router.get("/agents/cutover/diff")
def get_diff(principal: OwnerDep, state: StateDep) -> dict[str, Any]:
    from crewhub_loops.domain import export

    cutover.require_owner(state.db, principal.id, state.settings.owner_user_id)
    got = export.get(state.db, texts=False)
    return got | {"diffHash": cutover.digest(got["diff"])}


@router.post("/agents/cutover/approve")
async def approve(request: HttpRequest, principal: OwnerDep, state: StateDep) -> dict[str, Any]:
    body = await parse_capped(request, ApprovalRequest, 8 * 1024 * 1024)
    return await run_in_threadpool(
        cutover.approve,
        state.db,
        principal.id,
        body.generation,
        body.diffHash,
        body.files,
        {k: v.model_dump() for k, v in body.rehearsals.items()},
        owner_user_id=state.settings.owner_user_id,
        expected_revision=body.revision,
        plugin_text=body.pluginText,
    )


@router.post("/agents/cutover")
async def activate(request: HttpRequest, principal: OwnerDep, state: StateDep) -> dict[str, Any]:
    body = await parse_capped(request, ActivationRequest, 8 * 1024 * 1024)
    return await run_in_threadpool(
        cutover.activate,
        state.db,
        principal.id,
        body.approvalId,
        body.files,
        owner_user_id=state.settings.owner_user_id,
        expected_revision=body.revision,
        plugin_text=body.pluginText,
    )


class RollbackRequest(Request):
    revision: int = Field(ge=0)


@router.post("/agents/cutover/rollback")
def rollback(body: RollbackRequest, principal: OwnerDep, state: StateDep) -> dict[str, Any]:
    return cutover.rollback(
        state.db,
        principal.id,
        owner_user_id=state.settings.owner_user_id,
        expected_revision=body.revision,
    )
