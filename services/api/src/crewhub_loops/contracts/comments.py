"""Comments (PLAN §2). System comments are server-created only."""

from typing import Annotated, Literal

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

# `text`: a deleted comment, all of it. `older`: a comment that stands, what it said before an edit
EraseWhat = Literal["text", "older"]


class Erased(Response):
    """An admin of crewhub erased this text for good (CL-967)."""

    by: str  # the shown name
    at: str
    answers: bool = False  # it was the comment with the answers of a card, which keeps the others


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
    can_delete: bool = False  # CL-966: the caller may delete it now
    erased: Erased | None = None  # `body` is null then, also of a comment that was not deleted
    can_erase: EraseWhat | None = None  # CL-967: what the caller may erase of it now


class CommentsResponse(Page):
    comments: list[CommentOut]
    # threads after this page for `order=newest` (0 on the last page and in the default order)
    remaining_threads: int = 0
    # the signed-in person's read mark on this ticket (a `seq`), null when none; always null for
    # an agent, a reader key and a viewer
    read_up_to: int | None = None


class CommentResponse(Response):
    comment: CommentOut
    # the person answered on a ticket that waited on them by their own hand and may not move it, so
    # it stays in Review (a new comment only)
    stays_in_review: bool = False
    # then: it waits on whoever had asked them something. False: nobody had, or that one is gone, or
    # a card is still open, and then it goes on waiting on them
    asker_goes_on: bool = False


class CreateCommentRequest(BodyInput):
    parent_id: str | None = None
    attachment_ids: Annotated[list[str], Field(max_length=50)] = []


class PatchCommentRequest(BodyInput):
    pass


class EraseRequest(Request):
    """`editedAt` of the comment (of a question on a card: of its answer) as it was read: nothing is
    erased when it changed since."""

    edited_at: str | None


class EraseCommentRequest(EraseRequest):
    what: EraseWhat


class ReadMarkRequest(Request):
    """`POST /api/tickets/{ref}/read`: the `seq` of the newest comment the person has seen."""

    up_to: Annotated[int, Field(ge=0, le=2**63 - 1)]


class ReadMarkResponse(Response):
    read_up_to: int
