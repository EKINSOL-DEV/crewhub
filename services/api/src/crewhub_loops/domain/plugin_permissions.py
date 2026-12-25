"""Project approval for SDK 2 plugins, evaluated offline before the permission switch.

The loader freezes the manifest. Core binds its requested operations to that copy and
to one project. Neither a plugin nor a client supplies an approval, check or principal.
A decision here grants no role, changes no switch and records no implicit consent.
"""

import asyncio
import logging
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import InitVar, dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth import permission_check
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.common import STATUSES, Status
from crewhub_loops.contracts.plugins import Channel
from crewhub_loops.domain import (
    agent_access,
    feature_enablement,
    held_roles,
    plugin_checks,
    project_access,
)
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.plugins.reviewed import ReviewedManifest
from crewhub_loops.semver import includes_range

if TYPE_CHECKING:
    from crewhub_loops.plugins.loader import Installed, PluginRegistry

log = logging.getLogger(__name__)


PROJECT_ACTIONS = frozenset(a.id for a in catalogue.actions(scope=catalogue.PROJECT))


@dataclass(frozen=True, slots=True)
class Permission:
    """An action at one status. None means a status-independent operation, never a wildcard."""

    action: str
    status: Status | None = None
    guards: frozenset[str] = frozenset()
    required: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if self.action not in PROJECT_ACTIONS:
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

    @classmethod
    def declared(cls, project_id: str, plugin: ReviewedManifest) -> "AccessRequest":
        access = plugin.access
        if access is None:
            raise ValueError("No project access declaration")
        if plugin.hosts or plugin.secrets or plugin.installation_wide:
            raise ValueError("Project permissions cannot grant installation-wide access")
        if plugin.commands or plugin.host_tasks:
            # Those helpers lack a verified actor and project at dispatch.
            raise ValueError("Project permissions cannot yet mix with legacy commands")
        permissions = tuple(
            Permission(rule.action, rule.status, frozenset(rule.guards), frozenset(rule.required))
            for rule in access.permissions
        )
        return cls(project_id, plugin, permissions, access.before_disable)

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
        if new.listens and not old.listens:
            return False
        if not (
            set(new.commands) <= set(old.commands)
            and set(new.host_tasks) <= set(old.host_tasks)
            and set(new.hosts) <= set(old.hosts)
            and set(new.installation_wide) <= set(old.installation_wide)
            and set(new.secrets) <= set(old.secrets)
        ):
            return False
        if old.hooks_range is not None and (
            new.hooks_range is None or not includes_range(old.hooks_range, new.hooks_range)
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
            # Adding a veto widens control. Removing a required protection widens access, and a
            # check that becomes required stops the work when it is broken (`plugin_vetoes`).
            if before is None or not now.guards <= before.guards or before.required != now.required:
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
type Said = Literal["refused", "fault", "invalid", "late"]
type GuardDispatch = Callable[[Callable[[Change], bool], Change], bool]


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
    _verify(
        app,
        reader,
        request,
        admin=(approval.admin_id, approval.request)
        if isinstance(approval, Approval) and approval.app is app
        else None,
        owner=(consent.owner_id, consent.request)
        if isinstance(consent, GuardConsent) and consent.app is app
        else None,
        checks=checks,
        disabling=disabling,
    )


def _switch_off_help(channel: Channel) -> str:
    return (
        f'. In Settings > Plugins for this project ({channel}), an admin can choose "Revoke access"'
        ' or the owner can choose "Withdraw blocking checks". Then retry switch-off.'
    )


def _verify(
    app: AppState,
    reader: Reader,
    request: AccessRequest,
    *,
    admin: tuple[str, AccessRequest] | None,
    owner: tuple[str, AccessRequest] | None,
    checks: Checks,
    disabling: bool,
) -> None:
    plugin = request.plugin.id
    if admin is None or not admin[1].covers(request):
        raise ApiError("forbidden", f"Plugin {plugin} needs admin approval")
    agent_access.require_human_admin(reader, admin[0])
    require_active_project(reader, request.project_id)
    guards = request.guard_names
    if disabling:
        # A check for an unrelated write cannot trap an operator during recovery.
        guards = frozenset({request.before_disable}) if request.before_disable else frozenset()
    elif (
        plugin == "intake"
        and _installed(app, plugin).reserved_intake
        and not any(p.required for p in request.permissions)
    ):
        raise ApiError("conflict", "Plugin intake needs its refusing checks")
    if guards:
        if owner is None or not owner[1].covers(request):
            raise ApiError("forbidden", f"Plugin {plugin} needs owner opt-in")
        agent_access.require_owner(reader, owner[0], app.settings.owner_user_id)
        if any(not callable(checks.get((plugin, name))) for name in guards):
            hint = (
                _switch_off_help(request.plugin.channel)
                if disabling and request.plugin.access is not None
                else ""
            )
            raise ApiError("conflict", f"Plugin {plugin} is missing a check{hint}")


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

    @classmethod
    def declared(cls, plugin: ReviewedManifest, checks: Checks) -> "PluginPolicy":
        declaration = AccessRequest.declared("manifest", plugin)
        return cls(plugin, declaration.permissions, checks, {}, declaration.before_disable)

    def review(
        self, app: AppState, tx: Reader, project_id: str, *, disabling: bool = False
    ) -> AccessRequest:
        request = AccessRequest(project_id, self.plugin, self.permissions, self.before_disable)
        if self.plugin.access is not None:
            from crewhub_loops.domain import plugin_receipts

            item = _installed(app, self.plugin.id)
            if request.guard_names and not item.may_veto:
                raise ApiError("forbidden", f"Plugin {self.plugin.id} cannot register a veto")
            if request != AccessRequest.declared(project_id, self.plugin):
                raise ApiError("conflict", f"Plugin {self.plugin.id} needs a current review")
            stored = plugin_receipts.read(tx, project_id, self.plugin.id, self.plugin.channel)

            def claim(receipt: plugin_receipts.Receipt | None) -> tuple[str, AccessRequest] | None:
                if receipt is None:
                    return None
                return receipt.actor_id, AccessRequest.declared(project_id, receipt.plugin)

            _verify(
                app,
                tx,
                request,
                admin=claim(stored.approval),
                owner=claim(stored.consent),
                checks=self.checks,
                disabling=disabling,
            )
            if request.guard_names and item.guard_dispatch is None:
                hint = _switch_off_help(self.plugin.channel) if disabling else ""
                raise ApiError(
                    "conflict", f"Plugin {self.plugin.id} needs a bounded check runner{hint}"
                )
            return request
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


# A person said yes to what a plugin without project access hears, in the request that switched it
# on: the audit line of the switch AS IT STANDS NOW says so. Every other switch has no such word.
_SAID_YES = (
    "SELECT s.updated_by FROM project_plugins s"
    " JOIN projects p ON p.id = s.project_id AND p.archived_at IS NULL"
    " JOIN audit_entries a ON a.target_id = s.project_id AND a.action = 'plugins.enable'"
    " AND a.actor_id = s.updated_by"
    " AND json_extract(a.evidence, '$.plugin') = s.plugin_id"
    " AND json_extract(a.evidence, '$.revision') = s.revision"
    " AND json_type(a.evidence, '$.listens') = 'true'"
    " WHERE s.project_id = ? AND s.plugin_id = ? AND s.enabled = 1 LIMIT 1"
)


def asks_to_listen(item: "Installed | None") -> bool:
    """Its project switch asks a person. With project access the approval does."""
    reviewed = item.current_review() if item is not None else None
    return reviewed is not None and reviewed.listens and reviewed.access is None


def may_listen(item: "Installed | None", reader: Reader, project_id: str) -> bool:
    """Next to its switch and approval, which the caller reads. Read each time, never kept."""
    if item is None or not asks_to_listen(item):
        reviewed = item.current_review() if item is not None else None
        # `covers` compared the approval with a version that listens
        return reviewed is not None and reviewed.listens and reviewed.access is not None
    row = reader.query_one(_SAID_YES, (project_id, item.manifest.id))
    # as for an approval: it ends when that person is no enabled admin any more
    return row is not None and agent_access.is_human_admin(reader, str(row["updated_by"]))


def reviewed_before(reader: Reader, project: str, plugin: str) -> bool:
    # Revocation must never turn a scoped package into an unrestricted legacy plugin.
    return (
        reader.query_one(
            "SELECT 1 FROM plugin_permission_receipts WHERE project_id=? AND plugin_id=? LIMIT 1",
            (project, plugin),
        )
        is not None
    )


class MissingAccessError(ApiError):
    """A previously reviewed plugin now lacks a project declaration."""


class UnavailableRequirementError(ApiError):
    """The plugin cannot run with its current project prerequisites."""


def _policy(
    app: AppState, reader: Reader, project_id: str, plugin: str
) -> tuple["Installed", PluginPolicy | None]:
    item = _installed(app, plugin)
    policy: PluginPolicy | None = item.permission_policy
    if policy is None and (
        item.manifest.access is not None or reviewed_before(reader, project_id, plugin)
    ):
        failure = MissingAccessError if item.manifest.access is None else ApiError
        raise failure(
            "conflict",
            f"Plugin {plugin} is missing its declared checks. Restore a version with checks",
        )
    if policy is not None and (
        item.current_review() != policy.plugin or policy.plugin.id != plugin
    ):
        raise ApiError("conflict", f"Plugin {plugin} needs a current review")
    return item, policy


def _check(
    item: "Installed",
    policy: PluginPolicy,
    name: str,
    change: Change,
    until: float,
    watch: plugin_checks.Watch | None = None,
) -> bool:
    check = policy.checks[change.plugin_id, name]
    if policy.plugin.access is None:
        # The in-memory host policy has no SDK registration.
        return plugin_checks.bounded(lambda: check(change), until)
    watch = watch or item.watch
    dispatch = watch.run if watch is not None else item.guard_dispatch
    if not item.may_veto or dispatch is None:
        return False
    slots = watch.slots if watch is not None else None
    return plugin_checks.bounded(lambda: dispatch(check, change), until, slots)


def check_switch(
    app: AppState, tx: Tx, project_id: str, plugin: str, *, enabling: bool, disabling: bool
) -> None:
    """After compare, before either adapter writes. Existing plugins keep their switches."""
    if enabling:
        item, policy = _policy(app, tx, project_id, plugin)
        if policy is None:
            if item.reserved_intake:
                raise ApiError("forbidden", "Plugin intake needs its checks and owner opt-in")
            return
        if project_access.access_state(tx) != "active":
            raise ApiError("forbidden", f"Plugin {plugin} needs active project access")
        policy.review(app, tx, project_id)
        return
    registry: PluginRegistry | None = app.services.get("plugins")
    if disabling and (registry is None or registry.get(plugin) is None):
        return  # it is gone, so nobody is left to ask: taking it off always works
    item = _installed(app, plugin)
    if not disabling or item.watch is not None:
        return  # a plugin of somebody else is never asked whether it may go off
    policy = item.permission_policy
    if (policy is None or policy.plugin.access is not None) and not item.may_veto:
        return
    current = item.current_review()
    # A stale review has no authority to run code or veto removal of access.
    # An authorized, current veto still has to answer explicitly.
    if (
        current is None
        or current.id != plugin
        or (policy is not None and current != policy.plugin)
        or not project_access.surely_on(tx)
    ):
        log.warning("Plugin %s inactive check skipped during switch-off", plugin)
        return
    if policy is None or policy.plugin.access is not None:
        from crewhub_loops.domain import plugin_receipts

        try:
            stored = plugin_receipts.read(tx, project_id, plugin, current.channel)
        except ApiError as exc:
            if exc.code != "conflict":
                raise
            log.warning("Plugin %s invalid approval skipped during switch-off", plugin)
            return
        guard = stored.active_switch_guard(app, tx)
        if guard is not None and (policy is None or policy.before_disable != guard):
            hint = _switch_off_help(current.channel)
            raise ApiError("conflict", f"Plugin {plugin} is missing its switch-off check{hint}")
    if policy is None or policy.before_disable is None:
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
        accepted = _check(item, policy, policy.before_disable, change, plugin_checks.deadline())
    except TimeoutError:
        hint = (
            _switch_off_help(policy.plugin.channel)
            if policy.plugin.access is not None
            else ". Withdraw its authority before switch-off"
        )
        raise ApiError("conflict", f"Plugin {plugin} check timed out{hint}") from None
    except asyncio.CancelledError:
        log.warning("Plugin %s check cancelled during switch-off", plugin)
        return
    except Exception as exc:
        if not item.guard_refused(exc):
            # The sole exception to fail-closed is the feature's own crash on switch-off.
            log.warning("Plugin %s check crashed during switch-off", plugin)
            return
        accepted = False
    if accepted is not True:
        raise ApiError("conflict", f"Plugin {plugin} refused switch-off")


def require_route_access(app: AppState, reader: Reader, project_id: str, plugin: str) -> None:
    """A saved on-switch alone must not survive revocation or a changed declaration."""
    item, policy = _policy(app, reader, project_id, plugin)
    if item.reserved_intake and policy is None:
        raise ApiError("forbidden", "Plugin intake needs its checks and owner opt-in")
    if policy is not None:
        if project_access.access_state(reader) != "active":
            raise ApiError("forbidden", f"Plugin {plugin} needs active project access")
        request = policy.review(app, reader, project_id)
        _check_enabled(app, reader, request)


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
    # Only people pass here, so the kinds need no project. A later check for agents must take the
    # kinds (is it the lead HERE?) and the roles from the same reading in `held_roles`.
    roles = held_roles.held_roles(tx, actor.id, project_id)
    decision = permission_check.decide_by_roles(
        action, permission_check.caller_kinds(actor), lambda _: roles
    )
    if decision.outcome != "allow":
        raise ApiError("forbidden", "This change needs permission in this project")


def _check_enabled(app: AppState, tx: Reader, request: AccessRequest) -> None:
    """The original switch decides. A clean mirror can drift after verification."""
    plugin = request.plugin.id
    switch = app.feature_states.plugin_switch(tx, request.project_id, plugin)
    if switch is None or not switch.enabled:
        raise ApiError("conflict", f"Plugin {plugin} is unavailable in this project")
    graph = app.services["plugins"].enablement_graph
    if not isinstance(
        graph, feature_enablement.Graph
    ) or plugin not in feature_enablement.effective_ids(
        tx, app.feature_states, request.project_id, graph, original=True
    ):
        failure = (
            UnavailableRequirementError
            if isinstance(graph, feature_enablement.Graph) and graph.requires.get(plugin)
            else ApiError
        )
        raise failure("conflict", f"Plugin {plugin} is unavailable in this project")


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
            except (Exception, asyncio.CancelledError):
                log.warning("Plugin %s notification failed", plugin)

    with write_tx(app.db, app.bus, after_commit=committed) as tx:
        _authorize(tx, actor, project_id, action)
        item, policy = _policy(app, tx, project_id, plugin)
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
        run_guards(item, policy, rule, change)


def run_guards(item: "Installed", policy: PluginPolicy, rule: Permission, change: Change) -> None:
    """Host only. No plugin receives a transaction or chooses its own check list."""
    said = guards_say(item, policy, rule, change, plugin_checks.deadline())
    if said in ("fault", "late"):
        raise ApiError("conflict", f"Plugin {change.plugin_id} could not check this change")
    if said is not None:
        raise ApiError("conflict", f"Plugin {change.plugin_id} refused this change")


def guards_say(
    item: "Installed",
    policy: PluginPolicy,
    rule: Permission,
    change: Change,
    until: float,
    watch: plugin_checks.Watch | None = None,
) -> Said | None:
    """What the checks of this rule say, one after the other; None: every one said yes. `watch`:
    whose place and time it is, for a plugin that has two."""
    for name in sorted(rule.guards):
        try:
            accepted = _check(item, policy, name, change, until, watch)
        except TimeoutError:
            return "late"
        except (Exception, asyncio.CancelledError) as exc:
            if isinstance(exc, asyncio.CancelledError) or not item.guard_refused(exc):
                return "fault"
            return "refused"
        if accepted is not True:
            return "refused" if accepted is False else "invalid"
    return None
