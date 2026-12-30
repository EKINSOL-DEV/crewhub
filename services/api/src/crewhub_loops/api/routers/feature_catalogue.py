"""CL-846: the catalogue of the four switch systems, and (CL-851, 6d) the one write of a switch.

    GET /api/feature-catalogue                    the installation's flags, installed plugins, brake
    GET /api/projects/{slug}/feature-states      one project's switches in all four systems
    PUT /api/projects/{slug}/features/{feature_id}   switch one of them: {enabled, revision}

Signed-in people only (`require_human`): every agent key is refused. That is the plugin list's
rule; the automations and scheduled-tasks routes refuse admin-scope keys only, so the catalogue is
stricter than those two sources.

The write holds no rule of its own. `domain/feature_switch.switch` finds the existing service that
writes the feature and calls it as that service's own route does, so every check (a human admin, an
active project, the revision, the milestones guard), the audit row and the event stay the service's.
The four old routes stay: the screens of Settings (plugins, automations, scheduled tasks) and the
Features card still call them, and a lead's delegated write still goes through
`PUT /api/projects/{slug}/features`; each goes when its holder has moved (a later step). A service's
409 reaches the caller unchanged. The route writes no audit row of its own."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from crewhub_loops.api.body_cap import parse_capped
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.plugins import _registry
from crewhub_loops.api.state import AppState, StateDep
from crewhub_loops.auth.deps import Principal, require_human
from crewhub_loops.contracts.feature_catalogue import (
    CatalogueEntryOut,
    FeatureCatalogueResponse,
    PutFeatureStateRequest,
)
from crewhub_loops.domain import automation_decider, feature_switch, plugin_vetoes
from crewhub_loops.domain import feature_catalogue as catalogue
from crewhub_loops.domain import plugins as plugin_service
from crewhub_loops.domain.feature_inventory import AUTOMATIONS_ID, SCHEDULED_TASKS_ID
from crewhub_loops.domain.projects import get_project

MOUNT_ORDER = 710  # after the assistant router (700)
router = APIRouter(prefix="/api", dependencies=[Depends(require_human)])


def _out(rows: list[CatalogueEntryOut]) -> FeatureCatalogueResponse:
    return FeatureCatalogueResponse(entries=rows)


def _view(state: AppState, principal: Principal, project_id: str) -> catalogue.ProjectView:
    undecided = set()
    if automation_decider.paused(state.db):
        undecided.add(AUTOMATIONS_ID)
    if getattr(state.services.get("scheduled_decider"), "unavailable", False):
        undecided.add(SCHEDULED_TASKS_ID)
    refusing = plugin_vetoes.refusing_while_gone(state, state.db, _registry(state), project_id)
    return catalogue.ProjectView(
        principal, state.settings.watchdog_mode, frozenset(undecided), refusing
    )


@router.get("/feature-catalogue")
def get_installation_catalogue(state: StateDep) -> FeatureCatalogueResponse:
    return _out(catalogue.installation_catalogue(state.db, _registry(state)))


@router.get("/projects/{slug}/feature-states")
def get_project_catalogue(
    slug: str, state: StateDep, principal: Annotated[Principal, Depends(require_human)]
) -> FeatureCatalogueResponse:
    project_id = str(get_project(state.db, slug)["id"])
    view = _view(state, principal, project_id)
    return _out(
        catalogue.project_catalogue(
            state.db, _registry(state), project_id, view, state.feature_states
        )
    )


MAX_SWITCH_BODY_BYTES = 8 * 1024


def _gone(state: StateDep, slug: str, feature_id: str) -> bool:
    """A plugin that is on in this project and not here: all that is left is to switch it off."""
    installed = {i.manifest.id for i in _registry(state).list()}
    project_id = str(get_project(state.db, slug)["id"])
    return feature_id in plugin_service.gone_but_on(state.db, project_id, installed)


def _switch_and_read(
    state: StateDep, slug: str, feature_id: str, body: PutFeatureStateRequest, principal: Principal
) -> CatalogueEntryOut:
    """After the door: the write, the check of the table and the entry read back, in one worker
    thread (the SQLite waits stay off the event loop). The project is resolved once.

    A 409 also runs the check: a project whose table drifted while its flag still said clean shows
    the table's revision, the service compares against the old tables and refuses; the check turns
    the flag, so the screen's next read shows the old tables and the next click can succeed."""
    registry = _registry(state)
    installed = {i.manifest.id for i in registry.list()}
    project_id = str(get_project(state.db, slug)["id"])
    gone = not body.enabled and _gone(state, slug, feature_id)
    try:
        feature_switch.switch(
            state,
            slug=slug,
            feature_id=feature_id,
            enabled=body.enabled,
            revision=body.revision,
            principal=principal,
            installed={*installed, feature_id} if gone else installed,
            listens=body.listens,
        )
    except ApiError as exc:
        if exc.code == "version_conflict":
            state.feature_states.verify(state.db, project_id)
        raise
    # the triggers mirrored the write in its own transaction; say so now, once, for this project
    state.feature_states.verify(state.db, project_id)
    view = _view(state, principal, project_id)
    rows = catalogue.project_catalogue(state.db, registry, project_id, view, state.feature_states)
    entry = next((e for e in rows if e.kind == "switch" and e.id == feature_id), None)
    if entry is None and gone:  # off now, so it is in no list any more
        enabled, revision = plugin_service.state_of(state.db, project_id, feature_id)
        return CatalogueEntryOut.model_validate(
            catalogue.gone_entry(feature_id, None, enabled, revision, True)
        )
    if entry is None:
        raise ApiError("not_found", "No such feature")
    return entry


@router.put("/projects/{slug}/features/{feature_id}")
async def put_feature_state(
    slug: str,
    feature_id: str,
    request: Request,
    state: StateDep,
    principal: Annotated[Principal, Depends(require_human)],
) -> CatalogueEntryOut:
    """Switch one feature of a project: compare-and-swap on `revision` (409), through the service
    that owns the feature. The answer is the feature's catalogue entry afterwards.

    The door is the old route's own, per system: a human admin before the body is read for a
    feature, automations and scheduled tasks; a person for a plugin (its service asks for the
    admin inside the write). The checks inside the write stay the service's."""
    installed = {i.manifest.id for i in _registry(state).list()}
    system = feature_switch.system_of(feature_id, installed)
    if system is None and not await state.db.workers.run_in_threadpool(
        _gone, state, slug, feature_id
    ):
        raise ApiError("not_found", "No such feature")
    if system in feature_switch.ADMIN_AT_THE_DOOR and not principal.is_admin:
        raise ApiError("forbidden", "Admin only")
    body = await parse_capped(request, PutFeatureStateRequest, MAX_SWITCH_BODY_BYTES)
    return await state.db.workers.run_in_threadpool(
        _switch_and_read, state, slug, feature_id, body, principal
    )
