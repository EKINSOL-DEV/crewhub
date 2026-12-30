"""Team overview (PLAN §2): `GET /api/team` for humans and agents, `PUT /api/team/snapshot` for the
`team-probe` agent (role `probe`)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError

from crewhub_loops.api.body_cap import parse_capped
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_agent_role, require_user
from crewhub_loops.contracts.team import TeamSnapshot
from crewhub_loops.domain import runtime
from crewhub_loops.domain.team import (
    MAX_BODY_BYTES,
    MAX_INPUTS_BODY_BYTES,
    InputsIn,
    SnapshotIn,
    load_snapshot,
    store_inputs,
    store_snapshot,
)

MOUNT_ORDER = 530  # CL-592.1: where create_app mounts this router (today's order)
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "system_role": [
        ("PUT", "/api/team/inputs"),
        ("PUT", "/api/team/runtime"),
        ("PUT", "/api/team/snapshot"),
    ],
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "viewer_read": [
        ("GET", "/api/team"),
    ],
    "probe_write": [
        ("PUT", "/api/team/inputs"),
        ("PUT", "/api/team/runtime"),
        ("PUT", "/api/team/snapshot"),
    ],
}
router = APIRouter(prefix="/api")


async def _read_capped(request: Request, cap: int) -> bytes:
    """The body, or 413 as soon as it (declared or streamed) is over `cap` bytes."""
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            too_big = int(declared) > cap
        except ValueError:
            raise ApiError("validation_error", "Invalid Content-Length") from None
        if too_big:
            raise ApiError("payload_too_large", f"The request body is limited to {cap} bytes")
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > cap:
            raise ApiError("payload_too_large", f"The request body is limited to {cap} bytes")
    return bytes(buf)


@router.get("/team", dependencies=[Depends(require_user)])
def get_team(state: StateDep) -> TeamSnapshot:
    """The last snapshot; `{ts: "", sessions: []}` until the probe has reported once."""
    return load_snapshot(state.db)


@router.put("/team/snapshot", status_code=204)
async def put_team_snapshot(
    request: Request,
    state: StateDep,
    principal: Annotated[Principal, Depends(require_agent_role("probe"))],
) -> Response:
    raw = await _read_capped(request, MAX_BODY_BYTES)
    try:
        snapshot = SnapshotIn.model_validate_json(raw)
    except ValidationError as exc:
        errors = [
            {"loc": ("body", *err["loc"]), "msg": err["msg"], "type": err["type"]}
            for err in exc.errors(include_url=False, include_context=False, include_input=False)
        ]
        raise RequestValidationError(errors) from None
    await state.db.workers.run_in_threadpool(
        store_snapshot, state.db, state.bus, principal.id, snapshot
    )
    return Response(status_code=204)


@router.put("/team/inputs", status_code=204)
async def put_team_inputs(
    request: Request,
    state: StateDep,
    principal: Annotated[Principal, Depends(require_agent_role("probe"))],
) -> Response:
    """Lanes whose input box holds text or could not be read: ids, a hash and a length."""
    raw = await _read_capped(request, MAX_INPUTS_BODY_BYTES)
    try:
        payload = InputsIn.model_validate_json(raw)
    except ValidationError as exc:
        errors = [
            {"loc": ("body", *err["loc"]), "msg": err["msg"], "type": err["type"]}
            for err in exc.errors(include_url=False, include_context=False, include_input=False)
        ]
        raise RequestValidationError(errors) from None
    await state.db.workers.run_in_threadpool(
        store_inputs, state.db, state.bus, principal.id, payload
    )
    return Response(status_code=204)


@router.put("/team/runtime", status_code=204)
async def put_team_runtime(
    request: Request,
    state: StateDep,
    principal: Annotated[Principal, Depends(require_agent_role("probe"))],
) -> Response:
    """Allowlisted runtime values only; no argv, environment, screen or inventory mutations."""
    try:
        payload = await parse_capped(request, runtime.RuntimeIn, runtime.MAX_BODY_BYTES)
    except RequestValidationError:
        # Unknown property names in ValidationError.loc are attacker-controlled and may be secrets.
        raise ApiError("validation_error", "Invalid runtime observation payload") from None
    await state.db.workers.run_in_threadpool(
        runtime.store_runtime,
        state.db,
        state.bus,
        principal.id,
        payload,
        owner_user_id=state.settings.owner_user_id,
    )
    return Response(status_code=204)
