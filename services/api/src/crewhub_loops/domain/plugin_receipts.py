"""Append-only project decisions for a plugin on one channel. No switch seeds a receipt."""

import sqlite3
from dataclasses import dataclass

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.plugins import Channel, PluginDecision, PluginManifest
from crewhub_loops.domain import agent_access, audit, project_access
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.plugin_permissions import AccessRequest, require_session
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import Entry, authorize
from crewhub_loops.plugins.reviewed import ReviewedManifest
from crewhub_loops.timeutil import now_iso


@dataclass(frozen=True, slots=True)
class Target:
    project_id: str
    plugin_id: str
    channel: Channel


@dataclass(frozen=True, slots=True)
class Receipt:
    actor_id: str
    plugin: ReviewedManifest


@dataclass(frozen=True, slots=True)
class Decisions:
    revision: int = 0
    approval: Receipt | None = None
    consent: Receipt | None = None

    def active_switch_guard(self, app: AppState, reader: Reader) -> str | None:
        """A missing declaration matters only while both original decisions still apply."""
        admin, owner = self.approval, self.consent
        if (
            admin is None
            or owner is None
            or not agent_access.is_human_admin(reader, admin.actor_id)
            or not agent_access.is_owner(reader, owner.actor_id, app.settings.owner_user_id)
        ):
            return None
        before, consented = admin.plugin.access, owner.plugin.access
        if before is None or consented is None or before.before_disable != consented.before_disable:
            return None
        return before.before_disable


def _snapshot(plugin: ReviewedManifest) -> str:
    """Only public manifest declarations. The database never receives a submitted scope."""
    return PluginManifest.model_validate(
        {
            "id": plugin.id,
            "sdk": plugin.sdk,
            "title": plugin.title,
            "version": plugin.version,
            "channel": plugin.channel,
            "commands": plugin.commands,
            "host_tasks": plugin.host_tasks,
            "hosts": plugin.hosts,
            "installation_wide": plugin.installation_wide,
            "secrets": plugin.secrets,
            "requires": {"features": dict(plugin.prerequisites), "hooks": plugin.hooks_range},
            "access": plugin.access,
            "listens": plugin.listens,
        }
    ).model_dump_json(exclude_defaults=True)


def revision_of(reader: Reader, project_id: str, plugin: str, channel: Channel) -> int:
    """An obsolete snapshot must never prevent revocation or a fresh review."""
    row = reader.query_one(
        "SELECT revision FROM plugin_permission_receipts WHERE project_id=? AND plugin_id=?"
        " AND channel=? ORDER BY revision DESC LIMIT 1",
        (project_id, plugin, channel),
    )
    return int(row["revision"]) if row else 0


def read(reader: Reader, project_id: str, plugin: str, channel: Channel) -> Decisions:
    """Latest events only. Withdrawing consent or revoking approval cannot revive an older one."""
    key = (project_id, plugin, channel)
    latest = reader.query_one(
        "SELECT revision, decision, actor_id, scope FROM plugin_permission_receipts"
        " WHERE project_id=? AND plugin_id=? AND channel=? ORDER BY revision DESC LIMIT 1",
        key,
    )
    if latest is None:
        return Decisions()
    revision = int(latest["revision"])
    if latest["decision"] == "revoke":
        return Decisions(revision)
    if latest["decision"] == "approve":
        admin: sqlite3.Row | None = latest
    else:
        admin = reader.query_one(
            "SELECT decision, actor_id, scope FROM plugin_permission_receipts"
            " WHERE project_id=? AND plugin_id=? AND channel=? AND decision IN ('approve','revoke')"
            " ORDER BY revision DESC LIMIT 1",
            key,
        )
    if admin is None or admin["decision"] != "approve":
        return Decisions(revision)

    def decode(actor: str, scope: str) -> Receipt:
        try:
            reviewed = ReviewedManifest.of(PluginManifest.model_validate_json(scope))
            AccessRequest.declared(project_id, reviewed)
            if (
                reviewed.id != plugin
                or reviewed.channel != channel
                or reviewed.sdk != 2
                or reviewed.access is None
                or _snapshot(reviewed) != scope
            ):
                raise ValueError
        except ValueError:
            raise ApiError("conflict", f"Plugin {plugin} needs a new review") from None
        return Receipt(actor, reviewed)

    return Decisions(
        revision,
        decode(admin["actor_id"], admin["scope"]),
        decode(latest["actor_id"], latest["scope"]) if latest["decision"] == "opt_in" else None,
    )


