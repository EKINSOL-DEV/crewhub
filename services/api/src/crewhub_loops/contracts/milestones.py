"""Milestones (CL-37, PLAN-crewhub-loops-milestones §2.1): DTOs of the milestone CRUD endpoints.

A milestone is a collector between a project and its tickets. `key` (`CL-M3`) is derived from the
project key and the number when read, never stored. Semantic checks that need the project or the
milestone live in the domain: a DTO only bounds shapes, lengths and the calendar date.
"""

from datetime import date
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from crewhub_loops.contracts.common import (
    DeliveryState,
    Kind,
    Page,
    PrincipalId,
    PrincipalRef,
    Priority,
    ProjectRef,
    Request,
    Response,
    Status,
    TicketId,
)
from crewhub_loops.contracts.projects import LabelOut
from crewhub_loops.contracts.richtext import BodyInput, RichBody
from crewhub_loops.ids import CROCKFORD, ID_LEN

MilestoneState = Literal["planned", "active", "done", "cancelled"]
MilestoneId = Annotated[str, Field(pattern=rf"^ms_[{CROCKFORD}]{{{ID_LEN}}}$")]
MilestoneTitle = Annotated[str, Field(min_length=1, max_length=120)]


def _real_date(value: object) -> object:
    """`YYYY-MM-DD` and a real calendar day (`2026-02-30` is refused, so is `2026-2-3`)."""
    if value is None:
        return None
    if not isinstance(value, str) or len(value) != 10:
        raise ValueError("targetDate must be YYYY-MM-DD")
    try:
        date.fromisoformat(value)
    except ValueError:
        raise ValueError("targetDate must be a real calendar date") from None
    return value


class MilestoneRef(Response):
    """The head of every milestone DTO (and what a ticket will show of its milestone)."""

    id: str
    key: str
    number: int
    title: str
    state: MilestoneState


class MilestoneSummary(MilestoneRef):
    project: ProjectRef
    target_date: str | None = None
    position: float
    owner: PrincipalRef | None = None
    owner_off: bool = False  # CL-959: the account of the owner is switched off
    created_at: str
    updated_at: str
    started_at: str | None = None
    completed_at: str | None = None
    archived_at: str | None = None
    revision: int
    # the install's zone: the milestone's days ("overdue", the burn-up's days) are counted in it
    zone: str
    # the install's day when this answer was made: only for a browser that does not know `zone`
    today: str


class Milestone(MilestoneSummary):
    """`GET /api/milestones/{ref}`: the summary plus the description and who did what."""

    description: RichBody | None = None
    description_markdown: str | None = None
    created_by: PrincipalRef
    archived_by: PrincipalRef | None = None


class DescriptionInput(Request):
    """Mixin: the description as a rich `description` **or** `descriptionMarkdown`, never both."""

    description: RichBody | None = None
    description_markdown: str | None = None

    @model_validator(mode="after")
    def _one_description(self) -> "DescriptionInput":
        if self.description is not None and self.description_markdown is not None:
            raise PydanticCustomError(
                "body_conflict", "Send either description or descriptionMarkdown, not both"
            )
        return self


class CreateMilestoneRequest(DescriptionInput):
    title: MilestoneTitle
    target_date: str | None = None
    owner_id: PrincipalId | None = None

    _date = field_validator("target_date", mode="before")(_real_date)


class PatchMilestoneRequest(DescriptionInput):
    """A field that is absent is left alone; `targetDate` and `ownerId` sent as `null` clear it."""

    revision: Annotated[int, Field(ge=1)]
    title: MilestoneTitle | None = None
    target_date: str | None = None
    owner_id: PrincipalId | None = None
    state: MilestoneState | None = None

    _date = field_validator("target_date", mode="before")(_real_date)


class MoveMilestoneRequest(Request):
    revision: Annotated[int, Field(ge=1)]
    after_id: MilestoneId | None


class RevisionRequest(Request):
    """Archive and restore: the compare-and-swap value only."""

    revision: Annotated[int, Field(ge=1)]


class MilestoneResponse(Response):
    milestone: Milestone


class MilestonesResponse(Page):
    milestones: list[MilestoneSummary]


# -- membership and preparation (M2b) -----------------------------------------------------------


class MilestoneTicket(Request):
    """A ticket the caller saw, at the version it saw it: the snapshot of a bulk change."""

    id: TicketId
    version: Annotated[int, Field(ge=1)]


def _distinct_tickets(tickets: list[MilestoneTicket]) -> list[MilestoneTicket]:
    if len({t.id for t in tickets}) != len(tickets):
        raise ValueError("duplicate ticket id")
    return tickets


class AttachTicketsRequest(Request):
    """Attach (or transfer) up to 100 tickets; all or nothing."""

    revision: Annotated[int, Field(ge=1)]
    tickets: Annotated[list[MilestoneTicket], Field(min_length=1, max_length=100)]

    _distinct = field_validator("tickets")(_distinct_tickets)


class DetachTicketsRequest(Request):
    revision: Annotated[int, Field(ge=1)]
    tickets: Annotated[list[MilestoneTicket], Field(min_length=1, max_length=100)]
    reason: Annotated[str, Field(min_length=1, max_length=200)]

    _distinct = field_validator("tickets")(_distinct_tickets)


class MemberTicket(Response):
    """What changed for one ticket: its new version (the caller's next snapshot)."""

    id: str
    key: str
    version: int


