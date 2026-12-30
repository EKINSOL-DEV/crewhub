"""Plan one agent's legacy roles after a change of standing in one project.

The caller supplies the post-change facts and the complete live rows from the same
snapshot. This calculation neither applies roles nor selects a retention policy.
"""

from dataclasses import dataclass

from crewhub_loops.auth.permission_check import caller_kinds
from crewhub_loops.auth.permission_roles import ORDINARY_ROLES
from crewhub_loops.domain.project_access import STATES, RoleRow, State
from crewhub_loops.domain.project_access_preview import Project, Standing, mapped_grants

_ORDINARY = frozenset(role.id for role in ORDINARY_ROLES)


@dataclass(frozen=True)
class AgentCompatPlan:
    """An ending names its original live row. All changes share one new revision."""

    project_id: str
    agent_id: str
    base_revision: int | None
    ending: tuple[RoleRow, ...] = ()
    granting: tuple[RoleRow, ...] = ()

    @property
    def next_revision(self) -> int | None:
        if self.base_revision is None or not (self.ending or self.granting):
            return None
        return self.base_revision + 1


def _agent(project: Project, agent_id: str) -> Standing:
    subjects = {a.principal.id: a for a in project.standings}
    if not agent_id or agent_id not in subjects or len(subjects) != len(project.standings):
        raise ValueError("Missing or duplicate standing")
    if project.lead_id is None:
        if not project.archived:  # an archived project's lead may have been removed
            raise ValueError("Missing project lead")
    elif project.lead_id not in subjects or subjects[project.lead_id].principal.kind != "agent":
        raise ValueError("Missing or inconsistent project lead standing")
    agent = subjects[agent_id]
    p = agent.principal
    if (
        p.kind != "agent"
        or p.via != "key"
        or p.key_scope != "agent"
        or p.agent_role not in ("lead", "router", "probe")
        or p.restricted
    ):
        raise ValueError("Expected the agent's own standing")
    flags = (
        agent.enabled,
        agent.member,
        agent.admin_right,
        agent.external,
        agent.installation_lead,
        p.operator,
        p.reader,
        p.viewer,
        p.builder_reader,
    )
    if not all(isinstance(flag, bool) for flag in flags):
        raise ValueError("Incomplete agent standing")
    return agent


def plan_agent_compat(
    state: State, project: Project, *, revision: int | None, agent_id: str
) -> AgentCompatPlan:
    """Recompute only this agent's legacy source. A grant from another source is independent.

    Disabled accounts and archived projects keep the same mapping as an initial preview.
    Their standing checks remain separate from which rows support a role.
    """
    if state not in STATES or not project.project_id or project.proposal is not None:
        raise ValueError("Expected a stored project snapshot")
    if not isinstance(project.archived, bool):
        raise ValueError("Missing archive state")
    if state == "unseeded":
        if revision is not None or project.live_roles:
            raise ValueError("Unseeded project has stored access")
        return AgentCompatPlan(project.project_id, agent_id, None)
    if type(revision) is not int or revision < 1 or project.live_roles is None:
        raise ValueError("Missing project revision or live roles")

    agent = _agent(project, agent_id)
    kinds = caller_kinds(agent.principal, designated_lead=agent_id == project.lead_id)
    wanted = {grant.role for grant in mapped_grants(agent, kinds)}
    live: dict[str, RoleRow] = {}
    for row in project.live_roles:
        if type(row.from_rev) is not int or not 1 <= row.from_rev <= revision:
            raise ValueError("Invalid live role revision")
        if row.principal_id != agent_id or row.source != "legacy":
            continue
        if row.role not in _ORDINARY or row.role in live:
            raise ValueError("Invalid or duplicate legacy role")
        live[row.role] = row

    ending = tuple(live[role] for role in sorted(live.keys() - wanted))
    granting = tuple(
        RoleRow(agent_id, role, "legacy", revision + 1) for role in sorted(wanted - live.keys())
    )
    return AgentCompatPlan(project.project_id, agent_id, revision, ending, granting)
