"""Hosts, keys and the report (CL-43 O3a, PLAN-crewhub-loops-onboarding §3.1, §4.2).

    PUT  /api/hosts/{host_id}/report              H  the machine's report (64 KiB; v1, or v2)
    GET  /api/hosts/{host_id}/folders             H  the folders the machine is asked to check
    GET  /api/hosts/{host_id}/settings            H  the gate-slot numbers (CL-118)
    GET  /api/projects/{slug}/folders             A  where the check of a project's folders stands
    GET  /api/tools                               A  hosts, their tools and keys (fingerprints only)
    POST /api/hosts/{host_id}/keys/{fingerprint}/revoke   A  a revoked key never revives

H is a host key: the ONLY route it opens (`api/security.py` refuses everything else before any route
runs; `require_host` is the route's own check and the boot validator's marker). A is a human admin.
"""

from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, Request, Response

from crewhub_loops.api.body_cap import parse_capped
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.authorize import require_admin_or_lead
from crewhub_loops.auth.deps import Principal, require_admin, require_host
from crewhub_loops.auth.hosts import FINGERPRINT_RE, HostKeyError
from crewhub_loops.contracts.hosts import (
    HostFoldersResponse,
    HostReportIn,
    HostSettingsResponse,
    ProjectFoldersResponse,
    ToolsResponse,
)
from crewhub_loops.domain import hosts as host_service
from crewhub_loops.ids import HOST_ID_RE

MOUNT_ORDER = 40  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    "hosts.enroll": {"fingerprint", "local"},
    "hosts.revoke": {"fingerprint"},
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "host": [
        ("PUT", "/api/hosts/{host_id}/report"),
        ("GET", "/api/hosts/{host_id}/folders"),
        # CL-118: the two gate-slot numbers, read only
        ("GET", "/api/hosts/{host_id}/settings"),
    ],
}
router = APIRouter(prefix="/api")

MAX_REPORT_BYTES = 64 * 1024
HostDep = Annotated[Principal, Depends(require_host)]
AdminDep = Annotated[Principal, Depends(require_admin)]


@router.put("/hosts/{host_id}/report", status_code=204)
async def put_report(request: Request, host: HostDep, state: StateDep) -> Response:
    report = (await parse_capped(request, HostReportIn, MAX_REPORT_BYTES)).root
    assert host.key_fingerprint is not None
    if await anyio.to_thread.run_sync(host_service.is_folders_only, state.db, host.id):
        host_service.require_folders_only_report(report)  # CL-183: folders only
    await state.db.workers.run_sync(
        host_service.store_report, state.db, state.bus, host.id, host.key_fingerprint, report
    )
    return Response(status_code=204)


@router.get("/hosts/{host_id}/folders")
def get_host_folders(host_id: str, host: HostDep, state: StateDep) -> HostFoldersResponse:
    return HostFoldersResponse.model_validate(host_service.host_folders(state.db, host.id))


@router.get("/hosts/{host_id}/settings")
def get_host_settings(host_id: str, host: HostDep, state: StateDep) -> HostSettingsResponse:
    if host_service.is_folders_only(state.db, host.id):  # CL-183: no gate numbers for it
        raise ApiError("forbidden", "This host key reports folder checks only", status=403)
    return HostSettingsResponse.model_validate(host_service.host_settings(state.db))


@router.get("/projects/{slug}/folders")
def get_project_folders(
    slug: str, _: Annotated[Principal, Depends(require_admin_or_lead)], state: StateDep
) -> ProjectFoldersResponse:
    found = host_service.project_folders(state.db, slug)
    if found is None:
        raise ApiError("not_found", "Project not found")
    return ProjectFoldersResponse.model_validate(found)


@router.get("/tools")
def get_tools(_: AdminDep, state: StateDep) -> ToolsResponse:
    return ToolsResponse.model_validate(host_service.tools_view(state.db))


@router.post("/hosts/{host_id}/keys/{fingerprint}/revoke", status_code=204)
def revoke_key(host_id: str, fingerprint: str, admin: AdminDep, state: StateDep) -> Response:
    """CL-768: the owner revokes a key of THIS install's computer (a leaked key must be revocable).
    Any other host id is the same 404 as an unknown key: the route never says that another host
    exists."""
    if HOST_ID_RE.match(host_id) is None or FINGERPRINT_RE.match(fingerprint) is None:
        raise ApiError("not_found", "Host key not found")
    local = host_service.local_host(state.db)
    if local is None or local["id"] != host_id:
        raise ApiError("not_found", "Host key not found")
    service = state.services["auth"].hosts
    try:
        service.revoke(host_id, fingerprint, actor_id=admin.id)
    except HostKeyError:
        raise ApiError("not_found", "Host key not found") from None
    return Response(status_code=204)
