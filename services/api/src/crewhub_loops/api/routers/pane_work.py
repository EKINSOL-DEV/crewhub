"""CL-532 slice B: the host's side of the pane channel (domain/pane_channel.py). The machine that
holds an agent's
pane (its lane's `host_id`) reads the work of its OWN leases and answers it. The items are a closed
set: `read`, `key`, `text`, `trust`.

    POST /api/hosts/{host_id}/pane-work                 H  the open leases of this host and its
    oldest item (once)
    POST /api/hosts/{host_id}/pane-work/{work_id}/answer H  the screen (or a refusal word), the
    binding echoed whole
    POST /api/hosts/{host_id}/pane-work/{lease_id}/check H  is this lease still live and this
    host's (yes/no word)

H is the machine's host key, for its own host id only (`api/security.py` lists the three routes).
Nothing here is
stored; the screen is in no log and no audit row. The answer body is read capped (413) and parsed
strictly (422).
"""

from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, Request, Response
from pydantic import ValidationError

from crewhub_loops.api.body_cap import read_capped_body
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_host
from crewhub_loops.contracts.pane_channel import (
    MAX_ANSWER_BYTES,
    PaneAnswerIn,
    PaneCheckIn,
    PaneCheckOut,
    PaneWorkOut,
    PaneWorkResponse,
    PollIn,
)
from crewhub_loops.domain import pane_service

MOUNT_ORDER = 110  # CL-592.1: where create_app mounts this router (today's order)
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "host": [
        # CL-532 slice B: the pane channel (read only): the open leases and the next
        # item, its answer,
        # and the lease check
        ("POST", "/api/hosts/{host_id}/pane-work"),
        ("POST", "/api/hosts/{host_id}/pane-work/{work_id}/answer"),
        ("POST", "/api/hosts/{host_id}/pane-work/{lease_id}/check"),
    ],
}
router = APIRouter(prefix="/api")
HostDep = Annotated[Principal, Depends(require_host)]
NO_STORE = {"Cache-Control": "private, no-store"}


@router.post("/hosts/{host_id}/pane-work")
async def pane_work(
    host_id: str, body: PollIn, response: Response, host: HostDep, state: StateDep
) -> PaneWorkResponse:
    """A POST because a host key's routes carry no query string: the body holds `boot`, the host
    process's own token (a new one means it restarted and keeps no claimed send)."""
    response.headers.update(NO_STORE)
    leases, items = await anyio.to_thread.run_sync(pane_service.poll, state, host.id, body.boot)
    return PaneWorkResponse(leases=leases, items=[PaneWorkOut.model_validate(i) for i in items])


@router.post("/hosts/{host_id}/pane-work/{work_id}/answer", status_code=204)
async def answer_pane_work(
    host_id: str, work_id: str, request: Request, host: HostDep, state: StateDep
) -> Response:
    raw = await read_capped_body(request, MAX_ANSWER_BYTES)
    try:
        body = PaneAnswerIn.model_validate_json(raw)
    except ValidationError:
        raise ApiError(
            "validation_error", "The answer does not match the wire shape", status=422
        ) from None
    await anyio.to_thread.run_sync(
        pane_service.answer,
        state,
        host.id,
        work_id,
        body.binding.model_dump(),
        body.word,
        body.lines,
        body.hint,
    )
    return Response(status_code=204, headers=NO_STORE)


@router.post("/hosts/{host_id}/pane-work/{lease_id}/check")
async def check_lease(
    host_id: str,
    lease_id: str,
    response: Response,
    host: HostDep,
    state: StateDep,
    body: PaneCheckIn | None = None,
) -> PaneCheckOut:
    """With `work` (before each dispatch of a send) the item must be this lease's, claimed, in
    time, and input on."""
    response.headers.update(NO_STORE)
    ok = await anyio.to_thread.run_sync(
        pane_service.check, state, host.id, lease_id, None if body is None else body.work
    )
    return PaneCheckOut(word="ok" if ok else "ended")
