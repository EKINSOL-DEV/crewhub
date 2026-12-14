"""Chat routes. Actor ids always come from authentication, never from the request body."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response

from crewhub_loops.api.bodies import require_sanitized
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import (
    Principal,
    PrincipalDep,
    require_admin,
    require_agent,
    require_user,
)
from crewhub_loops.contracts.dm import (
    AgentSummaryResponse,
    BubblesRequest,
    BubblesResponse,
    DmMessageRequest,
    DmMessageResponse,
    DmMessagesResponse,
    DmReadRequest,
    DmThreadsResponse,
    TerminalWaitRequest,
)
from crewhub_loops.domain import dm
from crewhub_loops.uploads import dm_attachment_hook

MOUNT_ORDER = 520  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    "dm.reply": {"messageId", "recipientIds", "threadId"},
    "dm.send": {"messageId", "recipientIds", "threadId"},
    "dm.terminal_wait": {"messageId", "recipientIds", "threadId"},
}
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "own_object": [
        ("POST", "/api/dm/messages/{message_id}/reply"),
        # CL-532 G: the agent's own message, in its own or its project lead's chat
        ("POST", "/api/dm/terminal-wait"),
    ],
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "viewer_read": [
        ("GET", "/api/dm/messages/{message_id}"),
        ("GET", "/api/dm/threads"),
        ("GET", "/api/dm/threads/{agent}/messages"),
    ],
}
router = APIRouter(prefix="/api", dependencies=[Depends(require_user)])
AdminDep = Annotated[Principal, Depends(require_admin)]
AgentDep = Annotated[Principal, Depends(require_agent)]


def _own(request: Request) -> bool:
    """CL-494 step 4: the request came through CrewHub World's own origin (set by the host/origin
    guard, never by the caller): it reads the signed-in person's own conversation only."""
    return bool(getattr(getattr(request, "state", None), "world_origin", False))


@router.get("/dm/threads", response_model=DmThreadsResponse)
def threads(request: Request, state: StateDep, principal: PrincipalDep) -> dict[str, Any]:
    own = _own(request)
    return {
        "threads": dm.list_threads(
            state.db,
            principal.id,
            owner_user_id=state.settings.owner_user_id,
            maker_id=principal.id if own else principal.viewer_maker,
            own_only=own,
        )
    }


@router.get("/dm/threads/{agent}/messages", response_model=DmMessagesResponse)
def messages(
    agent: str,
    request: Request,
    state: StateDep,
    principal: PrincipalDep,
    before: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> dict[str, Any]:
    return dm.list_messages(
        state.db,
        agent,
        principal.id,
        owner_user_id=state.settings.owner_user_id,
        before=before,
        limit=limit,
        maker_id=principal.id if _own(request) else principal.viewer_maker,
        own_only=_own(request),
    )


@router.get("/dm/messages/{message_id}", response_model=DmMessageResponse)
def read_message(
    message_id: str, request: Request, state: StateDep, principal: PrincipalDep
) -> dict[str, Any]:
    own = _own(request)
    return {
        "message": dm.read_message(
            state.db,
            message_id,
            principal.id,
            owner_user_id=state.settings.owner_user_id,
            maker_id=principal.id if own else principal.viewer_maker,
            own_only=own,
        )
    }


@router.post("/dm/threads/{agent}/messages", response_model=DmMessageResponse)
def send(
    agent: str, body: DmMessageRequest, state: StateDep, principal: AdminDep
) -> dict[str, Any]:
    return {
        "message": dm.send(
            state.db,
            state.bus,
            agent,
            actor_id=principal.id,
            sanitized=require_sanitized(
                body, hook=dm_attachment_hook(state.db, principal.id, agent, body.client_id)
            ),
            client_id=body.client_id,
            owner_user_id=state.settings.owner_user_id,
        )
    }


@router.post("/dm/terminal-wait", response_model=DmMessageResponse, status_code=201)
def terminal_wait(
    body: TerminalWaitRequest | None, state: StateDep, principal: AgentDep
) -> dict[str, Any]:
    """The agent's own key only: a person, a host key, a reader or a viewer are refused."""
    return {
        "message": dm.terminal_wait(
            state.db, state.bus, principal.id, owner_user_id=state.settings.owner_user_id
        )
    }


@router.post("/dm/messages/{message_id}/reply", response_model=DmMessageResponse)
def reply(
    message_id: str, body: DmMessageRequest, state: StateDep, principal: AgentDep
) -> dict[str, Any]:
    return {
        "message": dm.reply(
            state.db,
            state.bus,
            message_id,
            actor_id=principal.id,
            # an agent replies in its own thread: the thread agent is the caller
            sanitized=require_sanitized(
                body, hook=dm_attachment_hook(state.db, principal.id, principal.id, body.client_id)
            ),
            client_id=body.client_id,
            owner_user_id=state.settings.owner_user_id,
        )
    }


@router.put("/dm/threads/{agent}/read", status_code=204)
def mark_read(agent: str, body: DmReadRequest, state: StateDep, principal: AdminDep) -> Response:
    dm.mark_read(
        state.db,
        agent,
        body.last_read_message_id,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
    )
    return Response(status_code=204)


@router.get("/agents/{name}/summary", response_model=AgentSummaryResponse)
def summary(name: str, state: StateDep, principal: AdminDep) -> dict[str, Any]:
    return dm.summary(
        state.db,
        name,
        principal.id,
        owner_user_id=state.settings.owner_user_id,
        public_url=state.public_url(),
    )


@router.get("/me/bubbles", response_model=BubblesResponse)
def bubbles(state: StateDep, principal: AdminDep) -> dict[str, Any]:
    return dm.bubbles(state.db, principal.id, owner_user_id=state.settings.owner_user_id)


@router.put("/me/bubbles", response_model=BubblesResponse)
def set_bubbles(body: BubblesRequest, state: StateDep, principal: AdminDep) -> dict[str, Any]:
    return dm.set_bubbles(
        state.db,
        body.pinned_agent_ids,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
    )
