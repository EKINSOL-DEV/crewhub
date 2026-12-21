"""CL-350 S1 (CL-398): 'Start my assistant' in the desktop app (domain/desktop_assistant.py, design
note CL-350).

    GET  /api/desktop/assistant         O  the plan (name, session, folder, digest), the programs,
    and the last run in fixed words
    POST /api/desktop/assistant/setup   O  the owner's click: runs the app's own `crewhub setup
    --json`; 202, the run as it stands

O is the OWNER's signed-in session only: a person (not an agent, not a key), `via == "session"`, the
owner id, an Origin on the POST. A server has none of this: the same routes answer
404 `not_desktop` where the sidecar gave no link to its program. The routes are 404 on the sharing
port too (the Host guard), so a tailnet Host never reaches them.
"""

import sys
from typing import Annotated, Any

import anyio
from fastapi import APIRouter, Depends, Request

from crewhub_loops import service_profile
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_human
from crewhub_loops.contracts.desktop import (
    AssistantOut,
    AssistantPlanOut,
    AssistantRunOut,
    AssistantSetupIn,
    TrustCardOut,
    TrustTerminalIn,
    TrustTerminalOut,
)
from crewhub_loops.domain import desktop_assistant as assistant
from crewhub_loops.domain import desktop_trust
from crewhub_loops.domain.agent_access import require_owner
from crewhub_loops.ids import PRINCIPAL_ID_RE

MOUNT_ORDER = 60  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    # CL-350 S1: the owner starts the assistant from the app: the program on `started`, one fixed
    # answer word on `finished`
    "desktop.assistant_setup": {"answer", "program"},
    # CL-350 S3: the owner opened Terminal in an agent's folder (the agent's name, nothing else)
    "desktop.trust_terminal": {"agent", "mode"},
}
router = APIRouter(prefix="/api")
HumanDep = Annotated[Principal, Depends(require_human)]


async def _owner(principal: Principal, state: StateDep) -> None:
    if not assistant.available(state.settings):
        raise ApiError("not_desktop", "This is not the desktop app", status=404)
    if principal.via != "session":
        raise ApiError("forbidden", "Only the owner's signed-in session may do this", status=403)
    await anyio.to_thread.run_sync(
        require_owner, state.db, principal.id, state.settings.owner_user_id
    )


def _out(state: StateDep, run: dict[str, Any]) -> AssistantOut:
    planned = assistant.plan(state.db)
    return AssistantOut(
        plan=None if planned is None else AssistantPlanOut.model_validate(planned),
        kinds=list(assistant.PROGRAM_KINDS),
        run=AssistantRunOut.model_validate(run),
        trust_terminal=not state.settings.service_profile
        or service_profile.decide("/api/desktop/trust-terminal", "GET", sys.platform) is None,
    )


@router.get("/desktop/assistant")
async def get_assistant(principal: HumanDep, state: StateDep) -> AssistantOut:
    await _owner(principal, state)
    run = await anyio.to_thread.run_sync(assistant.current_run, state.settings)
    return await anyio.to_thread.run_sync(_out, state, run)


@router.post("/desktop/assistant/setup", status_code=202)
async def post_assistant_setup(
    request: Request, body: AssistantSetupIn, principal: HumanDep, state: StateDep
) -> AssistantOut:
    await _owner(principal, state)
    if "origin" not in request.headers:
        raise ApiError("origin_forbidden", "An Origin is required", status=403)
    run = await state.db.workers.run_sync(
        lambda: assistant.start(
            state.settings, state.db, state.bus, principal.id,
            kind=body.kind, model=body.model, effort=body.effort, plan_digest=body.plan_digest,
        )
    )  # fmt: skip
    return await anyio.to_thread.run_sync(_out, state, run)


@router.post("/desktop/trust-terminal", status_code=202)
async def post_trust_terminal(
    request: Request, body: TrustTerminalIn, principal: HumanDep, state: StateDep
) -> TrustTerminalOut:
    """CL-350 S3: runs `/usr/bin/open -a Terminal` and nothing else (no path); the person pastes the
    card's line and answers the program's own trust question there. Writes no trust setting."""
    await _owner(principal, state)
    if "origin" not in request.headers:
        raise ApiError("origin_forbidden", "An Origin is required", status=403)
    done = await state.db.workers.run_sync(
        desktop_trust.open_terminal,
        state.settings,
        state.db,
        state.bus,
        principal.id,
        body.agent,
        body.digest,
    )
    return TrustTerminalOut.model_validate(done)


@router.get("/desktop/trust-terminal")
async def get_trust_card(agent: str, principal: HumanDep, state: StateDep) -> TrustCardOut:
    """CL-350 S3: the line to paste into the Terminal the click opens (`cd '<folder>' && claude`)
    and the digest the click carries."""
    await _owner(principal, state)
    if not PRINCIPAL_ID_RE.fullmatch(agent):
        raise ApiError("validation_error", "Not an agent name", status=422)
    found = await anyio.to_thread.run_sync(desktop_trust.card, state.settings, state.db, agent)
    return TrustCardOut.model_validate(found)
