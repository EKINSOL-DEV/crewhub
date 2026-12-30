"""The human Intake boundary, called inside the same transaction as the proposed change.

No production adapter exists. A stored project switch never constitutes permission to
use the plugin. The host still needs to check the implementation and the approved
plugin policy per action. The checks here can only narrow those decisions.
"""

from dataclasses import dataclass
from typing import Literal, Protocol

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import permission_check
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.intake import Destination
from crewhub_loops.domain import agent_access, held_roles, plugins, project_access
from crewhub_loops.domain.intake_history import Reviewer
from crewhub_loops.domain.intake_store import UnavailableError
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.tx import Tx
from crewhub_loops.plugins import intake_guard


class Host(Protocol):
    """Core-owned authority. Never constructed from a caller's request or plugin code."""

    def permits(
        self,
        tx: Tx,
        actor: Principal,
        project: str,
        action: str,
        *,
        destination: Destination | None = None,
    ) -> bool:
        """Check implementation, receipts, switch and mandatory rules for this exact scope.

        Admission requires a specific board status. No other action takes one.
        """
        ...

    def lead_takes_part(self, tx: Tx, project: str) -> bool:
        """Whether requests go to the project's lead at all."""
        ...

    def owner(self, tx: Tx) -> str: ...

    def notify(
        self,
        tx: Tx,
        owner: str,
        project: str,
        version: int,
        *,
        setting: Literal["policy", "prompt"] = "policy",
    ) -> None:
        """Enqueue a policy publication notice in this transaction. No policy text."""
        ...


def absent() -> ApiError:
    """The answer of a project that does not exist (`projects.get_project_by_id`), word for word."""
    return ApiError("not_found", "Project not found")


def _deny() -> ApiError:
    return ApiError("forbidden", "This Intake action is unavailable")


def _grants(tx: Tx, project: str, who: str) -> frozenset[str]:
    return frozenset(role.id for role in held_roles.held_roles(tx, who, project))


def _role(tx: Tx, who: str) -> str:
    tx.assert_not_frozen(who)
    user = tx.query_one(
        "SELECT u.role FROM users u JOIN principals p ON p.id = u.principal_id"
        " WHERE p.id = ? AND p.kind = 'user' AND u.disabled = 0",
        (who,),
    )
    if user is None:
        raise _deny()
    return str(user["role"])


def reviewer(tx: Tx, project: str, who: str) -> Reviewer:
    """Reconstruct even the first reviewer's rights before accepting a second decision."""
    _role(tx, who)
    if project_access.is_restricted(tx, who):
        raise _deny()
    grants = _grants(tx, project, who)
    return Reviewer(who, "triager" in grants, "sensitive_reviewer" in grants)


@dataclass(frozen=True)
class Session:
    tx: Tx
    actor: Principal
    project_id: str
    host: Host | None = None

    def require(self, action: str, *, destination: Destination | None = None) -> None:
        tx, actor, project = self.tx, self.actor, self.project_id
        require_active_project(tx, project)
        # Erasing also works where Intake was switched off. No plugin is asked, so none stops it
        erasing = action == "intake.erase"
        if not (erasing and self._frozen()) and (
            self.host is None
            or intake_guard.ID not in tx.verified_plugin_storage
            or not plugins.state_of(tx, project, intake_guard.ID)[0]
            or not project_access.surely_on(tx)
            or intake_guard.removed(tx)
            or not intake_guard.intact(tx)
        ):
            raise UnavailableError("Intake is not active in this project")
        self._itself()
        roles = held_roles.held_roles(tx, actor.id, project)
        grants = frozenset(role.id for role in roles)
        decision = permission_check.decide_by_roles(
            action, permission_check.caller_kinds(actor), lambda _: roles
        )
        if decision.outcome == "deny":
            raise _deny()
        if action in {"intake.submit", "intake.read_own", "intake.reply"}:
            if "intake" not in grants:
                raise _deny()
        elif action == "intake.sensitive_review":
            if "sensitive_reviewer" not in grants:
                raise _deny()
        elif action in {"intake.policy_publish", "intake.policy_edit"}:
            agent_access.require_human_admin(tx, actor.id)
        elif action in {"intake.requester_view", "intake.erase"}:
            if "project_admin" not in grants and not actor.is_admin:
                raise _deny()
        elif "triager" not in grants:
            raise _deny()
        if (action == "intake.admit") != (destination is not None):
            raise _deny()
        if erasing:
            tx.asked = True  # the role was asked, and Intake has no say in it
            return
        if (
            self.host is None
            or self.host.permits(tx, actor, project, action, destination=destination) is not True
        ):
            raise _deny()
        tx.asked = True  # this is the question of Intake (`role_asks.look_back`)

    def _frozen(self) -> bool:
        """Intake was on in this project and was switched off. Its storage is whole."""
        tx = self.tx
        return (
            self.host is not None
            and not self.actor.restricted
            and intake_guard.ID in tx.verified_plugin_storage
            and project_access.surely_on(tx)
            and not intake_guard.removed(tx)
            and intake_guard.intact(tx)
            and plugins.state_of(tx, self.project_id, intake_guard.ID)[1] > 0
            and intake_guard.verified_switch(tx, self.project_id, enabled=False)
        )

    def require_inbox(self) -> bool:
        """For reading what a triager reads. True: Intake was switched off here. Then the requests
        are kept, triagers and project admins read them, and nothing can be done with them until
        it is on again. Everybody else hears what they hear of a project without Intake."""
        tx, project = self.tx, self.project_id
        if not self._frozen():
            self.require("intake.ask")
            return False
        require_active_project(tx, project)
        try:
            self._itself()
        except ApiError:
            raise UnavailableError("Intake is not active in this project") from None
        if _grants(tx, project, self.actor.id).isdisjoint({"triager", "project_admin"}):
            raise UnavailableError("Intake is not active in this project")
        return True

    def require_page(self) -> bool:
        """For reading the Intake page. True: only to remove a file or to erase, by somebody who
        is a project admin here and no triager. They decide nothing and are counted nowhere: the
        acts and the numbers never ask this. A triager hears it when they are refused, so that
        they never read a page without its proposal and take it for all there is."""
        try:
            self.require_inbox()  # switched off here it lets a project admin in as well
            return not self._holds("triager")
        except (ApiError, UnavailableError) as refused:
            if self.actor.restricted or self._holds("triager") or not self._holds("project_admin"):
                raise
            try:
                self.require("intake.erase")
            except (ApiError, UnavailableError):
                raise refused from None
        return True

    def _holds(self, role: str) -> bool:
        return role in _grants(self.tx, self.project_id, self.actor.id)

    def _itself(self) -> None:
        """The session of a person whose account still is what the session says."""
        tx, actor = self.tx, self.actor
        if (
            not actor.is_human
            or actor.via != "session"
            or actor.bound_user is not None
            or _role(tx, actor.id) != actor.role
            or project_access.is_restricted(tx, actor.id) != actor.restricted
        ):
            raise _deny()
