"""Who may write in Agents Management, decided in the domain (CL-41, PLAN-crewhub-loops-agents §5,
§8 "One check"): the routes call these inside the transaction of the write, so the answer is about
the rows as they are at that moment, not about a session that was opened earlier.

AG2 knows two writers: the owner (O) and a human admin (A). The crewhub lead (L) writes only with a
delegation bound to the action; delegations arrive with AG6, so until then an agent is refused here
whatever key it holds.
"""

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain.agent_validation import owner_problem
from crewhub_loops.domain.common import Reader


def is_human_admin(reader: Reader, actor_id: str) -> bool:
    row = reader.query_one(
        "SELECT u.role, u.disabled FROM users u JOIN principals p ON p.id = u.principal_id"
        " WHERE u.principal_id = ? AND p.kind = 'user'",
        (actor_id,),
    )
    return row is not None and row["role"] == "admin" and not row["disabled"]


def require_human_admin(reader: Reader, actor_id: str) -> None:
    """A: an enabled person with the role admin. 403 `forbidden` otherwise."""
    if not is_human_admin(reader, actor_id):
        raise ApiError("forbidden", "Admin only")


def is_owner(reader: Reader, actor_id: str, owner_user_id: str) -> bool:
    """O without the error: the one person of `CHL_OWNER_USER_ID`, an enabled admin, while the owner
    row itself is sound. `require_owner` and the `isOwner` of `GET /api/auth/me` both ask this."""
    return (
        is_human_admin(reader, actor_id)
        and actor_id == owner_user_id
        and owner_problem(reader, owner_user_id) is None
    )


def require_owner(reader: Reader, actor_id: str, owner_user_id: str) -> None:
    """O: the one person of `CHL_OWNER_USER_ID`, and only while that person is an enabled admin.
    Another admin is 403 `owner_only`."""
    require_human_admin(reader, actor_id)
    if not is_owner(reader, actor_id, owner_user_id):
        raise ApiError("owner_only", "Only the owner may do this")
