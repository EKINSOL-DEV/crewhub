"""Project approval for SDK 2 plugins, evaluated offline before the permission switch.

The loader freezes the manifest. Core binds its requested operations to that copy and
to one project. Neither a plugin nor a client supplies an approval, check or principal.
A decision here grants no role, changes no switch and records no implicit consent.
"""

import logging
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import InitVar, dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth import permission_check, permission_roles
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.common import STATUSES, Status
from crewhub_loops.contracts.plugins import Channel
from crewhub_loops.domain import agent_access, feature_enablement, project_access
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.plugins.reviewed import ReviewedManifest
from crewhub_loops.semver import includes_range

if TYPE_CHECKING:
    from crewhub_loops.plugins.loader import Installed, PluginRegistry

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Permission:
    """An action at one status. None means a status-independent operation, never a wildcard."""

    action: str
    status: Status | None = None
    guards: frozenset[str] = frozenset()
    required: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if not any(a.id == self.action for a in catalogue.actions(scope=catalogue.PROJECT)):
            raise ValueError("A plugin must request a known project action")
        if self.status is not None and self.status not in STATUSES:
            raise ValueError("Unknown ticket status")
        if not isinstance(self.guards, frozenset) or not isinstance(self.required, frozenset):
            raise ValueError("Guard declarations must be immutable")
        if not self.required <= self.guards or any(not name.strip() for name in self.guards):
            raise ValueError("A required guard must name a declared check")


@dataclass(frozen=True, slots=True)
class AccessRequest:
    project_id: str
    plugin: ReviewedManifest
    permissions: tuple[Permission, ...]
    before_disable: str | None = None

    def __post_init__(self) -> None:
        if self.plugin.sdk != 2 or not self.project_id:
            raise ValueError("Expected an SDK 2 plugin and project")
        if self.before_disable is not None and not self.before_disable.strip():
            raise ValueError("A switch-off guard must have a name")
        if not isinstance(self.permissions, tuple):
            raise ValueError("Permission declarations must be immutable")
        if len({(p.action, p.status) for p in self.permissions}) != len(self.permissions):
            raise ValueError("An operation cannot have two guard policies")

    @property
    def guard_names(self) -> frozenset[str]:
        names = frozenset(name for p in self.permissions for name in p.guards)
        return names if self.before_disable is None else names | {self.before_disable}

    def permission(self, action: str, status: Status | None) -> Permission | None:
        return next((p for p in self.permissions if (p.action, p.status) == (action, status)), None)

    def covers(self, current: "AccessRequest") -> bool:
        """A renamed plugin, another channel or a different project needs its own review."""
        old, new = self.plugin, current.plugin
        if (self.project_id, old.id, old.channel) != (current.project_id, new.id, new.channel):
            return False
        # A new veto increases control. Dropping this mandatory check weakens protection.
        if self.before_disable != current.before_disable:
            return False
        if not (
            set(new.commands) <= set(old.commands)
            and set(new.host_tasks) <= set(old.host_tasks)
            and set(new.hosts) <= set(old.hosts)
            and set(new.installation_wide) <= set(old.installation_wide)
            and set(new.secrets) <= set(old.secrets)
        ):
            return False
        prerequisites = dict(new.prerequisites)
        if any(
            key not in prerequisites or not includes_range(bound, prerequisites[key])
            for key, bound in old.prerequisites
        ):
            return False
        for now in current.permissions:
            before = self.permission(now.action, now.status)
            # Adding a veto widens control. Removing a required protection widens access.
            if (
                before is None
                or not now.guards <= before.guards
                or not before.required <= now.required
            ):
                return False
        return True


def require_person(reader: Reader, actor: Principal) -> None:
    if (
        not actor.is_human
        or actor.bound_user is not None
        or actor.restricted
        or project_access.is_restricted(reader, actor.id)
    ):
        raise ApiError("forbidden", "A signed-in person is required")


def require_session(reader: Reader, actor: Principal) -> None:
    require_person(reader, actor)
    if actor.via != "session":
        raise ApiError("forbidden", "A signed-in session is required")


@dataclass(frozen=True, slots=True)
class Approval:
    """Only a currently enabled admin's own session can approve any release channel."""

    app: AppState = field(repr=False)
    actor: InitVar[Principal]
    request: AccessRequest
    admin_id: str = field(init=False)

    def __post_init__(self, actor: Principal) -> None:
        with self.app.db.reading() as reader:
            require_session(reader, actor)
            if not actor.is_admin:
                raise ApiError("forbidden", "Admin only")
            agent_access.require_human_admin(reader, actor.id)
            require_active_project(reader, self.request.project_id)
            object.__setattr__(self, "admin_id", actor.id)


