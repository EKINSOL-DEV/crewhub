"""CL-416: `GET /api/postman`, the state of the postman as ONE fixed word, for every signed-in
person (the notice above every page; no name, pane, host or path). Read-only; the start road is
the existing `crewhub setup` (and, in the desktop app, its 'Start my assistant' step)."""

from typing import Annotated

from fastapi import APIRouter, Depends
from starlette.concurrency import run_in_threadpool

from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_user
from crewhub_loops.contracts.postman import PostmanOut
from crewhub_loops.domain import postman_state

MOUNT_ORDER = 590  # CL-592.1: where create_app mounts this router (today's order)
router = APIRouter(prefix="/api")


@router.get("/postman")
async def get_postman(
    _: Annotated[Principal, Depends(require_user)], state: StateDep
) -> PostmanOut:
    return PostmanOut.model_validate(await run_in_threadpool(postman_state.state, state.db))
