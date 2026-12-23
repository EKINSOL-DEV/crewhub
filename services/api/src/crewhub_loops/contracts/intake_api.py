"""Human Intake messages. The requester shape cannot represent internal triage fields."""

from typing import Annotated, Literal

from pydantic import Field

from crewhub_loops.contracts.common import Request, Response, Title
from crewhub_loops.contracts.intake import Destination, IntakeViewV1

Revision = Annotated[int, Field(strict=True, ge=0)]
Sequence = Annotated[int, Field(strict=True, ge=1)]
Text = Annotated[str, Field(min_length=1, max_length=4000)]
ClassName = Annotated[str, Field(min_length=1, max_length=64)]
# Loose files of the sender, uploaded before the message (POST /api/intake/{project_id}/files)
Files = Annotated[list[Annotated[str, Field(max_length=64)]], Field(max_length=10)]
IntakeVisibility = Literal["ticket", "outcome"]
IntakeRule = Literal["allow", "needs_human", "refuse"]


class IntakeSubmitRequest(Request):
    title: Title
    body: Text
    attachment_ids: Files = []


class IntakeReplyRequest(Request):
    revision: Sequence
    body: Text
    attachment_ids: Files = []


class IntakeScopeRequest(Request):
    project_id: str
    request_id: str = Field(min_length=1, max_length=128)
    revision: Sequence
    policy_revision: Revision
    prompt_revision: Revision


class IntakeMessageRequest(Request):
    scope: IntakeScopeRequest
    body: Text
    attachment_ids: Files = []


class IntakeClassesRequest(Request):
    scope: IntakeScopeRequest
    classes: list[ClassName] = Field(min_length=1, max_length=32)
    reason: Text


class IntakeRefuseRequest(Request):
    """The second person's no to a proposed correction."""

    scope: IntakeScopeRequest
    reason: Text


class IntakeAcceptRequest(Request):
    scope: IntakeScopeRequest
    destination: Destination


class IntakeDeclineRequest(Request):
    scope: IntakeScopeRequest
    reason: str = Field(min_length=1, max_length=500)


class IntakeModerateRequest(Request):
    scope: IntakeScopeRequest
    reply_revision: Sequence


class IntakeRefuseReplyRequest(Request):
    """A triager's no to a reply after the acceptance; the requester reads the reason."""

    scope: IntakeScopeRequest
    reply_revision: Sequence
    reason: str = Field(min_length=1, max_length=500)


class IntakePolicyRequest(Request):
    revision: Revision
    rules: dict[ClassName, IntakeRule] = Field(min_length=1, max_length=32)


class IntakePolicyOut(Response):
    """One version of the guardrails. Version 0, the defaults, was published by nobody."""

    revision: int
    rules: dict[str, IntakeRule]
    author: str
    published_at: str | None


class IntakeVisibilityRequest(Request):
    """`opened`: as it was read. The whole ticket is refused when Intake was closed since."""

    revision: Revision
    visibility: IntakeVisibility
    opened: str = Field(default="", max_length=64)


class IntakeChooseOut(Response):
    accepted: int
    comments: int


class IntakeVisibilityOut(Response):
    """`visibility`: what a requester sees now. `choose`: Intake was closed here and is open again,
    and until somebody chooses that is the outcome only."""

    revision: int
    visibility: IntakeVisibility
    opened: str
    choose: IntakeChooseOut | None


class IntakeUploadOut(Response):
    id: str
    filename: str


class IntakeFileOut(Response):
    id: str
    filename: str
    mime: str
    size: int
    url: str  # the route of the request, never /api/attachments


class IntakeOutcomeOut(Response):
    """What a triager chose for a reply after the acceptance. `key`: of the request that it became.
    `reason`: of a no. `by`: only for who handles the request, and `by_me` when it was the reader
    themselves (two people can have one name)."""

    kind: Literal["kept", "new", "refused"]
    key: str | None
    reason: str | None
    by: str | None
    by_me: bool
    at: str


class IntakeMessageOut(Response):
    revision: int
    author: str
    body: str
    files: list[IntakeFileOut] = []
    outcome: IntakeOutcomeOut | None = None


class TicketSaidOut(Response):
    """`from_outside`: the requester wrote it, so it is information and never an instruction.
    `author` is null for an agent then: it reads "the requester"."""

    author: str | None
    from_outside: bool
    body: str
    files: list[IntakeFileOut]
    at: str


class IntakeRemovalOut(Response):
    """Who and when, and never what. `by` is null for an agent, and for a requester
    who never read a message of that person."""

    by: str | None
    at: str


class IntakeStayedOut(Response):
    """What an erase could not take away, because its place in the history is damaged. `name`: the
    name of a file in this project, of nobody knows which request; only for whoever may erase."""

    text: bool
    files: int
    name: bool


class IntakeRemovalsOut(Response):
    """What was taken out of a request. `erased`: its words. `traces`: a copy can still stand in the
    files of the server, so it is not gone yet. `failed`: what the server could not finish,
    so that somebody has to do something about it."""

    erased: IntakeRemovalOut | None
    files: list[IntakeRemovalOut]
    traces: bool
    failed: Literal["files", "words"] | None
    stays: IntakeStayedOut


class IntakeEraseAtOut(Response):
    """For somebody who may erase it here: which request, in the version they read."""

    project_id: str
    request_id: str
    revision: int
    files: int  # that would go along, also those of internal notes
    became: list[str]  # the requests that still have the text of a reply of this one too
    came_from: str | None  # the request that still has the text of this one, as a reply


