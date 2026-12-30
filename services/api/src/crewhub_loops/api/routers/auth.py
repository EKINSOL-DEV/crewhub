"""Login, logout and the caller's own account (PLAN §2, §7)."""

import asyncio
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from crewhub_loops.api.errors import ApiError, error_body
from crewhub_loops.api.state import AppState, get_state
from crewhub_loops.auth.deps import Principal, require_human, require_user
from crewhub_loops.auth.device import DEVICE_COOKIE_NAME, DEVICE_COOKIE_PATH, DEVICE_TTL_S
from crewhub_loops.auth.service import (
    MAX_CONCURRENT_VERIFIES,
    SESSION_COOKIE,
    SESSION_TTL_DAYS,
    AuthService,
    token_hash,
)
from crewhub_loops.auth.store import UserRow
from crewhub_loops.contracts.auth import (
    LoginRequest,
    LoginResponse,
    MeResponse,
    PasswordChangeRequest,
    PatchMeRequest,
    PrincipalOut,
)
from crewhub_loops.domain import activity_seen, desktop_sharing
from crewhub_loops.domain.agent_access import is_owner
from crewhub_loops.domain.project_access import is_restricted
from crewhub_loops.shutdown import process_pool

MOUNT_ORDER = 10  # CL-592.1: where create_app mounts this router (today's order)
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "public_never_resolved": [
        ("POST", "/api/auth/login"),
    ],
    "builder_read": [
        # CL-235: its own principal, nothing more (a worker's start is proven by
        # `crewhub --json me`; a project read would depend on which projects the owner
        # made the builder a member of)
        ("GET", "/api/auth/me", "self"),
    ],
    "viewer_read": [
        ("GET", "/api/auth/me"),
    ],
    # CL-853 S3: a restricted person reads who they are and signs out; nothing else here (the
    # password change stays out, a choice the owner may widen)
    "restricted": [
        ("GET", "/api/auth/me"),
        ("POST", "/api/auth/logout"),
    ],
}
router = APIRouter(prefix="/api")

# The login body is read with this cap BEFORE any JSON parsing (nginx caps /api/auth/ at 8k too).
MAX_LOGIN_BODY_BYTES = 8 * 1024

# Admitted logins run on their own small pools, never the shared request threadpool: one for
# untrusted attempts and one for attempts on a valid device cookie, so strangers cannot queue
# ahead of a known device. Together they run at most MAX_CONCURRENT_VERIFIES verifies.
TRUSTED_LOGIN_WORKERS = 1
_LOGIN_POOL = process_pool(MAX_CONCURRENT_VERIFIES - TRUSTED_LOGIN_WORKERS, "login")
_TRUSTED_POOL = process_pool(TRUSTED_LOGIN_WORKERS, "login-device")


def auth_of(state: Annotated[AppState, Depends(get_state)]) -> AuthService:
    service = state.services.get("auth")
    if not isinstance(service, AuthService):
        raise ApiError("internal_error", "Auth is not configured", status=503)
    return service


AuthDep = Annotated[AuthService, Depends(auth_of)]


def cookie_secure(request: Request, mode: str) -> bool:
    """`CHL_COOKIE_SECURE`: true | false | auto (Secure when the browser spoke https, which
    behind nginx and `tailscale serve` only shows in `X-Forwarded-Proto`)."""
    if mode == "true":
        return True
    if mode == "false":
        return False
    forwarded = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if forwarded == "https" or request.url.scheme == "https":
        return True
    # CL-347 (desktop app): a request that came in on the SHARING PORT can only have come
    # through `tailscale serve`, which is https, whatever header it sets: the cookie is
    # Secure.
    # A cookie set on the main port (127.0.0.1) is host-only: not Secure there (plain http),
    # and never sent to the Tailscale name (nor the other way round).
    state = getattr(request.app.state, "chl", None)
    if state is None or not desktop_sharing.available(state.settings):
        return False
    server = request.scope.get("server")
    return server is not None and server[1] == desktop_sharing.port_for(state.settings.port)


def principal_out(principal: Principal, theme_default: str) -> PrincipalOut:
    return PrincipalOut.model_validate(
        {
            "id": principal.id,
            "kind": principal.kind,
            "displayName": principal.display_name,
            "role": principal.role if principal.kind == "user" else principal.agent_role,
            "theme": principal.theme,
            "themeDefault": theme_default,
        }
    )


def _owner(state: AppState, user_id: str) -> bool:
    return is_owner(state.db, user_id, state.settings.owner_user_id)


def _user_out(user: UserRow, state: AppState) -> PrincipalOut:
    return PrincipalOut.model_validate(
        {
            "id": user.id,
            "kind": "user",
            "displayName": user.display_name,
            "role": user.role,
            "theme": user.theme,
            "themeDefault": state.settings.default_theme,
            "activitySeenSeq": activity_seen.get_seen(state.db, user.id),
            "isOwner": _owner(state, user.id),
            "restricted": is_restricted(state.db, user.id),
        }
    )


async def _read_capped_body(request: Request, cap: int) -> bytes:
    """The body, or 413 as soon as it (declared or streamed) is over `cap` bytes."""
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            too_big = int(declared) > cap
        except ValueError:
            raise ApiError("validation_error", "Invalid Content-Length") from None
        if too_big:
            raise ApiError("payload_too_large", f"The request body is limited to {cap} bytes")
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > cap:
            raise ApiError("payload_too_large", f"The request body is limited to {cap} bytes")
    return bytes(buf)


