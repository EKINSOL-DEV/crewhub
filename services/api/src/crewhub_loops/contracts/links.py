"""Link types, detection and ticket links (PLAN §2, §4)."""

from crewhub_loops.contracts.common import PrincipalRef, Request, Response
from crewhub_loops.contracts.richtext import LinkTarget


class LinkTypeOut(Response):
    id: str
    label: str
    icon: str
    pattern: str
    flags: str
    chip: str
    priority: int


class LinkTypesResponse(Response):
    types: list[LinkTypeOut]
    version: (
        str  # changes with the project keys; the projects list has the same (`linkTypesVersion`)
    )


class DetectLinksRequest(Request):
    text: str


class LinkMatch(Response):
    type: str
    ref: str
    url: str
    start: int
    end: int


class DetectLinksResponse(Response):
    matches: list[LinkMatch]


AddLinkRequest = LinkTarget


class LinkOut(Response):
    id: str
    ticket_id: str
    type: str
    ref: str
    url: str
    title: str | None = None
    status: str | None = None
    fetched_at: str | None = None
    fetch_error: str | None = None
    added_by: PrincipalRef
    created_at: str


class LinkResponse(Response):
    link: LinkOut
