"""CL-846: the read-only catalogue of the four switch systems.

    GET /api/feature-catalogue                    the installation's flags, installed plugins, brake
    GET /api/projects/{slug}/feature-catalogue    one project's switches in all four systems

Signed-in people only, like the sources it reads. No write route, no audit action."""

from fastapi import APIRouter, Depends

from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import require_user
from crewhub_loops.contracts.feature_catalogue import CatalogueEntryOut, FeatureCatalogueResponse
from crewhub_loops.domain import feature_catalogue as catalogue
from crewhub_loops.domain.projects import get_project
from crewhub_loops.plugins.loader import PluginRegistry

MOUNT_ORDER = 710  # after the assistant router (700)
router = APIRouter(prefix="/api", dependencies=[Depends(require_user)])


def _registry(state: StateDep) -> PluginRegistry:
    registry = state.services.get("plugins")
    assert isinstance(registry, PluginRegistry)
    return registry


def _out(rows: list[dict[str, object]]) -> FeatureCatalogueResponse:
    return FeatureCatalogueResponse(entries=[CatalogueEntryOut.model_validate(r) for r in rows])


@router.get("/feature-catalogue")
def get_installation_catalogue(state: StateDep) -> FeatureCatalogueResponse:
    return _out(catalogue.installation_catalogue(state.db, _registry(state)))


@router.get("/projects/{slug}/feature-catalogue")
def get_project_catalogue(slug: str, state: StateDep) -> FeatureCatalogueResponse:
    project_id = str(get_project(state.db, slug)["id"])
    return _out(catalogue.project_catalogue(state.db, _registry(state), project_id))
