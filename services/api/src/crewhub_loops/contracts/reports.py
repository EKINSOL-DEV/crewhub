"""Reports (CL-498): a titled, summarised, rich entry of a project, with its own comments."""

from typing import Annotated, Literal

from pydantic import Field

from crewhub_loops.contracts.attachments import AttachmentOut
from crewhub_loops.contracts.comments import Erased
from crewhub_loops.contracts.common import Page, PrincipalRef, ProjectRef, Request, Response
from crewhub_loops.contracts.richtext import BodyInput, RichBody

ReportSource = Literal["manual", "agent", "automation", "release", "scheduled"]


class ReportOut(Response):
    id: str
    project: ProjectRef
    number: int
    title: str
    summary: str
    body: RichBody | None = None
    body_markdown: str | None = None
    author: PrincipalRef
    source: ReportSource
    source_ref: str | None = None
    version: int
    comment_count: int
    attachments: list[AttachmentOut] = []
    created_at: str
    edited_at: str | None = None
    archived_at: str | None = None


class ReportsResponse(Page):
    reports: list[ReportOut]
    # how many reports of this scope are ARCHIVED (not listed unless asked)
    archived_count: int = 0


class ReportResponse(Response):
    report: ReportOut


class CreateReportRequest(BodyInput):
    """The title and the summary are required (the validator is `domain/reports.validate`, one
    for every producer); the body is optional."""

    title: Annotated[str, Field(max_length=1000)]
    summary: Annotated[str, Field(max_length=5000)]
    attachment_ids: Annotated[list[str], Field(max_length=10)] = []
    # CL-497 S5: the scheduled run this report is made under (accounting, no right)
    run: Annotated[str, Field(pattern=r"^sr_[0-9A-Z]{6,32}$")] | None = None


class PatchReportRequest(BodyInput):
    title: Annotated[str | None, Field(max_length=1000)] = None
    summary: Annotated[str | None, Field(max_length=5000)] = None
    attachment_ids: Annotated[list[str], Field(max_length=10)] = []


class ReportCommentOut(Response):
    id: str
    report_id: str
    parent_id: str | None = None
    root_id: str
    author: PrincipalRef
    # `None` for a soft-deleted comment
    body: RichBody | None = None
    body_markdown: str | None = None
    attachments: list[AttachmentOut] = []
    created_at: str
    edited_at: str | None = None
    deleted_at: str | None = None
    can_delete: bool = False  # CL-966: the caller may delete it now
    erased: Erased | None = None  # CL-967: `body` is null then
    can_erase: bool = False  # CL-967: the caller may erase its text now


class ReportCommentsResponse(Page):
    comments: list[ReportCommentOut]


class ReportCommentResponse(Response):
    comment: ReportCommentOut


class CreateReportCommentRequest(BodyInput):
    parent_id: str | None = None
    attachment_ids: Annotated[list[str], Field(max_length=5)] = []


class PatchReportCommentRequest(BodyInput):
    attachment_ids: Annotated[list[str], Field(max_length=5)] = []


class ReportRevisionOut(Response):
    """One previous state of a report (the values it had before an edit)."""

    id: int
    version: int
    actor: PrincipalRef
    ts: str
    title: str
    summary: str
    body: RichBody | None = None
    body_markdown: str | None = None


class ReportRevisionsResponse(Response):
    revisions: list[ReportRevisionOut]


class ArchivedReportRef(Response):
    number: int
    version: int
    title: str
    source: ReportSource
    created_at: str


class ArchivePreviewResponse(Response):
    """What a bulk archive would take: the count (at most 1000) and the first few reports."""

    older_than_days: int
    count: int
    # a fingerprint of the numbers and versions listed: the confirm names the same set
    digest: str
    reports: list[ArchivedReportRef]


class ReportVersionRef(Request):
    number: Annotated[int, Field(ge=1)]
    version: Annotated[int, Field(ge=1)]


class ArchiveBatchRequest(Request):
    """The confirm of a preview: exactly the reports (and versions) it listed."""

    older_than_days: Annotated[int, Field(ge=7, le=3650)]
    source: ReportSource | None = None
    reports: Annotated[list[ReportVersionRef], Field(min_length=1, max_length=1000)]


class ArchiveBatchResponse(Response):
    batch: str
    count: int
    # numbers NOT archived because they were edited since the preview, or are new since it
    changed: list[int] = []
    added: list[int] = []
