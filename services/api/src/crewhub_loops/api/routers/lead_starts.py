"""Lead-start requests (CL-233 step 2c, domain/lead_starts.py).

    POST /api/agents/{name}/start-request    O  the owner asks for a lead that is gone to be started
    GET  /api/agents/{name}/start-request    S  the newest request of that lead and its answer
    GET  /api/hosts/{host_id}/lead-starts    H  the requests this machine is asked to start (claims)
    POST /api/hosts/{host_id}/lead-starts/{request_id}/answer    H  how a start went: ONE fixed word

O is the owner (any other person is 403 `owner_only`, an agent key 403 `forbidden`), S any
signed-in principal, H the machine's host key (`api/security.py` lists the two routes it opens).
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Response
from starlette.concurrency import run_in_threadpool

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_host, require_human, require_user
from crewhub_loops.contracts.lead_starts import (
    FirstKeyIn,
    HostLeadStart,
    HostLeadStartsResponse,
    LeadStartAnswerIn,
    LeadStartOut,
    LeadStartResponse,
)
from crewhub_loops.domain import lead_starts
from crewhub_loops.domain.agent_access import is_owner

MOUNT_ORDER = 160  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    "lead.first_key_by_host": {"fingerprint", "host", "request"},
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "host": [
        # CL-233 2c: the machine reads the lead-start requests the owner made and
        # answers each
        # with ONE fixed word; nothing else
        ("GET", "/api/hosts/{host_id}/lead-starts"),
        ("POST", "/api/hosts/{host_id}/lead-starts/{request_id}/answer"),
        # CL-421: the digest of a wizard lead's first key, once
        ("POST", "/api/hosts/{host_id}/lead-starts/{request_id}/first-key"),
    ],
}
router = APIRouter(prefix="/api")

HumanDep = Annotated[Principal, Depends(require_human)]
UserDep = Annotated[Principal, Depends(require_user)]
HostDep = Annotated[Principal, Depends(require_host)]


@router.post("/agents/{name}/start-request", status_code=202)
async def request_start(name: str, person: HumanDep, state: StateDep) -> LeadStartResponse:
    # CL-477: starting a lead on a computer is an owner action, like the other host-acting routes.
    # Every person who is not the owner gets the same refusal; an agent key is refused by HumanDep.
    owner = await run_in_threadpool(is_owner, state.db, person.id, state.settings.owner_user_id)
    if not owner:
        raise ApiError("owner_only", "Only the owner may do this")
    made = await state.db.workers.run_in_threadpool(
        lead_starts.request_start, state.db, name, person.id
    )
    return LeadStartResponse(request=LeadStartOut.model_validate(made))


@router.get("/agents/{name}/start-request")
async def get_start_request(name: str, _: UserDep, state: StateDep) -> LeadStartResponse:
    found = await run_in_threadpool(lead_starts.last_request, state.db, name)
    if found is not None and found["state"] != "answered":
        held = await run_in_threadpool(lead_starts.is_held, state.db, name)
        found = {**found, "held": "clone" if held else None}
    return LeadStartResponse(request=None if found is None else LeadStartOut.model_validate(found))


@router.get("/hosts/{host_id}/lead-starts")
async def host_lead_starts(host_id: str, host: HostDep, state: StateDep) -> HostLeadStartsResponse:
    rows = await state.db.workers.run_sync(lead_starts.open_for_host, state.db, host.id)
    return HostLeadStartsResponse(requests=[HostLeadStart.model_validate(r) for r in rows])


@router.post("/hosts/{host_id}/lead-starts/{request_id}/answer", status_code=204)
async def host_lead_start_answer(
    host_id: str, request_id: str, body: LeadStartAnswerIn, host: HostDep, state: StateDep
) -> Response:
    await state.db.workers.run_sync(
        lead_starts.answer, state.db, state.bus, host.id, request_id, body.answer, body.pane
    )
    return Response(status_code=204)


@router.post("/hosts/{host_id}/lead-starts/{request_id}/first-key", status_code=204)
async def host_lead_first_key(
    host_id: str, request_id: str, body: FirstKeyIn, host: HostDep, state: StateDep
) -> Response:
    """CL-421: the machine that claimed a request the owner's wizard click made registers the digest
    of that lead's first key: once, within ten minutes, only for a lead that never had a key."""
    await state.db.workers.run_sync(
        lead_starts.register_first_key, state.db, state.bus, host.id, request_id, body.digest
    )
    return Response(status_code=204)
