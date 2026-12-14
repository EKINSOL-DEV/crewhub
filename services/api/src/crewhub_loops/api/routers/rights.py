"""Owner-managed agent rights; AG6 adds verified owner delegations for the lead."""

from typing import Any

from fastapi import APIRouter

from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import PrincipalDep
from crewhub_loops.contracts.agents import GrantRightRequest
from crewhub_loops.contracts.common import Response
from crewhub_loops.domain import rights

MOUNT_ORDER = 240  # CL-592.1: where create_app mounts this router (today's order)
AUDIT_DELEGATED = (  # CL-592.1: audit actions with the shared delegated-write evidence
    "rights.list",
)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    "rights.grant": {"projectId", "right", "rightId"},
    "rights.revoke": {"projectId", "right", "rightId"},
}
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "agent_administration": [
        ("POST", "/api/agent-rights"),
        ("POST", "/api/agent-rights/{right_id}/revoke"),
    ],
}
router = APIRouter(prefix="/api")


def _out(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "agentId": row["agent_id"],
        "projectId": row["project_id"],
        "right": row["right"],
        "grantedBy": row["granted_by"],
        "grantedAt": row["granted_at"],
        "revokedBy": row["revoked_by"],
        "revokedAt": row["revoked_at"],
    }


class RightResponse(Response):
    right: dict[str, Any]


class RightsResponse(Response):
    rights: list[dict[str, Any]]


@router.get("/agent-rights")
def list_rights(principal: PrincipalDep, state: StateDep) -> RightsResponse:
    return RightsResponse(
        rights=[
            _out(r)
            for r in rights.list_rights(
                state.db,
                actor_id=principal.id,
                owner_user_id=state.settings.owner_user_id,
                authorization=principal,
            )
        ]
    )


@router.post("/agent-rights", status_code=201)
def grant_right(body: GrantRightRequest, principal: PrincipalDep, state: StateDep) -> RightResponse:
    return RightResponse(
        right=_out(
            rights.grant_right(
                state.db,
                state.bus,
                actor_id=principal.id,
                owner_user_id=state.settings.owner_user_id,
                authorization=principal,
                agent_id=body.agent_id,
                project_id=body.project_id,
                right=body.right,
            )
        )
    )


@router.post("/agent-rights/{right_id}/revoke")
def revoke_right(right_id: str, principal: PrincipalDep, state: StateDep) -> RightResponse:
    return RightResponse(
        right=_out(
            rights.revoke_right(
                state.db,
                state.bus,
                right_id,
                actor_id=principal.id,
                owner_user_id=state.settings.owner_user_id,
                authorization=principal,
            )
        )
    )
