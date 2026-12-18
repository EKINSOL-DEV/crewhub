"""CL-847: the PROPOSED standard roles, in one file.

CL-845 decision 6: the standard roles go to every project at once. This file is where they are
written down, so the owner can read them, argue with them and change them in ONE place before any
switch. EVERYTHING HERE IS PROPOSED: the report and the docs say so. Nothing enforces a role.

A role is a set of catalogue actions (`permission_catalogue.py`, project-scoped ones only: an
installation-level action stays with the owner, an admin or a delegation, whatever role anyone
holds in a project). The presets follow CL-845 §3.2; the exact sets are a proposal. A role never
widens a credential: what a role gives is cut to the caller kind's ceiling (`within_ceiling`), so a
human-only action stays human-only whatever role an agent holds.
"""

from __future__ import annotations

from dataclasses import dataclass

from crewhub_loops.auth.permission_catalogue import (
    ACTION_BY_ID,
    ACTIONS,
    INSTALLATION,
    PROJECT,
)


@dataclass(frozen=True)
class Role:
    id: str
    summary: str
    actions: frozenset[str]


def _role(id: str, summary: str, *actions: str) -> Role:
    unknown = [a for a in actions if a not in ACTION_BY_ID]
    if unknown:
        raise ValueError(f"role {id}: unknown actions {unknown}")
    return Role(id, summary, frozenset(actions))


VIEWER = _role("viewer", "Reads ordinary project tickets; writes nothing")
CONTRIBUTOR = _role(
    "contributor",
    "Creates Backlog work, edits permitted fields, comments, works through In Progress and Review",
    "ticket.create",
    "ticket.subtask",
    "ticket.move_work",
    "ticket.edit_text",
    "ticket.set_fields",
    "ticket.assign",
    "ticket.set_wait",
    "ticket.withdraw_wait",
    "ticket.park",
    "ticket.link",
    "ticket.milestone",
    "ticket.checklist",
    "comment.create",
    "comment.edit_own",
    "comment.delete",
    "card.answer",
    "project.reports",
)
PLANNER = _role(
    "planner",
    "Schedules, returns work to Backlog, reorders, organises milestones",
    "ticket.move_plan",
    "ticket.reorder",
    "milestone.manage",
)
REVIEWER = _role(
    "reviewer",
    "Closes, rejects, reopens and archives; marks Ready for Deploy",
    "ticket.close",
    "ticket.reject",
    "ticket.reopen",
    "ticket.archive",
    "ticket.unarchive",
    "ticket.mark_ready",
    "ticket.create_done",
    "release.manage",
    "deploy.manage",
)
TRIAGER = _role(
    "triager",
    "Quick Ask and the planned Intake decisions (ask, correct, admit, decline)",
    "ticket.quick_ask",
    "ticket.override_rules",
    "intake.ask",
    "intake.correct",
    "intake.admit",
    "intake.decline",
    "intake.submit",
)
LEAD_AGENT = _role(
    "lead_agent",
    "A designated lead agent: asks cards, unarchives, takes the lead-only actions",
    "card.ask",
    "ticket.unarchive",
    "ticket.mark_ready",
    "project.links",
    "intake.classify",
    "intake.escalate",
    "intake.ask",
)
PROJECT_ADMIN = _role(
    "project_admin",
    "Project configuration, labels, features, rules and automations",
    "project.configure",
    "project.labels",
    "project.features",
    "project.rules",
    "project.automations",
)

ROLES: tuple[Role, ...] = (
    VIEWER,
    CONTRIBUTOR,
    PLANNER,
    REVIEWER,
    TRIAGER,
    LEAD_AGENT,
    PROJECT_ADMIN,
)

# Caller kinds a project role does not change: their route ceilings stay (builder, reader and
# viewer keys, the admin-scope key, the service credentials).
CEILING_KINDS = frozenset({"builder", "reader", "admin_key", "service"})


def roles_for(kind: str, *, member: bool) -> tuple[Role, ...]:
    """The proposed mapping from today's standing to the standard roles in ONE project.

    A human admin gets every role. A member gets everything today's rules give a person except the
    project administration. A designated lead agent or an operator agent gets Contributor, Planner
    and the lead role everywhere it is the lead (an operator: everywhere). A member agent gets
    Contributor. An agent that is not a member of the project, and not its lead, gets Viewer."""
    if kind == "admin":
        return ROLES
    if kind == "member":
        return (CONTRIBUTOR, PLANNER, REVIEWER, TRIAGER)
    if kind == "lead":
        return (CONTRIBUTOR, PLANNER, LEAD_AGENT)
    if kind == "agent":
        return (CONTRIBUTOR,) if member else (VIEWER,)
    return ()


def held(roles: tuple[Role, ...]) -> frozenset[str]:
    return frozenset().union(*(r.actions for r in roles)) if roles else frozenset()


def within_ceiling(kind: str, roles: tuple[Role, ...]) -> frozenset[str]:
    """What the roles give a caller kind AFTER the credential ceiling: a role never widens what the
    kind's credential could do (CL-845 §3.5: keys restrict further, human-only stays human-only)."""
    column = _index(kind)
    return frozenset(a for a in held(roles) if ACTION_BY_ID[a].ceilings[column] != "-")


def propose(kind: str, actions: tuple[str, ...], roles: tuple[Role, ...]) -> str:
    """The proposed decision for a road: `allow` (every project action of the road is held),
    `deny` (none is), `partial` (the body decides: some are, some are not), `ceiling` (the road's
    actions are installation-level or the caller's kind keeps its route ceiling), `unknown`."""
    if not actions:
        return "unknown"
    if kind in CEILING_KINDS:
        return "ceiling"
    judged = [a for a in actions if ACTION_BY_ID[a].scope == PROJECT]
    if not judged:
        return "ceiling"
    have = within_ceiling(kind, roles)
    inside = sum(1 for a in judged if a in have)
    if inside == len(judged):
        return "allow"
    return "deny" if inside == 0 else "partial"


def today_allows(action_id: str, kind: str) -> str:
    """What today's ceiling says for a caller kind: Y, C, O or -."""
    return ACTION_BY_ID[action_id].ceilings[_index(kind)]


def _index(kind: str) -> int:
    from crewhub_loops.auth.permission_catalogue import CALLERS

    return CALLERS.index(kind)


def project_actions() -> tuple[str, ...]:
    return tuple(a.id for a in ACTIONS if a.scope == PROJECT and a.status == "existing")


def as_json() -> dict[str, object]:
    return {
        "proposed": True,
        "note": "Proposed roles. Nothing enforces them; change them in auth/permission_roles.py.",
        "installationScope": [a.id for a in ACTIONS if a.scope == INSTALLATION],
        "roles": [{"id": r.id, "summary": r.summary, "actions": sorted(r.actions)} for r in ROLES],
        "mapping": {
            "admin": [r.id for r in roles_for("admin", member=True)],
            "member": [r.id for r in roles_for("member", member=True)],
            "lead": [r.id for r in roles_for("lead", member=True)],
            "agent (member of the project)": [r.id for r in roles_for("agent", member=True)],
            "agent (not a member)": [r.id for r in roles_for("agent", member=False)],
        },
    }
