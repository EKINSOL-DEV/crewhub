"""CL-259 plugins: the installed plugins and their per-project switch.

    GET /api/plugins[?project=<slug>]        the installed plugins (with `?project`: on or off
    there, and its revision)
    PUT /api/projects/{slug}/plugins/{id}    {enabled, revision}: a human ADMIN only, audited
    PUT /api/builtin-plugins/{id}/removal    {removed, reason, revision}: a human ADMIN's session
        only, audited (CL-859): two built-in plugins can be removed here, and restored
    PUT /api/builtin-plugins/{id}/retry      a human ADMIN's session only, audited: one that stays
        closed because it was too late three times is asked again
    PUT, DELETE /api/plugins/{id}/secrets/{name}   a declared secret of a plugin (CL-259 step 3);
        DELETE also a stored one that no running plugin declares (CL-939). A human ADMIN only,
        audited WITHOUT the value; no route returns a value or anything derived from it.
        `/secrets/...` under a plugin id is the core's: a plugin cannot take it.
    GET /api/plugin-settings/{id}            the settings a plugin declares (CL-936): what counts,
        the draft and the history
    PUT .../{section}/draft, POST .../discard, .../publish, .../back
        all five: a human ADMIN's session only. Only what is published counts.

Signed-in people only: not in `ADMIN_ROUTES`, not in the builder list. A plugin's own routes are
under
`/api/plugins/<id>/...` (`plugins/loader.py`)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_admin, require_human
from crewhub_loops.contracts.plugins import (
    BuiltinOut,
    Channel,
    CheckTroubleOut,
    Contributes,
    DecidesOut,
    HandOverOut,
    Id,
    KeptSecretOut,
    LeftOutOut,
    PluginDecisionOut,
    PluginDecisionRequest,
    PluginOut,
    PluginRemovalRequest,
    PluginReviewsResponse,
    PluginSecretRequest,
    PluginSettingBackRequest,
    PluginSettingDraftRequest,
    PluginSettingPublishRequest,
    PluginSettingSectionOut,
    PluginSettingSeen,
    PluginSettingsResponse,
    PluginsResponse,
    PluginSwitchRequest,
)
from crewhub_loops.domain import (
    automation_decider,
    builtin_plugins,
    plugin_answers,
    plugin_permissions,
    plugin_reviews,
    plugin_settings,
    plugin_vetoes,
)
from crewhub_loops.domain import plugins as plugin_service
from crewhub_loops.domain.agent_access import require_human_admin
from crewhub_loops.domain.feature_inventory import AUTOMATIONS_ID
from crewhub_loops.domain.projects import get_project
from crewhub_loops.plugins.bundled import BUNDLED_BUILT_INS
from crewhub_loops.plugins.loader import Installed, PluginRegistry
from crewhub_loops.plugins.secrets import SecretStore
from crewhub_loops.plugins.who_decides import who_decides

MOUNT_ORDER = 660  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    # CL-859: a human admin removes a built-in plugin here, or restores it (target: the plugin)
    "plugins.builtin.remove": {"plugin", "revision"},
    "plugins.builtin.restore": {"plugin", "revision"},
    # and lets one be asked again that was too late too often
    "plugins.builtin.retry": {"plugin"},
    "intake.older_copy": set(),  # CL-856: a start found an older copy of the database
    "plugins.review": {"plugin", "channel", "revision"},
    "plugins.disable": {"plugin", "revision"},
    # CL-259: a human admin switches a plugin on or off for one project (target: the project)
    # CL-936 `listens`: true when a person said yes to what it hears, and only then there
    "plugins.enable": {"listens", "plugin", "revision"},
    "plugins.secret.remove": {"name", "plugin"},
    # CL-936: an admin throws a draft of settings away, or publishes one (target: the plugin)
    "plugins.settings.discard": {"plugin", "section"},
    "plugins.settings.publish": {"backTo", "plugin", "revision", "section"},
    # CL-259 step 3: a human admin sets or removes a plugin's secret (target: the plugin, no value)
    "plugins.secret.set": {"name", "plugin"},
    # CL-852 S4: a feature's `audit.record` command (target: what the caller names, by the actor)
    "plugins.feature.command": {"command", "feature"},
}
router = APIRouter(prefix="/api")


def _registry(state: StateDep) -> PluginRegistry:
    registry = state.services.get("plugins")
    assert isinstance(registry, PluginRegistry)
    return registry


def _store(state: StateDep) -> SecretStore:
    store = state.services.get("plugin_secrets")
    assert isinstance(store, SecretStore)
    return store


def _plugins(registry: PluginRegistry) -> list[Installed]:
    """The installed PLUGINS: the two bundled built-ins are built-in features (CL-859 R1a)."""
    return [i for i in registry.list() if i.manifest.id not in BUNDLED_BUILT_INS]


def _out(
    state: StateDep,
    item: Installed,
    enabled: bool | None = None,
    revision: int | None = None,
    project_id: str | None = None,
) -> PluginOut:
    return PluginOut(
        id=item.manifest.id,
        title=item.manifest.title,
        version=item.manifest.version,
        contributes=item.manifest.contributes,
        enabled=enabled,
        revision=revision,
        secrets=_store(state).status(state.db, item.manifest.id, item.manifest.secrets),
        has_settings=bool(item.manifest.settings),
        asks_to_listen=plugin_permissions.asks_to_listen(item),
        listens=project_id is not None
        and plugin_permissions.may_listen(item, state.db, project_id),
        statuses=item.manifest.statuses,
        for_agents=(item.current_review() or item.manifest).for_agents,
    )


def _waits(state: StateDep, plugin: builtin_plugins.Builtin) -> bool:
    """Its package decides and does not work, so what it does waits."""
    if plugin.state not in ("unavailable", "left_out"):
        return False
    if plugin.id == AUTOMATIONS_ID:
        return automation_decider.paused(state.db)
    return plugin_answers.decides(plugin.id)


def _builtins(state: StateDep, registry: PluginRegistry) -> list[BuiltinOut]:
    return [
        BuiltinOut(
            id=b.id,
            state=b.state,  # type: ignore[arg-type]
            reason=b.reason,
            removed_by=b.removed_by,
            removed_at=b.removed_at,
            removable=b.id in builtin_plugins.REMOVABLE,
            revision=b.revision,
            pending=b.pending,  # type: ignore[arg-type]
            waits=_waits(state, b),
        )
        for _, b in sorted(builtin_plugins.builtins(state.db, registry).items())
    ]


def _left_out(registry: PluginRegistry) -> list[LeftOutOut]:
    return [
        LeftOutOut(
            id=p.id,
            title=p.title,
            version=p.version,
            reason=p.reason,
            message=p.message,
            chain=list(p.chain),
            strange=list(p.strange),
        )
        for p in registry.left_out
    ]


def _hand_over(registry: PluginRegistry) -> HandOverOut | None:
    done = registry.hand_over
    if done is None:
        return None
    return HandOverOut(since=done.since, not_ready=list(done.not_ready), paused=list(done.paused))


def _decides(state: StateDep, registry: PluginRegistry) -> list[DecidesOut]:
    found = builtin_plugins.builtins(state.db, registry)
    return [
        DecidesOut(id=feature, by=by)  # type: ignore[arg-type]
        for feature, by in who_decides(state.services, state.db, found).items()
    ]


def _kept_secrets(state: StateDep, registry: PluginRegistry) -> list[KeptSecretOut]:
    """The stored secrets no running plugin declares: only an admin can still remove them."""
    running = {i.manifest.id: i.manifest.secrets for i in registry.list()}
    return [
        KeptSecretOut(plugin_id=plugin_id, name=name, running=plugin_id in running)
        for plugin_id, name in _store(state).stored(state.db)
        if name not in running.get(plugin_id, [])
    ]


def _check_trouble(state: StateDep, registry: PluginRegistry) -> list[CheckTroubleOut] | None:
    found = plugin_vetoes.in_trouble(state, state.db, registry)
    return [CheckTroubleOut(id=i, title=t, state=s, times=n) for i, t, s, n in found] or None


@router.get("/plugins")
def list_plugins(
    state: StateDep,
    principal: Annotated[Principal, Depends(require_human)],
    project: Annotated[str | None, Query(max_length=64)] = None,
) -> PluginsResponse:
    registry = _registry(state)
    if project is None:
        return PluginsResponse(
            plugins=[_out(state, i) for i in _plugins(registry)],
            left_out=_left_out(registry),
            builtins=_builtins(state, registry),
            secrets_key=_store(state).key_state(),
            has_plugin_reviews=plugin_reviews.has_plugin_reviews(state, principal, registry),
            hand_over=_hand_over(registry) if principal.is_admin else None,
            decides=_decides(state, registry) if principal.is_admin else None,
            kept_secrets=_kept_secrets(state, registry) if principal.is_admin else None,
            check_trouble=_check_trouble(state, registry) if principal.is_admin else None,
            empty_folders=(list(registry.empty_folders) or None) if principal.is_admin else None,
        )
    project_id = str(get_project(state.db, project)["id"])
    out = []
    for item in _plugins(registry):
        enabled, revision = plugin_service.state_of(state.db, project_id, item.manifest.id)
        out.append(_out(state, item, enabled, revision, project_id))
    return PluginsResponse(
        plugins=out,
        left_out=_left_out(registry),
        builtins=_builtins(state, registry),
        secrets_key=_store(state).key_state(),
    )


@router.get("/projects/{slug}/plugins/access")
def review_plugins(
    state: StateDep, slug: str, principal: Annotated[Principal, Depends(require_admin)]
) -> PluginReviewsResponse:
    return PluginReviewsResponse(reviews=plugin_reviews.list_reviews(state, principal, slug))


@router.put(
    "/projects/{slug}/plugins/{plugin_id}/access/{channel}", dependencies=[Depends(require_human)]
)
def decide_access(
    state: StateDep,
    slug: str,
    plugin_id: Id,
    channel: Channel,
    body: PluginDecisionRequest,
    principal: Annotated[Principal, Depends(require_admin)],
) -> PluginDecisionOut:
    revision = plugin_reviews.decide(state, principal, slug, plugin_id, channel, body)
    return PluginDecisionOut(revision=revision)


@router.put("/projects/{slug}/plugins/{plugin_id}")
def switch_plugin(
    state: StateDep,
    slug: str,
    plugin_id: str,
    body: PluginSwitchRequest,
    principal: Annotated[Principal, Depends(require_human)],
) -> PluginOut:
    registry = _registry(state)
    item = registry.get(plugin_id)
    gone = False
    if item is None and not body.enabled:
        project_id = str(get_project(state.db, slug)["id"])
        installed = {i.manifest.id for i in registry.list()}
        gone = plugin_id in plugin_service.gone_but_on(state.db, project_id, installed)
    if item is None and not gone:
        raise ApiError("not_found", "No such plugin is installed")
    if plugin_id in BUNDLED_BUILT_INS:  # CL-859 R1a: switched on the Features page
        raise ApiError("not_found", "This is a built-in feature: switch it on the Features page")
    enabled, revision = plugin_service.set_enabled(
        state,
        slug,
        plugin_id,
        body.enabled,
        revision=body.revision,
        principal=principal,
        listens=body.listens,
    )
    if item is None:
        return PluginOut(
            id=plugin_id,
            title=plugin_id,
            version="",
            contributes=Contributes(),
            enabled=enabled,
            revision=revision,
        )
    return _out(state, item, enabled, revision, str(get_project(state.db, slug)["id"]))


@router.put("/builtin-plugins/{plugin_id}/removal")
def set_builtin_removed(
    state: StateDep,
    plugin_id: str,
    body: PluginRemovalRequest,
    principal: Annotated[Principal, Depends(require_human)],
) -> BuiltinOut:
    builtin_plugins.set_removed(
        state,
        plugin_id,
        body.removed,
        reason=body.reason,
        revision=body.revision,
        principal=principal,
    )
    found = next((b for b in _builtins(state, _registry(state)) if b.id == plugin_id), None)
    return found or BuiltinOut(id=plugin_id, state="ok", removable=True)


@router.put("/builtin-plugins/{plugin_id}/retry", status_code=204)
def try_builtin_again(
    state: StateDep, plugin_id: str, principal: Annotated[Principal, Depends(require_human)]
) -> None:
    builtin_plugins.try_again(state, _registry(state), plugin_id, principal=principal)


def _declared(state: StateDep, plugin_id: str, name: str) -> Installed:
    item = _registry(state).get(plugin_id)
    if item is None or name not in item.manifest.secrets:
        raise ApiError("not_found", "No such secret")
    return item


@router.put("/plugins/{plugin_id}/secrets/{name}")
def set_secret(
    state: StateDep,
    plugin_id: str,
    name: str,
    body: PluginSecretRequest,
    principal: Annotated[Principal, Depends(require_human)],
) -> PluginOut:
    require_human_admin(state.db, principal.id)
    item = _declared(state, plugin_id, name)
    _store(state).set(plugin_id, name, body.value.get_secret_value(), actor_id=principal.id)
    return _out(state, item)


@router.delete("/plugins/{plugin_id}/secrets/{name}")
def remove_secret(
    state: StateDep,
    plugin_id: str,
    name: str,
    principal: Annotated[Principal, Depends(require_human)],
) -> PluginOut | None:
    """The plugin as it is afterwards; null when it does not run (CL-939)."""
    require_human_admin(state.db, principal.id)
    _store(state).remove(plugin_id, name, actor_id=principal.id)
    item = _registry(state).get(plugin_id)
    return _out(state, item) if item is not None else None


Human = Annotated[Principal, Depends(require_human)]


@router.get("/plugin-settings/{plugin_id}")
def get_settings(state: StateDep, plugin_id: Id, principal: Human) -> PluginSettingsResponse:
    return PluginSettingsResponse(sections=plugin_settings.sections(state, principal, plugin_id))


@router.put("/plugin-settings/{plugin_id}/{section}/draft")
def save_settings_draft(
    state: StateDep, plugin_id: Id, section: str, body: PluginSettingDraftRequest, principal: Human
) -> PluginSettingSectionOut:
    return plugin_settings.save_draft(
        state,
        principal,
        plugin_id,
        section,
        body.values,
        draft_rev=body.draft_rev,
        revision=body.revision,
    )


@router.post("/plugin-settings/{plugin_id}/{section}/discard")
def discard_settings_draft(
    state: StateDep, plugin_id: Id, section: str, body: PluginSettingSeen, principal: Human
) -> PluginSettingSectionOut:
    return plugin_settings.discard(
        state, principal, plugin_id, section, draft_rev=body.draft_rev, revision=body.revision
    )


@router.post("/plugin-settings/{plugin_id}/{section}/publish")
def publish_settings(
    state: StateDep,
    plugin_id: Id,
    section: str,
    body: PluginSettingPublishRequest,
    principal: Human,
) -> PluginSettingSectionOut:
    return plugin_settings.publish(
        state,
        principal,
        plugin_id,
        section,
        body.reason,
        draft_rev=body.draft_rev,
        revision=body.revision,
    )


@router.post("/plugin-settings/{plugin_id}/{section}/back")
def go_back_to_settings(
    state: StateDep, plugin_id: Id, section: str, body: PluginSettingBackRequest, principal: Human
) -> PluginSettingSectionOut:
    return plugin_settings.go_back(
        state,
        principal,
        plugin_id,
        section,
        body.to,
        body.reason,
        draft_rev=body.draft_rev,
        revision=body.revision,
    )
