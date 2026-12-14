"""The links on a project's Overview (CL-546). The bounds only: the rules of a label and an address
are the domain's (`domain/project_links.py`), so a bad value answers 400 `validation_error {field}`
with one plain sentence."""

from typing import Annotated

from pydantic import Field

from crewhub_loops.contracts.common import Request, Response

# Wider than the rules allow (label 60, address 2000): the domain says which field is wrong and why.
LinkLabel = Annotated[str, Field(max_length=200)]
LinkUrl = Annotated[str, Field(max_length=4000)]


class ProjectLinkOut(Response):
    id: str
    label: str  # plain text, never markup
    url: str
    host: str  # where the address goes (host and a non-default port), shown next to the label
    position: int
    created_by: str
    created_at: str


class ProjectLinksResponse(Response):
    links: list[ProjectLinkOut]


class ProjectLinkResponse(Response):
    link: ProjectLinkOut


class CreateProjectLinkRequest(Request):
    label: LinkLabel
    url: LinkUrl


class PatchProjectLinkRequest(Request):
    label: LinkLabel | None = None
    url: LinkUrl | None = None
