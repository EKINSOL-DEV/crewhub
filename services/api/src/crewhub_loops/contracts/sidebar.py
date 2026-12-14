"""Sidebar favourites and order (CL-16): one ordered list per person."""

from typing import Annotated

from pydantic import Field

from crewhub_loops.contracts.common import Request, Response


class SidebarItem(Response):
    project_id: str
    favorite: bool


class SidebarPrefs(Response):
    """In display order. Projects that are not listed come after these, in the default order."""

    items: list[SidebarItem]


class SidebarItemIn(Request):
    project_id: Annotated[str, Field(min_length=1, max_length=64)]
    favorite: bool


class PutSidebarRequest(Request):
    """Replaces the whole list. Every project id must exist, appear once and not be the Inbox."""

    items: Annotated[list[SidebarItemIn], Field(max_length=500)]
