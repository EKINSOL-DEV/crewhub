"""First-start setup (CL-43 O2a, PLAN-onboarding §2.1, §4.2): two PUBLIC routes.

`GET /api/setup/status` answers `needsSetup`, `leadChosen` and `earlierCopy` (only a day, and only
while there is no account) and nothing about the token. `POST /api/setup/admin`
takes `{token, id, name, password}` (8 KiB cap, read before parsing: the Unix socket bypasses nginx)
and answers 201 with the session and device cookies, like a login. Neither route resolves
credentials (`api/security.py`); the Host/Origin guard still applies to both.
"""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import Field

from crewhub_loops import earlier_copies, has_run
from crewhub_loops.api.body_cap import parse_capped
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.auth import _user_out, cookie_secure
from crewhub_loops.api.state import AppState, get_state
from crewhub_loops.auth.deps import Principal, require_human
from crewhub_loops.auth.device import DEVICE_COOKIE_NAME, DEVICE_COOKIE_PATH, DEVICE_TTL_S
from crewhub_loops.auth.service import MAX_CONCURRENT_VERIFIES, SESSION_COOKIE, SESSION_TTL_DAYS
from crewhub_loops.auth.setup import SetupService
from crewhub_loops.auth.setup_token import TOKEN_RE
from crewhub_loops.contracts.auth import LoginResponse, PrincipalOut
from crewhub_loops.contracts.common import Request as RequestModel
from crewhub_loops.domain import setup_lead
from crewhub_loops.shutdown import process_pool

MOUNT_ORDER = 20  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    "lead.choose": {"session"},
    # CL-491 (PR B): `crewhub service owner <id>` on the host (auth/owner_name.py), not a route of
    # this file: the first owner of an install whose setup was closed by `system`
    "owner.named": {"before", "proof", "via"},
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "public_never_resolved": [
        # CL-43 O2a: first-start setup: is it open, and the day of the newest earlier copy
        ("GET", "/api/setup/status"),
        # and the one write, behind a one-time token
        ("POST", "/api/setup/admin"),
    ],
}
router = APIRouter(prefix="/api")

MAX_SETUP_BODY_BYTES = 8 * 1024

# Argon2 runs on its own small pool, never the shared request threadpool.
_POOL = process_pool(MAX_CONCURRENT_VERIFIES, "setup")


class SetupAdminRequest(RequestModel):
    token: Annotated[str, Field(pattern=f"^{TOKEN_RE.pattern}$")]
    id: Annotated[str, Field(min_length=1, max_length=64)]
    name: Annotated[str, Field(min_length=1, max_length=80)]
    password: Annotated[str, Field(min_length=1, max_length=256)]


class SetupLeadRequest(RequestModel):
    name: Annotated[str, Field(min_length=2, max_length=32)]
    session: Annotated[str, Field(min_length=1, max_length=64)]


def setup_of(state: Annotated[AppState, Depends(get_state)]) -> SetupService:
    service = state.services.get("setup")
    if not isinstance(service, SetupService):
        raise ApiError("internal_error", "Setup is not configured", status=503)
    return service


@router.get("/setup/status")
def setup_status(
    service: Annotated[SetupService, Depends(setup_of)],
    state: Annotated[AppState, Depends(get_state)],
) -> dict[str, bool | str | None]:
    open_now = service.needs_setup()
    # `earlierCopy` (CL-962): only while there is no account at all, and only a day.
    # `leadChosen` (CL-303): false only while a fresh database waits for its lead to be named
    return {
        "needsSetup": open_now,
        "earlierCopy": earlier_copies.newest_day(state.db, state.settings.state_dir)
        if open_now
        else None,
        "leadChosen": not setup_lead.lead_pending(state.db),
    }


@router.post("/setup/admin", status_code=201)
async def setup_admin(
    request: Request,
    service: Annotated[SetupService, Depends(setup_of)],
    state: Annotated[AppState, Depends(get_state)],
) -> JSONResponse:
    body = await parse_capped(request, SetupAdminRequest, MAX_SETUP_BODY_BYTES)
    user_agent = request.headers.get("user-agent")

    def create() -> tuple[PrincipalOut, str]:
        user, token = service.create_admin(
            body.token,
            body.id,
            body.name,
            body.password,
            user_agent=user_agent,
        )
        has_run.remember(state.settings, state.db)  # CL-962: from now on it can be missed
        return _user_out(user, state), token

    user, token = await asyncio.wrap_future(state.db.workers.submit(_POOL, create))
    secure = cookie_secure(request, state.settings.cookie_secure)
    response = JSONResponse(LoginResponse(user=user).dump(), status_code=201)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_TTL_DAYS * 86400,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )
    response.set_cookie(
        DEVICE_COOKIE_NAME,
        service.auth.issue_device_token(user.id),
        max_age=DEVICE_TTL_S,
        httponly=True,
        samesite="lax",
        secure=secure,
        path=DEVICE_COOKIE_PATH,
    )
    return response


@router.post("/setup/lead", status_code=201)
def setup_lead_route(
    request: Request,
    body: SetupLeadRequest,
    principal: Annotated[Principal, Depends(require_human)],
    state: Annotated[AppState, Depends(get_state)],
) -> dict[str, object]:
    """CL-303: the owner names the first lead and chooses its herdr session.
    Only the owner's SIGNED-IN SESSION: no agent key, no terminal login (`chp_`), no host key (the
    guard and `require_human` keep them out), and an Origin is MANDATORY here (the global guard
    only checks one that is sent). Creates no key and no scope."""
    if principal.via != "session":
        raise ApiError("forbidden", "Only the owner's signed-in session may do this", status=403)
    if "origin" not in request.headers:
        raise ApiError("origin_forbidden", "An Origin is required", status=403)
    done = setup_lead.choose_lead(
        state.db,
        state.bus,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        name=body.name,
        session=body.session,
        config_dir=state.settings.config_dir,
    )
    return {"leadChosen": True, "name": done["name"], "session": done["session"]}
