"""CL-853 S2: the stored project access, read by a human admin in a session. S3: marking a person
restricted and converting them back (§2.4), each previewed first.

A human admin's own session only: an admin key, a terminal login and every agent are refused
(project access is managed from a session, §2.2). While the installation is unseeded the reads
answer the state and empty lists, and a marking or a conversion writes the restriction event
only."""

import sqlite3
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import StateDep
from crewhub_loops.api.stream import StreamLimiter
from crewhub_loops.auth.deps import Principal, require_admin, require_owner_session
from crewhub_loops.auth.role_counts import RoleCounts
from crewhub_loops.auth.service import SESSION_COOKIE, token_hash
from crewhub_loops.contracts.auth import (
    ConversionPreviewRequest,
    ConversionRequest,
    FirstFillingRequest,
    FirstFillingResponse,
    FirstVersionPreviewResponse,
    FirstVersionRequest,
    FirstVersionResponse,
    ProjectRolesResponse,
    RestrictionPreviewResponse,
    RestrictionRequest,
    RestrictionResultResponse,
    RoleChangePreviewRequest,
    RoleChangePreviewResponse,
    RoleChangeRequest,
    RoleChangeResponse,
    RoleContentsPreviewRequest,
    RoleContentsPreviewResponse,
    RoleContentsRequest,
    RoleContentsResponse,
    RoleContentsSaved,
    RolesSwitchRequest,
)
from crewhub_loops.db.reading import ReadTx
from crewhub_loops.domain import (
    first_version,
    project_access,
    project_access_seed,
    restriction,
    role_changes,
    role_contents_changes,
    roles_switch,
)
from crewhub_loops.domain.agent_access import is_owner
from crewhub_loops.domain.projects import get_project
from crewhub_loops.filling_copy import CopyBefore

MOUNT_ORDER = 617  # CL-853 S2: after the permission catalogue (615)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    # CL-853 S3: the operation, the state, the revision written per project and the counts
    restriction.MARK_AUDIT: {"operation", "state", "revisions", "ended", "assigned", "waitingOn"},
    restriction.CONVERT_AUDIT: {"operation", "state", "revisions", "granted"},
    # The owner fills in the roles of every project, once. Its operation id is the audit target.
    # `firstStart`: crewhub itself did, at the very first start of an empty database.
    project_access_seed.SEED_AUDIT: {"projects", "granted", "reason", "copy", "firstStart"},
    # The owner gives one project its first version. Its operation id is the audit target.
    first_version.AUDIT: {"projectSlug", "granted", "leftOut", "state"},
    # A role given or taken by hand: which one, where, the revision, and whether it was their own
    **{
        action: {"projectSlug", "role", "revision", "operation", "yourself", "state"}
        for action in (role_changes.GIVE_AUDIT, role_changes.TAKE_AUDIT)
    },
    # What roles contain and the status rules: which roles, whether the rules, the revision, and
    # whether something is left that nobody can do
    role_contents_changes.AUDIT: {
        "projectSlug",
        "roles",
        "rules",
        "revision",
        "operation",
        "nobody",
        "state",
    },  # fmt: skip
}
router = APIRouter(prefix="/api")


def require_admin_session(principal: Annotated[Principal, Depends(require_admin)]) -> Principal:
    """A human admin in their own browser session: not a key, not a terminal login."""
    if principal.via != "session":
        raise ApiError("forbidden", "A human admin's session only")
    return principal


_AdminSession = Annotated[Principal, Depends(require_admin_session)]
_OwnerSession = Annotated[Principal, Depends(require_owner_session)]


def _state_or_none(reader: ReadTx) -> str | None:
    """None, not an error: whether the roles are off is asked here too, also after Off."""
    try:
        return project_access.stored_state(reader)
    except sqlite3.Error:
        return None


def _counts(state: StateDep) -> RoleCounts | None:
    """The counter of the days on Log, when this server has one."""
    found = state.services.get("role_counts")
    return found if isinstance(found, RoleCounts) else None


@router.get("/access/state")
def access_state(admin: _AdminSession, state: StateDep, missing: bool = False) -> dict[str, object]:
    """The installation's access state, where the switch of the roles stands (null: that cannot be
    read), the restricted people and the newest restriction event. `?missing=true` adds the
    revision of the switch and what is missing before the roles can go on: a question of its own,
    because it looks at every project. Only the owner reads there which plugin is on where."""
    with state.db.reading() as reader:
        page: dict[str, object] = {}
        if missing:
            names = is_owner(reader, admin.id, state.settings.owner_user_id)
            page = roles_switch.shown(reader, _counts(state), names=names)
        return {
            **page,
            "state": _state_or_none(reader),
            "position": project_access.position_or_none(reader),
            "restricted": project_access.restricted_ids(reader),
            "lastRestrictionSeq": project_access.last_restriction_seq(reader),
        }


@router.post("/project-access/enforcing", dependencies=[Depends(require_admin)])
def roles_on(body: RolesSwitchRequest, owner: _OwnerSession, state: StateDep) -> dict[str, object]:
    """The owner puts the project roles on Log or turns them on, when nothing is missing."""
    revision = roles_switch.turn(
        state.db,
        state.bus,
        body.to,
        expected=body.revision,
        actor_id=owner.id,
        owner_user_id=state.settings.owner_user_id,
        counts=_counts(state),
        without_day=body.reason if body.without_whole_day else None,
    )
    return {"position": body.to, "revision": revision}


@router.post("/project-access/enforcing/off", dependencies=[Depends(require_admin)])
def roles_off(owner: _OwnerSession, state: StateDep) -> dict[str, object]:
    """The owner turns the project roles off. It asks nothing else (`roles_switch`)."""
    roles_switch.turn_off(
        state.db, state.bus, actor_id=owner.id, owner_user_id=state.settings.owner_user_id
    )
    return {"position": "off"}


