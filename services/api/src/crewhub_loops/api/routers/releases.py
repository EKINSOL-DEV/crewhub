"""Releases (CL-21): create, list, read, edit, delete, publish request, publish, tag, app note."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response

from crewhub_loops.api.bodies import sanitize_body
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.serializers_releases import release_out, release_summaries
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, PrincipalDep, require_human, require_user
from crewhub_loops.auth.write_boundary import write_boundary
from crewhub_loops.contracts.releases import (
    AppNoteRequest,
    CreateReleaseRequest,
    PatchReleaseRequest,
    PublishReleaseRequest,
    PublishRequestRequest,
    ReleaseResponse,
    ReleasesResponse,
    TagReleaseRequest,
    WhatsNewRelease,
    WhatsNewResponse,
)
from crewhub_loops.domain import release_actions as actions
from crewhub_loops.domain import releases as releases_service
from crewhub_loops.domain import table_sort
from crewhub_loops.richtext.profiles import BODY_KINDS
from crewhub_loops.richtext.sanitize import (
    Sanitized,
)

MOUNT_ORDER = 340  # CL-592.1: where create_app mounts this router (today's order)
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "viewer_read": [
        ("GET", "/api/projects/{slug}/releases"),
    ],
}
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    # CL-955: an admin has the report written that was given up (target: the release)
    "releases.report.write": {"report", "number"},
}
router = APIRouter(prefix="/api", dependencies=[Depends(write_boundary)])


@router.post("/projects/{slug}/releases", status_code=201)
def create_release(
    slug: str,
    body: CreateReleaseRequest,
    principal: Annotated[Principal, Depends(require_human)],
    state: StateDep,
) -> ReleaseResponse:
    """A person makes a draft of the Done tickets they saw; the project lead gets the delivery."""
    row = releases_service.create_release(
        state.db,
        state.bus,
        slug,
        actor_id=principal.id,
        snapshot=[(t.id, t.version) for t in body.tickets],
        title=body.title,
        version=body.version,
        public_url=state.public_url(),
    )
    return ReleaseResponse(release=release_out(state.db, row))


@router.get("/projects/{slug}/releases", dependencies=[Depends(require_user)])
def list_releases(
    slug: str,
    state: StateDep,
    release_state: Annotated[
        str | None, Query(alias="state", pattern="^(draft|published)$")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: str | None = None,
    sort: Annotated[
        Literal["release", "title", "tickets", "published", "tag"] | None, Query()
    ] = None,
    direction: Annotated[table_sort.SortDir, Query(alias="dir")] = "asc",
) -> ReleasesResponse:
    rows, next_cursor = releases_service.list_releases(
        state.db,
        slug,
        state=release_state,
        limit=limit,
        cursor=cursor,
        sort=table_sort.make_sort(sort, direction),
    )
    return ReleasesResponse(releases=release_summaries(state.db, rows), next_cursor=next_cursor)


@router.get("/releases/{release_id}", dependencies=[Depends(require_user)])
def get_release(release_id: str, state: StateDep) -> ReleaseResponse:
    """A tombstone resolves too (`deletedAt` set)."""
    return ReleaseResponse(
        release=release_out(state.db, releases_service.get_active_release(state.db, release_id))
    )


@router.delete("/releases/{release_id}", status_code=204)
def delete_release(
    release_id: str,
    revision: Annotated[int, Query(ge=1)],
    principal: Annotated[Principal, Depends(require_human)],
    state: StateDep,
) -> Response:
    """A person deletes a draft; an admin tombstones a published release."""
    releases_service.delete_release(
        state.db,
        state.bus,
        release_id,
        actor_id=principal.id,
        is_admin=principal.is_admin,
        revision=revision,
    )
    return Response(status_code=204)


def require_human_or_lead(principal: PrincipalDep) -> Principal:
    """The door of the edit, publish, tag and app-note routes: a person or a lead agent. Which
    lead (the release's requested lead, the project's lead) is decided in the domain."""
    if not principal.is_human and principal.agent_role != "lead":
        raise ApiError("forbidden", "Only a person or a lead agent can do this")
    return principal


LeadOrHuman = Annotated[Principal, Depends(require_human_or_lead)]


# Release notes are short: the stored envelope is at most 64 KiB (`ticket` allows 256 KiB), for
# JSON and Markdown alike (`sanitize_body` with `recheck_stored`). The bytes are the storage
# serializer's.
NOTES_KIND = BODY_KINDS["release_notes"]


def _notes(body: PatchReleaseRequest) -> Sanitized | None:
    """The sanitised notes of a PATCH, or `None` when it carries none."""
    return sanitize_body(NOTES_KIND, body.body, body.body_markdown, recheck_stored=True)


@router.patch("/releases/{release_id}")
def patch_release(
    release_id: str, body: PatchReleaseRequest, principal: LeadOrHuman, state: StateDep
) -> ReleaseResponse:
    """Title, version and notes (a person in any state, the requested lead on a draft), the members
    (a person, draft, not tagged) and the requested lead (an admin, draft)."""
    if not body.model_fields_set - {"revision"}:
        raise ApiError("validation_error", "Nothing to change", {"field": "title"})
    notes = _notes(body)
    row = actions.patch_release(
        state.db,
        state.bus,
        release_id,
        actor_id=principal.id,
        is_admin=principal.is_admin,
        revision=body.revision,
        public_url=state.public_url(),
        title=body.title,
        version=body.version,
        version_set="version" in body.model_fields_set,
        notes=notes,
        ticket_ids=body.ticket_ids,
        lead_id=body.requested_lead_id,
    )
    return ReleaseResponse(release=release_out(state.db, row))


@router.post("/releases/{release_id}/publish-request")
def request_publish(
    release_id: str,
    body: PublishRequestRequest,
    principal: Annotated[Principal, Depends(require_human)],
    state: StateDep,
) -> ReleaseResponse:
    """A person asks the requested lead to publish. Repeating it changes nothing."""
    row = actions.request_publish(
        state.db,
        state.bus,
        release_id,
        actor_id=principal.id,
        revision=body.revision,
    )
    return ReleaseResponse(release=release_out(state.db, row))


@router.delete("/releases/{release_id}/publish-request")
def withdraw_publish_request(
    release_id: str,
    revision: Annotated[int, Query(ge=1)],
    principal: Annotated[Principal, Depends(require_human)],
    state: StateDep,
) -> ReleaseResponse:
    row = actions.withdraw_publish_request(
        state.db, state.bus, release_id, actor_id=principal.id, revision=revision
    )
    return ReleaseResponse(release=release_out(state.db, row))


@router.post("/releases/{release_id}/publish")
def publish_release(
    release_id: str, body: PublishReleaseRequest, principal: LeadOrHuman, state: StateDep
) -> ReleaseResponse:
    """The requested lead, while a publish request is open; or an admin with `force`."""
    row = actions.publish_release(
        state.db,
        state.bus,
        release_id,
        actor_id=principal.id,
        is_admin=principal.is_admin,
        revision=body.revision,
        force=body.force,
        target=state.services.get("report_input"),  # CL-859: None while reports are not compared
    )
    return ReleaseResponse(release=release_out(state.db, row))


@router.post("/releases/{release_id}/tag")
def tag_release(
    release_id: str, body: TagReleaseRequest, principal: LeadOrHuman, state: StateDep
) -> ReleaseResponse:
    """Record the tag the project lead made on GitHub (an admin at any time)."""
    row = actions.record_tag(
        state.db,
        state.bus,
        release_id,
        actor_id=principal.id,
        is_admin=principal.is_admin,
        revision=body.revision,
        url=body.url,
        sha=body.sha,
    )
    return ReleaseResponse(release=release_out(state.db, row))


@router.post("/releases/{release_id}/app-note")
def app_note(
    release_id: str, body: AppNoteRequest, principal: LeadOrHuman, state: StateDep
) -> ReleaseResponse:
    row = actions.record_app_note(
        state.db,
        state.bus,
        release_id,
        actor_id=principal.id,
        is_admin=principal.is_admin,
        revision=body.revision,
        url=body.url,
        skipped=body.skipped,
    )
    return ReleaseResponse(release=release_out(state.db, row))


@router.post("/releases/{release_id}/report")
def write_given_up_report(
    release_id: str,
    principal: Annotated[Principal, Depends(require_human)],
    state: StateDep,
) -> ReleaseResponse:
    """CL-955: an admin's own browser session only. The report of this release, which was given up,
    is written with the date of its publication. A release that has a report changes nothing."""
    row = actions.write_given_up_report(
        state.db,
        state.bus,
        release_id,
        principal=principal,
        target=state.services.get("report_input"),
    )
    return ReleaseResponse(release=release_out(state.db, row))


@router.get("/whats-new", dependencies=[Depends(require_human)])
def whats_new(state: StateDep, limit: Annotated[int, Query(ge=1, le=10)] = 5) -> WhatsNewResponse:
    """Published releases of the projects whose app note is `crewhub` (for a later page)."""
    rows = actions.whats_new(state.db, limit)
    envelopes = {str(r["id"]): release_out(state.db, r).body_markdown for r in rows}
    return WhatsNewResponse(
        releases=[
            WhatsNewRelease(**s.model_dump(), body_markdown=envelopes[s.id])
            for s in release_summaries(state.db, rows)
        ]
    )
