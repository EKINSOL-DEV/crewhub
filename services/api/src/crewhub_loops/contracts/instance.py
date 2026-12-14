"""CL-582: the instance's subtitle and mark colour (`GET/PUT /api/instance/brand`)."""

from typing import Annotated

from pydantic import Field

from crewhub_loops.contracts.common import Request, Response


class InstanceBrand(Response):
    subtitle: str  # "" = none
    mark_colour: str  # "#rrggbb" or "" = the default


class InstanceBrandRequest(Request):
    subtitle: Annotated[
        str, Field(max_length=200)
    ]  # the domain trims and judges it (24 characters)
    mark_colour: Annotated[str, Field(max_length=16)]
