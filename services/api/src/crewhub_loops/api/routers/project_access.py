"""CL-853 S2: the stored project access, read by a human admin in a session. S3: marking a person
restricted and converting them back (§2.4), each previewed first.

A human admin's own session only: an admin key, a terminal login and every agent are refused
(project access is managed from a session, §2.2). While the installation is unseeded the reads
answer the state and empty lists, and a marking or a conversion writes the restriction event
only."""

from typing import Annotated

from fastapi import APIRouter, Depends

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import StateDep
from crewhub_loops.api.stream import StreamLimiter
from crewhub_loops.auth.deps import Principal, require_admin
from crewhub_loops.contracts.auth import (
    ConversionPreviewRequest,
    ConversionRequest,
    RestrictionPreviewResponse,
    RestrictionRequest,
    RestrictionResultResponse,
)
from crewhub_loops.domain import project_access, project_access_seed, restriction
from crewhub_loops.domain.projects import get_project

MOUNT_ORDER = 617  # CL-853 S2: after the permission catalogue (615)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    # CL-853 S3: the operation, the state, the revision written per project and the counts
    restriction.MARK_AUDIT: {"operation", "state", "revisions", "ended", "assigned", "waitingOn"},
    restriction.CONVERT_AUDIT: {"operation", "state", "revisions", "granted"},
    # Internal initialization only. Its operation id is the audit target.
    project_access_seed.SEED_AUDIT: {"projects", "granted"},
}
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
    with state.db.reading() as reader:
        return {
            "state": project_access.access_state(reader),
            "restricted": project_access.restricted_ids(reader),
            "lastRestrictionSeq": project_access.last_restriction_seq(reader),
        }


@router.get("/projects/{slug}/access")
def project_access_read(slug: str, _: _AdminSession, state: StateDep) -> dict[str, object]:
    """A project's access revisions (oldest first) and its live role rows."""
    with state.db.reading() as reader:
        project_id = str(get_project(reader, slug)["id"])
        current = project_access.access_state(reader)
        revisions = project_access.revisions(reader, project_id)
        roles = project_access.live_roles(reader, project_id)
    return {
        "state": current,
        "revisions": [
            {
                "revision": r.revision,
                "operationId": r.operation_id,
                "planKind": r.plan_kind,
                "savedBy": r.saved_by,
                "savedAt": r.saved_at,
                "note": r.note,
            }
            for r in revisions
        ],
        "roles": [
            {
                "principalId": r.principal_id,
                "role": r.role,
                "source": r.source,
                "fromRevision": r.from_rev,
            }
            for r in roles
        ],
    }


def _grants(body: ConversionPreviewRequest) -> list[restriction.Grant]:
    return [restriction.Grant(r.project, r.role) for r in body.roles]


@router.post("/users/{user_id}/restriction/preview")
def restriction_preview(user_id: str, admin: _AdminSession, state: StateDep) -> dict[str, object]:
    """What marking the person restricted would do, and the hash its confirmation carries."""
    with state.db.reading() as reader:
        preview = restriction.preview_marking(
            reader, user_id, admin.id, state.settings.owner_user_id
        )
    return RestrictionPreviewResponse.model_validate(preview).dump()


@router.post("/users/{user_id}/restriction")
def restriction_mark(
    user_id: str, body: RestrictionRequest, admin: _AdminSession, state: StateDep
) -> dict[str, object]:
    """Mark the person restricted (one transaction); their open streams end at the commit."""
    limiter = state.services.setdefault("streams", StreamLimiter())
    result = restriction.mark(
        state.db,
        state.bus,
        user_id,
        actor_id=admin.id,
        owner_user_id=state.settings.owner_user_id,
        expected_hash=body.hash,
        after_commit=lambda: limiter.kick(user_id),
    )
    return RestrictionResultResponse.model_validate(result).dump()


@router.post("/users/{user_id}/conversion/preview")
def conversion_preview(
    user_id: str, body: ConversionPreviewRequest, admin: _AdminSession, state: StateDep
) -> dict[str, object]:
    """What converting the person back would do in every project, and the hash."""
    grants = _grants(body)
    with state.db.reading() as reader:
        preview = restriction.preview_conversion(
            reader, user_id, admin.id, state.settings.owner_user_id, grants
        )
    return RestrictionPreviewResponse.model_validate(preview).dump()


@router.post("/users/{user_id}/conversion")
def conversion(
    user_id: str, body: ConversionRequest, admin: _AdminSession, state: StateDep
) -> dict[str, object]:
    """Convert the person back to an ordinary person (one transaction)."""
    result = restriction.convert(
        state.db,
        state.bus,
        user_id,
        actor_id=admin.id,
        owner_user_id=state.settings.owner_user_id,
        grants=_grants(body),
        expected_hash=body.hash,
    )
    return RestrictionResultResponse.model_validate(result).dump()
