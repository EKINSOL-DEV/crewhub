"""Private host adapter for one trusted Intake implementation.

The host binds a reviewed context and a bounded guard runner. There is no
production registration. The Intake services retain their actor, role, scope,
revision and content checks in the same write as each authorization.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.intake import Destination
from crewhub_loops.domain import (
    agent_access,
    intake_lead,
    intake_notices,
    plugin_permissions,
    project_access,
    write_journal,
)
from crewhub_loops.domain.intake_lead import Run
from crewhub_loops.domain.intake_look import looking
from crewhub_loops.domain.intake_store import UnavailableError
from crewhub_loops.domain.plugin_permissions import (
    AccessRequest,
    Change,
    Permission,
    PluginPolicy,
)
from crewhub_loops.domain.tx import Tx, verified_storage, write_tx
from crewhub_loops.plugins import intake_guard

if TYPE_CHECKING:
    from crewhub_loops.plugins.hook_context import Sdk2Context
    from crewhub_loops.plugins.loader import Installed, PluginRegistry

Setting = Literal["policy", "prompt"]
NOTICE_PAGE_SIZE = 6


@dataclass(frozen=True, slots=True)
class OwnerNotice:
    project_id: str
    setting: Setting
    revision: int


@dataclass(frozen=True, slots=True)
class IntakeHost:
    app: AppState
    context: "Sdk2Context"
    resolve_run: Callable[[Tx, str, str], Run | None] | None = None

    def _active(
        self, tx: Tx, project: str
    ) -> tuple["Installed", PluginPolicy, AccessRequest] | None:
        registry: PluginRegistry | None = self.app.services.get("plugins")
        item = registry.get(intake_guard.ID) if registry else None
        if (
            (isinstance(tx, Tx) and (tx.ended or not tx.write_journal_on))
            or tx.verified_plugin_storage is not verified_storage(self.app.db)
            or intake_guard.ID not in tx.verified_plugin_storage
            or item is None
            or not item.reserved_intake
            or not item.may_veto
            or item.context is not self.context
            or item.manifest.access is None
            or project_access.access_state(tx) != "active"
            or intake_guard.removed(tx)
            or not intake_guard.intact(tx)
        ):
            return None
        _, policy = plugin_permissions._policy(self.app, tx, project, intake_guard.ID)
        if (
            policy is None
            or policy.plugin.access is None
            or not intake_guard.verified_switch(
                tx, project, channel=policy.plugin.channel, enabled=True
            )
        ):
            return None
        request = policy.review(self.app, tx, project)
        plugin_permissions._check_enabled(self.app, tx, request)
        return item, policy, request

    def permits(
        self,
        tx: Tx,
        actor: Principal,
        project: str,
        action: str,
        *,
        destination: Destination | None = None,
    ) -> bool:
        """Check the exact operation after Session or Lead has checked the actor."""
        if action == "intake.admit":
            if destination not in ("backlog", "planned"):
                return False
        elif destination is not None:
            return False
        active = self._active(tx, project)
        if active is None:
            return False
        item, policy, request = active
        if action in {"intake.policy_publish", "intake.policy_edit"}:
            # Host-only administration. Project declarations cannot grant this right.
            plugin_permissions.require_session(tx, actor)
            return actor.is_admin and agent_access.is_human_admin(tx, actor.id)
        if not action.startswith("intake."):
            return False
        rule = request.permission(action, destination)
        if rule is None:
            return False
        if not rule.required:
            raise ApiError("conflict", "Plugin intake needs a required check for this change")
        change = Change(intake_guard.ID, request.plugin.channel, project, action, destination)
        self._run(item, policy, rule, change)
        return True

    def lead_takes_part(self, tx: Tx, project: str) -> bool:
        active = self._active(tx, project)
        rule = active[2].permission("intake.classify", None) if active else None
        if rule is None or not rule.required:
            return False
        try:
            intake_lead._lead(tx, project)
        except ApiError:
            return False
        return True

    def _run(
        self, item: "Installed", policy: PluginPolicy, rule: Permission, change: Change
    ) -> None:
        plugin_permissions.run_guards(item, policy, rule, change)

    def current_run(self, tx: Tx, project: str, request_id: str) -> Run | None:
        if self.resolve_run is None or self._active(tx, project) is None:
            return None
        run = self.resolve_run(tx, project, request_id)
        if run and run.scope.project_id == project and run.scope.request_id == request_id:
            return run
        return None

    def owner(self, tx: Tx) -> str:
        owner = self.app.settings.owner_user_id
        tx.assert_not_frozen(owner)
        agent_access.require_owner(tx, owner, owner)
        if project_access.is_restricted(tx, owner):
            raise UnavailableError("The Intake owner is unavailable")
        return owner

    def notify(
        self,
        tx: Tx,
        owner: str,
        project: str,
        version: int,
        *,
        setting: Setting = "policy",
    ) -> None:
        """Tell the owner, unless they published it. Abort the savepoint if the append is absent."""
        published = tx.query_one(
            "SELECT actor_id FROM p_intake_history WHERE project_id=? AND stream_id=?"
            " AND kind=? AND revision=? AND json_extract(payload,'$.owner_id')=?",
            (project, f"@{setting}", f"publish_{setting}", version, owner),
        )
        if owner != self.owner(tx) or setting not in ("policy", "prompt") or published is None:
            raise UnavailableError("Missing private Intake publication")
        intake_notices.published(tx, project, owner, str(published["actor_id"]), setting)

    def notices(
        self,
        actor: Principal,
        project: str,
        setting: Setting,
        *,
        after: int = 0,
        before: int | None = None,
    ) -> tuple[OwnerNotice, ...]:
        """Read committed IDs only. Forward delivery uses after. The owner page uses
        before, starting at zero for the latest page and including one lookahead row.
        """
        if (
            setting not in ("policy", "prompt")
            or type(after) is not int
            or not 0 <= after < 2**63
            or (
                before is not None and (after or type(before) is not int or not 0 <= before < 2**63)
            )
        ):
            raise ValueError("Invalid publication cursor")
        if not write_journal.enabled():  # nothing is being written: what is there is committed
            with looking(self.app.db) as tx:
                return self._published(tx, actor, project, setting, after, before)
        committed: list[OwnerNotice] = []
        with write_tx(self.app.db, after_commit=lambda: committed.extend(batch)) as tx:
            batch = self._published(tx, actor, project, setting, after, before)
        return tuple(committed)

    def _published(
        self,
        tx: Tx,
        actor: Principal,
        project: str,
        setting: Setting,
        after: int,
        before: int | None,
    ) -> tuple[OwnerNotice, ...]:
        plugin_permissions.require_session(tx, actor)
        if not actor.is_admin or actor.id != self.owner(tx):
            raise ApiError("owner_only", "Only the owner may read Intake publications")
        if self._active(tx, project) is None:
            raise UnavailableError("Intake is not active in this project")
        lookup = (
            "SELECT revision FROM p_intake_history WHERE project_id=? AND stream_id=?"
            " AND kind=? AND json_extract(payload,'$.owner_id')=?"
        )
        key = (project, f"@{setting}", f"publish_{setting}", actor.id)
        if before is None:
            rows = tx.query(lookup + " AND revision>? ORDER BY revision LIMIT 100", (*key, after))
        else:
            rows = tx.query(
                lookup + " AND (?=0 OR revision<?) ORDER BY revision DESC LIMIT ?",
                (*key, before, before, NOTICE_PAGE_SIZE + 1),
            )
        return tuple(OwnerNotice(project, setting, row["revision"]) for row in rows)
