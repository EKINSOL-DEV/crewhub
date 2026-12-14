"""The tutorial (CL-43 O8a, PLAN-onboarding §5). All routes: a human admin (A).

GET    /api/tutorial          the open run (else the latest removed one) with its checklist
POST   /api/tutorial          start: the sample project and tickets; 409 `exists` while one is open
POST   /api/tutorial/seen     the starter opened the sample ticket (line 1)
DELETE /api/tutorial          remove: archives only what the run owns
"""

from typing import Annotated

from fastapi import APIRouter, Depends

from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_admin
from crewhub_loops.contracts.tutorial import TutorialResponse
from crewhub_loops.domain import tutorial as service

MOUNT_ORDER = 200  # CL-592.1: where create_app mounts this router (today's order)
router = APIRouter(prefix="/api")
AdminDep = Annotated[Principal, Depends(require_admin)]


@router.get("/tutorial")
def get_tutorial(_: AdminDep, state: StateDep) -> TutorialResponse:
    return TutorialResponse.model_validate(service.view(state.db))


@router.post("/tutorial", status_code=201)
def post_tutorial(admin: AdminDep, state: StateDep) -> TutorialResponse:
    out = service.start(
        state.db, state.bus, actor_id=admin.id, config_dir=state.settings.config_dir
    )
    return TutorialResponse.model_validate(out)


@router.post("/tutorial/seen")
def post_seen(admin: AdminDep, state: StateDep) -> TutorialResponse:
    return TutorialResponse.model_validate(service.seen(state.db, state.bus, actor_id=admin.id))


@router.delete("/tutorial")
def delete_tutorial(admin: AdminDep, state: StateDep) -> TutorialResponse:
    return TutorialResponse.model_validate(service.remove(state.db, state.bus, actor_id=admin.id))
