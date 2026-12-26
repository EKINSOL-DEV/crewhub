"""CL-847: the catalogue of every write action on tickets, comments, projects and settings.

Step 2 of the permissions work (CL-845 §3.6 step 1 and round 2 §6.2). The catalogue informs reports.
Existing guards decide every request.

* `ACTIONS`: each write action once, named in the vocabulary of CL-845 §3.3, with the CEILING of
  each caller kind: what today's guards let that kind do (the route dependencies and the domain
  checks). One action never covers two ceilings: where two roads of a family have different guards
  they are two actions. The actions of round 2 (classification, lead delivery, policy publication,
  correction, the decisions) are listed as `planned` PLACEHOLDERS: no route performs them yet, and
  they move to the Intake plugin's own declaration when plugins declare actions (steps 9 and 11).
* `ROADS`: which write route performs which action, by EXACT method and route template. A road
  that is not here and is not out of scope stops the start (`assert_permission_catalogue`):
  whoever adds a write road names its action. A new road never inherits an action from a pattern.
* `READ_ONLY` and `EXEMPT`: the exact POSTs that only compute (a validator, a preview) and the
  exact core write routes that are no ticket, comment, project or settings action, each with its
  reason. A new core write route is in neither until someone decides it. `OUT_OF_SCOPE` is the one
  open-ended family: the routes a plugin registers on its own.
* The boot check refuses a road with no action, an unknown action, a road declared twice, and a
  road only people reach whose action is open to an agent kind.

The interface is `action`, `actions`, `ceiling`, `kinds` and `actions_for`: no caller reads the
letters by position.

THE CEILINGS ARE VERIFIED ONLY WHERE THE PARITY TEST SAYS SO (CL-850, part A):
`tests/test_permission_parity.py` sends the real request of each probed row, as each caller
kind, and fails on any difference; the cells it could not probe are listed, each with a
status, in `auth/permission_verification.py` and asserted. The letters describe the agent write
boundary modes `off` and `log`; in `on` an agent also needs standing in the project. Until a
cell is probed no code and no UI reads it as truth (the boot check reads the road table, and the
agent, router, designated-lead and operator letters only to refuse an agent-open action on a
road that only people reach).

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

# The caller kinds. `designated_lead` is the agent a project designates as its lead
# (`projects.lead_id`) and `operator` an agent with the operator flag (`agents.is_operator`): two
# kinds, because several guards let the one pass and not the other (CL-850; an agent can be both);
# `agent` any
# other ordinary writing agent; `router` the delivery agents (their own class, with the ordinary
# agent ceilings); `admin_key` the admin-scope agent key; `builder` the shared read-only builder
# key; `reader` an external reader or viewer key; `service` host, probe and the other system
# credentials; `intake_person` a restricted person who may only use Intake (CL-853 S1 added the
# kind; S3 gives it its principals: a person whose newest restriction event is `set`, refused by
# the request boundary everywhere but the restricted allowlist).
KINDS: tuple[str, ...] = (
    "member",
    "admin",
    "agent",
    "router",
    "designated_lead",
    "operator",
    "builder",
    "reader",
    "admin_key",
    "service",
    "intake_person",
)
# The two kinds of caller kind (CL-853 S0, S1). A role kind holds roles in a project and its `Y`,
# `C` and `O` letters need a role holding the action; a no-role kind keeps its ceiling's own outcome
# (a human admin's installation authority, and what a key alone fixes), except for the explicit-only
# actions, which every kind needs a role for. Here, beside `KINDS`, because `permission_roles` and
# `permission_check` both import this module and the roles must be checked against the sets
# without an import cycle. `permission_check` checks at import that they split `KINDS` exactly.
ROLE_KINDS = frozenset(
    {"member", "designated_lead", "operator", "router", "agent", "intake_person"}
)
NO_ROLE_KINDS = frozenset({"admin", "admin_key", "builder", "reader", "service"})
# The letters of a row are written for these kinds, in this order; `router` takes the `agent`
# letter unless the row says otherwise; `intake_person` is `-` unless the row says otherwise.
_LETTER_KINDS: tuple[str, ...] = (
    "member",
    "admin",
    "agent",
    "designated_lead",
    "operator",
    "builder",
    "reader",
    "admin_key",
    "service",
)

# `project`: a project role decides it. `installation`: the owner, an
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
    status: str = "existing"  # existing | planned (a placeholder) | by_roles
    note: str = ""
    name: str = ""  # what a person reads on a page; the summary is the detail
    more: bool = False  # the summary says more than the name: a page shows both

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
    router: str | None = None,
    intake_person: str = "-",
    name: str = "",
    more: bool = False,
) -> Action:
    if len(letters) != len(_LETTER_KINDS) or set(letters) - set("YCO-"):
        raise ValueError(f"the ceilings of {id} are not one letter per caller kind")
    ceilings = dict(zip(_LETTER_KINDS, letters, strict=True))
    ceilings["router"] = router if router is not None else ceilings["agent"]
    if intake_person not in ("Y", "C", "O", "-"):
        raise ValueError(f"the intake_person ceiling of {id} is not one letter")
    ceilings["intake_person"] = intake_person
    return Action(id, area, summary, ceilings, scope, status, note, name or summary, more)


#          member admin agent designated_lead operator builder reader admin_key service
ACTIONS: tuple[Action, ...] = (
    # -- tickets (analysis §1.3) ------------------------------------------------------------------
    _a(
        "ticket.create",
        "ticket",
        "Create a ticket (any status but Done)",
        "YYYYY----",
        name="Make a ticket",
        more=True,
        note="the new ticket may already have an assignee and links, stand in a milestone, wait on "
        "a person or carry the Ready label",
    ),
    _a(
        "ticket.create_done",
        "ticket",
        "Create a ticket already in Done",
        "YY-------",
        name="Make a ticket that is already done",
        note="people only",
    ),
    _a(
        "ticket.create_override_rules",
        "ticket",
        "Override the project rules while creating a ticket",
        "YY-------",
        name="Set other rules on a new ticket",
        note="any person at creation; rides POST /api/tickets",
    ),
    _a(
        "ticket.quick_ask",
        "ticket",
        "Quick Ask: a Backlog question for the project lead",
        "YY-------",
        name="Ask the project lead a quick question",
        note="human-only route",
    ),
    _a(
        "ticket.subtask",
        "ticket",
        "Create or reassign a subtask",
        "YYCYY----",
        name="Make a subtask, or give it to somebody else",
        note="rides POST /api/tickets (parent) and PATCH; an agent: the parent's assignee, "
        "the lead or an operator",
    ),
    _a(
        "ticket.move_plan",
        "ticket",
        "Move between Backlog and Planned",
        "YYYYY----",
        name="Plan a ticket, or put it back in Backlog",
    ),
    _a(
        "ticket.move_work",
        "ticket",
        "Move into and out of In Progress and Review",
        "YYYYY----",
        name="Start work on a ticket and hand it in for review",
        more=True,
    ),
    _a(
        "ticket.reorder",
        "ticket",
        "Reorder inside a column",
        "YYCCC----",
        name="Change the order in a column",
        note="inside Done only a person reorders (human_only_done, domain/board.py); in any "
        "other column an agent may (CL-850 parity)",
    ),
    _a(
        "ticket.close",
        "ticket",
        "Move to Done",
        "YY-------",
        name="Close a ticket",
        note="people only",
    ),
    _a(
        "ticket.reject",
        "ticket",
        "Reject (Done, resolution rejected, with a reason)",
        "YY-------",
        name="Reject a ticket",
    ),
    _a(
        "ticket.reopen",
        "ticket",
        "Reopen Done work",
        "YYCCC----",
        name="Open a closed ticket again",
        note="an agent reopens ordinary Done, never a rejection",
    ),
    _a(
        "ticket.mark_ready",
        "ticket",
        "Mark ready to put live",
        "YY-Y-----",
        name="Mark a ticket as ready to put live",
        note="the designated lead; the operator flag alone is not enough. The label field at "
        "creation and in a generic PATCH follows ticket.create and ticket.set_fields instead",
    ),
    _a(
        "ticket.edit_text",
        "ticket",
        "Edit title and description",
        "YYCYY----",
        name="Change the title and the description",
        note="an agent: creator, assignee, designated lead or operator",
    ),
    _a(
        "ticket.set_fields",
        "ticket",
        "Change kind, priority and labels",
        "YYYYY----",
        name="Change the kind, the priority and the labels",
    ),
    _a(
        "ticket.assign",
        "ticket",
        "Assign, reassign or clear the assignee",
        "YYYYY----",
        name="Choose who works on a ticket",
    ),
    _a(
        "ticket.set_wait",
        "ticket",
        "Set or change waiting-on",
        "YYCYY----",
        name="Say who a ticket waits for",
        note="an agent asking a person: assignee, lead or operator",
    ),
    _a(
        "ticket.withdraw_wait",
        "ticket",
        "Withdraw a wait",
        "CYCYY----",
        name="Say that a ticket no longer waits for somebody",
        note="a person only for a wait addressed to them, an admin any; an agent: the assignee, "
        "the lead, an operator, or the original asker while still a member of the project "
        "(domain/waits.py:303-327)",
    ),
    _a(
        "ticket.park",
        "ticket",
        "Park Planned or In Progress work",
        "YYCCC----",
        name="Put a ticket on hold",
        more=True,
        router="-",
        note="a person, or a lead-role agent that is NOT the ticket's assignee; a router never "
        "(domain/park.py:62-82)",
    ),
    _a(
        "ticket.unpark",
        "ticket",
        "Unpark a parked ticket",
        "YYYYY----",
        name="Take a ticket off hold",
        router="-",
        note="a person or any lead-role agent, the assignee included; a router never "
        "(domain/park.py:180-191)",
    ),
    _a(
        "ticket.archive",
        "ticket",
        "Archive Done tickets, one or in bulk",
        "YY-------",
        name="Archive closed tickets",
    ),
    _a(
        "ticket.unarchive",
        "ticket",
        "Unarchive",
        "YY-Y-----",
        name="Bring a ticket back from the archive",
        note="a person or the project's lead, subject to release locks",
    ),
    _a(
        "ticket.link",
        "ticket",
        "Add or remove links and blockers",
        "YYYYY----",
        name="Add or remove links and blocking tickets",
        note="a blocker: with the write boundary `on` an agent needs standing on both tickets (so "
        "a designated lead can lack it on the other project); in `off` and `log` it passes. While "
        "the project roles are on, the roles in the project of each ticket are asked too. Ordinary "
        "links and blockers are different roads",
    ),
    _a(
        "ticket.milestone",
        "ticket",
        "Set, clear or transfer a ticket's milestone through the ticket",
        "YYCYC----",
        name="Choose the milestone of a ticket",
        router="-",
        note="a person, the project's lead agent or the milestone's owner agent; a transfer "
        "needs standing on the source AND the target (domain/milestone_members.py:54-79)",
    ),
    _a(
        "ticket.release_held",
        "ticket",
        "Release a prepared (held) ticket",
        "YY-------",
        name="Let work start on a prepared ticket",
        note="a person only (domain/tickets.py:541-545)",
    ),
    _a(
        "ticket.checklist",
        "ticket",
        "Tick a checklist item",
        "YY-------",
        name="Tick items on a checklist",
        note="a person, on an unarchived ticket",
    ),
    _a(
        "ticket.override_rules",
        "ticket",
        "Change the rule overrides of an existing ticket",
        "-Y-------",
        name="Set other rules on an existing ticket",
        note="a human admin (PUT /api/tickets/{ref}/rules)",
    ),
    _a(
        "attachment.delete",
        "ticket",
        "Delete a bound attachment",
        "OYOOO----",
        name="Delete your own files from a ticket (an admin of crewhub: everybody's)",
        note="the uploader or an admin, of a file the caller can see",
    ),
    # -- comments and cards -----------------------------------------------------------------------
    _a("comment.create", "comment", "Comment or reply", "YYYYY----", name="Write comments"),
    _a(
        "plugin.hello.say_hello",
        "comment",
        "Post a comment through Hello",
        "YY-------",
        name="Say hello with the Hello plugin",
        note="people only when Hello is enabled in the project and declares comment.create",
    ),
    _a(
        "comment.edit_own",
        "comment",
        "Edit a live normal comment",
        "OOOOO----",
        name="Change your own comments",
        note="the author",
    ),
    _a(
        "comment.delete",
        "comment",
        "Soft-delete a comment",
        "OYOOO----",
        name="Delete your own comments (an admin of crewhub: everybody's)",
        note="the author or an admin",
    ),
    _a(
        "comment.erase_text",
        "comment",
        "Erase the kept text of a comment or of a card's question for good",
        "-Y-------",
        name="Erase the text of a deleted comment for good",
        note="an admin of crewhub, signed in on the page (domain/comment_erase.py `may`)",
    ),
    _a(
        "card.ask",
        "comment",
        "Ask a Grill round",
        "--CYY----",
        name="Ask somebody a round of questions",
        note="an agent that is the ticket's assignee, the project's lead or an operator "
        "(an assigned router too); asking a person adds the ask checks (domain/waits.py:68-80)",
    ),
    _a(
        "ticket.progress",
        "ticket",
        "Post a progress update or a question card as a lead agent",
        "--CYY----",
        name="Post an update or a question card as lead agent",
        router="-",
        note="an agent with the role lead only; a router never (api/routers/tickets.py:559). A "
        "plain update passes in `off` and `log`; a QUESTION card is refused to an ordinary agent "
        "that is not the assignee (domain/waits.py ask_with_card), the lead and an operator pass",
    ),
    _a(
        "card.withdraw",
        "comment",
        "Withdraw one Grill round",
        "-YCYY----",
        name="Take back a round of questions",
        note="the agent that asked the round while still a member of the project or the ticket's "
        "assignee, the project's lead, an operator or an admin person; not the assignee for a "
        "round it did not ask, not the person asked (domain/waits.py may_withdraw_round, CL-813)",
    ),
    _a(
        "card.answer",
        "comment",
        "Answer or send a Grill card",
        "YY-------",
        name="Answer a round of questions",
        note="any enabled person, whoever the question addressed",
    ),
    # -- projects (analysis §1.4) -----------------------------------------------------------------
    _a(
        "project.configure",
        "project",
        "Edit name, description, colour and icon",
        "-YCCC--C-",
        name="Change the name, the description, the colour and the icon",
        note="a human admin or an agent with a project_admin right; the admin key: a delegation "
        "(domain/projects.py:451-458)",
    ),
    _a(
        "project.admin_fields",
        "project",
        "Change a project's key, folders, session, type or app-note setting on edit",
        "-Y-----C-",
        name="Change the key, the folders and the type of the project",
        more=True,
        note="a human admin, or a delegation; a project_admin right does not reach these "
        "(domain/projects.py:459-465). The release target is its own route (project.repo_admin), "
        "not a field of this PATCH",
    ),
    _a(
        "project.repos",
        "project",
        "Add and edit a project's repositories",
        "-YCCC--C-",
        name="Add and change repositories",
        note="a human admin or an agent with a project_admin right; the admin key or another "
        "delegated admin credential needs a delegation. The branch of the release repository: "
        "a human admin, or a delegation",
    ),
    _a(
        "project.repo_admin",
        "project",
        "Retire or restore a repository, set the release target",
        "-Y-----C-",
        name="Retire a repository, and choose which one releases",
        more=True,
        note="a human admin, or the admin key with a delegation (`require_human(admin=True)`, "
        "domain/repo_admin.py:341,389,437); an agent's project_admin right does not reach these",
    ),
    _a(
        "project.image",
        "project",
        "Set or remove the project image",
        "-C-------",
        name="Change the picture of the project",
        note="the owner only",
    ),
    _a(
        "project.lead",
        "project",
        "Designate or replace a project's lead",
        "-Y-----C-",
        name="Choose the lead of the project",
        note="a human admin; the crewhub lead's admin key for the lead only (rides POST "
        "/api/projects and PATCH /api/projects/{slug})",
    ),
    _a(
        "project.members_add",
        "project",
        "Add an agent to a project",
        "-C-----C-",
        name="Add an agent",
        note="the owner only (it grants access); the admin key needs a delegation",
    ),
    _a(
        "project.members_remove",
        "project",
        "Remove an agent from a project",
        "-Y-----C-",
        name="Remove an agent",
        note="any human admin (it only takes access away); the admin key needs a delegation",
    ),
    _a(
        "project.labels",
        "project",
        "Define and delete labels (project or global)",
        "-YCCC--C-",
        name="Make and delete labels",
        more=True,
        note="an agent: a matching project_admin right; the admin key: a delegation",
    ),
    _a(
        "project.features",
        "project",
        "Switch project features",
        "-Y-----C-",
        name="Switch features on or off",
        note="the admin key needs an owner-confirmed, single-use delegation; releases and "
        "watchdog nudges stay human-only",
    ),
    _a(
        "project.feature_switch",
        "project",
        "Switch one feature of a project through the one write route",
        "-Y-------",
        name="Switch one feature on or off",
        note="a human admin; the four writers keep their own checks; a lead keeps "
        "`PUT /features` (project.features)",
    ),
    _a(
        "project.rules",
        "project",
        "Change the project rules",
        "-Y-------",
        name="Change the rules of the project",
        note="a human admin",
    ),
    _a(
        "project.automations",
        "project",
        "Administer automations and scheduled tasks (create, change, delete, decide a proposal)",
        "-Y-------",
        name="Manage automations and scheduled tasks",
        more=True,
        note="a human admin",
    ),
    _a(
        "automation.propose",
        "project",
        "Propose an automation or a scheduled task",
        "--CYC----",
        name="Propose an automation or a scheduled task",
        router="-",
        note="an enabled internal lead-role agent with its own key that is the project's "
        "lead or a member of it (the operator flag alone passes nowhere: an operator that is a "
        "member does); a router never",
    ),
    _a(
        "project.links",
        "project",
        "Add, edit and remove project overview links",
        "-C-Y-----",
        name="Change the links on the project page",
        note="the owner's session or the project's own lead key",
    ),
    _a(
        "project.reports",
        "project",
        "Write a report and comment on it",
        "YYYYY----",
        name="Write reports and comment on them",
    ),
    _a(
        "project.reports_export",
        "project",
        "Export reports",
        "YYCYY----",
        name="Export reports",
        note="an agent: a member, the lead or an operator, whatever the boundary mode",
    ),
    _a(
        "project.reports_change",
        "project",
        "Edit, delete, archive or restore a report, or delete a report comment",
        "OYOOO----",
        name="Change, archive or delete your own reports (an admin of crewhub: everybody's)",
        more=True,
        note="the author or an admin",
    ),
    _a(
        "project.report_comment_edit",
        "project",
        "Edit a report comment",
        "OOOOO----",
        name="Change your own comments on a report",
        note="the author, even an admin does not edit another's comment",
    ),
    _a(
        "project.reports_bulk",
        "project",
        "Archive reports in bulk and undo a batch",
        "-Y-------",
        name="Archive many reports at once",
        more=True,
        note="a human admin confirms the preview",
    ),
    _a(
        "milestone.admin",
        "project",
        "Create, change, move, archive and restore a milestone",
        "YYCCC--C-",
        name="Make, change and archive milestones",
        note="any person; an agent: a project_admin right; the admin key: a delegation",
    ),
    _a(
        "milestone.delete",
        "project",
        "Delete a milestone",
        "YY-------",
        name="Delete a milestone",
        note="human-only route",
    ),
    _a(
        "milestone.handoff",
        "project",
        "Hand off and withdraw a milestone handoff",
        "YY-------",
        name="Hand over a milestone, or take that back",
        note="human-only routes",
    ),
    _a(
        "milestone.members",
        "project",
        "Attach, detach or prepare tickets in a milestone (including creating a held ticket)",
        "YYCYC----",
        name="Put tickets in a milestone or take them out",
        more=True,
        router="-",
        note="a person, the project's lead agent or the milestone's owner agent; a transfer "
        "needs standing on the source AND the target (domain/milestone_members.py:54-79; "
        "domain/tickets.py:206-214)",
    ),
    _a(
        "release.draft",
        "project",
        "Draft a release and request or withdraw its publication",
        "YY-------",
        name="Prepare a release and ask to publish it",
        more=True,
        note="human-only routes (require_human)",
    ),
    _a(
        "release.delete",
        "project",
        "Delete a release",
        "CY-------",
        name="Delete a release",
        note="any person for a draft that is not tagged; a published or tagged release only "
        "an admin (domain/releases.py:519,541)",
    ),
    _a(
        "release.edit",
        "project",
        "Edit a release; an agent only a release it was asked to lead",
        "CYCCC----",
        name="Change a release",
        more=True,
        router="-",
        note="a person (reassigning the lead: an admin); an agent: only the release's "
        "requested lead, on a draft, without changing members or the lead",
    ),
    _a(
        "release.publish",
        "project",
        "Publish a release; an agent only a release it was asked to lead",
        "-YCCC----",
        name="Publish a release",
        more=True,
        router="-",
        note="an admin forces it; an agent: only the requested lead, while a publish request "
        "is open. The requested lead can differ from the designated lead",
    ),
    _a(
        "release.tag",
        "project",
        "Record a release tag",
        "-Y-C-----",
        name="Note the version tag of a release",
        router="-",
        note="an admin at any time; the DESIGNATED lead agent only while a publish request is "
        "open (lead column: conditional)",
    ),
    _a(
        "release.app_note",
        "project",
        "Record that the release note was posted in the project's own app",
        "-Y-Y-----",
        name="Note that the news of a release is in the app",
        router="-",
        note="an admin or the designated lead agent",
    ),
    _a(
        "deploy.manage",
        "project",
        "Start, cancel and force-release a deploy",
        "-C-------",
        name="Start and stop a deploy",
        more=True,
        note="the owner only (domain/deploys.py:172,434,489)",
    ),
    _a(
        "plugin.switch",
        "project",
        "Switch a plugin on or off for a project",
        "-Y-------",
        scope=INSTALLATION,
        note="a human admin, with a revision check and an audit row",
    ),
    _a(
        "project.create_archive",
        "project",
        "Create, archive and restore a project",
        "-Y-----C-",
        scope=INSTALLATION,
        note="a human admin or a verified delegation",
    ),
    _a(
        "project.create_setup",
        "project",
        "Install the type's draft rules or start a project from a repo while creating it",
        "-Y-------",
        scope=INSTALLATION,
        note="a human admin (api/routers/projects.py:205-217)",
    ),
    _a(
        "release.report",
        "project",
        "Have the report of a release written that was given up after seven days",
        "-Y-------",
        scope=INSTALLATION,
        note="a human admin's own session, audited (domain/release_actions.py)",
    ),
    _a(
        "plugin.secrets",
        "settings",
        "Set or remove a plugin's declared secret",
        "-Y-------",
        scope=INSTALLATION,
        note="a human admin, audited without the value (api/routers/plugins.py:121,135)",
    ),
    _a(
        "plugin.settings",
        "settings",
        "Prepare, publish and take back the settings of a plugin",
        "-Y-------",
        scope=INSTALLATION,
        note="a human admin's own session, audited (domain/plugin_settings.py)",
    ),
    _a(
        "plugin.remove",
        "settings",
        "Remove a built-in plugin from this installation, or restore it",
        "-Y-------",
        scope=INSTALLATION,
        note="a human admin's own session, audited (domain/builtin_plugins.py)",
    ),
    _a(
        "plugin.retry",
        "settings",
        "Ask a built-in plugin again that was closed for answering too late",
        "-Y-------",
        scope=INSTALLATION,
        note="a human admin's own session, audited (domain/builtin_plugins.py)",
    ),
    # -- settings ---------------------------------------------------------------------------------
    _a(
        "settings.global_feature",
        "settings",
        "Switch a global feature",
        "-C-------",
        scope=INSTALLATION,
        note="the owner only",
    ),
    _a(
        "settings.templates",
        "settings",
        "Ticket templates and project types",
        "-Y-------",
        scope=INSTALLATION,
        note="a human admin",
    ),
    _a(
        "settings.users",
        "settings",
        "Create and change ordinary people (not admins)",
        "-Y-------",
        scope=INSTALLATION,
        note="a human admin (domain/user_access.py:38,65-78)",
    ),
    _a(
        "settings.users_admin",
        "settings",
        "Create an admin, promote to admin, change or disable another admin or the owner",
        "-C-------",
        scope=INSTALLATION,
        note="the owner only; an admin changes only their own display name here: an own "
        "password change is refused and goes through its own route (domain/user_access.py:58-64)",
    ),
    _a(
        "settings.assistant",
        "settings",
        "Choose the assistant",
        "-C-------",
        scope=INSTALLATION,
        note="the owner only",
    ),
    _a(
        "settings.project_order",
        "settings",
        "Order the projects of the installation",
        "-Y-------",
        scope=INSTALLATION,
        note="a human admin",
    ),
    _a(
        "settings.instance_brand",
        "settings",
        "Name the installation (subtitle and colour)",
        "-C-------",
        scope=INSTALLATION,
        note="the owner's own session",
    ),
    _a(
        "project.manage_access",
        "project",
        "Manage project access: role assignments, role contents and status rules",
        "-Y-------",
        scope=INSTALLATION,
        note="CL-853 §2.2: a human admin's own authority, from a session; an admin key is refused",
    ),
    _a(
        "project.first_roles",
        "project",
        "Give projects the first version of their roles: all of them once, or one that an older"
        " version made",
        "-C-------",
        scope=INSTALLATION,
        note="the owner's own session",
        name="Give projects their first roles",
    ),
    # -- round 2 (CL-845 §6.2, step 1): classification, lead delivery, policy, correction,
    #    decisions. PLACEHOLDERS: no route performs them yet, and the rows move to the Intake
    #    plugin's declaration in steps 9 and 11. The ceilings are what the analysis proposes.
    _a(
        "intake.submit",
        "intake",
        "Submit an Intake request",
        "YY-------",
        name="Send a request",
        status="by_roles",
        intake_person="Y",
        note="decision 5: agents cannot submit at first; held by the Intake role only (CL-853)",
    ),
    _a(
        "intake.read_own",
        "intake",
        "Read one's own Intake requests and their public conversation",
        "OO-------",
        name="Read your own requests",
        more=True,
        status="planned",
        intake_person="O",
        note="their OWN requests only; a member and an admin only with the `intake` role in that"
        " project, and only in a web session",
    ),
    _a(
        "intake.reply",
        "intake",
        "Reply in one's own Intake request's public conversation",
        "OO-------",
        name="Reply on your own request",
        status="by_roles",
        intake_person="O",
        note="their OWN requests only; a member and an admin only with the `intake` role in that"
        " project, and only in a web session",
    ),
    _a(
        "intake.answer",
        "intake",
        "Answer a clarification question on one's own Intake request",
        "---------",
        name="Answer a question about your own request",
        status="planned",
        intake_person="O",
        note="CL-853 §2.6: a question addressed to the requester",
    ),
    _a(
        "intake.classify",
        "intake",
        "Record or change a request's classification",
        "---C-----",
        name="Name the classes of a request",
        status="by_roles",
        note="CL-853 §2.6: the current designated lead, a named request, a restricted triage run",
    ),
    _a(
        "intake.lead_delivery",
        "intake",
        "Deliver a request to the designated lead for triage",
        "---C-----",
        name="Get new requests to look at",
        status="by_roles",
        note="CL-853 §2.6: to the current designated lead, bound to the request and a "
        "restricted run",
    ),
    _a(
        "intake.ask",
        "intake",
        "Ask the requester a bounded clarification question",
        "CC-C-----",
        name="Ask the requester a question, as the lead",
        status="by_roles",
        note="decision 2; CL-853 §2.6: the lead within its request and run; a person, addressed "
        "to the requester and bounded",
    ),
    _a(
        "intake.note",
        "intake",
        "Ask the requester, keep an internal note or show a follow-up, as a triager",
        "CC-------",
        name="Ask the requester a question and keep notes",
        more=True,
        status="by_roles",
        note="CL-856: people only; a lead asks with intake.ask, within its run",
    ),
    _a(
        "intake.requester_view",
        "intake",
        "Choose what a requester sees of an accepted request",
        "CC-------",
        name="Choose what a requester sees after acceptance",
        status="by_roles",
        note="CL-856: the admins of the project, never an agent",
    ),
    _a(
        "intake.erase",
        "intake",
        "Remove a file or erase the text of a request, for good",
        "CC-------",
        name="Erase the text or a file of a request for good",
        status="by_roles",
        note="a project admin or a human admin, in their own web session; never an agent",
    ),
    _a(
        "intake.escalate",
        "intake",
        "Escalate a request to a human",
        "---C-----",
        name="Ask a person to look at a request",
        status="by_roles",
        note="decision 2; CL-853 §2.6: the current designated lead, within its request and run",
    ),
    _a(
        "intake.reclassify",
        "intake",
        "Change a request's class between non-sensitive classes",
        "CC-------",
        name="Change the classes of a request",
        more=True,
        status="by_roles",
        note="CL-853 §2.6 (was intake.correct): removing a refused or needs_human class also "
        "needs intake.sensitive_review by a different human",
    ),
    _a(
        "intake.sensitive_review",
        "intake",
        "Review a needs_human class, or confirm removing a sensitive class",
        "CC-------",
        name="Decide on a request of a sensitive kind",
        more=True,
        status="by_roles",
        note="CL-853 §2.6: named people only",
    ),
    _a(
        "intake.admit",
        "intake",
        "Admit a request to Backlog or Planned",
        "CC-------",
        name="Accept a request",
        more=True,
        status="by_roles",
        note="decisions 2 and 3; CL-853 §2.6: a current assessment, a passing class policy, "
        "sensitive review where required, destination Backlog or Planned",
    ),
    _a(
        "intake.decline",
        "intake",
        "Decline a request with a requester-safe reason",
        "CC-------",
        name="Decline a request",
        status="by_roles",
        note="decision 2; CL-853 §2.6: records the policy, the assessment and a requester-safe "
        "reason",
    ),
    _a(
        "intake.policy_edit",
        "intake",
        "Edit draft guardrails and triage prompts",
        "-Y-------",
        scope=INSTALLATION,
        status="planned",
        note="CL-853 §2.6: human admins",
    ),
    _a(
        "intake.policy_publish",
        "intake",
        "Publish guardrails and triage prompts",
        "-Y-------",
        scope=INSTALLATION,
        status="by_roles",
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
    "ticket.set_wait",
    "ticket.set_fields",  # CL-854: a plugin's word on the status the ticket has already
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
    "ticket.release_held",
    "ticket.subtask",
)
_CREATE = (
    "milestone.members",
    "ticket.create",
    "ticket.create_done",
    "ticket.create_override_rules",
    "ticket.subtask",
)

# The shipped Hello entry point has a stricter caller check than its core command.
HELLO_COMMENT_ROAD = ("POST", "/api/plugins/hello/tickets/{ref}/say-hello")

_I = "/api/intake/{project_id}"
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
    ("DELETE", f"{_T}/park"): ("ticket.unpark",),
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
    HELLO_COMMENT_ROAD: ("plugin.hello.say_hello",),
    ("PATCH", "/api/comments/{comment_id}"): ("comment.edit_own",),
    ("DELETE", "/api/comments/{comment_id}"): ("comment.delete",),
    ("POST", "/api/comments/{comment_id}/erase"): ("comment.erase_text",),
    ("POST", f"{_T}/grill"): ("card.ask",),
    ("POST", f"{_T}/progress"): ("ticket.progress",),
    ("POST", f"{_T}/grill/send"): ("card.answer",),
    ("POST", f"{_T}/grill/{{position}}/answer"): ("card.answer",),
    ("POST", f"{_T}/grill/{{position}}/erase"): ("comment.erase_text",),
    ("POST", f"{_T}/grill/rounds/{{round_no}}/withdraw"): ("card.withdraw",),
    # milestones
    ("POST", f"{_P}/milestones"): ("milestone.admin",),
    ("PATCH", _M): ("milestone.admin",),
    ("POST", f"{_M}/move"): ("milestone.admin",),
    ("POST", f"{_M}/archive"): ("milestone.admin",),
    ("POST", f"{_M}/restore"): ("milestone.admin",),
    ("DELETE", _M): ("milestone.delete",),
    ("POST", f"{_M}/handoff"): ("milestone.handoff",),
    ("POST", f"{_M}/handoffs/{{handoff_id}}/withdraw"): ("milestone.handoff",),
    ("POST", f"{_M}/attach"): ("milestone.members",),
    ("POST", f"{_M}/detach"): ("milestone.members",),
    ("POST", f"{_M}/tickets/new"): ("milestone.members",),
    # releases and deploys
    ("POST", f"{_P}/releases"): ("release.draft",),
    ("DELETE", _R): ("release.delete",),
    ("POST", f"{_R}/publish-request"): ("release.draft",),
    ("DELETE", f"{_R}/publish-request"): ("release.draft",),
    ("PATCH", _R): ("release.edit",),
    ("POST", f"{_R}/app-note"): ("release.app_note",),
    ("POST", f"{_R}/publish"): ("release.publish",),
    ("POST", f"{_R}/tag"): ("release.tag",),
    ("POST", f"{_R}/report"): ("release.report",),
    ("POST", f"{_P}/deploys"): ("deploy.manage",),
    ("POST", "/api/deploys/{ident}/cancel"): ("deploy.manage",),
    ("POST", "/api/deploys/{ident}/force-release"): ("deploy.manage",),
    # reports and links
    ("POST", _REP): ("project.reports",),
    ("POST", f"{_REP}/export"): ("project.reports_export",),
    ("POST", f"{_REP}/{{number}}/comments"): ("project.reports",),
    ("PATCH", f"{_REP}/{{number}}"): ("project.reports_change",),
    ("DELETE", f"{_REP}/{{number}}"): ("project.reports_change",),
    ("POST", f"{_REP}/{{number}}/archive"): ("project.reports_change",),
    ("POST", f"{_REP}/{{number}}/restore"): ("project.reports_change",),
    ("PATCH", f"{_REP}/{{number}}/comments/{{comment_id}}"): ("project.report_comment_edit",),
    ("DELETE", f"{_REP}/{{number}}/comments/{{comment_id}}"): ("project.reports_change",),
    ("POST", f"{_REP}/{{number}}/comments/{{comment_id}}/erase"): ("comment.erase_text",),
    ("POST", f"{_REP}/archive"): ("project.reports_bulk",),
    ("POST", f"{_REP}/archive/{{batch}}/undo"): ("project.reports_bulk",),
    ("POST", f"{_P}/links"): ("project.links",),
    ("POST", f"{_P}/threads"): ("comment.create",),  # who may comment may write in the threads
    ("POST", "/api/threads/{thread_id}/messages"): ("comment.create",),
    ("POST", "/api/threads/{thread_id}/close"): ("comment.create",),  # an agent only as the lead
    ("POST", "/api/threads/{thread_id}/reopen"): ("comment.create",),
    ("POST", "/api/threads/{thread_id}/messages/{number}/erase"): ("comment.erase_text",),
    ("POST", "/api/threads/{thread_id}/title/erase"): ("comment.erase_text",),
    ("PATCH", f"{_P}/links/{{link_id}}"): ("project.links",),
    ("DELETE", f"{_P}/links/{{link_id}}"): ("project.links",),
    # project configuration
    ("POST", "/api/projects"): ("project.create_archive", "project.create_setup", "project.lead"),
    ("PATCH", _P): ("project.configure", "project.admin_fields", "project.lead"),
    ("POST", f"{_P}/archive"): ("project.create_archive",),
    ("POST", f"{_P}/restore"): ("project.create_archive",),
    ("PUT", f"{_P}/image"): ("project.image",),
    ("DELETE", f"{_P}/image"): ("project.image",),
    ("PUT", f"{_P}/release-target"): ("project.repo_admin",),
    ("POST", f"{_P}/repos"): ("project.repos",),
    ("PATCH", f"{_P}/repos/{{repo_id}}"): ("project.repos",),
    ("POST", f"{_P}/repos/{{repo_id}}/retire"): ("project.repo_admin",),
    ("POST", f"{_P}/repos/{{repo_id}}/unretire"): ("project.repo_admin",),
    ("PUT", "/api/agents/{name}/projects/{slug}"): ("project.members_add",),
    ("DELETE", "/api/agents/{name}/projects/{slug}"): ("project.members_remove",),
    ("POST", "/api/labels"): ("project.labels",),
    ("PATCH", "/api/labels/{label_id}"): ("project.labels",),
    ("DELETE", "/api/labels/{label_id}"): ("project.labels",),
    ("POST", f"{_P}/labels"): ("project.labels",),
    ("PATCH", f"{_P}/labels/{{label_id}}"): ("project.labels",),
    ("DELETE", f"{_P}/labels/{{label_id}}"): ("project.labels",),
    ("PUT", f"{_P}/features"): ("project.features",),
    ("PUT", f"{_P}/features/{{feature_id}}"): ("project.feature_switch",),
    ("PUT", f"{_P}/rules"): ("project.rules",),
    ("PUT", f"{_P}/plugins/{{plugin_id}}"): ("plugin.switch",),
    ("PUT", f"{_P}/plugins/{{plugin_id}}/access/{{channel}}"): ("plugin.switch",),
    # automations and scheduled tasks
    ("POST", f"{_P}/automations/proposals"): ("automation.propose",),
    ("POST", f"{_P}/scheduled-tasks/proposals"): ("automation.propose",),
    ("POST", f"{_P}/automations"): ("project.automations",),
    ("PUT", f"{_P}/automations/layout"): ("project.automations",),
    ("PUT", f"{_P}/automations/settings"): ("project.automations",),
    ("POST", f"{_P}/automations/drafts/install"): ("project.automations",),
    ("PUT", f"{_P}/automations/{{automation_id}}"): ("project.automations",),
    ("DELETE", f"{_P}/automations/{{automation_id}}"): ("project.automations",),
    ("POST", f"{_P}/automations/recovery/{{sequence}}/dismiss"): ("project.automations",),
    ("POST", f"{_P}/automations/proposals/{{proposal_id}}/open"): ("project.automations",),
    ("POST", f"{_P}/automations/proposals/{{proposal_id}}/decline"): ("project.automations",),
    ("POST", f"{_P}/scheduled-tasks"): ("project.automations",),
    ("PUT", f"{_P}/scheduled-tasks-settings"): ("project.automations",),
    ("PUT", f"{_P}/scheduled-tasks/{{task_id}}"): ("project.automations",),
    ("DELETE", f"{_P}/scheduled-tasks/{{task_id}}"): ("project.automations",),
    ("POST", f"{_P}/scheduled-tasks/proposals/{{proposal_id}}/open"): ("project.automations",),
    ("POST", f"{_P}/scheduled-tasks/proposals/{{proposal_id}}/decline"): ("project.automations",),
    # Intake: only people, from their session
    ("POST", f"{_I}/requests"): ("intake.submit",),
    ("POST", f"{_I}/requests/{{request_id}}/reply"): ("intake.reply",),
    ("POST", f"{_I}/requests/{{request_id}}/withdraw"): ("intake.reply",),
    ("POST", f"{_I}/files"): ("intake.submit", "intake.reply", "intake.note"),
    ("POST", f"{_I}/questions"): ("intake.note",),
    ("POST", f"{_I}/notes"): ("intake.note",),
    ("POST", f"{_I}/followups"): ("intake.note",),
    ("POST", f"{_I}/followups/new"): ("intake.note",),
    ("POST", f"{_I}/followups/refuse"): ("intake.note",),
    ("POST", f"{_I}/clarifications"): ("intake.reclassify",),
    ("POST", f"{_I}/corrections"): ("intake.reclassify",),
    ("POST", f"{_I}/confirmations"): ("intake.sensitive_review",),
    ("POST", f"{_I}/refusals"): ("intake.sensitive_review",),
    ("POST", f"{_I}/retractions"): ("intake.reclassify",),
    ("POST", f"{_I}/acceptances"): ("intake.admit", "intake.sensitive_review"),
    ("POST", f"{_I}/declines"): ("intake.decline",),
    ("POST", f"{_I}/policies"): ("intake.policy_publish",),
    ("POST", f"{_I}/prompts"): ("intake.policy_publish",),
    ("POST", f"{_I}/prompts/restore"): ("intake.policy_publish",),
    ("PUT", f"{_I}/visibility"): ("intake.requester_view",),
    # The project's lead, with its own key: one brief, one answer. Only advice
    ("POST", f"{_I}/lead/next"): ("intake.lead_delivery",),
    ("POST", f"{_I}/lead/runs/{{run_id}}"): (
        "intake.classify",
        "intake.ask",
        "intake.escalate",
    ),
    ("POST", f"{_I}/requests/{{request_id}}/erase"): ("intake.erase",),
    ("POST", f"{_I}/requests/{{request_id}}/files/{{attachment_id}}/remove"): ("intake.erase",),
    # settings
    ("PUT", "/api/features/global/{key}"): ("settings.global_feature",),
    ("POST", "/api/project-access/enforcing"): ("settings.global_feature",),
    ("POST", "/api/project-access/enforcing/off"): ("settings.global_feature",),
    ("POST", "/api/ticket-templates"): ("settings.templates",),
    ("POST", "/api/ticket-templates/starters"): ("settings.templates",),
    ("PUT", "/api/ticket-templates/{name}"): ("settings.templates",),
    ("DELETE", "/api/ticket-templates/{name}"): ("settings.templates",),
    ("POST", "/api/ticket-templates/{name}/restore"): ("settings.templates",),
    ("POST", "/api/project-types"): ("settings.templates",),
    ("POST", "/api/project-types/import"): ("settings.templates",),
    ("PUT", "/api/project-types/{type_id}"): ("settings.templates",),
    ("DELETE", "/api/project-types/{type_id}"): ("settings.templates",),
    ("POST", "/api/project-types/{type_id}/restore"): ("settings.templates",),
    ("PUT", "/api/project-types/{type_id}/templates"): ("settings.templates",),
    ("POST", "/api/users"): ("settings.users", "settings.users_admin"),
    ("PATCH", "/api/users/{user_id}"): ("settings.users", "settings.users_admin"),
    # CL-853 S3: marking a person restricted and converting them back change an ordinary person
    ("POST", "/api/users/{user_id}/restriction"): ("settings.users",),
    ("POST", "/api/users/{user_id}/conversion"): ("settings.users",),
    ("POST", "/api/projects/{slug}/access/{principal_id}/roles"): ("project.manage_access",),
    ("POST", "/api/projects/{slug}/access/contents"): ("project.manage_access",),
    ("POST", "/api/projects/{slug}/access/first-version"): ("project.first_roles",),
    ("POST", "/api/access/first-filling"): ("project.first_roles",),
    ("PUT", "/api/assistant"): ("settings.assistant",),
    ("PUT", "/api/projects/order"): ("settings.project_order",),
    ("PUT", "/api/instance/brand"): ("settings.instance_brand",),
    ("PUT", "/api/plugins/{plugin_id}/secrets/{name}"): ("plugin.secrets",),
    ("DELETE", "/api/plugins/{plugin_id}/secrets/{name}"): ("plugin.secrets",),
    ("PUT", "/api/plugin-settings/{plugin_id}/{section}/draft"): ("plugin.settings",),
    ("POST", "/api/plugin-settings/{plugin_id}/{section}/discard"): ("plugin.settings",),
    ("POST", "/api/plugin-settings/{plugin_id}/{section}/publish"): ("plugin.settings",),
    ("POST", "/api/plugin-settings/{plugin_id}/{section}/back"): ("plugin.settings",),
    ("PUT", "/api/builtin-plugins/{plugin_id}/removal"): ("plugin.remove",),
    ("PUT", "/api/builtin-plugins/{plugin_id}/retry"): ("plugin.retry",),
}

# Read-only POSTs (a validator, a preview): they write no domain data, so they are no action.
# Exact, like ROADS.
READ_ONLY: dict[tuple[str, str], str] = {
    ("POST", f"{_P}/automations/validate"): "read_only_validate",
    ("POST", f"{_P}/automations/preview"): "read_only_validate",
    ("POST", "/api/threads/search"): "read_only_validate",  # a POST for the words, not to write
    ("POST", f"{_M}/handoff/preview"): "read_only_preview",
    ("POST", "/api/project-types/import/preview"): "read_only_preview",
    ("POST", "/api/permissions/preview"): "read_only_preview",
    ("POST", f"{_I}/prompts/preview"): "read_only_preview",
    ("POST", "/api/users/{user_id}/restriction/preview"): "read_only_preview",
    ("POST", "/api/users/{user_id}/conversion/preview"): "read_only_preview",
    ("POST", "/api/projects/{slug}/access/{principal_id}/roles/preview"): "read_only_preview",
    ("POST", "/api/projects/{slug}/access/contents/preview"): "read_only_preview",
    ("POST", "/api/projects/{slug}/access/first-version/preview"): "read_only_preview",
    ("POST", "/api/write-boundary/before-on"): "read_only_preview",
}

# Core write routes that are no ticket, comment, project or settings action: one exact method and
# route template each, with its family as the reason. A new core write route is NOT here until
# someone decides it is exempt: the start refuses it. Families: `identity_and_host` (agents, keys,
# rights, delegations, logins, the host's own roads), `own_state` (the caller's own settings, chat,
# files, notifications and read markers), `system_role` (delivery, scheduler, lane watch, team,
# link cache and the deploy executor).
EXEMPT: dict[tuple[str, str], str] = {
    # identity_and_host
    ("PUT", "/api/agent-profiles/{profile_id}/model"): "identity_and_host",
    ("POST", "/api/agent-rights"): "identity_and_host",
    ("POST", "/api/agent-rights/{right_id}/revoke"): "identity_and_host",
    ("POST", "/api/agents"): "identity_and_host",
    ("PUT", "/api/agents/crewhub-lead"): "identity_and_host",
    ("POST", "/api/agents/cutover"): "identity_and_host",
    ("POST", "/api/agents/cutover/approve"): "identity_and_host",
    ("POST", "/api/agents/cutover/rollback"): "identity_and_host",
    ("POST", "/api/agents/export"): "identity_and_host",
    ("POST", "/api/agents/export/diff"): "identity_and_host",
    ("POST", "/api/agents/export/{generation}/installed"): "identity_and_host",
    ("DELETE", "/api/agents/{name}"): "identity_and_host",
    ("PATCH", "/api/agents/{name}"): "identity_and_host",
    ("PUT", "/api/agents/{name}/coordinator"): "identity_and_host",
    ("PUT", "/api/agents/{name}/external-limits"): "identity_and_host",
    ("DELETE", "/api/agents/{name}/image"): "identity_and_host",
    ("PUT", "/api/agents/{name}/image"): "identity_and_host",
    ("POST", "/api/agents/{name}/keys"): "identity_and_host",
    ("POST", "/api/agents/{name}/keys/{fingerprint}/revoke"): "identity_and_host",
    ("PUT", "/api/agents/{name}/lane"): "identity_and_host",
    ("PUT", "/api/agents/{name}/lane/account"): "identity_and_host",
    ("PUT", "/api/agents/{name}/lane/model"): "identity_and_host",
    ("PUT", "/api/agents/{name}/lane/permission-mode"): "identity_and_host",
    ("PUT", "/api/agents/{name}/lane/program-dir"): "identity_and_host",
    ("PUT", "/api/agents/{name}/operator"): "identity_and_host",
    ("PUT", "/api/agents/{name}/protected"): "identity_and_host",
    ("POST", "/api/agents/{name}/start-request"): "identity_and_host",
    ("POST", "/api/agents/{name}/terminal"): "identity_and_host",
    ("POST", "/api/agents/{name}/terminal/{lease}/activity"): "identity_and_host",
    ("POST", "/api/agents/{name}/terminal/{lease}/close"): "identity_and_host",
    ("POST", "/api/agents/{name}/terminal/{lease}/heartbeat"): "identity_and_host",
    ("POST", "/api/agents/{name}/terminal/{lease}/input"): "identity_and_host",
    ("POST", "/api/agents/{name}/terminal/{lease}/key"): "identity_and_host",
    ("POST", "/api/agents/{name}/terminal/{lease}/read"): "identity_and_host",
    ("POST", "/api/agents/{name}/terminal/{lease}/text"): "identity_and_host",
    ("POST", "/api/agents/{name}/terminal/{lease}/trust"): "identity_and_host",
    ("PUT", "/api/claude-accounts/{account_id}"): "identity_and_host",
    ("PUT", "/api/claude-accounts/{account_id}/check"): "identity_and_host",
    ("POST", "/api/cli-logins/codes"): "identity_and_host",
    ("POST", "/api/cli-logins/me/revoke"): "identity_and_host",
    ("POST", "/api/cli-logins/redeem"): "identity_and_host",
    ("POST", "/api/cli-logins/revoke-all"): "identity_and_host",
    ("POST", "/api/cli-logins/{login_id}/revoke"): "identity_and_host",
    ("POST", "/api/delegations/{ident}/confirm"): "identity_and_host",
    ("POST", "/api/delegations/{ident}/decline"): "identity_and_host",
    ("POST", "/api/delegations/{ident}/withdraw"): "identity_and_host",
    ("POST", "/api/desktop/assistant/setup"): "identity_and_host",
    ("POST", "/api/desktop/claude-install"): "identity_and_host",
    ("POST", "/api/desktop/claude-install/retry"): "identity_and_host",
    ("POST", "/api/desktop/command/replace"): "identity_and_host",
    ("POST", "/api/desktop/lead"): "identity_and_host",
    ("POST", "/api/desktop/lead/plan"): "identity_and_host",
    ("POST", "/api/desktop/proof"): "identity_and_host",
    ("PUT", "/api/desktop/sharing"): "identity_and_host",
    ("POST", "/api/desktop/trust-terminal"): "identity_and_host",
    ("POST", "/api/hosts/{host_id}/keys/{fingerprint}/revoke"): "identity_and_host",
    ("POST", "/api/hosts/{host_id}/lead-starts/{request_id}/answer"): "identity_and_host",
    ("POST", "/api/hosts/{host_id}/lead-starts/{request_id}/first-key"): "identity_and_host",
    ("POST", "/api/hosts/{host_id}/pane-work"): "identity_and_host",
    ("POST", "/api/hosts/{host_id}/pane-work/{lease_id}/check"): "identity_and_host",
    ("POST", "/api/hosts/{host_id}/pane-work/{work_id}/answer"): "identity_and_host",
    ("PUT", "/api/hosts/{host_id}/report"): "identity_and_host",
    ("POST", "/api/hosts/{host_id}/tasks/{task_id}/answer"): "identity_and_host",
    ("POST", "/api/leads"): "identity_and_host",
    ("POST", "/api/leads/plan"): "identity_and_host",
    ("POST", "/api/owner-requests"): "identity_and_host",
    ("POST", "/api/owner-requests/{request_id}/approve"): "identity_and_host",
    ("POST", "/api/owner-requests/{request_id}/decline"): "identity_and_host",
    ("POST", "/api/owner-requests/{request_id}/execute"): "identity_and_host",
    ("POST", "/api/owner-requests/{request_id}/pane"): "identity_and_host",
    ("POST", "/api/projects/{slug}/start/clone"): "identity_and_host",
    ("POST", "/api/projects/{slug}/start/report"): "identity_and_host",
    ("POST", "/api/service/setup-code"): "identity_and_host",
    ("POST", "/api/setup/admin"): "identity_and_host",
    ("POST", "/api/setup/lead"): "identity_and_host",
    # own_state
    ("POST", "/api/attachments"): "own_state",
    ("POST", "/api/auth/login"): "own_state",
    ("POST", "/api/auth/logout"): "own_state",
    ("PATCH", "/api/auth/me"): "own_state",
    ("POST", "/api/auth/password"): "own_state",
    ("POST", "/api/dm/messages/{message_id}/reply"): "own_state",
    ("POST", "/api/dm/terminal-wait"): "own_state",
    ("POST", "/api/dm/threads/{agent}/messages"): "own_state",
    ("PUT", "/api/dm/threads/{agent}/read"): "own_state",
    ("PUT", "/api/me/activity-seen"): "own_state",
    ("PUT", "/api/me/bubbles"): "own_state",
    ("PATCH", "/api/me/notifications"): "own_state",
    ("PUT", "/api/me/panels/{panel}"): "own_state",
    ("PUT", "/api/me/sidebar"): "own_state",
    ("POST", "/api/notifications/{notification_id}/claim"): "own_state",
    ("POST", "/api/notifications/{notification_id}/sent"): "own_state",
    ("POST", "/api/onboarding/dismiss"): "own_state",
    ("PUT", "/api/onboarding/dispatch"): "own_state",
    ("POST", "/api/onboarding/restart"): "own_state",
    ("PUT", "/api/onboarding/steps/{step}"): "own_state",
    ("POST", "/api/tickets/{ref}/read"): "own_state",
    ("POST", "/api/threads/{thread_id}/read"): "own_state",
    ("DELETE", "/api/tutorial"): "own_state",
    ("POST", "/api/tutorial"): "own_state",
    ("POST", "/api/tutorial/seen"): "own_state",
    ("POST", "/api/deliveries/have-read"): "own_state",
    ("POST", "/api/deliveries/{delivery_id}/seen"): "own_state",
    # system_role
    ("POST", "/api/deliveries/claim"): "system_role",
    ("POST", "/api/deliveries/settle"): "system_role",
    ("POST", "/api/deliveries/{delivery_id}/forwarded"): "system_role",
    ("POST", "/api/deliveries/{delivery_id}/requeue"): "system_role",
    ("POST", "/api/deliveries/{delivery_id}/retry-later"): "system_role",
    ("POST", "/api/deliveries/{delivery_id}/started"): "system_role",
    ("POST", "/api/deliveries/{delivery_id}/uncertain"): "system_role",
    ("POST", "/api/deliveries/{delivery_id}/unroutable"): "system_role",
    ("POST", "/api/deploys/{ident}/claim"): "system_role",
    ("POST", "/api/deploys/{ident}/report"): "system_role",
    ("POST", "/api/lane-watch/ack"): "system_role",
    ("PUT", "/api/lane-watch/observations"): "system_role",
    ("POST", "/api/lane-watch/prompted"): "system_role",
    ("POST", "/api/lane-watch/quiet"): "system_role",
    ("POST", "/api/links/detect"): "system_role",
    ("POST", "/api/links/{link_id}/refresh"): "system_role",
    ("POST", "/api/scheduled-runs/{run_id}/finish"): "system_role",
    ("POST", "/api/scheduled-runs/{run_id}/start"): "system_role",
    ("PUT", "/api/team/inputs"): "system_role",
    ("PUT", "/api/team/runtime"): "system_role",
    ("PUT", "/api/team/snapshot"): "system_role",
}

# The writing roads of our own plugins that ask a right of the project. The road itself lets in
# fewer accounts than that right does (people only, or an admin only), and that stays beside it. A
# new writing road of ours is red in `test_permission_parity.py` until it stands here or there.
PLUGIN_ROADS: dict[tuple[str, str], tuple[str, ...]] = {
    ("PUT", "/api/plugins/bitbucket/projects/{slug}/repo"): ("project.repos",),
    ("PUT", "/api/plugins/hello/projects/{slug}/greeting"): ("project.configure",),
}

# The route objects the PLUGIN LOADER registers (`is_plugin_route`) are the only open-ended
# family: a plugin declares its own permission actions in a later step (CL-845 step 9). A core
# route under the same prefix (a plugin's secrets) is NOT covered: it is declared in `ROADS`.
OUT_OF_SCOPE: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"^/api/plugins/.*$"),
        "plugin: a plugin's own routes; its permission declarations come in a later step",
    ),
)


def roads_of(action_id: str) -> tuple[tuple[str, str], ...]:
    """The roads (method, route template) of an action, sorted: the inverse of `ROADS`."""
    return tuple(sorted(road for road, actions in ROADS.items() if action_id in actions))


def is_plugin_route(app: FastAPI, route: Any) -> bool:
    """True only for a route OBJECT the plugin loader registered (it records them on
    `app.state.plugin_routes` as it adds them). A core route under `/api/plugins/...` is never
    among them, whatever dependency it uses; before the plugins are loaded nothing is."""
    return any(route is r for r in getattr(app.state, "plugin_routes", ()))


def actions_for(
    method: str, template: str, *, plugin_route: bool = False
) -> tuple[str, ...] | None:
    """The actions a write route performs: `()` for a road that is out of scope, None for a road
    nobody classified. `plugin_route`: the plugin loader registered that route object
    (`is_plugin_route`)."""
    found = ROADS.get((method, template))
    if found is not None:
        return found
    if (method, template) in READ_ONLY or (method, template) in EXEMPT:
        return ()
    if plugin_route and any(pattern.match(template) for pattern, _ in OUT_OF_SCOPE):
        return ()
    return None


def catalogue_problems(app: FastAPI) -> tuple[list[str], list[str]]:
    """(what stops the start, what is only stale). A road with no action, an unknown action, an
    road declared twice or empty, a road that only people may reach whose
    action is open to an agent kind, and a pattern without a reason are refusals."""
    from crewhub_loops.api.security import iter_api_routes
    from crewhub_loops.auth.write_boundary import classify

    problems: list[str] = []
    for key, acts in ROADS.items():
        if not acts:
            problems.append(f"{key[0]} {key[1]}: a road with no action")
        if key in READ_ONLY:
            problems.append(f"{key[0]} {key[1]}: declared as a road and also read-only")
        problems += [f"{key[0]} {key[1]}: unknown action {a}" for a in acts if a not in _BY_ID]
    for key, reason in EXEMPT.items():
        if not reason:
            problems.append(f"{key[0]} {key[1]}: an exemption without a reason")
        if key in ROADS or key in READ_ONLY:
            problems.append(f"{key[0]} {key[1]}: declared and also exempt")
    for pattern, reason in OUT_OF_SCOPE:
        if ":" not in reason:
            problems.append(f"out-of-scope pattern {pattern.pattern}: no reason")

    mounted: set[tuple[str, str]] = set()
    for route in iter_api_routes(app):
        for method in sorted((route.methods or set()) & WRITE_METHODS):
            mounted.add((method, route.path))
            found = actions_for(method, route.path, plugin_route=is_plugin_route(app, route))
            if found is None:
                problems.append(f"{method} {route.path}: a write road with no catalogue action")
                continue
            if classify(method, route.path, route.dependant) == "person-only":
                for a in found:
                    if a in _BY_ID and any(
                        _BY_ID[a].ceilings[k] != "-"
                        for k in ("agent", "router", "designated_lead", "operator")
                    ):
                        problems.append(
                            f"{method} {route.path}: only people reach this road, but {a} is "
                            "open to an agent kind"
                        )
    stale = [
        f"{m} {p}"
        for m, p in {**dict.fromkeys(ROADS), **READ_ONLY, **EXEMPT}
        if (m, p) not in mounted
    ]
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
        "verified": False,
        "note": "The ceilings are NOT yet verified: they become so only through the row-by-row "
        "parity test of step 5 (CL-850). Nothing reads them as truth until then.",
        "callers": list(KINDS),
        "legend": {"Y": "allowed", "C": "conditional", "O": "author only", "-": "refused"},
        "actions": [
            {
                "id": a.id,
                "area": a.area,
                "name": a.name,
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
        "exempt": [{"method": m, "route": p, "reason": r} for (m, p), r in EXEMPT.items()],
        "outOfScope": [{"route": p.pattern, "reason": r} for p, r in OUT_OF_SCOPE],
    }
