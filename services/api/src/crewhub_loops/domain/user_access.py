"""CL-91: who may change which account. One rule set for the users API, enforced INSIDE the
store's write transaction (the row is read under the write lock), so a concurrent demotion of the
actor cannot race the check.

The owner is the one person of `CHL_OWNER_USER_ID` (an enabled admin). An ordinary admin manages
MEMBERS only.

Owner-only (403 `owner_only` for every other admin):
  - any change to the owner's own account (password, role, enabled, name) by someone else;
  - creating an admin, promoting anyone to admin;
  - demoting, disabling or re-enabling an admin, resetting another admin's password (the same
    takeover).
An admin may still change their OWN password and display name. Nobody demotes or disables the
owner: not another admin (owner-only above) and not the owner themselves (409 `owner_protected`:
the installation would have no owner and every owner-only rule would stop working; the host CLI
`crewhub-users` is the recovery path).
"""

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.store import UserRow
from crewhub_loops.domain.agent_access import is_human_admin, is_owner
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.project_access import is_restricted


def _owner_only() -> ApiError:
    return ApiError("owner_only", "Only the owner may do this")


def authorize_create(
    reader: Reader, actor_id: str, owner_user_id: str, user_id: str, role: str
) -> None:
    """A new account. An admin may create members; creating an admin is the owner's. The owner's own
    id is never created through the API (an empty owner row is not for a member to squat on)."""
    if not is_human_admin(reader, actor_id):
        raise ApiError("forbidden", "Admin only")
    if user_id == owner_user_id:
        raise _owner_only()
    if role == "admin" and not is_owner(reader, actor_id, owner_user_id):
        raise _owner_only()


def authorize_update(
    reader: Reader,
    actor_id: str,
    owner_user_id: str,
    target: UserRow,
    *,
    role: str | None,
    disabled: bool | None,
    password: bool = False,
) -> None:
    """A change to an existing account. `role`/`disabled` are the requested values (None: not
    touched); a password or a display name is a change like any other, it needs no extra
    arguments."""
    if not is_human_admin(reader, actor_id):
        raise ApiError("forbidden", "Admin only")
    owner = is_owner(reader, actor_id, owner_user_id)
    if password and target.id == actor_id:
        # an account's own password changes through POST /api/auth/password, which asks for the
        # current one: a copied session cookie must not be enough to set a new password and lock
        # the real person out
        raise ApiError(
            "validation_error", "Change your own password through POST /api/auth/password"
        )
    if target.id == owner_user_id:
        if not owner:
            raise _owner_only()  # the owner's account is the owner's, for every change
        if (role is not None and role != "admin") or disabled:
            raise ApiError("owner_protected", "The owner cannot be demoted or disabled", status=409)
        return
    if target.role == "admin":
        # another admin, or an ordinary admin's own account: only the owner changes an admin,
        # except the admin's own password and display name
        if not owner and not (target.id == actor_id and role is None and disabled is None):
            raise _owner_only()
        return
    if role == "admin" and is_restricted(reader, target.id):
        # CL-853 S3 (§2.4): a restricted person is never made an admin; conversion is the only way
        # out (the database refuses it too, migration 117)
        raise ApiError(
            "convert_first",
            "Convert this person first: a restricted person is no admin",
            status=409,
        )
    if role == "admin" and not owner:
        raise _owner_only()  # a promotion
