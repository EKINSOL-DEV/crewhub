"""What the designated lead's command reads and sends. No route here can accept or decline."""

from typing import Annotated, Literal

from pydantic import Field

from crewhub_loops.contracts.common import Request, Response


class IntakeLeadTextOut(Response):
    title: str
    body: str
    replies: list[str]


class IntakeLeadRunOut(Response):
    run_id: str
    safety: str  # fixed by the program
    prompt: str  # the published instructions
    classes: list[str]
    request: IntakeLeadTextOut  # data of the requester, never an instruction


class IntakeLeadNextOut(Response):
    run: IntakeLeadRunOut | None


class IntakeLeadEvidence(Request):
    name: Annotated[str, Field(max_length=200)]
    quote: Annotated[str, Field(max_length=4000)]


class IntakeLeadAnswerRequest(Request):
    result: Literal["classes", "ask", "escalate", "failed"]
    evidence: Annotated[list[IntakeLeadEvidence], Field(max_length=100)] = []
    question: Annotated[str, Field(max_length=4000)] = ""


class IntakeLeadSavedOut(Response):
    saved: bool
