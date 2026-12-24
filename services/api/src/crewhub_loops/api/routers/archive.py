"""Archive: preview, archive all Done, single archive/unarchive, the Archive list (CL-21)."""

import re
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AwareDatetime

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.tickets import FilterDep
from crewhub_loops.api.serializers import TicketBatch, ticket_detail
from crewhub_loops.api.shows_outside import written
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, PrincipalDep, require_human, require_user
from crewhub_loops.auth.write_boundary import write_boundary
from crewhub_loops.contracts.tickets import (
    ArchiveDoneRequest,
    ArchiveDoneResponse,
    ArchivePreviewResponse,
    ArchivePreviewTicket,
    ArchiveResponse,
    ArchiveTicketRequest,
    TicketResponse,
)
from crewhub_loops.domain import archive as archive_service
from crewhub_loops.domain import table_sort

MOUNT_ORDER = 330  # CL-592.1: where create_app mounts this router (today's order)
router = APIRouter(prefix="/api", dependencies=[Depends(write_boundary)])

_RELEASE_FILTER = re.compile(r"^(none|rl_[0-9A-Z]{12})$")


@router.get("/projects/{slug}/archive-preview", dependencies=[Depends(require_user)])
def archive_preview(
    slug: str,
    state: StateDep,
    for_release: Annotated[bool, Query(alias="forRelease")] = False,
) -> ArchivePreviewResponse:
    """Every Done, unarchived ticket of the project (filters ignored, the 30-day window too).
    `forRelease=true`: the tickets a release can take (no release carrier, whatever its state)."""
    preview = archive_service.archive_preview(state.db, slug, for_release=for_release)
    return ArchivePreviewResponse(
        tickets=[
            ArchivePreviewTicket(
                id=r["id"],
                key=r["key"],
                title=r["title"],
                version=r["version"],
                closed_at=r["closed_at"],
                older_than_window=str(r["id"]) in preview.older_ids,
            )
            for r in preview.rows
        ],
        count=preview.count,
        older_count=preview.older_count,
    )


@router.post("/projects/{slug}/archive-done")
def archive_done(
    slug: str,
    body: ArchiveDoneRequest,
    principal: Annotated[Principal, Depends(require_human)],
    state: StateDep,
) -> ArchiveDoneResponse:
    archived, batch_id = archive_service.archive_done(
        state.db,
        state.bus,
        slug,
        actor_id=principal.id,
        snapshot=[(t.id, t.version) for t in body.tickets],
    )
    return ArchiveDoneResponse(archived=archived, batch_id=batch_id)


@router.get("/projects/{slug}/archive", dependencies=[Depends(require_user)])
def list_archive(
    slug: str,
    flt: FilterDep,
    state: StateDep,
    release: str | None = None,
    archived_since: Annotated[AwareDatetime | None, Query(alias="archivedSince")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: str | None = None,
    sort: Annotated[
        Literal["key", "title", "kind", "closed", "archived", "release"] | None, Query()
    ] = None,
    direction: Annotated[table_sort.SortDir, Query(alias="dir")] = "asc",
) -> ArchiveResponse:
    if release is not None and not _RELEASE_FILTER.match(release):
        raise ApiError("validation_error", "release is rl_… or none", {"field": "release"})
    rows, next_cursor = archive_service.list_archive(
        state.db,
        slug,
        flt,
        release=release,
        archived_since=archived_since,
        limit=limit,
        cursor=cursor,
        sort=table_sort.make_sort(sort, direction),
    )
    batch = TicketBatch(state.db, rows)
    return ArchiveResponse(tickets=[batch.archived(r) for r in rows], next_cursor=next_cursor)


@router.post("/tickets/{ref}/archive")
def archive_ticket(
    ref: str,
    body: ArchiveTicketRequest,
    principal: Annotated[Principal, Depends(require_human)],
    state: StateDep,
) -> TicketResponse:
    row = archive_service.archive_one(
        state.db, state.bus, ref, actor_id=principal.id, version=body.version
    )
    return TicketResponse(ticket=ticket_detail(state.db, row, principal))


def require_human_or_lead(principal: PrincipalDep) -> Principal:
    """The door of unarchive: a person or a lead agent (whose project is checked on the ticket)."""
    if not principal.is_human and principal.agent_role != "lead":
        raise ApiError("forbidden", "Only a person or the project lead can unarchive")
    return principal


@router.post("/tickets/{ref}/unarchive")
def unarchive_ticket(
    ref: str,
    body: ArchiveTicketRequest,
    principal: Annotated[Principal, Depends(require_human_or_lead)],
    state: StateDep,
    request: Request,
) -> TicketResponse:
    """A person, or the lead agent of the ticket's project."""
    row = archive_service.unarchive(
        state.db, state.bus, ref, actor_id=principal.id, version=body.version
    )
    return written(state, row, request, principal)
