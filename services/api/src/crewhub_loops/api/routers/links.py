"""Router `links` (PLAN §2): types, detect, refresh.

The ticket-scoped add/delete endpoints live in T5's tickets router and call `links.service`.
"""

from typing import Annotated

import anyio.to_thread
from fastapi import APIRouter, Depends

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState, get_state
from crewhub_loops.auth.builder import sees_project
from crewhub_loops.auth.deps import Principal, require_user
from crewhub_loops.contracts.links import (
    DetectLinksRequest,
    DetectLinksResponse,
    LinkMatch,
    LinkResponse,
    LinkTypesResponse,
)
from crewhub_loops.links.service import get_service

MOUNT_ORDER = 440  # CL-592.1: where create_app mounts this router (today's order)
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "no_ticket": [
        ("POST", "/api/links/detect"),
        ("POST", "/api/links/{link_id}/refresh"),
    ],
}
router = APIRouter(prefix="/api")

UserDep = Annotated[Principal, Depends(require_user)]
StateDep = Annotated[AppState, Depends(get_state)]


@router.get("/links/types")
def link_types(_: UserDep, state: StateDep) -> LinkTypesResponse:
    svc = get_service(state)
    return LinkTypesResponse(types=svc.types(), version=svc.types_version())


@router.post("/links/detect")
def detect_links(body: DetectLinksRequest, _: UserDep, state: StateDep) -> DetectLinksResponse:
    text = body.text
    matches = get_service(state).detect(text)

    def utf16(index: int) -> int:
        """Python offsets count code points, JS `slice` counts UTF-16 units."""
        return len(text[:index].encode("utf-16-le")) // 2

    return DetectLinksResponse(
        matches=[
            LinkMatch(type=m.type, ref=m.ref, url=m.url, start=utf16(m.start), end=utf16(m.end))
            for m in matches
        ]
    )


def _visible_link(state: AppState, principal: Principal, link_id: str) -> None:
    """CL-675: the link's ticket's project, read by the rule of a READ (`sees_project`); a link the
    caller may not see answers EXACTLY like a missing one (`LinksService.get`'s 404), before any
    fetch or cooldown. Both start with the same one indexed lookup; a missing link stops there. A
    hidden link also asks `sees_project`, which for a key limited to some projects reads its member
    projects: one query more (the outside review, P3 on #1406). No such key reaches this body today
    (the builder and reader keys are refused 403 before it); for the day one can, this is a timing
    difference to close (for example by reading the membership on both paths)."""
    row = state.db.query_one(
        "SELECT t.project_id FROM links l JOIN tickets t ON t.id = l.ticket_id WHERE l.id = ?",
        (link_id,),
    )
    if row is None or not sees_project(state.db, principal, str(row["project_id"])):
        raise ApiError("not_found", "Link not found")


@router.post("/links/{link_id}/refresh")
async def refresh_link(link_id: str, principal: UserDep, state: StateDep) -> LinkResponse:
    """Refresh a link's cached title and state now. Only a REQUEST is judged here: the background
    refreshes (a link added, a ticket opened) call the service and never pass this route. Exempt
    from the write boundary (it writes the cache only); judged by the read rule of the link's
    ticket's project."""
    await anyio.to_thread.run_sync(_visible_link, state, principal, link_id)
    return LinkResponse(link=await get_service(state).refresh(link_id))
