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
    revision: Revision
    visibility: IntakeVisibility


class IntakeUploadOut(Response):
    id: str
    filename: str


class IntakeFileOut(Response):
    id: str
    filename: str
    mime: str
    size: int
    url: str  # the route of the request, never /api/attachments


class IntakeMessageOut(Response):
    revision: int
    author: str
    body: str
    files: list[IntakeFileOut] = []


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


class IntakeRequestOut(Response):
    request_id: str
    view: IntakeViewV1
    body: str
    files: list[IntakeFileOut] = []
    messages: list[IntakeMessageOut]
    reason: str | None
    ticket: IntakeTicketOut | None


class IntakeEvidenceOut(Response):
    name: str
    quote: str


class IntakeAnswerOut(Response):
    """What the second person said of the last proposal; `reason` is there when they said no."""

    confirmed: bool
    author: str
    reason: str | None
    at: str


class IntakeTriageOut(Response):
    request: IntakeRequestOut
    scope: IntakeScopeRequest
    requester: str
    classes: list[str]
    refused: list[str]
    needs_sensitive: list[str]
    own: bool
    needs_other: bool
    pending: list[str] | None
    answer: IntakeAnswerOut | None
    notes: list[IntakeMessageOut]
    waiting_moderation: list[int]
    lead_state: Literal[
        "waiting", "lead_failed", "clarify", "escalated", "asked", "review", "closed"
    ]
    evidence: list[IntakeEvidenceOut]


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
    example: Literal["copy", "database", "unclear"]


class IntakePreviewOut(Response):
    result: Literal["classes", "ask", "escalate", "invalid"]
    evidence: list[IntakeEvidenceOut]


class IntakeOwnerNoticesOut(Response):
    setting: Literal["policy", "prompt"]
    revisions: list[int]
    before: int | None
