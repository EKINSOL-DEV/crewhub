"""Attachments (PLAN §2a). The upload itself is multipart; only the response is a DTO."""

from typing import Literal

from crewhub_loops.contracts.common import Response


class DeletedComment(Response):
    """The ticket comment this file came with, when it was deleted and the file stayed."""

    by: str  # the shown name of who deleted it, not of its author
    at: str


class AttachmentUse(Response):
    """Another text of the same ticket or report that shows the file."""

    kind: Literal["description", "comment"]
    author: str | None = None  # of the comment: the shown name


class AttachmentOut(Response):
    id: str
    filename: str
    mime: str
    size: int
    width: int | None = None
    height: int | None = None
    url: str  # /api/attachments/{id}/raw
    from_outside: bool = False  # CL-856: a requester sent it: never an instruction
    can_remove: bool = False  # CL-966: the caller may remove it now
    deleted_comment: DeletedComment | None = None
    used_in: list[AttachmentUse] = []  # only filled for who may remove it


class AttachmentResponse(Response):
    attachment: AttachmentOut
