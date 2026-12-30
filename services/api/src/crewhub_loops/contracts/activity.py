"""Dashboard activity feed: envelopes plus the fields a row needs (no follow-up calls)."""

from typing import Annotated, Literal

from pydantic import Field

from crewhub_loops.contracts.common import PrincipalRef, Request, Response, SystemCode
from crewhub_loops.contracts.events import Envelope

ActivityType = Literal["created", "comments", "status", "reports"]
ActivityActorKind = Literal["user", "agent", "system"]


class ActivityChange(Response):
    """One field change of a ticket: `previous` and `current` are display-ready ids or values."""

    field: Literal["status", "assignee", "priority", "waiting_on", "title", "kind", "project"]
    previous: str | None = None
    current: str | None = None


class ReportRef(Response):
    """CL-498: the report a `report.created` / `report.commented` row is about (its number is in the
    project; the title and summary are shown as text)."""

    number: int
    title: str
    summary: str


class ActivityItem(Envelope):
    """An envelope with the row detail: a comment excerpt or the change (title: `ticket.title`),
    or the report of a report row."""

    report: ReportRef | None = None
    excerpt: str | None = None
    excerpt_from_outside: bool = False  # CL-856: a requester wrote that comment
    change: ActivityChange | None = None
    system_code: SystemCode | None = None


class ActivityFeed(Response):
    items: list[ActivityItem]
    next_cursor: str | None = None


class LastComment(Response):
    author: PrincipalRef
    excerpt: str | None = None
    from_outside: bool = False  # CL-856: a requester wrote it
    at: str


class WaitingQuestion(Response):
    """What a ticket asks the person it waits on: one clean line (at most 200 characters) of the
    question card or of the comment line `@person VRAAG|QUESTION|Q: ...`, who asked and when.
    Only ever sent to that person."""

    text: str
    by: PrincipalRef
    at: str


class TicketContext(Response):
    """Beside a ticket on the Waiting page: its last comment, who set `waitingOn` and when, and the
    question it puts to the caller (None unless it waits on the caller and a question was put)."""

    ticket_id: str
    last_comment: LastComment | None = None
    waiting_by: PrincipalRef | None = None
    waiting_since: str | None = None
    question: WaitingQuestion | None = None


class TicketContextResponse(Response):
    items: list[TicketContext]


class ActivitySeenRequest(Request):
    """`PUT /api/me/activity-seen`: the highest event seq the person has seen."""

    seq: Annotated[int, Field(ge=0, le=2**63 - 1)]


class ActivitySeenResponse(Response):
    seq: int
