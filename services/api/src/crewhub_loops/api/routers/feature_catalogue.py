"""CL-846: the catalogue of the four switch systems, and (CL-851, 6d) the one write of a switch.

    GET /api/feature-catalogue                    the installation's flags, installed plugins, brake
    GET /api/projects/{slug}/feature-states      one project's switches in all four systems
    PUT /api/projects/{slug}/features/{feature_id}   switch one of them: {enabled, revision}

Signed-in people only (`require_human`): every agent key is refused. That is the plugin list's
rule; the automations and scheduled-tasks routes refuse admin-scope keys only, so the catalogue is
stricter than those two sources.

The write holds no rule of its own. It finds the existing service that writes the feature
(`feature_inventory.writer_for`) and calls it as that service's own route does, so every check
(a human admin, an active project, the revision, the milestones guard), the audit row and the event
stay the service's. The four old routes stay: a lead's delegated write still goes through
`PUT /api/projects/{slug}/features`. A service's 409 reaches the caller unchanged. The route writes
no audit row of its own."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool

from crewhub_loops.api.body_cap import parse_capped
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.plugins import _registry
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_human
from crewhub_loops.contracts.feature_catalogue import (
    CatalogueEntryOut,
    FeatureCatalogueResponse,
    PutFeatureStateRequest,
)
from crewhub_loops.domain import automations, scheduled_tasks
from crewhub_loops.domain import feature_catalogue as catalogue
from crewhub_loops.domain import features as feature_service
from crewhub_loops.domain import plugins as plugin_service
from crewhub_loops.domain.feature_inventory import writer_for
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


MAX_SWITCH_BODY_BYTES = 8 * 1024


def _entry(state: StateDep, slug: str, principal: Principal, feature_id: str) -> CatalogueEntryOut:
    project_id = str(get_project(state.db, slug)["id"])
    view = catalogue.ProjectView(principal=principal, watchdog_mode=state.settings.watchdog_mode)
    rows = catalogue.project_catalogue(
        state.db, _registry(state), project_id, view, state.feature_states
    )
    return next(e for e in rows if e.kind == "switch" and e.id == feature_id)


@router.put("/projects/{slug}/features/{feature_id}")
async def put_feature_state(
    slug: str,
    feature_id: str,
    request: Request,
    state: StateDep,
    principal: Annotated[Principal, Depends(require_human)],
) -> CatalogueEntryOut:
    """Switch one feature of a project: compare-and-swap on `revision` (409), through the service
    that owns the feature's write. The answer is the feature's catalogue entry afterwards."""
    body = await parse_capped(request, PutFeatureStateRequest, MAX_SWITCH_BODY_BYTES)
    registry = _registry(state)
    writer = writer_for(feature_id, {i.manifest.id for i in registry.list()})
    if writer is None:
        raise ApiError("not_found", "No such feature")
    system, key = writer
    if system == "features":
        await run_in_threadpool(
            feature_service.set_feature,
            state.db,
            state.bus,
            slug,
            key,
            body.enabled,
            revision=body.revision,
            actor_id=principal.id,
            authorization=principal,
            owner_user_id=state.settings.owner_user_id,
        )
    elif system == "plugins":
        await run_in_threadpool(
            plugin_service.set_enabled,
            state.db,
            state.bus,
            slug,
            key,
            body.enabled,
            revision=body.revision,
            actor_id=principal.id,
        )
    else:
        put = automations.put_settings if system == "automations" else scheduled_tasks.put_settings
        await run_in_threadpool(
            put,
            state.db,
            state.bus,
            principal=principal,
            slug=slug,
            enabled=body.enabled,
            version=body.revision,
        )
    # the triggers mirrored the write in its own transaction; say so now, once, for this project
    project_id = str(get_project(state.db, slug)["id"])
    await run_in_threadpool(state.feature_states.verify, state.db, project_id)
    return _entry(state, slug, principal, feature_id)
