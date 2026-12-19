"""CL-847: the PROPOSED standard roles, in one file.

CL-845 decision 6: the standard roles go to every project at once. This file is where they are
written down, so the owner can read them, argue with them and change them in ONE place before any
switch. EVERYTHING HERE IS PROPOSED: the report and the docs say so. Nothing enforces a role.

A role is a set of catalogue actions (`permission_catalogue.py`). The presets follow CL-845 §3.2;
the exact sets are a proposal. A role never widens a credential: what a role gives is always cut to
the caller kind's ceiling in the catalogue, so a human-only action stays human-only whatever role an
agent holds, and a conditional right stays conditional. The report that compares these roles with
today's rights comes later (step 5, CL-850, on the central check; shown to the owner at step 8).
"""

from __future__ import annotations

from dataclasses import dataclass

from crewhub_loops.auth.permission_catalogue import action


@dataclass(frozen=True)
class Role:
    id: str
    summary: str
    actions: frozenset[str]


def _role(id: str, summary: str, *action_ids: str) -> Role:
    for a in action_ids:
        action(a)  # an unknown action is a KeyError at import
    return Role(id, summary, frozenset(action_ids))


VIEWER = _role("viewer", "Reads ordinary project tickets; writes nothing")
CONTRIBUTOR = _role(
    "contributor",
    "Creates Backlog work, edits permitted fields, comments, works through In Progress and Review",
    "ticket.create",
    "ticket.create_override_rules",
    "ticket.subtask",
    "ticket.move_work",
    "ticket.edit_text",
    "ticket.set_fields",
    "ticket.assign",
    "ticket.set_wait",
    "ticket.withdraw_wait",
    "ticket.park",
    "ticket.unpark",
    "ticket.link",
    "ticket.milestone",
    "ticket.checklist",
    "attachment.delete",
    "comment.create",
    "comment.edit_own",
    "comment.delete",
    "card.answer",
    "project.reports",
    "project.reports_export",
    "project.reports_change",
    "project.report_comment_edit",
    "milestone.members",
)
PLANNER = _role(
    "planner",
    "Schedules, returns work to Backlog, reorders, organises milestones",
    "ticket.move_plan",
    "ticket.reorder",
    "ticket.release_held",
    "milestone.admin",
)
REVIEWER = _role(
    "reviewer",
    "Closes, rejects, reopens and archives; marks Ready for Deploy; drafts and publishes releases",
    "ticket.close",
    "ticket.reject",
    "ticket.reopen",
    "ticket.archive",
    "ticket.unarchive",
    "ticket.mark_ready",
    "ticket.create_done",
    "milestone.delete",
    "milestone.handoff",
    "release.draft",
    "release.delete",
    "release.edit",
    "release.publish",
    "release.tag",
    "release.app_note",
    "deploy.manage",
)
TRIAGER = _role(
    "triager",
    "Quick Ask and the planned Intake decisions (ask, correct, admit, decline)",
    "ticket.quick_ask",
    "intake.ask",
    "intake.correct",
    "intake.admit",
    "intake.decline",
    "intake.submit",
)
LEAD_AGENT = _role(
    "lead_agent",
    "A designated lead agent: asks cards, proposes automations, keeps the lead-only actions",
    "card.ask",
    "card.withdraw",
    "ticket.progress",
    "automation.propose",
    "ticket.unarchive",
    "ticket.mark_ready",
    "project.links",
    "release.edit",
    "release.publish",
    "release.tag",
    "release.app_note",
    "intake.classify",
    "intake.escalate",
    "intake.ask",
)
PROJECT_ADMIN = _role(
    "project_admin",
    "Project configuration, repositories, labels, features, rules, automations, milestones, "
    "membership and lead",
    "project.configure",
    "project.admin_fields",
    "project.repos",
    "project.repo_admin",
    "project.image",
    "milestone.admin",
    "project.lead",
    "project.members_add",
    "project.members_remove",
    "project.labels",
    "project.features",
    "project.feature_switch",
    "project.rules",
    "project.automations",
    "project.reports_bulk",
    "ticket.override_rules",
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


def roles_for(kind: str, *, member: bool, admin_right: bool = False) -> tuple[Role, ...]:
    """The proposed mapping from today's standing to the standard roles in ONE project.

    A human admin gets every role. A person who is a member gets everything today's rules give a
    person except the project administration. A designated lead agent or an operator agent gets
    Contributor, Planner and the lead role. A member agent gets Contributor. A router (a delivery
    agent, its own class) gets Contributor in every project, because delivery must not depend on a
    membership. An agent that is not a member and not the lead gets Viewer. An agent that holds a
    project_admin right for the project also gets Project admin: the right is kept."""
    if kind == "admin":
        return ROLES
    if kind == "member":
        return (CONTRIBUTOR, PLANNER, REVIEWER, TRIAGER)
    if kind in ("designated_lead", "operator"):
        base: tuple[Role, ...] = (CONTRIBUTOR, PLANNER, LEAD_AGENT)
    elif kind == "router":
        base = (CONTRIBUTOR,)
    elif kind == "agent":
        base = (CONTRIBUTOR,) if member else (VIEWER,)
    else:
        return ()
    return base + (PROJECT_ADMIN,) if admin_right else base


def as_json() -> dict[str, object]:
    return {
        "proposed": True,
        "note": "Proposed roles. Nothing enforces them; change them in auth/permission_roles.py.",
        "roles": [{"id": r.id, "summary": r.summary, "actions": sorted(r.actions)} for r in ROLES],
        "mapping": {
            "human admin": [r.id for r in roles_for("admin", member=True)],
            "person (member)": [r.id for r in roles_for("member", member=True)],
            "designated lead agent or operator agent": [
                r.id for r in roles_for("designated_lead", member=True)
            ],
            "router": [r.id for r in roles_for("router", member=False)],
            "agent (member of the project)": [r.id for r in roles_for("agent", member=True)],
            "agent (not a member)": [r.id for r in roles_for("agent", member=False)],
            "holder of a project_admin right": "adds project_admin to the agent's roles there",
            "builder, reader, viewer, admin-scope key, service credentials": "keep their ceiling",
        },
    }
