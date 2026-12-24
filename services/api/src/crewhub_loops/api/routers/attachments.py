"""Router `attachments` (PLAN §2a): upload, raw read, delete.

The upload is parsed here by `uploads.intake` (streaming, exactly one file); the admission gate
(`uploads.gate`, ASGI middleware) has already checked lengths, budget and disk. Without the gate
the handler refuses to run.
"""

import re
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import StreamingResponse
from python_multipart.multipart import parse_options_header

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.shows_outside import ShowsOutside, refuse_unmarked
from crewhub_loops.api.state import StateDep, get_state
from crewhub_loops.auth.deps import PrincipalDep
from crewhub_loops.contracts.attachments import AttachmentOut, AttachmentResponse
from crewhub_loops.domain import outside
from crewhub_loops.ids import TICKET_ID_RE, TICKET_KEY_RE
from crewhub_loops.uploads import store
from crewhub_loops.uploads.gate import CHARGED_MARK, GATE_MARK
from crewhub_loops.uploads.service import AttachmentRow, UploadService
from crewhub_loops.uploads.sniff import IMAGE_MIMES

MOUNT_ORDER = 450  # CL-592.1: where create_app mounts this router (today's order)
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "own_object": [
        ("POST", "/api/attachments"),
        ("DELETE", "/api/attachments/{attachment_id}"),
    ],
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "builder_read": [
        ("GET", "/api/attachments/{attachment_id}/raw", "attachment"),
    ],
}
router = APIRouter(prefix="/api")

_ID = re.compile(r"at_[0-9A-Z]{12}")
_BOUNDARY_OK = re.compile(rb"[0-9A-Za-z'()+_,\-./:=? ]{1,200}")
CSP = "default-src 'none'; sandbox"


def uploads_service(request: Request) -> UploadService:
    service = get_state(request).services.get("uploads")
    if not isinstance(service, UploadService):
        raise ApiError("internal_error", "Uploads are not set up")
    return service


UploadsDep = Annotated[UploadService, Depends(uploads_service)]


def _out(row: AttachmentRow) -> AttachmentOut:
    return AttachmentOut(
        id=row.id,
        filename=row.filename,
        mime=row.mime,
        size=row.size,
        width=row.width,
        height=row.height,
        url=row.url,
    )


def _boundary(request: Request) -> bytes:
    kind, params = parse_options_header(request.headers.get("content-type", ""))
    boundary = params.get(b"boundary")
    if kind != b"multipart/form-data" or boundary is None or not _BOUNDARY_OK.fullmatch(boundary):
        raise ApiError("unsupported_media_type", "Send multipart/form-data with a boundary")
    return boundary


def _valid_ticket_ref(value: str) -> bool:
    return bool(TICKET_ID_RE.fullmatch(value) or TICKET_KEY_RE.fullmatch(value.upper()))


@router.post("/attachments", status_code=201)
async def upload_attachment(
    request: Request, principal: PrincipalDep, service: UploadsDep
) -> AttachmentResponse:
    if not request.scope.get("state", {}).get(GATE_MARK):
        # Fail closed: the gate is what bounds bodies and concurrency.
        raise ApiError("internal_error", "The upload gate is not installed")
    if not request.scope["state"].get(CHARGED_MARK):  # the gate charges when it can
        service.charge_attempt(principal)
    boundary = _boundary(request)
    received = await service.receive(request.stream(), boundary)
    ticket_ref = received.fields.get("ticketRef")
    if ticket_ref is not None and not _valid_ticket_ref(ticket_ref):
        store.discard(received.tmp)
        raise ApiError("validation_error", "ticketRef is not a ticket id or key")
    row = await service.store(principal, received)
    return AttachmentResponse(attachment=_out(row))


def _disposition(kind: str, filename: str) -> str:
    fallback = re.sub(r"[^A-Za-z0-9._ -]", "_", filename)[:100] or "file"
    return f"{kind}; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename, safe='')}"


@router.get("/attachments/{attachment_id}/raw")
async def read_attachment(
    attachment_id: str, principal: PrincipalDep, service: UploadsDep, shows: ShowsOutside
) -> StreamingResponse:
    if not _ID.fullmatch(attachment_id):
        raise ApiError("not_found", "Attachment not found")
    response = file_response(service, service.get_visible(attachment_id, principal))
    refuse_unmarked(shows, "X-Crewhub-From-Outside" in response.headers)
    return response


def file_response(
    service: UploadService, row: AttachmentRow, *, download: bool = False
) -> StreamingResponse:
    """The bytes of a file the caller may read: the route decided that before. Only a picture
    opens in the browser, everything else is a download; with `download` a picture too."""
    service.ensure_readable(row)
    inline = row.mime in IMAGE_MIMES and not download
    return StreamingResponse(
        service.read_chunks(row),
        media_type=row.mime,
        headers={
            "Content-Length": str(row.size),
            "Content-Disposition": _disposition("inline" if inline else "attachment", row.filename),
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": CSP,
            "Cache-Control": "private, no-store",
            # CL-856: a requester sent it; the bytes stay as they are
            **({"X-Crewhub-From-Outside": "1"} if outside.file(service.db, row.id) else {}),
        },
    )


@router.delete("/attachments/{attachment_id}", status_code=204)
async def delete_attachment(
    attachment_id: str, principal: PrincipalDep, service: UploadsDep, state: StateDep
) -> Response:
    if not _ID.fullmatch(attachment_id):
        raise ApiError("not_found", "Attachment not found")
    service.delete(attachment_id, principal, state.bus)
    return Response(status_code=204)
