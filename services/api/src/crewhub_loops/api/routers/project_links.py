"""The links on a project's Overview (CL-546).

    GET    /api/projects/{slug}/links              S  everybody who is signed in reads them
    POST   /api/projects/{slug}/links              W  the owner (a session AND an Origin) or the
                                                      project's own lead (its key)
    PATCH  /api/projects/{slug}/links/{id}         W  the same
    DELETE /api/projects/{slug}/links/{id}         W  the same

Who may write is decided in the domain (`require_link_writer`); the Origin is demanded here, for a
session only (a key has none)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from crewhub_loops.api.routers.cli_logins import owner_session, owner_session_with_origin
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_user
from crewhub_loops.auth.write_boundary import write_boundary
from crewhub_loops.contracts.project_links import (
    CreateProjectLinkRequest,
    PatchProjectLinkRequest,
    ProjectLinkOut,
    ProjectLinkResponse,
    ProjectLinksResponse,
)
from crewhub_loops.domain import project_links as service

MOUNT_ORDER = 290  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    # CL-546: a project link added, edited or removed (the address's host, never the address)
    "project.link.add": {"host", "linkId", "project"},
    "project.link.edit": {"host", "linkId", "project"},
    "project.link.remove": {"host", "linkId", "project"},
}
router = APIRouter(prefix="/api", dependencies=[Depends(write_boundary)])


def link_writer(
    request: Request, principal: Annotated[Principal, Depends(require_user)], state: StateDep
) -> Principal:
    """A session is only the owner's, with a trusted Origin; a key is judged by the domain."""
    if principal.via == "session":
        owner_session_with_origin(request, owner_session(principal, state), state)
    return principal


Writer = Annotated[Principal, Depends(link_writer)]


@router.get("/projects/{slug}/links", dependencies=[Depends(require_user)])
def list_links(slug: str, state: StateDep) -> ProjectLinksResponse:
    return ProjectLinksResponse(
        links=[ProjectLinkOut(**row) for row in service.list_links(state.db, slug)]
    )


@router.post("/projects/{slug}/links", status_code=201)
def add_link(
    slug: str, body: CreateProjectLinkRequest, principal: Writer, state: StateDep
) -> ProjectLinkResponse:
    row = service.add_link(
        state.db, state.bus, slug, principal, state.settings.owner_user_id, body.label, body.url
    )
    return ProjectLinkResponse(link=ProjectLinkOut(**row))


@router.patch("/projects/{slug}/links/{link_id}")
def patch_link(
    slug: str, link_id: str, body: PatchProjectLinkRequest, principal: Writer, state: StateDep
) -> ProjectLinkResponse:
    row = service.edit_link(
        state.db,
        state.bus,
        slug,
        link_id,
        principal,
        state.settings.owner_user_id,
        body.label,
        body.url,
    )
    return ProjectLinkResponse(link=ProjectLinkOut(**row))


@router.delete("/projects/{slug}/links/{link_id}", status_code=204)
def delete_link(slug: str, link_id: str, principal: Writer, state: StateDep) -> Response:
    service.remove_link(state.db, state.bus, slug, link_id, principal, state.settings.owner_user_id)
    return Response(status_code=204)
