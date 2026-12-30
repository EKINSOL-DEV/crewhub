"""Review one installed declaration and make one explicit human decision at a time."""

import hashlib
import json
from typing import TYPE_CHECKING

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth import still
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.plugins import (
    Channel,
    PluginActionOut,
    PluginDecisionRequest,
    PluginReviewOut,
    PluginScopeOut,
)
from crewhub_loops.domain import agent_access, intake_reopened, plugin_receipts, project_access
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.plugin_permissions import AccessRequest, require_session, reviewed_before
from crewhub_loops.domain.plugin_receipts import Target
from crewhub_loops.domain.projects import get_project, require_active_project
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.plugins.reviewed import ReviewedManifest

if TYPE_CHECKING:
    from crewhub_loops.plugins.loader import Installed, PluginRegistry


def _project(reader: Reader, actor: Principal, slug: str) -> str:
    require_session(reader, actor)
    if not actor.is_admin:
        raise ApiError("forbidden", "Admin only")
    agent_access.require_human_admin(reader, actor.id)
    project = str(get_project(reader, slug)["id"])
    require_active_project(reader, project)
    return project


def _scope(plugin: ReviewedManifest) -> PluginScopeOut:
    """All the public fields that affect approval, including names but no secret values."""
    assert plugin.access is not None
    return PluginScopeOut(
        title=plugin.title,
        version=plugin.version,
        permissions=[
            PluginActionOut(
                action=rule.action,
                status=rule.status,
                guards=list(rule.guards),
                required=list(rule.required),
            )
            for rule in plugin.access.permissions
        ],
        before_disable=plugin.access.before_disable,
        listens=plugin.listens,
        prerequisites=dict(plugin.prerequisites),
        hooks_range=plugin.hooks_range,
        hosts=list(plugin.hosts),
        installation_wide=list(plugin.installation_wide),
        secret_names=list(plugin.secrets),
    )


def _review(
    app: AppState,
    reader: Reader,
    target: Target,
    *,
    owner: bool,
) -> tuple[PluginReviewOut, AccessRequest | None]:
    project, plugin, channel = target.project_id, target.plugin_id, target.channel
    registry: PluginRegistry | None = app.services.get("plugins")
    item: Installed | None = registry.get(plugin) if registry else None
    current = item.current_review() if item else None
    request = (
        AccessRequest.declared(project, current)
        if current
        and current.id == plugin
        and current.channel == channel
        and current.access is not None
        else None
    )
    obsolete = False
    try:
        stored = plugin_receipts.read(reader, project, plugin, channel)
    except ApiError as exc:
        if exc.code != "conflict":
            raise
        # An obsolete schema must not prevent a new review or withdrawal.
        obsolete = True
        stored = plugin_receipts.Decisions(
            plugin_receipts.revision_of(reader, project, plugin, channel)
        )
    admin, consent = stored.approval, stored.consent
    restore = (
        current is not None
        and current.id == plugin
        and current.channel == channel
        and current.access is None
        and reviewed_before(reader, project, plugin)
    )
    if request is None and admin is None and not obsolete and not restore:
        raise ApiError("not_found", "No plugin access to review")
    scope = _scope(request.plugin) if request else None
    # Compare public declarations across redeploys, including when revision is still zero.
    compared = scope.model_dump_json() if scope else ""
    comparison = hashlib.sha256(f"{project}:{plugin}:{channel}:{compared}".encode()).hexdigest()
    row = PluginReviewOut(
        plugin_id=plugin,
        channel=channel,
        revision=stored.revision,
        comparison=comparison,
        requested=scope,
        approved=_scope(admin.plugin) if admin else None,
        state="restore" if restore else "historical",
        actions=[],
        checks_give_up=item is not None and item.watch is not None,
    )
    if admin or obsolete:
        row.actions.append("revoke")
    if owner and (consent or obsolete):
        row.actions.append("withdraw")
    if request is None or item is None:
        return row, None
    policy = item.permission_policy
    guards = request.guard_names
    if not project_access.surely_on(reader):
        row.state = "inactive"
    elif (
        policy is None
        or policy.plugin != current
        or (guards and (not item.may_veto or item.guard_dispatch is None))
        or any(not callable(policy.checks.get((plugin, name))) for name in guards)
        or (item.reserved_intake and not any(p.required for p in request.permissions))
    ):
        row.state = "unavailable"
    elif (
        admin is None
        or not agent_access.is_human_admin(reader, admin.actor_id)
        or not AccessRequest.declared(project, admin.plugin).covers(request)
    ):
        row.state = "stale" if admin or obsolete else "pending"
        row.actions.insert(0, "approve")
    elif guards and (
        consent is None
        or not agent_access.is_owner(reader, consent.actor_id, app.settings.owner_user_id)
        or not AccessRequest.declared(project, consent.plugin).covers(request)
    ):
        row.state = "consent"
        if owner:
            row.actions.insert(0, "opt_in")
    else:
        row.state = "ready"
    row.choose_again = (
        item.reserved_intake
        and not {"approve", "opt_in"}.isdisjoint(row.actions)
        and bool(intake_reopened.accepted(reader, project))
    )
    return row, request


