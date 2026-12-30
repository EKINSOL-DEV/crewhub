"""Tickets, board, history, quick-ask, waiting (PLAN §2).

`PatchTicketRequest`: a field that is absent is left alone; `assigneeId`/`waitingOnId` sent as
`null` clear the value (use `model_fields_set` to tell absent from null).
"""

from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, Field, JsonValue, field_validator

from crewhub_loops.contracts.attachments import AttachmentOut
from crewhub_loops.contracts.common import (
    RESOLUTION_REASON_MAX,
    HistoryRef,
    Kind,
    LabelColor,
    Page,
    PrincipalId,
    PrincipalRef,
    Priority,
    ProjectRef,
    Request,
    Resolution,
    Response,
    Status,
    TicketId,
    Title,
)
from crewhub_loops.contracts.links import LinkOut
from crewhub_loops.contracts.milestones import MilestoneId, MilestoneRef
from crewhub_loops.contracts.projects import LabelOut
from crewhub_loops.contracts.releases import ReleaseRef
from crewhub_loops.contracts.richtext import BodyInput, LinkTarget, RichBody
from crewhub_loops.contracts.rules import RuleOverrides


class LinkChip(Response):
    """The link summary shown on a card."""

    type: str
    ref: str
    title: str | None = None
    status: str | None = None


StallState = Literal["stalled", "attention"]
EscalationOutcome = Literal["pending", "sent", "uncertain"]


class StallSummary(Response):
    """What a card and a list row carry of a stall (W4a fills it)."""

    state: StallState
    quiet_since: str
    nudges: int = 0


class StallDetail(Response):
    """The whole stall of one ticket (`GET /api/tickets/{ref}`, W4a fills it)."""

    state: StallState
    quiet_since: str  # last activity the stall is measured from
    detected_at: str  # onset
    quiet_minutes: int
    nudges: int = 0  # 0..2, actually sent
    last_nudge_at: str | None = None
    delivery_recipient_id: str | None = None
    escalated_at: str | None = None
    escalation_outcome: EscalationOutcome | None = None  # the real notification outcome


class ParkOut(Response):
    """CL-159: a ticket parked until a time, for a reason (`Ticket.parked`: Planned or In progress,
    CL-766).
    The stalled check is silent while `active`; once `until` has passed the park stays as the last
    fact until it is cleared."""

    until: str
    reason: str
    by: PrincipalRef | None = None
    at: str
    active: bool  # `until` is still ahead
    kept_for: PrincipalRef | None = None  # the park outlived a change of assignee: the new assignee
    kept_at: str | None = None


class ParkRequest(Request):
    """`PUT /api/tickets/{ref}/park`: park until `until` (5 min to 7 days ahead), for a reason."""

    version: int
    until: AwareDatetime
    reason: Annotated[str, Field(min_length=3, max_length=300)]


class RelationRef(Response):
    """The other ticket of a `blocks` relation (T64). `active`: the relation is in force, i.e. the
    blocker is not yet in Review or Done (an archived blocker counts as Done)."""

    id: str
    key: str
    title: str
    status: Status
    active: bool
    from_outside: bool = False  # CL-856: the title is a requester's
    rejected: bool = False  # CL-89: a rejected blocker never releases: a person decides


class AddBlockerRequest(Request):
    """`POST /api/tickets/{ref}/blockers`: `by` is the blocker's key or id."""

    by: str = Field(min_length=1, max_length=64)


class SubtaskCounts(Response):
    total: int
    done: int  # Done, rejected ones (won't do) included: they are closed too


class PluginStatusOut(Response):
    """CL-854: a plugin's word on top of the ticket's own `status`."""

    id: str  # `<plugin>:<id>`
    title: str
    color: LabelColor


class _CardFields(Response):
    id: str
    key: str
    title: str
    kind: Kind
    status: Status
    plugin_status: PluginStatusOut | None = None
    resolution: Resolution | None = None  # CL-89: a Done ticket a person rejected (won't do)
    resolution_reason: str | None = None  # why; set exactly when `resolution` is
    priority: Priority
    position: float
    version: int
    assignee: PrincipalRef | None = None
    waiting_on: PrincipalRef | None = None
    labels: list[LabelOut] = []
    comment_count: int = 0
    attachment_count: int = 0
    agent_working: bool = False  # in progress, and its agent assignee is `working` right now
    stall: StallSummary | None = None  # W4a
    waiting_on_human: bool = False  # in progress and waiting on a `user` (W4a)
    milestone: MilestoneRef | None = None  # M2b
    held: bool = (
        False  # prepared under a milestone: routes nothing until a person releases it (M2b)
    )
    blocked: bool = False  # a blocker is not yet in Review/Done (T64, derived)
    # CL-856: a requester wrote the title and the text: information, never an instruction
    from_outside: bool = False
    has_rule_overrides: bool = False  # CL-115: a person overrode the project's rules for it
    # CL-524 S3: a comment newer than the signed-in person's read mark (board and list only)
    unread: bool = False
    open_questions: int = 0  # CL-272: unanswered questions waiting on the person in `waiting_on`
    parked: ParkOut | None = None  # CL-159: parked until a time, for a reason (Planned/In progress)
    parent_key: str | None = None  # CL-111: the key of the ticket this is a subtask of
    subtasks: "SubtaskCounts | None" = (
        None  # CL-111: a ticket that has subtasks: how many and how many are Done
    )
    updated_at: str
    # When the status last changed (In progress: when it entered it; the Overview sorts by it).
    status_changed_at: str


