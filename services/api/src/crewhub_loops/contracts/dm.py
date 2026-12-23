"""Durable chat DTOs, mirrored in the web types for AG10b."""

from typing import Annotated, Literal

from pydantic import Field

from crewhub_loops.contracts.common import DeliveryState, PrincipalRef, Request, Response, Status
from crewhub_loops.contracts.richtext import BodyInput, RichBody


class DmThread(Response):
    id: str
    agent_id: str
    created_at: str
    last_message_at: str
    unread_count: int


class DmAttachment(Response):
    """A file bound to a chat message (CL-179): for the thread agent and the admins only."""

    id: str
    name: str
    mime: str
    size: int
    width: int | None
    height: int | None
    url: str


class DmMessage(Response):
    id: str
    thread_id: str
    author: PrincipalRef
    body: RichBody
    body_markdown: str
    body_text: str
    attachments: list[DmAttachment]
    reply_to: str | None
    client_id: str
    created_at: str
    delivery_id: str | None
    delivery_state: DeliveryState | None
    delivery_error: str | None
    answered_at: str | None
    state: Literal["queued", "delivered", "answered"]
    # CL-925: why this message still waits, after 10 minutes (no lane: at once); null: no word
    delivery_wait: Literal["input", "question", "unreachable", "missing"] | None = None
    kind: Literal["terminal_wait"] | None = None  # CL-532 G: an agent waits on its terminal


class DmThreadsResponse(Response):
    threads: list[DmThread]


class DmMessagesResponse(Response):
    messages: list[DmMessage]
    next_cursor: str | None


class DmMessageResponse(Response):
    message: DmMessage


class DmMessageRequest(BodyInput):
    client_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")]


class TerminalWaitRequest(Request):
    """No field at all: the server writes the sentence; an extra field is refused."""


class DmReadRequest(Request):
    last_read_message_id: Annotated[str, Field(max_length=64)]


class BubblesRequest(Request):
    pinned_agent_ids: Annotated[list[str], Field(max_length=100)]


class BubblesResponse(Response):
    pinned_agent_ids: list[str]


class AgentSummaryComment(Response):
    id: str
    text: str
    created_at: str
    ticket_key: str
    url: str


class AgentSummaryTicket(Response):
    id: str
    key: str
    title: str
    status: Status
    url: str


class AgentSummaryQuestion(Response):
    """CL-772 point 4: the agent's open question card for the person reading (the ticket only)."""

    ticket_key: str
    url: str


class AgentSummaryResponse(Response):
    comments: list[AgentSummaryComment]
    tickets: list[AgentSummaryTicket]
    open_question: AgentSummaryQuestion | None
