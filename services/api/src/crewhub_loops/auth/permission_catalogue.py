"""CL-847: the catalogue of every write action on tickets, comments, projects and settings.

Step 2 of the permissions work (CL-845 §3.6 step 1 and round 2 §6.2). Two things live here,
both plain data that nothing in a request reads:

* `ACTIONS`: each write action once, named in the vocabulary of CL-845 §3.3, with the CEILING of
  each caller kind (what today's checks let that kind do, from the analysis §1.3, §1.4 and §1.6).
  The actions the owner added in round 2 (classification, lead delivery, policy publication,
  correction and the decisions) are listed too, as `planned`: no route performs them yet.
* `ROUTE_RULES` and `OUT_OF_SCOPE`: which write route performs which action. A write route that
  matches neither is a start failure (`assert_permission_catalogue`), the same default-deny shape
  as the write boundary (`write_boundary.py`): whoever adds a write road says which action it is.

Nothing here decides anything. Today's checks alone decide (the route dependencies, the domain
functions, the agent write boundary). `permission_shadow.py` compares the proposed standard roles
(`permission_roles.py`) with what those checks did, in logging mode only.

A ceiling is one letter per caller kind, in `CALLERS` order:
  Y allowed   C conditional (a state, a standing or a flag decides)   O the author only   - refused
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI

# The caller kinds. `lead` is a designated project lead agent or an operator agent; `agent` any
# other
# ordinary writing agent; `admin_key` the admin-scope agent key; `service` host, probe, router and
# the
# other system credentials.
CALLERS: tuple[str, ...] = (
    "member",
    "admin",
    "agent",
    "lead",
    "builder",
    "reader",
    "admin_key",
    "service",
)

# `project`: a project role decides it (and the preview compares it). `installation`: the owner, an
# admin or a delegation holds it, whatever role anyone has in a project.
PROJECT = "project"
INSTALLATION = "installation"


@dataclass(frozen=True)
class Action:
    id: str
    area: str  # ticket | comment | project | settings | intake
    summary: str
    ceilings: str  # one letter per caller kind (see the module docstring)
    scope: str = PROJECT
    status: str = "existing"  # existing | planned
    note: str = ""


def _a(
    id: str,
    area: str,
    summary: str,
    ceilings: str,
    *,
    scope: str = PROJECT,
    status: str = "existing",
    note: str = "",
) -> Action:
    if len(ceilings) != len(CALLERS) or set(ceilings) - set("YCO-"):
        raise ValueError(f"the ceilings of {id} are not one letter per caller kind")
    return Action(id, area, summary, ceilings, scope, status, note)


#          member admin agent lead builder reader admin_key service
ACTIONS: tuple[Action, ...] = (
    # -- tickets (analysis §1.3) ------------------------------------------------------------------
    _a("ticket.create", "ticket", "Create a ticket (any status but Done)", "YYYY----"),
    _a(
        "ticket.create_done",
        "ticket",
        "Create a ticket already in Done",
        "YY------",
        note="people only",
    ),
    _a(
        "ticket.quick_ask",
        "ticket",
        "Quick Ask: a Backlog question for the project lead",
        "YY------",
        note="human-only route",
    ),
    _a(
        "ticket.subtask",
        "ticket",
        "Create or reassign a subtask",
        "YYCY----",
        note=(
            "rides POST /api/tickets (parent) and PATCH; an agent: the parent's assignee, "
            "the lead or an operator"
        ),
    ),
    _a(
        "ticket.move_plan",
        "ticket",
        "Move between Backlog and Planned, and back",
        "YYYY----",
    ),
    _a(
        "ticket.move_work",
        "ticket",
        "Move into and out of In Progress and Review",
        "YYYY----",
    ),
    _a(
        "ticket.reorder",
        "ticket",
        "Reorder inside a column",
        "YYYY----",
        note="a Done reorder needs a person",
    ),
    _a("ticket.close", "ticket", "Move to Done", "YY------", note="people only"),
    _a("ticket.reject", "ticket", "Reject (Done, resolution rejected, with a reason)", "YY------"),
    _a(
        "ticket.reopen",
        "ticket",
        "Reopen Done work",
        "YYCC----",
        note="an agent reopens ordinary Done, never a rejection",
    ),
    _a(
        "ticket.mark_ready",
        "ticket",
        "Mark Ready for Deploy",
        "YY-C----",
        note=(
            "the designated lead; the operator flag alone is not enough. Generic PATCH can "
            "also set the Ready label"
        ),
    ),
    _a(
        "ticket.edit_text",
        "ticket",
        "Edit title and description",
        "YYCY----",
        note="an agent: creator, assignee, designated lead or operator",
    ),
    _a("ticket.set_fields", "ticket", "Change kind, priority and labels", "YYYY----"),
    _a("ticket.assign", "ticket", "Assign, reassign or clear the assignee", "YYYY----"),
    _a(
        "ticket.set_wait",
        "ticket",
        "Set or change waiting-on",
        "YYCY----",
        note="an agent asking a person: assignee, lead or operator",
    ),
    _a(
        "ticket.withdraw_wait",
        "ticket",
        "Withdraw a wait",
        "YYCY----",
        note=(
            "the person asked, an admin, the assignee, the lead, an operator or the original asker"
        ),
    ),
    _a(
        "ticket.park",
        "ticket",
        "Park and unpark Planned or In Progress work",
        "YYCY----",
        note="a person or a lead-role agent that is not the assignee",
    ),
    _a("ticket.archive", "ticket", "Archive Done tickets", "YY------"),
    _a(
        "ticket.unarchive",
        "ticket",
        "Unarchive",
        "YY-C----",
        note="the project's lead, subject to release locks",
    ),
    _a(
        "ticket.link",
        "ticket",
        "Add or remove links, attachments and blockers",
        "YYCY----",
        note="a blocker write checks agent standing on both tickets",
    ),
    _a(
        "ticket.milestone",
        "ticket",
        "Attach to or detach from a milestone",
        "YYCY----",
    ),
    _a(
        "ticket.checklist",
        "ticket",
        "Tick a checklist item",
        "YY------",
        note="a person, on an unarchived ticket",
    ),
    _a(
        "ticket.override_rules",
        "ticket",
        "Override the project rules on one ticket",
        "CY------",
        note="any person at creation, an admin afterwards",
    ),
    # -- comments and cards -----------------------------------------------------------------------
    _a("comment.create", "comment", "Comment or reply", "YYYY----"),
    _a(
        "comment.edit_own",
        "comment",
        "Edit a live normal comment",
        "OOOO----",
        note="the author only",
    ),
    _a(
        "comment.delete",
        "comment",
        "Soft-delete a comment",
        "OYOO----",
        note="the author, or a human admin",
    ),
    _a(
        "card.ask",
        "comment",
        "Ask a Grill round or a progress question",
        "--CY----",
        note="a lead-role agent; asking a person adds the ask checks",
    ),
    _a(
        "card.answer",
        "comment",
        "Answer or send a Grill card",
        "YY------",
        note="any enabled person, whoever the question addressed",
    ),
    # -- projects (analysis §1.4) -----------------------------------------------------------------
    _a(
        "project.configure",
        "project",
        "Edit name, description, colour, icon, repositories and release target",
        "-YCC--C-",
        note="a project-scoped project_admin right for an agent; delegation for the admin key",
    ),
    _a(
        "project.labels",
        "project",
        "Define and delete labels (project or global)",
        "-YCC--C-",
        note="a matching agent administration right or a verified delegation",
    ),
    _a(
        "project.features",
        "project",
        "Switch project features",
        "-Y----C-",
        note=(
            "the admin key needs an owner-confirmed, single-use delegation; releases and "
            "watchdog nudges stay human-only"
        ),
    ),
    _a("project.rules", "project", "Change the project rules", "-Y------", note="a human admin"),
    _a(
        "project.automations",
        "project",
        "Administer automations and scheduled tasks",
        "-Y------",
        note="a human admin; a lead may only propose",
    ),
    _a(
        "project.links",
        "project",
        "Add, edit and remove project overview links",
        "-YCC----",
        note="the owner or the project's own lead key",
    ),
    _a("project.reports", "project", "Write, archive and comment on reports", "YYYY----"),
    _a(
        "milestone.manage",
        "project",
        "Create, move, archive and hand off milestones",
        "YYCC----",
        note="people, project leads and milestone-owner leads",
    ),
    _a(
        "release.manage",
        "project",
        "Create, publish and tag a release",
        "YYCC----",
        note="a person drafts; the requested lead or a forcing admin publishes",
    ),
    _a(
        "deploy.manage",
        "project",
        "Start, cancel and force-release a deploy",
        "YY------",
        note="human-only routes",
    ),
    _a(
        "plugin.switch",
        "project",
        "Switch a plugin on or off for a project",
        "-Y------",
        scope=INSTALLATION,
        note="a human admin, with a revision check and an audit row",
    ),
    _a(
        "project.create_archive",
        "project",
        "Create, archive and restore a project",
        "-Y----C-",
        scope=INSTALLATION,
        note="a human admin or a verified delegation",
    ),
    # -- settings ---------------------------------------------------------------------------------
    _a(
        "settings.global_feature",
        "settings",
        "Switch a global feature",
        "-C------",
        scope=INSTALLATION,
        note="the owner only",
    ),
    _a(
        "settings.templates",
        "settings",
        "Ticket templates and project types",
        "YY------",
        scope=INSTALLATION,
        note="person-only routes; see docs/route-access.txt for the narrower ones",
    ),
    _a(
        "settings.users",
        "settings",
        "Create and change people",
        "CY------",
        scope=INSTALLATION,
        note="person-only routes",
    ),
    # -- round 2 (CL-845 §6.2, step 1): classification, lead delivery, policy, correction,
    #    decisions.
    #    PLANNED: no route performs them yet; the ceilings are what the analysis proposes.
    _a(
        "intake.submit",
        "intake",
        "Submit an Intake request",
        "YY------",
        status="planned",
        note="decision 5: agents cannot submit at first",
    ),
    _a(
        "intake.classify",
        "intake",
        "Record or change a request's classification",
        "-YCC----",
        status="planned",
        note="the designated lead agent assesses; a human reviewer corrects",
    ),
    _a(
        "intake.lead_delivery",
        "intake",
        "Deliver a request to the designated lead for triage",
        "-------Y",
        status="planned",
        note="a dedicated private triage delivery by a system job",
    ),
    _a(
        "intake.ask",
        "intake",
        "Ask the requester a bounded clarification question",
        "YYCC----",
        status="planned",
        note="decision 2: the lead may ask on its own",
    ),
    _a(
        "intake.escalate",
        "intake",
        "Escalate a request to a human",
        "--CC----",
        status="planned",
        note="decision 2: the lead escalates on its own",
    ),
    _a(
        "intake.correct",
        "intake",
        "Correct an assessment or a classification",
        "YY------",
        status="planned",
        note="a human with the sensitive-review grant where the class needs it",
    ),
    _a(
        "intake.admit",
        "intake",
        "Admit a request to Backlog or Planned",
        "YY------",
        status="planned",
        note="decisions 2 and 3: humans confirm acceptance",
    ),
    _a(
        "intake.decline",
        "intake",
        "Decline a request with a requester-safe reason",
        "YY------",
        status="planned",
        note="decision 2: humans confirm decline",
    ),
    _a(
        "intake.policy_publish",
        "intake",
        "Publish guardrails and triage prompts",
        "-Y------",
        scope=INSTALLATION,
        status="planned",
        note="decision 8: human admins, with version history and owner notifications",
    ),
)

ACTION_BY_ID: dict[str, Action] = {a.id: a for a in ACTIONS}

# -- which write route performs which action ------------------------------------------------------
# (method, route template as FastAPI gives it, the actions the road can perform). A road that can do
# more than one lists them all: the body decides which one, and the shadow cannot read the body.
_R = re.compile
ROUTE_RULES: tuple[tuple[str, re.Pattern[str], tuple[str, ...]], ...] = (
    ("POST", _R(r"^/api/tickets$"), ("ticket.create", "ticket.create_done", "ticket.subtask")),
    ("POST", _R(r"^/api/quick-ask$"), ("ticket.quick_ask",)),
    (
        "PATCH",
        _R(r"^/api/tickets/\{ref\}$"),
        (
            "ticket.edit_text",
            "ticket.set_fields",
            "ticket.assign",
            "ticket.set_wait",
            "ticket.milestone",
            "ticket.subtask",
        ),
    ),
    (
        "POST",
        _R(r"^/api/tickets/\{ref\}/move$"),
        (
            "ticket.move_plan",
            "ticket.move_work",
            "ticket.reorder",
            "ticket.close",
            "ticket.reject",
            "ticket.reopen",
        ),
    ),
    ("POST", _R(r"^/api/tickets/\{ref\}/archive$"), ("ticket.archive",)),
    ("POST", _R(r"^/api/tickets/\{ref\}/unarchive$"), ("ticket.unarchive",)),
    ("POST", _R(r"^/api/tickets/\{ref\}/ready-for-deploy$"), ("ticket.mark_ready",)),
    ("*", _R(r"^/api/tickets/\{ref\}/park$"), ("ticket.park",)),
    ("POST", _R(r"^/api/tickets/\{ref\}/withdraw$"), ("ticket.withdraw_wait",)),
    ("*", _R(r"^/api/tickets/\{ref\}/(links|blockers)(/.*)?$"), ("ticket.link",)),
    ("PUT", _R(r"^/api/tickets/\{ref\}/checklists/.*$"), ("ticket.checklist",)),
    ("PUT", _R(r"^/api/tickets/\{ref\}/rules$"), ("ticket.override_rules",)),
    ("POST", _R(r"^/api/tickets/\{ref\}/comments$"), ("comment.create",)),
    ("PATCH", _R(r"^/api/comments/\{comment_id\}$"), ("comment.edit_own",)),
    ("DELETE", _R(r"^/api/comments/\{comment_id\}$"), ("comment.delete",)),
    ("POST", _R(r"^/api/tickets/\{ref\}/(grill|progress)$"), ("card.ask",)),
    ("POST", _R(r"^/api/tickets/\{ref\}/grill/.+$"), ("card.answer",)),
    ("POST", _R(r"^/api/milestones/\{ref\}/(attach|detach|tickets/new)$"), ("ticket.milestone",)),
    ("*", _R(r"^/api/milestones(/.*)?$"), ("milestone.manage",)),
    ("POST", _R(r"^/api/projects/\{slug\}/milestones$"), ("milestone.manage",)),
    ("*", _R(r"^/api/releases/\{release_id\}(/.*)?$"), ("release.manage",)),
    ("POST", _R(r"^/api/projects/\{slug\}/releases$"), ("release.manage",)),
    ("POST", _R(r"^/api/projects/\{slug\}/deploys$"), ("deploy.manage",)),
    ("POST", _R(r"^/api/deploys/\{ident\}/(cancel|force-release)$"), ("deploy.manage",)),
    ("*", _R(r"^/api/projects/\{slug\}/reports(/.*)?$"), ("project.reports",)),
    ("*", _R(r"^/api/projects/\{slug\}/links(/.*)?$"), ("project.links",)),
    ("*", _R(r"^/api/(projects/\{slug\}/)?labels(/.*)?$"), ("project.labels",)),
    ("PUT", _R(r"^/api/projects/\{slug\}/features$"), ("project.features",)),
    ("PUT", _R(r"^/api/projects/\{slug\}/rules$"), ("project.rules",)),
    (
        "*",
        _R(r"^/api/projects/\{slug\}/(automations|scheduled-tasks)(-settings)?(/.*)?$"),
        ("project.automations",),
    ),
    ("PUT", _R(r"^/api/projects/\{slug\}/plugins/\{plugin_id\}$"), ("plugin.switch",)),
    ("POST", _R(r"^/api/projects/\{slug\}/(archive|restore)$"), ("project.create_archive",)),
    ("POST", _R(r"^/api/projects$"), ("project.create_archive",)),
    ("POST", _R(r"^/api/projects/\{slug\}/archive-done$"), ("ticket.archive",)),
    (
        "*",
        _R(r"^/api/projects/\{slug\}/(image|repos|release-target)(/.*)?$"),
        ("project.configure",),
    ),
    ("PATCH", _R(r"^/api/projects/\{slug\}$"), ("project.configure",)),
    ("PUT", _R(r"^/api/features/global/\{key\}$"), ("settings.global_feature",)),
    ("*", _R(r"^/api/(ticket-templates|project-types)(/.*)?$"), ("settings.templates",)),
    ("*", _R(r"^/api/users(/.*)?$"), ("settings.users",)),
)

# Write routes that are not ticket, comment, project or settings actions, by reason. Each is a
# decision,
# not an omission; the reasons say why no project role applies.
OUT_OF_SCOPE: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        _R(
            r"^/api/(agents|agent-profiles|agent-rights|delegations|leads|cli-logins|owner-requests"
            r"|claude-accounts|hosts|instance|desktop|setup|service)(/.*)?$"
        ),
        "identity_and_host: agents, keys, rights, delegations, logins and the host's own roads",
    ),
    (
        _R(r"^/api/projects/\{slug\}/(start|duplicate)(/.*)?$"),
        "identity_and_host: the project start road of the owner's own machine",
    ),
    (
        _R(r"^/api/(me|auth|dm|onboarding|tutorial|assistant|attachments|notifications)(/.*)?$"),
        "own_state: the caller's own settings, chat, files and notifications",
    ),
    (_R(r"^/api/tickets/\{ref\}/read$"), "own_state: the caller's own read marker"),
    (
        _R(r"^/api/(deliveries|scheduled-runs|lane-watch|team|links)(/.*)?$"),
        "system_role: delivery, scheduler, lane watch, team and link-cache roads",
    ),
    (_R(r"^/api/deploys/\{ident\}/(claim|report)$"), "system_role: the deploy executor"),
    (
        _R(r"^/api/plugins/.*$"),
        "plugin: a plugin's own routes; a plugin's permission declarations come in a later step",
    ),
    (_R(r"^/api/projects/order$"), "own_state: the caller's own project order"),
)

WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def actions_for(method: str, template: str) -> tuple[str, ...] | None:
    """The actions a write route can perform, `()` for a route that is out of scope (with its
    reason), None for a route nobody classified."""
    for rule_method, pattern, actions in ROUTE_RULES:
        if rule_method in ("*", method) and pattern.match(template):
            return actions
    if any(pattern.match(template) for pattern, _ in OUT_OF_SCOPE):
        return ()
    return None


def catalogue_problems(app: FastAPI) -> list[str]:
    """Write roads nobody classified, and rules that name an action the catalogue does not have."""
    from crewhub_loops.api.security import iter_api_routes

    problems: list[str] = []
    for _, _, actions in ROUTE_RULES:
        problems += [f"unknown action {a}" for a in actions if a not in ACTION_BY_ID]
    for route in iter_api_routes(app):
        for method in sorted((route.methods or set()) & WRITE_METHODS):
            if actions_for(method, route.path) is None:
                problems.append(f"{method} {route.path}: a write road with no catalogue action")
    return problems


def assert_permission_catalogue(app: FastAPI) -> None:
    """Default-deny at boot, like `assert_write_boundary_routes`: a write road nobody classified
    stops the start with the road named. Add it to `ROUTE_RULES` (an action) or `OUT_OF_SCOPE`
    (a reason)."""
    problems = catalogue_problems(app)
    if problems:
        raise RuntimeError("permission catalogue: " + "; ".join(problems))


def as_json() -> dict[str, Any]:
    return {
        "callers": list(CALLERS),
        "legend": {"Y": "allowed", "C": "conditional", "O": "author only", "-": "refused"},
        "actions": [
            {
                "id": a.id,
                "area": a.area,
                "summary": a.summary,
                "scope": a.scope,
                "status": a.status,
                "ceilings": dict(zip(CALLERS, a.ceilings, strict=True)),
                "note": a.note,
            }
            for a in ACTIONS
        ],
        "roads": [
            {"method": m, "route": p.pattern, "actions": list(acts)} for m, p, acts in ROUTE_RULES
        ],
        "outOfScope": [{"route": p.pattern, "reason": r} for p, r in OUT_OF_SCOPE],
    }