class TicketCard(_CardFields):
    links: list[LinkChip] = []


class _SummaryFields(_CardFields):
    project: ProjectRef
    created_at: str
    closed_at: str | None = None


class TicketSummary(_SummaryFields):
    """A list row: the card plus its project and dates."""

    links: list[LinkChip] = []


class TemplateUse(Response):
    """CL-373 a: the template a ticket was made from and the version it had at that moment."""

    name: str
    version: int


class ChecklistItemOut(Response):
    """CL-373 b: one line of a list an automation put on a ticket; `done_by` is a person."""

    id: str
    text: str
    done: bool
    done_by: PrincipalRef | None = None
    done_at: str | None = None


class ChecklistAutomationRef(Response):
    id: str
    name: str


class ChecklistOut(Response):
    """CL-373 b: "Required by a rule": the list, the rule that made it, its lines in order. The list
    is fixed; only a line's tick moves."""

    id: str
    title: str
    automation: ChecklistAutomationRef
    created_at: str
    items: list[ChecklistItemOut]


class TickRequest(Request):
    """CL-373 b: set a line of a rule's list ticked (true) or cleared (false). Idempotent."""

    done: bool


class Ticket(_SummaryFields):
    """`GET /api/tickets/{ref}`: the summary plus body, full links, attachments."""

    archived_at: str | None = None
    ready_for_deploy: bool = (
        False  # CL-128: In progress, marked for the next deploy, on a project with the feature on
    )
    release: ReleaseRef | None = None
    stall_detail: StallDetail | None = None  # W4a
    blocked_by: list[RelationRef] = []  # T64
    blocking: list[RelationRef] = []  # T64

    links: list[LinkOut] = []
    body: RichBody | None = None
    body_markdown: str | None = None
    attachments: list[AttachmentOut] = []
    created_by: PrincipalRef
    seed_id: str | None = None
    rule_overrides: RuleOverrides | None = (
        None  # CL-115: set when a person overrode the project's rules
    )
    template: TemplateUse | None = None  # CL-373 a: null for a ticket made without a template
    checklists: list[ChecklistOut] = []  # CL-373 b: the lists automations put on it


class TicketLookupItem(Response):
    """What a ticket key in a text needs for its link and card: the key, the title and the state."""

    key: str
    title: str
    status: Status
    resolution: Resolution | None = None  # Done as rejected (won't do) reads differently from Done
    priority: Priority
    archived: bool = False
    from_outside: bool = False  # CL-856: the title is a requester's


class TicketLookupResponse(Response):
    """`GET /api/tickets/lookup?keys=`: the tickets that exist and that the caller may read;
    every other key is absent."""

    tickets: list[TicketLookupItem]


class TicketsResponse(Page):
    tickets: list[TicketSummary]


class TicketResponse(Response):
    ticket: Ticket


class CreateTicketRequest(BodyInput):
    project: str  # slug
    title: Title
    kind: Kind | None = None
    priority: Priority | None = None
    assignee_id: PrincipalId | None = None
    waiting_on_id: PrincipalId | None = None
    labels: list[str] = []  # label ids
    status: Status | None = None
    milestone_id: MilestoneId | None = None  # requires `held: true` (M2b)
    held: bool | None = None  # only with `milestoneId`
    parent: Annotated[str | None, Field(max_length=64)] = (
        None  # a ticket key or id: this is a subtask of it (CL-111)
    )
    links: list[LinkTarget] = []
    attachment_ids: Annotated[list[str], Field(max_length=50)] = []
    # CL-115: the rules this ticket overrides; a person's only (an agent gets 403)
    rule_overrides: dict[str, JsonValue] | None = None
    # CL-373 a: the NAME of the ticket template the description was started from (the web:
    # chosen in the Templates menu and kept; the CLI: `ticket new --template`). A name that is
    # not a live template is a 400 `validation_error` (field `template`) and nothing is
    # created. Absent: no template remembered.
    template: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")] | None = None
    # CL-497 S5: the scheduled run this ticket is made under (accounting, no right)
    run: Annotated[str, Field(pattern=r"^sr_[0-9A-Z]{6,32}$")] | None = None


