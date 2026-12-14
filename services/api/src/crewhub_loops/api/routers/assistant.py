"""CL-468: GET /api/assistant (anyone signed in), PUT /api/assistant (the owner)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool

from crewhub_loops.api.body_cap import parse_capped
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_admin, require_user
from crewhub_loops.contracts.assistant import (
    AssistantPublic,
    AssistantRef,
    AssistantResponse,
    PutAssistantRequest,
)
from crewhub_loops.domain import assistant as assistant_service

MOUNT_ORDER = 700  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    "assistant.set": {"after", "before"},
}
router = APIRouter(prefix="/api")
MAX_BODY_BYTES = 2 * 1024


@router.get("/assistant")
def get_assistant(
    principal: Annotated[Principal, Depends(require_user)], state: StateDep
) -> dict[str, object]:
    """The agent the automation builder chats with, as the server holds it (never a constant). An
    admin also gets `source` and `stored`; anyone else only the id and the display name."""
    found = assistant_service.resolve(state.db)
    if principal.is_admin:
        return AssistantResponse(**found).dump()
    who = found["assistant"]
    ref = None if who is None else AssistantRef(id=who["id"], display_name=who["display_name"])
    return AssistantPublic(assistant=ref).dump()


@router.put("/assistant")
async def put_assistant(
    request: Request,
    principal: Annotated[Principal, Depends(require_admin)],
    state: StateDep,
) -> AssistantResponse:
    """The owner chooses the assistant or clears the choice (403 `owner_only` for anyone else)."""
    body = await parse_capped(request, PutAssistantRequest, MAX_BODY_BYTES)
    found = await run_in_threadpool(
        assistant_service.set_assistant,
        state.db,
        state.bus,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        agent_id=body.agent_id,
    )
    return AssistantResponse(**found)