def record(
    app: AppState,
    actor: Principal,
    proposal: AccessRequest,
    *,
    decision: PluginDecision,
    expected_revision: int,
) -> int:
    """Compare the reviewed scope and the revision before recording one human decision.

    A fresh approval supersedes all earlier decisions. Owner consent is always a separate
    action. Revocation remains possible if the plugin is missing or its channel changed.
    """
    target = Target(proposal.project_id, proposal.plugin.id, proposal.plugin.channel)
    with write_tx(app.db, app.bus) as tx:
        return save(
            tx, app, actor, target, proposal, decision=decision, expected_revision=expected_revision
        )


def save(
    tx: Tx,
    app: AppState,
    actor: Principal,
    target: Target,
    proposal: AccessRequest | None,
    *,
    decision: PluginDecision,
    expected_revision: int,
) -> int:
    """Only revocation can refer to an older channel without a loaded declaration."""
    project = target.project_id
    require_session(tx, actor)
    if not actor.is_admin:
        raise ApiError("forbidden", "Admin only")
    agent_access.require_human_admin(tx, actor.id)
    if decision in {"opt_in", "withdraw"}:
        agent_access.require_owner(tx, actor.id, app.settings.owner_user_id)
    require_active_project(tx, project)
    if decision not in {"approve", "opt_in", "revoke", "withdraw"}:
        raise ApiError("conflict", "Unknown plugin decision")
    if decision in {"approve", "opt_in"}:
        registry = app.services.get("plugins")
        item = registry.get(target.plugin_id) if registry else None
        reviewed = item.current_review() if item is not None else None
        if (
            proposal is None
            or item is None
            or reviewed is None
            or reviewed.id != target.plugin_id
            or reviewed.channel != target.channel
            or reviewed.access is None
            or AccessRequest.declared(project, reviewed) != proposal
        ):
            raise ApiError("conflict", f"Plugin {target.plugin_id} needs a current review")
        if proposal.guard_names and (not item.may_veto or item.guard_dispatch is None):
            raise ApiError("forbidden", f"Plugin {target.plugin_id} cannot register a veto")
        if project_access.access_state(tx) != "active":
            raise ApiError("forbidden", f"Plugin {target.plugin_id} needs active project access")
    previous = revision_of(tx, project, target.plugin_id, target.channel)
    if previous != expected_revision:
        raise ApiError(
            "version_conflict",
            "The plugin decision changed",
            {"currentRevision": previous},
        )
    if decision == "opt_in":
        if proposal is None or not proposal.guard_names:
            raise ApiError("conflict", "There is no refusing guard to opt into")
        admin = read(tx, project, target.plugin_id, target.channel).approval
        if admin is None or not AccessRequest.declared(project, admin.plugin).covers(proposal):
            raise ApiError("forbidden", f"Plugin {target.plugin_id} needs admin approval")
        agent_access.require_human_admin(tx, admin.actor_id)
    revision = previous + 1
    if not previous and decision in {"revoke", "withdraw"}:
        raise ApiError("not_found", "No plugin decision to revoke")
    scope = (
        _snapshot(proposal.plugin)
        if proposal is not None and decision in {"approve", "opt_in"}
        else None
    )
    _append(tx, target, decision=decision, actor_id=actor.id, revision=revision, scope=scope)
    audit.record(
        tx,
        actor_id=actor.id,
        action="plugins.review",
        target_id=project,
        outcome=decision,
        evidence={"plugin": target.plugin_id, "channel": target.channel, "revision": revision},
    )
    return revision


def _append(
    tx: Tx,
    target: Target,
    *,
    decision: PluginDecision,
    actor_id: str,
    revision: int,
    scope: str | None,
) -> None:
    """Only after the domain service checks the session, scope and revision in this write."""
    project_id = target.project_id
    key = f"{target.plugin_id}:{target.channel}:{revision}"
    actions = ("plugin.switch",)
    entry = Entry(
        "plugin_permission_receipts",
        "insert",
        project_id,
        key=key,
        value=decision,
        required_actions=actions,
    )
    with authorize(tx, actions, (entry,)):
        tx.execute(
            "INSERT INTO plugin_permission_receipts"
            " (project_id,receipt_id,plugin_id,channel,revision,decision,actor_id,saved_at,scope)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (
                project_id,
                key,
                target.plugin_id,
                target.channel,
                revision,
                decision,
                actor_id,
                now_iso(),
                scope,
            ),
        )
