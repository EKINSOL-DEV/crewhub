"""CL-850 (part A2): the catalogue cells NOT verified by a probe, each with a status and a reason.

A cell (action, caller kind) is VERIFIED only when a probe in `tests/test_permission_parity.py`
sends a real request through the real route and shows the real guard's own answer. Every other cell
is listed here with one of four statuses, so "not yet" is never mixed with "no road" or "refused at
the door":

* `planned_no_route`: the action is `planned` in the catalogue and no route performs it. It joins
  the unprobed cells the day it gets a road (asserted on the BUILT app by
  `test_a_planned_action_has_no_route_in_the_built_app`, both directions).
* `credential_door`: the kind is a credential that the authentication door refuses before any route
  runs (`reader`, `builder`). The tests assert that every catalogue letter of the kind is `-`, that
  every write route of the BUILT app (plugin routes included) is refused through the real
  `deps.current_principal`
  (`test_the_door_refuses_every_route_of_every_action_through_current_principal`)
  and that every plugin write route is declared or exempt
  (`test_every_plugin_write_route_is_declared_or_exempt`), so a route probe could show
  nothing more.
* `smoke_only`: one refused request with the catalogue letter as expectation. NOT a verification.
* `unprobed`: no probe yet; the reason says what is missing.

Nothing may enforce while a cell of an existing action is `unprobed` or `smoke_only`
(`permission_check.ENFORCING`, asserted by the parity test). The block between the markers is
generated: the parity test compares it with what the probes and the catalogue give and fails on any
difference; rewrite it with `uv run python tests/test_permission_parity.py --write`.
"""

from __future__ import annotations

STATUSES = {
    "planned_no_route": "a planned action: no route performs it yet",
    "credential_door": "a credential the authentication door refuses before any route runs",
    "smoke_only": "one refused request: not a verification",
    "unprobed": "no probe through the real route yet",
}
GATE_STATUSES = frozenset(
    {"unprobed", "smoke_only"}
)  # these keep the gate shut for existing actions

REASONS = {
    "planned": "the action is planned: no route performs it yet",
    "disagrees": (
        "the catalogue letter and the guard disagree: a permissions decision for the owner; "
        "no probe until it is decided"
    ),
    "door": (
        "refused by the authentication door before any route runs "
        "(auth/builder.py, auth/deps.py current_principal); asserted by the door tests"
    ),
    "smoke": (
        "a refusal-only smoke check (one request, the catalogue letter as expectation): "
        "not a verification"
    ),
    "no_probe": "no probe for this row yet (part A2)",
    "grant_world": (
        "a project_admin right (a grant, with and without) is not built in the world yet (part A2)"
    ),
    "grant_world_key": (
        "a project_admin right (a grant, with and without) is not built in the world yet "
        "(part A2); the admin key needs a delegation as well"
    ),
    "lead_rights": (
        "the agent is refused by the project_admin right check (domain/rights.py:99-101) before "
        "the lead-change rule: no proof of that rule"
    ),
    "delegation": "the admin key needs an owner-confirmed delegation (not built)",
    "checklist": "a real checklist line needs an automation: no success to assert",
    "report_age": "a report old enough to archive is not built: no success to assert",
}

# The alternate paths of an action that no probe covers yet (name -> why). They block enforcement
# like an open cell, and a preview must not call an action with an open variant verified. The test
# asserts the NAMES against its own independent list.
VARIANTS = {
    "ticket.create:fields-assignee-wait-links": (
        "creation accepts fields, assignee, wait and links under their own checks"
    ),
    "ticket.set_wait:replace-person-wait": (
        "an agent clearing or replacing a person's wait (domain/waits.py:217-247)"
    ),
    "ticket.mark_ready:generic-patch-label": (
        "a generic PATCH setting the Ready label (domain/ready_for_deploy.py)"
    ),
    "milestone.handoff:handoff-and-withdraw": (
        "the hand-off is probed; the withdraw road has its own human-only guard and is not probed"
    ),
    "ticket.milestone:transfer-and-clear": (
        "a transfer needs standing on the source AND the target, and a clear needs the source "
        "(domain/milestone_members.py:132); only setting a milestone is probed"
    ),
    "milestone.members:held-creation-detach": (
        "held creation through POST /api/tickets (domain/milestone_members.py:328-366) or "
        "POST {_M}/tickets/new, and detach (POST {_M}/detach), call the organiser check from "
        "their own roads; only attach is probed"
    ),
    "milestone.members:transfer-source-check": (
        "attaching a ticket that sits in another milestone also needs standing on that source "
        "(domain/milestone_members.py:267 -> 132); only a ticket without a milestone is probed"
    ),
    "release.delete:published": (
        "deleting a published release has its own admin-only refusal (domain/releases.py:519); "
        "only the tagged-draft refusal is probed"
    ),
    "release.draft:create-and-withdraw-roads": (
        "creating a release and withdrawing a publish request each carry their own human-only "
        "dependency (api/routers/releases.py:46, 182); only the publish request is probed"
    ),
    "ticket.link:links-and-blockers-roads": (
        "ordinary links and blockers have different standing checks: the rows probe adding a "
        "blocker; adding a link, and removing a link or a blocker (the two DELETE roads), are "
        "not probed; both kinds are in the mode test"
    ),
    "project.create_archive:archive-and-restore": (
        "the delegated archive needs an owner-authored request: not built"
    ),
    "comment.create:plugin-hello-say-hello-person-only": (
        "the hello plugin's say-hello route creates a comment behind its own human-only guard "
        "(plugins/hello/plugin.py, ctx.person); the core comment road is open to agents"
    ),
    "settings.users_admin:promote-disable-password": (
        "promote, disable and the own-password redirect: not built"
    ),
    "ticket.archive:archive-done-road": (
        "archiving a confirmed batch of a project's Done tickets is its own road "
        "(`POST {_P}/archive-done`, domain/archive.py:158-169); only the one-ticket archive "
        "is probed"
    ),
    "ticket.set_wait:move-road": (
        "a wait set through a move (`POST {_T}/move`) is its own road; only the PATCH is probed"
    ),
    "project.links:change-and-delete-roads": (
        "changing and deleting a link are their own roads; only adding one is probed"
    ),
    "settings.users:change-road": (
        "changing a person (`PATCH /api/users/{user_id}`) is its own road; "
        "only adding one is probed"
    ),
    "ticket.subtask:patch-assignee-road": (
        "reassigning an existing sub-task through the ticket's PATCH is checked against its "
        "parent from its own road (domain/tickets.py:473-478); only creating a sub-task is probed"
    ),
    "project.reports:comment-road": (
        "a comment on a report is its own road; only creating a report is probed"
    ),
    "automation.propose:scheduled-task-road": (
        "proposing a scheduled task is its own road; only an automation proposal is probed"
    ),
    "card.answer:send-road": (
        "a person sending the answers given so far (`POST {_T}/grill/send`) is its own road "
        "with its own person check (domain/grill.py:298-307); only answering one question is "
        "probed"
    ),
    "project.reports_bulk:undo-road": (
        "undoing a bulk archive is its own road; only the archive is probed"
    ),
    "project.lead:create-road": (
        "naming the lead while creating a project is its own road; only the PATCH is probed"
    ),
}

