"""Host tasks (CL-259 step 5, domain/host_tasks.py): the twin of `lead_starts.py` for the
machine's host key.

    GET  /api/hosts/{host_id}/tasks                    H  the tasks a plugin asked THIS machine
    (reading claims them, once)
    POST /api/hosts/{host_id}/tasks/{task_id}/answer   H  how it went: ONE fixed word and, with
    `ok`, a bounded result

H is the machine's host key, for its own host id only (`api/security.py` lists the two routes it
opens). The answer body is read capped at 64 KB (413) and parsed strictly (422); neither
answer echoes the body, and the body is never logged."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import ValidationError

from crewhub_loops.api.body_cap import read_capped_body
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_host
from crewhub_loops.contracts.host_tasks import (
    MAX_ANSWER_BYTES,
    HostTaskAnswer,
    HostTaskOut,
    HostTasksResponse,
)
from crewhub_loops.domain import host_tasks

MOUNT_ORDER = 170  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    "host_tasks.answer": {"plugin", "task", "word"},
    # CL-259 step 5: a plugin asked a machine for a fixed task (actor: the person), and the
    # machine answered with one word (never the result)
    "host_tasks.ask": {"plugin", "task"},
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "host": [
        # CL-259 step 5: the machine reads the fixed tasks a plugin asked it (only ITS
        # own) and
        # answers each with one word and a bounded, strictly parsed result
        ("GET", "/api/hosts/{host_id}/tasks"),
        ("POST", "/api/hosts/{host_id}/tasks/{task_id}/answer"),
    ],
}
router = APIRouter(prefix="/api")

HostDep = Annotated[Principal, Depends(require_host)]


@router.get("/hosts/{host_id}/tasks")
async def read_tasks(host_id: str, host: HostDep, state: StateDep) -> HostTasksResponse:
    left_out = [p.id for p in getattr(state.services.get("plugins"), "left_out", ())]
    rows = await state.db.workers.run_sync(host_tasks.claim_for_host, state.db, host.id, left_out)
    return HostTasksResponse(tasks=[HostTaskOut.model_validate(r) for r in rows])


@router.post("/hosts/{host_id}/tasks/{task_id}/answer", status_code=204)
async def answer_task(
    host_id: str, task_id: str, request: Request, host: HostDep, state: StateDep
) -> Response:
    raw = await read_capped_body(request, MAX_ANSWER_BYTES)
    try:
        body = HostTaskAnswer.model_validate_json(raw)
    except ValidationError:
        raise ApiError(
            "validation_error", "The answer does not match the wire shape", status=422
        ) from None
    await state.db.workers.run_sync(
        host_tasks.answer,
        state.db,
        state.bus,
        host.id,
        task_id,
        body.word,
        body.version,
        body.result,
    )
    return Response(status_code=204)
