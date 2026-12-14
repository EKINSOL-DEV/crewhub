"""The owner's terminal login (CL-246 + CL-269; design: the CL-246 + CL-269 design note, v3).

    POST /api/cli-logins/codes          O  the owner (a session, the password) makes a code
    GET  /api/cli-logins                O  the logins and their state
    POST /api/cli-logins/{id}/revoke    O  end one login
    POST /api/cli-logins/revoke-all     O  end every login and burn every open code
    POST /api/cli-logins/redeem         -  a terminal types the code: the only unauthenticated step
    GET  /api/cli-logins/me             L  a login asks who it is (a route of PAIRING_ROUTES)

`O` = the owner's own browser session: `via == "session"`, an enabled admin who is THE owner, and
(for a write) a trusted `Origin` that must be PRESENT. A login (`L`) is not a person and not an
agent and opens nothing else.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from starlette.concurrency import run_in_threadpool

from crewhub_loops.api.body_cap import parse_capped
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import (
    Principal,
    PrincipalDep,
    auth_service,
    require_pairing,
)
from crewhub_loops.auth.service import SESSION_COOKIE, AuthService, token_hash
from crewhub_loops.contracts.cli_logins import (
    CodeRequest,
    CodeResponse,
    LoginMeResponse,
    LoginOut,
    LoginsResponse,
    RedeemRequest,
    RedeemResponse,
    RevokedResponse,
)
from crewhub_loops.domain.agent_validation import owner_problem
from crewhub_loops.settings import normalise_origin

MOUNT_ORDER = 120  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    # CL-246 + CL-269: the owner's terminal login. Ids only (a code, a login); the label and the
    # digests stay in the immutable rows. `outcome` says how it went.
    "cli_login.code_created": {"codeId", "count", "loginId"},
    "cli_login.code_failed": {"codeId", "count", "loginId"},
    "cli_login.ended": {"codeId", "count", "loginId"},
    "cli_login.redeemed": {"codeId", "count", "loginId"},
    "cli_login.revoked": {"codeId", "count", "loginId"},
}
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "agent_administration": [
        ("POST", "/api/cli-logins/codes"),
        ("POST", "/api/cli-logins/revoke-all"),
        ("POST", "/api/cli-logins/{login_id}/revoke"),
    ],
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "public_never_resolved": [
        # CL-246: the terminal types the code the owner made in Settings; the code IS
        # the proof
        ("POST", "/api/cli-logins/redeem"),
    ],
    "pairing": [
        ("GET", "/api/cli-logins/me"),
        ("POST", "/api/cli-logins/me/revoke"),
    ],
}
router = APIRouter(prefix="/api")
MAX_REDEEM_BODY_BYTES = 512  # a code and a terminal name: nothing more


def _service(request: Request) -> AuthService:
    service = auth_service(request)
    if service is None:
        raise ApiError("unauthenticated", "Authentication required")
    return service


def owner_session(principal: PrincipalDep, state: StateDep) -> Principal:
    """The owner's own browser session; a key (agent, host or login) is refused."""
    if (
        principal.kind != "user"
        or principal.via != "session"
        or not principal.is_admin
        or principal.id != state.settings.owner_user_id
        or owner_problem(state.db, principal.id) == "reserved"  # CL-752: only the new reason
    ):
        raise ApiError("owner_only", "Only the signed-in owner may do this", status=403)
    return principal


def owner_session_with_origin(
    request: Request, principal: Annotated[Principal, Depends(owner_session)], state: StateDep
) -> Principal:
    """A write also needs a trusted Origin that is PRESENT (the global guard lets an absent one
    pass, which is right for curl and wrong for a request that stands for a click)."""
    origin = request.headers.get("origin")
    trusted = {normalise_origin(o) for o in state.settings.allowed_origins}
    if origin is None or origin.strip().rstrip("/") not in trusted:
        raise ApiError("origin_required", "This must come from the web app", status=403)
    return principal


OwnerRead = Annotated[Principal, Depends(owner_session)]
OwnerWrite = Annotated[Principal, Depends(owner_session_with_origin)]


@router.post("/cli-logins/codes", status_code=201)
def make_code(
    body: CodeRequest, request: Request, owner: OwnerWrite, state: StateDep
) -> CodeResponse:
    cookie = request.cookies.get(SESSION_COOKIE)
    if not cookie:
        raise ApiError("owner_only", "Only the signed-in owner may do this", status=403)
    service = _service(request)
    session_hash = token_hash(cookie)
    cred_version = service.confirm_own_password(owner.id, body.password, session_hash=session_hash)
    code_id, code, expires = service.cli_logins.create_code(
        owner.id, session_hash, state.settings.owner_user_id, cred_version=cred_version
    )
    return CodeResponse(code_id=code_id, code=code, expires_at=expires)


@router.post("/cli-logins/redeem", status_code=201)
async def redeem(request: Request, state: StateDep) -> RedeemResponse:
    """The only unauthenticated step: the body is capped BEFORE it is parsed, like the login's."""
    body = await parse_capped(request, RedeemRequest, MAX_REDEEM_BODY_BYTES)
    login_id, token, expires = await run_in_threadpool(
        _service(request).cli_logins.redeem, body.code, body.label, state.settings.owner_user_id
    )
    return RedeemResponse(login_id=login_id, token=token, expires_at=expires)


@router.get("/cli-logins")
def list_logins(owner: OwnerRead, request: Request) -> LoginsResponse:
    rows = _service(request).cli_logins.list_logins(owner.id)
    return LoginsResponse(logins=[LoginOut.model_validate(r) for r in rows])


@router.post("/cli-logins/me/revoke", status_code=204)
def end_me(login: Annotated[Principal, Depends(require_pairing)], state: StateDep) -> Response:
    """`crewhub logout`: the terminal ends its OWN login. It can only end, never extend."""
    from crewhub_loops.domain import owner_requests

    owner_requests.end_login(state.db, login)
    return Response(status_code=204)


@router.post("/cli-logins/revoke-all")
def revoke_all(owner: OwnerWrite, request: Request) -> RevokedResponse:
    return RevokedResponse(revoked=_service(request).cli_logins.revoke_all(owner.id))


@router.post("/cli-logins/{login_id}/revoke", status_code=204)
def revoke(login_id: str, owner: OwnerWrite, request: Request) -> Response:
    if not _service(request).cli_logins.revoke(owner.id, login_id):
        raise ApiError("not_found", "No such live login")
    return Response(status_code=204)


@router.get("/cli-logins/me")
def me(login: Annotated[Principal, Depends(require_pairing)]) -> LoginMeResponse:
    """Who the login is: its id and label, and when it ends. Nothing about the owner."""
    return LoginMeResponse(
        login_id=login.id, label=login.display_name, expires_at=login.login_expires_at or ""
    )