# The allowed cells shown on ONE road of their action, the action's other roads swept (the
# coordinator's rule for a Y cell whose guard is a FastAPI dependency): every refused caller kind
# is sent to every road and must give the guard's real, pinned refusal there; the allowed kind's
# success is shown on the probed road only. Verified, and marked here for the part C preview, which
# does not read it yet.
# The parity test asserts this is exactly what its road table derives.
ALLOW_ONE_ROAD: frozenset[tuple[str, str]] = frozenset(
    {
        ("settings.templates", "admin"),
    }
)

# BEGIN GENERATED
UNVERIFIED: tuple[tuple[str, str, str, str], ...] = (
    ("attachment.delete", "admin_key", "smoke_only", "smoke"),
    ("attachment.delete", "builder", "credential_door", "door"),
    ("attachment.delete", "reader", "credential_door", "door"),
    ("attachment.delete", "service", "smoke_only", "smoke"),
    ("automation.propose", "admin_key", "smoke_only", "smoke"),
    ("automation.propose", "builder", "credential_door", "door"),
    ("automation.propose", "reader", "credential_door", "door"),
    ("automation.propose", "service", "smoke_only", "smoke"),
    ("card.answer", "admin_key", "smoke_only", "smoke"),
    ("card.answer", "builder", "credential_door", "door"),
    ("card.answer", "reader", "credential_door", "door"),
    ("card.answer", "service", "smoke_only", "smoke"),
    ("card.ask", "admin_key", "smoke_only", "smoke"),
    ("card.ask", "builder", "credential_door", "door"),
    ("card.ask", "designated_lead", "unprobed", "disagrees"),
    ("card.ask", "reader", "credential_door", "door"),
    ("card.ask", "service", "smoke_only", "smoke"),
    ("comment.create", "admin_key", "smoke_only", "smoke"),
    ("comment.create", "builder", "credential_door", "door"),
    ("comment.create", "reader", "credential_door", "door"),
    ("comment.create", "service", "smoke_only", "smoke"),
    ("comment.delete", "admin_key", "smoke_only", "smoke"),
    ("comment.delete", "builder", "credential_door", "door"),
    ("comment.delete", "reader", "credential_door", "door"),
    ("comment.delete", "service", "smoke_only", "smoke"),
    ("comment.edit_own", "admin_key", "smoke_only", "smoke"),
    ("comment.edit_own", "builder", "credential_door", "door"),
    ("comment.edit_own", "reader", "credential_door", "door"),
    ("comment.edit_own", "service", "smoke_only", "smoke"),
    ("deploy.manage", "admin", "unprobed", "no_probe"),
    ("deploy.manage", "admin_key", "smoke_only", "smoke"),
    ("deploy.manage", "agent", "unprobed", "no_probe"),
    ("deploy.manage", "builder", "credential_door", "door"),
    ("deploy.manage", "designated_lead", "unprobed", "no_probe"),
    ("deploy.manage", "member", "unprobed", "no_probe"),
    ("deploy.manage", "operator", "unprobed", "no_probe"),
    ("deploy.manage", "reader", "credential_door", "door"),
    ("deploy.manage", "router", "unprobed", "no_probe"),
    ("deploy.manage", "service", "smoke_only", "smoke"),
    ("intake.admit", "admin", "planned_no_route", "planned"),
    ("intake.admit", "admin_key", "planned_no_route", "planned"),
    ("intake.admit", "agent", "planned_no_route", "planned"),
    ("intake.admit", "builder", "planned_no_route", "planned"),
    ("intake.admit", "designated_lead", "planned_no_route", "planned"),
    ("intake.admit", "member", "planned_no_route", "planned"),
    ("intake.admit", "operator", "planned_no_route", "planned"),
    ("intake.admit", "reader", "planned_no_route", "planned"),
    ("intake.admit", "router", "planned_no_route", "planned"),
    ("intake.admit", "service", "planned_no_route", "planned"),
    ("intake.ask", "admin", "planned_no_route", "planned"),
    ("intake.ask", "admin_key", "planned_no_route", "planned"),
    ("intake.ask", "agent", "planned_no_route", "planned"),
    ("intake.ask", "builder", "planned_no_route", "planned"),
    ("intake.ask", "designated_lead", "planned_no_route", "planned"),
    ("intake.ask", "member", "planned_no_route", "planned"),
    ("intake.ask", "operator", "planned_no_route", "planned"),
    ("intake.ask", "reader", "planned_no_route", "planned"),
    ("intake.ask", "router", "planned_no_route", "planned"),
    ("intake.ask", "service", "planned_no_route", "planned"),
    ("intake.classify", "admin", "planned_no_route", "planned"),
    ("intake.classify", "admin_key", "planned_no_route", "planned"),
    ("intake.classify", "agent", "planned_no_route", "planned"),
    ("intake.classify", "builder", "planned_no_route", "planned"),
    ("intake.classify", "designated_lead", "planned_no_route", "planned"),
    ("intake.classify", "member", "planned_no_route", "planned"),
    ("intake.classify", "operator", "planned_no_route", "planned"),
    ("intake.classify", "reader", "planned_no_route", "planned"),
    ("intake.classify", "router", "planned_no_route", "planned"),
    ("intake.classify", "service", "planned_no_route", "planned"),
    ("intake.correct", "admin", "planned_no_route", "planned"),
    ("intake.correct", "admin_key", "planned_no_route", "planned"),
    ("intake.correct", "agent", "planned_no_route", "planned"),
    ("intake.correct", "builder", "planned_no_route", "planned"),
    ("intake.correct", "designated_lead", "planned_no_route", "planned"),
    ("intake.correct", "member", "planned_no_route", "planned"),
    ("intake.correct", "operator", "planned_no_route", "planned"),
    ("intake.correct", "reader", "planned_no_route", "planned"),
    ("intake.correct", "router", "planned_no_route", "planned"),
    ("intake.correct", "service", "planned_no_route", "planned"),
    ("intake.decline", "admin", "planned_no_route", "planned"),
    ("intake.decline", "admin_key", "planned_no_route", "planned"),
    ("intake.decline", "agent", "planned_no_route", "planned"),
    ("intake.decline", "builder", "planned_no_route", "planned"),
    ("intake.decline", "designated_lead", "planned_no_route", "planned"),
    ("intake.decline", "member", "planned_no_route", "planned"),
    ("intake.decline", "operator", "planned_no_route", "planned"),
    ("intake.decline", "reader", "planned_no_route", "planned"),
    ("intake.decline", "router", "planned_no_route", "planned"),
    ("intake.decline", "service", "planned_no_route", "planned"),
    ("intake.escalate", "admin", "planned_no_route", "planned"),
    ("intake.escalate", "admin_key", "planned_no_route", "planned"),
    ("intake.escalate", "agent", "planned_no_route", "planned"),
    ("intake.escalate", "builder", "planned_no_route", "planned"),
    ("intake.escalate", "designated_lead", "planned_no_route", "planned"),
    ("intake.escalate", "member", "planned_no_route", "planned"),
    ("intake.escalate", "operator", "planned_no_route", "planned"),
    ("intake.escalate", "reader", "planned_no_route", "planned"),
    ("intake.escalate", "router", "planned_no_route", "planned"),
    ("intake.escalate", "service", "planned_no_route", "planned"),
    ("intake.lead_delivery", "admin", "planned_no_route", "planned"),
    ("intake.lead_delivery", "admin_key", "planned_no_route", "planned"),
    ("intake.lead_delivery", "agent", "planned_no_route", "planned"),
    ("intake.lead_delivery", "builder", "planned_no_route", "planned"),
    ("intake.lead_delivery", "designated_lead", "planned_no_route", "planned"),
    ("intake.lead_delivery", "member", "planned_no_route", "planned"),
    ("intake.lead_delivery", "operator", "planned_no_route", "planned"),
    ("intake.lead_delivery", "reader", "planned_no_route", "planned"),
    ("intake.lead_delivery", "router", "planned_no_route", "planned"),
    ("intake.lead_delivery", "service", "planned_no_route", "planned"),
    ("intake.policy_publish", "admin", "planned_no_route", "planned"),
    ("intake.policy_publish", "admin_key", "planned_no_route", "planned"),
    ("intake.policy_publish", "agent", "planned_no_route", "planned"),
    ("intake.policy_publish", "builder", "planned_no_route", "planned"),
    ("intake.policy_publish", "designated_lead", "planned_no_route", "planned"),
    ("intake.policy_publish", "member", "planned_no_route", "planned"),
    ("intake.policy_publish", "operator", "planned_no_route", "planned"),
    ("intake.policy_publish", "reader", "planned_no_route", "planned"),
    ("intake.policy_publish", "router", "planned_no_route", "planned"),
    ("intake.policy_publish", "service", "planned_no_route", "planned"),
    ("intake.submit", "admin", "planned_no_route", "planned"),
    ("intake.submit", "admin_key", "planned_no_route", "planned"),
    ("intake.submit", "agent", "planned_no_route", "planned"),
    ("intake.submit", "builder", "planned_no_route", "planned"),
    ("intake.submit", "designated_lead", "planned_no_route", "planned"),
    ("intake.submit", "member", "planned_no_route", "planned"),
    ("intake.submit", "operator", "planned_no_route", "planned"),
    ("intake.submit", "reader", "planned_no_route", "planned"),
    ("intake.submit", "router", "planned_no_route", "planned"),
    ("intake.submit", "service", "planned_no_route", "planned"),
    ("milestone.admin", "admin", "unprobed", "grant_world"),
    ("milestone.admin", "admin_key", "unprobed", "grant_world"),
    ("milestone.admin", "agent", "unprobed", "grant_world"),
    ("milestone.admin", "builder", "credential_door", "door"),
    ("milestone.admin", "designated_lead", "unprobed", "grant_world"),
    ("milestone.admin", "member", "unprobed", "grant_world"),
    ("milestone.admin", "operator", "unprobed", "grant_world"),
    ("milestone.admin", "reader", "credential_door", "door"),
    ("milestone.admin", "router", "unprobed", "grant_world"),
    ("milestone.admin", "service", "smoke_only", "smoke"),
    ("milestone.delete", "admin_key", "smoke_only", "smoke"),
    ("milestone.delete", "builder", "credential_door", "door"),
    ("milestone.delete", "reader", "credential_door", "door"),
    ("milestone.delete", "service", "smoke_only", "smoke"),
    ("milestone.handoff", "admin_key", "smoke_only", "smoke"),
    ("milestone.handoff", "builder", "credential_door", "door"),
    ("milestone.handoff", "reader", "credential_door", "door"),
    ("milestone.handoff", "service", "smoke_only", "smoke"),
    ("milestone.members", "admin_key", "smoke_only", "smoke"),
    ("milestone.members", "builder", "credential_door", "door"),
    ("milestone.members", "designated_lead", "unprobed", "disagrees"),
    ("milestone.members", "reader", "credential_door", "door"),
    ("milestone.members", "service", "smoke_only", "smoke"),
    ("plugin.secrets", "admin", "unprobed", "no_probe"),
    ("plugin.secrets", "admin_key", "smoke_only", "smoke"),
    ("plugin.secrets", "agent", "unprobed", "no_probe"),
    ("plugin.secrets", "builder", "credential_door", "door"),
    ("plugin.secrets", "designated_lead", "unprobed", "no_probe"),
    ("plugin.secrets", "member", "unprobed", "no_probe"),
    ("plugin.secrets", "operator", "unprobed", "no_probe"),
    ("plugin.secrets", "reader", "credential_door", "door"),
    ("plugin.secrets", "router", "unprobed", "no_probe"),
    ("plugin.secrets", "service", "smoke_only", "smoke"),
    ("plugin.switch", "admin", "unprobed", "no_probe"),
    ("plugin.switch", "admin_key", "smoke_only", "smoke"),
    ("plugin.switch", "agent", "unprobed", "no_probe"),
    ("plugin.switch", "builder", "credential_door", "door"),
    ("plugin.switch", "designated_lead", "unprobed", "no_probe"),
    ("plugin.switch", "member", "unprobed", "no_probe"),
    ("plugin.switch", "operator", "unprobed", "no_probe"),
    ("plugin.switch", "reader", "credential_door", "door"),
    ("plugin.switch", "router", "unprobed", "no_probe"),
    ("plugin.switch", "service", "smoke_only", "smoke"),
    ("project.admin_fields", "admin", "unprobed", "grant_world"),
    ("project.admin_fields", "admin_key", "unprobed", "grant_world"),
    ("project.admin_fields", "agent", "unprobed", "grant_world"),
    ("project.admin_fields", "builder", "credential_door", "door"),
    ("project.admin_fields", "designated_lead", "unprobed", "grant_world"),
    ("project.admin_fields", "member", "unprobed", "grant_world"),
    ("project.admin_fields", "operator", "unprobed", "grant_world"),
    ("project.admin_fields", "reader", "credential_door", "door"),
    ("project.admin_fields", "router", "unprobed", "grant_world"),
    ("project.admin_fields", "service", "smoke_only", "smoke"),
    ("project.automations", "admin", "unprobed", "no_probe"),
    ("project.automations", "admin_key", "smoke_only", "smoke"),
    ("project.automations", "agent", "unprobed", "no_probe"),
    ("project.automations", "builder", "credential_door", "door"),
    ("project.automations", "designated_lead", "unprobed", "no_probe"),
    ("project.automations", "member", "unprobed", "no_probe"),
    ("project.automations", "operator", "unprobed", "no_probe"),
    ("project.automations", "reader", "credential_door", "door"),
    ("project.automations", "router", "unprobed", "no_probe"),
    ("project.automations", "service", "smoke_only", "smoke"),
    ("project.configure", "admin", "unprobed", "grant_world"),
    ("project.configure", "admin_key", "unprobed", "grant_world"),
    ("project.configure", "agent", "unprobed", "grant_world"),
    ("project.configure", "builder", "credential_door", "door"),
    ("project.configure", "designated_lead", "unprobed", "grant_world"),
    ("project.configure", "member", "unprobed", "grant_world"),
    ("project.configure", "operator", "unprobed", "grant_world"),
    ("project.configure", "reader", "credential_door", "door"),
    ("project.configure", "router", "unprobed", "grant_world"),
    ("project.configure", "service", "smoke_only", "smoke"),
    ("project.create_archive", "admin_key", "unprobed", "delegation"),
    ("project.create_archive", "builder", "credential_door", "door"),
    ("project.create_archive", "reader", "credential_door", "door"),
    ("project.create_archive", "service", "smoke_only", "smoke"),
    ("project.create_setup", "admin", "unprobed", "no_probe"),
    ("project.create_setup", "admin_key", "smoke_only", "smoke"),
    ("project.create_setup", "agent", "unprobed", "no_probe"),
    ("project.create_setup", "builder", "credential_door", "door"),
    ("project.create_setup", "designated_lead", "unprobed", "no_probe"),
    ("project.create_setup", "member", "unprobed", "no_probe"),
    ("project.create_setup", "operator", "unprobed", "no_probe"),
    ("project.create_setup", "reader", "credential_door", "door"),
    ("project.create_setup", "router", "unprobed", "no_probe"),
    ("project.create_setup", "service", "smoke_only", "smoke"),
    ("project.feature_switch", "admin", "unprobed", "no_probe"),
    ("project.feature_switch", "admin_key", "smoke_only", "smoke"),
    ("project.feature_switch", "agent", "unprobed", "no_probe"),
    ("project.feature_switch", "builder", "credential_door", "door"),
    ("project.feature_switch", "designated_lead", "unprobed", "no_probe"),
    ("project.feature_switch", "member", "unprobed", "no_probe"),
    ("project.feature_switch", "operator", "unprobed", "no_probe"),
    ("project.feature_switch", "reader", "credential_door", "door"),
    ("project.feature_switch", "router", "unprobed", "no_probe"),
    ("project.feature_switch", "service", "smoke_only", "smoke"),
    ("project.features", "admin_key", "unprobed", "delegation"),
    ("project.features", "builder", "credential_door", "door"),
    ("project.features", "reader", "credential_door", "door"),
    ("project.features", "service", "smoke_only", "smoke"),
    ("project.image", "admin", "unprobed", "no_probe"),
    ("project.image", "admin_key", "smoke_only", "smoke"),
    ("project.image", "agent", "unprobed", "no_probe"),
    ("project.image", "builder", "credential_door", "door"),
    ("project.image", "designated_lead", "unprobed", "no_probe"),
    ("project.image", "member", "unprobed", "no_probe"),
    ("project.image", "operator", "unprobed", "no_probe"),
    ("project.image", "reader", "credential_door", "door"),
    ("project.image", "router", "unprobed", "no_probe"),
    ("project.image", "service", "smoke_only", "smoke"),
    ("project.labels", "admin", "unprobed", "grant_world"),
    ("project.labels", "admin_key", "unprobed", "grant_world"),
    ("project.labels", "agent", "unprobed", "grant_world"),
    ("project.labels", "builder", "credential_door", "door"),
    ("project.labels", "designated_lead", "unprobed", "grant_world"),
    ("project.labels", "member", "unprobed", "grant_world"),
    ("project.labels", "operator", "unprobed", "grant_world"),
    ("project.labels", "reader", "credential_door", "door"),
    ("project.labels", "router", "unprobed", "grant_world"),
    ("project.labels", "service", "smoke_only", "smoke"),
    ("project.lead", "agent", "unprobed", "lead_rights"),
    ("project.lead", "builder", "credential_door", "door"),
    ("project.lead", "designated_lead", "unprobed", "lead_rights"),
    ("project.lead", "operator", "unprobed", "lead_rights"),
    ("project.lead", "reader", "credential_door", "door"),
    ("project.lead", "router", "unprobed", "lead_rights"),
    ("project.lead", "service", "smoke_only", "smoke"),
    ("project.links", "admin_key", "smoke_only", "smoke"),
    ("project.links", "builder", "credential_door", "door"),
    ("project.links", "reader", "credential_door", "door"),
    ("project.links", "service", "smoke_only", "smoke"),
    ("project.members_add", "admin", "unprobed", "no_probe"),
    ("project.members_add", "admin_key", "unprobed", "no_probe"),
    ("project.members_add", "agent", "unprobed", "no_probe"),
    ("project.members_add", "builder", "credential_door", "door"),
    ("project.members_add", "designated_lead", "unprobed", "no_probe"),
    ("project.members_add", "member", "unprobed", "no_probe"),
    ("project.members_add", "operator", "unprobed", "no_probe"),
    ("project.members_add", "reader", "credential_door", "door"),
    ("project.members_add", "router", "unprobed", "no_probe"),
    ("project.members_add", "service", "smoke_only", "smoke"),
    ("project.members_remove", "admin", "unprobed", "no_probe"),
    ("project.members_remove", "admin_key", "unprobed", "no_probe"),
    ("project.members_remove", "agent", "unprobed", "no_probe"),
    ("project.members_remove", "builder", "credential_door", "door"),
    ("project.members_remove", "designated_lead", "unprobed", "no_probe"),
    ("project.members_remove", "member", "unprobed", "no_probe"),
    ("project.members_remove", "operator", "unprobed", "no_probe"),
    ("project.members_remove", "reader", "credential_door", "door"),
    ("project.members_remove", "router", "unprobed", "no_probe"),
    ("project.members_remove", "service", "smoke_only", "smoke"),
    ("project.repo_admin", "admin", "unprobed", "grant_world_key"),
    ("project.repo_admin", "admin_key", "unprobed", "grant_world_key"),
    ("project.repo_admin", "agent", "unprobed", "grant_world_key"),
    ("project.repo_admin", "builder", "credential_door", "door"),
    ("project.repo_admin", "designated_lead", "unprobed", "grant_world_key"),
    ("project.repo_admin", "member", "unprobed", "grant_world_key"),
    ("project.repo_admin", "operator", "unprobed", "grant_world_key"),
    ("project.repo_admin", "reader", "credential_door", "door"),
    ("project.repo_admin", "router", "unprobed", "grant_world_key"),
    ("project.repo_admin", "service", "smoke_only", "smoke"),
    ("project.report_comment_edit", "admin", "unprobed", "no_probe"),
    ("project.report_comment_edit", "admin_key", "smoke_only", "smoke"),
    ("project.report_comment_edit", "agent", "unprobed", "no_probe"),
    ("project.report_comment_edit", "builder", "credential_door", "door"),
    ("project.report_comment_edit", "designated_lead", "unprobed", "no_probe"),
    ("project.report_comment_edit", "member", "unprobed", "no_probe"),
    ("project.report_comment_edit", "operator", "unprobed", "no_probe"),
    ("project.report_comment_edit", "reader", "credential_door", "door"),
    ("project.report_comment_edit", "router", "unprobed", "no_probe"),
    ("project.report_comment_edit", "service", "smoke_only", "smoke"),
    ("project.reports", "admin_key", "smoke_only", "smoke"),
    ("project.reports", "builder", "credential_door", "door"),
    ("project.reports", "reader", "credential_door", "door"),
    ("project.reports", "service", "smoke_only", "smoke"),
    ("project.reports_bulk", "admin", "unprobed", "report_age"),
    ("project.reports_bulk", "admin_key", "smoke_only", "smoke"),
    ("project.reports_bulk", "builder", "credential_door", "door"),
    ("project.reports_bulk", "reader", "credential_door", "door"),
    ("project.reports_bulk", "service", "smoke_only", "smoke"),
    ("project.reports_change", "admin", "unprobed", "no_probe"),
    ("project.reports_change", "admin_key", "smoke_only", "smoke"),
    ("project.reports_change", "agent", "unprobed", "no_probe"),
    ("project.reports_change", "builder", "credential_door", "door"),
    ("project.reports_change", "designated_lead", "unprobed", "no_probe"),
    ("project.reports_change", "member", "unprobed", "no_probe"),
    ("project.reports_change", "operator", "unprobed", "no_probe"),
    ("project.reports_change", "reader", "credential_door", "door"),
    ("project.reports_change", "router", "unprobed", "no_probe"),
    ("project.reports_change", "service", "smoke_only", "smoke"),
    ("project.reports_export", "admin", "unprobed", "no_probe"),
    ("project.reports_export", "admin_key", "smoke_only", "smoke"),
    ("project.reports_export", "agent", "unprobed", "no_probe"),
    ("project.reports_export", "builder", "credential_door", "door"),
    ("project.reports_export", "designated_lead", "unprobed", "no_probe"),
    ("project.reports_export", "member", "unprobed", "no_probe"),
    ("project.reports_export", "operator", "unprobed", "no_probe"),
    ("project.reports_export", "reader", "credential_door", "door"),
    ("project.reports_export", "router", "unprobed", "no_probe"),
    ("project.reports_export", "service", "smoke_only", "smoke"),
    ("project.repos", "admin", "unprobed", "grant_world"),
    ("project.repos", "admin_key", "unprobed", "grant_world"),
    ("project.repos", "agent", "unprobed", "grant_world"),
    ("project.repos", "builder", "credential_door", "door"),
    ("project.repos", "designated_lead", "unprobed", "grant_world"),
    ("project.repos", "member", "unprobed", "grant_world"),
    ("project.repos", "operator", "unprobed", "grant_world"),
    ("project.repos", "reader", "credential_door", "door"),
    ("project.repos", "router", "unprobed", "grant_world"),
    ("project.repos", "service", "smoke_only", "smoke"),
    ("project.rules", "admin", "unprobed", "no_probe"),
    ("project.rules", "admin_key", "smoke_only", "smoke"),
    ("project.rules", "agent", "unprobed", "no_probe"),
    ("project.rules", "builder", "credential_door", "door"),
    ("project.rules", "designated_lead", "unprobed", "no_probe"),
    ("project.rules", "member", "unprobed", "no_probe"),
    ("project.rules", "operator", "unprobed", "no_probe"),
    ("project.rules", "reader", "credential_door", "door"),
    ("project.rules", "router", "unprobed", "no_probe"),
    ("project.rules", "service", "smoke_only", "smoke"),
    ("release.app_note", "admin_key", "smoke_only", "smoke"),
    ("release.app_note", "builder", "credential_door", "door"),
    ("release.app_note", "reader", "credential_door", "door"),
    ("release.app_note", "service", "smoke_only", "smoke"),
    ("release.delete", "admin_key", "smoke_only", "smoke"),
    ("release.delete", "builder", "credential_door", "door"),
    ("release.delete", "reader", "credential_door", "door"),
    ("release.delete", "service", "smoke_only", "smoke"),
    ("release.draft", "admin_key", "smoke_only", "smoke"),
    ("release.draft", "builder", "credential_door", "door"),
    ("release.draft", "reader", "credential_door", "door"),
    ("release.draft", "service", "smoke_only", "smoke"),
    ("release.edit", "admin_key", "smoke_only", "smoke"),
    ("release.edit", "builder", "credential_door", "door"),
    ("release.edit", "reader", "credential_door", "door"),
    ("release.edit", "service", "smoke_only", "smoke"),
    ("release.publish", "admin_key", "smoke_only", "smoke"),
    ("release.publish", "builder", "credential_door", "door"),
    ("release.publish", "reader", "credential_door", "door"),
    ("release.publish", "service", "smoke_only", "smoke"),
    ("release.tag", "admin_key", "smoke_only", "smoke"),
    ("release.tag", "builder", "credential_door", "door"),
    ("release.tag", "reader", "credential_door", "door"),
    ("release.tag", "service", "smoke_only", "smoke"),
    ("settings.assistant", "admin_key", "smoke_only", "smoke"),
    ("settings.assistant", "builder", "credential_door", "door"),
    ("settings.assistant", "reader", "credential_door", "door"),
    ("settings.assistant", "service", "smoke_only", "smoke"),
    ("settings.global_feature", "admin_key", "smoke_only", "smoke"),
    ("settings.global_feature", "builder", "credential_door", "door"),
    ("settings.global_feature", "reader", "credential_door", "door"),
    ("settings.global_feature", "service", "smoke_only", "smoke"),
    ("settings.instance_brand", "admin_key", "smoke_only", "smoke"),
    ("settings.instance_brand", "builder", "credential_door", "door"),
    ("settings.instance_brand", "reader", "credential_door", "door"),
    ("settings.instance_brand", "service", "smoke_only", "smoke"),
    ("settings.project_order", "admin", "unprobed", "no_probe"),
    ("settings.project_order", "admin_key", "smoke_only", "smoke"),
    ("settings.project_order", "agent", "unprobed", "no_probe"),
    ("settings.project_order", "builder", "credential_door", "door"),
    ("settings.project_order", "designated_lead", "unprobed", "no_probe"),
    ("settings.project_order", "member", "unprobed", "no_probe"),
    ("settings.project_order", "operator", "unprobed", "no_probe"),
    ("settings.project_order", "reader", "credential_door", "door"),
    ("settings.project_order", "router", "unprobed", "no_probe"),
    ("settings.project_order", "service", "smoke_only", "smoke"),
    ("settings.templates", "admin_key", "smoke_only", "smoke"),
    ("settings.templates", "builder", "credential_door", "door"),
    ("settings.templates", "reader", "credential_door", "door"),
    ("settings.templates", "service", "smoke_only", "smoke"),
    ("settings.users", "admin_key", "smoke_only", "smoke"),
    ("settings.users", "builder", "credential_door", "door"),
    ("settings.users", "reader", "credential_door", "door"),
    ("settings.users", "service", "smoke_only", "smoke"),
    ("settings.users_admin", "admin_key", "smoke_only", "smoke"),
    ("settings.users_admin", "builder", "credential_door", "door"),
    ("settings.users_admin", "reader", "credential_door", "door"),
    ("settings.users_admin", "service", "smoke_only", "smoke"),
    ("ticket.archive", "admin_key", "smoke_only", "smoke"),
    ("ticket.archive", "builder", "credential_door", "door"),
    ("ticket.archive", "reader", "credential_door", "door"),
    ("ticket.archive", "service", "smoke_only", "smoke"),
    ("ticket.assign", "admin_key", "smoke_only", "smoke"),
    ("ticket.assign", "builder", "credential_door", "door"),
    ("ticket.assign", "reader", "credential_door", "door"),
    ("ticket.assign", "service", "smoke_only", "smoke"),
    ("ticket.checklist", "admin", "unprobed", "checklist"),
    ("ticket.checklist", "admin_key", "smoke_only", "smoke"),
    ("ticket.checklist", "builder", "credential_door", "door"),
    ("ticket.checklist", "member", "unprobed", "checklist"),
    ("ticket.checklist", "reader", "credential_door", "door"),
    ("ticket.checklist", "service", "smoke_only", "smoke"),
    ("ticket.close", "admin_key", "smoke_only", "smoke"),
    ("ticket.close", "builder", "credential_door", "door"),
    ("ticket.close", "reader", "credential_door", "door"),
    ("ticket.close", "service", "smoke_only", "smoke"),
    ("ticket.create", "admin_key", "smoke_only", "smoke"),
    ("ticket.create", "builder", "credential_door", "door"),
    ("ticket.create", "reader", "credential_door", "door"),
    ("ticket.create", "service", "smoke_only", "smoke"),
    ("ticket.create_done", "admin_key", "smoke_only", "smoke"),
    ("ticket.create_done", "builder", "credential_door", "door"),
    ("ticket.create_done", "reader", "credential_door", "door"),
    ("ticket.create_done", "service", "smoke_only", "smoke"),
    ("ticket.create_override_rules", "admin_key", "smoke_only", "smoke"),
    ("ticket.create_override_rules", "builder", "credential_door", "door"),
    ("ticket.create_override_rules", "reader", "credential_door", "door"),
    ("ticket.create_override_rules", "service", "smoke_only", "smoke"),
    ("ticket.edit_text", "admin_key", "smoke_only", "smoke"),
    ("ticket.edit_text", "builder", "credential_door", "door"),
    ("ticket.edit_text", "reader", "credential_door", "door"),
    ("ticket.edit_text", "service", "smoke_only", "smoke"),
    ("ticket.link", "admin_key", "smoke_only", "smoke"),
    ("ticket.link", "builder", "credential_door", "door"),
    ("ticket.link", "reader", "credential_door", "door"),
    ("ticket.link", "service", "smoke_only", "smoke"),
    ("ticket.mark_ready", "admin_key", "smoke_only", "smoke"),
    ("ticket.mark_ready", "builder", "credential_door", "door"),
    ("ticket.mark_ready", "reader", "credential_door", "door"),
    ("ticket.mark_ready", "service", "smoke_only", "smoke"),
    ("ticket.milestone", "admin_key", "smoke_only", "smoke"),
    ("ticket.milestone", "builder", "credential_door", "door"),
    ("ticket.milestone", "designated_lead", "unprobed", "disagrees"),
    ("ticket.milestone", "reader", "credential_door", "door"),
    ("ticket.milestone", "service", "smoke_only", "smoke"),
    ("ticket.move_plan", "admin_key", "smoke_only", "smoke"),
    ("ticket.move_plan", "builder", "credential_door", "door"),
    ("ticket.move_plan", "reader", "credential_door", "door"),
    ("ticket.move_plan", "service", "smoke_only", "smoke"),
    ("ticket.move_work", "admin_key", "smoke_only", "smoke"),
    ("ticket.move_work", "builder", "credential_door", "door"),
    ("ticket.move_work", "reader", "credential_door", "door"),
    ("ticket.move_work", "service", "smoke_only", "smoke"),
    ("ticket.override_rules", "admin_key", "smoke_only", "smoke"),
    ("ticket.override_rules", "builder", "credential_door", "door"),
    ("ticket.override_rules", "reader", "credential_door", "door"),
    ("ticket.override_rules", "service", "smoke_only", "smoke"),
    ("ticket.park", "admin_key", "smoke_only", "smoke"),
    ("ticket.park", "builder", "credential_door", "door"),
    ("ticket.park", "reader", "credential_door", "door"),
    ("ticket.park", "service", "smoke_only", "smoke"),
    ("ticket.progress", "admin_key", "smoke_only", "smoke"),
    ("ticket.progress", "builder", "credential_door", "door"),
    ("ticket.progress", "reader", "credential_door", "door"),
    ("ticket.progress", "service", "smoke_only", "smoke"),
    ("ticket.quick_ask", "admin_key", "smoke_only", "smoke"),
    ("ticket.quick_ask", "builder", "credential_door", "door"),
    ("ticket.quick_ask", "reader", "credential_door", "door"),
    ("ticket.quick_ask", "service", "smoke_only", "smoke"),
    ("ticket.reject", "admin_key", "smoke_only", "smoke"),
    ("ticket.reject", "builder", "credential_door", "door"),
    ("ticket.reject", "reader", "credential_door", "door"),
    ("ticket.reject", "service", "smoke_only", "smoke"),
    ("ticket.release_held", "admin_key", "smoke_only", "smoke"),
    ("ticket.release_held", "builder", "credential_door", "door"),
    ("ticket.release_held", "reader", "credential_door", "door"),
    ("ticket.release_held", "service", "smoke_only", "smoke"),
    ("ticket.reopen", "admin_key", "smoke_only", "smoke"),
    ("ticket.reopen", "builder", "credential_door", "door"),
    ("ticket.reopen", "reader", "credential_door", "door"),
    ("ticket.reopen", "service", "smoke_only", "smoke"),
    ("ticket.reorder", "admin_key", "smoke_only", "smoke"),
    ("ticket.reorder", "builder", "credential_door", "door"),
    ("ticket.reorder", "reader", "credential_door", "door"),
    ("ticket.reorder", "service", "smoke_only", "smoke"),
    ("ticket.set_fields", "admin_key", "smoke_only", "smoke"),
    ("ticket.set_fields", "builder", "credential_door", "door"),
    ("ticket.set_fields", "reader", "credential_door", "door"),
    ("ticket.set_fields", "service", "smoke_only", "smoke"),
    ("ticket.set_wait", "admin_key", "smoke_only", "smoke"),
    ("ticket.set_wait", "builder", "credential_door", "door"),
    ("ticket.set_wait", "reader", "credential_door", "door"),
    ("ticket.set_wait", "service", "smoke_only", "smoke"),
    ("ticket.subtask", "admin_key", "smoke_only", "smoke"),
    ("ticket.subtask", "builder", "credential_door", "door"),
    ("ticket.subtask", "reader", "credential_door", "door"),
    ("ticket.subtask", "service", "smoke_only", "smoke"),
    ("ticket.unarchive", "admin_key", "smoke_only", "smoke"),
    ("ticket.unarchive", "builder", "credential_door", "door"),
    ("ticket.unarchive", "reader", "credential_door", "door"),
    ("ticket.unarchive", "service", "smoke_only", "smoke"),
    ("ticket.unpark", "admin_key", "smoke_only", "smoke"),
    ("ticket.unpark", "builder", "credential_door", "door"),
    ("ticket.unpark", "reader", "credential_door", "door"),
    ("ticket.unpark", "service", "smoke_only", "smoke"),
    ("ticket.withdraw_wait", "admin_key", "smoke_only", "smoke"),
    ("ticket.withdraw_wait", "builder", "credential_door", "door"),
    ("ticket.withdraw_wait", "reader", "credential_door", "door"),
    ("ticket.withdraw_wait", "service", "smoke_only", "smoke"),
)
# END GENERATED


_BY_CELL = {(action, kind): status for action, kind, status, _ in UNVERIFIED}


def status_of(action_id: str, kind: str) -> str | None:
    """The status of a cell, or None when a probe verified it."""
    return _BY_CELL.get((action_id, kind))


def open_cells() -> tuple[tuple[str, str], ...]:
    """The cells that keep enforcement shut (the gate statuses), besides the open VARIANTS."""
    return tuple((a, k) for a, k, status, _ in UNVERIFIED if status in GATE_STATUSES)
