"""CL-532: the owner's view of ONE agent's pane and, with input on, its closed key, text and
trust sends (contracts/pane_channel.py, domain/pane_channel.py).

    POST /api/agents/{name}/terminal                       O  open a view (a lease)
    POST /api/agents/{name}/terminal/{lease}/read          O  the newest snapshot; asks the host
    for the next
    POST /api/agents/{name}/terminal/{lease}/heartbeat     O  renew (the page is visible)
    POST /api/agents/{name}/terminal/{lease}/activity      O  the owner clicked, typed or tapped
    POST /api/agents/{name}/terminal/{lease}/input         O  the one "Enable input" tap
    POST /api/agents/{name}/terminal/{lease}/key|text|trust O  one closed send (input must be on)
    POST /api/agents/{name}/terminal/{lease}/close         O  end it

O is the signed-in OWNER session with an Origin (`require_owner_session`), on EVERY route, reads
included
(a screen may show a secret): an agent key, a reader, a viewer, a host key or another person is
refused. A
read is a POST so that the browser sends its Origin. Every answer is `Cache-Control: private, no-
store`.
The agent's lane must name a computer (`host_id`, set only by that computer's own key) that holds
the pane.
"""

from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, Request, Response

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_owner_session
from crewhub_loops.auth.service import SESSION_COOKIE, token_hash
from crewhub_loops.contracts.pane_channel import (
    KeyIn,
    LeaseOut,
    OpenIn,
    ReadOut,
    SnapshotOut,
    TextIn,
)
from crewhub_loops.domain import pane_service
from crewhub_loops.domain.agent_access import require_owner
from crewhub_loops.domain.pane_channel import IDLE_S, LEASE_S, REFRESH_S

MOUNT_ORDER = 100  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    "terminal.close": {"reads"},
    "terminal.input_on": set(),
    "terminal.key": {"word"},
    # CL-532 slice B: the owner's view of an agent's terminal: opened, closed (how, and how many
    # reads: never a
    # screen); the later slices' sends write a key word, a text LENGTH or a trust outcome, never
    # the text
    "terminal.open": set(),
    "terminal.text": {"length"},
    "terminal.trust": {"outcome"},
}
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "agent_administration": [
        # CL-532 slice B: the owner's read-only view of an agent's pane (owner session +
        # Origin on
        # every route)
        ("POST", "/api/agents/{name}/terminal"),
        ("POST", "/api/agents/{name}/terminal/{lease}/read"),
        ("POST", "/api/agents/{name}/terminal/{lease}/heartbeat"),
        ("POST", "/api/agents/{name}/terminal/{lease}/activity"),
        ("POST", "/api/agents/{name}/terminal/{lease}/close"),
        # CL-532 slice D: input (the owner's one tap), a key, one text line
        ("POST", "/api/agents/{name}/terminal/{lease}/input"),
        ("POST", "/api/agents/{name}/terminal/{lease}/key"),
        ("POST", "/api/agents/{name}/terminal/{lease}/text"),
        # CL-532 slice E
        ("POST", "/api/agents/{name}/terminal/{lease}/trust"),
    ],
}
router = APIRouter(prefix="/api")
OwnerDep = Annotated[Principal, Depends(require_owner_session)]
NO_STORE = {"Cache-Control": "private, no-store"}


def _session_of(request: Request) -> str:
    cookie = request.cookies.get(SESSION_COOKIE)
    if not cookie:
        raise ApiError("unauthenticated", "Authentication required")
    return token_hash(cookie)