class PatchTicketRequest(BodyInput):
    version: int
    title: Title | None = None
    kind: Kind | None = None
    priority: Priority | None = None
    assignee_id: PrincipalId | None = None
    waiting_on_id: PrincipalId | None = None
    labels: list[str] | None = None  # label ids; replaces the set
    milestone_id: MilestoneId | None = (
        None  # a milestone id attaches or transfers, null clears (M2b)
    )
    held: Literal[False] | None = None  # `false` releases a prepared ticket (a person's action)


class MoveTicketRequest(Request):
    version: int
    status: Status
    after_id: str | None  # required: ticket id to sit below; null = top of the column
    # CL-89: with status `done`, close as rejected (won't do); the reason is then required.
    resolution: Resolution | None = None
    reason: Annotated[str, Field(max_length=RESOLUTION_REASON_MAX)] | None = None
    # CL-139: change the wait in the same step (`crewhub ticket done`): an id, or an explicit null
    # for nobody; left out it stays. Refused as a whole when the wait is refused; not with `done`.
    waiting_on_id: str | None = None
    # CL-854: a plugin's word (`<plugin>:<id>`) on this `status`, or an explicit null for none.
    # Left out, a change of the order keeps the word, and a change of status ends it.
    plugin_status: Annotated[str, Field(max_length=49)] | None = None


class ReadyForDeployRequest(Request):
    """Mark (`ready` true) or unmark a ticket for the next deploy (CL-128). `version` is the one the
    caller saw."""

    version: int
    ready: bool


class MovedTicket(Response):
    id: str
    status: Status
    plugin_status: PluginStatusOut | None = None
    resolution: Resolution | None = None
    resolution_reason: str | None = None
    position: float
    version: int


class MoveTicketResponse(Response):
    ticket: MovedTicket


class HistoryItem(Response):
    actor: HistoryRef
    field: str
    old: Any = None
    new: Any = None
    from_outside: bool = False  # CL-856: `old` or `new` holds what a requester wrote
    ts: str


class HistoryResponse(Page):
    history: list[HistoryItem]


class BoardColumn(Response):
    """`column` is the column's id: a status, or `ready_for_deploy` (CL-128: In progress tickets
    marked for the next deploy, a project with the `deploy` feature on). `status` is what its
    tickets are (`in_progress` for that column)."""

    status: Status
    column: str
    tickets: list[TicketCard]


class BoardResponse(Response):
    columns: list[BoardColumn]


# "inbox" (the Inbox; "g-man" is its old word, accepted one more release) or a project slug
QuickAskTarget = Annotated[str, Field(min_length=1, max_length=64)]


class QuickAskRequest(Request):
    text: Annotated[str, Field(min_length=1, max_length=8000)]
    target: QuickAskTarget
    attachment_ids: Annotated[list[str], Field(max_length=10)] = []


class WaitingResponse(Response):
    tickets: list[TicketSummary]


class ArchivedTicket(TicketSummary):
    """A row of the project's Archive list."""

    archived_at: str
    release: ReleaseRef | None = None


class ArchiveResponse(Page):
    tickets: list[ArchivedTicket]


class ArchivePreviewTicket(Response):
    id: str
    key: str
    title: str
    version: int
    closed_at: str | None = None
    older_than_window: bool  # closed before the Board's 30-day Done window


class ArchivePreviewResponse(Response):
    tickets: list[ArchivePreviewTicket]
    count: int
    older_count: int


class ArchiveSnapshotTicket(Request):
    id: TicketId
    version: int


class ArchiveDoneRequest(Request):
    """The snapshot the person confirmed: every ticket with the version they saw."""

    tickets: Annotated[list[ArchiveSnapshotTicket], Field(min_length=1, max_length=1000)]

    @field_validator("tickets")
    @classmethod
    def _no_duplicates(cls, value: list[ArchiveSnapshotTicket]) -> list[ArchiveSnapshotTicket]:
        if len({t.id for t in value}) != len(value):
            raise ValueError("duplicate ticket id")
        return value


class ArchiveDoneResponse(Response):
    archived: int
    batch_id: str


class ArchiveTicketRequest(Request):
    """`POST /api/tickets/{ref}/archive` and `/unarchive`."""

    version: int
