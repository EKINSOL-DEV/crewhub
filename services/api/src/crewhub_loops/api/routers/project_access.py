"""CL-853 S2: the stored project access, read by a human admin in a session. Nothing writes.

A human admin's own session only: an admin key, a terminal login and every agent are refused
(project access is managed from a session, §2.2). While the installation is unseeded (every
installation at S2) the answers are the state and empty lists."""

from typing import Annotated

from fastapi import APIRouter, Depends

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_admin
from crewhub_loops.domain import project_access
from crewhub_loops.domain.projects import get_project

MOUNT_ORDER = 617  # CL-853 S2: after the permission catalogue (615)
router = APIRouter(prefix="/api")


def require_admin_session(principal: Annotated[Principal, Depends(require_admin)]) -> Principal:
    """A human admin in their own browser session: not a key, not a terminal login."""
    if principal.via != "session":
        raise ApiError("forbidden", "A human admin's session only")
    return principal


_AdminSession = Annotated[Principal, Depends(require_admin_session)]


@router.get("/access/state")
def access_state(_: _AdminSession, state: StateDep) -> dict[str, object]:
    """The installation's access state, the restricted people and the newest restriction event."""
    return {
        "state": project_access.access_state(state.db),
        "restricted": project_access.restricted_ids(state.db),
        "lastRestrictionSeq": project_access.last_restriction_seq(state.db),
    }


@router.get("/projects/{slug}/access")
def project_access_read(slug: str, _: _AdminSession, state: StateDep) -> dict[str, object]:
    """A project's access revisions (oldest first) and its live role rows."""
    project = get_project(state.db, slug)
    project_id = str(project["id"])
    return {
        "state": project_access.access_state(state.db),
        "revisions": [
            {
                "revision": r.revision,
                "operationId": r.operation_id,
                "planKind": r.plan_kind,
                "savedBy": r.saved_by,
                "savedAt": r.saved_at,
                "note": r.note,
            }
            for r in project_access.revisions(state.db, project_id)
        ],
        "roles": [
            {
                "principalId": r.principal_id,
                "role": r.role,
                "source": r.source,
                "fromRevision": r.from_rev,
            }
            for r in project_access.live_roles(state.db, project_id)
        ],
    }