@router.post("/agents/{name}/terminal", status_code=201)
async def open_view(
    name: str,
    request: Request,
    response: Response,
    principal: OwnerDep,
    state: StateDep,
    body: OpenIn | None = None,
) -> LeaseOut:
    response.headers.update(NO_STORE)
    owner_session = _session_of(request)
    await anyio.to_thread.run_sync(
        require_owner, state.db, principal.id, state.settings.owner_user_id
    )
    lease = await state.db.workers.run_sync(
        pane_service.open_view,
        state,
        principal.id,
        owner_session,
        name,
        body is not None and body.take_over,
    )
    return LeaseOut(
        lease=lease.id,
        agent=lease.agent,
        expires_in_s=LEASE_S,
        idle_close_s=IDLE_S,
        refresh_s=REFRESH_S,
    )


@router.post("/agents/{name}/terminal/{lease}/read")
async def read_view(
    name: str,
    lease: str,
    request: Request,
    response: Response,
    principal: OwnerDep,
    state: StateDep,
) -> ReadOut:
    response.headers.update(NO_STORE)
    found, input_on = await state.db.workers.run_sync(
        pane_service.read_view, state, _session_of(request), name, lease
    )
    return ReadOut(
        snapshot=None if found is None else SnapshotOut.model_validate(found), input=input_on
    )


@router.post("/agents/{name}/terminal/{lease}/heartbeat", status_code=204)
async def heartbeat_view(
    name: str, lease: str, request: Request, principal: OwnerDep, state: StateDep
) -> Response:
    await state.db.workers.run_sync(
        pane_service.touch_view, state, _session_of(request), name, lease, False
    )
    return Response(status_code=204, headers=NO_STORE)


@router.post("/agents/{name}/terminal/{lease}/activity", status_code=204)
async def activity_view(
    name: str, lease: str, request: Request, principal: OwnerDep, state: StateDep
) -> Response:
    await state.db.workers.run_sync(
        pane_service.touch_view, state, _session_of(request), name, lease, True
    )
    return Response(status_code=204, headers=NO_STORE)


@router.post("/agents/{name}/terminal/{lease}/input", status_code=204)
async def enable_input(
    name: str, lease: str, request: Request, principal: OwnerDep, state: StateDep
) -> Response:
    """The owner's ONE "Enable input" tap for this view session (logged)."""
    await state.db.workers.run_sync(
        pane_service.enable_input, state, principal.id, _session_of(request), name, lease
    )
    return Response(status_code=204, headers=NO_STORE)


@router.post("/agents/{name}/terminal/{lease}/key", status_code=204)
async def send_key(
    name: str, lease: str, body: KeyIn, request: Request, principal: OwnerDep, state: StateDep
) -> Response:
    await state.db.workers.run_sync(
        pane_service.send, state, _session_of(request), name, lease, "key", body.key
    )
    return Response(status_code=204, headers=NO_STORE)


@router.post("/agents/{name}/terminal/{lease}/text", status_code=204)
async def send_text(
    name: str, lease: str, body: TextIn, request: Request, principal: OwnerDep, state: StateDep
) -> Response:
    await state.db.workers.run_sync(
        pane_service.send, state, _session_of(request), name, lease, "text", body.text
    )
    return Response(status_code=204, headers=NO_STORE)


@router.post("/agents/{name}/terminal/{lease}/trust", status_code=204)
async def answer_trust(
    name: str, lease: str, request: Request, principal: OwnerDep, state: StateDep
) -> Response:
    """The closed `trust` item (CL-532 slice E): the owner's ONE click on the folder-trust question.
    No body: the key sequence is the host's (the merged `answer_trust`), never the page's. Refused
    unless input is on and the host's last read said the question is on the screen."""
    await state.db.workers.run_sync(
        pane_service.send, state, _session_of(request), name, lease, "trust", ""
    )
    return Response(status_code=204, headers=NO_STORE)


@router.post("/agents/{name}/terminal/{lease}/close", status_code=204)
async def close_view(
    name: str, lease: str, request: Request, principal: OwnerDep, state: StateDep
) -> Response:
    await state.db.workers.run_sync(
        pane_service.close_view, state, _session_of(request), name, lease
    )
    return Response(status_code=204, headers=NO_STORE)
