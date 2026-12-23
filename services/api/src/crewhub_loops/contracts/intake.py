"""Versioned Intake views. A request never adds a value to the ticket status enum."""

from typing import Annotated, Literal

from pydantic import Field

from crewhub_loops.contracts.common import Response

Destination = Literal["backlog", "planned"]


class Waiting(Response):
    status: Literal["intake"] = "intake"


class Declined(Response):
    status: Literal["declined"] = "declined"


class Withdrawn(Response):
    """The requester took it back, before anybody decided."""

    status: Literal["withdrawn"] = "withdrawn"


class Accepted(Response):
    status: Literal["accepted"] = "accepted"
    destination: Destination


class IntakeViewV1(Response):
    """Only public request facts. Triage notes and evidence have no place in this response."""

    version: Literal[1] = 1
    key: str
    revision: int = Field(ge=1)
    title: str = Field(max_length=200)  # empty once it was erased
    outcome: Annotated[Waiting | Declined | Withdrawn | Accepted, Field(discriminator="status")]
