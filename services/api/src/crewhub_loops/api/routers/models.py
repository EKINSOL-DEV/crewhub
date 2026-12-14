"""`GET /api/models` (CL-291): the bundled list of models per program, for a signed-in principal."""

from typing import Annotated

from fastapi import APIRouter, Depends

from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_user
from crewhub_loops.contracts.models import ModelsResponse
from crewhub_loops.domain import models as model_service

MOUNT_ORDER = 140  # CL-592.1: where create_app mounts this router (today's order)
router = APIRouter(prefix="/api")


@router.get("/models")
def get_models(_: Annotated[Principal, Depends(require_user)], state: StateDep) -> ModelsResponse:
    """The `models` array of the server's config/models.json (kind, model, label, efforts). No
    secret and no machine fact; a missing or unreadable file is an empty list."""
    return ModelsResponse(models=model_service.read_models(state.settings.config_dir))
