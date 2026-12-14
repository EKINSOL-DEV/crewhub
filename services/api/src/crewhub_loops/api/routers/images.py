"""Router `images` (CL-583, CL-584): the picture of a project (its icon) and of an agent (instead
of the letter).

    PUT    /api/projects/{slug}/image   O  multipart `file` (PNG, JPEG or WebP, at most 1 MB);
    stored as a 128 x 128 PNG; answers {imageUrl}
    DELETE /api/projects/{slug}/image   O  removes it (204, also when there was none)
    GET    /api/projects/{slug}/image      every signed-in principal (like the project itself):
    the stored PNG, with safe headers
    ... the same three for /api/agents/{name}/image

O is the owner's own signed-in session only. The upload is bounded by the admission gate
(`uploads.gate`: a length, at most 1 MB + the multipart's own bytes, the in-flight budget);
without the gate the handler refuses to run.
The logic is `uploads.entity_images`."""

import re

from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.attachments import UploadsDep, _boundary
from crewhub_loops.api.state import get_state
from crewhub_loops.auth.deps import PrincipalDep
from crewhub_loops.contracts.images import ImageResponse
from crewhub_loops.uploads import entity_images
from crewhub_loops.uploads.gate import CHARGED_MARK, GATE_MARK

MOUNT_ORDER = 460  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    "agents.image": {"imageId", "op"},
    # CL-583/584: the owner set or removed the picture of a project (its icon) or of an agent
    "projects.image": {"imageId", "op"},
}
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "agent_administration": [
        # CL-584: the owner's session only (the domain refuses everyone else)
        ("PUT", "/api/agents/{name}/image"),
        ("DELETE", "/api/agents/{name}/image"),
        # CL-583: the same
        ("PUT", "/api/projects/{slug}/image"),
        ("DELETE", "/api/projects/{slug}/image"),
    ],
}
router = APIRouter(prefix="/api")

CSP = "default-src 'none'; sandbox"
_ETAG = re.compile(r'(?:W/)?"([^"]*)"')


async def _put(
    kind: str, name: str, request: Request, principal: PrincipalDep, service: UploadsDep
) -> ImageResponse:
    if not request.scope.get("state", {}).get(
        GATE_MARK
    ):  # fail closed: the gate is what bounds the body and the concurrency
        raise ApiError("internal_error", "The upload gate is not installed")
    owner = get_state(request).settings.owner_user_id
    entity_images.precheck(
        service, principal, owner, kind, name
    )  # who and which, before a byte is read (a refused caller costs nothing)
    if not request.scope["state"].get(CHARGED_MARK):
        service.charge_attempt(principal)
    boundary = _boundary(request)
    received = await service.receive_image(request.stream(), boundary)
    url = await entity_images.set_image(service, principal, owner, kind, name, received)
    return ImageResponse(image_url=url)


def _delete(
    kind: str, name: str, request: Request, principal: PrincipalDep, service: UploadsDep
) -> Response:
    entity_images.remove_image(
        service, principal, get_state(request).settings.owner_user_id, kind, name
    )
    return Response(status_code=204)


def _get(
    kind: str, name: str, request: Request, _principal: PrincipalDep, service: UploadsDep
) -> Response:
    row = entity_images.current(service, kind, name)
    if row is None:
        raise ApiError("not_found", "No image")
    service.ensure_readable(row)
    etag = f'"{row.id}"'
    wanted = request.headers.get("if-none-match", "")
    headers = {
        "ETag": etag,
        "Content-Disposition": 'inline; filename="image.png"',
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": CSP,
        # the cache headers change with the picture: the ETag is its id, and the id is in the URL
        # (`?v=`). The global `no-store` of /api (api/security.py) stays: the browser asks again
    }
    if any(m.group(1) == row.id for m in _ETAG.finditer(wanted)):
        return Response(status_code=304, headers=headers)
    return StreamingResponse(
        service.read_chunks(row),
        media_type="image/png",
        headers={**headers, "Content-Length": str(row.size)},
    )


@router.put("/projects/{slug}/image")
async def put_project_image(
    slug: str, request: Request, principal: PrincipalDep, service: UploadsDep
) -> ImageResponse:
    return await _put("project", slug, request, principal, service)


@router.delete("/projects/{slug}/image", status_code=204)
def delete_project_image(
    slug: str, request: Request, principal: PrincipalDep, service: UploadsDep
) -> Response:
    return _delete("project", slug, request, principal, service)


@router.get("/projects/{slug}/image")
def get_project_image(
    slug: str, request: Request, principal: PrincipalDep, service: UploadsDep
) -> Response:
    return _get("project", slug, request, principal, service)


@router.put("/agents/{name}/image")
async def put_agent_image(
    name: str, request: Request, principal: PrincipalDep, service: UploadsDep
) -> ImageResponse:
    return await _put("agent", name, request, principal, service)


@router.delete("/agents/{name}/image", status_code=204)
def delete_agent_image(
    name: str, request: Request, principal: PrincipalDep, service: UploadsDep
) -> Response:
    return _delete("agent", name, request, principal, service)


@router.get("/agents/{name}/image")
def get_agent_image(
    name: str, request: Request, principal: PrincipalDep, service: UploadsDep
) -> Response:
    return _get("agent", name, request, principal, service)
