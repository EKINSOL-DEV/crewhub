"""CL-847: the standard roles, in one file.

CL-845 decision 6: the standard roles go to every project at once. This file is where they are
written down, so the owner can read them, argue with them and change them in ONE place. They decide
only while the owner's switch is on (`domain/project_access.py`); a project may have changed what a
role contains (`domain/role_contents.py`).

A role is a set of catalogue actions (`permission_catalogue.py`). The presets follow CL-845 §3.2;
the exact sets are a proposal. A role never widens a credential: what a role gives is always cut to
the caller kind's ceiling in the catalogue, so a human-only action stays human-only whatever role an
agent holds, and a conditional right stays conditional. The report that compares these roles with
today's rights comes later (step 5, CL-850, on the central check; shown to the owner at step 8).

CL-853 S1: the presets are TODAY's sets with the deltas of the plan's §2.3, Planner is stored
flattened (Contributor's actions plus its own), and four roles are EXPLICIT-ONLY (Intake, Triager,
Sensitive reviewer, Lead triage): no mapping gives them, admins included. The owner's decision Q1
(A): every ordinary person keeps today's work, Contributor, Planner and Reviewer in every project,
Quick Ask with Contributor; people added later get the same.
"""

from __future__ import annotations

from dataclasses import dataclass

from crewhub_loops.auth.permission_catalogue import NO_ROLE_KINDS, ROLE_KINDS, action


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
    "plugin.hello.say_hello",  # Same holders as comment.create, subject to the person-only ceiling
    "comment.edit_own",
    "comment.delete",
    "card.answer",
    "project.reports",
    "project.reports_export",
    "project.reports_change",
    "project.report_comment_edit",
    "milestone.members",
    "ticket.quick_ask",  # CL-853 §2.3: from Triager, which becomes explicit-only
    "ticket.progress",  # CL-853 §2.3: an assignee agent's progress, from Lead agent
)
_PLANNER_OWN = (
    "ticket.move_plan",
    "ticket.reorder",
    "ticket.release_held",
    "milestone.admin",
)
# CL-853 §2.3: stored FLATTENED (01 §3.2: "Contributor access"); the inclusion is checked below
PLANNER = _role(
    "planner",
    "Contributor's work, and schedules, returns work to Backlog, reorders, organises milestones",
    *sorted(CONTRIBUTOR.actions),
    *_PLANNER_OWN,
)
REVIEWER = _role(
    "reviewer",
    "Closes, rejects, reopens and archives; marks ready to put live; prepares a release and asks"
    " the lead to publish it. A person who is no admin does not publish it, tag it or note it in"
    " the app, and only the owner deploys",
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
# -- the explicit-only roles (CL-853 §2.3): only an explicit grant gives them, never a mapping ----
INTAKE = _role(
    "intake",
    "A restricted requester: submits Intake requests and follows their own",
    "intake.submit",
    "intake.read_own",
    "intake.reply",
    "intake.answer",
)
TRIAGER = _role(
    "triager",
    "The Intake decisions: ask the requester, reclassify, admit, decline",
    "intake.ask",
    "intake.note",
    "intake.reclassify",
    "intake.admit",
    "intake.decline",
)
SENSITIVE_REVIEWER = _role(
    "sensitive_reviewer",
    "Reviews a needs_human class, or confirms removing a sensitive class",
    "intake.sensitive_review",
)
LEAD_TRIAGE = _role(
    "lead_triage",
    "The designated lead's triage: classify, ask, escalate, receive the request",
    "intake.classify",
    "intake.ask",
    "intake.escalate",
    "intake.lead_delivery",
)
LEAD_AGENT = _role(
    "lead_agent",
    "A designated lead agent: asks cards, proposes automations, keeps the lead-only actions",
    "card.ask",
    "card.withdraw",
    "automation.propose",
    "ticket.unarchive",
    "ticket.mark_ready",
    "project.links",
    "release.edit",
    "release.publish",
    "release.tag",
    "release.app_note",
    "ticket.reopen",  # ordinary Done, never a rejection: what a lead or an operator may do today
)
# Nobody loses anything when roles start to decide: a member agent and a router may do this today.
# A role of its own, so it can be narrowed later without touching the others.
KEPT_AGENT_WORK = _role(
    "kept_agent_work",
    "What a member agent or a router may do today next to Contributor, kept as it is. An agent "
    "publishes a release only when it is the lead that was asked for that release, and only while "
    "a person's request to publish it is open",
    "ticket.move_plan",
    "ticket.reorder",
    "ticket.reopen",
    "card.ask",
    "card.withdraw",
    "automation.propose",
    "release.edit",
    "release.publish",
)
PROJECT_ADMIN = _role(
    "project_admin",
    "Project configuration, repositories, labels, features, rules, automations, milestones, "
    "membership and lead, and erasing the text or a file of a request",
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
    "intake.requester_view",
    "intake.erase",
)

ORDINARY_ROLES: tuple[Role, ...] = (
    VIEWER,
    CONTRIBUTOR,
    PLANNER,
    REVIEWER,
    LEAD_AGENT,
    KEPT_AGENT_WORK,
    PROJECT_ADMIN,
)
EXPLICIT_ONLY_ROLES: tuple[Role, ...] = (INTAKE, TRIAGER, SENSITIVE_REVIEWER, LEAD_TRIAGE)
ROLES: tuple[Role, ...] = ORDINARY_ROLES + EXPLICIT_ONLY_ROLES
# The actions only an explicit-only role holds: every kind, a human admin included, needs a role
# for them (`permission_check.decide_by_roles`).
EXPLICIT_ONLY_ACTIONS: frozenset[str] = frozenset().union(*(r.actions for r in EXPLICIT_ONLY_ROLES))


def preset_problems() -> list[str]:
    """What breaks the presets' own rules: Planner must include Contributor, no ordinary role may
    hold an explicit-only action, Viewer writes nothing. Empty when they hold."""
    problems = [
        f"planner lacks contributor's {a}" for a in sorted(CONTRIBUTOR.actions - PLANNER.actions)
    ]
    problems += [
        f"{r.id} holds the explicit-only {a}"
        for r in ORDINARY_ROLES
        for a in sorted(r.actions & EXPLICIT_ONLY_ACTIONS)
    ]
    if VIEWER.actions:
        problems.append("viewer holds a write action")
    # A role that is only given on purpose must never pass for an ordinary one. That no role is in
    # neither group is held by a test (`test_permission_roles_s1.py`).
    ordinary, explicit = ({r.id for r in group} for group in (ORDINARY_ROLES, EXPLICIT_ONLY_ROLES))
    problems += [f"{name} is in both groups" for name in sorted(ordinary & explicit)]
    return problems


# The standard mapping per ROLE kind (CL-853 §2.3, the owner's Q1: A): `member` a person, the
# agents by their standing. `intake_person` gets no role by mapping: Intake is given explicitly,
# per project (CL-853 S3, S5). A no-role kind (`NO_ROLE_KINDS`, the human admin among them) holds
# no project role: it keeps its ceiling, and needs an explicit grant only for the explicit-only
# actions.
_MAPPED: dict[str, tuple[Role, ...]] = {
    "member": (CONTRIBUTOR, PLANNER, REVIEWER),
    "designated_lead": (CONTRIBUTOR, PLANNER, LEAD_AGENT),
    "operator": (CONTRIBUTOR, PLANNER, LEAD_AGENT),
    "router": (CONTRIBUTOR, KEPT_AGENT_WORK),
    "agent": (CONTRIBUTOR, KEPT_AGENT_WORK),  # a member agent; a non-member agent gets Viewer
    "intake_person": (),
}
if (_problems := preset_problems()) or set(_MAPPED) != ROLE_KINDS:
    raise RuntimeError(
        "the standard roles do not fit their rules: "
        f"mapped kinds {sorted(set(_MAPPED) ^ ROLE_KINDS)}, presets {_problems}"
    )


def roles_for(kind: str, *, member: bool, admin_right: bool = False) -> tuple[Role, ...]:
    """The proposed mapping from today's standing to the standard roles in ONE project.

    A person gets Contributor, Planner and Reviewer (the owner's Q1: A). A designated lead agent or
    an operator agent gets Contributor, Planner and the lead role. A member agent gets Contributor
    and the work it keeps; an agent that is not a member and not the lead gets Viewer. A router (a
    delivery agent, its own class) gets what a member agent gets in every project, because delivery
    must not depend on a membership. An
    agent that holds a project_admin right for the project also gets Project admin: the right is
    kept. A no-role kind (a human admin, the keys and the services) and an `intake_person` get
    nothing by mapping; an explicit-only role is never mapped."""
    if kind in NO_ROLE_KINDS or kind not in _MAPPED:
        return ()
    base = _MAPPED[kind]
    if kind == "agent" and not member:
        base = (VIEWER,)
    agent = kind in ("designated_lead", "operator", "router", "agent")
    return base + (PROJECT_ADMIN,) if admin_right and agent else base


def as_json() -> dict[str, object]:
    return {
        "proposed": False,
        "note": "The standard roles. They refuse nothing while the project roles are off or on "
        "Log. While the project roles are on, they decide who may write. A project can have "
        "changed what a role contains there: this list does not show that.",
        "roles": [{"id": r.id, "summary": r.summary, "actions": sorted(r.actions)} for r in ROLES],
        "explicitOnly": [r.id for r in EXPLICIT_ONLY_ROLES],
        "mapping": {
            "human admin": "keeps the ceiling (installation authority); an explicit-only role "
            "only by an explicit grant",
            "person (member)": [r.id for r in roles_for("member", member=True)],
            "designated lead agent or operator agent": [
                r.id for r in roles_for("designated_lead", member=True)
            ],
            "router": [r.id for r in roles_for("router", member=False)],
            "agent (member of the project)": [r.id for r in roles_for("agent", member=True)],
            "agent (not a member)": [r.id for r in roles_for("agent", member=False)],
            "holder of a project_admin right": "adds project_admin to the agent's roles there",
            "builder, reader, viewer, admin-scope key, service credentials": "keep their ceiling",
            "Intake requester (restricted person)": "the Intake role only, by an explicit grant",
        },
    }