@router.post("/auth/login")
async def login(
    request: Request, service: AuthDep, state: Annotated[AppState, Depends(get_state)]
) -> Response:
    raw = await _read_capped_body(request, MAX_LOGIN_BODY_BYTES)
    try:
        body = LoginRequest.model_validate_json(raw)
    except ValidationError as exc:
        errors = [
            {"loc": ("body", *err["loc"]), "msg": err["msg"], "type": err["type"]}
            for err in exc.errors(include_url=False, include_context=False, include_input=False)
        ]
        raise RequestValidationError(errors) from None
    user_agent = request.headers.get("user-agent")
    # 429 here, before any Argon2 work
    ticket = service.admit_login(body.id, device_token=request.cookies.get(DEVICE_COOKIE_NAME))

    def verify() -> tuple[PrincipalOut, str]:
        user, token = service.login(
            body.id,
            body.password,
            user_agent=user_agent,
            ticket=ticket,
        )
        return _user_out(user, state), token  # the account view also reads the database

    try:
        pool = _TRUSTED_POOL if ticket.trusted else _LOGIN_POOL
        future = state.db.workers.submit(pool, verify)
    except BaseException:
        service.release_login(ticket)
        raise
    # Released when the work is really done (or cancelled before it started), never early on a
    # client disconnect while the verify is still running.
    future.add_done_callback(lambda _f: service.release_login(ticket))
    user, token = await asyncio.wrap_future(future)
    secure = cookie_secure(request, state.settings.cookie_secure)
    response = JSONResponse(LoginResponse(user=user).dump())
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_TTL_DAYS * 86400,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )
    # Kept across logouts on purpose: it names the browser, not a session, and grants no access.
    response.set_cookie(
        DEVICE_COOKIE_NAME,
        service.issue_device_token(user.id, ticket.device_nonce),
        max_age=DEVICE_TTL_S,
        httponly=True,
        samesite="lax",
        secure=secure,
        path=DEVICE_COOKIE_PATH,
    )
    return response


# The cookie goes in any case. The page says this sentence too (`login.notSaved`).
SIGNED_OUT_NOT_SAVED = (
    "You are signed out in this browser, but crewhub could not save that now. Do others use this"
    " computer too? Then change your password later: that ends all your other sessions."
)


@router.post("/auth/logout", status_code=204)
def logout(
    request: Request,
    service: AuthDep,
    state: Annotated[AppState, Depends(get_state)],
    _: Annotated[Principal, Depends(require_human)],
) -> Response:
    saved = service.logout(request.cookies.get(SESSION_COOKIE))
    response = (
        Response(status_code=204)
        if saved
        else JSONResponse(
            error_body("unavailable", SIGNED_OUT_NOT_SAVED, {"reason": "signed_out_not_saved"}),
            status_code=503,
        )
    )
    response.delete_cookie(
        SESSION_COOKIE,
        path="/",
        httponly=True,
        samesite="lax",
        secure=cookie_secure(request, state.settings.cookie_secure),
    )
    return response


@router.get("/auth/me")
def me(
    principal: Annotated[Principal, Depends(require_user)],
    state: Annotated[AppState, Depends(get_state)],
) -> dict[str, object]:
    out = principal_out(principal, state.settings.default_theme)
    desktop = state.settings.jobs_status_file != Path()
    body = MeResponse(principal=out, desktop=True if desktop else None).dump()
    if principal.kind == "user":
        body["principal"]["activitySeenSeq"] = activity_seen.get_seen(state.db, principal.id)
        body["principal"]["isOwner"] = _owner(state, principal.id)
        body["principal"]["restricted"] = principal.restricted
    else:
        del body["principal"]["activitySeenSeq"]
        del body["principal"]["isOwner"]
        del body["principal"]["restricted"]
    return body


@router.patch("/auth/me")
def patch_me(
    body: PatchMeRequest,
    principal: Annotated[Principal, Depends(require_human)],
    service: AuthDep,
    state: Annotated[AppState, Depends(get_state)],
) -> dict[str, object]:
    user = service.update_own_profile(
        principal.id, theme=body.theme, display_name=body.display_name
    )
    if user is None:
        raise ApiError("not_found", "User not found")
    return MeResponse(principal=_user_out(user, state)).dump()


@router.post("/auth/password", status_code=204)
def change_password(
    body: PasswordChangeRequest,
    request: Request,
    principal: Annotated[Principal, Depends(require_human)],
    service: AuthDep,
    state: Annotated[AppState, Depends(get_state)],
) -> Response:
    """Every session is revoked (also copies of this cookie); the caller gets a fresh one."""
    cookie = request.cookies.get(SESSION_COOKIE)
    if not cookie:
        raise ApiError("unauthenticated", "Authentication required")
    _, token = service.change_own_password(
        principal.id,
        body.current,
        body.new,
        session_hash=token_hash(cookie),
        user_agent=request.headers.get("user-agent"),
    )
    response = Response(status_code=204)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_TTL_DAYS * 86400,
        httponly=True,
        samesite="lax",
        secure=cookie_secure(request, state.settings.cookie_secure),
        path="/",
    )
    return response
