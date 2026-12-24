"""Releases (CL-21, PLAN-crewhub-loops-releases §2): DTOs of the release endpoints.

`ReleaseRef` is also the `release` of a ticket (`contracts/tickets.py` imports it from here, so this
module must not import `tickets`). Semantic checks that need the project or the release (tag URL,
app-note URL, scheme rules) live in the domain: a DTO only bounds shapes and lengths.
"""

from typing import Annotated, Literal

from pydantic import Field, field_validator

from crewhub_loops.contracts.common import (
    Kind,
    Page,
    PrincipalId,
    PrincipalRef,
    ProjectRef,
    Request,
    Response,
    Status,
    TicketId,
    TicketRef,
)
from crewhub_loops.contracts.richtext import BodyInput, RichBody

ReleaseState = Literal["draft", "published"]
ReleaseScheme = Literal["date", "semver"]
AppNoteMode = Literal["none", "crewhub", "own"]
AppNoteState = Literal["n/a", "pending", "posted", "skipped"]
ChecklistStep = Literal["notes", "version", "tag", "appNote", "publish"]
ChecklistState = Literal["done", "pending", "n/a"]

# 1-40 characters of the set the `releases.version` CHECK allows. A leading `v` is not part of it.
ReleaseVersion = Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[0-9A-Za-z._+-]+$")]
ReleaseTitle = Annotated[str, Field(min_length=1, max_length=120)]
# `owner/repo` as the seed file writes it (the full rules are `domain/repos.py`).
ReleaseRepo = Annotated[str, Field(pattern=r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")]
CommitSha = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]  # 40 lowercase hex, like the CHECK


def _strip_v(value: object) -> object:
    """`v2026.09.29` and `2026.09.29` are the same version, stored without the `v`."""
    if isinstance(value, str) and len(value) > 1 and value[0] in "vV" and value[1].isdigit():
        return value[1:]
    return value


def _distinct(ids: list[str]) -> None:
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate ticket id")


class ReleaseRef(Response):
    """The release a ticket belongs to, and the head of every release DTO."""

    id: str
    number: int
    version: str | None = None
    title: str
    state: ReleaseState
    deleted_at: str | None = None


class ReleaseAppNote(Response):
    state: AppNoteState
    url: str | None = None
    reason: str | None = None


class ReleaseSummary(ReleaseRef):
    project: ProjectRef
    ticket_count: int
    created_at: str
    published_at: str | None = None
    github_tag_url: str | None = None
    tag_sha: str | None = None
    app_note: ReleaseAppNote


class ReleaseTicket(Response):
    """A member: the snapshot taken at creation, plus the ticket's live status and archive time."""

    id: str
    key: str
    title: str
    kind: Kind
    closed_at: str | None = None
    position: int
    status: Status
    archived_at: str | None = None
    from_outside: bool = False  # CL-856: the title is a requester's


class ReleaseVersioning(Response):
    """The release's snapshot of the repo it was made against (taken when the draft was made)."""

    scheme: ReleaseScheme
    repo: str | None = None  # `owner/name`
    default_branch: str | None = None
    # True for a release older than the snapshot: filled from the target of that day, unproven.
    backfilled: bool = False


class ReleaseChecklistItem(Response):
    step: ChecklistStep
    state: ChecklistState


class PublishRequestInfo(Response):
    """An open publish request: when and by whom (a person)."""

    at: str
    by: PrincipalRef


class ReportGivenUp(Response):
    """The report of this release was not written within seven days, and crewhub stopped trying.
    `blocked`: why an admin cannot have it written now; null when nothing is in the way."""

    since: str
    blocked: Literal["archived", "plugin_removed", "switched_off"] | None = None


class Release(ReleaseSummary):
    body: RichBody | None = None
    body_markdown: str | None = None
    tickets: list[ReleaseTicket]
    carrier: TicketRef
    requested_lead: PrincipalRef
    created_by: PrincipalRef
    published_by: PrincipalRef | None = None
    revision: int
    frozen: bool  # tagged: members and version are locked
    versioning: ReleaseVersioning | None = None  # None = unversioned project
    suggested_version: str | None = None
    checklist: list[ReleaseChecklistItem]
    publish_request: PublishRequestInfo | None = None  # always serialized, null when none is open
    report_given_up: ReportGivenUp | None = None  # CL-955: null unless its report was given up


class ReleaseResponse(Response):
    release: Release


class ReleasesResponse(Page):
    releases: list[ReleaseSummary]


class WhatsNewRelease(ReleaseSummary):
    body_markdown: str | None = None


class WhatsNewResponse(Response):
    releases: list[WhatsNewRelease]


class ReleaseSnapshotTicket(Request):
    """A member the person chose, with the ticket version they saw (the snapshot check)."""

    id: TicketId
    version: Annotated[int, Field(ge=1)]


class CreateReleaseRequest(Request):
    title: ReleaseTitle | None = None
    version: ReleaseVersion | None = None
    tickets: Annotated[list[ReleaseSnapshotTicket], Field(min_length=1, max_length=1000)]

    _version_without_v = field_validator("version", mode="before")(_strip_v)

    @field_validator("tickets")
    @classmethod
    def _no_duplicates(cls, value: list[ReleaseSnapshotTicket]) -> list[ReleaseSnapshotTicket]:
        _distinct([t.id for t in value])
        return value


class PatchReleaseRequest(BodyInput):
    """A field that is absent is left alone. `version` sent as `null` clears it."""

    revision: int
    title: ReleaseTitle | None = None
    version: ReleaseVersion | None = None
    ticket_ids: Annotated[list[TicketId], Field(min_length=1, max_length=1000)] | None = None
    requested_lead_id: PrincipalId | None = None

    _version_without_v = field_validator("version", mode="before")(_strip_v)

    @field_validator("ticket_ids")
    @classmethod
    def _no_duplicate_ids(cls, value: list[str] | None) -> list[str] | None:
        if value is not None:
            _distinct(value)
        return value


class PublishReleaseRequest(Request):
    """`force` is the admin fallback for a lead that is down (an agent never sends it)."""

    revision: int
    force: bool = False


class PublishRequestRequest(Request):
    revision: int


class TagReleaseRequest(Request):
    revision: int
    url: Annotated[str, Field(min_length=1, max_length=2048)]
    sha: CommitSha


class AppNoteRequest(Request):
    """Exactly one of `url` (posted) or `skipped` (the reason); the domain checks it and the URL."""

    revision: int
    url: Annotated[str, Field(min_length=1, max_length=2048)] | None = None
    skipped: Annotated[str, Field(min_length=1, max_length=200)] | None = None