@router.post("/access/first-filling", dependencies=[Depends(require_admin)])
def first_filling(
    body: FirstFillingRequest, request: Request, owner: _OwnerSession, state: StateDep
) -> dict[str, object]:
    """The owner gives every project the first version of its roles, all at once and one time, only
    when the comparison is still the one that they read. A copy of the database goes first."""
    copy = CopyBefore(Path(state.db.path), state.settings.state_dir / "backup")
    operation = project_access_seed.seed(
        state,
        owner,
        session=token_hash(request.cookies.get(SESSION_COOKIE, "")),
        reason=body.reason,
        expected_version=body.version,
        copy=copy,
    )
    assert copy.made is not None  # `seed` writes nothing without it
    return FirstFillingResponse(operation_id=operation, copy_name=copy.made.name).dump()


@router.get("/projects/{slug}/access")
def project_access_read(slug: str, _: _AdminSession, state: StateDep) -> dict[str, object]:
    """A project's access revisions (oldest first) and its live role rows."""
    with state.db.reading() as reader:
        project_id = str(get_project(reader, slug)["id"])
        current = project_access.stored_state(reader)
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


@router.get("/projects/{slug}/access/roles")
def project_roles(slug: str, admin: _AdminSession, state: StateDep) -> dict[str, object]:
    """Every account with its roles in the project, what can be given or taken, and the history."""
    with state.db.reading() as reader:
        found = role_changes.overview(
            reader, slug, actor=admin, owner_user_id=state.settings.owner_user_id
        )
    return ProjectRolesResponse.model_validate(found).dump()


@router.post("/projects/{slug}/access/first-version/preview", dependencies=[Depends(require_admin)])
def first_version_preview(slug: str, owner: _OwnerSession, state: StateDep) -> dict[str, object]:
    """The owner looks at the first version of the roles of a project that has none."""
    with state.db.reading() as reader:
        shown = first_version.preview(
            reader, slug, caller=owner, owner_user_id=state.settings.owner_user_id
        )
    return FirstVersionPreviewResponse.model_validate(shown.body).dump()


@router.post("/projects/{slug}/access/first-version", dependencies=[Depends(require_admin)])
def first_version_give(
    slug: str, body: FirstVersionRequest, request: Request, owner: _OwnerSession, state: StateDep
) -> dict[str, object]:
    """Write that first version, only when the preview is still what it was."""
    result = first_version.apply(
        state,
        slug,
        caller=owner,
        session=token_hash(request.cookies.get(SESSION_COOKIE, "")),
        reason=body.reason,
        expected_hash=body.hash,
    )
    return FirstVersionResponse.model_validate(result).dump()


@router.post("/projects/{slug}/access/{principal_id}/roles/preview")
def role_change_preview(
    slug: str,
    principal_id: str,
    body: RoleChangePreviewRequest,
    admin: _AdminSession,
    state: StateDep,
) -> dict[str, object]:
    """What giving or taking the role would change for this account, and the hash."""
    with state.db.reading() as reader:
        shown = role_changes.preview(
            reader,
            slug,
            principal_id,
            actor=admin,
            owner_user_id=state.settings.owner_user_id,
            change=body.change,
            role=body.role,
        )
    return RoleChangePreviewResponse.model_validate(shown).dump()


@router.post("/projects/{slug}/access/{principal_id}/roles")
def role_change(
    slug: str,
    principal_id: str,
    body: RoleChangeRequest,
    request: Request,
    admin: _AdminSession,
    state: StateDep,
) -> dict[str, object]:
    """Give or take the role, only when the preview is still what it was."""
    result = role_changes.apply(
        state.db,
        state.bus,
        slug,
        principal_id,
        actor=admin,
        session=token_hash(request.cookies.get(SESSION_COOKIE, "")),
        owner_user_id=state.settings.owner_user_id,
        change=body.change,
        role=body.role,
        expected_hash=body.hash,
    )
    return RoleChangeResponse.model_validate(result).dump()


def _wanted(body: RoleContentsPreviewRequest) -> role_contents_changes.Wanted:
    return role_contents_changes.Wanted(body.roles, body.rules, body.contents_revision)


@router.get("/projects/{slug}/access/contents")
def role_contents(slug: str, admin: _AdminSession, state: StateDep) -> dict[str, object]:
    """What every role contains in the project, and what every status change needs there."""
    with state.db.reading() as reader:
        found = role_contents_changes.overview(reader, slug, actor=admin)
    return RoleContentsResponse.model_validate(found).dump()


@router.post("/projects/{slug}/access/contents/preview")
def role_contents_preview(
    slug: str, body: RoleContentsPreviewRequest, admin: _AdminSession, state: StateDep
) -> dict[str, object]:
    """Who gains and who loses by new contents or rules, and the hash. Nothing is written."""
    shown = role_contents_changes.preview(
        state.db, slug, _wanted(body), actor=admin, owner_user_id=state.settings.owner_user_id
    )
    return RoleContentsPreviewResponse.model_validate(shown).dump()


@router.post("/projects/{slug}/access/contents")
def role_contents_save(
    slug: str, body: RoleContentsRequest, request: Request, admin: _AdminSession, state: StateDep
) -> dict[str, object]:
    """Save them, only when the preview is still what it was."""
    result = role_contents_changes.apply(
        state.db,
        state.bus,
        slug,
        _wanted(body),
        actor=admin,
        session=token_hash(request.cookies.get(SESSION_COOKIE, "")),
        owner_user_id=state.settings.owner_user_id,
        reason=body.reason,
        accept_nobody=body.accept_nobody,
        expected_hash=body.hash,
    )
    return RoleContentsSaved.model_validate(result).dump()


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
