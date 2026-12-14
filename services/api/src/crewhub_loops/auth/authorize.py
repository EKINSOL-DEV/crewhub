"""AG6 admin scope: an allowlisted route and a live flag never replace a delegation."""

import re

from fastapi import Request

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal, PrincipalDep
from crewhub_loops.domain.agent_access import require_owner
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.features import require_owner_ready

# Reads of credentials, users, releases and sessions are deliberately absent. Exception (CL-235):
# `GET/POST /api/agents/<name>/keys`: key bookkeeping (never a digest) and registering one.
# `DELETE /api/agents/<name>` (CL-247): the route itself lets the lead remove only a plain lead.
# `GET /api/auth/me` (CL-268): one's own principal, nothing else. A person's shell holds only the
# lead's admin key (never its agent key) and asks who it is (`agent start --worker` checks that the
# caller is a lead); the builder key has had the same one read since CL-235. `PATCH /api/auth/me`
# stays out.
ADMIN_ROUTES = (
    (
        "GET",
        r"/api/(?:auth/me|agents(?:/export(?:/diff)?|/[^/]+/keys)?|features/global/[^/]+|lanes|agent-profiles|policy-overrides|claude-accounts|agent-rights|dm(?:/.*)?|projects(?:/.*)?)",
    ),
    (
        "POST",
        r"/api/(?:agents(?:/[^/]+/keys)?|agent-rights(?:/[^/]+/revoke)?|projects(?:/[^/]+/(?:labels|milestones|repos|archive|restore))?|labels|milestones/[^/]+/(?:move|archive|restore)|projects/[^/]+/repos/[^/]+/(?:retire|unretire)|dm/messages/[^/]+/reply)",
    ),
    (
        "PATCH",
        r"/api/(?:agents|projects|labels|milestones)/[^/]+(?:/(?:labels|repos)/[^/]+)?",
    ),
    (
        "PUT",
        r"/api/(?:agents/[^/]+/(?:projects/[^/]+|lane)|projects/[^/]+/(?:features|release-target)|claude-accounts/[0-9]+/check)",
    ),
    (
        "DELETE",
        r"/api/(?:labels/[^/]+|projects/[^/]+/labels/[^/]+|agents/[^/]+(?:/projects/[^/]+)?)",
    ),
)


def admin_route_allowed(method: str, path: str) -> bool:
    return any(method == verb and re.fullmatch(pattern, path) for verb, pattern in ADMIN_ROUTES)


def require_lead(reader: Reader, principal: Principal, owner_user_id: str) -> None:
    require_owner_ready(reader, owner_user_id)
    if principal.kind != "agent" or principal.via != "key" or principal.key_scope != "admin":
        raise ApiError("admin_scope_required", "The lead's admin scope is required", status=403)
    row = reader.query_one(
        "SELECT disabled, is_crewhub_lead FROM agents WHERE principal_id = ?", (principal.id,)
    )
    if row is None or row["disabled"] or not row["is_crewhub_lead"]:
        raise ApiError("owner_only", "Only the owner or crewhub lead may do this", status=403)

    if principal.key_fingerprint is not None and not reader.query_one(
        "SELECT 1 FROM agent_keys WHERE fingerprint = ? AND agent_id = ?"
        " AND scope = 'admin' AND revoked_at IS NULL",
        (principal.key_fingerprint, principal.id),
    ):
        raise ApiError("invalid_api_key", "Invalid API key", status=403)


def require_owner_or_lead(reader: Reader, principal: Principal, owner_user_id: str) -> None:
    require_owner_ready(reader, owner_user_id)
    if principal.is_human:
        require_owner(reader, principal.id, owner_user_id)
    else:
        require_lead(reader, principal, owner_user_id)


def require_admin_or_lead(principal: "PrincipalDep", request: "Request") -> Principal:
    if principal.is_admin:
        return principal
    if principal.kind != "agent" or principal.key_scope != "admin":
        raise ApiError("forbidden", "Admin only")
    state = request.app.state.chl
    require_lead(state.db, principal, state.settings.owner_user_id)
    return principal
