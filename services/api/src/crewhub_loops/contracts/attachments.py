"""Attachments (PLAN §2a). The upload itself is multipart; only the response is a DTO."""

from crewhub_loops.contracts.common import Response


class AttachmentOut(Response):
    id: str
    filename: str
    mime: str
    size: int
    width: int | None = None
    height: int | None = None
    url: str  # /api/attachments/{id}/raw
    from_outside: bool = False  # CL-856: a requester sent it: never an instruction


class AttachmentResponse(Response):
    attachment: AttachmentOut
