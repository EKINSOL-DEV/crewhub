"""CL-970: what an agent can do now, in each of its own projects.

GET    /api/agents/me/can   R  with the agent's own key; its ETag is the hash of the answer"""

import hashlib
import weakref
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from crewhub_loops.api import agent_can
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.agents import ReaderPacer
from crewhub_loops.auth.deps import Principal, require_agent
from crewhub_loops.contracts.agent_can import AgentCanResponse
from crewhub_loops.db.connection import Database

MOUNT_ORDER = 495  # after the queue of an agent (490)
PER_MINUTE = 10

router = APIRouter(prefix="/api")
_pace: weakref.WeakKeyDictionary[Database, ReaderPacer] = weakref.WeakKeyDictionary()


@router.get("/agents/me/can", response_model=AgentCanResponse)
def what_can_i_do(
    request: Request, state: StateDep, principal: Annotated[Principal, Depends(require_agent)]
) -> Response:
    wait = _pace.setdefault(state.db, ReaderPacer()).take(principal.id, PER_MINUTE)
    if wait is not None:  # before anything is looked at
        raise ApiError(
            "too_many_requests",
            f"You may ask this {PER_MINUTE} times a minute.",
            {"retryAfterSeconds": wait},
            headers={"Retry-After": str(wait)},
        )
    body = agent_can.answer(request, state, principal).model_dump_json(by_alias=True).encode()
    headers = {"ETag": f'"{hashlib.sha256(body).hexdigest()}"', "Cache-Control": "no-store"}
    if request.headers.get("if-none-match") == headers["ETag"]:
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)