@dataclass(frozen=True, slots=True)
class GuardConsent:
    """A distinct owner action even when the owner was also the approving admin."""

    app: AppState = field(repr=False)
    actor: InitVar[Principal]
    request: AccessRequest
    owner_id: str = field(init=False)

    def __post_init__(self, actor: Principal) -> None:
        with self.app.db.reading() as reader:
            require_session(reader, actor)
            if not actor.is_admin:
                raise ApiError("owner_only", "Only the owner can allow a refusing guard")
            agent_access.require_owner(reader, actor.id, self.app.settings.owner_user_id)
            require_active_project(reader, self.request.project_id)
            if not self.request.guard_names:
                raise ApiError("conflict", "There is no refusing guard to opt into")
            object.__setattr__(self, "owner_id", actor.id)


@dataclass(frozen=True, slots=True)
class Change:
    plugin_id: str
    channel: Channel
    project_id: str
    action: str
    status: Status | None


type Checks = Mapping[tuple[str, str], Callable[[Change], bool]]


def require_ready(
    app: AppState,
    reader: Reader,
    request: AccessRequest,
    *,
    approval: Approval | None,
    consent: GuardConsent | None,
    checks: Checks,
    disabling: bool = False,
) -> None:
    """For both enablement review and the check in the proposed write transaction."""
    plugin = request.plugin.id
    if (
        not isinstance(approval, Approval)
        or approval.app is not app
        or not approval.request.covers(request)
    ):
        raise ApiError("forbidden", f"Plugin {plugin} needs admin approval")
    agent_access.require_human_admin(reader, approval.admin_id)
    require_active_project(reader, request.project_id)
    guards = request.guard_names
    if disabling:
        guards = frozenset({request.before_disable}) if request.before_disable else frozenset()
    elif plugin == "intake" and not any(p.required for p in request.permissions):
        raise ApiError("conflict", "Plugin intake needs its refusing checks")
    if guards:
        if (
            not isinstance(consent, GuardConsent)
            or consent.app is not app
            or not consent.request.covers(request)
        ):
            raise ApiError("forbidden", f"Plugin {plugin} needs owner opt-in")
        agent_access.require_owner(reader, consent.owner_id, app.settings.owner_user_id)
        if any(not callable(checks.get((plugin, name))) for name in guards):
            raise ApiError("conflict", f"Plugin {plugin} is missing a check")


@dataclass(frozen=True, slots=True)
class PluginPolicy:
    """Installed by core only. No plugin receives or supplies the project's decisions.

    Each entry is one project's decision for this release channel. A new review replaces
    the old one. A missing review never falls back to one from another project or channel.
    """

    plugin: ReviewedManifest
    permissions: tuple[Permission, ...]
    checks: Checks
    decisions: Mapping[str, tuple[Approval, GuardConsent | None]]
    before_disable: str | None = None
    notify: Callable[[Change], None] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "checks", MappingProxyType(dict(self.checks)))
        object.__setattr__(self, "decisions", MappingProxyType(dict(self.decisions)))

    def review(
        self, app: AppState, tx: Tx, project_id: str, *, disabling: bool = False
    ) -> AccessRequest:
        request = AccessRequest(project_id, self.plugin, self.permissions, self.before_disable)
        decision = self.decisions.get(project_id)
        require_ready(
            app,
            tx,
            request,
            approval=decision[0] if decision else None,
            consent=decision[1] if decision else None,
            checks=self.checks,
            disabling=disabling,
        )
        return request


def _installed(app: AppState, plugin: str) -> "Installed":
    registry: PluginRegistry | None = app.services.get("plugins")
    item = registry.get(plugin) if registry is not None else None
    if item is None:
        raise ApiError("not_found", f"Plugin {plugin} is not installed")
    return item


def _policy(app: AppState, plugin: str) -> tuple["Installed", PluginPolicy | None]:
    item = _installed(app, plugin)
    policy = item.permission_policy
    if policy is not None and (
        item.current_review() != policy.plugin or policy.plugin.id != plugin
    ):
        raise ApiError("conflict", f"Plugin {plugin} needs a current review")
    return item, policy