class TransferredTicket(MemberTicket):
    """A ticket that came from another milestone."""

    source: MilestoneRef


class AttachTicketsResponse(Response):
    attached: list[MemberTicket]
    transferred: list[TransferredTicket]


class DetachTicketsResponse(Response):
    detached: list[MemberTicket]


class CreateHeldTicketRequest(BodyInput):
    """`POST /api/milestones/{ref}/tickets/new`: a prepared Backlog ticket that wakes nobody."""

    title: Annotated[str, Field(min_length=1, max_length=200)]
    kind: Kind | None = None
    priority: Priority | None = None
    labels: list[str] = []  # label ids


# -- progress counts (M2c) -------------------------------------------------------------------------


class MilestoneCounts(Response):
    """The progress of a set of tickets. `scope` counts every attached ticket (archived ones
    included, they are Done; release carriers never), `inFlight` = in progress + review, `started`
    = inFlight + completed (the chart series), `completed` = done, `percent` = floor(100 x
    completed / scope) and 0 for an empty scope ("0% of 0", never "all done"), `held` = the
    prepared ones."""

    scope: int
    by_status: dict[Status, int]
    in_flight: int
    started: int
    completed: int
    percent: int
    held: int
    # CL-89: rejected (won't do) tickets are in none of the above: not scope, not completed.
    rejected: int = 0


class AssigneeCounts(MilestoneCounts):
    """One row of the by-assignee breakdown; `assignee` is null for "No assignee"."""

    assignee: PrincipalRef | None = None


class LabelCounts(MilestoneCounts):
    """One row of the by-label breakdown (a ticket counts under each of its labels); `label` is
    null for the unlabelled ones."""

    label: LabelOut | None = None


class MilestoneProgressResponse(Response):
    """`GET /api/milestones/{ref}/progress`: the counts and both breakdowns of the current scope."""

    counts: MilestoneCounts
    by_assignee: list[AssigneeCounts]
    by_label: list[LabelCounts]


class MilestonesProgressResponse(Response):
    """`GET /api/projects/{slug}/milestones/progress`: the counts of every milestone, by id."""

    progress: dict[str, MilestoneCounts]


# -- burn-up (M3) ----------------------------------------------------------------------------------


class BurnupDay(Response):
    """The end of one calendar day of the install's zone: tickets attached, started or done
    (`started` counts the done ones too: in progress + review + done) and done."""

    day: str  # YYYY-MM-DD
    scope: int
    started: int
    completed: int


class BurnupMarker(Response):
    """A day worth marking on the chart: a hand-off, or the milestone's target date."""

    day: str
    kind: Literal["handoff", "target"]


class BurnupResponse(Response):
    """`GET /api/milestones/{ref}/burnup`: one point per day from `from` through today."""

    days: list[BurnupDay]
    markers: list[BurnupMarker]
    tz: str


# -- hand-off (M5) ---------------------------------------------------------------------------------

HandoffExclusion = Literal[
    "planned",
    "in_progress",
    "review",
    "done",
    "assigned_other",
    "waiting",
    "archived",
    "carrier",
    "cap",
]
RequestId = Annotated[str, Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9._:-]+$")]


class HandoffPreviewRequest(Request):
    """`recipientId` absent = the milestone's owner when that is an agent, else the project lead."""

    recipient_id: PrincipalId | None = None


class ExcludedTicket(Response):
    """A ticket of the milestone that a hand-off leaves alone, and why. `cap` = eligible, but the
    hand-off is full (100 tickets): hand it off next."""

    id: str
    key: str
    reason: HandoffExclusion


class HandoffPreviewResponse(Response):
    """What a hand-off to `recipient` would take now: `included` is the snapshot to send back."""

    recipient: PrincipalRef
    included: list[MemberTicket]
    excluded: list[ExcludedTicket]
    cap: int


class HandoffRequest(Request):
    """Hand off 1-100 tickets, all or nothing. `requestId` makes a retry safe: the same id with the
    same body answers the stored result, with another body 409 `request_conflict`."""

    revision: Annotated[int, Field(ge=1)]
    recipient_id: PrincipalId | None = None
    tickets: Annotated[list[MilestoneTicket], Field(min_length=1, max_length=100)]
    request_id: RequestId

    _distinct = field_validator("tickets")(_distinct_tickets)


class HandoffTicket(Response):
    """One ticket of a hand-off. `version` is the ticket's version right after the hand-off (an undo
    needs it unchanged); a `smoke` ticket has no delivery."""

    id: str
    key: str
    title: str
    from_outside: bool = False  # CL-856: the title is a requester's
    version: int
    event_seq: int
    delivery_id: str | None = None
    delivery_state: DeliveryState | None = None
    delivery_error: str | None = None


class HandoffOut(Response):
    """A hand-off with the state of each ticket's delivery. `withdrawable` = an undo would pass now:
    not withdrawn, every delivery still `pending`, no ticket changed since."""

    id: str
    milestone_id: str
    recipient: PrincipalRef
    request_id: str
    count: int
    created_by: PrincipalRef
    created_at: str
    withdrawn_at: str | None = None
    withdrawn_by: PrincipalRef | None = None
    withdrawable: bool
    tickets: list[HandoffTicket]


class HandoffResponse(Response):
    handoff: HandoffOut


class HandoffsResponse(Page):
    """`GET /api/milestones/{ref}/handoffs`: newest first."""

    handoffs: list[HandoffOut]