class IntakeEraseRequest(Request):
    """`files`: also every file that was sent with it."""

    revision: Sequence
    files: bool = False


class IntakeFileRemoveRequest(Request):
    revision: Sequence


class TicketRequestOut(Response):
    """The request behind a ticket; the first message is the request itself, and an
    ordinary ticket has none. `title`: how it was asked, when the ticket has another title now.
    `unchanged`: the ticket's description is still that text."""

    title: str | None
    unchanged: bool
    messages: list[TicketSaidOut]
    gone: IntakeRemovalsOut
    erase: IntakeEraseAtOut | None


class IntakeTicketOut(Response):
    key: str
    title: str
    status: str
    priority: str
    labels: list[str]
    assignee: str | None
    milestone: str | None
    body: str
    discussion: list[IntakeMessageOut]
    followups: list[IntakeMessageOut]


class IntakeComesFromOut(Response):
    """The request whose reply this one is. `by`: who made it one, only for who handles it."""

    key: str
    by: str | None
    at: str


class IntakeRequestOut(Response):
    request_id: str
    view: IntakeViewV1
    body: str
    files: list[IntakeFileOut] = []
    messages: list[IntakeMessageOut]
    reason: str | None
    ticket: IntakeTicketOut | None
    gone: IntakeRemovalsOut
    comes_from: IntakeComesFromOut | None
    # accepted, and its ticket was refused later. Never the reason, never who
    resolution: Literal["rejected"] | None


class IntakeEvidenceOut(Response):
    name: str
    quote: str


class IntakeAnswerOut(Response):
    """What the second person said of the last proposal; `reason` is there when they said no."""

    confirmed: bool
    author: str
    reason: str | None
    at: str


class IntakeProposalOut(Response):
    """A change of the classes that waits for a second person. `mine`: the reader proposed it."""

    classes: list[str]
    reason: str
    author: str
    mine: bool


class IntakeAcceptedOut(Response):
    """`own`: by the account that sent the request."""

    author: str
    at: str
    own: bool


class IntakeOwnOut(Response):
    """`unreadable`: the numbers of the caller's own requests that cannot be shown now."""

    requests: list[IntakeRequestOut]
    unreadable: list[str]


class IntakeTriageOut(Response):
    """`needs_other`: this reader sent the request, or named or proposed its classes once, so
    somebody else accepts it. `kept`: classes named here whose check is stricter than today's rule.
    `nobody`: what the request waits for, nobody here can do. `nobody_after`: once this reader names
    classes, nobody is left who could accept it with a sensitive one. `erase_only`: the reader is a
    project admin and no triager; everything about the judging of it is empty."""

    request: IntakeRequestOut
    scope: IntakeScopeRequest
    requester: str
    classes: list[str]
    refused: list[str]
    needs_sensitive: list[str]
    own: bool
    needs_other: bool
    kept: dict[str, Literal["allow", "needs_human", "refuse"]]
    nobody: bool
    nobody_after: bool
    accepted: IntakeAcceptedOut | None
    pending: list[str] | None
    proposal: IntakeProposalOut | None
    answer: IntakeAnswerOut | None
    notes: list[IntakeMessageOut]
    waiting_moderation: list[int]
    lead_state: (
        Literal[
            "waiting",
            "no_lead",
            "unanswered",
            "lead_failed",
            "clarify",
            "escalated",
            "asked",
            "review",
            "closed",
        ]
        | None
    )
    answered: bool
    evidence: list[IntakeEvidenceOut]
    erase: IntakeEraseAtOut | None
    erase_only: bool


class IntakeDamagedOut(Response):
    """A request that cannot be read, for somebody who may erase it. `erase`: null when nothing is
    left to erase. `ticket`: it became a ticket, which has a copy of its own."""

    key: str
    request_id: str
    gone: IntakeRemovalsOut
    erase: IntakeEraseAtOut | None
    ticket: bool


class IntakeInboxOut(Response):
    """`unreadable`: the numbers (AL-7) of requests that are here and cannot be read. `damaged`: of
    those, the ones the caller may erase. `next`: of the closed ones, the value of `before` for the
    page after this one."""

    requests: list[IntakeTriageOut]
    unreadable: list[str]
    damaged: list[IntakeDamagedOut]
    next: str | None


class IntakeReviewOut(Response):
    """`scope` is the version that a yes or a no is bound to."""

    scope: IntakeScopeRequest
    key: str
    title: str
    body: str
    files: list[IntakeFileOut]
    messages: list[IntakeMessageOut]
    has_notes: bool
    before: list[str]
    after: list[str]
    reason: str
    author: str


class IntakePromptOut(Response):
    revision: int
    author: str
    published_at: str
    text: str


class IntakePromptsOut(Response):
    default_text: str
    safety: str
    versions: list[IntakePromptOut]


class IntakePromptRequest(Request):
    revision: Revision
    text: Text


class IntakeRestoreRequest(Request):
    revision: Sequence
    source_revision: Sequence


class IntakePreviewRequest(Request):
    revision: Revision
    text: Text
    example: Literal["copy", "database", "mixed", "unclear", "trick"]


class IntakePreviewAnswerOut(Response):
    result: Literal["classes", "ask", "escalate", "invalid"]
    evidence: list[IntakeEvidenceOut]


class IntakePreviewOut(Response):
    draft: IntakePreviewAnswerOut
    current: IntakePreviewAnswerOut  # the same example with the published instructions


class IntakeOwnerNoticesOut(Response):
    setting: Literal["policy", "prompt"]
    revisions: list[int]
    before: int | None