def check_switch(
    app: AppState, tx: Tx, project_id: str, plugin: str, *, enabling: bool, disabling: bool
) -> None:
    """After compare, before either adapter writes. Existing plugins keep their switches."""
    if enabling:
        _, policy = _policy(app, plugin)
        if policy is None:
            if plugin == "intake":
                raise ApiError("forbidden", "Plugin intake needs its checks and owner opt-in")
            return
        if project_access.access_state(tx) != "active":
            raise ApiError("forbidden", f"Plugin {plugin} needs active project access")
        policy.review(app, tx, project_id)
        return
    if not disabling:
        return
    item = _installed(app, plugin)
    policy = item.permission_policy
    if policy is None or policy.before_disable is None:
        return
    check = policy.checks.get((plugin, policy.before_disable))
    if not callable(check):
        raise ApiError("conflict", f"Plugin {plugin} is missing a switch-off check")

    # A stale review has no authority to run code or veto removal of access.
    # An authorized, current veto still has to answer explicitly.
    if (
        item.current_review() != policy.plugin
        or policy.plugin.id != plugin
        or project_access.access_state(tx) != "active"
    ):
        log.warning("Plugin %s inactive check skipped during switch-off", plugin)
        return
    try:
        policy.review(app, tx, project_id, disabling=True)
    except ApiError as exc:
        if exc.code not in {"forbidden", "owner_only"}:
            raise
        log.warning("Plugin %s expired approval skipped during switch-off", plugin)
        return
    change = Change(plugin, policy.plugin.channel, project_id, "plugin.switch", None)
    try:
        accepted = check(change)
    except Exception as exc:
        if not item.guard_refused(exc):
            # The sole exception to fail-closed is the feature's own crash on switch-off.
            log.warning("Plugin %s check crashed during switch-off", plugin)
            return
        accepted = False
    if accepted is not True:
        raise ApiError("conflict", f"Plugin {plugin} refused switch-off")


def _authorize(tx: Tx, actor: Principal, project_id: str, action: str) -> None:
    """Only unconditional project rights of a current person can pass this first adapter."""
    require_session(tx, actor)
    row = tx.query_one(
        "SELECT u.role FROM users u JOIN principals p ON p.id = u.principal_id"
        " WHERE p.id = ? AND p.kind = 'user' AND u.disabled = 0",
        (actor.id,),
    )
    if row is None or row["role"] != actor.role or project_access.access_state(tx) != "active":
        raise ApiError("forbidden", "Current project access is required")
    held = {
        grant.role
        for grant in project_access.live_roles(tx, project_id)
        if grant.principal_id == actor.id
    }
    roles = tuple(role for role in permission_roles.ROLES if role.id in held)
    decision = permission_check.decide_by_roles(
        action, permission_check.caller_kinds(actor), lambda _: roles
    )
    if decision.outcome != "allow":
        raise ApiError("forbidden", "This change needs permission in this project")


def _check_enabled(app: AppState, tx: Tx, request: AccessRequest) -> None:
    """Use the loader's snapshot and the same effective switch as the hook dispatcher."""
    plugin = request.plugin.id
    graph = app.services["plugins"].enablement_graph
    if not isinstance(
        graph, feature_enablement.Graph
    ) or plugin not in feature_enablement.effective_ids(
        tx, app.feature_states, request.project_id, graph
    ):
        raise ApiError("conflict", f"Plugin {plugin} is unavailable in this project")


@contextmanager
def checked_write(
    app: AppState,
    actor: Principal,
    project_id: str,
    plugin: str,
    *,
    action: str,
    status: Status | None,
) -> Iterator[Tx]:
    """Internal transaction for a core writer. No plugin receives a transaction or actor.

    The writer retains all existing domain checks. Guards see only the immutable operation
    under review. Refusing or failing one rolls back the entire unit. Only a successful
    commit can notify, and a notification exception cannot expose its text in the log.
    """

    def committed() -> None:
        if notify is not None:
            try:
                notify(change)
            except Exception:
                log.warning("Plugin %s notification failed", plugin)

    with write_tx(app.db, app.bus, after_commit=committed) as tx:
        _authorize(tx, actor, project_id, action)
        item, policy = _policy(app, plugin)
        if policy is None:
            raise ApiError("forbidden", f"Plugin {plugin} has no approved policy")
        request = policy.review(app, tx, project_id)
        notify = policy.notify
        change = Change(plugin, request.plugin.channel, project_id, action, status)
        rule = request.permission(action, status)
        if rule is None:
            raise ApiError("forbidden", f"Plugin {plugin} did not declare this change")
        _check_enabled(app, tx, request)
        yield tx
        for name in sorted(rule.guards):
            try:
                accepted = policy.checks[plugin, name](change)
            except Exception as exc:
                if not item.guard_refused(exc):
                    raise ApiError(
                        "conflict", f"Plugin {plugin} could not check this change"
                    ) from None
                accepted = False
            if accepted is not True:
                raise ApiError("conflict", f"Plugin {plugin} refused this change")
