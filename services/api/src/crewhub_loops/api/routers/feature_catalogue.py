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


def _with_can_change(row: CatalogueEntryOut, principal: Principal) -> CatalogueEntryOut:
    """Read each source route's own rule for this caller (the routes still decide): the plugin
    switch asks a signed-in person (this router's rule); the project features, the automations
    and the scheduled-tasks switches ask an admin (a lead's delegation is an agent's, and agents
    do not reach this route)."""
    if row.kind != "switch":
        return row
    allowed = True if row.system == "plugins" else principal.is_admin
    return row.model_copy(update={"can_change": allowed})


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
    rows = catalogue.project_catalogue(state.db, _registry(state), project_id)
    return _out([_with_can_change(r, principal) for r in rows])
