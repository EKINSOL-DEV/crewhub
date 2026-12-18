"""CL-847: the catalogue of every write action on tickets, comments, projects and settings.

Step 2 of the permissions work (CL-845 §3.6 step 1 and round 2 §6.2). Plain data, read by nothing in
a request path:

* `ACTIONS`: each write action once, named in the vocabulary of CL-845 §3.3, with the CEILING of
  each caller kind: what today's guards let that kind do (the route dependencies and the domain
  checks). One action never covers two ceilings: where two roads of a family have different guards
  they are two actions. The actions of round 2 (classification, lead delivery, policy publication,
  correction, the decisions) are listed as `planned` PLACEHOLDERS: no route performs them yet, and
  they move to the Intake plugin's own declaration when plugins declare actions (steps 9 and 11).
* `ROADS`: which write route performs which action, by EXACT method and route template. A road
  that is not here and is not out of scope stops the start (`assert_permission_catalogue`):
  whoever adds a write road names its action. A new road never inherits an action from a pattern.
* `OUT_OF_SCOPE`: the families and the exact read-only POSTs that are no ticket, comment, project
  or settings action, each with its reason. Every pattern is checked at boot (it must name a
  reason and must not cover a road of `ROADS`).

The interface is `action`, `actions`, `ceiling`, `kinds` and `actions_for`: no caller reads the
letters by position.

A ceiling is one letter per caller kind:
  Y allowed   C conditional (a state, a standing or a flag decides)   O the author only   - refused
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI

log = logging.getLogger(__name__)

# The caller kinds. `lead` is a designated project lead agent or an operator agent; `agent` any
# other ordinary writing agent; `router` the delivery agents (their own class, with the ordinary
# agent ceilings); `admin_key` the admin-scope agent key; `builder` the shared read-only builder
# key; `reader` an external reader or viewer key; `service` host, probe and the other system
# credentials.
KINDS: tuple[str, ...] = (
    "member",
    "admin",
    "agent",
    "router",
    "lead",
    "builder",
    "reader",
    "admin_key",
    "service",
)
# The letters of a row are written for these kinds, in this order; `router` takes the `agent`
# letter unless the row says otherwise.
_LETTER_KINDS: tuple[str, ...] = (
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

WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


@dataclass(frozen=True)
class Action:
    id: str
    area: str  # ticket | comment | project | settings | intake
    summary: str
    ceilings: dict[str, str]  # kind -> one letter
    scope: str = PROJECT
    status: str = "existing"  # existing | planned (a placeholder)
    note: str = ""

    def __hash__(self) -> int:
        return hash(self.id)


def _a(
    id: str,
    area: str,
    summary: str,
    letters: str,
    *,
    scope: str = PROJECT,
    status: str = "existing",
    note: str = "",
) -> Action:
    if len(letters) != len(_LETTER_KINDS) or set(letters) - set("YCO-"):
        raise ValueError(f"the ceilings of {id} are not one letter per caller kind")
    ceilings = dict(zip(_LETTER_KINDS, letters, strict=True))
    ceilings["router"] = ceilings["agent"]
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
        "ticket.create_override_rules",
        "ticket",
        "Override the project rules while creating a ticket",
        "YY------",
        note="any person at creation; rides POST /api/tickets",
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
        note="rides POST /api/tickets (parent) and PATCH; an agent: the parent's assignee, "
        "the lead or an operator",
    ),
    _a("ticket.move_plan", "ticket", "Move between Backlog and Planned", "YYYY----"),
    _a("ticket.move_work", "ticket", "Move into and out of In Progress and Review", "YYYY----"),
    _a("ticket.reorder", "ticket", "Reorder inside a column", "YYYY----", note="Done: a person"),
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
        note="the designated lead; the operator flag alone is not enough. Generic PATCH can "
        "also set the Ready label",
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
        note="the person asked, an admin, the assignee, the lead, an operator or the original "
        "asker",
    ),
    _a(
        "ticket.park",
        "ticket",
        "Park and unpark Planned or In Progress work",
        "YYCY----",
        note="a person or a lead-role agent that is not the assignee",
    ),
    _a("ticket.archive", "ticket", "Archive Done tickets, one or in bulk", "YY------"),
    _a(
        "ticket.unarchive",
        "ticket",
        "Unarchive",
        "YY-C----",
        note="a person or the project's lead, subject to release locks",
    ),
    _a(
        "ticket.link",
        "ticket",
        "Add or remove links and blockers",
        "YYCY----",
        note="a blocker write checks agent standing on both tickets",
    ),
    _a(
        "ticket.milestone",
        "ticket",
        "Set or clear a ticket's milestone through the ticket",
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
        "Change the rule overrides of an existing ticket",
        "-Y------",
        note="a human admin (PUT /api/tickets/{ref}/rules)",
    ),
    _a(
        "attachment.delete",
        "ticket",
        "Delete a bound attachment",
        "OYOO----",
        note="the uploader or an admin, of a file the caller can see",
    ),
    # -- comments and cards -----------------------------------------------------------------------
    _a("comment.create", "comment", "Comment or reply", "YYYY----"),
    _a("comment.edit_own", "comment", "Edit a live normal comment", "OOOO----", note="the author"),
    _a(
        "comment.delete",
        "comment",
        "Soft-delete a comment",
        "OYOO----",
        note="the author or an admin",
    ),
    _a(
        "card.ask",
        "comment",
        "Ask a Grill round or a progress question",
        "--CC----",
        note="a lead-role agent (progress needs the agent role lead); asking a person adds "
        "the ask checks",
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
        note="an agent: a project_admin right; the admin key: a delegation",
    ),
    _a(
        "project.lead",
        "project",
        "Designate or replace a project's lead",
        "-Y----C-",
        note="a human admin; the crewhub lead's admin key for the lead only (rides POST "
        "/api/projects and PATCH /api/projects/{slug})",
    ),
    _a(
        "project.members",
        "project",
        "Add or remove an agent's project membership",
        "-Y----C-",
        note="a human admin; the admin key with a delegation",
    ),
    _a(
        "project.labels",
        "project",
        "Define and delete labels (project or global)",
        "-YCC--C-",
        note="an agent: a matching project_admin right; the admin key: a delegation",
    ),
    _a(
        "project.features",
        "project",
        "Switch project features",
        "-Y----C-",
        note="the admin key needs an owner-confirmed, single-use delegation; releases and "
        "watchdog nudges stay human-only",
    ),
    _a("project.rules", "project", "Change the project rules", "-Y------", note="a human admin"),
    _a(
        "project.automations",
        "project",
        "Administer automations and scheduled tasks (create, change, delete, decide a proposal)",
        "-Y------",
        note="a human admin",
    ),
    _a(
        "automation.propose",
        "project",
        "Propose an automation or a scheduled task",
        "---C----",
        note="only a lead of THIS project, with its own key (the domain says so)",
    ),
    _a(
        "project.links",
        "project",
        "Add, edit and remove project overview links",
        "-C-C----",
        note="the owner's session or the project's own lead key",
    ),
    _a("project.reports", "project", "Write a report and comment on it", "YYYY----"),
    _a(
        "project.reports_change",
        "project",
        "Edit, delete, archive or restore a report or a report comment",
        "OYOO----",
        note="the author or an admin",
    ),
    _a(
        "project.reports_bulk",
        "project",
        "Archive reports in bulk and undo a batch",
        "-Y------",
        note="a human admin confirms the preview",
    ),
    _a(
        "milestone.admin",
        "project",
        "Create, change, move, archive and restore a milestone",
        "YYCC--C-",
        note="any person; an agent: a project_admin right; the admin key: a delegation",
    ),
    _a("milestone.delete", "project", "Delete a milestone", "YY------", note="human-only route"),
    _a(
        "milestone.handoff",
        "project",
        "Preview, hand off and withdraw a milestone handoff",
        "YY------",
        note="human-only routes",
    ),
    _a(
        "milestone.members",
        "project",
        "Attach or detach tickets and create one inside a milestone",
        "YY-C----",
        note="a person or the lead (require_human_or_lead)",
    ),
    _a(
        "release.draft",
        "project",
        "Draft, delete and request the publication of a release",
        "YY------",
    ),
    _a(
        "release.publish",
        "project",
        "Edit, publish and tag a release",
        "YY-C----",
        note="a person, or the requested lead (require_human_or_lead)",
    ),
    _a("deploy.manage", "project", "Start, cancel and force-release a deploy", "YY------"),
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
        "-Y------",
        scope=INSTALLATION,
        note="a human admin",
    ),
    _a(
        "settings.users",
        "settings",
        "Create and change people",
        "-Y------",
        scope=INSTALLATION,
        note="a human admin",
    ),
    _a(
        "settings.assistant",
        "settings",
        "Choose the assistant",
        "-Y------",
        scope=INSTALLATION,
        note="a human admin",
    ),
    _a(
        "settings.project_order",
        "settings",
        "Order the projects of the installation",
        "-Y------",
        scope=INSTALLATION,
        note="a human admin",
    ),
    _a(
        "settings.instance_brand",
        "settings",
        "Name the installation (subtitle and colour)",
        "-C------",
        scope=INSTALLATION,
        note="the owner's own session",
    ),
    # -- round 2 (CL-845 §6.2, step 1): classification, lead delivery, policy, correction,
    #    decisions. PLACEHOLDERS: no route performs them yet, and the rows move to the Intake
    #    plugin's declaration in steps 9 and 11. The ceilings are what the analysis proposes.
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

_BY_ID: dict[str, Action] = {a.id: a for a in ACTIONS}


# -- the interface --------------------------------------------------------------------------------
def action(action_id: str) -> Action:
    return _BY_ID[action_id]


def actions(*, scope: str | None = None, status: str | None = None) -> tuple[Action, ...]:
    return tuple(
        a
        for a in ACTIONS
        if (scope is None or a.scope == scope) and (status is None or a.status == status)
    )


def ceiling(action_id: str, kind: str) -> str:
    """One of `Y C O -` for a caller kind."""
    return _BY_ID[action_id].ceilings[kind]


def kinds() -> tuple[str, ...]:
    return KINDS


# -- which write route performs which action ------------------------------------------------------
_T = "/api/tickets/{ref}"
_P = "/api/projects/{slug}"
_R = "/api/releases/{release_id}"
_M = "/api/milestones/{ref}"
_REP = "/api/projects/{slug}/reports"
_MOVES = (
    "ticket.move_plan",
    "ticket.move_work",
    "ticket.reorder",
    "ticket.close",
    "ticket.reject",
    "ticket.reopen",
)
_PATCH_TICKET = (
    "ticket.edit_text",
    "ticket.set_fields",
    "ticket.assign",
    "ticket.set_wait",
    "ticket.milestone",
    "ticket.subtask",
)
_CREATE = (
    "ticket.create",
    "ticket.create_done",
    "ticket.create_override_rules",
    "ticket.subtask",
)

ROADS: dict[tuple[str, str], tuple[str, ...]] = {
    # tickets
    ("POST", "/api/tickets"): _CREATE,
    ("POST", "/api/quick-ask"): ("ticket.quick_ask",),
    ("PATCH", _T): _PATCH_TICKET,
    ("POST", f"{_T}/move"): _MOVES,
    ("POST", f"{_T}/archive"): ("ticket.archive",),
    ("POST", f"{_P}/archive-done"): ("ticket.archive",),
    ("POST", f"{_T}/unarchive"): ("ticket.unarchive",),
    ("POST", f"{_T}/ready-for-deploy"): ("ticket.mark_ready",),
    ("PUT", f"{_T}/park"): ("ticket.park",),
    ("DELETE", f"{_T}/park"): ("ticket.park",),
    ("POST", f"{_T}/withdraw"): ("ticket.withdraw_wait",),
    ("POST", f"{_T}/links"): ("ticket.link",),
    ("DELETE", f"{_T}/links/{{link_id}}"): ("ticket.link",),
    ("POST", f"{_T}/blockers"): ("ticket.link",),
    ("DELETE", f"{_T}/blockers/{{other}}"): ("ticket.link",),
    ("PUT", f"{_T}/checklists/{{checklist_id}}/items/{{item_id}}"): ("ticket.checklist",),
    ("PUT", f"{_T}/rules"): ("ticket.override_rules",),
    ("DELETE", "/api/attachments/{attachment_id}"): ("attachment.delete",),
    # comments and cards
    ("POST", f"{_T}/comments"): ("comment.create",),
    ("PATCH", "/api/comments/{comment_id}"): ("comment.edit_own",),
    ("DELETE", "/api/comments/{comment_id}"): ("comment.delete",),
    ("POST", f"{_T}/grill"): ("card.ask",),
    ("POST", f"{_T}/progress"): ("card.ask",),
    ("POST", f"{_T}/grill/send"): ("card.answer",),
    ("POST", f"{_T}/grill/{{position}}/answer"): ("card.answer",),
    # milestones
    ("POST", f"{_P}/milestones"): ("milestone.admin",),
    ("PATCH", _M): ("milestone.admin",),
    ("POST", f"{_M}/move"): ("milestone.admin",),
    ("POST", f"{_M}/archive"): ("milestone.admin",),
    ("POST", f"{_M}/restore"): ("milestone.admin",),
    ("DELETE", _M): ("milestone.delete",),
    ("POST", f"{_M}/handoff"): ("milestone.handoff",),
    ("POST", f"{_M}/handoff/preview"): ("milestone.handoff",),
    ("POST", f"{_M}/handoffs/{{handoff_id}}/withdraw"): ("milestone.handoff",),
    ("POST", f"{_M}/attach"): ("milestone.members",),
    ("POST", f"{_M}/detach"): ("milestone.members",),
    ("POST", f"{_M}/tickets/new"): ("milestone.members",),
    # releases and deploys
    ("POST", f"{_P}/releases"): ("release.draft",),
    ("DELETE", _R): ("release.draft",),
    ("POST", f"{_R}/publish-request"): ("release.draft",),
    ("DELETE", f"{_R}/publish-request"): ("release.draft",),
    ("PATCH", _R): ("release.publish",),
    ("POST", f"{_R}/app-note"): ("release.publish",),
    ("POST", f"{_R}/publish"): ("release.publish",),
    ("POST", f"{_R}/tag"): ("release.publish",),
    ("POST", f"{_P}/deploys"): ("deploy.manage",),
    ("POST", "/api/deploys/{ident}/cancel"): ("deploy.manage",),
    ("POST", "/api/deploys/{ident}/force-release"): ("deploy.manage",),
    # reports and links
    ("POST", _REP): ("project.reports",),
    ("POST", f"{_REP}/export"): ("project.reports",),
    ("POST", f"{_REP}/{{number}}/comments"): ("project.reports",),
    ("PATCH", f"{_REP}/{{number}}"): ("project.reports_change",),
    ("DELETE", f"{_REP}/{{number}}"): ("project.reports_change",),
    ("POST", f"{_REP}/{{number}}/archive"): ("project.reports_change",),
    ("POST", f"{_REP}/{{number}}/restore"): ("project.reports_change",),
    ("PATCH", f"{_REP}/{{number}}/comments/{{comment_id}}"): ("project.reports_change",),
    ("DELETE", f"{_REP}/{{number}}/comments/{{comment_id}}"): ("project.reports_change",),
    ("POST", f"{_REP}/archive"): ("project.reports_bulk",),
    ("POST", f"{_REP}/archive/{{batch}}/undo"): ("project.reports_bulk",),
    ("POST", f"{_P}/links"): ("project.links",),
    ("PATCH", f"{_P}/links/{{link_id}}"): ("project.links",),
    ("DELETE", f"{_P}/links/{{link_id}}"): ("project.links",),
    # project configuration
    ("POST", "/api/projects"): ("project.create_archive", "project.lead"),
    ("PATCH", _P): ("project.configure", "project.lead"),
    ("POST", f"{_P}/archive"): ("project.create_archive",),
    ("POST", f"{_P}/restore"): ("project.create_archive",),
    ("PUT", f"{_P}/image"): ("project.configure",),
    ("DELETE", f"{_P}/image"): ("project.configure",),
    ("PUT", f"{_P}/release-target"): ("project.configure",),
    ("POST", f"{_P}/repos"): ("project.configure",),
    ("PATCH", f"{_P}/repos/{{repo_id}}"): ("project.configure",),
    ("POST", f"{_P}/repos/{{repo_id}}/retire"): ("project.configure",),
    ("POST", f"{_P}/repos/{{repo_id}}/unretire"): ("project.configure",),
    ("PUT", "/api/agents/{name}/projects/{slug}"): ("project.members",),
    ("DELETE", "/api/agents/{name}/projects/{slug}"): ("project.members",),
    ("POST", "/api/labels"): ("project.labels",),
    ("PATCH", "/api/labels/{label_id}"): ("project.labels",),
    ("DELETE", "/api/labels/{label_id}"): ("project.labels",),
    ("POST", f"{_P}/labels"): ("project.labels",),
    ("PATCH", f"{_P}/labels/{{label_id}}"): ("project.labels",),
    ("DELETE", f"{_P}/labels/{{label_id}}"): ("project.labels",),
    ("PUT", f"{_P}/features"): ("project.features",),
    ("PUT", f"{_P}/rules"): ("project.rules",),
    ("PUT", f"{_P}/plugins/{{plugin_id}}"): ("plugin.switch",),
    # automations and scheduled tasks
    ("POST", f"{_P}/automations/proposals"): ("automation.propose",),
    ("POST", f"{_P}/scheduled-tasks/proposals"): ("automation.propose",),
    ("POST", f"{_P}/automations"): ("project.automations",),
    ("PUT", f"{_P}/automations/layout"): ("project.automations",),
    ("PUT", f"{_P}/automations/settings"): ("project.automations",),
    ("POST", f"{_P}/automations/drafts/install"): ("project.automations",),
    ("PUT", f"{_P}/automations/{{automation_id}}"): ("project.automations",),
    ("DELETE", f"{_P}/automations/{{automation_id}}"): ("project.automations",),
    ("POST", f"{_P}/automations/proposals/{{proposal_id}}/open"): ("project.automations",),
    ("POST", f"{_P}/automations/proposals/{{proposal_id}}/decline"): ("project.automations",),
    ("POST", f"{_P}/scheduled-tasks"): ("project.automations",),
    ("PUT", f"{_P}/scheduled-tasks-settings"): ("project.automations",),
    ("PUT", f"{_P}/scheduled-tasks/{{task_id}}"): ("project.automations",),
    ("DELETE", f"{_P}/scheduled-tasks/{{task_id}}"): ("project.automations",),
    ("POST", f"{_P}/scheduled-tasks/proposals/{{proposal_id}}/open"): ("project.automations",),
    ("POST", f"{_P}/scheduled-tasks/proposals/{{proposal_id}}/decline"): ("project.automations",),
    # settings
    ("PUT", "/api/features/global/{key}"): ("settings.global_feature",),
    ("POST", "/api/ticket-templates"): ("settings.templates",),
    ("POST", "/api/ticket-templates/starters"): ("settings.templates",),
    ("PUT", "/api/ticket-templates/{name}"): ("settings.templates",),
    ("DELETE", "/api/ticket-templates/{name}"): ("settings.templates",),
    ("POST", "/api/ticket-templates/{name}/restore"): ("settings.templates",),
    ("POST", "/api/project-types"): ("settings.templates",),
    ("POST", "/api/project-types/import"): ("settings.templates",),
    ("POST", "/api/project-types/import/preview"): ("settings.templates",),
    ("PUT", "/api/project-types/{type_id}"): ("settings.templates",),
    ("DELETE", "/api/project-types/{type_id}"): ("settings.templates",),
    ("POST", "/api/project-types/{type_id}/restore"): ("settings.templates",),
    ("PUT", "/api/project-types/{type_id}/templates"): ("settings.templates",),
    ("POST", "/api/users"): ("settings.users",),
    ("PATCH", "/api/users/{user_id}"): ("settings.users",),
    ("PUT", "/api/assistant"): ("settings.assistant",),
    ("PUT", "/api/projects/order"): ("settings.project_order",),
    ("PUT", "/api/instance/brand"): ("settings.instance_brand",),
}

# Read-only POSTs (a validator, a preview): they write no domain data, so they are no action.
# Exact, like ROADS.
READ_ONLY: dict[tuple[str, str], str] = {
    ("POST", f"{_P}/automations/validate"): "read_only_validate",
    ("POST", f"{_P}/automations/preview"): "read_only_validate",
}

# Write routes that are no ticket, comment, project or settings action, by family and reason. Each
# is a decision, not an omission. The patterns are checked at boot (`catalogue_problems`).
OUT_OF_SCOPE: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"^/api/(?!agents/\{name\}/projects/\{slug\}$)(agents|agent-profiles|agent-rights|delegations|leads|cli-logins"
            r"|owner-requests|claude-accounts|hosts|desktop|setup|service)(/.*)?$"
        ),
        "identity_and_host: agents, keys, rights, delegations, logins and the host's own roads",
    ),
    (
        re.compile(r"^/api/projects/\{slug\}/(start|duplicate)(/.*)?$"),
        "identity_and_host: the project start road of the owner's own machine",
    ),
    (
        re.compile(r"^/api/(me|auth|dm|onboarding|tutorial|notifications)(/.*)?$"),
        "own_state: the caller's own settings, chat, files and notifications",
    ),
    (re.compile(r"^/api/attachments$"), "own_state: the caller's own unbound upload"),
    (re.compile(r"^/api/tickets/\{ref\}/read$"), "own_state: the caller's own read marker"),
    (
        re.compile(r"^/api/(deliveries|scheduled-runs|lane-watch|team|links)(/.*)?$"),
        "system_role: delivery, scheduler, lane watch, team and link-cache roads",
    ),
    (re.compile(r"^/api/deploys/\{ident\}/(claim|report)$"), "system_role: the deploy executor"),
    (
        re.compile(r"^/api/plugins/.*$"),
        "plugin: a plugin's own routes; a plugin's permission declarations come in a later step",
    ),
)


def actions_for(method: str, template: str) -> tuple[str, ...] | None:
    """The actions a write route performs: `()` for a road that is out of scope, None for a road
    nobody classified."""
    found = ROADS.get((method, template))
    if found is not None:
        return found
    if (method, template) in READ_ONLY:
        return ()
    if any(pattern.match(template) for pattern, _ in OUT_OF_SCOPE):
        return ()
    return None


def catalogue_problems(app: FastAPI) -> tuple[list[str], list[str]]:
    """(what stops the start, what is only stale). A road with no action, an unknown action, an
    out-of-scope pattern that covers a declared road, a road that only people may reach whose
    action is open to an agent kind, and a pattern without a reason are refusals."""
    from crewhub_loops.api.security import iter_api_routes
    from crewhub_loops.auth.write_boundary import classify

    problems: list[str] = []
    for key, acts in ROADS.items():
        problems += [f"{key[0]} {key[1]}: unknown action {a}" for a in acts if a not in _BY_ID]
    for pattern, reason in OUT_OF_SCOPE:
        if ":" not in reason:
            problems.append(f"out-of-scope pattern {pattern.pattern}: no reason")
        problems += [
            f"{m} {p}: a declared road matches the out-of-scope pattern {pattern.pattern}"
            for m, p in ROADS
            if pattern.match(p)
        ]
    mounted: set[tuple[str, str]] = set()
    for route in iter_api_routes(app):
        for method in sorted((route.methods or set()) & WRITE_METHODS):
            mounted.add((method, route.path))
            found = actions_for(method, route.path)
            if found is None:
                problems.append(f"{method} {route.path}: a write road with no catalogue action")
                continue
            if classify(method, route.path, route.dependant) == "person-only":
                for a in found:
                    if a in _BY_ID and any(
                        _BY_ID[a].ceilings[k] != "-" for k in ("agent", "router", "lead")
                    ):
                        problems.append(
                            f"{method} {route.path}: only people reach this road, but {a} is "
                            "open to an agent kind"
                        )
    stale = [f"{m} {p}" for m, p in {**dict.fromkeys(ROADS), **READ_ONLY} if (m, p) not in mounted]
    stale += [
        f"pattern {pattern.pattern}"
        for pattern, _ in OUT_OF_SCOPE
        if not any(pattern.match(p) for _, p in mounted)
    ]
    return problems, stale


def assert_permission_catalogue(app: FastAPI) -> None:
    """Default-deny at boot, like `assert_write_boundary_routes`: a write road with no action stops
    the start. A STALE entry (a road or pattern that is not mounted in this setting) is only logged:
    routes differ by setting and a stale line must never keep a start from happening."""
    problems, stale = catalogue_problems(app)
    for item in stale:
        log.debug("permission catalogue: not mounted in this setting: %s", item)
    if problems:
        raise RuntimeError("permission catalogue: " + "; ".join(problems))


def as_json() -> dict[str, Any]:
    return {
        "callers": list(KINDS),
        "legend": {"Y": "allowed", "C": "conditional", "O": "author only", "-": "refused"},
        "actions": [
            {
                "id": a.id,
                "area": a.area,
                "summary": a.summary,
                "scope": a.scope,
                "status": a.status,
                "ceilings": dict(a.ceilings),
                "note": a.note,
            }
            for a in ACTIONS
        ],
        "roads": [
            {"method": m, "route": p, "actions": list(acts)} for (m, p), acts in ROADS.items()
        ],
        "readOnly": [{"method": m, "route": p, "reason": r} for (m, p), r in READ_ONLY.items()],
        "outOfScope": [{"route": p.pattern, "reason": r} for p, r in OUT_OF_SCOPE],
    }