def has_plugin_reviews(app: AppState, actor: Principal, registry: "PluginRegistry") -> bool:
    """Show the settings card for declarations or history without listing each project."""
    if not actor.is_admin:
        return False
    with app.db.reading() as reader:
        try:
            require_session(reader, actor)
        except ApiError as exc:
            if exc.code != "forbidden":
                raise
            return False
        if not agent_access.is_human_admin(reader, actor.id):
            return False
        installed: set[str] = set()
        for item in registry.list():
            current = item.current_review()
            if current is None:
                continue
            if current.access is not None:
                return True
            installed.add(current.id)
        # A departed plugin can still need revocation. An installed plugin that
        # lost its declaration still needs a restore notice even after revocation.
        row = reader.query_one(
            "SELECT 1 FROM plugin_permission_receipts r JOIN projects p ON p.id=r.project_id"
            " WHERE p.archived_at IS NULL GROUP BY r.project_id, r.plugin_id, r.channel"
            " HAVING max(CASE WHEN decision='revoke' THEN r.revision ELSE 0 END) < max(r.revision)"
            " OR r.plugin_id IN (SELECT value FROM json_each(?)) LIMIT 1",
            (json.dumps(sorted(installed)),),
        )
        return row is not None


def list_reviews(app: AppState, actor: Principal, slug: str) -> list[PluginReviewOut]:
    """Include older channels so uninstalling a plugin cannot strand its decisions."""
    with app.db.reading() as reader:
        project = _project(reader, actor, slug)
        owner = agent_access.is_owner(reader, actor.id, app.settings.owner_user_id)
        rows = reader.query(
            "SELECT plugin_id, channel,"
            " max(CASE WHEN decision='revoke' THEN revision ELSE 0 END) < max(revision) AS live"
            " FROM plugin_permission_receipts WHERE project_id=? GROUP BY plugin_id, channel",
            (project,),
        )
        history = {row["plugin_id"] for row in rows}
        targets: set[tuple[str, Channel]] = {
            (row["plugin_id"], row["channel"]) for row in rows if row["live"]
        }
        registry: PluginRegistry | None = app.services.get("plugins")
        if registry:
            for item in registry.list():
                current = item.current_review()
                if current is not None and (current.access is not None or current.id in history):
                    targets.add((current.id, current.channel))
        return [
            _review(app, reader, Target(project, plugin, channel), owner=owner)[0]
            for plugin, channel in sorted(targets)
        ]


def decide(
    app: AppState,
    actor: Principal,
    slug: str,
    plugin: str,
    channel: Channel,
    body: PluginDecisionRequest,
) -> int:
    if body.decision in {"revoke", "withdraw"}:
        still.only_takes_away()
    with write_tx(app.db, app.bus) as tx:
        project = _project(tx, actor, slug)
        owner = agent_access.is_owner(tx, actor.id, app.settings.owner_user_id)
        if body.decision in {"opt_in", "withdraw"} and not owner:
            raise ApiError("owner_only", "Only the owner may do this")
        target = Target(project, plugin, channel)
        row, proposal = _review(app, tx, target, owner=owner)
        if row.revision != body.revision or row.comparison != body.comparison:
            raise ApiError("version_conflict", f"Plugin {plugin} changed. Review access again")
        if body.decision not in row.actions:
            raise ApiError("forbidden", f"Plugin {plugin} cannot accept this decision")
        return plugin_receipts.save(
            tx,
            app,
            actor,
            target,
            proposal,
            decision=body.decision,
            expected_revision=body.revision,
        )
