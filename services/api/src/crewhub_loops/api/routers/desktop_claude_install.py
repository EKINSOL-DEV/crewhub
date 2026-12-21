"""CL-248 Q2: 'Install Claude Code' in the desktop app (domain/claude_install.py).

    GET  /api/desktop/claude-install   O  the offer (platform, pinned key fingerprint, digest) or
    why
    there is none, and the last run in fixed words
    POST /api/desktop/claude-install   O  the owner's click: 202, the run as it stands
    POST /api/desktop/claude-install/retry  O  `Try again` after a time-out of the vendor's step

O is the OWNER's signed-in session only (a person, not an agent or a key), with an Origin on the
POST.
A server has none of this: the routes answer 404 `not_desktop` where the sidecar gave no link to its
program, and they are 404 on the sharing port (the Host guard) too."""

from typing import Annotated, Any

import anyio
from fastapi import APIRouter, Depends, Request

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_human
from crewhub_loops.contracts.desktop import ClaudeInstallIn, ClaudeInstallOut
from crewhub_loops.domain import claude_install as install
from crewhub_loops.domain.agent_access import require_owner

MOUNT_ORDER = 70  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    "desktop.claude_install": {"answer"},
}
router = APIRouter(prefix="/api")
HumanDep = Annotated[Principal, Depends(require_human)]


async def _owner(principal: Principal, state: StateDep) -> None:
    if not install.available(state.settings):
        raise ApiError("not_desktop", "This is not the desktop app", status=404)
    if principal.via != "session":
        raise ApiError("forbidden", "Only the owner's signed-in session may do this", status=403)
    await anyio.to_thread.run_sync(
        require_owner, state.db, principal.id, state.settings.owner_user_id
    )


def _out(state: StateDep, run: dict[str, Any]) -> ClaudeInstallOut:
    offered, why = install.offer(install.Env())
    return ClaudeInstallOut.model_validate({"offer": offered, "why": why, "run": run})


@router.get("/desktop/claude-install")
async def get_claude_install(principal: HumanDep, state: StateDep) -> ClaudeInstallOut:
    await _owner(principal, state)
    run = await anyio.to_thread.run_sync(install.current_run, state.settings)
    return await anyio.to_thread.run_sync(_out, state, run)


@router.post("/desktop/claude-install", status_code=202)
async def post_claude_install(
    request: Request, body: ClaudeInstallIn, principal: HumanDep, state: StateDep
) -> ClaudeInstallOut:
    await _owner(principal, state)
    if "origin" not in request.headers:
        raise ApiError("origin_forbidden", "An Origin is required", status=403)
    run = await state.db.workers.run_sync(
        install.start, state.settings, state.db, state.bus, principal.id, body.digest
    )
    return await anyio.to_thread.run_sync(_out, state, run)


@router.post("/desktop/claude-install/retry")
async def post_claude_install_retry(
    request: Request, principal: HumanDep, state: StateDep
) -> ClaudeInstallOut:
    """The owner's `Try again` after `timeout_vendor_may_run`: wipes that status (nothing else)."""
    await _owner(principal, state)
    if "origin" not in request.headers:
        raise ApiError("origin_forbidden", "An Origin is required", status=403)
    run = await state.db.workers.run_sync(
        install.retry, state.settings, state.db, state.bus, principal.id
    )
    return await anyio.to_thread.run_sync(_out, state, run)
