"""Users (admin) and the principal picker list (PLAN §2)."""

from typing import Annotated

from fastapi import APIRouter, Depends

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.auth import AuthDep
from crewhub_loops.api.state import AppState, get_state
from crewhub_loops.auth.deps import Principal, require_admin, require_user
from crewhub_loops.auth.service import Acting
from crewhub_loops.auth.store import UserRow
from crewhub_loops.contracts.auth import (
    CreateUserRequest,
    PatchUserRequest,
    PrincipalsResponse,
    UserOut,
    UserResponse,
    UsersResponse,
)
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.project_access import is_restricted, restricted_ids

MOUNT_ORDER = 210  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    # CL-91: every change of a person's account. Field NAMES and the role/enabled before and after,
    # never a password
    "users.create": {"role", "via", "restricted"},  # CL-853 S3: `restricted` when created so
    "users.update": {"after", "before", "changed", "via"},
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "viewer_read": [
        ("GET", "/api/principals"),
    ],
}
router = APIRouter(prefix="/api")

Admin = Annotated[Principal, Depends(require_admin)]


def user_out(user: UserRow, db: Reader, restricted: bool | None = None) -> UserOut:
    """`restricted`: already known (the list reads every restricted id in one query)."""
    return UserOut(
        id=user.id,
        display_name=user.display_name,
        role=user.role,  # type: ignore[arg-type]
        disabled=user.disabled,
        has_password=user.has_password,
        restricted=is_restricted(db, user.id) if restricted is None else restricted,  # CL-853 S3
    )


@router.get("/users")
def list_users(
    _: Admin, service: AuthDep, state: Annotated[AppState, Depends(get_state)]
) -> dict[str, object]:
    users = service.store.list_users()
    restricted = set(restricted_ids(state.db))
    return UsersResponse(users=[user_out(u, state.db, u.id in restricted) for u in users]).dump()


@router.post("/users", status_code=201)
def create_user(
    body: CreateUserRequest,
    admin: Admin,
    service: AuthDep,
    state: Annotated[AppState, Depends(get_state)],
) -> dict[str, object]:
    # CL-91: an admin creates members; creating an admin is the owner's (checked in the write
    # transaction)
    acting = Acting(admin.id, state.settings.owner_user_id)
    if body.restricted and (admin.via != "session" or body.role != "member"):
        # CL-853 S3 (§2.4): a restricted person is a member, made by a human admin in a session
        raise ApiError(
            "forbidden", "A restricted person is a member, created from an admin's session"
        )
    user = service.create_user(
        body.id, body.display_name, body.role, acting=acting, restricted=body.restricted
    )
    return UserResponse(user=user_out(user, state.db)).dump()


@router.patch("/users/{user_id}")
def patch_user(
    user_id: str,
    body: PatchUserRequest,
    admin: Admin,
    service: AuthDep,
    state: Annotated[AppState, Depends(get_state)],
) -> dict[str, object]:
    # CL-91: the owner's account and every admin are the owner's to change; an admin manages members
    # (docs/users.md; the rules are in domain/user_access.py and run inside the write transaction)
    user = service.update_user(
        user_id,
        display_name=body.display_name,
        role=body.role,
        disabled=body.disabled,
        password=body.password,
        acting=Acting(admin.id, state.settings.owner_user_id),
    )
    return UserResponse(user=user_out(user, state.db)).dump()


@router.get("/principals")
def list_principals(
    _: Annotated[Principal, Depends(require_user)],
    state: Annotated[AppState, Depends(get_state)],
) -> dict[str, object]:
    """Users and agents that can be assigned or mentioned (not disabled, never `system`)."""
    rows = state.db.query(
        "SELECT p.id, p.kind, p.display_name FROM principals p"
        " LEFT JOIN users u ON u.principal_id = p.id"
        " LEFT JOIN agents a ON a.principal_id = p.id"
        " WHERE p.kind IN ('user', 'agent') AND COALESCE(u.disabled, a.disabled, 0) = 0"
        " ORDER BY p.kind DESC, p.display_name"
    )
    return PrincipalsResponse.model_validate(
        {
            "principals": [
                {"id": r["id"], "kind": r["kind"], "displayName": r["display_name"]} for r in rows
            ]
        }
    ).dump()
