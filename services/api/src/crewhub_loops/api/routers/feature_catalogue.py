"""CL-846: the read-only catalogue of the four switch systems.

    GET /api/feature-catalogue                    the installation's flags, installed plugins, brake
    GET /api/projects/{slug}/feature-states      one project's switches in all four systems

Signed-in people only (`require_human`): every agent key is refused. That is the plugin list's
rule; the automations and scheduled-tasks routes refuse admin-scope keys only, so the catalogue is
stricter than those two sources.
No write route, no audit action."""

from typing import Annotated

from fastapi import APIRouter, Depends

from crewhub_loops.api.routers.plugins import _registry
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_human
from crewhub_loops.contracts.feature_catalogue import CatalogueEntryOut, FeatureCatalogueResponse
from crewhub_loops.domain import feature_catalogue as catalogue
from crewhub_loops.domain.projects import get_project

MOUNT_ORDER = 710  # after the assistant router (700)
router = APIRouter(prefix="/api", dependencies=[Depends(require_human)])


def _out(rows: list[CatalogueEntryOut]) -> FeatureCatalogueResponse:
    return FeatureCatalogueResponse(entries=rows)


@router.get("/feature-catalogue")
def get_installation_catalogue(state: StateDep) -> FeatureCatalogueResponse:
    return _out(catalogue.installation_catalogue(state.db, _registry(state)))


@router.get("/projects/{slug}/feature-states")
def get_project_catalogue(
    slug: str, state: StateDep, principal: Annotated[Principal, Depends(require_human)]
) -> FeatureCatalogueResponse:
    project_id = str(get_project(state.db, slug)["id"])
    view = catalogue.ProjectView(principal=principal, watchdog_mode=state.settings.watchdog_mode)
    return _out(
        catalogue.project_catalogue(
            state.db, _registry(state), project_id, view, state.feature_states
        )
    )
