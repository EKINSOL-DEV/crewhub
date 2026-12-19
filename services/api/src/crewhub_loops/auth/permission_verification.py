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
    "door": (
        "refused by the authentication door before any route runs "
        "(auth/builder.py, auth/deps.py current_principal); asserted by the door tests"
    ),
    "smoke": (
        "a refusal-only smoke check (one request, the catalogue letter as expectation): "
        "not a verification"
    ),
    "no_probe": "no probe for this row yet (part A2)",
    "restricted": (
        "a restricted person (CL-853 S3): refused before any route runs, everywhere but the "
        "restricted allowlist (api/security.py AuthGuard, auth/deps.py current_principal); "
        "asserted by the door tests"
    ),
}

# The alternate paths of an action that no probe covers yet (name -> why). They block enforcement
# like an open cell, and a preview must not call an action with an open variant verified. The test
# asserts the NAMES against its own independent list.
VARIANTS = {
    "deploy.manage:cancel-and-force-release": (
        "cancelling (the probe's own clean-up, as the owner) and force-releasing call the same "
        "owner check from their own roads; force-release needs a held, silent deploy, which is "
        "not built; only the press is probed"
    ),
    "milestone.admin:archive-move-restore-create": (
        "archiving, moving, restoring and creating a milestone call the same project-admin check "
        "from their own roads; only renaming (PATCH) is probed"
    ),
    "project.labels:create-and-delete": (
        "creating and deleting a project label call the same check from their own roads; "
        "only renaming is probed"
    ),
    "project.labels:global-labels": (
        "a global label (no project) needs a global project_admin right: its own standing, "
        "not probed"
    ),
    "project.repos:create-road": (
        "adding a repo calls the same check from its own road; only changing a repo is probed"
    ),
    "project.repo_admin:unretire-and-release-target": (
        "unretiring a repo and setting the release target share the retire road's admin check "
        "(require_admin_or_lead) on their own roads; only retiring is probed"
    ),
    "project.create_setup:start-from-repo": (
        "starting a project from a repo (startFrom) has its own admin check; "
        "only installing the type's draft rules is probed"
    ),
    "project.feature_switch:plugin-system": (
        "a plugin's switch is decided by the plugin service's own admin check (plugin.switch "
        "probes it on its road); the row sends a built-in feature, refused at the door"
    ),
    "plugin.secrets:delete-road": (
        "removing a plugin secret is its own road; its admin check is in the handler, "
        "not a dependency, so it is not swept; only setting a secret is probed"
    ),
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
    "settings.users:restriction-roads": (
        "marking a person restricted and converting them back are their own roads, behind a "
        "human admin's own session (api/routers/project_access.py); only adding a person is "
        "probed"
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
    "project.image:upload-road": (
        "uploading a picture runs the image decode worker, a started process (test rule 2); "
        "the same owner check (uploads/entity_images.py:86, 261) is probed on the DELETE road"
    ),
    "project.reports_change:delete-archive-restore-comment-roads": (
        "deleting, archiving and restoring a report and deleting a report comment are their "
        "own roads, each with its own author check; only editing a report is probed"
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
        ("project.automations", "admin"),
        ("settings.templates", "admin"),
    }
)

# BEGIN GENERATED
UNVERIFIED: tuple[tuple[str, str, str, str], ...] = (
    ("attachment.delete", "admin_key", "smoke_only", "smoke"),
    ("attachment.delete", "builder", "credential_door", "door"),
    ("attachment.delete", "intake_person", "credential_door", "restricted"),
    ("attachment.delete", "reader", "credential_door", "door"),
    ("attachment.delete", "service", "smoke_only", "smoke"),
    ("automation.propose", "admin_key", "smoke_only", "smoke"),
    ("automation.propose", "builder", "credential_door", "door"),
    ("automation.propose", "intake_person", "credential_door", "restricted"),
    ("automation.propose", "reader", "credential_door", "door"),
    ("automation.propose", "service", "smoke_only", "smoke"),
    ("card.answer", "admin_key", "smoke_only", "smoke"),
    ("card.answer", "builder", "credential_door", "door"),
    ("card.answer", "intake_person", "credential_door", "restricted"),
    ("card.answer", "reader", "credential_door", "door"),
    ("card.answer", "service", "smoke_only", "smoke"),
    ("card.ask", "admin_key", "smoke_only", "smoke"),
    ("card.ask", "builder", "credential_door", "door"),
    ("card.ask", "intake_person", "credential_door", "restricted"),
    ("card.ask", "reader", "credential_door", "door"),
    ("card.ask", "service", "smoke_only", "smoke"),
    ("card.withdraw", "admin_key", "smoke_only", "smoke"),
    ("card.withdraw", "builder", "credential_door", "door"),
    ("card.withdraw", "intake_person", "credential_door", "restricted"),
    ("card.withdraw", "reader", "credential_door", "door"),
    ("card.withdraw", "service", "smoke_only", "smoke"),
    ("comment.create", "admin_key", "smoke_only", "smoke"),
    ("comment.create", "builder", "credential_door", "door"),
    ("comment.create", "intake_person", "credential_door", "restricted"),
    ("comment.create", "reader", "credential_door", "door"),
    ("comment.create", "service", "smoke_only", "smoke"),
    ("comment.delete", "admin_key", "smoke_only", "smoke"),
    ("comment.delete", "builder", "credential_door", "door"),
    ("comment.delete", "intake_person", "credential_door", "restricted"),
    ("comment.delete", "reader", "credential_door", "door"),
    ("comment.delete", "service", "smoke_only", "smoke"),
    ("comment.edit_own", "admin_key", "smoke_only", "smoke"),
    ("comment.edit_own", "builder", "credential_door", "door"),
    ("comment.edit_own", "intake_person", "credential_door", "restricted"),
    ("comment.edit_own", "reader", "credential_door", "door"),
    ("comment.edit_own", "service", "smoke_only", "smoke"),
    ("deploy.manage", "admin_key", "smoke_only", "smoke"),
    ("deploy.manage", "builder", "credential_door", "door"),
    ("deploy.manage", "intake_person", "credential_door", "restricted"),
    ("deploy.manage", "reader", "credential_door", "door"),
    ("deploy.manage", "service", "smoke_only", "smoke"),
    ("intake.admit", "admin", "planned_no_route", "planned"),
    ("intake.admit", "admin_key", "planned_no_route", "planned"),
    ("intake.admit", "agent", "planned_no_route", "planned"),
    ("intake.admit", "builder", "planned_no_route", "planned"),
    ("intake.admit", "designated_lead", "planned_no_route", "planned"),
    ("intake.admit", "intake_person", "planned_no_route", "planned"),
    ("intake.admit", "member", "planned_no_route", "planned"),
    ("intake.admit", "operator", "planned_no_route", "planned"),
    ("intake.admit", "reader", "planned_no_route", "planned"),
    ("intake.admit", "router", "planned_no_route", "planned"),
    ("intake.admit", "service", "planned_no_route", "planned"),
    ("intake.answer", "admin", "planned_no_route", "planned"),
    ("intake.answer", "admin_key", "planned_no_route", "planned"),
    ("intake.answer", "agent", "planned_no_route", "planned"),
    ("intake.answer", "builder", "planned_no_route", "planned"),
    ("intake.answer", "designated_lead", "planned_no_route", "planned"),
    ("intake.answer", "intake_person", "planned_no_route", "planned"),
    ("intake.answer", "member", "planned_no_route", "planned"),
    ("intake.answer", "operator", "planned_no_route", "planned"),
    ("intake.answer", "reader", "planned_no_route", "planned"),
    ("intake.answer", "router", "planned_no_route", "planned"),
    ("intake.answer", "service", "planned_no_route", "planned"),
    ("intake.ask", "admin", "planned_no_route", "planned"),
    ("intake.ask", "admin_key", "planned_no_route", "planned"),
    ("intake.ask", "agent", "planned_no_route", "planned"),
    ("intake.ask", "builder", "planned_no_route", "planned"),
    ("intake.ask", "designated_lead", "planned_no_route", "planned"),
    ("intake.ask", "intake_person", "planned_no_route", "planned"),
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
    ("intake.classify", "intake_person", "planned_no_route", "planned"),
    ("intake.classify", "member", "planned_no_route", "planned"),
    ("intake.classify", "operator", "planned_no_route", "planned"),
    ("intake.classify", "reader", "planned_no_route", "planned"),
    ("intake.classify", "router", "planned_no_route", "planned"),
    ("intake.classify", "service", "planned_no_route", "planned"),
    ("intake.decline", "admin", "planned_no_route", "planned"),
    ("intake.decline", "admin_key", "planned_no_route", "planned"),
    ("intake.decline", "agent", "planned_no_route", "planned"),
    ("intake.decline", "builder", "planned_no_route", "planned"),
    ("intake.decline", "designated_lead", "planned_no_route", "planned"),
    ("intake.decline", "intake_person", "planned_no_route", "planned"),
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
    ("intake.escalate", "intake_person", "planned_no_route", "planned"),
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
    ("intake.lead_delivery", "intake_person", "planned_no_route", "planned"),
    ("intake.lead_delivery", "member", "planned_no_route", "planned"),
    ("intake.lead_delivery", "operator", "planned_no_route", "planned"),
    ("intake.lead_delivery", "reader", "planned_no_route", "planned"),
    ("intake.lead_delivery", "router", "planned_no_route", "planned"),
    ("intake.lead_delivery", "service", "planned_no_route", "planned"),
    ("intake.policy_edit", "admin", "planned_no_route", "planned"),
    ("intake.policy_edit", "admin_key", "planned_no_route", "planned"),
    ("intake.policy_edit", "agent", "planned_no_route", "planned"),
    ("intake.policy_edit", "builder", "planned_no_route", "planned"),
    ("intake.policy_edit", "designated_lead", "planned_no_route", "planned"),
    ("intake.policy_edit", "intake_person", "planned_no_route", "planned"),
    ("intake.policy_edit", "member", "planned_no_route", "planned"),
    ("intake.policy_edit", "operator", "planned_no_route", "planned"),
    ("intake.policy_edit", "reader", "planned_no_route", "planned"),
    ("intake.policy_edit", "router", "planned_no_route", "planned"),
    ("intake.policy_edit", "service", "planned_no_route", "planned"),
    ("intake.policy_publish", "admin", "planned_no_route", "planned"),
    ("intake.policy_publish", "admin_key", "planned_no_route", "planned"),
    ("intake.policy_publish", "agent", "planned_no_route", "planned"),
    ("intake.policy_publish", "builder", "planned_no_route", "planned"),
    ("intake.policy_publish", "designated_lead", "planned_no_route", "planned"),
    ("intake.policy_publish", "intake_person", "planned_no_route", "planned"),
    ("intake.policy_publish", "member", "planned_no_route", "planned"),
    ("intake.policy_publish", "operator", "planned_no_route", "planned"),
    ("intake.policy_publish", "reader", "planned_no_route", "planned"),
    ("intake.policy_publish", "router", "planned_no_route", "planned"),
    ("intake.policy_publish", "service", "planned_no_route", "planned"),
    ("intake.read_own", "admin", "planned_no_route", "planned"),
    ("intake.read_own", "admin_key", "planned_no_route", "planned"),
    ("intake.read_own", "agent", "planned_no_route", "planned"),
    ("intake.read_own", "builder", "planned_no_route", "planned"),
    ("intake.read_own", "designated_lead", "planned_no_route", "planned"),
    ("intake.read_own", "intake_person", "planned_no_route", "planned"),
    ("intake.read_own", "member", "planned_no_route", "planned"),
    ("intake.read_own", "operator", "planned_no_route", "planned"),
    ("intake.read_own", "reader", "planned_no_route", "planned"),
    ("intake.read_own", "router", "planned_no_route", "planned"),
    ("intake.read_own", "service", "planned_no_route", "planned"),
    ("intake.reclassify", "admin", "planned_no_route", "planned"),
    ("intake.reclassify", "admin_key", "planned_no_route", "planned"),
    ("intake.reclassify", "agent", "planned_no_route", "planned"),
    ("intake.reclassify", "builder", "planned_no_route", "planned"),
    ("intake.reclassify", "designated_lead", "planned_no_route", "planned"),
    ("intake.reclassify", "intake_person", "planned_no_route", "planned"),
    ("intake.reclassify", "member", "planned_no_route", "planned"),
    ("intake.reclassify", "operator", "planned_no_route", "planned"),
    ("intake.reclassify", "reader", "planned_no_route", "planned"),
    ("intake.reclassify", "router", "planned_no_route", "planned"),
    ("intake.reclassify", "service", "planned_no_route", "planned"),
    ("intake.reply", "admin", "planned_no_route", "planned"),
    ("intake.reply", "admin_key", "planned_no_route", "planned"),
    ("intake.reply", "agent", "planned_no_route", "planned"),
    ("intake.reply", "builder", "planned_no_route", "planned"),
    ("intake.reply", "designated_lead", "planned_no_route", "planned"),
    ("intake.reply", "intake_person", "planned_no_route", "planned"),
    ("intake.reply", "member", "planned_no_route", "planned"),
    ("intake.reply", "operator", "planned_no_route", "planned"),
    ("intake.reply", "reader", "planned_no_route", "planned"),
    ("intake.reply", "router", "planned_no_route", "planned"),
    ("intake.reply", "service", "planned_no_route", "planned"),
    ("intake.sensitive_review", "admin", "planned_no_route", "planned"),
    ("intake.sensitive_review", "admin_key", "planned_no_route", "planned"),
    ("intake.sensitive_review", "agent", "planned_no_route", "planned"),
    ("intake.sensitive_review", "builder", "planned_no_route", "planned"),
    ("intake.sensitive_review", "designated_lead", "planned_no_route", "planned"),
    ("intake.sensitive_review", "intake_person", "planned_no_route", "planned"),
    ("intake.sensitive_review", "member", "planned_no_route", "planned"),
    ("intake.sensitive_review", "operator", "planned_no_route", "planned"),
    ("intake.sensitive_review", "reader", "planned_no_route", "planned"),
    ("intake.sensitive_review", "router", "planned_no_route", "planned"),
    ("intake.sensitive_review", "service", "planned_no_route", "planned"),
    ("intake.submit", "admin", "planned_no_route", "planned"),
    ("intake.submit", "admin_key", "planned_no_route", "planned"),
    ("intake.submit", "agent", "planned_no_route", "planned"),
    ("intake.submit", "builder", "planned_no_route", "planned"),
    ("intake.submit", "designated_lead", "planned_no_route", "planned"),
    ("intake.submit", "intake_person", "planned_no_route", "planned"),
    ("intake.submit", "member", "planned_no_route", "planned"),
    ("intake.submit", "operator", "planned_no_route", "planned"),
    ("intake.submit", "reader", "planned_no_route", "planned"),
    ("intake.submit", "router", "planned_no_route", "planned"),
    ("intake.submit", "service", "planned_no_route", "planned"),
    ("milestone.admin", "builder", "credential_door", "door"),
    ("milestone.admin", "intake_person", "credential_door", "restricted"),
    ("milestone.admin", "reader", "credential_door", "door"),
    ("milestone.admin", "service", "smoke_only", "smoke"),
    ("milestone.delete", "admin_key", "smoke_only", "smoke"),
    ("milestone.delete", "builder", "credential_door", "door"),
    ("milestone.delete", "intake_person", "credential_door", "restricted"),
    ("milestone.delete", "reader", "credential_door", "door"),
    ("milestone.delete", "service", "smoke_only", "smoke"),
    ("milestone.handoff", "admin_key", "smoke_only", "smoke"),
    ("milestone.handoff", "builder", "credential_door", "door"),
    ("milestone.handoff", "intake_person", "credential_door", "restricted"),
    ("milestone.handoff", "reader", "credential_door", "door"),
    ("milestone.handoff", "service", "smoke_only", "smoke"),
    ("milestone.members", "admin_key", "smoke_only", "smoke"),
    ("milestone.members", "builder", "credential_door", "door"),
    ("milestone.members", "intake_person", "credential_door", "restricted"),
    ("milestone.members", "reader", "credential_door", "door"),
    ("milestone.members", "service", "smoke_only", "smoke"),
    ("plugin.secrets", "admin_key", "smoke_only", "smoke"),
    ("plugin.secrets", "builder", "credential_door", "door"),
    ("plugin.secrets", "intake_person", "credential_door", "restricted"),
    ("plugin.secrets", "reader", "credential_door", "door"),
    ("plugin.secrets", "service", "smoke_only", "smoke"),
    ("plugin.switch", "admin_key", "smoke_only", "smoke"),
    ("plugin.switch", "builder", "credential_door", "door"),
    ("plugin.switch", "intake_person", "credential_door", "restricted"),
    ("plugin.switch", "reader", "credential_door", "door"),
    ("plugin.switch", "service", "smoke_only", "smoke"),
    ("project.admin_fields", "builder", "credential_door", "door"),
    ("project.admin_fields", "intake_person", "credential_door", "restricted"),
    ("project.admin_fields", "reader", "credential_door", "door"),
    ("project.admin_fields", "service", "smoke_only", "smoke"),
    ("project.automations", "admin_key", "smoke_only", "smoke"),
    ("project.automations", "builder", "credential_door", "door"),
    ("project.automations", "intake_person", "credential_door", "restricted"),
    ("project.automations", "reader", "credential_door", "door"),
    ("project.automations", "service", "smoke_only", "smoke"),
    ("project.configure", "builder", "credential_door", "door"),
    ("project.configure", "intake_person", "credential_door", "restricted"),
    ("project.configure", "reader", "credential_door", "door"),
    ("project.configure", "service", "smoke_only", "smoke"),
    ("project.create_archive", "builder", "credential_door", "door"),
    ("project.create_archive", "intake_person", "credential_door", "restricted"),
    ("project.create_archive", "reader", "credential_door", "door"),
    ("project.create_archive", "service", "smoke_only", "smoke"),
    ("project.create_setup", "admin_key", "smoke_only", "smoke"),
    ("project.create_setup", "builder", "credential_door", "door"),
    ("project.create_setup", "intake_person", "credential_door", "restricted"),
    ("project.create_setup", "reader", "credential_door", "door"),
    ("project.create_setup", "service", "smoke_only", "smoke"),
    ("project.feature_switch", "admin_key", "smoke_only", "smoke"),
    ("project.feature_switch", "builder", "credential_door", "door"),
    ("project.feature_switch", "intake_person", "credential_door", "restricted"),
    ("project.feature_switch", "reader", "credential_door", "door"),
    ("project.feature_switch", "service", "smoke_only", "smoke"),
    ("project.features", "builder", "credential_door", "door"),
    ("project.features", "intake_person", "credential_door", "restricted"),
    ("project.features", "reader", "credential_door", "door"),
    ("project.features", "service", "smoke_only", "smoke"),
    ("project.image", "admin_key", "smoke_only", "smoke"),
    ("project.image", "builder", "credential_door", "door"),
    ("project.image", "intake_person", "credential_door", "restricted"),
    ("project.image", "reader", "credential_door", "door"),
    ("project.image", "service", "smoke_only", "smoke"),
    ("project.labels", "builder", "credential_door", "door"),
    ("project.labels", "intake_person", "credential_door", "restricted"),
    ("project.labels", "reader", "credential_door", "door"),
    ("project.labels", "service", "smoke_only", "smoke"),
    ("project.lead", "builder", "credential_door", "door"),
    ("project.lead", "intake_person", "credential_door", "restricted"),
    ("project.lead", "reader", "credential_door", "door"),
    ("project.lead", "service", "smoke_only", "smoke"),
    ("project.links", "admin_key", "smoke_only", "smoke"),
    ("project.links", "builder", "credential_door", "door"),
    ("project.links", "intake_person", "credential_door", "restricted"),
    ("project.links", "reader", "credential_door", "door"),
    ("project.links", "service", "smoke_only", "smoke"),
    ("project.manage_access", "admin", "planned_no_route", "planned"),
    ("project.manage_access", "admin_key", "planned_no_route", "planned"),
    ("project.manage_access", "agent", "planned_no_route", "planned"),
    ("project.manage_access", "builder", "planned_no_route", "planned"),
    ("project.manage_access", "designated_lead", "planned_no_route", "planned"),
    ("project.manage_access", "intake_person", "planned_no_route", "planned"),
    ("project.manage_access", "member", "planned_no_route", "planned"),
    ("project.manage_access", "operator", "planned_no_route", "planned"),
    ("project.manage_access", "reader", "planned_no_route", "planned"),
    ("project.manage_access", "router", "planned_no_route", "planned"),
    ("project.manage_access", "service", "planned_no_route", "planned"),
    ("project.members_add", "builder", "credential_door", "door"),
    ("project.members_add", "intake_person", "credential_door", "restricted"),
    ("project.members_add", "reader", "credential_door", "door"),
    ("project.members_add", "service", "smoke_only", "smoke"),
    ("project.members_remove", "builder", "credential_door", "door"),
    ("project.members_remove", "intake_person", "credential_door", "restricted"),
    ("project.members_remove", "reader", "credential_door", "door"),
    ("project.members_remove", "service", "smoke_only", "smoke"),
    ("project.repo_admin", "builder", "credential_door", "door"),
    ("project.repo_admin", "intake_person", "credential_door", "restricted"),
    ("project.repo_admin", "reader", "credential_door", "door"),
    ("project.repo_admin", "service", "smoke_only", "smoke"),
    ("project.report_comment_edit", "admin_key", "smoke_only", "smoke"),
    ("project.report_comment_edit", "builder", "credential_door", "door"),
    ("project.report_comment_edit", "intake_person", "credential_door", "restricted"),
    ("project.report_comment_edit", "reader", "credential_door", "door"),
    ("project.report_comment_edit", "service", "smoke_only", "smoke"),
    ("project.reports", "admin_key", "smoke_only", "smoke"),
    ("project.reports", "builder", "credential_door", "door"),
    ("project.reports", "intake_person", "credential_door", "restricted"),
    ("project.reports", "reader", "credential_door", "door"),
    ("project.reports", "service", "smoke_only", "smoke"),
    ("project.reports_bulk", "admin_key", "smoke_only", "smoke"),
    ("project.reports_bulk", "builder", "credential_door", "door"),
    ("project.reports_bulk", "intake_person", "credential_door", "restricted"),
    ("project.reports_bulk", "reader", "credential_door", "door"),
    ("project.reports_bulk", "service", "smoke_only", "smoke"),
    ("project.reports_change", "admin_key", "smoke_only", "smoke"),
    ("project.reports_change", "builder", "credential_door", "door"),
    ("project.reports_change", "intake_person", "credential_door", "restricted"),
    ("project.reports_change", "reader", "credential_door", "door"),
    ("project.reports_change", "service", "smoke_only", "smoke"),
    ("project.reports_export", "admin_key", "smoke_only", "smoke"),
    ("project.reports_export", "builder", "credential_door", "door"),
    ("project.reports_export", "intake_person", "credential_door", "restricted"),
    ("project.reports_export", "reader", "credential_door", "door"),
    ("project.reports_export", "service", "smoke_only", "smoke"),
    ("project.repos", "builder", "credential_door", "door"),
    ("project.repos", "intake_person", "credential_door", "restricted"),
    ("project.repos", "reader", "credential_door", "door"),
    ("project.repos", "service", "smoke_only", "smoke"),
    ("project.rules", "admin_key", "smoke_only", "smoke"),
    ("project.rules", "builder", "credential_door", "door"),
    ("project.rules", "intake_person", "credential_door", "restricted"),
    ("project.rules", "reader", "credential_door", "door"),
    ("project.rules", "service", "smoke_only", "smoke"),
    ("release.app_note", "admin_key", "smoke_only", "smoke"),
    ("release.app_note", "builder", "credential_door", "door"),
    ("release.app_note", "intake_person", "credential_door", "restricted"),
    ("release.app_note", "reader", "credential_door", "door"),
    ("release.app_note", "service", "smoke_only", "smoke"),
    ("release.delete", "admin_key", "smoke_only", "smoke"),
    ("release.delete", "builder", "credential_door", "door"),
    ("release.delete", "intake_person", "credential_door", "restricted"),
    ("release.delete", "reader", "credential_door", "door"),
    ("release.delete", "service", "smoke_only", "smoke"),
    ("release.draft", "admin_key", "smoke_only", "smoke"),
    ("release.draft", "builder", "credential_door", "door"),
    ("release.draft", "intake_person", "credential_door", "restricted"),
    ("release.draft", "reader", "credential_door", "door"),
    ("release.draft", "service", "smoke_only", "smoke"),
    ("release.edit", "admin_key", "smoke_only", "smoke"),
    ("release.edit", "builder", "credential_door", "door"),
    ("release.edit", "intake_person", "credential_door", "restricted"),
    ("release.edit", "reader", "credential_door", "door"),
    ("release.edit", "service", "smoke_only", "smoke"),
    ("release.publish", "admin_key", "smoke_only", "smoke"),
    ("release.publish", "builder", "credential_door", "door"),
    ("release.publish", "intake_person", "credential_door", "restricted"),
    ("release.publish", "reader", "credential_door", "door"),
    ("release.publish", "service", "smoke_only", "smoke"),
    ("release.tag", "admin_key", "smoke_only", "smoke"),
    ("release.tag", "builder", "credential_door", "door"),
    ("release.tag", "intake_person", "credential_door", "restricted"),
    ("release.tag", "reader", "credential_door", "door"),
    ("release.tag", "service", "smoke_only", "smoke"),
    ("settings.assistant", "admin_key", "smoke_only", "smoke"),
    ("settings.assistant", "builder", "credential_door", "door"),
    ("settings.assistant", "intake_person", "credential_door", "restricted"),
    ("settings.assistant", "reader", "credential_door", "door"),
    ("settings.assistant", "service", "smoke_only", "smoke"),
    ("settings.global_feature", "admin_key", "smoke_only", "smoke"),
    ("settings.global_feature", "builder", "credential_door", "door"),
    ("settings.global_feature", "intake_person", "credential_door", "restricted"),
    ("settings.global_feature", "reader", "credential_door", "door"),
    ("settings.global_feature", "service", "smoke_only", "smoke"),
    ("settings.instance_brand", "admin_key", "smoke_only", "smoke"),
    ("settings.instance_brand", "builder", "credential_door", "door"),
    ("settings.instance_brand", "intake_person", "credential_door", "restricted"),
    ("settings.instance_brand", "reader", "credential_door", "door"),
    ("settings.instance_brand", "service", "smoke_only", "smoke"),
    ("settings.project_order", "admin_key", "smoke_only", "smoke"),
    ("settings.project_order", "builder", "credential_door", "door"),
    ("settings.project_order", "intake_person", "credential_door", "restricted"),
    ("settings.project_order", "reader", "credential_door", "door"),
    ("settings.project_order", "service", "smoke_only", "smoke"),
    ("settings.templates", "admin_key", "smoke_only", "smoke"),
    ("settings.templates", "builder", "credential_door", "door"),
    ("settings.templates", "intake_person", "credential_door", "restricted"),
    ("settings.templates", "reader", "credential_door", "door"),
    ("settings.templates", "service", "smoke_only", "smoke"),
    ("settings.users", "admin_key", "smoke_only", "smoke"),
    ("settings.users", "builder", "credential_door", "door"),
    ("settings.users", "intake_person", "credential_door", "restricted"),
    ("settings.users", "reader", "credential_door", "door"),
    ("settings.users", "service", "smoke_only", "smoke"),
    ("settings.users_admin", "admin_key", "smoke_only", "smoke"),
    ("settings.users_admin", "builder", "credential_door", "door"),
    ("settings.users_admin", "intake_person", "credential_door", "restricted"),
    ("settings.users_admin", "reader", "credential_door", "door"),
    ("settings.users_admin", "service", "smoke_only", "smoke"),
    ("ticket.archive", "admin_key", "smoke_only", "smoke"),
    ("ticket.archive", "builder", "credential_door", "door"),
    ("ticket.archive", "intake_person", "credential_door", "restricted"),
    ("ticket.archive", "reader", "credential_door", "door"),
    ("ticket.archive", "service", "smoke_only", "smoke"),
    ("ticket.assign", "admin_key", "smoke_only", "smoke"),
    ("ticket.assign", "builder", "credential_door", "door"),
    ("ticket.assign", "intake_person", "credential_door", "restricted"),
    ("ticket.assign", "reader", "credential_door", "door"),
    ("ticket.assign", "service", "smoke_only", "smoke"),
    ("ticket.checklist", "admin_key", "smoke_only", "smoke"),
    ("ticket.checklist", "builder", "credential_door", "door"),
    ("ticket.checklist", "intake_person", "credential_door", "restricted"),
    ("ticket.checklist", "reader", "credential_door", "door"),
    ("ticket.checklist", "service", "smoke_only", "smoke"),
    ("ticket.close", "admin_key", "smoke_only", "smoke"),
    ("ticket.close", "builder", "credential_door", "door"),
    ("ticket.close", "intake_person", "credential_door", "restricted"),
    ("ticket.close", "reader", "credential_door", "door"),
    ("ticket.close", "service", "smoke_only", "smoke"),
    ("ticket.create", "admin_key", "smoke_only", "smoke"),
    ("ticket.create", "builder", "credential_door", "door"),
    ("ticket.create", "intake_person", "credential_door", "restricted"),
    ("ticket.create", "reader", "credential_door", "door"),
    ("ticket.create", "service", "smoke_only", "smoke"),
    ("ticket.create_done", "admin_key", "smoke_only", "smoke"),
    ("ticket.create_done", "builder", "credential_door", "door"),
    ("ticket.create_done", "intake_person", "credential_door", "restricted"),
    ("ticket.create_done", "reader", "credential_door", "door"),
    ("ticket.create_done", "service", "smoke_only", "smoke"),
    ("ticket.create_override_rules", "admin_key", "smoke_only", "smoke"),
    ("ticket.create_override_rules", "builder", "credential_door", "door"),
    ("ticket.create_override_rules", "intake_person", "credential_door", "restricted"),
    ("ticket.create_override_rules", "reader", "credential_door", "door"),
    ("ticket.create_override_rules", "service", "smoke_only", "smoke"),
    ("ticket.edit_text", "admin_key", "smoke_only", "smoke"),
    ("ticket.edit_text", "builder", "credential_door", "door"),
    ("ticket.edit_text", "intake_person", "credential_door", "restricted"),
    ("ticket.edit_text", "reader", "credential_door", "door"),
    ("ticket.edit_text", "service", "smoke_only", "smoke"),
    ("ticket.link", "admin_key", "smoke_only", "smoke"),
    ("ticket.link", "builder", "credential_door", "door"),
    ("ticket.link", "intake_person", "credential_door", "restricted"),
    ("ticket.link", "reader", "credential_door", "door"),
    ("ticket.link", "service", "smoke_only", "smoke"),
    ("ticket.mark_ready", "admin_key", "smoke_only", "smoke"),
    ("ticket.mark_ready", "builder", "credential_door", "door"),
    ("ticket.mark_ready", "intake_person", "credential_door", "restricted"),
    ("ticket.mark_ready", "reader", "credential_door", "door"),
    ("ticket.mark_ready", "service", "smoke_only", "smoke"),
    ("ticket.milestone", "admin_key", "smoke_only", "smoke"),
    ("ticket.milestone", "builder", "credential_door", "door"),
    ("ticket.milestone", "intake_person", "credential_door", "restricted"),
    ("ticket.milestone", "reader", "credential_door", "door"),
    ("ticket.milestone", "service", "smoke_only", "smoke"),
    ("ticket.move_plan", "admin_key", "smoke_only", "smoke"),
    ("ticket.move_plan", "builder", "credential_door", "door"),
    ("ticket.move_plan", "intake_person", "credential_door", "restricted"),
    ("ticket.move_plan", "reader", "credential_door", "door"),
    ("ticket.move_plan", "service", "smoke_only", "smoke"),
    ("ticket.move_work", "admin_key", "smoke_only", "smoke"),
    ("ticket.move_work", "builder", "credential_door", "door"),
    ("ticket.move_work", "intake_person", "credential_door", "restricted"),
    ("ticket.move_work", "reader", "credential_door", "door"),
    ("ticket.move_work", "service", "smoke_only", "smoke"),
    ("ticket.override_rules", "admin_key", "smoke_only", "smoke"),
    ("ticket.override_rules", "builder", "credential_door", "door"),
    ("ticket.override_rules", "intake_person", "credential_door", "restricted"),
    ("ticket.override_rules", "reader", "credential_door", "door"),
    ("ticket.override_rules", "service", "smoke_only", "smoke"),
    ("ticket.park", "admin_key", "smoke_only", "smoke"),
    ("ticket.park", "builder", "credential_door", "door"),
    ("ticket.park", "intake_person", "credential_door", "restricted"),
    ("ticket.park", "reader", "credential_door", "door"),
    ("ticket.park", "service", "smoke_only", "smoke"),
    ("ticket.progress", "admin_key", "smoke_only", "smoke"),
    ("ticket.progress", "builder", "credential_door", "door"),
    ("ticket.progress", "intake_person", "credential_door", "restricted"),
    ("ticket.progress", "reader", "credential_door", "door"),
    ("ticket.progress", "service", "smoke_only", "smoke"),
    ("ticket.quick_ask", "admin_key", "smoke_only", "smoke"),
    ("ticket.quick_ask", "builder", "credential_door", "door"),
    ("ticket.quick_ask", "intake_person", "credential_door", "restricted"),
    ("ticket.quick_ask", "reader", "credential_door", "door"),
    ("ticket.quick_ask", "service", "smoke_only", "smoke"),
    ("ticket.reject", "admin_key", "smoke_only", "smoke"),
    ("ticket.reject", "builder", "credential_door", "door"),
    ("ticket.reject", "intake_person", "credential_door", "restricted"),
    ("ticket.reject", "reader", "credential_door", "door"),
    ("ticket.reject", "service", "smoke_only", "smoke"),
    ("ticket.release_held", "admin_key", "smoke_only", "smoke"),
    ("ticket.release_held", "builder", "credential_door", "door"),
    ("ticket.release_held", "intake_person", "credential_door", "restricted"),
    ("ticket.release_held", "reader", "credential_door", "door"),
    ("ticket.release_held", "service", "smoke_only", "smoke"),
    ("ticket.reopen", "admin_key", "smoke_only", "smoke"),
    ("ticket.reopen", "builder", "credential_door", "door"),
    ("ticket.reopen", "intake_person", "credential_door", "restricted"),
    ("ticket.reopen", "reader", "credential_door", "door"),
    ("ticket.reopen", "service", "smoke_only", "smoke"),
    ("ticket.reorder", "admin_key", "smoke_only", "smoke"),
    ("ticket.reorder", "builder", "credential_door", "door"),
    ("ticket.reorder", "intake_person", "credential_door", "restricted"),
    ("ticket.reorder", "reader", "credential_door", "door"),
    ("ticket.reorder", "service", "smoke_only", "smoke"),
    ("ticket.set_fields", "admin_key", "smoke_only", "smoke"),
    ("ticket.set_fields", "builder", "credential_door", "door"),
    ("ticket.set_fields", "intake_person", "credential_door", "restricted"),
    ("ticket.set_fields", "reader", "credential_door", "door"),
    ("ticket.set_fields", "service", "smoke_only", "smoke"),
    ("ticket.set_wait", "admin_key", "smoke_only", "smoke"),
    ("ticket.set_wait", "builder", "credential_door", "door"),
    ("ticket.set_wait", "intake_person", "credential_door", "restricted"),
    ("ticket.set_wait", "reader", "credential_door", "door"),
    ("ticket.set_wait", "service", "smoke_only", "smoke"),
    ("ticket.subtask", "admin_key", "smoke_only", "smoke"),
    ("ticket.subtask", "builder", "credential_door", "door"),
    ("ticket.subtask", "intake_person", "credential_door", "restricted"),
    ("ticket.subtask", "reader", "credential_door", "door"),
    ("ticket.subtask", "service", "smoke_only", "smoke"),
    ("ticket.unarchive", "admin_key", "smoke_only", "smoke"),
    ("ticket.unarchive", "builder", "credential_door", "door"),
    ("ticket.unarchive", "intake_person", "credential_door", "restricted"),
    ("ticket.unarchive", "reader", "credential_door", "door"),
    ("ticket.unarchive", "service", "smoke_only", "smoke"),
    ("ticket.unpark", "admin_key", "smoke_only", "smoke"),
    ("ticket.unpark", "builder", "credential_door", "door"),
    ("ticket.unpark", "intake_person", "credential_door", "restricted"),
    ("ticket.unpark", "reader", "credential_door", "door"),
    ("ticket.unpark", "service", "smoke_only", "smoke"),
    ("ticket.withdraw_wait", "admin_key", "smoke_only", "smoke"),
    ("ticket.withdraw_wait", "builder", "credential_door", "door"),
    ("ticket.withdraw_wait", "intake_person", "credential_door", "restricted"),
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
