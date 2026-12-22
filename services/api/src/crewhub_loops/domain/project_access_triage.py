"""Plan the automatic Lead triage grant from one project's post-change facts.

No installation switch, feature flag or role is written. The caller supplies Intake's
effective state including dependencies, never an inference from a saved switch alone.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from crewhub_loops.auth.permission_check import caller_kinds
from crewhub_loops.auth.permission_roles import LEAD_TRIAGE
from crewhub_loops.domain.project_access import STATES, RoleRow, State

if TYPE_CHECKING:
    from crewhub_loops.domain.project_access_preview import Project, Standing


@dataclass(frozen=True)
class LeadTriagePlan:
    """Only automatic changes. An ending identifies the original row by its birth revision."""

    project_id: str
    base_revision: int | None
    ending: tuple[RoleRow, ...] = ()
    granting: tuple[RoleRow, ...] = ()

    @property
    def next_revision(self) -> int | None:
        if self.base_revision is None or not (self.ending or self.granting):
            return None
        return self.base_revision + 1


def is_triage_lead(actor: Standing, kinds: tuple[str, ...]) -> bool:
    """Check the holder independently of the source. Being an operator is not designation."""
    p = actor.principal
    return (
        "designated_lead" in kinds
        and p.kind == "agent"
        and p.via == "key"
        and p.agent_role == "lead"
        and not p.restricted
        and not actor.external
    )


def _target(project: Project, intake_effective: bool) -> str | None:
    if project.lead_id is None:
        if not project.archived:
            raise ValueError("Missing project lead")
        return None  # an archived project's former lead can be gone
    actors = [a for a in project.standings if a.principal.id == project.lead_id]
    if len(actors) != 1 or not project.lead_id:
        raise ValueError("Missing or duplicate project lead standing")
    actor = actors[0]
    if not isinstance(actor.enabled, bool) or not isinstance(actor.external, bool):
        raise ValueError("Incomplete project lead standing")
    if project.archived or not intake_effective or not actor.enabled:
        return None
    kinds = caller_kinds(actor.principal, designated_lead=True)
    return project.lead_id if is_triage_lead(actor, kinds) else None


def plan_lead_triage(
    state: State, project: Project, *, revision: int | None, intake_effective: bool
) -> LeadTriagePlan:
    """Reconcile just the automatic source. A swap ends and adds in the same next revision.

    A former lead may no longer be present, so compare live rows directly before checking
    the resulting holders in a preview. An explicit grant never substitutes for this source.
    """
    if state not in STATES or not project.project_id or project.proposal is not None:
        raise ValueError("Expected a stored project snapshot")
    if not isinstance(project.archived, bool) or not isinstance(intake_effective, bool):
        raise ValueError("Missing archive or effective Intake state")
    if state == "unseeded":
        if revision is not None or project.live_roles:
            raise ValueError("Unseeded project has stored access")
        return LeadTriagePlan(project.project_id, None)
    if type(revision) is not int or revision < 1 or project.live_roles is None:
        raise ValueError("Missing project revision or live roles")

    target = _target(project, intake_effective)
    current: dict[str, RoleRow] = {}
    for row in project.live_roles:
        if type(row.from_rev) is not int or not 1 <= row.from_rev <= revision:
            raise ValueError("Invalid live role revision")
        if row.source != "auto" or row.role != LEAD_TRIAGE.id:
            continue
        if not row.principal_id or row.principal_id in current:
            raise ValueError("Missing or duplicate automatic triage holder")
        current[row.principal_id] = row
    ending = tuple(current[name] for name in sorted(current) if name != target)
    granting: tuple[RoleRow, ...] = ()
    if target is not None and target not in current:
        granting = (RoleRow(target, LEAD_TRIAGE.id, "auto", revision + 1),)
    return LeadTriagePlan(project.project_id, revision, ending, granting)
