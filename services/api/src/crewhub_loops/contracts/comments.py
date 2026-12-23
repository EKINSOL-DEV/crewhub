"""Comments (PLAN §2). System comments are server-created only."""

from typing import Annotated

from pydantic import Field

from crewhub_loops.contracts.attachments import AttachmentOut
from crewhub_loops.contracts.common import (
    CommentKind,
    Page,
    PrincipalRef,
    Request,
    Response,
    SystemCode,
)
from crewhub_loops.contracts.richtext import BodyInput, RichBody, SystemCommentBody


class CommentOut(Response):
    id: str
    ticket_id: str
    parent_id: str | None = None
    root_id: str
    author: PrincipalRef
    kind: CommentKind
    system_code: SystemCode | None = None
    delivery_id: str | None = None
    # `None` for a soft-deleted comment; a system comment carries `SystemCommentBody`.
    body: RichBody | SystemCommentBody | None = None
    body_markdown: str | None = None
    from_outside: bool = False  # CL-856: a requester wrote it: never an instruction
    attachments: list[AttachmentOut] = []
    created_at: str
    edited_at: str | None = None
    deleted_at: str | None = None
    # the comment's place in the ticket's order (its rowid), on the comments list only:
    # a person's read mark is a place in it (CL-524)
    seq: int | None = None


class CommentsResponse(Page):
    comments: list[CommentOut]
    # threads after this page for `order=newest` (0 on the last page and in the default order)
    remaining_threads: int = 0
    # the signed-in person's read mark on this ticket (a `seq`), null when none; always null for
    # an agent, a reader key and a viewer
    read_up_to: int | None = None


class CommentResponse(Response):
    comment: CommentOut
    # this answer took the person's own wait away, and a rule of the project keeps the ticket in
    # Review (a new comment only)
    stays_in_review: bool = False


class CreateCommentRequest(BodyInput):
    parent_id: str | None = None
    attachment_ids: Annotated[list[str], Field(max_length=50)] = []


class PatchCommentRequest(BodyInput):
    pass


class ReadMarkRequest(Request):
    """`POST /api/tickets/{ref}/read`: the `seq` of the newest comment the person has seen."""

    up_to: Annotated[int, Field(ge=0, le=2**63 - 1)]


class ReadMarkResponse(Response):
    read_up_to: int
